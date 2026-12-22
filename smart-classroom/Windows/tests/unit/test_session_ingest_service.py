import hashlib
import heapq
import queue
import threading
import time
from unittest.mock import MagicMock, patch

import pytest
import requests

from services import session_ingest_service as svc
from utils.content_search_client import ContentSearchError
from utils.session_store import SessionStore

_real_enabled = svc.enabled
_real_asr_busy = svc._asr_busy


@pytest.fixture(autouse=True)
def settings():
    """content_search.session_ingest as the service sees it; tests override keys in place."""
    overrides = dict(svc._DEFAULTS)
    with patch.object(svc, "_setting", side_effect=lambda name: overrides[name]):
        yield overrides


@pytest.fixture(autouse=True)
def _fresh_queue(settings):
    with patch.object(svc, "_queue", queue.PriorityQueue()), \
            patch.object(svc, "_delayed", []), \
            patch.object(svc, "_pending", set()), \
            patch.object(svc, "_running", set()), \
            patch.object(svc, "_POLL_SEC", 0.05), \
            patch.object(svc, "_BUSY_POLL_SEC", 0.01), \
            patch.object(svc, "_TASK_POLL_SEC", 0.01), \
            patch.object(svc, "_asr_busy", return_value=False), \
            patch.object(svc, "enabled", return_value=True):
        yield
        svc.stop()


def _session(sid="s1", **stage_status):
    SessionStore.create(sid, {"stages": ["transcribe", "summarize"]}, ["transcribe", "summarize"])
    for stage, status in stage_status.items():
        SessionStore.set_stage(sid, stage, status)
    return sid


def _status(sid, artifact):
    return ((SessionStore.get(sid)["ingest"] or {}).get(artifact) or {}).get("status")


def test_artifacts_follow_the_pipeline_catalog():
    from utils.pipeline_catalog import FEATURE_STAGE

    assert svc.ARTIFACTS == {
        "transcript": (FEATURE_STAGE["asr"], 0),
        "summary": (FEATURE_STAGE["summary"], 1),
    }


def test_enqueue_waits_for_pending_writes_before_queueing():
    sid = _session()
    seen = []
    with patch.object(svc.StorageManager, "wait_idle",
                      side_effect=lambda *a, **k: seen.append(_status(sid, "transcript"))):
        assert svc.enqueue(sid, "transcript") is True
    assert seen == [None]
    assert _status(sid, "transcript") == "queued"


def test_enqueue_dedupes_until_the_worker_takes_the_job():
    sid = _session()
    assert svc.enqueue(sid, "transcript") is True
    assert svc.enqueue(sid, "transcript") is False
    assert svc.next_job(timeout=0) == (sid, "transcript", 0)
    assert svc.next_job(timeout=0) is None
    assert svc.enqueue(sid, "transcript") is True


def test_transcript_is_taken_before_summary():
    sid = _session()
    svc.enqueue(sid, "summary")
    svc.enqueue(sid, "transcript")
    assert svc.next_job(timeout=0) == (sid, "transcript", 0)
    assert svc.next_job(timeout=0) == (sid, "summary", 0)


def test_enqueue_is_a_noop_without_a_session_row_or_when_disabled():
    assert svc.enqueue("nope", "transcript") is False
    sid = _session()
    with patch.object(svc, "enabled", return_value=False):
        assert svc.enqueue(sid, "transcript") is False
    assert _status(sid, "transcript") is None
    assert svc.next_job(timeout=0) is None


def test_enqueue_rejects_unknown_artifact():
    with pytest.raises(ValueError):
        svc.enqueue("s1", "mindmap")


def test_on_stage_done_maps_stage_to_artifact():
    with patch.object(svc, "enqueue") as me:
        svc.on_stage_done("s1", "transcribe")
        svc.on_stage_done("s1", "summarize")
        svc.on_stage_done("s1", "mindmap")
    assert [c.args for c in me.call_args_list] == [("s1", "transcript"), ("s1", "summary")]


