# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Reusable generation engine API. Mounted by the `content_gen` feature."""

from __future__ import annotations

import json

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from api.v1.endpoints._errors import fail
from api.v1.schemas.content_gen import JobAccepted, JobRequest
from components.content_gen.capabilities import apply_defaults, capabilities
from components.content_gen.errors import ContentGenError
from components.content_gen.jobs import JobRunner
from components.content_gen.limits import load_settings
from components.content_gen.models import Job
from components.content_gen.ocr_hook import make_ocr_fn
from components.content_gen.store import InvalidId, NotFound

router = APIRouter(prefix="/api/v1/content-gen", tags=["Content generation"])


@router.get("/capabilities")
def get_capabilities(request: Request):
    return capabilities(load_settings(), ocr_available=make_ocr_fn(request.app.state) is not None)


@router.post("/jobs", response_model=JobAccepted, status_code=202)
def create_job(req: JobRequest):
    settings = load_settings()
    options = apply_defaults(req.options, settings)
    source = req.source.model_dump(exclude_none=True)
    try:
        job = JobRunner.instance().submit(
            source, req.outputs, options,
            instructions=req.instructions, rebuild_outline=req.rebuild_outline)
    except (ContentGenError, NotFound, InvalidId) as exc:
        fail(exc)
    return JobAccepted(job_id=job.job_id, status=job.status)


@router.get("/jobs/{job_id}", response_model=Job)
def get_job(job_id: str):
    try:
        return JobRunner.instance().get(job_id)
    except (ContentGenError, NotFound, InvalidId) as exc:
        fail(exc)


@router.get("/jobs/{job_id}/events")
def stream_job_events(job_id: str):
    """Newline-delimited JSON: one `step` event per change, then a final `job` event."""
    runner = JobRunner.instance()
    try:
        runner.get(job_id)
    except (ContentGenError, NotFound, InvalidId) as exc:
        fail(exc)

    def lines():
        index = 0
        while True:
            events, finished = runner.wait_events(job_id, index)
            for event in events:
                yield json.dumps(event, ensure_ascii=False) + "\n"
            index += len(events)
            if finished:
                return
            if not events:
                yield "\n"   # keep-alive

    return StreamingResponse(lines(), media_type="application/x-ndjson")


@router.post("/jobs/{job_id}/cancel", response_model=Job)
def cancel_job(job_id: str):
    try:
        return JobRunner.instance().cancel(job_id)
    except (ContentGenError, NotFound, InvalidId) as exc:
        fail(exc)
