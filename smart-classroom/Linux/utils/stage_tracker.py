import logging
import time
from contextlib import contextmanager
from datetime import datetime, timezone

from utils.session_store import _ALL_STAGES, SessionStore
from utils.stage_events import StageEventWriter

logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _store_stage(session_id, stage, status) -> None:
    """Mirror the stage transition onto the session row; a no-op for untracked sessions."""
    if stage not in _ALL_STAGES:
        return
    try:
        SessionStore.set_stage(session_id, stage, status)
    except Exception:
        logger.warning(
            f"[stage] {session_id} {stage}: failed to record '{status}' in the session store",
            exc_info=True,
        )


def on_stage_done(session_id, stage) -> None:
    """Runs once a stage has finished successfully; never fails the stage."""
    try:
        from services import session_ingest_service
        session_ingest_service.on_stage_done(session_id, stage)
    except Exception:
        logger.warning(f"[stage] {session_id} {stage}: on_stage_done hook failed", exc_info=True)


class StageHandle:
    """Escape hatch for stages that report failure in-band instead of raising.

    A streaming endpoint that catches its own errors and yields them as a payload
    (so the browser gets a message rather than a truncated response) leaves
    nothing for the context manager to see. Such a stage calls `fail(exc)` to say
    so explicitly; everyone else can ignore the handle.
    """

    def __init__(self):
        self.error = None

    def fail(self, exc) -> None:
        if self.error is None:
            self.error = exc


@contextmanager
def stage_tracker(session_id, stage):
    """Wrap a pipeline stage: record start/end/duration/exception to the log, to
    the per-session stage_events.jsonl and to the session store, then fire
    on_stage_done() on success. Re-raises on failure so the caller's error
    handling still runs.
    """
    started_at = _now_iso()
    t0 = time.monotonic()
    logger.info(f"[stage] {session_id} {stage} start")
    _store_stage(session_id, stage, "running")
    handle = StageHandle()
    try:
        yield handle
    except Exception as e:
        _finish(session_id, stage, "failed", started_at, t0, e)
        raise
    except BaseException as e:
        _finish(session_id, stage, "interrupted", started_at, t0, e)
        raise
    else:
        _finish(session_id, stage, "done" if handle.error is None else "failed",
                started_at, t0, handle.error)


def _finish(session_id, stage, status, started_at, t0, exc) -> None:
    duration = round(time.monotonic() - t0, 3)
    ended_at = _now_iso()
    if exc is None:
        StageEventWriter.write(session_id, stage, status, started_at, ended_at, duration)
        logger.info(f"[stage] {session_id} {stage} {status} in {duration}s")
    else:
        StageEventWriter.write(
            session_id, stage, status, started_at, ended_at, duration,
            error_class=type(exc).__name__, error_detail=str(exc),
        )
        if status == "failed":
            # exc_info=exc rather than logger.exception(): a stage that reported
            # its failure through StageHandle is not inside an except block.
            logger.error(f"[stage] {session_id} {stage} failed after {duration}s", exc_info=exc)
        else:
            logger.info(
                f"[stage] {session_id} {stage} interrupted after {duration}s ({type(exc).__name__})"
            )
    _store_stage(session_id, stage, status)
    if status == "done":
        on_stage_done(session_id, stage)