def test_enqueue_missing_only_takes_done_stages_not_already_on_their_way():
    sid = _session(transcribe="done", summarize="failed")
    assert svc.enqueue_missing(sid) == ["transcript"]
    assert svc.enqueue_missing(sid) == []

    svc.next_job(timeout=0)
    SessionStore.set_ingest(sid, "transcript", status="ready")
    assert svc.enqueue_missing(sid) == []

    SessionStore.set_ingest(sid, "transcript", status="failed", error="boom")
    assert svc.enqueue_missing(sid) == ["transcript"]
    assert SessionStore.get(sid)["ingest"]["transcript"]["error"] is None


def test_enqueue_missing_can_recheck_ingested_artifacts():
    sid = _session(transcribe="done")
    SessionStore.set_ingest(sid, "transcript", status="ready", sha256="x")
    assert svc.enqueue_missing(sid) == []
    assert svc.enqueue_missing(sid, recheck_ready=True) == ["transcript"]
    assert svc.enqueue_missing(sid, recheck_ready=True) == []
    assert SessionStore.get(sid)["ingest"]["transcript"]["sha256"] == "x"


def test_stage_tracker_success_queues_the_artifact():
    from utils.stage_tracker import stage_tracker

    sid = _session()
    with patch("utils.stage_tracker.StageEventWriter.write"):
        with stage_tracker(sid, "transcribe"):
            pass
        with stage_tracker(sid, "summarize") as stage:
            stage.fail(RuntimeError("[ERROR]: backend down"))
    assert _status(sid, "transcript") == "queued"
    assert _status(sid, "summary") is None


def _run_jobs(handler, expected):
    """Start the worker with `handler` as the job flow and wait for `expected` jobs."""
    seen, done = [], threading.Event()

    def record(session_id, artifact, stop_event):
        seen.append(artifact)
        if len(seen) == expected:
            done.set()
        handler(session_id, artifact)

    with patch.object(svc, "_process", side_effect=record):
        svc.start()
        assert done.wait(5), f"worker handled {seen}"
        svc.stop()
    return seen


def test_start_and_stop_gate_enqueueing():
    assert _real_enabled() is False
    assert svc.start() is True
    assert svc.start() is False
    assert _real_enabled() is True
    svc.stop()
    assert _real_enabled() is False
    svc.stop()


def test_worker_takes_transcript_before_summary():
    sid = _session()
    svc.enqueue(sid, "summary")
    svc.enqueue(sid, "transcript")
    assert _run_jobs(lambda s, a: None, expected=2) == ["transcript", "summary"]


def test_worker_survives_a_failing_job_and_records_it(settings):
    sid = _session()
    svc.enqueue(sid, "transcript")
    svc.enqueue(sid, "summary")

    def flaky(session_id, artifact):
        if artifact == "transcript":
            raise RuntimeError("parser exploded")

    settings["retries"] = 0
    assert _run_jobs(flaky, expected=2) == ["transcript", "summary"]
    entry = SessionStore.get(sid)["ingest"]["transcript"]
    assert entry["status"] == "failed"
    assert entry["error"] == "parser exploded"


def test_start_honours_enabled_and_max_inflight(settings):
    settings["enabled"] = False
    assert svc.start() is False
    assert _real_enabled() is False

    settings["enabled"] = True
    settings["max_inflight"] = 2
    assert svc.start() is True
    assert sorted(w.name for w in svc._workers) == ["session-ingest-0", "session-ingest-1"]


def test_artifact_switches_stop_enqueueing(settings):
    sid = _session(transcribe="done", summarize="done")
    settings["summary"] = False
    assert svc.enqueue(sid, "summary") is False
    assert svc.enqueue_missing(sid) == ["transcript"]
    assert list(svc.ingest_status(SessionStore.get(sid))["artifacts"]) == ["transcript"]


def test_one_artifact_never_runs_on_two_workers_at_once(settings):
    sid = _session()
    settings["max_inflight"] = 2
    first_started, release, overlap = threading.Event(), threading.Event(), []
    active = []

    def slow(session_id, artifact, stop_event):
        if active:
            overlap.append(artifact)
        active.append(artifact)
        first_started.set()
        release.wait(5)
        active.remove(artifact)

    with patch.object(svc, "_process", side_effect=slow) as mp:
        svc.enqueue(sid, "transcript")
        svc.start()
        assert first_started.wait(5)
        svc.enqueue(sid, "transcript")
        time.sleep(0.2)
        assert mp.call_count == 1
        release.set()
        deadline = time.monotonic() + 5
        while mp.call_count < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        svc.stop()
    assert mp.call_count == 2
    assert overlap == []


