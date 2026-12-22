#
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
#

"""Class-session transcripts and summaries pushed by the Smart Classroom app.

Each artifact lives at a fixed key, class-sessions/<session_id>/<file>, so a
re-processed session replaces its earlier index instead of adding to it.

An artifact whose bytes are already indexed as another file (another session's
artifact or an upload) is not indexed twice: the session is attached to that
file. Its FileAsset.meta["linked_sessions"] keeps the artifact's metadata by
key, and its vectors list the sessions in linked_session_ids / linked_tags,
which searches on session_id / tags also match. A file removed while sessions
are attached is handed over to the first of them: same vectors, new key and
metadata.
"""

import asyncio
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
LINKS = "linked_sessions"

# Serializes the read-modify-write of links and the index updates that follow.
_links_lock = asyncio.Lock()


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


def _links(asset: FileAsset) -> dict:
    return dict((asset.meta or {}).get(LINKS) or {})


def _set_links(asset: FileAsset, links: dict) -> None:
    meta = {k: v for k, v in (asset.meta or {}).items() if k != LINKS}
    if links:
        meta[LINKS] = links
    asset.meta = meta


def _link_fields(links: dict) -> dict:
    """Vector metadata naming the sessions attached to a file (see lance_client._LINKED_KEYS)."""
    return {
        "linked_session_ids": sorted({m["session_id"] for m in links.values()}),
        "linked_tags": sorted({t for m in links.values() for t in m.get("tags") or [] if isinstance(t, str)}),
    }


def _attached_to(db: Session, key: str) -> list[FileAsset]:
    return db.query(FileAsset).filter(
        func.json_extract(FileAsset.meta, f'$.{LINKS}."{key}"').isnot(None)
    ).all()


async def _sync_links(asset: FileAsset) -> int:
    """Write the asset's attached sessions into its vectors; returns how many vectors it has."""
    result = await search_service.update_meta(asset.file_path, asset.bucket_name, meta=_link_fields(_links(asset)))
    if "error" in result:
        raise RuntimeError(f"could not update the index of {asset.file_path}: {result['error']}")
    return result.get("updated", 0)


async def _attach(db: Session, owner: FileAsset, key: str, asset_meta: dict, payload: dict) -> dict | None:
    """Let `owner`'s index answer for the artifact at `key` too; returns a COMPLETED task.

    None when `owner` has no vectors to attach to.
    """
    latest = db.query(AITask).filter(
        func.json_extract(AITask.payload, "$.file_hash") == owner.file_hash
    ).order_by(AITask.created_at.desc()).first()
    if latest is not None and latest.status in _ACTIVE_STATUSES:
        raise SessionBusy(f"identical content in {owner.file_path} is still being indexed")

    links = _links(owner)
    _set_links(owner, {**links, key: asset_meta})
    if not await _sync_links(owner):
        _set_links(owner, links)
        return None
    # No file_hash: upload dedupe and the files list find a file's own task by it.
    link_payload = {k: v for k, v in payload.items() if k != "file_hash"}
    task = task_crud.create_task(db, SESSION_ARTIFACT_TASK, {**link_payload, "linked_to": owner.file_path},
                                 status=TaskStatus.COMPLETED)
    logger.info(f"[session-ingest] {payload['session_id']} {payload['artifact']} attached to {owner.file_path}")
    return {"task_id": str(task.id), "status": task.status, "linked_to": owner.file_path}


async def _detach(db: Session, key: str, keep_hash: str | None = None) -> int:
    """Take the artifact at `key` off the files it is attached to, except one holding `keep_hash`."""
    assets = [asset for asset in _attached_to(db, key) if asset.file_hash != keep_hash]
    for asset in assets:
        links = _links(asset)
        links.pop(key)
        _set_links(asset, links)
        await _sync_links(asset)
    return len(assets)


