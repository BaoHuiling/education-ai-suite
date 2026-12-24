# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Events (contracts §2.5), OpenAPI document, exports, Material API, health, restart recovery."""

from __future__ import annotations

import io
import json
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from edu_agents.config import REPO_ROOT
from edu_agents.testing import DryRun

pytestmark = pytest.mark.contract

SESSION = {"session": {"sc_session_id": "demo-math-7"}}
PARAMS = {"question_count": 4, "grade": 7}
OPENAPI = REPO_ROOT / "docs" / "openapi.json"


def draft(dry: DryRun) -> dict[str, Any]:
    return dry.wait(dry.start("homework", SESSION, PARAMS)["id"])


def parse_sse(text: str) -> list[dict[str, Any]]:
    out = []
    for block in text.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line and not line.startswith(":"))
        if "id" in fields:
            out.append({"seq": int(fields["id"]), "type": fields["event"], "data": json.loads(fields["data"])})
    return out


# --- events -------------------------------------------------------------------------------------

def test_event_replay_has_no_gaps_or_duplicates(dry: DryRun) -> None:
    m = draft(dry)
    dry.resume(m, "approve")
    m = dry.wait(m["id"])
    page = dry.api("GET", f"/missions/{m['id']}/events", headers={"Accept": "application/json"}).json()["events"]
    seqs = [e["seq"] for e in page]
    assert seqs == list(range(1, len(seqs) + 1))
    types = {e["type"] for e in page}
    assert {"mission.status", "phase.started", "phase.finished", "tool.called", "tool.result", "llm.call",
            "interrupt.opened", "interrupt.resolved", "artifact.version", "budget"} <= types
    for k in (0, 7, len(seqs) - 1):
        tail = dry.api("GET", f"/missions/{m['id']}/events", params={"after": k},
                       headers={"Accept": "application/json"}).json()["events"]
        assert [e["seq"] for e in tail] == seqs[k:]


def test_sse_stream_resumes_from_last_event_id(dry: DryRun) -> None:
    m = draft(dry)
    dry.resume(m, "approve")
    m = dry.wait(m["id"])                              # finished: the stream ends after the last event
    full = parse_sse(dry.api("GET", f"/missions/{m['id']}/events").text)
    assert [e["seq"] for e in full] == list(range(1, len(full) + 1))
    rest = parse_sse(dry.api("GET", f"/missions/{m['id']}/events", headers={"Last-Event-ID": "10"}).text)
    assert rest == full[10:]


def test_events_carry_no_tool_arguments(dry: DryRun) -> None:
    m = draft(dry)
    page = dry.api("GET", f"/missions/{m['id']}/events", headers={"Accept": "application/json"}).json()["events"]
    for e in page:
        if e["type"] == "tool.called":
            assert set(e["data"]) <= {"tool", "call_id", "args_digest", "display", "display_msg"}
        assert "鸡兔" not in json.dumps(e["data"], ensure_ascii=False)   # no transcript text in the log


def test_the_step_log_shows_what_the_agent_decided(dry: DryRun) -> None:
    """The reference UI shows the agent's steps from the events alone: what was read, the plan, the checks."""
    m = draft(dry)
    page = dry.api("GET", f"/missions/{m['id']}/events", headers={"Accept": "application/json"}).json()["events"]
    shown = {e["data"]["tool"]: e["data"]["display"] for e in page if e["type"] == "tool.called"}
    assert shown["session_get_segments"] == "topics t1, t2"
    writes = sorted(e["data"]["display"] for e in page if e["type"] == "tool.called" and e["data"]["tool"] == "item_generate")
    assert [w.split(" from ")[0] for w in writes] == ["write q1, q2", "write q3, q4"]     # written in parallel
    details = {e["data"]["phase"]: e["data"].get("details", []) for e in page if e["type"] == "phase.finished"}
    assert details["planner"][0].startswith("q1: single_choice, basic, t1 00:")      # where each question comes from
    assert any(d.startswith("w1-q1-q2: q1, q2") for d in details["dispatch"])
    # the reference UI shows codes and values as sentences in the teacher's language
    msgs = {e["data"]["phase"]: e["data"].get("details_msgs", []) for e in page if e["type"] == "phase.finished"}
    assert {"code": "dispatch.batch", "values": {"n": 1, "questions": [1, 2]}} in msgs["dispatch"]
    assert msgs["planner"][0]["code"] == "plan.slot" and msgs["planner"][0]["values"]["question"] == 1
    calls = [e["data"] for e in page if e["type"] == "tool.called" and e["data"]["tool"] == "item_generate"]
    assert all(c["display_msg"]["code"] == "show.generate" for c in calls)


