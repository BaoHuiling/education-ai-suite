import re
import sqlite3
import tempfile
import threading
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

from utils.session_store import SessionStore


def _patch_db(tmp):
    return patch(
        "utils.session_store.SessionStore._db_path",
        return_value=str(Path(tmp) / "sessions.db"),
    )


def test_create_and_update_new_columns():
    with tempfile.TemporaryDirectory() as tmp, _patch_db(tmp):
        SessionStore.create("s1", {"stages": ["transcribe"]}, ["transcribe"])
        SessionStore.update("s1", cancel_requested=1, last_heartbeat="2026-09-01T10:00:00Z")
        state = SessionStore.get("s1")
        assert state["cancel_requested"] == 1
        assert state["last_heartbeat"] == "2026-09-01T10:00:00Z"


def test_mark_cancelled():
    with tempfile.TemporaryDirectory() as tmp, _patch_db(tmp):
        SessionStore.create("s1", {"stages": ["transcribe"]}, ["transcribe"])
        SessionStore.mark_cancelled("s1")
        state = SessionStore.get("s1")
        assert state["state"] == "cancelled"


def test_migration_adds_columns_to_existing_db():
    # Simulate an old DB without the new columns, then touch the store.
    with tempfile.TemporaryDirectory() as tmp, _patch_db(tmp):
        db = str(Path(tmp) / "sessions.db")
        conn = sqlite3.connect(db)
        conn.execute(
            "CREATE TABLE sessions (session_id TEXT PRIMARY KEY, state TEXT, "
            "current_stage TEXT, stages TEXT, sources TEXT, error TEXT, "
            "started_at TEXT, updated_at TEXT, request TEXT)"
        )
        conn.commit()
        conn.close()

        # Any entry point will do — they all create/migrate the schema on the
        # connection they open. Going through a public one proves the migration
        # reaches a real caller, not just a helper written for this test.
        SessionStore.count()

        conn = sqlite3.connect(db)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(sessions)")}
        conn.close()
        assert "cancel_requested" in cols
        assert "last_heartbeat" in cols
        assert {"session_name", "tags", "ingest"} <= cols

# ----- derived terminal state -----
#
# A session registered through POST /sessions/register has no single call that
# owns its lifetime, so completion is derived from the stages themselves.

def _register(stages):
    SessionStore.create("s1", {"stages": stages}, stages)
    SessionStore.update("s1", state="running")


def test_stays_running_until_every_declared_stage_settles():
    with tempfile.TemporaryDirectory() as tmp, _patch_db(tmp):
        _register(["transcribe", "summarize"])
        SessionStore.set_stage("s1", "transcribe", "done")
        assert SessionStore.get("s1")["state"] == "running"
        SessionStore.set_stage("s1", "summarize", "done")
        assert SessionStore.get("s1")["state"] == "completed"


def test_skipped_stages_do_not_hold_a_session_open():
    with tempfile.TemporaryDirectory() as tmp, _patch_db(tmp):
        _register(["transcribe"])  # the other five are marked skipped
        SessionStore.set_stage("s1", "transcribe", "done")
        assert SessionStore.get("s1")["state"] == "completed"


def test_a_failed_stage_fails_the_session_without_waiting():
    """A broken stage usually stops the ones after it from ever starting, so the
    session must not sit waiting for stages that will stay pending forever."""
    with tempfile.TemporaryDirectory() as tmp, _patch_db(tmp):
        _register(["transcribe", "summarize"])
        SessionStore.set_stage("s1", "transcribe", "failed")
        state = SessionStore.get("s1")
        assert state["state"] == "failed"
        assert "transcribe" in state["error"]
        assert state["stages"]["summarize"] == "pending"


def test_an_interrupted_stage_fails_the_session_and_says_so():
    with tempfile.TemporaryDirectory() as tmp, _patch_db(tmp):
        _register(["transcribe"])
        SessionStore.set_stage("s1", "transcribe", "interrupted")
        state = SessionStore.get("s1")
        assert state["state"] == "failed"
        # A client that hung up is a different story from a stage that broke.
        assert state["error"] == "stage interrupted: transcribe"


def test_regenerating_a_stage_does_not_reopen_a_finished_session():
    """Report regeneration writes running/done onto a completed session; it must
    not drag the session back to running."""
    with tempfile.TemporaryDirectory() as tmp, _patch_db(tmp):
        _register(["transcribe"])
        SessionStore.set_stage("s1", "transcribe", "done")
        assert SessionStore.get("s1")["state"] == "completed"
        SessionStore.set_stage("s1", "report", "running")
        assert SessionStore.get("s1")["state"] == "completed"
        SessionStore.set_stage("s1", "report", "done")
        assert SessionStore.get("s1")["state"] == "completed"


