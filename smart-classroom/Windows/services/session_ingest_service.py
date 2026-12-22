"""Session auto-ingest: which session artifacts go to Content Search, in what order, on one worker.

Status lives in SessionStore's `ingest` column; the in-memory queue only orders the work.
"""
import hashlib
import heapq
import itertools
import logging
import queue
import threading
import time

import requests

from utils.config_loader import config
from utils.content_search_client import ContentSearchClient, ContentSearchError
from utils.pipeline_catalog import FEATURE_STAGE, TERMINAL_SESSION_STATES
from utils.runtime_config_loader import RuntimeConfig
from utils.session_paths import SessionPaths
from utils.session_store import SessionStore, _now_iso
from utils.stage_tracker import is_stage_open
from utils.storage_manager import StorageManager

logger = logging.getLogger(__name__)

_DEFAULTS = {
    "enabled": True,
    "transcript": True,
    "summary": True,
    "max_inflight": 1,
    "retries": 3,
    "defer_while_text_gen_busy": False,
    "defer_while_asr_busy": True,
}

ARTIFACTS = {
    "transcript": (FEATURE_STAGE["asr"], 0),
    "summary": (FEATURE_STAGE["summary"], 1),
}
_STAGE_ARTIFACT = {stage: artifact for artifact, (stage, _) in ARTIFACTS.items()}
_ARTIFACT_PATH = {
    "transcript": SessionPaths.transcript_path,
    "summary": SessionPaths.summary_path,
}

_ACTIVE_STATUSES = ("queued", "in_progress", "ready")

_TASK_POLL_SEC = 2.0
_TASK_TIMEOUT_SEC = 30 * 60

_BACKOFF_BASE_SEC = 5.0
_UNREACHABLE_RETRY_SEC = 30.0
_UNREACHABLE_HTTP_STATUS = (502, 503, 504)

_queue: queue.PriorityQueue = queue.PriorityQueue()
_delayed: list = []
_pending: set = set()
_running: set = set()
_seq = itertools.count()
_lock = threading.Lock()

_POLL_SEC = 0.5
_BUSY_POLL_SEC = 2.0
_workers: list[threading.Thread] = []
_stop_event: threading.Event | None = None


def _setting(name: str):
    block = getattr(getattr(config, "content_search", None), "session_ingest", None)
    return getattr(block, name, _DEFAULTS[name])


def enabled() -> bool:
    """Ingest is on while the workers run; startup() starts them only with Content Search enabled."""
    return _alive()


def _alive() -> bool:
    return any(w.is_alive() for w in _workers)


def start() -> bool:
    """Start `max_inflight` ingest workers; False if disabled or already running."""
    global _workers, _stop_event
    if not _setting("enabled"):
        logger.info("[ingest] disabled by content_search.session_ingest.enabled")
        return False
    count = int(_setting("max_inflight"))
    with _lock:
        if _alive():
            return False
        _stop_event = threading.Event()
        _workers = [
            threading.Thread(target=_run, args=(_stop_event,), name=f"session-ingest-{i}", daemon=True)
            for i in range(count)
        ]
        for worker in _workers:
            worker.start()
    logger.info(f"[ingest] {count} worker(s) started")
    return True


def stop(timeout: float = 5.0) -> None:
    """Stop taking jobs and wait up to `timeout` for current ones; queued jobs stay queued."""
    global _workers, _stop_event
    with _lock:
        workers, stop_event = _workers, _stop_event
        _workers, _stop_event = [], None
    if not workers:
        return
    stop_event.set()
    deadline = time.monotonic() + timeout
    for worker in workers:
        worker.join(max(0.0, deadline - time.monotonic()))
    busy = [w.name for w in workers if w.is_alive()]
    if busy:
        logger.warning(f"[ingest] {', '.join(busy)} still busy after {timeout}s; they exit with the process")
    else:
        logger.info("[ingest] workers stopped")


def on_stage_done(session_id: str, stage: str) -> None:
    artifact = _STAGE_ARTIFACT.get(stage)
    if artifact is not None:
        enqueue(session_id, artifact)


