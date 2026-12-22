import os
import re
import tempfile
from unittest.mock import patch

from api.v1.schemas.session import RegisterRequest, WorkflowRequest
from services.session_service import (
    ConcurrencyLimitError,
    SessionNotFound,
    SessionNotRunning,
    SessionRunning,
    SessionValidationError,
    cancel_session,
    create_process,
    delete_session,
    finalize_session,
    get_status,
    list_running_sessions,
    list_sessions,
    register_session,
)
from services import session_service
from utils.session_manager import generate_session_id


def _expect_raises(exc, fn):
    try:
        fn()
    except exc:
        return
    raise AssertionError(f"expected {exc.__name__}")


def _req(**kw):
    defaults = {
        "stages": ["transcribe"],
        "audio_path": "/tmp/unused.wav",
        "video_sources": None,
    }
    defaults.update(kw)
    return WorkflowRequest(**defaults)


def test_create_process_rejects_empty_stages():
    _expect_raises(SessionValidationError, lambda: create_process(_req(stages=[])))


def test_create_process_rejects_unknown_stage():
    _expect_raises(SessionValidationError, lambda: create_process(_req(stages=["bogus"])))


def test_create_process_rejects_missing_audio_for_transcribe():
    _expect_raises(SessionValidationError, lambda: create_process(_req(audio_path=None)))


def test_create_process_rejects_nonexistent_audio():
    with tempfile.TemporaryDirectory() as tmp:
        missing = os.path.join(tmp, "nope.wav")
        _expect_raises(
            SessionValidationError, lambda: create_process(_req(audio_path=missing))
        )


def test_create_process_calls_orchestrator():
    with tempfile.TemporaryDirectory() as tmp:
        audio = os.path.join(tmp, "a.wav")
        open(audio, "w").close()
        with patch.object(session_service, "orchestrator") as mo, patch.object(
            session_service.session_store.SessionStore, "get"
        ) as mget:
            mo.start_process.return_value = "sess-1"
            mget.return_value = {"stages": {"transcribe": "pending"}, "started_at": "now"}
            result = create_process(_req(audio_path=audio))
            assert result["session_id"] == "sess-1"
            assert mo.start_process.called


def test_create_process_maps_concurrency_limit():
    from utils import orchestrator as orch
    with tempfile.TemporaryDirectory() as tmp:
        audio = os.path.join(tmp, "a.wav")
        open(audio, "w").close()
        with patch.object(
            session_service.orchestrator, "start_process",
            side_effect=orch._ConcurrencyLimit("too many concurrent sessions"),
        ):
            _expect_raises(ConcurrencyLimitError, lambda: create_process(_req(audio_path=audio)))


def test_get_status_not_found():
    with patch.object(
        session_service.session_store.SessionStore, "get", return_value=None
    ):
        _expect_raises(SessionNotFound, lambda: get_status("nope"))


def test_get_status_returns_state():
    with tempfile.TemporaryDirectory() as tmp:
        with patch.object(
            session_service.session_store.SessionStore, "get"
        ) as mget, patch.object(session_service, "_session_dir", return_value=tmp):
            mget.return_value = {
                "session_id": "s1",
                "state": "completed",
                "current_stage": "va",
                "stages": {"va": "done"},
                "sources": {},
                "error": None,
                "started_at": "t0",
                "updated_at": "t1",
            }
            result = get_status("s1")
            assert result["state"] == "completed"
            assert result["output_dir"] == os.path.abspath(tmp)


def test_list_sessions():
    with patch.object(
        session_service.session_store.SessionStore, "list_all"
    ) as mlist:
        mlist.return_value = [{"session_id": "s1", "state": "completed"}]
        result = list_sessions()
        assert result["total"] == 1
        assert result["sessions"][0]["session_id"] == "s1"


def test_delete_not_found():
    with patch.object(
        session_service.session_store.SessionStore, "get", return_value=None
    ):
        _expect_raises(SessionNotFound, lambda: delete_session("nope"))


def test_delete_rejects_running():
    with patch.object(
        session_service.session_store.SessionStore, "get",
        return_value={"state": "running"},
    ):
        _expect_raises(SessionRunning, lambda: delete_session("s1"))