def test_pending_sessions_are_not_derived():
    """create() leaves a session pending; only register/orchestrator promote it
    to running, and only a running session is ever derived."""
    with tempfile.TemporaryDirectory() as tmp, _patch_db(tmp):
        SessionStore.create("s1", {"stages": ["transcribe"]}, ["transcribe"])
        SessionStore.set_stage("s1", "transcribe", "done")
        assert SessionStore.get("s1")["state"] == "pending"


def test_orchestrator_owned_sessions_end_themselves():
    """_run_inner() already marks the run completed/failed and knows about
    failures between stages; deriving here would race it."""
    with tempfile.TemporaryDirectory() as tmp, _patch_db(tmp):
        _register(["transcribe"])
        with patch("utils.orchestrator.running_session_ids", return_value=["s1"]):
            SessionStore.set_stage("s1", "transcribe", "done")
            assert SessionStore.get("s1")["state"] == "running"


# ----- listing -----

def test_list_all_is_newest_first():
    with tempfile.TemporaryDirectory() as tmp, _patch_db(tmp):
        for sid, started in (("old", "2026-09-01T10:00:00"), ("new", "2026-09-09T10:00:00")):
            SessionStore.create(sid, {}, ["transcribe"])
            SessionStore.update(sid, started_at=started)
        assert [s["session_id"] for s in SessionStore.list_all()] == ["new", "old"]


def test_list_all_pages():
    with tempfile.TemporaryDirectory() as tmp, _patch_db(tmp):
        for i in range(5):
            SessionStore.create(f"s{i}", {}, ["transcribe"])
            SessionStore.update(f"s{i}", started_at=f"2026-09-0{i + 1}T10:00:00")
        page = SessionStore.list_all(limit=2, offset=1)
        assert [s["session_id"] for s in page] == ["s3", "s2"]
        assert SessionStore.count() == 5


def test_mutating_a_missing_session_returns_none():
    with tempfile.TemporaryDirectory() as tmp, _patch_db(tmp):
        assert SessionStore.update("nope", state="running") is None
        assert SessionStore.set_stage("nope", "transcribe", "done") is None


def test_a_write_that_raises_leaves_the_row_untouched():
    """The read-modify-write is a transaction, so a half-applied change must not
    reach disk."""
    with tempfile.TemporaryDirectory() as tmp, _patch_db(tmp):
        SessionStore.create("s1", {}, ["transcribe"])

        def boom(state):
            state["state"] = "running"
            raise RuntimeError("boom")

        try:
            SessionStore._mutate("s1", boom)
        except RuntimeError:
            pass
        assert SessionStore.get("s1")["state"] == "pending"


def test_create_stores_name_tags_and_ingest():
    with tempfile.TemporaryDirectory() as tmp, _patch_db(tmp):
        SessionStore.create(
            "s1", {"stages": ["transcribe"], "session_name": "Algebra", "tags": ["math"]},
            ["transcribe"],
        )
        SessionStore.update("s1", ingest={"status": "done"})
        state = SessionStore.get("s1")
        assert state["session_name"] == "Algebra_s1"
        assert state["tags"] == ["math"]
        assert state["ingest"] == {"status": "done"}


def test_create_defaults_blank_name():
    with tempfile.TemporaryDirectory() as tmp, _patch_db(tmp):
        SessionStore.create("s1", {"stages": ["transcribe"]}, ["transcribe"])
        state = SessionStore.get("s1")
        assert re.fullmatch(r"s1 \d{4}-\d{2}-\d{2} \d{2}:\d{2}", state["session_name"])
        assert state["tags"] == []
        assert state["ingest"] is None


def test_set_ingest_merges_per_artifact():
    with tempfile.TemporaryDirectory() as tmp, _patch_db(tmp):
        assert SessionStore.set_ingest("nope", "transcript", status="queued") is None
        SessionStore.create("s1", {"stages": ["transcribe"]}, ["transcribe"])
        SessionStore.set_ingest("s1", "transcript", status="queued")
        SessionStore.set_ingest("s1", "summary", status="queued")
        SessionStore.set_ingest("s1", "transcript", status="ready", task_id="t1")
        ingest = SessionStore.get("s1")["ingest"]
        assert ingest["transcript"]["status"] == "ready"
        assert ingest["transcript"]["task_id"] == "t1"
        assert ingest["transcript"]["updated_at"]
        assert ingest["summary"]["status"] == "queued"


