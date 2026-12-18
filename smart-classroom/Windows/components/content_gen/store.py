# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""On-disk store for courses, materials, outlines, drafts and jobs.

<root>/<course_id>/course.json
                   materials/<material_id>/{original.<ext>,extracted.json}
                   outline.json, outline.ai.json
                   outputs/<kind>/{ai.json,current.json,meta.json}
                   exports/
<root>/_jobs/<job_id>.json

Every id is a generated uuid4 hex checked against a strict pattern before it
reaches the filesystem; user-supplied names are never used as paths.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional, Tuple

from .models import (
    CONTENT_MODELS,
    OUTPUT_ORDER,
    DraftMeta,
    Job,
    Material,
    Outline,
)

_ID_RE = re.compile(r"^[0-9a-f]{32}$")


class StoreError(Exception):
    pass


class NotFound(StoreError):
    pass


class InvalidId(StoreError):
    pass


class RevisionConflict(StoreError):
    pass


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def new_id() -> str:
    return uuid.uuid4().hex


def check_id(value: str, what: str = "id") -> str:
    if not isinstance(value, str) or not _ID_RE.match(value):
        raise InvalidId(f"invalid {what}")
    return value


def _check_kind(kind: str) -> str:
    if kind not in OUTPUT_ORDER:
        raise NotFound(f"unknown output type {kind!r}")
    return kind


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _read_json(path: Path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        raise NotFound(path.name)


class CourseStore:
    _instance: Optional["CourseStore"] = None
    _instance_lock = threading.Lock()

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self._lock = threading.RLock()

    @classmethod
    def instance(cls) -> "CourseStore":
        with cls._instance_lock:
            if cls._instance is None:
                from .limits import load_settings

                cls._instance = cls(load_settings().data_dir)
            return cls._instance

    @classmethod
    def configure(cls, root: Optional[Path]) -> None:
        """Replace (or with None, drop) the shared instance; for tests."""
        with cls._instance_lock:
            cls._instance = cls(root) if root is not None else None

    def ensure_root(self) -> None:
        (self.root / "_jobs").mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ courses

    def course_dir(self, course_id: str) -> Path:
        return self.root / check_id(course_id, "course id")

    def create_course(self, title: str = "", language: Optional[str] = None, audience: str = "") -> dict:
        with self._lock:
            course_id = new_id()
            now = now_iso()
            course = {
                "course_id": course_id,
                "title": title.strip(),
                "language": language,
                "audience": audience.strip(),
                "created_at": now,
                "updated_at": now,
            }
            _write_json(self.course_dir(course_id) / "course.json", course)
            return course

    def get_course(self, course_id: str) -> dict:
        path = self.course_dir(course_id) / "course.json"
        if not path.is_file():
            raise NotFound(f"course {course_id} not found")
        return _read_json(path)

    def update_course(self, course_id: str, **fields) -> dict:
        with self._lock:
            course = self.get_course(course_id)
            course.update({k: v for k, v in fields.items() if k in ("title", "language", "audience")})
            course["updated_at"] = now_iso()
            _write_json(self.course_dir(course_id) / "course.json", course)
            return course

    def touch_course(self, course_id: str, outline_stale: Optional[bool] = None) -> None:
        with self._lock:
            course = self.get_course(course_id)
            course["updated_at"] = now_iso()
            if outline_stale is not None:
                course["outline_stale"] = outline_stale
            _write_json(self.course_dir(course_id) / "course.json", course)

    def list_courses(self) -> List[dict]:
        courses = []
        if self.root.is_dir():
            for entry in self.root.iterdir():
                if entry.is_dir() and _ID_RE.match(entry.name) and (entry / "course.json").is_file():
                    try:
                        courses.append(_read_json(entry / "course.json"))
                    except (NotFound, ValueError):
                        continue
        courses.sort(key=lambda c: c.get("created_at", ""), reverse=True)
        return courses

    def delete_course(self, course_id: str) -> None:
        with self._lock:
            self.get_course(course_id)
            shutil.rmtree(self.course_dir(course_id), ignore_errors=True)

    # ---------------------------------------------------------------- materials

    def material_dir(self, course_id: str, material_id: str) -> Path:
        return self.course_dir(course_id) / "materials" / check_id(material_id, "material id")

    def save_material(self, course_id: str, material: Material) -> None:
        with self._lock:
            self.get_course(course_id)
            if not material.created_at:
                material.created_at = now_iso()
            _write_json(self.material_dir(course_id, material.material_id) / "extracted.json",
                        material.model_dump())
            self.touch_course(course_id, outline_stale=True)
            self.mark_outputs_stale(course_id)

    def load_material(self, course_id: str, material_id: str) -> Material:
        path = self.material_dir(course_id, material_id) / "extracted.json"
        if not path.is_file():
            raise NotFound(f"material {material_id} not found")
        return Material.model_validate(_read_json(path))

    def list_materials(self, course_id: str) -> List[Material]:
        base = self.course_dir(course_id) / "materials"
        materials: List[Material] = []
        if base.is_dir():
            for entry in base.iterdir():
                if entry.is_dir() and _ID_RE.match(entry.name) and (entry / "extracted.json").is_file():
                    materials.append(Material.model_validate(_read_json(entry / "extracted.json")))
        materials.sort(key=lambda m: (m.created_at, m.material_id))
        return materials

    def stored_bytes(self, course_id: str) -> int:
        """Size of the original files uploaded to a course."""
        base = self.course_dir(course_id) / "materials"
        total = 0
        if base.is_dir():
            for path in base.glob("*/original.*"):
                total += path.stat().st_size
        return total

    def delete_material(self, course_id: str, material_id: str) -> None:
        with self._lock:
            self.load_material(course_id, material_id)
            shutil.rmtree(self.material_dir(course_id, material_id), ignore_errors=True)
            self.touch_course(course_id, outline_stale=True)
            self.mark_outputs_stale(course_id)

    # ------------------------------------------------------------------ outline

    def save_outline(self, course_id: str, outline: Outline, *, original: bool = False) -> None:
        with self._lock:
            self.get_course(course_id)
            base = self.course_dir(course_id)
            _write_json(base / "outline.json", outline.model_dump())
            if original:
                _write_json(base / "outline.ai.json", outline.model_dump())
                self.touch_course(course_id, outline_stale=False)

    def load_outline(self, course_id: str) -> Outline:
        path = self.course_dir(course_id) / "outline.json"
        if not path.is_file():
            raise NotFound("outline not generated yet")
        return Outline.model_validate(_read_json(path))

    # ------------------------------------------------------------------ drafts

    def _draft_dir(self, course_id: str, kind: str) -> Path:
        return self.course_dir(course_id) / "outputs" / _check_kind(kind)

    def save_generated(self, course_id: str, kind: str, content: dict, warnings: Optional[List[str]] = None) -> DraftMeta:
        """Store a fresh model output as both the original and the working copy."""
        with self._lock:
            self.get_course(course_id)
            base = self._draft_dir(course_id, kind)
            previous = self.load_meta(course_id, kind, missing_ok=True)
            meta = DraftMeta(
                kind=kind,
                status="draft",
                revision=(previous.revision + 1) if previous else 1,
                updated_at=now_iso(),
                warnings=warnings or [],
            )
            _write_json(base / "ai.json", content)
            _write_json(base / "current.json", content)
            _write_json(base / "meta.json", meta.model_dump())
            self.touch_course(course_id)
            return meta

    def save_failed(self, course_id: str, kind: str, error_code: str, error_detail: str) -> DraftMeta:
        """Record a failed generation without discarding an earlier good draft."""
        with self._lock:
            self.get_course(course_id)
            base = self._draft_dir(course_id, kind)
            previous = self.load_meta(course_id, kind, missing_ok=True)
            has_content = (base / "current.json").is_file()
            meta = DraftMeta(
                kind=kind,
                status="edited" if (previous and previous.status == "edited") else ("draft" if has_content else "failed"),
                revision=previous.revision if previous else 0,
                updated_at=now_iso(),
                error_code=error_code,
                error_detail=error_detail[:500],
                warnings=previous.warnings if previous else [],
            )
            _write_json(base / "meta.json", meta.model_dump())
            return meta

    def set_status(self, course_id: str, kind: str, status: str) -> None:
        with self._lock:
            meta = self.load_meta(course_id, kind, missing_ok=True)
            if meta is None:
                meta = DraftMeta(kind=kind, status=status, revision=0, updated_at=now_iso())
            meta.status = status
            meta.updated_at = now_iso()
            _write_json(self._draft_dir(course_id, kind) / "meta.json", meta.model_dump())

    def load_meta(self, course_id: str, kind: str, *, missing_ok: bool = False) -> Optional[DraftMeta]:
        path = self._draft_dir(course_id, kind) / "meta.json"
        if not path.is_file():
            if missing_ok:
                return None
            raise NotFound(f"no {kind} output for this course")
        return DraftMeta.model_validate(_read_json(path))

    def load_draft(self, course_id: str, kind: str) -> Tuple[DraftMeta, Optional[dict]]:
        meta = self.load_meta(course_id, kind)
        path = self._draft_dir(course_id, kind) / "current.json"
        content = _read_json(path) if path.is_file() else None
        if content is not None:
            try:
                content = CONTENT_MODELS[kind].model_validate(content).model_dump()
            except ValueError:
                pass
        return meta, content

    def update_draft(self, course_id: str, kind: str, content: dict, base_revision: int) -> DraftMeta:
        """Save a teacher edit, validated against the output's model."""
        with self._lock:
            meta = self.load_meta(course_id, kind)
            if meta.revision != base_revision:
                raise RevisionConflict(f"{kind} is at revision {meta.revision}, edit was based on {base_revision}")
            content = CONTENT_MODELS[kind].model_validate(content).model_dump()
            meta.status = "edited"
            meta.revision += 1
            meta.updated_at = now_iso()
            meta.error_code = meta.error_detail = None
            base = self._draft_dir(course_id, kind)
            _write_json(base / "current.json", content)
            _write_json(base / "meta.json", meta.model_dump())
            self.touch_course(course_id)
            return meta

    def revert_draft(self, course_id: str, kind: str) -> DraftMeta:
        with self._lock:
            meta = self.load_meta(course_id, kind)
            base = self._draft_dir(course_id, kind)
            original = base / "ai.json"
            if not original.is_file():
                raise NotFound(f"no original {kind} output to restore")
            _write_json(base / "current.json", _read_json(original))
            meta.status = "draft"
            meta.revision += 1
            meta.updated_at = now_iso()
            _write_json(base / "meta.json", meta.model_dump())
            return meta

    def list_draft_meta(self, course_id: str) -> List[DraftMeta]:
        metas = []
        for kind in OUTPUT_ORDER:
            meta = self.load_meta(course_id, kind, missing_ok=True)
            if meta is not None:
                metas.append(meta)
        return metas

    def mark_outputs_stale(self, course_id: str) -> None:
        with self._lock:
            for kind in OUTPUT_ORDER:
                meta = self.load_meta(course_id, kind, missing_ok=True)
                if meta is not None and meta.status in ("draft", "edited"):
                    self.set_status(course_id, kind, "stale")

    def exports_dir(self, course_id: str) -> Path:
        path = self.course_dir(course_id) / "exports"
        path.mkdir(parents=True, exist_ok=True)
        return path

    # -------------------------------------------------------------------- jobs

    def _job_path(self, job_id: str) -> Path:
        return self.root / "_jobs" / f"{check_id(job_id, 'job id')}.json"

    def save_job(self, job: Job) -> None:
        with self._lock:
            _write_json(self._job_path(job.job_id), job.model_dump())

    def load_job(self, job_id: str) -> Job:
        path = self._job_path(job_id)
        if not path.is_file():
            raise NotFound(f"job {job_id} not found")
        return Job.model_validate(_read_json(path))

    def list_jobs(self) -> List[Job]:
        jobs = []
        base = self.root / "_jobs"
        if base.is_dir():
            for entry in base.glob("*.json"):
                try:
                    jobs.append(Job.model_validate(_read_json(entry)))
                except (NotFound, ValueError):
                    continue
        jobs.sort(key=lambda j: j.created_at, reverse=True)
        return jobs

    def course_jobs(self, course_id: str) -> List[Job]:
        return [j for j in self.list_jobs() if j.course_id == course_id]