def _assert_jobs_wait_while(busy_fn, settings, knob):
    sid = _session()
    settings[knob] = True
    busy = [True]
    svc.enqueue(sid, "transcript")
    with patch.object(svc, busy_fn, side_effect=lambda: busy[0]), \
            patch.object(svc, "_process") as mp:
        svc.start()
        time.sleep(0.1)
        mp.assert_not_called()
        busy[0] = False
        deadline = time.monotonic() + 5
        while not mp.called and time.monotonic() < deadline:
            time.sleep(0.01)
        svc.stop()
    assert mp.call_args.args[:2] == (sid, "transcript")


def test_jobs_wait_while_text_gen_is_busy(settings):
    _assert_jobs_wait_while("_text_gen_busy", settings, "defer_while_text_gen_busy")


def test_jobs_wait_while_asr_is_busy(settings):
    _assert_jobs_wait_while("_asr_busy", settings, "defer_while_asr_busy")


def test_asr_busy_is_ignored_when_its_knob_is_off(settings):
    sid = _session()
    settings["defer_while_asr_busy"] = False
    svc.enqueue(sid, "transcript")
    with patch.object(svc, "_asr_busy", return_value=True):
        assert _run_jobs(lambda s, a: None, expected=1) == ["transcript"]


def test_an_open_transcribe_stage_counts_as_asr_busy():
    """A live transcription idles between chunks; the runner alone would let a job slip in."""
    from utils.stage_tracker import stage_finished, stage_started

    asr = MagicMock(busy=False)
    with patch("model_manager.ModelManager") as mm, \
            patch("utils.stage_tracker.StageEventWriter.write"), \
            patch("utils.stage_tracker.SessionStore.set_stage"), \
            patch("utils.stage_tracker.on_stage_done"):
        mm.instance.return_value.asr.return_value = asr
        assert _real_asr_busy() is False
        stage_started("s1", "transcribe")
        try:
            assert _real_asr_busy() is True
        finally:
            stage_finished("s1", "transcribe", "done")
        assert _real_asr_busy() is False
        asr.busy = True
        assert _real_asr_busy() is True


def test_config_validation_rejects_bad_session_ingest_values():
    from utils import config_loader

    def check(block):
        config_loader._validate_session_ingest({"content_search": {"session_ingest": block}})

    check(dict(svc._DEFAULTS))
    check({})
    for bad in ({"enabled": "yes"}, {"max_inflight": 0}, {"retries": -1},
                {"retries": True}, {"max_inflight": 1.5}, {"defer_while_asr_busy": "yes"}):
        with pytest.raises(ValueError):
            check(bad)


def test_repo_config_has_the_session_ingest_block():
    from utils.config_loader import config

    block = vars(config.content_search.session_ingest)
    assert set(block) == set(svc._DEFAULTS)


def test_repo_config_caps_ingest_server_cpu_threads():
    from utils.config_loader import config

    assert config.content_search.file_ingest.cpu_threads > 0


def _status_of(**entries):
    return svc.ingest_status({"session_id": "s1", "ingest": entries})


def test_ingest_status_rolls_up_artifacts():
    assert _status_of()["status"] == "pending"
    assert _status_of()["artifacts"]["summary"] == {"status": "pending"}
    assert _status_of(transcript={"status": "in_progress"},
                      summary={"status": "failed"})["status"] == "in_progress"
    assert _status_of(transcript={"status": "ready", "sha256": "x"},
                      summary={"status": "failed"})["status"] == "failed"
    assert _status_of(transcript={"status": "skipped", "reason": "unchanged", "sha256": "x"}
                      )["status"] == "ready"
    assert _status_of(transcript={"status": "skipped", "reason": "empty"},
                      summary={"status": "skipped", "reason": "missing"})["status"] == "skipped"