# --- OpenAPI document ---------------------------------------------------------------------------

def test_openapi_document_is_stored_and_current(dry: DryRun) -> None:
    doc = dry.client.app.openapi()
    text = json.dumps(doc, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    if os.environ.get("UPDATE_GOLDEN") == "1":
        OPENAPI.parent.mkdir(exist_ok=True)
        OPENAPI.write_text(text, encoding="utf-8")
    assert OPENAPI.exists(), "run with UPDATE_GOLDEN=1 to create docs/openapi.json"
    assert OPENAPI.read_text(encoding="utf-8") == text, "API changed: review, then UPDATE_GOLDEN=1"
    paths = set(doc["paths"])
    for p in ("/api/v1/agents", "/api/v1/route", "/api/v1/missions", "/api/v1/missions/{mission_id}",
              "/api/v1/missions/{mission_id}/events", "/api/v1/missions/{mission_id}/resume",
              "/api/v1/missions/{mission_id}/cancel", "/api/v1/missions/{mission_id}/retry", "/api/v1/reviews",
              "/api/v1/artifacts/{artifact_id}", "/api/v1/artifacts/{artifact_id}/exports",
              "/api/v1/exports/{export_id}/file", "/api/v1/health"):
        assert p in paths


# --- exports ------------------------------------------------------------------------------------

def test_exports(dry: DryRun) -> None:
    m = draft(dry)
    dry.resume(m, "approve")
    m = dry.wait(m["id"])
    art = m["outputs"][0]["artifact_id"]
    md = dry.api("POST", f"/artifacts/{art}/exports", json={"format": "md"}).json()
    assert md["status"] == "done"
    text = dry.api("GET", f"/exports/{md['export_id']}/file").text
    assert "参考答案" in text and "[q1 v1]" in text
    assert re.search(r"课堂出处: \d\d:\d\d-\d\d:\d\d", text), text
    assert "知识点: kp-1" in text
    js = dry.api("POST", f"/artifacts/{art}/exports", json={"format": "json", "version": 1}).json()
    assert len(json.loads(dry.api("GET", f"/exports/{js['export_id']}/file").text)["items"]) == 4
    dx = dry.api("POST", f"/artifacts/{art}/exports", json={"format": "docx"}).json()
    assert dx["status"] == "done" and dx["mime"].endswith("wordprocessingml.document")
    resp = dry.api("GET", f"/exports/{dx['export_id']}/file")
    assert resp.headers["content-disposition"].rstrip('"').endswith(".docx")
    import docx
    paras = [p.text for p in docx.Document(io.BytesIO(resp.content)).paragraphs]
    assert "参考答案" in paras and any(p.startswith("1. (") for p in paras), paras
    assert any(re.fullmatch(r"课堂出处: \d\d:\d\d-\d\d:\d\d.*", p) for p in paras), paras
    assert "知识点: kp-1" in paras, paras
    bad = dry.api("POST", f"/artifacts/{art}/exports", json={"format": "pptx"})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "unsupported_format"


# --- Material API -------------------------------------------------------------------------------

def test_material_api(dry: DryRun) -> None:
    r = dry.api("POST", "/materials/import/sc-session", json={"sc_session_id": "demo-math-7"})
    assert r.status_code == 202
    first = r.json()
    mat = first["material"]
    assert mat["type"] == "sc.session" and mat["pii"] is True
    assert {f["role"] for f in mat["files"]} == {"transcript_ts", "summary", "topics"}
    imp = dry.api("GET", f"/imports/{first['import_id']}").json()
    assert [s["step"] for s in imp["steps"]] == ["validate", "extract", "register", "index"]
    again = dry.api("POST", "/materials/import/sc-session", json={"sc_session_id": "demo-math-7"}).json()
    assert again["material"]["id"] == mat["id"] and again["material"]["version"] == 1   # unchanged hashes
    assert [x["id"] for x in dry.api("GET", "/materials", params={"type": "sc.session"}).json()["items"]] == [mat["id"]]
    sha = mat["files"][0]["sha256"]
    assert dry.api("GET", f"/blobs/{sha}").status_code == 200
    assert dry.api("GET", "/blobs/sha256:" + "0" * 64).status_code == 404
    assert {t["id"] for t in dry.api("GET", "/types").json()} == {"sc.session", "core.item", "core.assessment"}
    assert dry.api("DELETE", f"/materials/{mat['id']}").status_code == 204
    assert dry.api("GET", "/materials", params={"type": "sc.session"}).json()["items"] == []
    assert dry.api("GET", f"/materials/{mat['id']}").json()["status"] == "deleted"
    bad = dry.api("POST", "/materials/import/sc-session", json={"sc_session_id": "../etc"})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "import_failed"


def test_reimport_after_change_makes_a_new_version(backend: Callable[..., DryRun], tmp_path: Path) -> None:
    import shutil

    from edu_agents.testing import FIXTURE_SESSIONS
    root = tmp_path / "sessions"
    shutil.copytree(FIXTURE_SESSIONS, root)
    dry = backend(sessions_dir=root)
    a = dry.api("POST", "/materials/import/sc-session", json={"sc_session_id": "demo-math-7"}).json()["material"]
    m = dry.start("homework", {"session": {"material_id": a["id"]}}, PARAMS)
    m = dry.wait(m["id"])
    with (root / "demo-math-7" / "raw" / "transcription_ts.txt").open("a", encoding="utf-8") as f:
        f.write("[250-260] 教师: 下课。\n")
    b = dry.api("POST", "/materials/import/sc-session", json={"sc_session_id": "demo-math-7"}).json()["material"]
    assert (b["id"], b["version"]) == (a["id"], 2)
    assert m["inputs"]["session"][0]["version"] == 1          # a running mission keeps its frozen input


# --- agents, route, health ----------------------------------------------------------------------

def test_agents_route_health(dry: DryRun) -> None:
    agents = dry.api("GET", "/agents").json()
    hw = next(a for a in agents if a["id"] == "homework")
    assert hw["available"] is True and hw["params_schema"]["properties"]["question_count"]["maximum"] == 10
    assert [i["name"] for i in hw["inputs"]] == ["session", "bank"]
    route = dry.api("POST", "/route", json={"text": "帮我出一份课后作业"}).json()
    assert route and route[0]["agent"] == "homework"
    assert dry.api("POST", "/route", json={"text": "weather tomorrow"}).json() == []
    health = dry.api("GET", "/health").json()
    assert health["providers"]["default"]["capabilities"]["native_tools"] is True
    assert health["agents"]["homework"] == "ok"


def test_offline_provider_makes_agents_unavailable(backend: Callable[..., DryRun]) -> None:
    dry = backend(behaviour={"offline": "LLM provider offline"})
    hw = dry.api("GET", "/agents").json()[0]
    assert hw["available"] is False and hw["unavailable_reason"] == "LLM provider offline"
    assert hw["unavailable_code"] is None
    r = dry.api("POST", "/missions", json={"agent": "homework", "inputs": SESSION, "params": PARAMS})
    assert r.status_code == 409 and r.json()["error"]["code"] == "agent_unavailable"


def test_sc_down_has_a_code_for_the_ui(backend: Callable[..., DryRun]) -> None:
    dry = backend(behaviour={"offline": "Smart Classroom is not reachable at http://127.0.0.1:8000",
                             "offline_code": "sc_unreachable"})
    hw = dry.api("GET", "/agents").json()[0]
    assert (hw["available"], hw["unavailable_code"]) == (False, "sc_unreachable")


def test_bearer_token(backend: Callable[..., DryRun]) -> None:
    dry = backend(auth_token="secret")
    assert dry.api("GET", "/agents").status_code == 401
    assert dry.api("GET", "/agents", headers={"Authorization": "Bearer secret"}).status_code == 200


# --- restart ------------------------------------------------------------------------------------

def test_waiting_mission_survives_a_restart(tmp_path: Path) -> None:
    with DryRun(data_root=tmp_path) as first:
        m = first.wait(first.start("homework", SESSION, PARAMS)["id"])
        assert m["status"] == "waiting"
    with DryRun(data_root=tmp_path) as second:
        m = second.api("GET", f"/missions/{m['id']}").json()
        assert m["status"] == "waiting" and m["interrupt"]["kind"] == "output_review"
        assert second.resume(m, "revise", {"targets": ["q3"]}).status_code == 202
        m = second.wait(m["id"])
        assert m["status"] == "waiting" and m["round"] == 1
        second.resume(m, "approve")
        assert second.wait(m["id"])["status"] == "succeeded"


def test_running_mission_is_recovered_at_startup(tmp_path: Path) -> None:
    with DryRun(data_root=tmp_path) as first:
        first.services.runner.stop()            # no slot runs it: as if the process died after accepting it
        mid = first.start("homework", SESSION, PARAMS)["id"]
        assert first.api("GET", f"/missions/{mid}").json()["status"] == "queued"
    with DryRun(data_root=tmp_path) as second:
        m = second.wait(mid)
        assert m["status"] == "waiting" and m["interrupt"]["kind"] == "output_review"


def test_accepted_resume_survives_a_crash(tmp_path: Path) -> None:
    with DryRun(data_root=tmp_path) as first:
        m = first.wait(first.start("homework", SESSION, PARAMS, review_plan=True)["id"])
        assert m["interrupt"]["kind"] == "plan_review"
        first.services.runner.stop()
        assert first.resume(m, "approve").status_code == 202
        assert first.api("GET", f"/missions/{m['id']}").json()["status"] == "queued"
    with DryRun(data_root=tmp_path) as second:
        m = second.wait(m["id"])
        assert m["status"] == "waiting" and m["interrupt"]["kind"] == "output_review"


def test_call_ledger_replays_instead_of_calling_again(dry: DryRun) -> None:
    """A node re-run after a crash gets the stored reply: no second SC call, no second budget charge."""
    from edu_agents.llm import ChatRequest
    from edu_agents.runtime.context import Ctx, MissionDeps, WallClock
    m = draft(dry)
    pack = dry.services.packs.get("homework")
    deps = MissionDeps(mission_id=m["id"], pack=pack, services=dry.services, wall=WallClock(0, 600))
    state = {"locale": "zh-CN", "params": PARAMS, "budget": {"llm_calls_limit": 16, "round": 0}}
    before, used = len(dry.mock.calls), m["budget"]["llm_calls"]["used"]
    req = {"messages": [{"role": "user", "content": "SPEC: {\"slots\": []}"}]}
    a = Ctx(state, deps, "replay-node").chat("writer", ChatRequest(**req))
    b = Ctx(state, deps, "replay-node").chat("writer", ChatRequest(**req))
    assert a.content == b.content
    assert len(dry.mock.calls) == before + 1
    assert dry.api("GET", f"/missions/{m['id']}").json()["budget"]["llm_calls"]["used"] == used + 1


def test_waiting_missions_expire(backend: Callable[..., DryRun]) -> None:
    from edu_agents.config import GeoProfile
    dry = backend(profile=GeoProfile(api_version=1, id="t", missions={"waiting_expires_after": "PT1S"}))
    m = draft(dry)
    dry.services.missions.update(m["id"], waiting_since="2000-01-01T00:00:00Z")
    dry.services.runner.expire_waiting()
    m = dry.api("GET", f"/missions/{m['id']}").json()
    assert m["status"] == "cancelled" and m["outcome"]["code"] == "expired"


def test_sc_sessions_lists_what_a_source_offers(dry: DryRun) -> None:
    body = dry.api("GET", "/sc-sessions").json()
    assert body["source"] == "sc_local_dir" and body["sources"] == ["sc_local_dir"]
    by_id = {x["session_id"]: x for x in body["items"]}
    assert by_id["demo-math-7"]["importable"] and not by_id["demo-math-7"]["imported"]
    dry.api("POST", "/materials/import/sc-session", json={"sc_session_id": "demo-math-7"})
    by_id = {x["session_id"]: x for x in dry.api("GET", "/sc-sessions").json()["items"]}
    assert by_id["demo-math-7"]["imported"]
    bad = dry.api("GET", "/sc-sessions", params={"source": "nope"})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "unknown_source"


def test_the_backend_serves_the_reference_ui(tmp_path: Path) -> None:
    ui = tmp_path / "dist"
    ui.mkdir()
    (ui / "index.html").write_text("<!doctype html><title>edu-agents</title>", encoding="utf-8")
    with DryRun(ui_dir=ui) as dry:
        assert "edu-agents" in dry.client.get("/").text
        assert dry.api("GET", "/health").json()["status"] == "ok"      # the API still wins under /api
