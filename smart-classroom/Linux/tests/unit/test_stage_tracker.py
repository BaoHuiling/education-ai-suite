from unittest.mock import patch

from utils.stage_tracker import stage_tracker


def test_success_writes_done_event():
    with patch("utils.stage_tracker.StageEventWriter.write") as mw:
        with stage_tracker("s1", "summarize"):
            pass
    assert mw.called
    args, kwargs = mw.call_args
    # positional: session_id, stage, status, started_at, ended_at, duration
    assert args[0] == "s1"
    assert args[1] == "summarize"
    assert args[2] == "done"
    assert args[5] >= 0  # duration
    assert kwargs.get("error_class") is None


def test_failure_writes_failed_event_and_reraises():
    raised = False
    with patch("utils.stage_tracker.StageEventWriter.write") as mw:
        try:
            with stage_tracker("s1", "mindmap"):
                raise ValueError("boom")
        except ValueError:
            raised = True
    assert raised  # exception propagated
    args, kwargs = mw.call_args
    assert args[2] == "failed"
    assert kwargs.get("error_class") == "ValueError"
    assert kwargs.get("error_detail") == "boom"


def test_in_band_failure_via_handle_writes_failed_event_without_raising():
    with patch("utils.stage_tracker.StageEventWriter.write") as mw:
        with stage_tracker("s1", "report") as stage:
            stage.fail(RuntimeError("bad template"))
            stage.fail(ValueError("second error is ignored"))
    args, kwargs = mw.call_args
    assert mw.call_count == 1
    assert args[1:3] == ("report", "failed")
    assert kwargs.get("error_class") == "RuntimeError"
    assert kwargs.get("error_detail") == "bad template"


def _streamed_stage(stage):
    with stage_tracker("s1", stage):
        yield 1
        yield 2


def _mirrored(ms):
    return [c.args[2] for c in ms.call_args_list]


def test_transitions_are_mirrored_into_session_store():
    with patch("utils.stage_tracker.StageEventWriter.write"), \
            patch("utils.stage_tracker.SessionStore.set_stage") as ms:
        with stage_tracker("s1", "transcribe"):
            pass
        assert ms.call_args_list[0].args == ("s1", "transcribe", "running")
        assert _mirrored(ms) == ["running", "done"]

        ms.reset_mock()
        try:
            with stage_tracker("s1", "summarize"):
                raise ValueError("boom")
        except ValueError:
            pass
        assert _mirrored(ms) == ["running", "failed"]


def test_client_disconnect_is_recorded_as_interrupted():
    with patch("utils.stage_tracker.StageEventWriter.write") as mw, \
            patch("utils.stage_tracker.SessionStore.set_stage") as ms:
        gen = _streamed_stage("summarize")
        next(gen)
        gen.close()
    assert mw.call_args.args[2] == "interrupted"
    assert mw.call_args.kwargs["error_class"] == "GeneratorExit"
    assert _mirrored(ms) == ["running", "interrupted"]


def test_stage_without_a_session_slot_is_not_mirrored():
    with patch("utils.stage_tracker.StageEventWriter.write"), \
            patch("utils.stage_tracker.SessionStore.set_stage") as ms:
        with stage_tracker("s1", "report"):
            pass
    ms.assert_not_called()


def test_on_stage_done_fires_only_on_success():
    with patch("utils.stage_tracker.StageEventWriter.write"), \
            patch("utils.stage_tracker.SessionStore.set_stage"), \
            patch("utils.stage_tracker.on_stage_done") as hook:
        with stage_tracker("s1", "transcribe"):
            pass
        hook.assert_called_once_with("s1", "transcribe")

        hook.reset_mock()
        try:
            with stage_tracker("s1", "transcribe"):
                raise ValueError("boom")
        except ValueError:
            pass
        with stage_tracker("s1", "summarize") as stage:
            stage.fail(RuntimeError("[ERROR]: backend down"))
        gen = _streamed_stage("summarize")
        next(gen)
        gen.close()
        hook.assert_not_called()


def test_hook_failure_does_not_fail_the_stage():
    with patch("utils.stage_tracker.StageEventWriter.write") as mw, \
            patch("utils.stage_tracker.SessionStore.set_stage"), \
            patch("services.session_ingest_service.on_stage_done", side_effect=RuntimeError("x")):
        with stage_tracker("s1", "transcribe"):
            pass
    assert mw.call_args.args[2] == "done"