def enqueue(session_id: str, artifact: str) -> bool:
    """Queue one artifact once pending writes have landed. Best-effort: True if newly queued."""
    if artifact not in ARTIFACTS:
        raise ValueError(f"unknown artifact: {artifact}")
    if not enabled() or not _setting(artifact):
        return False
    try:
        StorageManager.wait_idle()
        key = (session_id, artifact)
        with _lock:
            if key in _pending:
                return False
            if SessionStore.set_ingest(
                session_id, artifact, status="queued", error=None, reason=None, attempts=0
            ) is None:
                return False
            _pending.add(key)
            _queue.put((ARTIFACTS[artifact][1], next(_seq), session_id, artifact, 0))
    except Exception:
        logger.warning(f"[ingest] {session_id} {artifact}: enqueue failed", exc_info=True)
        return False
    logger.info(f"[ingest] {session_id} {artifact} queued")
    return True


def enqueue_missing(session_id: str, recheck_ready: bool = False) -> list[str]:
    """Safety net: queue each artifact whose stage is done but which is not ingested or on its way.

    With `recheck_ready`, ingested artifacts are queued too: the worker confirms
    Content Search still has them and re-ingests them if it does not.
    """
    if not enabled():
        return []
    try:
        state = SessionStore.get(session_id)
    except Exception:
        logger.warning(f"[ingest] {session_id}: safety net could not read session", exc_info=True)
        return []
    if state is None:
        return []
    stages = state.get("stages") or {}
    ingest = state.get("ingest") or {}
    queued = []
    for artifact, (stage, _) in ARTIFACTS.items():
        if stages.get(stage) != "done":
            continue
        status = (ingest.get(artifact) or {}).get("status")
        if status in _ACTIVE_STATUSES and not (recheck_ready and status == "ready"):
            continue
        if enqueue(session_id, artifact):
            queued.append(artifact)
    return queued


def recover_after_restart() -> list[tuple[str, str]]:
    """Re-queue the jobs a previous run left queued or in progress."""
    if not enabled():
        return []
    try:
        states = SessionStore.list_all(ingested_only=True)
    except Exception:
        logger.warning("[ingest] restart recovery could not read sessions", exc_info=True)
        return []
    recovered = []
    for state in states:
        for artifact, entry in (state.get("ingest") or {}).items():
            if artifact not in ARTIFACTS or (entry or {}).get("status") not in ("queued", "in_progress"):
                continue
            if enqueue(state["session_id"], artifact):
                recovered.append((state["session_id"], artifact))
    if recovered:
        logger.info(f"[ingest] re-queued {len(recovered)} job(s) left over from the last run")
    return recovered


def ingest_status(state: dict) -> dict:
    """Per-artifact ingest status of one session, plus the session-level roll-up."""
    ingest = state.get("ingest") or {}
    artifacts = {
        artifact: ingest.get(artifact) or _not_queued(state, stage)
        for artifact, (stage, _) in ARTIFACTS.items() if _setting(artifact)
    }
    return {
        "session_id": state["session_id"],
        "enabled": enabled(),
        "status": _aggregate(list(artifacts.values())),
        "artifacts": artifacts,
    }


def _not_queued(state: dict, stage: str) -> dict:
    """An artifact never queued: still to come, or never coming (so a poller can stop)."""
    stage_status = (state.get("stages") or {}).get(stage)
    if stage_status == "skipped":
        return {"status": "skipped", "reason": "stage not run"}
    if stage_status in ("failed", "interrupted"):
        return {"status": "skipped", "reason": "stage failed"}
    if state.get("state") in TERMINAL_SESSION_STATES:
        return {"status": "skipped", "reason": "not produced"}
    return {"status": "pending"}


def _aggregate(entries: list[dict]) -> str:
    statuses = [e.get("status") for e in entries]
    if any(s in ("queued", "in_progress") for s in statuses):
        return "in_progress"
    if "failed" in statuses:
        return "failed"
    if any(e.get("sha256") for e in entries):
        return "ready"
    if statuses and all(s == "skipped" for s in statuses):
        return "skipped"
    return "pending"


def is_ingesting(state: dict) -> bool:
    return any((e or {}).get("status") == "in_progress" for e in (state.get("ingest") or {}).values())


