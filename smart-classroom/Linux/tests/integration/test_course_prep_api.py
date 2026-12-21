import io
import time
import zipfile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.v1.endpoints.content_gen import router as content_gen_router
from api.v1.endpoints.course_prep import router as course_prep_router
from components.content_gen.engine import ContentGenEngine
from components.content_gen.jobs import JobRunner
from components.content_gen.limits import Settings
from components.content_gen.store import CourseStore
from tests.mocks.office_files import make_pdf, make_pptx
from tests.mocks.text_gen import FakeTextGen

CP = "/api/v1/course-prep"
CG = "/api/v1/content-gen"
TEXT = ("Photosynthesis converts light into chemical energy inside chloroplasts. " * 30).encode()
BOTH = ["summary", "lesson_plan"]


@pytest.fixture
def client(tmp_path):
    store = CourseStore(tmp_path / "data")
    store.ensure_root()
    CourseStore.configure(tmp_path / "data")
    fake = FakeTextGen()
    JobRunner.configure(JobRunner(
        store=CourseStore.instance(),
        engine_factory=lambda cancel: ContentGenEngine(fake, settings=Settings(), cancel_check=cancel,
                                                       sleep=lambda _s: None)))
    app = FastAPI()
    app.include_router(content_gen_router)
    app.include_router(course_prep_router)
    yield TestClient(app)
    JobRunner.configure(None)
    CourseStore.configure(None)


def _course(client, **body):
    res = client.post(f"{CP}/courses", json={"title": "Biology 101", **body})
    assert res.status_code == 201
    return res.json()["course_id"]


def _upload(client, cid, name="notes.txt", data=TEXT):
    return client.post(f"{CP}/courses/{cid}/materials", files=[("files", (name, io.BytesIO(data)))])


def _wait(client, job_id):
    for _ in range(300):
        job = client.get(f"{CG}/jobs/{job_id}").json()
        if job["status"] in ("completed", "partial", "failed", "cancelled"):
            return job
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def _run(client, cid, outputs, **extra):
    res = client.post(f"{CG}/jobs", json={"source": {"type": "course", "course_id": cid}, "outputs": outputs, **extra})
    assert res.status_code == 202, res.text
    return _wait(client, res.json()["job_id"])


def test_capabilities(client):
    for base in (CP, CG):
        body = client.get(f"{base}/capabilities").json()
        assert {f["extension"] for f in body["formats"]} == {".txt", ".md", ".pdf", ".pptx", ".docx"}
        assert body["outputs"] == [{"id": "summary", "export": ["docx", "md", "pdf"]},
                                   {"id": "lesson_plan", "export": ["docx", "md", "pdf"]}]
        assert body["limits"]["max_files"] == 10 and body["model"]["runs_locally"] is True
        assert body["defaults"]["lesson"]["duration_min"] == 45


