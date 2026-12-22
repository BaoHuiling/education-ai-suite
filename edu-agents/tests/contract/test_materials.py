# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Material API (contracts §3.5): uploads, keyword query, indexing on import, approval and delete."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from edu_agents.testing import DryRun

PARAMS = {"question_count": 4, "grade": 7}
TRANSCRIPT = "\n".join([
    "[0-10] TEACHER: Today we learn how plants make food from sunlight.",
    "[10-20] TEACHER: This process is called photosynthesis and it happens in the leaves.",
    "[20-30] STUDENT_1: Do plants also need water for it?",
    "[30-40] TEACHER: Yes, water and carbon dioxide; oxygen is given off.",
]).encode()


def done(dry: DryRun, import_id: str, timeout: float = 10) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while True:
        rec = dry.api("GET", f"/imports/{import_id}").json()
        if rec["status"] != "running":
            return rec
        assert time.monotonic() < deadline, rec
        time.sleep(0.05)


def upload(dry: DryRun, mtype: str, files: dict[str, tuple[str, bytes, str]] | None = None, **form: Any) -> Any:
    parts: dict[str, Any] = {"type": (None, mtype)}
    parts.update({k: (None, v if isinstance(v, str) else json.dumps(v)) for k, v in form.items()})
    parts.update(files or {})
    return dry.api("POST", "/materials", files=parts)


def test_session_import_indexes_its_text(dry: DryRun) -> None:
    r = dry.api("POST", "/materials/import/sc-session", json={"sc_session_id": "demo-math-7"})
    assert r.status_code == 202
    rec = dry.api("GET", f"/imports/{r.json()['import_id']}").json()
    index = rec["steps"][-1]
    assert index["step"] == "index" and index["status"] == "done"
    assert index["chunks"] >= 1 and index["semantic"] == "off"
    found = dry.api("GET", "/materials", params={"q": "鸡兔同笼"}).json()
    assert [m["id"] for m in found["items"]] == [r.json()["material"]["id"]] and found["next_cursor"] is None
    assert dry.api("GET", "/materials", params={"q": "photosynthesis"}).json()["items"] == []
    health = dry.api("GET", "/health").json()["retrieval"]
    assert health["keyword"] == "ok" and health["semantic"] == "not_configured" and health["chunks"] >= 1


def test_upload_an_item_then_find_and_delete_it(dry: DryRun) -> None:
    r = upload(dry, "core.item", fields={"stem": "Why do leaves look green?", "type": "short_answer",
                                         "answer": "Chlorophyll reflects green light.", "status": "approved"},
               scope={"class": "7-2"})
    assert r.status_code == 202 and r.json()["status"] == "running"
    rec = done(dry, r.json()["import_id"])
    assert rec["status"] == "done", rec
    assert [s["step"] for s in rec["steps"]] == ["validate", "extract", "register", "index"]
    mat = dry.api("GET", f"/materials/{rec['material_id']}").json()
    assert mat["source"]["kind"] == "upload" and mat["scope"] == {"school": "default", "teacher": "local", "class": "7-2"}
    assert mat["title"] == "Question item"                      # no title, no file: the type's name
    assert [m["id"] for m in dry.api("GET", "/materials", params={"q": "chlorophyll"}).json()["items"]] == [mat["id"]]
    assert dry.api("DELETE", f"/materials/{mat['id']}").status_code == 204
    assert dry.api("GET", "/materials", params={"q": "chlorophyll"}).json()["items"] == []


def test_upload_a_session_transcript_extracts_and_indexes(dry: DryRun) -> None:
    r = upload(dry, "sc.session", {"transcript_ts": ("class.txt", TRANSCRIPT, "text/plain")}, title="Biology 7",
               fields={"sc_session_id": "offline-1"})
    rec = done(dry, r.json()["import_id"])
    assert rec["status"] == "done", rec
    mat = dry.api("GET", f"/materials/{rec['material_id']}").json()
    assert mat["title"] == "Biology 7" and mat["fields"]["segment_count"] == 4 and "segments" in mat["derived"]
    assert mat["files"][0]["name"] == "class.txt"
    assert [m["id"] for m in dry.api("GET", "/materials", params={"q": "photosynthesis", "type": "sc.session"})
            .json()["items"]] == [mat["id"]]


