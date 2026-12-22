import logging
import os
import shutil
import unicodedata

from utils import session_store, orchestrator
from services import session_ingest_service
from utils.session_manager import is_generated_session_id
from utils.session_paths import SessionPaths
from api.v1.schemas.session import RegisterRequest, WorkflowRequest

logger = logging.getLogger(__name__)

_TERMINAL_SESSION_STATES = ("completed", "failed", "cancelled")

_MAX_SESSION_NAME_LEN = 128
_MAX_TAGS = 20
_MAX_TAG_LEN = 64


class SessionNotFound(Exception):
    pass


class SessionRunning(Exception):
    pass


class SessionNotRunning(Exception):
    pass


class SessionValidationError(Exception):
    pass


class ConcurrencyLimitError(Exception):
    pass


class IngestUnavailable(Exception):
    pass


class IndexCleanupError(Exception):
    pass


def list_sessions() -> dict:
    sessions = [_summary(s) for s in session_store.SessionStore.list_all()]
    return {"total": len(sessions), "sessions": sessions}


def create_process(req: WorkflowRequest) -> dict:
    stages = req.stages or []
    if not stages:
        raise SessionValidationError("stages required")
    _validate_stages(stages)
    _validate_sources(req)
    request = _with_metadata(req)
    try:
        session_id = orchestrator.start_process(request)
    except orchestrator._ConcurrencyLimit as e:
        raise ConcurrencyLimitError(str(e))
    state = session_store.SessionStore.get(session_id)
    return {
        "session_id": session_id,
        "stages": state.get("stages") if state else stages,
        "output_dir": os.path.abspath(_session_dir(session_id)),
        "started_at": state.get("started_at") if state else None,
    }


def register_session(req: RegisterRequest) -> dict:
    """Record a session whose stages the caller runs itself; nothing is started here."""
    if not is_generated_session_id(req.session_id):
        raise SessionValidationError("session_id must be one issued by GET /create-session")
    stages = req.stages or []
    if not stages:
        raise SessionValidationError("stages required")
    _validate_stages(stages)
    request = _with_metadata(req)

    existing = session_store.SessionStore.get(req.session_id)
    if existing is not None:
        return _register_response(existing, already_registered=True)

    session_store.SessionStore.create(req.session_id, request, stages)
    state = session_store.SessionStore.update(req.session_id, state="running")
    return _register_response(state, already_registered=False)


def finalize_session(session_id: str, outcome: str, error: str | None = None) -> dict:
    """Close out a registered session. Refuses sessions the orchestrator owns."""
    state = session_store.SessionStore.get(session_id)
    if state is None:
        raise SessionNotFound("session not found")
    if session_id in orchestrator.running_session_ids():
        raise SessionRunning("session is driven by the orchestrator; it finalizes itself")
    if state.get("state") not in _TERMINAL_SESSION_STATES:
        if outcome == "completed":
            state = session_store.SessionStore.mark_completed(session_id)
        else:
            default = (
                "interrupted (client disconnected)" if outcome == "aborted" else "reported failed by client"
            )
            state = session_store.SessionStore.mark_failed(session_id, error or default)
    session_ingest_service.enqueue_missing(session_id)
    return _finalize_response(state)


def get_status(session_id: str) -> dict:
    state = session_store.SessionStore.get(session_id)
    if state is None:
        raise SessionNotFound("session not found")
    return _status_response(state)


def get_ingest(session_id: str) -> dict:
    state = session_store.SessionStore.get(session_id)
    if state is None:
        raise SessionNotFound("session not found")
    return session_ingest_service.ingest_status(state)


def reingest_session(session_id: str) -> dict:
    """Manual retry: re-queue every finished artifact not on its way; ingested ones are re-checked."""
    if session_store.SessionStore.get(session_id) is None:
        raise SessionNotFound("session not found")
    if not session_ingest_service.enabled():
        raise IngestUnavailable("session ingest is not running (Content Search disabled?)")
    queued = session_ingest_service.enqueue_missing(session_id, recheck_ready=True)
    return {"session_id": session_id, "queued": queued}


def delete_session(session_id: str) -> dict:
    state = session_store.SessionStore.get(session_id)
    if state is None:
        raise SessionNotFound("session not found")
    if state.get("state") == "running":
        raise SessionRunning("session is running; cannot delete until it finishes")
    if session_ingest_service.is_ingesting(state):
        raise SessionRunning("session is being indexed; cannot delete until ingest finishes")

    try:
        index_removed = session_ingest_service.delete_indexed(session_id, state)
    except Exception as e:
        logger.error(f"failed to remove session {session_id} from Content Search: {e}")
        raise IndexCleanupError(f"could not remove the session from Content Search: {e}")

    session_store.SessionStore.delete(session_id)

    session_dir = _session_dir(session_id)
    files_removed = False
    if os.path.isdir(session_dir):
        try:
            shutil.rmtree(session_dir)
            files_removed = True
        except OSError as e:
            logger.error(f"failed to remove session dir {session_dir}: {e}")
            raise RuntimeError(f"record deleted but failed to remove files: {e}")

    return {
        "session_id": session_id,
        "deleted": True,
        "files_removed": files_removed,
        "index_removed": index_removed,
    }


