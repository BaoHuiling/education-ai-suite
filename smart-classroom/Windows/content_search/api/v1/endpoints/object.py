#
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
#

import os
import shutil
import urllib.parse
import mimetypes
import json
import logging
from fastapi import APIRouter, Depends, HTTPException, File, UploadFile, BackgroundTasks, Form, Request, Path
from fastapi.responses import StreamingResponse, Response
from sqlalchemy.orm import Session
from sqlalchemy import bindparam, text
import re
from utils import meta_filter
from utils.database import get_db
from utils.task_service import SESSION_ARTIFACT_TASK, task_service
from utils.storage_service import storage_service
from utils.asset_service import asset_service
from utils.search_service import search_service
from utils import session_artifact_service
from utils.session_artifact_service import SESSION_ID_PATTERN, SessionBusy
from utils.schemas_task import TaskStatus
from utils.core_responses import BizCode, resp_200, fail_task_not_found, fail_process_failed, fail_processing
from pydantic import BaseModel, Field
from typing import Annotated, Literal, Optional, Dict, Any, List

logger = logging.getLogger(__name__)

router = APIRouter()

SessionIdPath = Annotated[str, Path(pattern=SESSION_ID_PATTERN)]

@router.post("/upload")
async def upload_video(
    background_tasks: BackgroundTasks, 
    file: UploadFile = File(...), 
    db: Session = Depends(get_db)
):
    result = await asset_service.process_simple_upload(
        db=db,
        file=file,
        background_tasks=background_tasks
    )
    return resp_200(data=result)

@router.post("/ingest")
async def ingest_existing_file(
    payload: dict,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db)
):
    file_key = payload.get("file_key")
    if not file_key:
        return resp_200(code=40000, message="file_key is required")

    bucket_name = payload.get("bucket_name", "content-search")

    meta = payload.get("meta", {})
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except:
            meta = {"raw_info": meta}

    storage_payload = {
        "file_key": file_key,
        "bucket_name": bucket_name,
        "meta": meta,
        "vs_options": {
            "prompt": payload.get("prompt"),
            "chunk_duration_s": payload.get("chunk_duration")
        }
    }

    result = await task_service.handle_file_ingest(db, storage_payload, background_tasks)

    return resp_200(
        data={
            "task_id": str(result["task_id"]),
            "status": result["status"],
            "file_key": file_key
        },
        message="Ingestion process started for existing file"
    )

class IngestTextRequest(BaseModel):
    text: Optional[str] = None
    bucket_name: Optional[str] = "content-search"
    file_key: Optional[str] = None
    meta: Dict[str, Any] = Field(default_factory=dict)

@router.post("/ingest-text")
async def ingest_raw_text(
    request: IngestTextRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db)
):

    result = await task_service.handle_text_ingest(
        db,
        request.model_dump(), 
        background_tasks
    )

    return resp_200(
        data={
            "task_id": str(result["task_id"]),
            "status": result["status"]
        },
        message="Text ingestion task created successfully"
    )


class SessionArtifactRequest(BaseModel):
    session_id: str = Field(pattern=SESSION_ID_PATTERN)
    artifact: Literal["transcript", "summary"]
    text: str
    meta: Dict[str, Any] = Field(default_factory=dict)


@router.post("/ingest-session-artifact")
async def ingest_session_artifact(
    request: SessionArtifactRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db)
):
    """Index a class session's transcript or summary, replacing what an earlier run of it indexed."""
    if not request.text.strip():
        return resp_200(code=BizCode.BAD_REQUEST, message="'text' must not be empty")
    if len(request.text.encode("utf-8")) > session_artifact_service.max_text_bytes():
        return resp_200(code=BizCode.BAD_REQUEST, message="'text' exceeds the document size limit")
    try:
        result = await session_artifact_service.ingest(
            db, background_tasks, request.session_id, request.artifact, request.text, request.meta
        )
    except SessionBusy as e:
        return resp_200(code=BizCode.INDEXING_PENDING, message=str(e))
    return resp_200(data=result, message="Session artifact ingestion task created")