async def _hand_over(db: Session, asset: FileAsset) -> bool:
    """Give a file about to be removed to the first session attached to it; False if none is.

    Its bytes are copied to that session's key and its vectors move there with
    that session's metadata, so the session stays searchable without re-indexing.
    """
    links = _links(asset)
    if not links:
        return False
    key, meta = next(iter(links.items()))
    rest = {k: v for k, v in links.items() if k != key}
    file_name, content_type = ARTIFACT_FILES[meta["artifact"]]
    bucket = storage_service.bucket

    data = await storage_service.get_file_content(asset.file_path, asset.bucket_name)
    storage_service.put_bytes(key, data, content_type=content_type)
    result = await search_service.update_meta(
        asset.file_path, asset.bucket_name,
        meta={**meta, **_link_fields(rest), "file_name": file_name},
        remove=[k for k in (asset.meta or {}) if k != LINKS],
        new_file_path=key, new_bucket_name=bucket,
    )
    if "error" in result:
        storage_service.delete_file(key, missing_ok=True)
        raise RuntimeError(f"could not hand {asset.file_path} over to {key}: {result['error']}")

    logger.info(f"[session-ingest] {asset.file_path} handed over to {meta['session_id']} {meta['artifact']}")
    asset.file_path, asset.file_name, asset.content_type, asset.bucket_name = key, file_name, content_type, bucket
    asset.meta = {**meta, **({LINKS: rest} if rest else {})}
    return True


async def hand_over(db: Session, file_hash: str, file_path: str) -> bool:
    """Before the stored file `file_path` is deleted, give it to a class session attached to it.

    True when handed over: the FileAsset row and the vectors then belong to that session.
    """
    async with _links_lock:
        asset = db.query(FileAsset).filter(
            FileAsset.file_hash == file_hash, FileAsset.file_path == file_path
        ).first()
        if asset is None or not await _hand_over(db, asset):
            return False
        db.commit()
        return True


async def ingest(
    db: Session,
    background_tasks: BackgroundTasks,
    session_id: str,
    artifact: str,
    text: str,
    meta: dict,
) -> dict:
    """Store the artifact at its fixed key and index it, unless its content is indexed already.

    Content is hashed like an upload (SHA-256 of the bytes). Already indexed at
    this key: the upload's 40901 "already exists". Indexed as another file: the
    session is attached to it and a COMPLETED task is returned. Stored as another
    file but not indexed: this artifact takes that file's row over. Otherwise
    returns the queued `{task_id, status}`.
    """
    async with _links_lock:
        return await _ingest(db, background_tasks, session_id, artifact, text, meta)


async def _ingest(
    db: Session,
    background_tasks: BackgroundTasks,
    session_id: str,
    artifact: str,
    text: str,
    meta: dict,
) -> dict:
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

    await _detach(db, key, keep_hash=file_hash)
    existing = db.query(FileAsset).filter(
        or_(FileAsset.file_path == key, FileAsset.file_hash == file_hash)
    ).all()
    for asset in [a for a in existing if a.file_hash != file_hash]:
        if await _hand_over(db, asset):
            existing.remove(asset)
    db.commit()

    taken_over, links = None, {}
    duplicate = AssetService._find_existing_asset(db, file_hash)
    if duplicate is not None:
        stale = [asset for asset in existing if asset.file_hash != file_hash]
        if stale:
            await _drop_index(key, bucket)
            for asset in stale:
                db.delete(asset)
                existing.remove(asset)
            db.commit()
        if duplicate.file_path == key:
            if await search_service.is_indexed(key, bucket_name=duplicate.bucket_name):
                logger.info(f"[session-ingest] {session_id} {artifact} already indexed, not re-indexed")
                return AssetService._handle_deduplication_policy(db, duplicate, file_hash)
            links = _links(duplicate)
            logger.info(f"[session-ingest] {session_id} {artifact} lost its index; re-indexing")
        else:
            storage_service.delete_file(key, missing_ok=True)
            attached = await _attach(db, duplicate, key, asset_meta, payload)
            if attached is not None:
                return attached
            taken_over, links = duplicate.file_path, _links(duplicate)
            logger.info(f"[session-ingest] {taken_over} is not indexed; {session_id} {artifact} takes it over")
            # Also stops a pending legacy ChromaDB import from indexing the old path later.
            dropped = await search_service.delete_file_index(taken_over, bucket_name=duplicate.bucket_name)
            if "error" in dropped:
                raise RuntimeError(f"could not release the index of {taken_over}: {dropped['error']}")

    row_meta = asset_meta
    if links:
        row_meta = {**asset_meta, LINKS: links}
        payload = {**payload, "meta": {**asset_meta, **_link_fields(links)}}
    storage_service.put_bytes(key, data, content_type=content_type)
    await _drop_index(key, bucket)
    for asset in existing:
        db.delete(asset)
    if taken_over:
        db.query(AITask).filter(
            func.json_extract(AITask.payload, "$.file_key") == taken_over
        ).delete(synchronize_session=False)
    db.flush()
    db.add(FileAsset(
        file_hash=file_hash,
        file_name=file_name,
        file_path=key,
        bucket_name=bucket,
        content_type=content_type,
        size_bytes=len(data),
        meta=row_meta,
    ))
    task = task_crud.create_task(db, SESSION_ARTIFACT_TASK, payload, status=TaskStatus.QUEUED)
    background_tasks.add_task(task_service.execute_worker_logic, str(task.id))
    if taken_over:
        storage_service.delete_file(taken_over, missing_ok=True)
    logger.info(f"[session-ingest] {session_id} {artifact} queued as task {task.id}")
    return {"task_id": str(task.id), "status": task.status}