def delete_indexed(session_id: str, state: dict) -> bool:
    """Remove the session from Content Search; True if something was removed.

    Raises when the session has ingest records and Content Search cannot confirm
    the removal, so its transcript is not left searchable after the session is gone.
    """
    has_records = bool(state.get("ingest"))
    if not (has_records or enabled()):
        return False
    try:
        return ContentSearchClient().delete_session(session_id)
    except Exception:
        if has_records:
            raise
        logger.warning(f"[ingest] {session_id}: Content Search cleanup failed", exc_info=True)
        return False


def next_job(timeout: float | None = None) -> tuple[str, str, int] | None:
    """Next (session_id, artifact, attempt) for the worker, transcripts first; None on timeout."""
    try:
        _, _, session_id, artifact, attempt = _queue.get(timeout=timeout)
    except queue.Empty:
        return None
    with _lock:
        _pending.discard((session_id, artifact))
    return session_id, artifact, attempt


def _retry_later(session_id: str, artifact: str, attempt: int, delay: float, **fields) -> None:
    """Line the job up again after `delay`; `fields`, when given, also mark it queued."""
    key = (session_id, artifact)
    with _lock:
        if key in _pending:
            return
        if fields:
            SessionStore.set_ingest(session_id, artifact, status="queued", **fields)
        _pending.add(key)
        heapq.heappush(_delayed, (time.monotonic() + delay, next(_seq), session_id, artifact, attempt))


def _release_due() -> None:
    now = time.monotonic()
    with _lock:
        while _delayed and _delayed[0][0] <= now:
            _, _, session_id, artifact, attempt = heapq.heappop(_delayed)
            _queue.put((ARTIFACTS[artifact][1], next(_seq), session_id, artifact, attempt))


def _run(stop_event: threading.Event) -> None:
    while not stop_event.is_set():
        _release_due()
        if _should_defer():
            stop_event.wait(_BUSY_POLL_SEC)
            continue
        job = next_job(timeout=_POLL_SEC)
        if job is None:
            continue
        session_id, artifact, attempt = job
        key = (session_id, artifact)
        with _lock:
            claimed = key not in _running
            if claimed:
                _running.add(key)
        if not claimed:
            _retry_later(session_id, artifact, attempt, _POLL_SEC)
            continue
        try:
            _process(session_id, artifact, stop_event)
        except _Interrupted:
            logger.info(f"[ingest] {session_id} {artifact} abandoned: worker stopping")
        except Exception as e:
            try:
                _on_failure(session_id, artifact, attempt, e)
            except Exception:
                logger.warning(f"[ingest] {session_id} {artifact}: could not record failure",
                               exc_info=True)
        finally:
            with _lock:
                _running.discard(key)


def _should_defer() -> bool:
    return ((_setting("defer_while_text_gen_busy") and _text_gen_busy())
            or (_setting("defer_while_asr_busy") and _asr_busy()))


def _text_gen_busy() -> bool:
    try:
        from model_manager import ModelManager
        return ModelManager.instance().text_gen().busy
    except Exception:
        logger.debug("[ingest] could not read text_gen load", exc_info=True)
        return False


def _asr_busy() -> bool:
    """A live transcription idles between chunks, so an open transcribe stage counts as busy."""
    if is_stage_open(FEATURE_STAGE["asr"]):
        return True
    try:
        from model_manager import ModelManager
        return ModelManager.instance().asr().busy
    except Exception:
        logger.debug("[ingest] could not read asr load", exc_info=True)
        return False


def _on_failure(session_id: str, artifact: str, attempt: int, exc: Exception) -> None:
    if _unreachable(exc):
        logger.warning(f"[ingest] {session_id} {artifact}: Content Search unreachable ({exc}); "
                       f"retrying in {_UNREACHABLE_RETRY_SEC}s")
        _retry_later(session_id, artifact, attempt, _UNREACHABLE_RETRY_SEC,
                     reason="content search unreachable")
        return
    if attempt < int(_setting("retries")):
        delay = _BACKOFF_BASE_SEC * 2 ** attempt
        logger.warning(f"[ingest] {session_id} {artifact} attempt {attempt + 1} failed ({exc}); "
                       f"retrying in {delay}s")
        _retry_later(session_id, artifact, attempt + 1, delay,
                     error=str(exc), attempts=attempt + 1)
        return
    logger.error(f"[ingest] {session_id} {artifact} failed after {attempt + 1} attempts",
                 exc_info=exc)
    SessionStore.set_ingest(session_id, artifact, status="failed", error=str(exc),
                            attempts=attempt + 1)