def cancel_session(session_id: str) -> dict:
    state = session_store.SessionStore.get(session_id)
    if state is None:
        raise SessionNotFound("session not found")
    if state.get("state") != "running":
        raise SessionNotRunning(f"session is not running (state={state.get('state')})")
    orchestrator.request_cancel(session_id)
    session_store.SessionStore.update(session_id, cancel_requested=1)
    return {"session_id": session_id, "cancelled": True}


def list_running_sessions() -> dict:
    sessions = [
        _summary(s) for s in session_store.SessionStore.list_all()
        if s.get("state") == "running"
    ]
    return {"total": len(sessions), "sessions": sessions}


def _summary(state: dict) -> dict:
    return {
        "session_id": state.get("session_id"),
        "session_name": state.get("session_name"),
        "tags": state.get("tags") or [],
        "state": state.get("state"),
        "current_stage": state.get("current_stage"),
        "stages": state.get("stages"),
        "sources": state.get("sources"),
        "ingest": state.get("ingest"),
        "ingest_status": session_ingest_service.ingest_status(state)["status"],
        "started_at": state.get("started_at"),
        "updated_at": state.get("updated_at"),
    }


def _with_metadata(req: WorkflowRequest | RegisterRequest) -> dict:
    """The request as a dict, with session_name and tags validated and normalized."""
    request = req.model_dump()
    request["session_name"] = _normalize_session_name(req.session_name)
    request["tags"] = _normalize_tags(req.tags)
    return request


def _strip_control_chars(value: str) -> str:
    return "".join(ch for ch in value if unicodedata.category(ch) != "Cc")


def _normalize_session_name(name: str | None) -> str | None:
    """None when blank, so the store falls back to the default name."""
    name = _strip_control_chars(name or "").strip()
    if len(name) > _MAX_SESSION_NAME_LEN:
        raise SessionValidationError(
            f"session_name must be at most {_MAX_SESSION_NAME_LEN} characters"
        )
    return name or None


def _normalize_tags(tags: list[str] | None) -> list[str]:
    result: list[str] = []
    for raw in tags or []:
        tag = _strip_control_chars(raw).strip()
        if not tag or tag in result:
            continue
        if len(tag) > _MAX_TAG_LEN:
            raise SessionValidationError(f"each tag must be at most {_MAX_TAG_LEN} characters")
        if len(result) >= _MAX_TAGS:
            raise SessionValidationError(f"at most {_MAX_TAGS} tags are allowed")
        result.append(tag)
    return result


def _validate_stages(stages: list) -> None:
    from utils.session_store import _ALL_STAGES
    for s in stages:
        if s not in _ALL_STAGES:
            raise SessionValidationError(f"unknown stage: {s}")


def _validate_sources(req: WorkflowRequest) -> None:
    if "transcribe" in req.stages:
        if not req.audio_path:
            raise SessionValidationError("stage transcribe requires audio_path")
        _check_file(req.audio_path, "audio_path")
    for name, source in (req.video_sources or {}).items():
        if source and not source.startswith("rtsp://"):
            _check_file(source, f"video_sources[{name}]")


def _check_file(path: str, field: str) -> None:
    if not os.path.isfile(path):
        raise SessionValidationError(f"{field} file not found: {path}")


def _session_dir(session_id: str) -> str:
    return str(SessionPaths.session_dir(session_id))


def _register_response(state: dict, already_registered: bool) -> dict:
    session_id = state.get("session_id")
    return {
        "session_id": session_id,
        "state": state.get("state"),
        "stages": state.get("stages"),
        "output_dir": os.path.abspath(_session_dir(session_id)),
        "started_at": state.get("started_at"),
        "already_registered": already_registered,
    }


def _finalize_response(state: dict) -> dict:
    return {
        "session_id": state.get("session_id"),
        "state": state.get("state"),
        "error": state.get("error"),
    }


def _status_response(state: dict) -> dict:
    return {
        "session_id": state.get("session_id"),
        "session_name": state.get("session_name"),
        "tags": state.get("tags") or [],
        "state": state.get("state"),
        "current_stage": state.get("current_stage"),
        "stages": state.get("stages"),
        "sources": state.get("sources"),
        "ingest": state.get("ingest"),
        "output_dir": os.path.abspath(_session_dir(state.get("session_id"))),
        "error": state.get("error"),
        "started_at": state.get("started_at"),
        "updated_at": state.get("updated_at"),
    }
