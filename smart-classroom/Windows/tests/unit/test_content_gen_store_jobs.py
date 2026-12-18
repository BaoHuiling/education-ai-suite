import json
import threading
import time
import zipfile

import pytest

from components.content_gen.engine import ContentGenEngine
from components.content_gen.errors import JobBusy, JobConflict, SourceError
from components.content_gen.ingest import ingest_text
from components.content_gen.jobs import JobRunner
from components.content_gen.limits import Settings
from components.content_gen.models import GenOptions, Material
from components.content_gen.render import EXPORT_FORMATS, export_file
from components.content_gen.render.markdown import to_markdown
from components.content_gen.store import CourseStore, InvalidId, NotFound, RevisionConflict
from tests.mocks.text_gen import FakeTextGen

TEXT = "Photosynthesis converts light into chemical energy. " * 40


@pytest.fixture
def store(tmp_path):
    s = CourseStore(tmp_path / "course_prep")
    s.ensure_root()
    return s


def _course_with_material(store, text=TEXT):
    course = store.create_course("Biology 101", "en", "Grade 8")
    cid = course["course_id"]
    store.save_material(cid, ingest_text(text, "bio.txt", "a" * 32, Settings()))
    return cid


def _runner(store, fake=None, gate=None):
    fake = fake or FakeTextGen()

    def factory(cancel_check):
        if gate is not None:
            original = fake.generate

            class Gated:
                def generate(self, *a, **k):
                    gate.wait(5)
                    return original(*a, **k)

            return ContentGenEngine(Gated(), settings=Settings(), cancel_check=cancel_check,
                                    sleep=lambda _s: None)
        return ContentGenEngine(fake, settings=Settings(), cancel_check=cancel_check, sleep=lambda _s: None)

    return JobRunner(store=store, engine_factory=factory)