def test_artifacts_that_will_never_come_are_reported_skipped():
    def status(**state):
        return svc.ingest_status({"session_id": "s1", **state})

    running = status(state="running", stages={"transcribe": "running", "summarize": "pending"})
    assert {a["status"] for a in running["artifacts"].values()} == {"pending"}

    partial = status(state="running", stages={"transcribe": "done", "summarize": "skipped"},
                     ingest={"transcript": {"status": "ready", "sha256": "x"}})
    assert partial["artifacts"]["summary"] == {"status": "skipped", "reason": "stage not run"}
    assert partial["status"] == "ready"

    failed = status(state="running", stages={"transcribe": "failed", "summarize": "pending"})
    assert failed["artifacts"]["transcript"]["reason"] == "stage failed"
    interrupted = status(state="running", stages={"transcribe": "interrupted", "summarize": "pending"})
    assert interrupted["artifacts"]["transcript"]["reason"] == "stage failed"
    assert status(state="completed", stages={"transcribe": "done"})["status"] == "skipped"


def test_delete_indexed():
    client = MagicMock()
    client.delete_session.return_value = True
    with patch.object(svc, "ContentSearchClient", return_value=client):
        with patch.object(svc, "enabled", return_value=False):
            assert svc.delete_indexed("s1", {"ingest": None}) is False
        client.delete_session.assert_not_called()

        assert svc.delete_indexed("s1", {"ingest": None}) is True
        client.delete_session.side_effect = requests.ConnectionError("down")
        assert svc.delete_indexed("s1", {"ingest": None}) is False
        with pytest.raises(requests.ConnectionError):
            svc.delete_indexed("s1", {"ingest": {"transcript": {"status": "ready"}}})


def _take_delayed():
    """Pop the one backed-off job: (delay from now, attempt)."""
    due, _, _, _, attempt = heapq.heappop(svc._delayed)
    svc._pending.clear()
    return round(due - time.monotonic()), attempt


def test_failures_retry_with_exponential_backoff_then_fail(settings):
    sid = _session()
    retries = settings["retries"]
    delays = []
    for attempt in range(retries):
        svc._on_failure(sid, "transcript", attempt, RuntimeError(f"boom {attempt}"))
        entry = SessionStore.get(sid)["ingest"]["transcript"]
        assert (entry["status"], entry["attempts"]) == ("queued", attempt + 1)
        delay, next_attempt = _take_delayed()
        assert next_attempt == attempt + 1
        delays.append(delay)
    assert delays == [5, 10, 20]

    svc._on_failure(sid, "transcript", retries, RuntimeError("boom 3"))
    assert svc._delayed == []
    entry = SessionStore.get(sid)["ingest"]["transcript"]
    assert (entry["status"], entry["error"], entry["attempts"]) == ("failed", "boom 3", 4)


def _http_error(status):
    return requests.HTTPError(response=MagicMock(status_code=status))


@pytest.mark.parametrize("exc", [requests.ConnectionError("refused"), _http_error(503)])
def test_unreachable_content_search_stays_queued_without_spending_attempts(exc, settings):
    sid = _session()
    svc._on_failure(sid, "transcript", settings["retries"], exc)
    entry = SessionStore.get(sid)["ingest"]["transcript"]
    assert (entry["status"], entry["reason"]) == ("queued", "content search unreachable")
    assert _take_delayed() == (round(svc._UNREACHABLE_RETRY_SEC), settings["retries"])


def test_a_real_http_error_is_not_mistaken_for_unreachable():
    assert svc._unreachable(_http_error(404)) is False
    assert svc._unreachable(ContentSearchError("bad session_id")) is False


def test_retry_does_not_duplicate_a_freshly_queued_job():
    sid = _session()
    svc.enqueue(sid, "transcript")
    svc._on_failure(sid, "transcript", 0, RuntimeError("boom"))
    assert svc._delayed == []
    assert svc.next_job(timeout=0) == (sid, "transcript", 0)