@router.delete("/sessions/{session_id}")
async def delete_session_content(session_id: SessionIdPath, db: Session = Depends(get_db)):
    """Remove everything indexed for a class session: artifacts, vectors, topic vectors, rows and tasks."""
    try:
        result = await session_artifact_service.delete_session(db, session_id)
    except SessionBusy as e:
        return resp_200(code=BizCode.INDEXING_PENDING, message=str(e))
    except Exception as e:
        db.rollback()
        logger.error(f"Failed to delete session {session_id}: {e}")
        return resp_200(**fail_process_failed(str(e)))
    if result is None:
        raise HTTPException(status_code=404, detail=f"Nothing indexed for session {session_id}")
    return resp_200(data=result, message="Session content deleted")


@router.delete("/sessions/{session_id}/topics")
async def delete_session_topics(session_id: SessionIdPath):
    """Remove a session's topic-search vectors ahead of re-ingesting its topics."""
    try:
        deleted = await session_artifact_service.delete_topics(session_id)
    except Exception as e:
        logger.error(f"Failed to delete topics of session {session_id}: {e}")
        return resp_200(**fail_process_failed(str(e)))
    return resp_200(data={"session_id": session_id, "vectors_deleted": deleted},
                    message="Session topics deleted")


@router.get("/sessions/{session_id}/artifacts")
async def session_artifact_status(session_id: SessionIdPath, db: Session = Depends(get_db)):
    """The content hash of each transcript/summary held for a class session, and whether it is indexed."""
    try:
        artifacts = await session_artifact_service.artifact_status(db, session_id)
    except Exception as e:
        logger.error(f"Failed to read the index state of session {session_id}: {e}")
        return resp_200(**fail_process_failed(str(e)))
    return resp_200(data={"session_id": session_id, "artifacts": artifacts}, message="Session artifacts")

@router.post("/upload-ingest")
async def upload_file_with_ingest(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    meta: str = Form(None),
    prompt: str = Form(None),
    chunk_duration: int = Form(None),
    db: Session = Depends(get_db)
):
    meta_data = asset_service.parse_meta(meta)

    result = await asset_service.process_upload_and_ingest(
        db, file, background_tasks,
        meta=meta_data,
        prompt=prompt,
        chunk_duration=chunk_duration
    )
    return resp_200(data=result)

class IngestPathRequest(BaseModel):
    path: str
    meta: Dict[str, Any] = Field(default_factory=dict)
    prompt: Optional[str] = None
    chunk_duration: Optional[int] = None


# Set by the Electron process manager when it spawns the backend (inherited by
# content_search through main.py -> start_services.py). Browser deployments never
# set it, so path ingest does not exist there.
_PATH_INGEST_ENV = "CS_ENABLE_PATH_INGEST"


def _path_ingest_enabled() -> bool:
    return os.environ.get(_PATH_INGEST_ENV, "").strip().lower() in {"1", "true", "yes"}


@router.post("/ingest-path")
async def ingest_local_path(
    payload: IngestPathRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db)
):
    """Ingest a file that already exists on this machine, by absolute path.

    Used by the Electron desktop app, which runs alongside this service and can pass
    a real path, avoiding a multipart upload of potentially multi-GB media over
    localhost HTTP. The file is copied into the object store, so the user's original
    is never touched by later cleanup/delete operations.

    Only enabled when the backend was started by the desktop app (see
    ``_PATH_INGEST_ENV``). A peer-address check cannot gate this: every request
    arrives through the UI's reverse proxy, so the peer is always 127.0.0.1.
    """
    if not _path_ingest_enabled():
        client_host = request.client.host if request.client else None
        logger.warning(f"Rejected /ingest-path (disabled outside the desktop app) from {client_host}")
        return resp_200(
            code=40300,
            message="Path-based ingest is only available when the backend is started by the desktop app."
        )

    if not payload.path or not payload.path.strip():
        return resp_200(code=40000, message="path is required")

    result = await asset_service.process_path_and_ingest(
        db, payload.path.strip(), background_tasks,
        meta=payload.meta or {},
        prompt=payload.prompt,
        chunk_duration=payload.chunk_duration
    )
    return resp_200(data=result)

