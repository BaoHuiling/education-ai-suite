#
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
#

"""Class-session transcripts and summaries pushed by the Smart Classroom app.

Each artifact lives at a fixed key, class-sessions/<session_id>/<file>, so a
re-processed session replaces its earlier index instead of adding to it.
"""

import hashlib
import logging
import os
import re

from fastapi import BackgroundTasks
from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session

from utils.asset_service import AssetService
from utils.core_models import AITask, FileAsset
from utils.crud_task import task_crud
from utils.schemas_task import TaskStatus
from utils.search_service import search_service
from utils.storage_service import storage_service
from utils.task_service import SESSION_ARTIFACT_TASK, task_service

logger = logging.getLogger(__name__)

SESSION_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
_SESSION_ID_RE = re.compile(SESSION_ID_PATTERN)

SOURCE = "class-session"
TOPIC_SOURCE = "topic-search"
ARTIFACT_FILES = {
    "transcript": ("transcript.txt", "text/plain"),
    "summary": ("summary.md", "text/markdown"),
}
_ACTIVE_STATUSES = (TaskStatus.QUEUED.value, TaskStatus.PROCESSING.value)


class SessionBusy(Exception):
    """The session still has an ingest queued or running."""


def is_valid_session_id(session_id) -> bool:
    return isinstance(session_id, str) and bool(_SESSION_ID_RE.match(session_id))


def session_prefix(session_id: str) -> str:
    return f"class-sessions/{session_id}"


def object_key(session_id: str, artifact: str) -> str:
    return f"{session_prefix(session_id)}/{ARTIFACT_FILES[artifact][0]}"


def max_text_bytes() -> int:
    try:
        return int(os.getenv("DOCUMENT_MAX_MB", "100")) * 1024 * 1024
    except ValueError:
        return 100 * 1024 * 1024


def _active_task(db: Session, key: str) -> AITask | None:
    return db.query(AITask).filter(
        AITask.task_type == SESSION_ARTIFACT_TASK,
        AITask.status.in_(_ACTIVE_STATUSES),
        func.json_extract(AITask.payload, "$.file_key") == key,
    ).order_by(AITask.created_at.desc()).first()


async def _drop_index(key: str, bucket: str) -> None:
    if await search_service.check_file_exists(key, bucket_name=bucket):
        result = await search_service.delete_file_index(key, bucket_name=bucket)
        if "error" in result:
            raise RuntimeError(f"could not remove the previous index of {key}: {result['error']}")


async def ingest(
    db: Session,
    background_tasks: BackgroundTasks,
    session_id: str,
    artifact: str,
    text: str,
    meta: dict,
) -> dict:
    """Store the artifact at its fixed key and index it, unless identical content is indexed already.

    Content is hashed like an upload (SHA-256 of the bytes), so a duplicate of any
    indexed file or artifact gets the upload's 40901 "already exists" result and
    no task. Otherwise returns `{task_id, status}`.
    """
    key = object_key(session_id, artifact)
    file_name, content_type = ARTIFACT_FILES[artifact]
    bucket = storage_service.bucket
    data = text.encode("utf-8")
    file_hash = hashlib.sha256(data).hexdigest()
    asset_meta = {
        **meta,
        "source": SOURCE,
        "session_id": session_id,
        "artifact": artifact,
        "type": "document",
    }
    payload = {
        "session_id": session_id,
        "artifact": artifact,
        "file_key": key,
        "bucket_name": bucket,
        "file_hash": file_hash,
        "meta": asset_meta,
    }

    active = _active_task(db, key)
    if active is not None:
        if (active.payload or {}).get("file_hash") == file_hash:
            return {"task_id": str(active.id), "status": active.status}
        raise SessionBusy(f"the {artifact} of session {session_id} is still being indexed")

    existing = db.query(FileAsset).filter(
        or_(FileAsset.file_path == key, FileAsset.file_hash == file_hash)
    ).all()
    duplicate = AssetService._find_existing_asset(db, file_hash)
    if duplicate is not None:
        stale = [asset for asset in existing if asset.file_hash != file_hash]
        if stale:
            await _drop_index(key, bucket)
            storage_service.delete_file(key, missing_ok=True)
            for asset in stale:
                db.delete(asset)
            db.commit()
        logger.info(f"[session-ingest] {session_id} {artifact} already exists as {duplicate.file_path}, not re-indexed")
        return AssetService._handle_deduplication_policy(db, duplicate, file_hash)

    storage_service.put_bytes(key, data, content_type=content_type)
    await _drop_index(key, bucket)
    for asset in existing:
        db.delete(asset)
    db.flush()
    db.add(FileAsset(
        file_hash=file_hash,
        file_name=file_name,
        file_path=key,
        bucket_name=bucket,
        content_type=content_type,
        size_bytes=len(data),
        meta=asset_meta,
    ))
    task = task_crud.create_task(db, SESSION_ARTIFACT_TASK, payload, status=TaskStatus.QUEUED)
    background_tasks.add_task(task_service.execute_worker_logic, str(task.id))
    logger.info(f"[session-ingest] {session_id} {artifact} queued as task {task.id}")
    return {"task_id": str(task.id), "status": task.status}