def test_worker_retries_until_success():
    sid = _session()
    svc.enqueue(sid, "transcript")
    calls = []

    def flaky(session_id, artifact):
        calls.append(artifact)
        if len(calls) < 3:
            raise RuntimeError(f"boom {len(calls)}")

    with patch.object(svc, "_BACKOFF_BASE_SEC", 0.01):
        assert _run_jobs(flaky, expected=3) == ["transcript"] * 3
    assert SessionStore.get(sid)["ingest"]["transcript"]["attempts"] == 2


def test_restart_recovery_requeues_queued_and_in_progress_jobs():
    a = _session("a")
    b = _session("b")
    SessionStore.set_ingest(a, "summary", status="queued")
    SessionStore.set_ingest(a, "transcript", status="ready")
    SessionStore.set_ingest(b, "transcript", status="in_progress", task_id="t1")
    SessionStore.set_ingest(b, "summary", status="failed")

    assert sorted(svc.recover_after_restart()) == [(a, "summary"), (b, "transcript")]
    assert svc.next_job(timeout=0) == (b, "transcript", 0)
    assert svc.next_job(timeout=0) == (a, "summary", 0)
    assert svc.next_job(timeout=0) is None
    assert _status(b, "transcript") == "queued"

    with patch.object(svc, "enabled", return_value=False):
        assert svc.recover_after_restart() == []


def test_startup_starts_the_worker_only_with_content_search():
    from model_manager import feature_bootstrap as fb
    from model_manager.features.resolver import EffectiveFeatures

    for features, expected in (({"asr", "content_search"}, True), ({"asr"}, False)):
        eff = EffectiveFeatures(features=frozenset(features), capabilities=frozenset())
        with patch.object(fb, "resolve_effective_features", return_value=eff), \
                patch.object(fb, "ModelManager"), \
                patch.object(fb, "in_dependency_order", return_value=[]), \
                patch.object(svc, "start") as mstart:
            fb.startup(MagicMock())
        assert mstart.called is expected


def _write(sid, artifact, content):
    path = svc._ARTIFACT_PATH[artifact](sid)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _entry(sid, artifact):
    return SessionStore.get(sid)["ingest"][artifact]


@pytest.fixture
def cs():
    """A Content Search whose tasks report PROCESSING once, then COMPLETED, and that keeps what it indexed."""
    client = MagicMock()
    client.ingest_session_artifact.return_value = "t1"
    client.get_task.side_effect = lambda task_id: {
        "task_id": task_id,
        "status": "COMPLETED" if client.get_task.call_count > 1 else "PROCESSING",
    }
    client.session_artifacts.side_effect = lambda sid: {
        c.args[1]: {"sha256": hashlib.sha256(c.args[2].encode()).hexdigest(), "indexed": True}
        for c in client.ingest_session_artifact.call_args_list if c.args[0] == sid
    }
    with patch.object(svc, "ContentSearchClient", return_value=client):
        yield client


def test_missing_and_empty_artifacts_are_skipped(cs):
    sid = _session()
    svc._process(sid, "summary", threading.Event())
    assert _entry(sid, "summary")["status"] == "skipped"
    assert _entry(sid, "summary")["reason"] == "missing"

    _write(sid, "transcript", "  \n")
    svc._process(sid, "transcript", threading.Event())
    assert _entry(sid, "transcript")["reason"] == "empty"
    cs.ingest_session_artifact.assert_not_called()


def test_ingests_with_session_metadata_and_records_ready(cs):
    sid = "20261221-101500-abcd"
    SessionStore.create(
        sid, {"stages": ["transcribe"], "session_name": "Algebra", "tags": ["math"]}, ["transcribe"]
    )
    _write(sid, "transcript", "Teacher: hello\n")
    svc._process(sid, "transcript", threading.Event())

    args = cs.ingest_session_artifact.call_args.args
    assert args[:3] == (sid, "transcript", "Teacher: hello\n")
    meta = args[3]
    assert meta["source"] == "class-session"
    assert (meta["session_id"], meta["session_name"], meta["tags"]) == (sid, f"Algebra_{sid}", ["math"])
    assert meta["artifact"] == "transcript"
    assert meta["project"] == "test-sessions"
    assert cs.get_task.call_count == 2

    entry = _entry(sid, "transcript")
    assert entry["status"] == "ready"
    assert entry["task_id"] == "t1"
    assert len(entry["sha256"]) == 64
    assert entry["ingested_at"]