def _unreachable(exc: Exception) -> bool:
    if isinstance(exc, requests.ConnectionError):
        return True
    response = getattr(exc, "response", None)
    return (isinstance(exc, requests.HTTPError) and response is not None
            and response.status_code in _UNREACHABLE_HTTP_STATUS)


class _Interrupted(Exception):
    pass


def _process(session_id: str, artifact: str, stop_event: threading.Event) -> None:
    """Ingest one artifact into Content Search; raising marks it failed."""
    state = SessionStore.get(session_id)
    if state is None:
        return
    indexed_sha = ((state.get("ingest") or {}).get(artifact) or {}).get("sha256")
    SessionStore.set_ingest(session_id, artifact, status="in_progress", error=None, reason=None)

    try:
        data = _ARTIFACT_PATH[artifact](session_id).read_bytes()
    except FileNotFoundError:
        _skip(session_id, artifact, "missing")
        return
    text = data.decode("utf-8", errors="replace")
    if not text.strip():
        _skip(session_id, artifact, "empty")
        return
    digest = hashlib.sha256(data).hexdigest()
    client = ContentSearchClient()
    if digest == indexed_sha and _still_indexed(client, session_id, artifact, digest):
        _skip(session_id, artifact, "unchanged")
        return

    SessionStore.set_ingest(session_id, artifact, sha256=None, task_id=None)
    task_id = client.ingest_session_artifact(session_id, artifact, text, _meta(state, artifact))
    if task_id is None:
        _skip(session_id, artifact, "already_exists")
        return
    SessionStore.set_ingest(session_id, artifact, task_id=task_id)
    logger.info(f"[ingest] {session_id} {artifact} submitted as task {task_id}")

    task = _await_task(client, task_id, stop_event)
    if task.get("status") == "FAILED":
        raise ContentSearchError(_task_error(task))
    SessionStore.set_ingest(
        session_id, artifact, status="ready", sha256=digest, ingested_at=_now_iso()
    )
    logger.info(f"[ingest] {session_id} {artifact} ready")


def _skip(session_id: str, artifact: str, reason: str) -> None:
    SessionStore.set_ingest(session_id, artifact, status="skipped", reason=reason)
    logger.info(f"[ingest] {session_id} {artifact} skipped: {reason}")


def _still_indexed(client: ContentSearchClient, session_id: str, artifact: str, digest: str) -> bool:
    """Whether Content Search still holds exactly this content, indexed, for the artifact."""
    held = client.session_artifacts(session_id).get(artifact) or {}
    if held.get("sha256") == digest and held.get("indexed"):
        return True
    logger.info(f"[ingest] {session_id} {artifact} is no longer indexed in Content Search; re-ingesting")
    return False


def _meta(state: dict, artifact: str) -> dict:
    return {
        "source": "class-session",
        "session_id": state["session_id"],
        "session_name": state.get("session_name"),
        "project": RuntimeConfig.get_section("Project").get("name"),
        "artifact": artifact,
        "tags": state.get("tags") or [],
        "ingested_at": _now_iso(),
    }


def _await_task(client: ContentSearchClient, task_id: str, stop_event: threading.Event) -> dict:
    deadline = time.monotonic() + _TASK_TIMEOUT_SEC
    while True:
        task = client.get_task(task_id)
        if task.get("status") in ("COMPLETED", "FAILED"):
            return task
        if time.monotonic() >= deadline:
            raise TimeoutError(f"task {task_id} not finished after {_TASK_TIMEOUT_SEC}s")
        if stop_event.wait(_TASK_POLL_SEC):
            raise _Interrupted()


def _task_error(task: dict) -> str:
    result = task.get("result")
    if isinstance(result, dict):
        detail = result.get("error") or result.get("message")
        if detail:
            return str(detail)
    return f"task {task.get('task_id')} failed"
