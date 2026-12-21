# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Runs generation jobs: one at a time, in the background, with progress and cancel."""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence

from .engine import ContentGenEngine
from .errors import ContentGenError, GenerationError, JobBusy, JobCancelled, JobConflict, SourceError
from .ingest import check_course_totals, ingest_text
from .models import (
    OUTPUT_ORDER,
    TERMINAL_JOB_STATES,
    GenOptions,
    Job,
    JobStep,
    Material,
    Outline,
)
from .render.markdown import to_markdown
from .store import CourseStore, NotFound, new_id, now_iso

logger = logging.getLogger(__name__)

SOURCE_TYPES = ("course", "text", "session")


@dataclass
class _Live:
    job: Job
    cancel: threading.Event = field(default_factory=threading.Event)
    events: List[dict] = field(default_factory=list)
    cond: threading.Condition = field(default_factory=threading.Condition)
    text: str = ""
    thread: Optional[threading.Thread] = None


class JobRunner:
    _instance: Optional["JobRunner"] = None
    _instance_lock = threading.Lock()

    def __init__(
        self,
        store: Optional[CourseStore] = None,
        engine_factory: Optional[Callable[[Callable[[], None]], ContentGenEngine]] = None,
    ) -> None:
        self._store = store
        self._engine_factory = engine_factory or self._default_engine
        self._lock = threading.Lock()
        self._live: Dict[str, _Live] = {}
        self._active: Optional[str] = None

    @classmethod
    def instance(cls) -> "JobRunner":
        with cls._instance_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    @classmethod
    def configure(cls, runner: Optional["JobRunner"]) -> None:
        with cls._instance_lock:
            cls._instance = runner

    @property
    def store(self) -> CourseStore:
        return self._store or CourseStore.instance()

    @staticmethod
    def _default_engine(cancel_check: Callable[[], None]) -> ContentGenEngine:
        from model_manager import ModelManager

        return ContentGenEngine(ModelManager.instance().text_gen(), cancel_check=cancel_check)

    # ------------------------------------------------------------------ public

    def submit(
        self,
        source: dict,
        outputs: Sequence[str],
        options: GenOptions,
        *,
        instructions: Optional[str] = None,
        rebuild_outline: bool = False,
    ) -> Job:
        """Validate the source, queue the job and start it. Raises `ContentGenError` / `NotFound`."""
        kind = source.get("type")
        if kind not in SOURCE_TYPES:
            raise SourceError("bad_source", f"source.type must be one of {', '.join(SOURCE_TYPES)}.")
        if not outputs:
            raise SourceError("no_outputs", "Choose at least one output.")
        unknown = sorted(set(outputs) - set(OUTPUT_ORDER))
        if unknown:
            raise SourceError("bad_output", f"Unknown output type: {', '.join(unknown)}.")
        ordered = [k for k in OUTPUT_ORDER if k in set(outputs)]

        course_id: Optional[str] = None
        text = ""
        recorded = {"type": kind}
        if kind == "course":
            course_id = source.get("course_id", "")
            self.store.get_course(course_id)
            if not self.store.list_materials(course_id):
                raise SourceError("no_materials", "Add at least one material to the course first.")
            recorded["course_id"] = course_id
        elif kind == "text":
            text = str(source.get("text", ""))
            if not text.strip():
                raise SourceError("empty_text", "The text is empty.")
            recorded["name"] = str(source.get("name", ""))[:120]
            recorded["chars"] = len(text)
        else:
            text = self._session_text(str(source.get("session_id", "")))
            recorded["session_id"] = str(source.get("session_id", ""))

        steps = [JobStep(id="ingest"), JobStep(id="topics"), *[JobStep(id=k) for k in ordered]]
        job = Job(
            job_id=new_id(),
            source=recorded,
            outputs=ordered,
            options=options,
            instructions=(instructions or "").strip() or None,
            rebuild_outline=rebuild_outline,
            steps=steps,
            created_at=now_iso(),
            course_id=course_id,
        )
        live = _Live(job=job, text=text)

        with self._lock:
            if self._active is not None:
                raise JobBusy("job_running", "A generation job is already running.")
            self._active = job.job_id
            self._live[job.job_id] = live
        self.store.save_job(job)
        live.thread = threading.Thread(target=self._run, args=(live,), name=f"content-gen-{job.job_id[:8]}", daemon=True)
        live.thread.start()
        return job

    def get(self, job_id: str) -> Job:
        live = self._live.get(job_id)
        if live is not None:
            with live.cond:
                return live.job.model_copy(deep=True)
        return self.store.load_job(job_id)

    def active_job_id(self) -> Optional[str]:
        return self._active

    def cancel(self, job_id: str) -> Job:
        live = self._live.get(job_id)
        job = self.get(job_id)
        if live is None or job.status in TERMINAL_JOB_STATES:
            raise JobConflict("job_finished", "The job has already finished.")
        live.cancel.set()
        return job

    def wait_events(self, job_id: str, start: int, timeout: float = 15.0):
        """`(events from index start, finished)`; blocks up to `timeout` for news."""
        live = self._live.get(job_id)
        if live is None:
            job = self.store.load_job(job_id)
            return _events_from(job)[start:], True
        with live.cond:
            if len(live.events) <= start and live.job.status not in TERMINAL_JOB_STATES:
                live.cond.wait(timeout)
            return list(live.events[start:]), live.job.status in TERMINAL_JOB_STATES

    def recover_after_restart(self) -> None:
        """A job left running by a stopped backend is recorded as interrupted."""
        try:
            jobs = self.store.list_jobs()
        except Exception:  # noqa: BLE001 - the store may not exist yet
            return
        for job in jobs:
            if job.status in ("queued", "running"):
                for step in job.steps:
                    if step.status == "running":
                        step.status, step.error_code = "failed", "interrupted"
                    elif step.status == "pending":
                        step.status = "skipped"
                job.status, job.finished_at = "interrupted", now_iso()
                self.store.save_job(job)

    def shutdown(self) -> None:
        for live in list(self._live.values()):
            live.cancel.set()

    # ----------------------------------------------------------------- internals

    def _session_text(self, session_id: str) -> str:
        from utils.session_manager import is_path_safe_session_id
        from utils.session_paths import SessionPaths

        if not is_path_safe_session_id(session_id):
            raise SourceError("bad_session", "Invalid session id.")
        candidates = [SessionPaths.summary_path(session_id), SessionPaths.transcript_path(session_id)]
        for path in candidates:
            if path.is_file():
                text = path.read_text(encoding="utf-8", errors="replace")
                if text.strip():
                    return text
        raise NotFound(f"session {session_id} has no summary or transcript")

    def _emit(self, live: _Live, event: dict) -> None:
        event = {**event, "ts": now_iso()}
        with live.cond:
            live.events.append(event)
            live.cond.notify_all()

    def _save(self, live: _Live) -> None:
        try:
            self.store.save_job(live.job)
        except Exception:  # noqa: BLE001
            logger.warning("Could not save job %s", live.job.job_id, exc_info=True)

    def _step(self, live: _Live, step_id: str, status: str, *, detail: Optional[str] = None,
              error_code: Optional[str] = None) -> None:
        with live.cond:
            step = next(s for s in live.job.steps if s.id == step_id)
            step.status = status
            if detail is not None:
                step.detail = detail
            if error_code is not None:
                step.error_code = error_code
            if status == "running":
                step.started_at = now_iso()
            else:
                step.ended_at = now_iso()
                step.stage = step.stage_detail = None
        self._emit(live, {"event": "step", "id": step_id, "status": status, "detail": detail, "error_code": error_code})
        self._save(live)

    def _stage(self, live: _Live, step_id: str, stage: str, detail: str = "") -> None:
        with live.cond:
            step = next(s for s in live.job.steps if s.id == step_id)
            step.stage, step.stage_detail = stage, detail or None
        self._emit(live, {"event": "progress", "id": step_id, "stage": stage, "detail": detail})
        self._save(live)

    def _run(self, live: _Live) -> None:
        job = live.job

        def cancel_check() -> None:
            if live.cancel.is_set():
                raise JobCancelled()

        with live.cond:
            job.status = "running"
        self._emit(live, {"event": "job", "status": "running"})
        current = "ingest"
        try:
            engine = self._engine_factory(cancel_check)
            self._step(live, "ingest", "running")
            materials, course_language, audience = self._load_materials(live, engine)
            self._step(live, "ingest", "done", detail=f"{len(materials)} material(s)")

            options = job.options.model_copy(deep=True)
            if not options.audience and audience:
                options.audience = audience

            current = "topics"
            cancel_check()
            self._step(live, "topics", "running")
            outline, reused, warnings = self._outline(live, engine, materials, options, course_language)
            self._step(live, "topics", "done", detail="reused" if reused else f"{len(outline.topics)} topics")
            if job.course_id is None:
                job.results["outline"] = outline.model_dump()
            if warnings:
                job.results.setdefault("warnings", {})["outline"] = warnings

            failures = 0
            for kind in job.outputs:
                current = kind
                cancel_check()
                self._step(live, kind, "running")
                try:
                    content, found = engine.generate(
                        kind, outline, materials, options,
                        instructions=job.instructions, course_language=course_language)
                except GenerationError as exc:
                    failures += 1
                    self._on_output_failed(live, kind, exc.code, exc.message)
                    continue
                except JobCancelled:
                    raise
                except ContentGenError as exc:
                    failures += 1
                    self._on_output_failed(live, kind, exc.code, exc.message)
                    continue
                except Exception as exc:  # noqa: BLE001
                    logger.exception("Generating %s failed", kind)
                    failures += 1
                    self._on_output_failed(live, kind, "internal_error", str(exc))
                    continue
                self._on_output_ready(live, kind, content, found, materials, course_language, options)
                self._step(live, kind, "done", detail=f"{len(found)} warning(s)" if found else None)

            status = "failed" if failures == len(job.outputs) else "partial" if failures else "completed"
            self._finish(live, status)
        except JobCancelled:
            self._step(live, current, "cancelled")
            self._finish(live, "cancelled")
        except ContentGenError as exc:
            self._step(live, current, "failed", error_code=exc.code, detail=exc.message)
            self._finish(live, "failed", error=exc.message)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Job %s failed", job.job_id)
            self._step(live, current, "failed", error_code="internal_error")
            self._finish(live, "failed", error=str(exc))

    def _load_materials(self, live: _Live, engine: ContentGenEngine):
        job = live.job
        if job.course_id is not None:
            course = self.store.get_course(job.course_id)
            materials = self.store.list_materials(job.course_id)
            if not materials:
                raise SourceError("no_materials", "The course has no materials.")
            return materials, course.get("language"), str(course.get("audience") or "")
        material = ingest_text(live.text, job.source.get("name") or "text.txt", new_id(), engine.settings)
        check_course_totals([material], engine.settings)
        return [material], None, ""

    def _outline(self, live: _Live, engine: ContentGenEngine, materials: Sequence[Material],
                 options: GenOptions, course_language: Optional[str]):
        job = live.job
        if job.course_id is not None and not job.rebuild_outline:
            course = self.store.get_course(job.course_id)
            if not course.get("outline_stale", True):
                try:
                    return self.store.load_outline(job.course_id), True, []
                except NotFound:
                    pass
        outline, warnings = engine.extract_topics(
            materials, options, course_language=course_language,
            on_progress=lambda stage, detail="": self._stage(live, "topics", stage, detail))
        if job.course_id is not None:
            self._stage(live, "topics", "save")
            self.store.save_outline(job.course_id, outline, original=True)
        return outline, False, warnings

    def _on_output_ready(self, live: _Live, kind: str, content: dict, warnings: List[str],
                         materials: Sequence[Material], course_language: Optional[str], options: GenOptions) -> None:
        job = live.job
        if job.course_id is not None:
            self.store.save_generated(job.course_id, kind, content, warnings)
            return
        from .context import source_labels

        language = options.language or course_language or engine_language()
        job.results[kind] = {
            "content": content,
            "warnings": warnings,
            "markdown": to_markdown(kind, content, language=language, source_labels=source_labels(materials)),
        }

    def _on_output_failed(self, live: _Live, kind: str, code: str, message: str) -> None:
        if live.job.course_id is not None:
            self.store.save_failed(live.job.course_id, kind, code, message)
        self._step(live, kind, "failed", error_code=code, detail=message[:300])

    def _finish(self, live: _Live, status: str, error: Optional[str] = None) -> None:
        with live.cond:
            for step in live.job.steps:
                if step.status in ("pending", "running"):
                    step.status = "skipped" if status != "cancelled" else "cancelled"
            live.job.error = error
            live.job.finished_at = now_iso()
            # Status and its event change together, so a reader never sees a finished job without its last event.
            live.job.status = status
            self._emit(live, {"event": "job", "status": status, "error": error})
        self._save(live)
        with self._lock:
            if self._active == live.job.job_id:
                self._active = None


def engine_language() -> str:
    from .limits import load_settings

    return load_settings().language


def _events_from(job: Job) -> List[dict]:
    """Events reconstructed from a finished job record, for a client that connects late."""
    events = [{"event": "step", "id": s.id, "status": s.status, "detail": s.detail,
               "error_code": s.error_code, "ts": s.ended_at or s.started_at} for s in job.steps]
    events.append({"event": "job", "status": job.status, "error": job.error, "ts": job.finished_at})
    return events