def test_delete_removes_dir():
    with tempfile.TemporaryDirectory() as tmp:
        with patch.object(
            session_service.session_store.SessionStore, "get",
            return_value={"state": "completed"},
        ), patch.object(
            session_service.session_store.SessionStore, "delete", return_value=True
        ), patch.object(session_service, "_session_dir", return_value=tmp):
            marker = os.path.join(tmp, "f.txt")
            open(marker, "w").close()
            result = delete_session("s1")
            assert result["deleted"] is True
            assert result["files_removed"] is True
            assert result["index_removed"] is False
            assert not os.path.exists(tmp)


def _indexed_session(status="ready"):
    req = _reg()
    register_session(req)
    finalize_session(req.session_id, "completed")
    session_service.session_store.SessionStore.set_ingest(req.session_id, "transcript", status=status)
    return req.session_id


def test_delete_also_removes_the_session_from_content_search():
    sid = _indexed_session()
    with patch.object(session_service.session_ingest_service, "delete_indexed",
                      return_value=True) as md:
        result = delete_session(sid)
    md.assert_called_once()
    assert md.call_args.args[0] == sid
    assert result["index_removed"] is True
    assert session_service.session_store.SessionStore.get(sid) is None


def test_delete_keeps_the_session_when_content_search_cleanup_fails():
    sid = _indexed_session()
    with patch.object(session_service.session_ingest_service, "delete_indexed",
                      side_effect=ConnectionError("down")):
        _expect_raises(session_service.IndexCleanupError, lambda: delete_session(sid))
    assert session_service.session_store.SessionStore.get(sid) is not None


def test_delete_waits_for_a_running_ingest():
    sid = _indexed_session(status="in_progress")
    with patch.object(session_service.session_ingest_service, "delete_indexed") as md:
        _expect_raises(SessionRunning, lambda: delete_session(sid))
    md.assert_not_called()


def test_get_ingest_and_reingest():
    sid = _indexed_session(status="failed")
    _expect_raises(SessionNotFound, lambda: session_service.get_ingest("nope"))
    status = session_service.get_ingest(sid)
    assert status["status"] == "failed"
    assert status["artifacts"]["transcript"]["status"] == "failed"

    ingest = session_service.session_ingest_service
    with patch.object(ingest, "enabled", return_value=False):
        _expect_raises(session_service.IngestUnavailable, lambda: session_service.reingest_session(sid))
    with patch.object(ingest, "enabled", return_value=True), \
            patch.object(ingest, "enqueue_missing", return_value=["transcript"]) as me:
        assert session_service.reingest_session(sid) == {"session_id": sid, "queued": ["transcript"]}
    me.assert_called_once_with(sid, recheck_ready=True)
    _expect_raises(SessionNotFound, lambda: session_service.reingest_session("nope"))


def test_cancel_not_found():
    with patch.object(
        session_service.session_store.SessionStore, "get", return_value=None
    ):
        _expect_raises(SessionNotFound, lambda: cancel_session("nope"))


def test_cancel_rejects_non_running():
    with patch.object(
        session_service.session_store.SessionStore, "get",
        return_value={"state": "completed"},
    ):
        _expect_raises(SessionNotRunning, lambda: cancel_session("s1"))


def test_cancel_calls_request_cancel():
    with patch.object(
        session_service.session_store.SessionStore, "get",
        return_value={"state": "running"},
    ), patch.object(
        session_service.session_store.SessionStore, "update"
    ), patch.object(
        session_service.orchestrator, "request_cancel",
        return_value=True,
    ) as mreq:
        result = cancel_session("s1")
        assert result == {"session_id": "s1", "cancelled": True}
        assert mreq.called


def test_list_running_filters_non_running():
    with patch.object(
        session_service.session_store.SessionStore, "list_all"
    ) as mlist:
        mlist.return_value = [
            {"session_id": "r1", "state": "running"},
            {"session_id": "d1", "state": "completed"},
        ]
        result = list_running_sessions()
        assert result["total"] == 1
        assert result["sessions"][0]["session_id"] == "r1"


def _reg(**kw):
    defaults = {"session_id": generate_session_id(), "stages": ["transcribe"]}
    defaults.update(kw)
    return RegisterRequest(**defaults)