def test_full_flow_upload_generate_edit_export(client, tmp_path):
    cid = _course(client, language="en", audience="Grade 8")
    pptx = make_pptx(tmp_path / "deck.pptx", [("Intro", ["Plants make food"]), ("Light", ["Photons"])])
    pdf = make_pdf(tmp_path / "book.pdf", ["Chloroplasts contain chlorophyll pigments for light."])
    res = client.post(f"{CP}/courses/{cid}/materials", files=[
        ("files", ("deck.pptx", pptx.read_bytes())), ("files", ("book.pdf", pdf.read_bytes())),
        ("files", ("notes.txt", TEXT))])
    assert res.status_code == 201, res.text
    body = res.json()
    assert [m["kind"] for m in body["materials"]] == ["pptx", "pdf", "text"] and body["rejected"] == []
    assert body["totals"]["files"] == 3 and body["totals"]["pages_or_slides"] == 3

    job = _run(client, cid, BOTH, options={"lesson": {"duration_min": 60}})
    assert job["status"] == "completed"

    view = client.get(f"{CP}/courses/{cid}").json()
    assert view["outline"] == {"exists": True, "stale": False}
    assert {o["type"]: o["status"] for o in view["outputs"]} == {"summary": "draft", "lesson_plan": "draft"}
    assert view["active_job_id"] is None

    plan = client.get(f"{CP}/courses/{cid}/outputs/lesson_plan").json()
    assert plan["content"]["duration_min"] == 60 and sum(s["minutes"] for s in plan["content"]["sections"]) == 60
    assert "AI draft" in plan["label"] and "Introduction and Context Setting" in plan["markdown"]

    # Edit with the right revision, then with a stale one.
    plan["content"]["title"] = "My plan"
    saved = client.put(f"{CP}/courses/{cid}/outputs/lesson_plan", json={"content": plan["content"], "base_revision": 1})
    assert saved.status_code == 200 and saved.json()["status"] == "edited" and saved.json()["revision"] == 2
    assert saved.json()["content"]["title"] == "My plan"
    stale = client.put(f"{CP}/courses/{cid}/outputs/lesson_plan", json={"content": plan["content"], "base_revision": 1})
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "stale_revision"
    bad = client.put(f"{CP}/courses/{cid}/outputs/lesson_plan", json={"content": {"title": "x"}, "base_revision": 2})
    assert bad.status_code == 400 and bad.json()["detail"]["code"] == "invalid_content"
    reverted = client.post(f"{CP}/courses/{cid}/outputs/lesson_plan/revert").json()
    assert reverted["content"]["title"] == "Lesson" and reverted["status"] == "draft"

    # Exports
    docx_res = client.get(f"{CP}/courses/{cid}/outputs/lesson_plan/export")
    assert docx_res.status_code == 200 and docx_res.content[:2] == b"PK"
    assert "Biology-101_lesson_plan.docx" in docx_res.headers["content-disposition"]
    assert "## Overview" in client.get(f"{CP}/courses/{cid}/outputs/summary/export?format=md").text
    assert client.get(f"{CP}/courses/{cid}/outputs/summary/export?format=json").status_code == 400
    assert client.get(f"{CP}/courses/{cid}/outputs/summary/export?format=pptx").status_code == 400
    archive = client.get(f"{CP}/courses/{cid}/export")
    names = zipfile.ZipFile(io.BytesIO(archive.content)).namelist()
    assert sorted(names) == ["Biology-101_lesson_plan.docx", "Biology-101_summary.docx"]


def test_generating_one_output_leaves_the_other_untouched(client):
    cid = _course(client)
    _upload(client, cid)
    assert _run(client, cid, ["summary"])["status"] == "completed"
    outputs = {o["type"]: o["status"] for o in client.get(f"{CP}/courses/{cid}/outputs").json()["outputs"]}
    assert outputs == {"summary": "draft", "lesson_plan": "none"}


def test_regenerate_one_output_with_instructions(client):
    cid = _course(client)
    _upload(client, cid)
    _run(client, cid, ["summary"])
    res = client.post(f"{CP}/courses/{cid}/outputs/summary/regenerate", json={"instructions": "Be shorter"})
    assert res.status_code == 202
    assert _wait(client, res.json()["job_id"])["status"] == "completed"
    assert client.get(f"{CP}/courses/{cid}/outputs/summary").json()["revision"] == 2


def test_upload_rejections_are_reported_per_file(client):
    cid = _course(client)
    res = client.post(f"{CP}/courses/{cid}/materials", files=[
        ("files", ("slides.ppt", b"old format")), ("files", ("ok.txt", TEXT)), ("files", ("fake.pdf", b"nope nope"))])
    body = res.json()
    assert res.status_code == 201 and len(body["materials"]) == 1
    assert {r["filename"]: r["code"] for r in body["rejected"]} == {
        "slides.ppt": "unsupported_type", "fake.pdf": "corrupt_file"}

    only_bad = client.post(f"{CP}/courses/{cid}/materials", files=[("files", ("a.exe", b"MZ"))])
    assert only_bad.status_code == 415 and only_bad.json()["detail"]["code"] == "unsupported_type"
    assert client.post(f"{CP}/courses/{cid}/materials").status_code == 400


def test_oversized_upload_is_cut_off(client, monkeypatch):
    from components.content_gen import limits
    from components.content_gen.limits import Limits

    monkeypatch.setattr("api.v1.endpoints.course_prep.load_settings",
                        lambda: limits.Settings(limits=Limits(max_file_mb=1)))
    cid = _course(client)
    res = _upload(client, cid, "big.txt", b"x " * (1024 * 1024 + 10))
    assert res.status_code == 413 and res.json()["detail"]["code"] == "file_too_large"
    assert client.get(f"{CP}/courses/{cid}/materials").json()["materials"] == []


def test_pasted_text_and_material_text_preview(client):
    cid = _course(client)
    res = client.post(f"{CP}/courses/{cid}/materials", data={"text": TEXT.decode(), "name": "pasted.txt"})
    assert res.status_code == 201
    mid = res.json()["materials"][0]["material_id"]
    preview = client.get(f"{CP}/courses/{cid}/materials/{mid}/text").json()
    assert preview["text"].startswith("[para-1]") and preview["truncated"] is False
    assert client.delete(f"{CP}/courses/{cid}/materials/{mid}").json()["deleted"] is True