@router.post("/search")
async def file_search(payload: dict, db: Session = Depends(get_db)):
    result = await task_service.handle_sync_search(db, payload)

    return resp_200(data=result, message="Search completed")

@router.get("/download")
async def download_file(request: Request, file_key: str, inline: bool = False):
    """
    Download or preview a file with HTTP Range support for video streaming
    e.g:
      - GET /download?file_key=runs/run_xxx/raw/video/default/test.mp4  (download)
      - GET /download?file_key=runs/run_xxx/raw/video/default/test.mp4&inline=true  (preview with range support)
    """
    filename = file_key.split('/')[-1]
    content_type, _ = mimetypes.guess_type(filename)
    if not content_type:
        content_type = "application/octet-stream"

    encoded_filename = urllib.parse.quote(filename)
    disposition_type = "inline" if inline else "attachment"

    # Get file size
    try:
        file_size = storage_service.get_file_size(file_key)
    except Exception as e:
        raise HTTPException(status_code=404, detail=f"File not found: {str(e)}")

    # Parse Range header
    range_header = request.headers.get("range")

    if range_header:
        # Parse range like "bytes=0-1023" or "bytes=1024-"
        range_match = re.match(r"bytes=(\d+)-(\d*)", range_header)
        if not range_match:
            raise HTTPException(status_code=416, detail="Invalid range")

        start = int(range_match.group(1))
        end = int(range_match.group(2)) if range_match.group(2) else file_size - 1

        # Validate range
        if start >= file_size or end >= file_size or start > end:
            raise HTTPException(status_code=416, detail="Range not satisfiable")

        content_length = end - start + 1

        # Read the range from file
        file_stream = await storage_service.get_file_stream(file_key)
        file_stream.seek(start)

        def iter_range():
            remaining = content_length
            chunk_size = 8192
            try:
                while remaining > 0:
                    chunk = file_stream.read(min(chunk_size, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    yield chunk
            finally:
                file_stream.close()

        headers = {
            "Content-Range": f"bytes {start}-{end}/{file_size}",
            "Accept-Ranges": "bytes",
            "Content-Length": str(content_length),
            "Content-Disposition": f"{disposition_type}; filename=\"{encoded_filename}\"; filename*=UTF-8''{encoded_filename}",
            "Access-Control-Expose-Headers": "Content-Disposition, Content-Range, Accept-Ranges"
        }

        return StreamingResponse(
            iter_range(),
            status_code=206,
            media_type=content_type,
            headers=headers
        )
    else:
        # No range requested, return full file
        file_stream = await storage_service.get_file_stream(file_key)

        headers = {
            "Accept-Ranges": "bytes",
            "Content-Length": str(file_size),
            "Content-Disposition": f"{disposition_type}; filename=\"{encoded_filename}\"; filename*=UTF-8''{encoded_filename}",
            "Access-Control-Expose-Headers": "Content-Disposition, Accept-Ranges"
        }

        return StreamingResponse(
            file_stream,
            media_type=content_type,
            headers=headers
        )

@router.get("/tags")
def list_tags(db: Session = Depends(get_db)):
    """Return all unique tags of stored file assets and of the class sessions attached to them."""
    rows = db.execute(text("SELECT meta FROM file_assets WHERE meta IS NOT NULL")).fetchall()
    tag_set: set[str] = set()
    for row in rows:
        raw = row._mapping.get("meta")
        if not raw:
            continue
        meta = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(meta, dict):
            continue
        links = meta.get(session_artifact_service.LINKS) or {}
        for tags in [meta.get("tags"), *(m.get("tags") for m in links.values())]:
            if not isinstance(tags, list):
                continue
            for t in tags:
                if isinstance(t, str) and t.strip():
                    tag_set.add(t.strip())
    return resp_200(data=sorted(tag_set), message="Tags retrieved")

def _json_field(raw):
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except Exception:
            return {}
    return raw or {}


def _task_storage(payload: dict, task_result):
    """(run_id, file_key, bucket, ocr_text_key) of what a task stored."""
    f_path = payload.get("file_key")
    f_bucket = payload.get("bucket") or payload.get("bucket_name")
    run_id = payload.get("run_id")
    if not run_id and f_path and f_path.startswith("runs/"):
        parts = f_path.split("/")
        if len(parts) > 1:
            run_id = parts[1]
    # Check if this task produced an OCR text file
    task_result = _json_field(task_result)
    ocr_text_key = task_result.get("ocr_text_key") if isinstance(task_result, dict) else None
    return run_id, f_path, f_bucket, ocr_text_key


def _delete_task_storage(run_id, f_path, f_bucket, ocr_text_key):
    """Delete a task's stored files: its whole run directory (raw + derived + OCR)
    when it has one, else the file and its OCR text one by one."""
    if run_id:
        run_dir = storage_service.get_run_directory(run_id, bucket_name=f_bucket)
        if run_dir.exists():
            shutil.rmtree(run_dir)
            logger.info(f"Deleted entire run directory: {run_dir} (raw + derived + OCR)")
        else:
            logger.warning(f"Run directory not found: {run_dir}")
        return
    if f_path and storage_service.file_exists(f_path):
        storage_service.delete_file(f_path)
    if ocr_text_key and storage_service.file_exists(ocr_text_key):
        storage_service.delete_file(ocr_text_key)


class DeleteByMetaRequest(BaseModel):
    filter: Dict[str, Any]


_RUNNING = {TaskStatus.PENDING.value, TaskStatus.QUEUED.value, TaskStatus.PROCESSING.value}
# Tasks an app may have created through this API. Session artifacts are left to
# DELETE /sessions/{session_id}.
_APP_TASK_TYPES = ("text_ingest", "file_ingest_only", "file_search")


@router.post("/delete-by-meta")
async def delete_by_meta(request: DeleteByMetaRequest, db: Session = Depends(get_db)):
    """Delete everything an app ingested or uploaded with matching metadata: the
    index entries, the stored files and the task records.

    `filter` is the /search filter without ranges, and must include `app`, the
    key an app tags its own content with; class-session content has no `app`, so
    this never touches it. Items whose ingest is still running are left alone
    and counted in `pending`; call again once they have finished.
    """
    filters = request.filter
    problem = meta_filter.problem(filters)
    if problem:
        return resp_200(code=BizCode.BAD_REQUEST, message=problem)

    rows = db.execute(
        text("SELECT id, status, payload, result FROM edu_ai_tasks WHERE task_type IN :types")
        .bindparams(bindparam("types", expanding=True)),
        {"types": list(_APP_TASK_TYPES)},
    ).fetchall()
    tasks, pending = [], 0
    for row in rows:
        record = dict(row._mapping)
        payload = _json_field(record.get("payload"))
        if not isinstance(payload, dict) or not meta_filter.matches(_json_field(payload.get("meta")), filters):
            continue
        if record.get("status") in _RUNNING:
            pending += 1
        else:
            tasks.append((record["id"], payload, record.get("result")))

    # A file a class session is attached to goes to that session first: its vectors take the
    # session's metadata, so the filter below no longer matches them.
    handed, errors = set(), []
    for task_id, payload, task_result in tasks:
        f_hash, f_path = (payload.get("file_hash") or "").strip(), _task_storage(payload, task_result)[1]
        try:
            if f_hash and f_path and await session_artifact_service.hand_over(db, f_hash, f_path):
                handed.add(task_id)
        except Exception as e:
            logger.error(f"delete-by-meta: could not hand task {task_id} over to its class session: {e}")
            errors.append(f"task {task_id}: {e}")
    failed = {e.split(":", 1)[0].removeprefix("task ") for e in errors}

    deleted = await search_service.delete_by_meta(filters)
    if "error" in deleted:
        return resp_200(**fail_process_failed(deleted["error"]))

    deleted_tasks = 0
    for task_id, payload, task_result in tasks:
        if task_id in failed:
            continue
        try:
            run_id, f_path, f_bucket, ocr_text_key = _task_storage(payload, task_result)
            _delete_task_storage(run_id, f_path, f_bucket, ocr_text_key)
            f_hash = (payload.get("file_hash") or "").strip()
            if f_hash and task_id not in handed:
                db.execute(text("DELETE FROM file_assets WHERE file_hash = :h AND file_path = :p"),
                           {"h": f_hash, "p": f_path})
            db.execute(text("DELETE FROM edu_ai_tasks WHERE id = :tid"), {"tid": task_id})
            deleted_tasks += 1
        except Exception as e:
            logger.error(f"delete-by-meta: could not delete task {task_id}: {e}")
            errors.append(f"task {task_id}: {e}")
    db.commit()

    data = {"deleted_entries": len(deleted.get("removed_ids") or []), "deleted_tasks": deleted_tasks,
            "pending": pending}
    if errors:
        return resp_200(code=BizCode.PROCESS_FAILED, message="Deleted with errors", data={**data, "errors": errors})
    return resp_200(data=data, message="Deleted")


@router.delete("/cleanup-task/{task_id}")
async def delete_specific_task(
    task_id: str,
    db: Session = Depends(get_db)
):
    task_sql = text("SELECT id, task_type, payload, result, status FROM edu_ai_tasks WHERE id = :tid")
    task_row = db.execute(task_sql, {"tid": task_id}).fetchone()
    if not task_row:
        return resp_200(**fail_task_not_found())
    record = dict(task_row._mapping)
    if record.get("task_type") == SESSION_ARTIFACT_TASK:
        return resp_200(code=BizCode.BAD_REQUEST, message="Session artifacts are removed with their session")
    current_status = record.get("status")
    if current_status == TaskStatus.PROCESSING.value:
        return resp_200(**fail_processing())
    try:
        raw_payload = record.get('payload')
        payload = json.loads(raw_payload) if isinstance(raw_payload, str) else (raw_payload or {})
    except Exception:
        payload = {}

    f_hash = payload.get("file_hash")
    run_id, f_path, f_bucket, ocr_text_key = _task_storage(payload, record.get("result"))

    try:
        handed_over = bool(f_hash and f_path) and await session_artifact_service.hand_over(db, f_hash.strip(), f_path)

        if not run_id:
            logger.warning(f"No run_id found for task {task_id}, falling back to file-by-file deletion")
        _delete_task_storage(run_id, f_path, f_bucket, ocr_text_key)

        # If OCR was done, the index is under the .ocr.txt path
        index_path = ocr_text_key or f_path
        if index_path and await search_service.check_file_exists(index_path, bucket_name=f_bucket):
            await search_service.delete_file_index(index_path, bucket_name=f_bucket)

        if f_hash and not handed_over:
            db.execute(text("DELETE FROM file_assets WHERE file_hash = :h"), {"h": f_hash.strip()})

        db.execute(text("DELETE FROM edu_ai_tasks WHERE id = :tid"), {"tid": task_id.strip()})
        db.commit()

        return resp_200(
            message="Cleanup completed",
            data={
                "task_id": task_id,
                "status": "COMPLETED"
            }
        )

    except Exception as e:
        db.rollback()
        return resp_200(**fail_process_failed(str(e)))


# ── Q&A ──────────────────────────────────────────────────────────────────────

class QAHistoryMessage(BaseModel):
    role: str   # "user" or "assistant"
    content: str

class QARequest(BaseModel):
    question: str
    history: List[QAHistoryMessage] = Field(default_factory=list)
    filter: Optional[Dict[str, Any]] = None


def _filter_session_ids(filters: Optional[Dict[str, Any]]) -> Optional[List[str]]:
    value = (filters or {}).get("session_id")
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [v for v in value if isinstance(v, str)] or None
    return None


@router.post("/qa")
async def qa_ask(request: QARequest, db: Session = Depends(get_db)):
    """
    Q&A over uploaded content using retrieval-augmented generation (RAG).

    Retrieves relevant chunks from the vector DB for the question, then calls
    the VLM to generate a grounded answer. Accepts an optional conversation
    history for multi-turn chat context.

    A question scoped to class sessions that are still being indexed is not
    answered (INDEXING_PENDING + pending_sessions); an unscoped one is answered
    with a `warning` naming the sessions it cannot cover yet.
    """
    if not request.question.strip():
        return resp_200(code=40000, message="'question' must not be empty")

    session_ids = _filter_session_ids(request.filter)
    pending = session_artifact_service.pending_sessions(db, session_ids)
    if session_ids and pending:
        return resp_200(
            code=BizCode.INDEXING_PENDING,
            message="Some selected sessions are still being indexed; try again shortly.",
            data={"pending_sessions": pending},
        )

    from utils.qa_service import qa_service

    result = await qa_service.ask(
        question=request.question.strip(),
        history=[m.model_dump() for m in request.history],
        filters=request.filter,
    )

    if result.get("answer") is None:
        return resp_200(
            code=50003,
            message=result.get("error", "QA generation failed"),
            data={"sources": result.get("sources", [])},
        )

    data = {
        "answer": result["answer"],
        "sources": result.get("sources", []),
    }
    if pending:
        data["warning"] = "Some class sessions are still being indexed and are not covered by this answer."
        data["pending_sessions"] = pending
    return resp_200(data=data, message="Answer generated")
@router.delete("/files/{file_hash}")
async def delete_file_by_hash(
    file_hash: str,
    force: bool = False,
    db: Session = Depends(get_db)
):
    if len(file_hash) != 64 or not all(c in '0123456789abcdef' for c in file_hash.lower()):
        raise HTTPException(
            status_code=400,
            detail="Invalid file_hash format. Expected 64-character hex string."
        )

    file_record = db.execute(
        text("SELECT file_hash, file_name, file_path, bucket_name FROM file_assets WHERE file_hash = :h"),
        {"h": file_hash}
    ).fetchone()

    if not file_record:
        raise HTTPException(
            status_code=404,
            detail=f"File with hash {file_hash} not found in database"
        )

    f_hash, f_name, f_path, f_bucket = file_record

    deletion_results = {
        "file_hash": f_hash,
        "file_name": f_name,
        "file_path": f_path,
        "bucket_name": f_bucket,
        "storage_deleted": False,
        "index_deleted": False,
        "metadata_deleted": False,
        "tasks_deleted": 0,
        "errors": []
    }

    # Extract run_id from file_path to delete entire run directory
    run_id = None
    if f_path and f_path.startswith("runs/"):
        parts = f_path.split("/")
        if len(parts) > 1:
            run_id = parts[1]

    # Determine if there's an OCR text file to clean up
    ocr_text_key = None
    if f_path and f_path.lower().endswith('.pdf'):
        candidate = f_path.rsplit('.', 1)[0] + '.ocr.txt'
        if storage_service.file_exists(candidate):
            ocr_text_key = candidate

    try:
        handed_over = await session_artifact_service.hand_over(db, f_hash, f_path)
    except Exception as e:
        logger.error(f"Failed to hand {f_path} over to its class session: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to hand the file over to its class session: {e}")

    logger.info(f"Deleting file from LocalStorage: {f_path}")
    try:
        # Strategy: Delete entire run_id directory (includes raw + derived + OCR)
        if run_id:
            import shutil
            run_dir = storage_service.get_run_directory(run_id, bucket_name=f_bucket)
            if run_dir.exists():
                shutil.rmtree(run_dir)
                deletion_results["storage_deleted"] = True
                logger.info(f"Deleted entire run directory: {run_dir} (raw + derived + OCR)")
            else:
                logger.warning(f"Run directory not found: {run_dir}")
                deletion_results["storage_deleted"] = True
        else:
            # Fallback: delete files individually if run_id cannot be determined
            if f_path and storage_service.file_exists(f_path):
                storage_service.delete_file(f_path)
                deletion_results["storage_deleted"] = True
                logger.info(f"Deleted file from storage: {f_path}")
            else:
                logger.warning(f"File not found in storage: {f_path}")
                deletion_results["storage_deleted"] = True

            # Delete OCR text file if exists
            if ocr_text_key:
                storage_service.delete_file(ocr_text_key)
                logger.info(f"Deleted OCR text file: {ocr_text_key}")
    except Exception as e:
        error_msg = f"Failed to delete from storage: {str(e)}"
        deletion_results["errors"].append(error_msg)
        logger.error(error_msg)
        if not force:
            raise HTTPException(status_code=500, detail=error_msg)

    # If OCR was done, the index is under the .ocr.txt path
    index_path = ocr_text_key or f_path
    logger.info(f"Deleting indices from the vector DB: {index_path}")
    try:
        index_exists = await search_service.check_file_exists(index_path, bucket_name=f_bucket)
        if index_exists:
            await search_service.delete_file_index(index_path, bucket_name=f_bucket)
            deletion_results["index_deleted"] = True
            logger.info(f"Deleted index from the vector DB: {index_path}")
        else:
            logger.warning(f"Index not found in the vector DB: {index_path}")
            deletion_results["index_deleted"] = True
    except Exception as e:
        error_msg = f"Failed to delete from the vector DB: {str(e)}"
        deletion_results["errors"].append(error_msg)
        logger.error(error_msg)
        if not force:
            db.rollback()
            raise HTTPException(status_code=500, detail=error_msg)

    logger.info(f"Deleting metadata from file_assets: {f_hash}")
    try:
        result = db.execute(
            text("DELETE FROM file_assets WHERE file_hash = :h AND file_path = :p"), {"h": f_hash, "p": f_path}
        )
        if result.rowcount > 0 or handed_over:
            deletion_results["metadata_deleted"] = True
            logger.info(f"Deleted metadata from file_assets: {f_hash}")
        else:
            logger.warning(f"No metadata found to delete for hash: {f_hash}")
    except Exception as e:
        error_msg = f"Failed to delete metadata: {str(e)}"
        deletion_results["errors"].append(error_msg)
        logger.error(error_msg)
        db.rollback()
        if not force:
            raise HTTPException(status_code=500, detail=error_msg)

    logger.info(f"Deleting associated tasks for file_hash: {f_hash}")
    try:
        result = db.execute(
            text("DELETE FROM edu_ai_tasks WHERE payload LIKE :pattern"),
            {"pattern": f"%{f_hash}%"}
        )
        deletion_results["tasks_deleted"] = result.rowcount
        if result.rowcount > 0:
            logger.info(f"Deleted {result.rowcount} associated tasks")
        else:
            logger.info("No associated tasks found for this file")
    except Exception as e:
        error_msg = f"Failed to delete tasks: {str(e)}"
        deletion_results["errors"].append(error_msg)
        logger.error(error_msg)

    try:
        db.commit()
        logger.info("All database changes committed successfully")
    except Exception as e:
        db.rollback()
        error_msg = f"Failed to commit changes: {str(e)}"
        logger.error(error_msg)
        raise HTTPException(status_code=500, detail=error_msg)

    all_deleted = (
        deletion_results["storage_deleted"] and
        deletion_results["index_deleted"] and
        deletion_results["metadata_deleted"]
    )

    if all_deleted and not deletion_results["errors"]:
        message = "File and all associated data deleted successfully"
        code = 20000
    elif all_deleted and deletion_results["errors"]:
        message = "File deleted with some warnings"
        code = 20000
    else:
        message = "File partially deleted"
        code = 20000

    logger.info(f"Deletion complete for {f_hash}: storage={deletion_results['storage_deleted']}, "
                f"index={deletion_results['index_deleted']}, metadata={deletion_results['metadata_deleted']}, "
                f"tasks={deletion_results['tasks_deleted']}")

    return resp_200(
        code=code,
        data=deletion_results,
        message=message
    )

@router.get("/files/list")
async def list_all_files(
    page: int = 1,
    page_size: int = 50,
    file_type: Optional[str] = None,
    db: Session = Depends(get_db)
):
    try:
        page_size = min(max(1, page_size), 200)
        skip = (page - 1) * page_size

        from utils.core_models import FileAsset
        query = db.query(FileAsset)

        if file_type:
            query = query.filter(FileAsset.meta.contains(f'"type": "{file_type.lower()}"'))

        total = query.count()

        file_assets = query.order_by(FileAsset.created_at.desc()).offset(skip).limit(page_size).all()

        id_maps = await search_service.get_id_maps()
        visual_map = id_maps.get("visual", {})
        document_map = id_maps.get("document", {})
        video_summary_map = id_maps.get("video_summary", {})

        files_info = []
        for file_asset in file_assets:
            file_path = file_asset.file_path

            storage_exists = storage_service.file_exists(file_asset.file_path)

            # SQLite stores the bucket-relative file_key, while the id_maps are
            # keyed by the full local://<bucket>/<key> URI used at ingest time.
            index_bucket = file_asset.bucket_name or "content-search"
            index_key = f"local://{index_bucket}/{file_path.lstrip('/')}"

            collections_info = []
            total_vectors = 0
            indexed = False

            if index_key in visual_map:
                vector_ids = visual_map[index_key]
                collections_info.append({
                    "name": "visual",
                    "vector_count": len(vector_ids)
                })
                total_vectors += len(vector_ids)
                indexed = True

            if index_key in document_map:
                vector_ids = document_map[index_key]
                collections_info.append({
                    "name": "documents",
                    "vector_count": len(vector_ids)
                })
                total_vectors += len(vector_ids)
                indexed = True

            has_summary = index_key in video_summary_map
            if has_summary:
                summary_ids = video_summary_map[index_key]
                collections_info.append({
                    "name": "documents",
                    "type": "summary",
                    "vector_count": len(summary_ids)
                })
                total_vectors += len(summary_ids)

            if storage_exists and indexed:
                status = "synced"
            elif storage_exists and not indexed:
                status = "not_indexed"
            elif not storage_exists and indexed:
                status = "missing_file"
            else:
                status = "inconsistent"

            meta = file_asset.meta
            if isinstance(meta, str):
                try:
                    meta = json.loads(meta)
                except:
                    meta = {}

            # Query related task to get task_id and ocr_text_key
            from utils.core_models import AITask
            related_task = db.query(AITask).filter(
                AITask.payload.contains(file_asset.file_hash)
            ).order_by(AITask.created_at.desc()).first()

            task_id = None
            ocr_text_key = None

            if related_task:
                task_id = str(related_task.id)
                # Extract ocr_text_key from task result if exists
                if related_task.result:
                    result = related_task.result if isinstance(related_task.result, dict) else {}
                    ocr_text_key = result.get("ocr_text_key")

            file_info = {
                "file_hash": file_asset.file_hash,
                "file_name": file_asset.file_name,
                "file_path": file_asset.file_path,
                "bucket_name": file_asset.bucket_name,
                "content_type": file_asset.content_type,
                "size_bytes": file_asset.size_bytes,
                "meta": meta,
                "created_at": file_asset.created_at.isoformat() if file_asset.created_at else None,
                "task_id": task_id,
                "storage": {
                    "exists": storage_exists
                },
                "index": {
                    "indexed": indexed,
                    "vector_count": total_vectors,
                    "collections": collections_info,
                    "has_summary": has_summary
                },
                "status": status
            }

            if ocr_text_key:
                file_info["ocr_text_key"] = ocr_text_key

            if isinstance(meta, dict) and meta.get("source") == session_artifact_service.SOURCE:
                session_name = meta.get("session_name") or meta.get("session_id")
                file_info["session_id"] = meta.get("session_id")
                file_info["session_name"] = session_name
                file_info["label"] = f"{session_name} · {meta.get('artifact')}"

            files_info.append(file_info)

        stats = {
            "by_status": {},
            "by_type": {}
        }

        for file_info in files_info:
            status = file_info["status"]
            stats["by_status"][status] = stats["by_status"].get(status, 0) + 1

            file_type_from_meta = file_info.get("meta", {}).get("type", "unknown")
            stats["by_type"][file_type_from_meta] = stats["by_type"].get(file_type_from_meta, 0) + 1

        return resp_200(
            data={
                "total": total,
                "page": page,
                "page_size": page_size,
                "total_pages": (total + page_size - 1) // page_size,
                "files": files_info,
                "statistics": stats
            },
            message="Files retrieved successfully"
        )

    except Exception as e:
        logger.error(f"Error listing files: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Error listing files: {str(e)}")