def test_upload_problems_are_reported_before_the_import(dry: DryRun) -> None:
    def err(r: Any) -> tuple[int, str]:
        return r.status_code, r.json()["error"]["code"]

    assert err(upload(dry, "core.nothing")) == (400, "unknown_type")
    assert err(upload(dry, "sc.session")) == (400, "invalid_files")                       # transcript_ts missing
    assert err(upload(dry, "sc.session", {"transcript_ts": ("a.txt", b"x", "text/plain"),
                                          "slides": ("b.pdf", b"x", "application/pdf")})) == (400, "invalid_files")
    assert err(upload(dry, "sc.session", {"transcript_ts": ("a.png", b"x", "image/png")})) == (400, "invalid_files")
    assert err(upload(dry, "core.item", fields={"stem": 3, "type": "short_answer", "answer": "a"})) == (400, "invalid_fields")
    assert err(upload(dry, "core.item", fields="[1]")) == (400, "invalid_request")
    assert err(dry.api("POST", "/materials", content=b"type=core.item",
                       headers={"content-type": "application/x-www-form-urlencoded"})) == (415, "unsupported_media_type")
    # a required field missing is found when the material is registered: the import fails
    r = upload(dry, "core.item", fields={"type": "short_answer", "answer": "a"})
    rec = done(dry, r.json()["import_id"])
    assert rec["status"] == "failed" and "stem" in rec["error"]


def test_upload_by_path_only_from_this_machine(dry: DryRun, tmp_path: Path) -> None:
    path = tmp_path / "class.txt"
    path.write_bytes(TRANSCRIPT)
    body = {"type": "sc.session", "files": {"transcript_ts": str(path)}, "fields": {"sc_session_id": "offline-2"}}
    r = dry.api("POST", "/materials", json=body)
    assert r.status_code == 202, r.text
    rec = done(dry, r.json()["import_id"])
    assert rec["status"] == "done"
    mat = dry.api("GET", f"/materials/{rec['material_id']}").json()
    assert mat["files"][0]["mime"] == "text/plain" and mat["title"] == "class.txt"

    assert dry.api("POST", "/materials", json={**body, "files": {"transcript_ts": "class.txt"}}).status_code == 400
    with TestClient(dry.client.app, client=("10.1.2.3", 5000)) as remote:
        r = remote.post("/api/v1/materials", json=body)
    assert r.status_code == 403 and r.json()["error"]["code"] == "local_only"


def test_an_approved_draft_becomes_searchable(dry: DryRun) -> None:
    m = dry.start("homework", {"session": {"sc_session_id": "demo-math-7"}}, PARAMS)
    m = dry.run_to_end(m)
    assert m["status"] == "succeeded"
    art = m["outputs"][0]
    state = dry.services.retrieval.state(art["artifact_id"], art["version"])
    assert state["chunks"] == 4
    hits = dry.api("GET", "/materials", params={"q": "worked example", "type": "core.assessment"}).json()["items"]
    assert [h["id"] for h in hits] == [art["artifact_id"]]


def test_the_same_upload_twice_is_one_material(dry: DryRun) -> None:
    files = {"transcript_ts": ("class.txt", TRANSCRIPT, "text/plain")}
    first = done(dry, upload(dry, "sc.session", files, fields={"sc_session_id": "offline-2"}).json()["import_id"])
    again = done(dry, upload(dry, "sc.session", {"transcript_ts": ("renamed.txt", TRANSCRIPT, "text/plain")},
                             title="Another title", fields={"sc_session_id": "offline-2"}).json()["import_id"])
    assert again["status"] == "done" and again["material_id"] == first["material_id"]
    assert [(s["step"], s["status"]) for s in again["steps"]] == [("validate", "done"), ("register", "skipped")]
    assert again["steps"][-1]["duplicate_of"] == first["material_id"]
    assert len(dry.api("GET", "/materials", params={"type": "sc.session", "q": "photosynthesis"}).json()["items"]) == 1

    other = done(dry, upload(dry, "sc.session", files, fields={"sc_session_id": "offline-3"}).json()["import_id"])
    assert other["material_id"] != first["material_id"]          # different fields: a different material

    assert dry.api("DELETE", f"/materials/{first['material_id']}").status_code == 204
    back = done(dry, upload(dry, "sc.session", files, fields={"sc_session_id": "offline-2"}).json()["import_id"])
    assert back["status"] == "done" and back["material_id"] not in (first["material_id"], other["material_id"])