def test_unchanged_content_is_skipped_and_changed_content_reingested(cs):
    sid = _session()
    _write(sid, "transcript", "v1")
    svc._process(sid, "transcript", threading.Event())
    svc._process(sid, "transcript", threading.Event())
    assert _entry(sid, "transcript")["reason"] == "unchanged"
    svc._process(sid, "transcript", threading.Event())
    assert cs.ingest_session_artifact.call_count == 1

    _write(sid, "transcript", "v2")
    svc._process(sid, "transcript", threading.Event())
    assert cs.ingest_session_artifact.call_count == 2
    assert _entry(sid, "transcript")["status"] == "ready"


def test_unchanged_content_that_content_search_lost_is_reingested(cs):
    sid = _session()
    _write(sid, "transcript", "v1")
    svc._process(sid, "transcript", threading.Event())
    cs.session_artifacts.side_effect = None
    cs.session_artifacts.return_value = {}

    svc._process(sid, "transcript", threading.Event())

    cs.session_artifacts.assert_called_with(sid)
    assert cs.ingest_session_artifact.call_count == 2
    assert _entry(sid, "transcript")["status"] == "ready"


def test_failed_task_is_recorded_and_forgets_the_old_hash(cs, settings):
    sid = _session()
    _write(sid, "transcript", "v1")
    svc._process(sid, "transcript", threading.Event())

    _write(sid, "transcript", "v2")
    cs.get_task.side_effect = lambda task_id: {
        "task_id": task_id, "status": "FAILED", "result": {"error": "parser exploded"},
    }
    svc.enqueue(sid, "transcript")
    real_process = svc._process
    settings["retries"] = 0
    _run_jobs(lambda s, a: real_process(s, a, threading.Event()), expected=1)

    entry = _entry(sid, "transcript")
    assert entry["status"] == "failed"
    assert entry["error"] == "parser exploded"
    assert entry["sha256"] is None


def test_content_already_in_content_search_is_recorded_as_already_exists(cs):
    sid = _session()
    _write(sid, "transcript", "v1")
    cs.ingest_session_artifact.return_value = None
    svc._process(sid, "transcript", threading.Event())

    entry = _entry(sid, "transcript")
    assert (entry["status"], entry["reason"], entry["sha256"]) == ("skipped", "already_exists", None)
    cs.get_task.assert_not_called()


def test_stopping_mid_poll_leaves_the_job_in_progress(cs):
    sid = _session()
    _write(sid, "transcript", "v1")
    cs.get_task.side_effect = lambda task_id: {"task_id": task_id, "status": "PROCESSING"}
    stop = threading.Event()
    stop.set()
    with pytest.raises(svc._Interrupted):
        svc._process(sid, "transcript", stop)
    entry = _entry(sid, "transcript")
    assert (entry["status"], entry["task_id"]) == ("in_progress", "t1")


def test_task_that_never_finishes_times_out(cs):
    sid = _session()
    _write(sid, "transcript", "v1")
    cs.get_task.side_effect = lambda task_id: {"task_id": task_id, "status": "PROCESSING"}
    with patch.object(svc, "_TASK_TIMEOUT_SEC", 0.03), pytest.raises(TimeoutError):
        svc._process(sid, "transcript", threading.Event())


def _response(body, status=200):
    resp = MagicMock(status_code=status)
    resp.json.return_value = body
    resp.raise_for_status.return_value = None
    return resp


