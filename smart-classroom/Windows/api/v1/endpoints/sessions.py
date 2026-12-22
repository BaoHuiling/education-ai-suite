from typing import Annotated

from fastapi import APIRouter, HTTPException, Query

from api.v1.schemas.session import (
    ArtifactListResponse,
    ArtifactTextResponse,
    CancelResponse,
    DeleteResponse,
    FinalizeRequest,
    FinalizeResponse,
    IngestStatusResponse,
    ProcessResponse,
    RegisterRequest,
    RegisterResponse,
    ReingestResponse,
    SessionListResponse,
    StageEventsResponse,
    StatusResponse,
    WorkflowRequest,
)
from services import session_service
from services.session_service import (
    ArtifactNotFound,
    ConcurrencyLimitError,
    IndexCleanupError,
    IngestUnavailable,
    SessionNotCancellable,
    SessionNotFound,
    SessionNotRunning,
    SessionRunning,
    SessionValidationError,
)

router = APIRouter()


@router.get("", response_model=SessionListResponse)
def list_sessions(
    limit: Annotated[int | None, Query(ge=1, le=200)] = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    ingested_only: bool = False,
):
    """Newest first. Omit `limit` for the whole table. `ingested_only` keeps
    sessions with ingest records (the QA/Search session picker)."""
    return session_service.list_sessions(limit=limit, offset=offset, ingested_only=ingested_only)


@router.get("/running", response_model=SessionListResponse)
def list_running_sessions():
    return session_service.list_running_sessions()


@router.post("/process", response_model=ProcessResponse)
def process_session(req: WorkflowRequest):
    try:
        return session_service.create_process(req)
    except SessionValidationError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except ConcurrencyLimitError as e:
        raise HTTPException(status_code=429, detail=str(e))


@router.post("/register", response_model=RegisterResponse)
def register_session(req: RegisterRequest):
    """Put a caller-driven session on the books without starting anything."""
    try:
        return session_service.register_session(req)
    except SessionValidationError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/{session_id}/finalize", response_model=FinalizeResponse)
def finalize_session(session_id: str, req: FinalizeRequest):
    try:
        return session_service.finalize_session(session_id, req.outcome, req.error)
    except SessionNotFound as e:
        raise HTTPException(status_code=404, detail=str(e))
    except SessionRunning as e:
        raise HTTPException(status_code=409, detail=str(e))


@router.get("/{session_id}/status", response_model=StatusResponse)
def get_session_progress(session_id: str):
    try:
        return session_service.get_status(session_id)
    except SessionNotFound as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.get("/{session_id}/ingest", response_model=IngestStatusResponse)
def get_session_ingest(session_id: str):
    try:
        return session_service.get_ingest(session_id)
    except SessionNotFound as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/{session_id}/reingest", response_model=ReingestResponse)
def reingest_session(session_id: str):
    try:
        return session_service.reingest_session(session_id)
    except SessionNotFound as e:
        raise HTTPException(status_code=404, detail=str(e))
    except IngestUnavailable as e:
        raise HTTPException(status_code=409, detail=str(e))


@router.get("/{session_id}/events", response_model=StageEventsResponse)
def get_session_events(session_id: str):
    """Per-stage timings, for the history detail view."""
    try:
        return session_service.get_stage_events(session_id)
    except SessionNotFound as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.get("/{session_id}/artifacts", response_model=ArtifactListResponse)
def list_session_artifacts(session_id: str):
    """The stage outputs the history panel can open, for one session."""
    try:
        return session_service.list_artifacts(session_id)
    except SessionNotFound as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.get("/{session_id}/artifacts/{stage}", response_model=ArtifactTextResponse)
def get_session_artifact(session_id: str, stage: str, timestamps: bool = False):
    """One stage's output, as the text it was written as - the preview lays it
    out itself, rather than being handed something already rendered.

    `timestamps=true` (transcribe only) returns the transcript with a
    `[start-end]` time on every line."""
    try:
        return session_service.read_text_artifact(session_id, stage, timestamps)
    except SessionNotFound as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ArtifactNotFound as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.delete("/{session_id}", response_model=DeleteResponse)
def delete_session(session_id: str):
    try:
        return session_service.delete_session(session_id)
    except SessionNotFound as e:
        raise HTTPException(status_code=404, detail=str(e))
    except SessionRunning as e:
        raise HTTPException(status_code=409, detail=str(e))
    except IndexCleanupError as e:
        raise HTTPException(status_code=503, detail=str(e))


@router.post("/{session_id}/cancel", response_model=CancelResponse)
def cancel_session(session_id: str):
    try:
        return session_service.cancel_session(session_id)
    except SessionNotFound as e:
        raise HTTPException(status_code=404, detail=str(e))
    except SessionNotRunning as e:
        raise HTTPException(status_code=409, detail=str(e))
    except SessionNotCancellable as e:
        raise HTTPException(status_code=409, detail=str(e))
