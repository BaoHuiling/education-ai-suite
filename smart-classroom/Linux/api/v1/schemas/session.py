from typing import Literal

from pydantic import BaseModel


class WorkflowRequest(BaseModel):
    stages: list[str]
    audio_path: str | None = None
    video_sources: dict[str, str] | None = None
    session_name: str | None = None
    tags: list[str] | None = None


class RegisterRequest(BaseModel):
    """A session the caller drives stage by stage, as opposed to WorkflowRequest,
    which hands the whole run to the orchestrator."""

    session_id: str
    stages: list[str]
    audio_path: str | None = None
    video_sources: dict[str, str] | None = None
    session_name: str | None = None
    tags: list[str] | None = None


class RegisterResponse(BaseModel):
    session_id: str
    state: str | None = None
    stages: dict | None = None
    output_dir: str | None = None
    started_at: str | None = None
    already_registered: bool = False


class FinalizeRequest(BaseModel):
    outcome: Literal["completed", "aborted", "failed"] = "completed"
    error: str | None = None


class FinalizeResponse(BaseModel):
    session_id: str
    state: str | None = None
    error: str | None = None


class SessionSummary(BaseModel):
    session_id: str | None = None
    session_name: str | None = None
    tags: list[str] = []
    state: str | None = None
    current_stage: str | None = None
    stages: dict | None = None
    sources: dict | None = None
    ingest: dict | None = None
    ingest_status: str | None = None
    started_at: str | None = None
    updated_at: str | None = None


class SessionListResponse(BaseModel):
    total: int
    sessions: list[SessionSummary]


class ProcessResponse(BaseModel):
    session_id: str
    stages: dict | list | None = None
    output_dir: str | None = None
    started_at: str | None = None


class StatusResponse(BaseModel):
    session_id: str | None = None
    session_name: str | None = None
    tags: list[str] = []
    state: str | None = None
    current_stage: str | None = None
    stages: dict | None = None
    sources: dict | None = None
    ingest: dict | None = None
    output_dir: str | None = None
    error: str | None = None
    started_at: str | None = None
    updated_at: str | None = None


class DeleteResponse(BaseModel):
    session_id: str
    deleted: bool
    files_removed: bool
    index_removed: bool = False


class IngestArtifactStatus(BaseModel):
    status: str
    reason: str | None = None
    error: str | None = None
    attempts: int | None = None
    task_id: str | None = None
    sha256: str | None = None
    ingested_at: str | None = None
    updated_at: str | None = None


class IngestStatusResponse(BaseModel):
    session_id: str
    enabled: bool
    status: str
    artifacts: dict[str, IngestArtifactStatus]


class ReingestResponse(BaseModel):
    session_id: str
    queued: list[str]


class CancelResponse(BaseModel):
    session_id: str
    cancelled: bool