def test_set_ingest_never_completes_a_session():
    with tempfile.TemporaryDirectory() as tmp, _patch_db(tmp):
        _register(["transcribe"])
        stages = SessionStore.get("s1")["stages"]
        SessionStore.update("s1", stages={**stages, "transcribe": "done"})
        SessionStore.set_ingest("s1", "transcript", status="ready")
        assert SessionStore.get("s1")["state"] == "running"


def test_set_ingest_and_set_stage_never_lose_each_others_writes():
    """Without the class lock (as for a second process) only BEGIN IMMEDIATE keeps the two apart."""
    rounds = 40
    with tempfile.TemporaryDirectory() as tmp, _patch_db(tmp), \
            patch.object(SessionStore, "_lock", nullcontext()):
        _register(["transcribe", "summarize"])
        errors = []

        def run(fn):
            try:
                fn()
            except Exception as e:
                errors.append(e)

        def stages():
            for i in range(rounds):
                SessionStore.set_stage("s1", "transcribe", "running" if i % 2 == 0 else "done")

        def ingest():
            for i in range(rounds):
                SessionStore.set_ingest("s1", "transcript", attempts=i)

        threads = [threading.Thread(target=run, args=(fn,)) for fn in (stages, ingest)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)

        assert errors == []
        state = SessionStore.get("s1")
        assert state["stages"]["transcribe"] == "done"
        assert state["ingest"]["transcript"]["attempts"] == rounds - 1
        assert state["state"] == "running"


def _set_stage_in_thread(*args):
    """set_stage on a thread, so a regression that re-enters the store lock fails instead of hanging."""
    t = threading.Thread(target=SessionStore.set_stage, args=args, daemon=True)
    t.start()
    t.join(5)
    assert not t.is_alive(), "set_stage deadlocked"


def test_derived_completion_queues_missing_artifacts_after_the_lock_is_released():
    with tempfile.TemporaryDirectory() as tmp, _patch_db(tmp):
        _register(["transcribe", "summarize"])
        seen = []
        with patch("services.session_ingest_service.enqueue_missing",
                   side_effect=lambda sid: seen.append(SessionStore.get(sid)["state"])):
            _set_stage_in_thread("s1", "transcribe", "done")
            assert seen == []
            _set_stage_in_thread("s1", "summarize", "done")
            assert seen == ["completed"]
            _set_stage_in_thread("s1", "summarize", "done")
        assert seen == ["completed"]


def test_no_ingest_safety_net_when_the_session_does_not_complete_itself():
    with tempfile.TemporaryDirectory() as tmp, _patch_db(tmp):
        with patch("services.session_ingest_service.enqueue_missing") as me:
            _register(["transcribe"])
            SessionStore.set_stage("s1", "transcribe", "failed")
            SessionStore.create("s2", {"stages": ["transcribe"]}, ["transcribe"])
            SessionStore.update("s2", state="running")
            with patch("utils.orchestrator.running_session_ids", return_value=["s2"]):
                SessionStore.set_stage("s2", "transcribe", "done")
        me.assert_not_called()


def test_a_failing_safety_net_does_not_fail_the_stage_update():
    with tempfile.TemporaryDirectory() as tmp, _patch_db(tmp):
        _register(["transcribe"])
        with patch("services.session_ingest_service.enqueue_missing", side_effect=RuntimeError("x")):
            state = SessionStore.set_stage("s1", "transcribe", "done")
        assert state["state"] == "completed"


def test_list_all_and_count_can_keep_only_ingested_sessions():
    with tempfile.TemporaryDirectory() as tmp, _patch_db(tmp):
        for i in range(4):
            SessionStore.create(f"s{i}", {}, ["transcribe"])
            SessionStore.update(f"s{i}", started_at=f"2026-09-0{i + 1}T10:00:00")
        SessionStore.set_ingest("s1", "transcript", status="queued")
        SessionStore.set_ingest("s3", "summary", status="ready")
        assert [s["session_id"] for s in SessionStore.list_all(ingested_only=True)] == ["s3", "s1"]
        assert [s["session_id"] for s in SessionStore.list_all(limit=1, offset=1, ingested_only=True)] == ["s1"]
        assert SessionStore.count(ingested_only=True) == 2
        assert SessionStore.count() == 4