def test_client_submits_and_queries_tasks():
    from utils.content_search_client import ContentSearchClient

    client = ContentSearchClient()
    with patch("utils.content_search_client.requests.post",
               return_value=_response({"code": 20000, "data": {"task_id": "t1"}})) as post:
        assert client.ingest_session_artifact("s1", "summary", "txt", {"a": 1}) == "t1"
    assert post.call_args.args[0].endswith("/api/v1/object/ingest-session-artifact")
    assert post.call_args.kwargs["json"] == {
        "session_id": "s1", "artifact": "summary", "text": "txt", "meta": {"a": 1},
    }

    exists = {"code": 40901, "message": "Upload failed: File already exists.", "data": {"task_id": "t0"}}
    with patch("utils.content_search_client.requests.post", return_value=_response(exists)):
        assert client.ingest_session_artifact("s1", "summary", "txt", {}) is None

    with patch("utils.content_search_client.requests.get",
               return_value=_response({"code": 20000, "data": {"status": "COMPLETED"}})) as get:
        assert client.get_task("a/../b")["status"] == "COMPLETED"
    assert get.call_args.args[0].endswith("/api/v1/task/query/a%2F..%2Fb")


def test_client_reads_what_content_search_holds_of_a_session():
    from utils.content_search_client import ContentSearchClient

    held = {"transcript": {"sha256": "abc", "indexed": True}}
    body = {"code": 20000, "data": {"session_id": "s1", "artifacts": held}}
    with patch("utils.content_search_client.requests.get", return_value=_response(body)) as get:
        assert ContentSearchClient().session_artifacts("s1") == held
    assert get.call_args.args[0].endswith("/api/v1/object/sessions/s1/artifacts")


def test_client_deletes_sessions():
    from utils.content_search_client import ContentSearchClient

    client = ContentSearchClient()
    with patch("utils.content_search_client.requests.delete",
               return_value=_response({"code": 20000, "data": {}})) as delete:
        assert client.delete_session("20261221-101500-abcd") is True
    assert delete.call_args.args[0].endswith("/api/v1/object/sessions/20261221-101500-abcd")
    assert delete.call_args.kwargs["proxies"] == {"http": None, "https": None}

    with patch("utils.content_search_client.requests.delete", return_value=_response({}, status=404)):
        assert client.delete_session("s1") is False


def test_a_locked_session_folder_in_content_search_fails_the_delete():
    """Windows: Content Search reports a PermissionError removing class-sessions/<id> as 50003."""
    from utils.content_search_client import ContentSearchClient

    failed = _response({"code": 50003, "message": "[WinError 32] The process cannot access the file"})
    with patch("utils.content_search_client.requests.delete", return_value=failed):
        with pytest.raises(ContentSearchError, match="WinError 32"):
            ContentSearchClient().delete_session("s1")
        with pytest.raises(ContentSearchError):
            svc.delete_indexed("s1", {"ingest": {"transcript": {"status": "ready"}}})


def test_topic_reingest_removes_earlier_topics_first():
    from utils.content_search_client import ContentSearchClient

    client = ContentSearchClient()
    topics = [{"topic": "Fractions", "start_time": 0, "end_time": 5}]
    ok = _response({"code": 20000, "data": {"vectors_deleted": 3}})
    with patch("utils.content_search_client.requests.delete", return_value=ok) as delete, \
            patch("utils.content_search_client.requests.post",
                  return_value=_response({"code": 20000, "data": {}})) as post, \
            patch("utils.content_search_client.build_topic_text", return_value="text"):
        assert client.ingest_topics("s1", topics, "") == 1
    assert delete.call_args.args[0].endswith("/api/v1/object/sessions/s1/topics")
    assert post.call_count == 1

    with patch("utils.content_search_client.requests.delete",
               side_effect=requests.ConnectionError("down")), \
            patch("utils.content_search_client.requests.post") as post:
        assert client.ingest_topics("s1", topics, "") == 0
    post.assert_not_called()


def test_client_raises_on_business_errors():
    from utils.content_search_client import ContentSearchClient

    client = ContentSearchClient()
    with patch("utils.content_search_client.requests.post",
               return_value=_response({"code": 40000, "message": "bad session_id"})):
        with pytest.raises(ContentSearchError, match="bad session_id"):
            client.ingest_session_artifact("s1", "summary", "txt", {})
    with patch("utils.content_search_client.requests.post",
               return_value=_response({"code": 20000, "data": {}})):
        with pytest.raises(ContentSearchError, match="no task_id"):
            client.ingest_session_artifact("s1", "summary", "txt", {})