def _wait(runner, job_id, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        job = runner.get(job_id)
        if job.status in ("completed", "partial", "failed", "cancelled", "interrupted"):
            return job
        time.sleep(0.02)
    raise AssertionError("job did not finish")


# ------------------------------------------------------------------- store

def test_ids_are_validated_before_touching_the_filesystem(store):
    for bad in ("../etc", "short", "G" * 32, "a" * 31, ""):
        with pytest.raises(InvalidId):
            store.course_dir(bad)
    with pytest.raises(NotFound):
        store.get_course("a" * 32)


def test_course_and_material_round_trip(store):
    cid = _course_with_material(store)
    assert store.get_course(cid)["title"] == "Biology 101"
    assert [m.filename for m in store.list_materials(cid)] == ["bio.txt"]
    assert store.get_course(cid)["outline_stale"] is True
    store.delete_material(cid, "a" * 32)
    assert store.list_materials(cid) == []
    store.delete_course(cid)
    with pytest.raises(NotFound):
        store.get_course(cid)


def test_draft_edit_revert_and_conflict(store):
    cid = _course_with_material(store)
    content = {"overview": "o", "key_points": ["a"], "glossary": []}
    meta = store.save_generated(cid, "summary", content)
    assert (meta.status, meta.revision) == ("draft", 1)

    edited = store.update_draft(cid, "summary", {**content, "overview": "edited"}, 1)
    assert (edited.status, edited.revision) == ("edited", 2)
    with pytest.raises(RevisionConflict):
        store.update_draft(cid, "summary", content, 1)
    with pytest.raises(ValueError):
        store.update_draft(cid, "summary", {"overview": ""}, 2)

    reverted = store.revert_draft(cid, "summary")
    assert reverted.revision == 3 and store.load_draft(cid, "summary")[1]["overview"] == "o"


def test_failed_regeneration_keeps_the_earlier_draft(store):
    cid = _course_with_material(store)
    store.save_generated(cid, "summary", {"overview": "o", "key_points": [], "glossary": []})
    meta = store.save_failed(cid, "summary", "generation_failed", "boom")
    assert meta.status == "draft" and meta.error_code == "generation_failed"
    assert store.load_draft(cid, "summary")[1]["overview"] == "o"
    assert store.save_failed(cid, "lesson_plan", "x", "y").status == "failed"


def test_material_change_marks_outputs_stale(store):
    cid = _course_with_material(store)
    store.save_generated(cid, "summary", {"overview": "o", "key_points": [], "glossary": []})
    store.save_material(cid, ingest_text("more text here", "b.txt", "b" * 32, Settings()))
    assert store.load_meta(cid, "summary").status == "stale"


# ------------------------------------------------------------------ render

SUMMARY = {"overview": "o", "key_points": ["a"], "glossary": [{"term": "t", "definition": "d"}]}
PLAN = {"title": "L", "duration_min": 45, "objectives": ["o"], "resources": ["board"],
        "key_concepts": [{"topic": "t", "concepts": "c"}],
        "sections": [{"phase": "introduction", "minutes": 45, "title": "S", "teacher_activity": "t",
                      "student_activity": "s", "source_refs": ["m1:p1"]}],
        "assessment": {"formative": "a"}, "homework": {"core_assignment": "h"}}


def test_docx_exports_reopen_for_both_kinds(tmp_path):
    import docx

    for kind, content in (("summary", SUMMARY), ("lesson_plan", PLAN)):
        path = export_file(kind, content, "docx", tmp_path, language="en", source_labels={"m1:p1": "bio.pdf page 1"},
                           course_title="Biology 101")
        document = docx.Document(str(path))
        text = "\n".join(p.text for p in document.paragraphs)
        assert "AI draft" in text, kind
        assert path.name == f"Biology-101_{kind}.docx"
    assert any("bio.pdf page 1" in p.text for p in document.paragraphs)      # the source of each section is credited


def test_chinese_docx_sets_an_east_asian_font(tmp_path):
    import docx

    path = export_file("summary", SUMMARY, "docx", tmp_path, language="zh")
    assert "AI 草稿" in docx.Document(str(path)).paragraphs[0].text


def test_pdf_export_says_so_when_libreoffice_is_missing(tmp_path, monkeypatch):
    from components.content_gen.errors import ContentGenError
    from components.content_gen import render

    monkeypatch.setattr(render, "_find_soffice", lambda: None)
    with pytest.raises(ContentGenError) as err:
        export_file("lesson_plan", PLAN, "pdf", tmp_path)
    assert err.value.code == "pdf_unavailable" and err.value.status == 501


def test_markdown_and_zh_labels():
    assert "## Overview" in to_markdown("summary", SUMMARY) and "**t**: d" in to_markdown("summary", SUMMARY)
    assert "概述" in to_markdown("summary", SUMMARY, language="zh")
    plan = to_markdown("lesson_plan", PLAN, source_labels={"m1:p1": "bio.pdf page 1"})
    assert "### Phase 1: Introduction and Context Setting" in plan
    assert "## 1. Lesson Information" in plan and "**Duration:** 45 min" in plan and "bio.pdf page 1" in plan
    assert "第 1 阶段" in to_markdown("lesson_plan", PLAN, language="zh")


@pytest.mark.parametrize("kind,fmt", [("summary", "pptx"), ("lesson_plan", "json"), ("quiz", "docx")])
def test_export_rejects_unavailable_format(tmp_path, kind, fmt):
    from components.content_gen.errors import ContentGenError

    with pytest.raises(ContentGenError) as err:
        export_file(kind, SUMMARY, fmt, tmp_path)
    assert err.value.code == "bad_format"


def test_formats_are_listed_for_both_kinds():
    assert set(EXPORT_FORMATS) == {"summary", "lesson_plan"}
    assert all(formats[0] == "docx" for formats in EXPORT_FORMATS.values())


# -------------------------------------------------------------------- jobs

def test_course_job_stores_every_output(store):
    cid = _course_with_material(store)
    runner = _runner(store)
    job = runner.submit({"type": "course", "course_id": cid}, ["lesson_plan", "summary"], GenOptions())
    done = _wait(runner, job.job_id)
    assert done.status == "completed"
    assert [s.id for s in done.steps] == ["ingest", "topics", "summary", "lesson_plan"]
    assert all(s.status == "done" for s in done.steps)
    assert {m.kind for m in store.list_draft_meta(cid)} == {"summary", "lesson_plan"}
    assert store.load_outline(cid).topics
    assert store.get_course(cid)["outline_stale"] is False
    assert store.load_job(job.job_id).status == "completed"      # persisted


def test_second_run_reuses_the_outline_unless_rebuilt(store):
    cid = _course_with_material(store)
    fake = FakeTextGen()
    runner = _runner(store, fake)
    _wait(runner, runner.submit({"type": "course", "course_id": cid}, ["summary"], GenOptions()).job_id)
    first = [c["kind"] for c in fake.calls].count("outline")
    again = _wait(runner, runner.submit({"type": "course", "course_id": cid}, ["summary"], GenOptions()).job_id)
    assert again.steps[1].detail == "reused" and [c["kind"] for c in fake.calls].count("outline") == first
    _wait(runner, runner.submit({"type": "course", "course_id": cid}, ["summary"], GenOptions(),
                                rebuild_outline=True).job_id)
    assert [c["kind"] for c in fake.calls].count("outline") == first + 1


def test_one_failed_output_makes_the_job_partial(store):
    cid = _course_with_material(store)
    fake = FakeTextGen(overrides={"lesson_plan": lambda *a: "garbage"})
    runner = _runner(store, fake)
    job = _wait(runner, runner.submit({"type": "course", "course_id": cid}, ["summary", "lesson_plan"], GenOptions()).job_id)
    assert job.status == "partial"
    steps = {s.id: s for s in job.steps}
    assert steps["summary"].status == "done" and steps["lesson_plan"].status == "failed"
    assert steps["lesson_plan"].error_code == "generation_failed"
    assert store.load_meta(cid, "lesson_plan").status == "failed"


def test_text_source_returns_results_without_persisting_a_course(store):
    runner = _runner(store)
    job = _wait(runner, runner.submit({"type": "text", "text": TEXT, "name": "notes"}, ["lesson_plan"], GenOptions()).job_id)
    assert job.status == "completed" and job.course_id is None
    assert job.results["lesson_plan"]["content"]["sections"] and "markdown" in job.results["lesson_plan"]
    assert job.results["outline"]["topics"]
    assert "text" not in job.source and job.source["chars"] == len(TEXT)
    assert store.list_courses() == []


def test_session_source_reads_summary_then_transcript(store, monkeypatch, tmp_path):
    from utils.session_paths import SessionPaths

    summary = tmp_path / "summary.md"
    summary.write_text(TEXT, encoding="utf-8")
    monkeypatch.setattr(SessionPaths, "summary_path", staticmethod(lambda sid: summary))
    monkeypatch.setattr(SessionPaths, "transcript_path", staticmethod(lambda sid: tmp_path / "missing.txt"))
    runner = _runner(store)
    job = _wait(runner, runner.submit({"type": "session", "session_id": "s1"}, ["summary"],
                                      GenOptions()).job_id)
    assert job.status == "completed" and job.source["session_id"] == "s1"

    summary.unlink()
    with pytest.raises(NotFound):
        runner.submit({"type": "session", "session_id": "s1"}, ["summary"], GenOptions())


def test_submit_validation(store):
    runner = _runner(store)
    with pytest.raises(SourceError):
        runner.submit({"type": "nope"}, ["summary"], GenOptions())
    with pytest.raises(SourceError):
        runner.submit({"type": "text", "text": "  "}, ["summary"], GenOptions())
    with pytest.raises(SourceError):
        runner.submit({"type": "text", "text": TEXT}, [], GenOptions())
    with pytest.raises(SourceError) as bad:
        runner.submit({"type": "text", "text": TEXT}, ["summary", "quiz"], GenOptions())
    assert bad.value.code == "bad_output"
    cid = store.create_course("Empty")["course_id"]
    with pytest.raises(SourceError) as err:
        runner.submit({"type": "course", "course_id": cid}, ["summary"], GenOptions())
    assert err.value.code == "no_materials"
    with pytest.raises(NotFound):
        runner.submit({"type": "course", "course_id": "a" * 32}, ["summary"], GenOptions())


def test_only_one_job_runs_at_a_time_and_it_can_be_cancelled(store):
    gate = threading.Event()
    runner = _runner(store, gate=gate)
    first = runner.submit({"type": "text", "text": TEXT}, ["summary", "lesson_plan"], GenOptions())
    with pytest.raises(JobBusy):
        runner.submit({"type": "text", "text": TEXT}, ["summary"], GenOptions())
    runner.cancel(first.job_id)
    gate.set()
    done = _wait(runner, first.job_id)
    assert done.status == "cancelled"
    assert all(s.status in ("done", "cancelled") for s in done.steps)
    with pytest.raises(JobConflict):
        runner.cancel(first.job_id)
    runner.submit({"type": "text", "text": TEXT}, ["summary"], GenOptions())   # the slot is free again


def test_events_end_with_the_job_event(store):
    runner = _runner(store)
    job = runner.submit({"type": "text", "text": TEXT}, ["summary"], GenOptions())
    seen, index = [], 0
    while True:
        events, finished = runner.wait_events(job.job_id, index, timeout=5)
        seen += events
        index += len(events)
        if finished:
            break
    assert seen[-1]["event"] == "job" and seen[-1]["status"] == "completed"
    assert {e["id"] for e in seen if e["event"] == "step"} == {"ingest", "topics", "summary"}


def test_finished_job_events_are_rebuilt_from_the_record(store):
    runner = _runner(store)
    done = _wait(runner, runner.submit({"type": "text", "text": TEXT}, ["summary"], GenOptions()).job_id)
    fresh = JobRunner(store=store)
    events, finished = fresh.wait_events(done.job_id, 0)
    assert finished and events[-1]["status"] == "completed"


def test_running_jobs_are_marked_interrupted_after_a_restart(store):
    from components.content_gen.models import Job, JobStep

    job = Job(job_id="b" * 32, status="running", source={"type": "text"}, outputs=["summary"],
              steps=[JobStep(id="ingest", status="done"), JobStep(id="topics", status="running"),
                     JobStep(id="summary", status="pending")], created_at="2026-01-01T00:00:00Z")
    store.save_job(job)
    JobRunner(store=store).recover_after_restart()
    saved = store.load_job("b" * 32)
    assert saved.status == "interrupted"
    assert [s.status for s in saved.steps] == ["done", "failed", "skipped"]