def test_register_rejects_a_client_invented_id():
    for bogus in ("../../etc", "s1", "", "20260909-143012-XYZQ"):
        _expect_raises(
            SessionValidationError, lambda b=bogus: register_session(_reg(session_id=b))
        )


def test_register_rejects_empty_and_unknown_stages():
    _expect_raises(SessionValidationError, lambda: register_session(_reg(stages=[])))
    _expect_raises(SessionValidationError, lambda: register_session(_reg(stages=["bogus"])))


def test_register_creates_a_running_session():
    req = _reg(stages=["transcribe", "summarize"])
    result = register_session(req)
    assert result["session_id"] == req.session_id
    assert result["state"] == "running"
    assert result["already_registered"] is False
    assert result["stages"]["transcribe"] == "pending"
    assert result["stages"]["mindmap"] == "skipped"


def test_register_is_idempotent():
    req = _reg()
    register_session(req)
    session_service.session_store.SessionStore.set_stage(req.session_id, "transcribe", "done")
    again = register_session(req)
    assert again["already_registered"] is True
    assert again["stages"]["transcribe"] == "done"


def test_name_and_tags_are_normalized_and_reported():
    req = _reg(session_name="  Algebra\x00 \x1b101\n ", tags=[" math ", "", "math", "  ", "grade-9"])
    register_session(req)
    status = get_status(req.session_id)
    assert status["session_name"] == f"Algebra 101_{req.session_id}"
    assert status["tags"] == ["math", "grade-9"]
    assert status["ingest"] is None
    listed = [s for s in list_sessions()["sessions"] if s["session_id"] == req.session_id]
    assert listed[0]["session_name"] == f"Algebra 101_{req.session_id}"
    assert listed[0]["tags"] == ["math", "grade-9"]


def test_blank_name_gets_default():
    req = _reg(session_name=" \t ")
    register_session(req)
    name = get_status(req.session_id)["session_name"]
    assert re.fullmatch(re.escape(req.session_id) + r" \d{4}-\d{2}-\d{2} \d{2}:\d{2}", name)


def test_name_and_tag_limits():
    register_session(_reg(session_name="a" * 128, tags=["t" * 64] + [f"t{i}" for i in range(19)]))
    _expect_raises(SessionValidationError, lambda: register_session(_reg(session_name="a" * 129)))
    _expect_raises(SessionValidationError, lambda: register_session(_reg(tags=["t" * 65])))
    _expect_raises(
        SessionValidationError, lambda: register_session(_reg(tags=[f"t{i}" for i in range(21)]))
    )
    register_session(_reg(tags=["x"] * 50 + [""] * 50))


def test_finalize_not_found():
    _expect_raises(SessionNotFound, lambda: finalize_session("nope", "completed"))


def test_finalize_marks_completed():
    req = _reg()
    register_session(req)
    assert finalize_session(req.session_id, "completed")["state"] == "completed"


def test_finalize_aborted_records_a_reason():
    req = _reg()
    register_session(req)
    result = finalize_session(req.session_id, "aborted")
    assert result["state"] == "failed"
    assert "interrupted" in result["error"]


def test_finalize_is_idempotent_and_does_not_overwrite():
    req = _reg()
    register_session(req)
    finalize_session(req.session_id, "completed")
    again = finalize_session(req.session_id, "aborted")
    assert again["state"] == "completed"
    assert again["error"] is None


def test_finalize_refuses_orchestrator_owned_sessions():
    req = _reg()
    register_session(req)
    with patch.object(
        session_service.orchestrator, "running_session_ids", return_value=[req.session_id]
    ):
        _expect_raises(SessionRunning, lambda: finalize_session(req.session_id, "completed"))


def test_finalize_runs_the_ingest_safety_net_for_every_outcome():
    for outcome in ("completed", "aborted"):
        req = _reg()
        register_session(req)
        with patch.object(session_service.session_ingest_service, "enqueue_missing") as me:
            finalize_session(req.session_id, outcome)
            finalize_session(req.session_id, outcome)
        assert [c.args for c in me.call_args_list] == [(req.session_id,)] * 2