async def artifact_status(db: Session, session_id: str) -> dict:
    """`{artifact: {sha256, indexed}}` for each artifact Content Search holds of the session.

    An artifact attached to another file reports that file.
    """
    status = {}
    for artifact in ARTIFACT_FILES:
        key = object_key(session_id, artifact)
        asset = db.query(FileAsset).filter(FileAsset.file_path == key).first()
        asset = asset or next(iter(_attached_to(db, key)), None)
        if asset is not None:
            status[artifact] = {
                "sha256": asset.file_hash,
                "indexed": await search_service.is_indexed(asset.file_path, bucket_name=asset.bucket_name),
            }
    return status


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

    An artifact other sessions are attached to is handed over to one of them
    instead, and the session is taken off files it is attached to. None when
    Content Search holds nothing for the session. Raises SessionBusy while an
    ingest is queued or running: it would re-create the index right after.
    """
    async with _links_lock:
        return await _delete_session(db, session_id)


async def _delete_session(db: Session, session_id: str) -> dict | None:
    if pending_sessions(db, [session_id]):
        raise SessionBusy(f"session {session_id} is still being indexed")

    assets = db.query(FileAsset).filter(
        FileAsset.file_path.startswith(session_prefix(session_id) + "/", autoescape=True)
    ).all()
    handed_over = [asset for asset in assets if await _hand_over(db, asset)]
    assets = [asset for asset in assets if asset not in handed_over]
    links_removed = 0
    for artifact in ARTIFACT_FILES:
        links_removed += await _detach(db, object_key(session_id, artifact))
    db.commit()

    removed = await search_service.delete_by_meta(
        {"session_id": session_id, "source": [SOURCE, TOPIC_SOURCE]}
    )
    if "error" in removed:
        raise RuntimeError(f"could not remove the session's vectors: {removed['error']}")
    vectors_deleted = len(removed.get("removed_ids") or [])

    files_deleted = storage_service.delete_directory(session_prefix(session_id))
    for asset in assets:
        db.delete(asset)
    tasks_deleted = _session_tasks(db, session_id).delete(synchronize_session=False)
    db.commit()

    if not (vectors_deleted or files_deleted or assets or tasks_deleted or handed_over or links_removed):
        return None
    logger.info(
        f"[session-ingest] {session_id} deleted: {vectors_deleted} vectors, {files_deleted} files, "
        f"{len(assets)} assets, {tasks_deleted} tasks, {len(handed_over)} handed over, "
        f"{links_removed} links"
    )
    return {
        "session_id": session_id,
        "vectors_deleted": vectors_deleted,
        "files_deleted": files_deleted,
        "assets_deleted": len(assets),
        "tasks_deleted": tasks_deleted,
        "assets_handed_over": len(handed_over),
        "links_removed": links_removed,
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
