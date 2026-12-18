# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Before-class workspace API: courses, materials, outline, drafts, export.

Generation itself is started through /api/v1/content-gen/jobs.
Mounted by the `course_prep` feature.
"""

from __future__ import annotations

import logging
import shutil
import zipfile
from typing import List, Optional

from fastapi import APIRouter, File, Form, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from pydantic import ValidationError

from api.v1.endpoints._errors import fail
from api.v1.schemas.content_gen import JobAccepted
from api.v1.schemas.course_prep import CourseCreate, CourseUpdate, OutputEdit, RegenerateRequest
from components.content_gen.capabilities import apply_defaults, capabilities
from components.content_gen.context import source_labels
from components.content_gen.errors import ContentGenError, IngestError, JobConflict
from components.content_gen.ingest import check_course_totals, classify, ingest_file, ingest_text
from components.content_gen.ingest.sanitize import display_name
from components.content_gen.jobs import JobRunner
from components.content_gen.limits import MAX_PREVIEW_CHARS, load_settings
from components.content_gen.models import OUTPUT_ORDER, Material, Outline, Topic
from components.content_gen.ocr_hook import make_ocr_fn
from components.content_gen.render import EXPORT_FORMATS, MEDIA_TYPES, export_file
from components.content_gen.render.markdown import notice, to_markdown
from components.content_gen.store import (
    CourseStore,
    InvalidId,
    NotFound,
    RevisionConflict,
    new_id,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/course-prep", tags=["Course preparation"])

_CHUNK = 1024 * 1024
_STORE_ERRORS = (ContentGenError, NotFound, InvalidId, RevisionConflict)


def _store() -> CourseStore:
    return CourseStore.instance()


def _check_kind(kind: str) -> str:
    if kind not in OUTPUT_ORDER:
        raise NotFound(f"unknown output type {kind!r}")
    return kind


def _material_summary(material: Material) -> dict:
    return {
        "material_id": material.material_id,
        "filename": material.filename,
        "kind": material.kind,
        "pages": material.stats.pages,
        "slides": material.stats.slides,
        "chars": material.stats.chars,
        "est_tokens": material.stats.est_tokens,
        "warnings": material.warnings,
    }


def _output_summary(meta) -> dict:
    return {"type": meta.kind, "status": meta.status, "revision": meta.revision,
            "updated_at": meta.updated_at, "error_code": meta.error_code}


def _busy_with(course_id: str) -> bool:
    runner = JobRunner.instance()
    active = runner.active_job_id()
    if active is None:
        return False
    try:
        return runner.get(active).course_id == course_id
    except (NotFound, InvalidId):
        return False


def _guard_idle(course_id: str) -> None:
    if _busy_with(course_id):
        raise JobConflict("job_running", "A generation job is running for this course.")


def _course_view(store: CourseStore, course: dict) -> dict:
    cid = course["course_id"]
    materials = store.list_materials(cid)
    try:
        has_outline = bool(store.load_outline(cid).topics)
    except NotFound:
        has_outline = False
    active = JobRunner.instance().active_job_id() if _busy_with(cid) else None
    return {
        **course,
        "outline": {"exists": has_outline, "stale": bool(course.get("outline_stale", True)) if has_outline else False},
        "materials": [_material_summary(m) for m in materials],
        "outputs": [_output_summary(m) for m in store.list_draft_meta(cid)],
        "active_job_id": active,
    }


# ----------------------------------------------------------------------- general

@router.get("/capabilities")
def get_capabilities(request: Request):
    return capabilities(load_settings(), ocr_available=make_ocr_fn(request.app.state) is not None)


# ---------------------------------------------------------------------- courses

@router.post("/courses", status_code=201)
def create_course(req: CourseCreate):
    return _store().create_course(req.title, req.language, req.audience)


@router.get("/courses")
def list_courses():
    store = _store()
    return {"courses": [
        {**c, "outputs": [_output_summary(m) for m in store.list_draft_meta(c["course_id"])],
         "material_count": len(store.list_materials(c["course_id"]))}
        for c in store.list_courses()
    ]}


@router.get("/courses/{course_id}")
def get_course(course_id: str):
    store = _store()
    try:
        return _course_view(store, store.get_course(course_id))
    except _STORE_ERRORS as exc:
        fail(exc)


@router.patch("/courses/{course_id}")
def update_course(course_id: str, req: CourseUpdate):
    try:
        return _store().update_course(course_id, **req.model_dump(exclude_unset=True))
    except _STORE_ERRORS as exc:
        fail(exc)


@router.delete("/courses/{course_id}")
def delete_course(course_id: str):
    try:
        _guard_idle(course_id)
        _store().delete_course(course_id)
    except _STORE_ERRORS as exc:
        fail(exc)
    return {"deleted": True, "course_id": course_id}


# -------------------------------------------------------------------- materials

def _save_upload(upload: UploadFile, target, max_bytes: int) -> int:
    """Stream an upload to `target`, stopping as soon as it exceeds `max_bytes`."""
    size = 0
    with open(target, "wb") as out:
        while True:
            chunk = upload.file.read(_CHUNK)
            if not chunk:
                break
            size += len(chunk)
            if size > max_bytes:
                raise IngestError("file_too_large", f"The file is larger than {max_bytes // (1024 * 1024)} MB.", 413)
            out.write(chunk)
    return size


@router.post("/courses/{course_id}/materials", status_code=201)
def add_materials(
    request: Request,
    course_id: str,
    files: List[UploadFile] = File(default=[]),
    text: Optional[str] = Form(None),
    name: Optional[str] = Form(None),
):
    store = _store()
    settings = load_settings()
    ocr_fn = make_ocr_fn(request.app.state)
    try:
        store.get_course(course_id)
        _guard_idle(course_id)
        if not files and not (text and text.strip()):
            raise IngestError("no_input", "Send at least one file or some text.")
    except _STORE_ERRORS as exc:
        fail(exc)

    accepted: List[Material] = []
    rejected: List[dict] = []

    def reject(filename: str, exc: ContentGenError) -> None:
        rejected.append({"filename": filename, "code": exc.code, "message": exc.message, "status": exc.status})

    def commit(material: Material, size: int) -> None:
        existing = store.list_materials(course_id)
        check_course_totals([*existing, material], settings, total_bytes=store.stored_bytes(course_id))
        store.save_material(course_id, material)
        accepted.append(material)

    for upload in files:
        shown = display_name(upload.filename or "")
        material_id = new_id()
        folder = store.material_dir(course_id, material_id)
        try:
            ext, _kind = classify(shown)
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"original{ext}"
            already = store.stored_bytes(course_id)
            budget = min(settings.limits.max_file_bytes, max(0, settings.limits.max_total_bytes - already))
            if budget <= 0:
                raise IngestError("course_too_large", f"A course holds at most {settings.limits.max_total_mb} MB of files.", 413)
            size = _save_upload(upload, path, budget)
            material = ingest_file(path, shown, material_id, settings, ocr_fn)
            commit(material, size)
        except ContentGenError as exc:
            shutil.rmtree(folder, ignore_errors=True)
            reject(shown, exc)
        except Exception:  # noqa: BLE001
            logger.exception("Ingesting %s failed", shown)
            shutil.rmtree(folder, ignore_errors=True)
            reject(shown, IngestError("corrupt_file", "The file could not be read.", 400))
        finally:
            upload.file.close()

    if text and text.strip():
        material_id = new_id()
        try:
            material = ingest_text(text, name or "pasted-text.txt", material_id, settings)
            commit(material, 0)
        except ContentGenError as exc:
            shutil.rmtree(store.material_dir(course_id, material_id), ignore_errors=True)
            reject(display_name(name or "pasted-text.txt"), exc)

    if not accepted and rejected:
        first = rejected[0]
        return JSONResponse(
            status_code=first["status"],
            content={"detail": {"code": first["code"], "message": first["message"]}, "rejected": rejected},
        )

    materials = store.list_materials(course_id)
    return {
        "materials": [_material_summary(m) for m in accepted],
        "rejected": rejected,
        "totals": {
            "files": len(materials),
            "pages_or_slides": sum((m.stats.pages or 0) + (m.stats.slides or 0) for m in materials),
            "chars": sum(m.stats.chars for m in materials),
            "est_tokens": sum(m.stats.est_tokens for m in materials),
        },
    }


@router.get("/courses/{course_id}/materials")
def list_materials(course_id: str):
    store = _store()
    try:
        store.get_course(course_id)
        return {"materials": [_material_summary(m) for m in store.list_materials(course_id)]}
    except _STORE_ERRORS as exc:
        fail(exc)


@router.get("/courses/{course_id}/materials/{material_id}/text")
def get_material_text(course_id: str, material_id: str):
    try:
        material = _store().load_material(course_id, material_id)
    except _STORE_ERRORS as exc:
        fail(exc)
    parts: List[str] = []
    used = 0
    for section in material.sections:
        line = f"[{section.ref}] {section.text}"
        if used + len(line) > MAX_PREVIEW_CHARS:
            return {"material_id": material_id, "text": "\n\n".join(parts), "truncated": True}
        parts.append(line)
        used += len(line)
    return {"material_id": material_id, "text": "\n\n".join(parts), "truncated": False}


@router.delete("/courses/{course_id}/materials/{material_id}")
def delete_material(course_id: str, material_id: str):
    try:
        _guard_idle(course_id)
        _store().delete_material(course_id, material_id)
    except _STORE_ERRORS as exc:
        fail(exc)
    return {"deleted": True, "material_id": material_id}


# ---------------------------------------------------------------------- outline

@router.get("/courses/{course_id}/outline")
def get_outline(course_id: str):
    store = _store()
    try:
        course = store.get_course(course_id)
        outline = store.load_outline(course_id)
    except _STORE_ERRORS as exc:
        fail(exc)
    return {"outline": outline.model_dump(), "stale": bool(course.get("outline_stale", True)),
            "sources": source_labels(store.list_materials(course_id))}


@router.put("/courses/{course_id}/outline")
def put_outline(course_id: str, outline: Outline):
    store = _store()
    try:
        _guard_idle(course_id)
        store.get_course(course_id)
        valid = set(source_labels(store.list_materials(course_id)))
        topics: List[Topic] = []
        used = {t.id for t in outline.topics if t.id}
        counter = 0
        for topic in outline.topics:
            if not topic.title.strip():
                continue
            topic_id = topic.id
            if not topic_id or topic_id in {t.id for t in topics}:
                while f"t{counter + 1}" in used:
                    counter += 1
                counter += 1
                topic_id = f"t{counter}"
                used.add(topic_id)
            topics.append(topic.model_copy(update={
                "id": topic_id, "title": topic.title.strip(),
                "source_refs": [r for r in topic.source_refs if r in valid]}))
        if not 1 <= len(topics) <= 12:
            raise IngestError("bad_outline", "An outline has between 1 and 12 topics.")
        cleaned = outline.model_copy(update={"topics": topics})
        store.save_outline(course_id, cleaned)
        store.touch_course(course_id, outline_stale=False)
        store.mark_outputs_stale(course_id)
    except _STORE_ERRORS as exc:
        fail(exc)
    return {"outline": cleaned.model_dump()}


# ---------------------------------------------------------------------- outputs

def _label(kind: str, course: dict) -> str:
    return notice(course.get("language") or load_settings().language)


@router.get("/courses/{course_id}/outputs")
def list_outputs(course_id: str):
    store = _store()
    try:
        store.get_course(course_id)
        known = {m.kind: m for m in store.list_draft_meta(course_id)}
    except _STORE_ERRORS as exc:
        fail(exc)
    return {"outputs": [
        _output_summary(known[k]) if k in known else {"type": k, "status": "none", "revision": 0,
                                                       "updated_at": None, "error_code": None}
        for k in OUTPUT_ORDER
    ]}


def _output_view(store: CourseStore, course: dict, kind: str) -> dict:
    meta, content = store.load_draft(course["course_id"], kind)
    language = course.get("language") or load_settings().language
    markdown = ""
    if content is not None:
        markdown = to_markdown(kind, content, language=language,
                               source_labels=source_labels(store.list_materials(course["course_id"])))
    return {**_output_summary(meta), "label": _label(kind, course), "content": content, "markdown": markdown,
            "warnings": meta.warnings, "error_detail": meta.error_detail}


@router.get("/courses/{course_id}/outputs/{kind}")
def get_output(course_id: str, kind: str):
    store = _store()
    try:
        _check_kind(kind)
        return _output_view(store, store.get_course(course_id), kind)
    except _STORE_ERRORS as exc:
        fail(exc)


@router.put("/courses/{course_id}/outputs/{kind}")
def put_output(course_id: str, kind: str, req: OutputEdit):
    store = _store()
    try:
        _check_kind(kind)
        _guard_idle(course_id)
        course = store.get_course(course_id)
        store.update_draft(course_id, kind, req.content, req.base_revision)
        return _output_view(store, course, kind)
    except ValidationError as exc:
        return JSONResponse(status_code=400, content={"detail": {
            "code": "invalid_content", "message": "The edited content is not valid.",
            "errors": [{"field": ".".join(str(p) for p in e["loc"]), "message": e["msg"]} for e in exc.errors()]}})
    except _STORE_ERRORS as exc:
        fail(exc)


@router.post("/courses/{course_id}/outputs/{kind}/revert")
def revert_output(course_id: str, kind: str):
    store = _store()
    try:
        _check_kind(kind)
        _guard_idle(course_id)
        course = store.get_course(course_id)
        store.revert_draft(course_id, kind)
        return _output_view(store, course, kind)
    except _STORE_ERRORS as exc:
        fail(exc)


@router.post("/courses/{course_id}/outputs/{kind}/regenerate", response_model=JobAccepted, status_code=202)
def regenerate_output(course_id: str, kind: str, req: RegenerateRequest):
    store = _store()
    try:
        _check_kind(kind)
        store.get_course(course_id)
        options = apply_defaults(req.options, load_settings())
        job = JobRunner.instance().submit(
            {"type": "course", "course_id": course_id}, [kind], options, instructions=req.instructions)
    except _STORE_ERRORS as exc:
        fail(exc)
    return JobAccepted(job_id=job.job_id, status=job.status)


# ----------------------------------------------------------------------- export

@router.get("/courses/{course_id}/outputs/{kind}/export")
def export_output(
    course_id: str,
    kind: str,
    format: Optional[str] = Query(None, max_length=8),
):
    store = _store()
    settings = load_settings()
    try:
        _check_kind(kind)
        course = store.get_course(course_id)
        meta, content = store.load_draft(course_id, kind)
        if content is None:
            raise NotFound(f"no {kind} content to export")
        fmt = (format or EXPORT_FORMATS[kind][0]).lower()
        path = export_file(
            kind, content, fmt, store.exports_dir(course_id),
            course_title=course.get("title", ""),
            language=course.get("language") or settings.language,
            source_labels=source_labels(store.list_materials(course_id)),
        )
    except _STORE_ERRORS as exc:
        fail(exc)
    return FileResponse(path, media_type=MEDIA_TYPES[fmt], filename=path.name)


@router.get("/courses/{course_id}/export")
def export_course(course_id: str):
    """Every available output in its primary format, as one zip."""
    store = _store()
    settings = load_settings()
    try:
        course = store.get_course(course_id)
        labels = source_labels(store.list_materials(course_id))
        folder = store.exports_dir(course_id) / "all"
        shutil.rmtree(folder, ignore_errors=True)
        files = []
        for kind in OUTPUT_ORDER:
            meta = store.load_meta(course_id, kind, missing_ok=True)
            if meta is None:
                continue
            _, content = store.load_draft(course_id, kind)
            if content is None:
                continue
            files.append(export_file(
                kind, content, EXPORT_FORMATS[kind][0], folder, course_title=course.get("title", ""),
                language=course.get("language") or settings.language, source_labels=labels))
        if not files:
            raise NotFound("this course has no outputs to export yet")
        archive = store.exports_dir(course_id) / f"{course_id[:8]}_all.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
            for path in files:
                zf.write(path, path.name)
    except _STORE_ERRORS as exc:
        fail(exc)
    return FileResponse(archive, media_type="application/zip", filename=archive.name)