def test_outline_edit_marks_outputs_stale(client):
    cid = _course(client)
    _upload(client, cid)
    _run(client, cid, ["summary"])
    outline = client.get(f"{CP}/courses/{cid}/outline").json()["outline"]
    outline["topics"][0]["title"] = "Renamed topic"
    outline["topics"].append({"id": "", "title": "Added by teacher", "key_points": ["x"], "source_refs": ["m9:p9"]})
    saved = client.put(f"{CP}/courses/{cid}/outline", json=outline).json()["outline"]
    ids = [t["id"] for t in saved["topics"]]
    assert len(ids) == len(set(ids)) and saved["topics"][-1]["source_refs"] == []
    assert client.get(f"{CP}/courses/{cid}/outputs/summary").json()["status"] == "stale"
    assert client.put(f"{CP}/courses/{cid}/outline", json={**outline, "topics": []}).status_code == 400


def test_edited_outline_is_used_for_the_next_run(client):
    cid = _course(client)
    _upload(client, cid)
    _run(client, cid, ["summary"])
    outline = client.get(f"{CP}/courses/{cid}/outline").json()["outline"]
    outline["topics"][0]["title"] = "Teacher's own topic"
    client.put(f"{CP}/courses/{cid}/outline", json=outline)
    job = _run(client, cid, ["lesson_plan"])
    assert job["steps"][1]["detail"] == "reused"
    assert client.get(f"{CP}/courses/{cid}/outline").json()["outline"]["topics"][0]["title"] == "Teacher's own topic"


def test_text_source_job_through_the_engine_api(client):
    res = client.post(f"{CG}/jobs", json={"source": {"type": "text", "text": TEXT.decode()}, "outputs": BOTH})
    assert res.status_code == 202
    job = _wait(client, res.json()["job_id"])
    assert job["results"]["summary"]["content"]["overview"] and job["results"]["lesson_plan"]["markdown"]
    events = [line for line in client.get(f"{CG}/jobs/{job['job_id']}/events").text.splitlines() if line.strip()]
    assert '"event": "job"' in events[-1] and '"completed"' in events[-1]


def test_job_request_validation_and_errors(client):
    assert client.post(f"{CG}/jobs", json={"source": {"type": "course"}, "outputs": ["summary"]}).status_code == 422
    assert client.post(f"{CG}/jobs", json={"source": {"type": "text", "text": "x"}, "outputs": []}).status_code == 422
    for removed in ("quiz", "trivia", "presentation"):
        res = client.post(f"{CG}/jobs", json={"source": {"type": "text", "text": "x"}, "outputs": [removed]})
        assert res.status_code == 422, removed
    missing = client.post(f"{CG}/jobs", json={"source": {"type": "course", "course_id": "a" * 32}, "outputs": ["summary"]})
    assert missing.status_code == 404
    empty = _course(client)
    no_material = client.post(f"{CG}/jobs", json={"source": {"type": "course", "course_id": empty}, "outputs": ["summary"]})
    assert no_material.status_code == 400 and no_material.json()["detail"]["code"] == "no_materials"
    assert client.get(f"{CG}/jobs/{'a' * 32}").status_code == 404
    assert client.get(f"{CG}/jobs/not-an-id").status_code == 404


def test_course_listing_update_and_delete(client):
    cid = _course(client)
    _upload(client, cid)
    listed = client.get(f"{CP}/courses").json()["courses"]
    assert listed[0]["course_id"] == cid and listed[0]["material_count"] == 1
    assert client.patch(f"{CP}/courses/{cid}", json={"title": "Renamed"}).json()["title"] == "Renamed"
    assert client.delete(f"{CP}/courses/{cid}").json()["deleted"] is True
    assert client.get(f"{CP}/courses/{cid}").status_code == 404
    assert client.get(f"{CP}/courses/{cid}/outputs/summary").status_code == 404


def test_output_types_are_validated(client):
    cid = _course(client)
    for removed in ("poem", "quiz", "trivia", "presentation"):
        assert client.get(f"{CP}/courses/{cid}/outputs/{removed}").status_code == 404, removed
    listing = client.get(f"{CP}/courses/{cid}/outputs").json()["outputs"]
    assert [(o["type"], o["status"]) for o in listing] == [("summary", "none"), ("lesson_plan", "none")]