def pending_sessions(db: Session, session_ids: list[str] | None = None) -> list[str]:
    """Sessions with a transcript/summary ingest queued or running, optionally limited to `session_ids`."""
    sid = func.json_extract(AITask.payload, "$.session_id")
    query = db.query(sid).filter(
        AITask.task_type == SESSION_ARTIFACT_TASK,
        AITask.status.in_(_ACTIVE_STATUSES),
    )
    if session_ids is not None:
        query = query.filter(sid.in_(list(session_ids)))
    return sorted({row[0] for row in query.distinct() if row[0]})


def _session_tasks(db: Session, session_id: str):
    sid = func.json_extract(AITask.payload, "$.session_id")
    meta_sid = func.json_extract(AITask.payload, "$.meta.session_id")
    meta_source = func.json_extract(AITask.payload, "$.meta.source")
    return db.query(AITask).filter(or_(
        and_(AITask.task_type == SESSION_ARTIFACT_TASK, sid == session_id),
        and_(meta_sid == session_id, meta_source == TOPIC_SOURCE),
    ))


async def delete_session(db: Session, session_id: str) -> dict | None:
    """Remove the session's stored artifacts, their vectors and topic vectors, file_assets rows and tasks.

    None when Content Search holds nothing for the session. Raises SessionBusy
    while an ingest is queued or running: it would re-create the index right after.
    """
    if pending_sessions(db, [session_id]):
        raise SessionBusy(f"session {session_id} is still being indexed")

    removed = await search_service.delete_by_meta(
        {"session_id": session_id, "source": [SOURCE, TOPIC_SOURCE]}
    )
    if "error" in removed:
        raise RuntimeError(f"could not remove the session's vectors: {removed['error']}")
    vectors_deleted = len(removed.get("removed_ids") or [])

    files_deleted = storage_service.delete_directory(session_prefix(session_id))
    assets = db.query(FileAsset).filter(
        FileAsset.file_path.startswith(session_prefix(session_id) + "/", autoescape=True)
    ).all()
    for asset in assets:
        db.delete(asset)
    tasks_deleted = _session_tasks(db, session_id).delete(synchronize_session=False)
    db.commit()

    if not (vectors_deleted or files_deleted or assets or tasks_deleted):
        return None
    logger.info(
        f"[session-ingest] {session_id} deleted: {vectors_deleted} vectors, {files_deleted} files, "
        f"{len(assets)} assets, {tasks_deleted} tasks"
    )
    return {
        "session_id": session_id,
        "vectors_deleted": vectors_deleted,
        "files_deleted": files_deleted,
        "assets_deleted": len(assets),
        "tasks_deleted": tasks_deleted,
    }


async def delete_topics(session_id: str) -> int:
    """Remove a session's topic-search vectors so re-segmentation does not duplicate them."""
    removed = await search_service.delete_by_meta({"session_id": session_id, "source": TOPIC_SOURCE})
    if "error" in removed:
        raise RuntimeError(f"could not remove the session's topics: {removed['error']}")
    return len(removed.get("removed_ids") or [])


def fail_interrupted_tasks(db: Session) -> int:
    """Background tasks die with the process, so any still queued or running at startup never finish."""
    count = db.query(AITask).filter(
        AITask.task_type == SESSION_ARTIFACT_TASK,
        AITask.status.in_(_ACTIVE_STATUSES),
    ).update(
        {AITask.status: TaskStatus.FAILED.value,
         AITask.result: {"error": "interrupted by a Content Search restart"}},
        synchronize_session=False,
    )
    db.commit()
    if count:
        logger.info(f"[session-ingest] marked {count} interrupted task(s) failed")
    return count
