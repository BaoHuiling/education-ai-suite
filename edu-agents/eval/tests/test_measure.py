# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Measurements from a saved run: PTL run 46 (ptl-run/NOTES.md, "Planning fixes"), class text replaced."""

import json
from pathlib import Path

import measure as M
from common import read_json, write_json


def test_measurements_of_the_saved_run(run46: Path) -> None:
    x = M.measure(run46)
    assert x["draft"] is True
    assert x["wall_s"] == 82.0
    assert x["runtime_wall_s"] == 82.0
    assert x["llm"]["total"] == 6
    assert {r: v["calls"] for r, v in x["llm"]["by_role"].items()} == {"planner": 2, "writer": 4}
    assert x["llm"]["by_role"]["planner"]["prompt_tokens"] == 2013 + 5248
    assert x["llm"]["finish_reasons"] == {"tool_calls": 2, "stop": 4}
    assert x["plan_source"] == "llm"
    assert x["fallback"] is None
    assert x["invalid_outputs"] == {"planner": 0, "writer": 0}
    assert x["writer_json_repairs"] == {"measured": True, "replies": 4, "repaired": 0}
    assert x["rewrites"] == {"after_validate": 2, "after_critic": 0, "questions": 2}
    assert x["critic"] == []
    assert x["warnings"] == ["q01: mentions evidence ids s0005; students never see them"]
    assert x["class_span"] == {"start_s": 18.0, "end_s": 275.0, "span_s": 257.0, "class_s": 275.0, "fraction": 0.935}
    assert x["done_criterion"] == {"applies": False, "limit_s": 600, "met": None}     # 45 min: does not apply


def test_done_criterion_applies_from_60_minutes(run46: Path) -> None:
    case = read_json(run46 / "case.json")
    write_json(run46 / "case.json", {**case, "length_min": 70})
    assert M.measure(run46)["done_criterion"] == {"applies": True, "limit_s": 600, "met": True}


def test_a_broken_writer_reply_counts_as_a_repair(run46: Path) -> None:
    f = run46 / "captures" / "052-200.json"
    c = read_json(f)
    msg = c["response"]["choices"][0]["message"]
    msg["content"] = msg["content"].replace('"q03",', '"q03"', 1)
    write_json(f, c)
    assert M.measure(run46)["writer_json_repairs"] == {"measured": True, "replies": 4, "repaired": 1}


def test_without_captures_repairs_are_not_measured(run46: Path) -> None:
    for f in (run46 / "captures").glob("*.json"):
        f.unlink()
    assert M.measure(run46)["writer_json_repairs"] == {"measured": False, "replies": 0, "repaired": 0}


def test_capture_roles_pair_in_order_and_skip_the_probe(run46: Path) -> None:
    caps = M.captures_of(run46 / "captures")
    probe = {"status": 200, "request": {"tools": [{"function": {"name": "ping"}}]}}
    events = M.events_of(run46)
    assert M.capture_roles([probe, *caps], events) == [None, "planner", "planner", "writer", "writer", "writer",
                                                       "writer"]


def test_capture_roles_fall_back_when_a_pair_contradicts_the_request(run46: Path) -> None:
    caps = M.captures_of(run46 / "captures")
    events = M.events_of(run46)
    calls = [e for e in events if e["type"] == "llm.call"]
    calls[1]["data"]["role"], calls[2]["data"]["role"] = "writer", "planner"     # as if a writer overlapped
    assert M.capture_roles(caps, events) == ["planner", "planner", "writer", "writer", "writer", "writer"]


def test_a_budget_without_wall_time(run46: Path) -> None:
    write_json(run46 / "mission.json", {**read_json(run46 / "mission.json"), "budget": {"wall_s": None}})
    assert M.measure(run46)["runtime_wall_s"] is None


def test_capture_roles_fall_back_to_the_request_content(run46: Path) -> None:
    caps = M.captures_of(run46 / "captures")[1:]          # one capture lost: counts differ
    assert M.capture_roles(caps, M.events_of(run46)) == ["planner", "writer", "writer", "writer", "writer"]
    critic = {"status": 200, "request": {"messages": [{"role": "user", "content": "ITEMS: []"}]}}
    assert M.capture_roles([critic], []) == ["critic"]


def test_measurements_of_a_fallback_run_with_critic_passes(run2: Path) -> None:
    """The event texts here are edu-agents' own (PTL run 2, the code m2/integration started from)."""
    x = M.measure(run2)
    assert x["plan_source"] == "scripted_fallback" and x["fallback"] == "planner_invalid_output"
    assert x["invalid_outputs"] == {"planner": 2, "writer": 0}
    assert {r: v["calls"] for r, v in x["llm"]["by_role"].items()} == {"planner": 3, "writer": 6, "critic": 3}
    assert x["llm"]["finish_reasons"] == {"tool_calls": 1, "error": 2, "stop": 9}
    assert x["writer_json_repairs"] == {"measured": True, "replies": 6, "repaired": 2}
    assert x["rewrites"] == {"after_validate": 0, "after_critic": 2, "questions": 8}
    assert x["critic"] == [{"summary": "problems", "flagged": ["q1", "q2", "q3", "q4"]}] * 3
    assert len(x["warnings"]) == 4 and x["warnings"][1] == "q2: not answerable from the cited class segments"
    assert x["class_span"] == {"start_s": 240.0, "end_s": 891.0, "span_s": 651.0, "class_s": 1030.0,
                               "fraction": 0.632}
    assert x["wall_s"] == 157.0 and x["draft"] is True


def test_a_mission_stopped_at_another_interrupt_has_no_draft(run46: Path) -> None:
    write_json(run46 / "case.json", {**read_json(run46 / "case.json"), "length_min": 70})
    ev = read_json(run46 / "events.json")
    last = next(e for e in ev["events"] if e["type"] == "interrupt.opened")
    last["data"]["interrupt"]["kind"] = "question"
    write_json(run46 / "events.json", ev)
    x = M.measure(run46)
    assert x["draft"] is False and x["warnings"] == []
    assert x["done_criterion"]["met"] is False


def test_needs_repair() -> None:
    assert not M.needs_repair('{"items": []} and some words after it')    # as parse_json: raw_decode
    assert not M.needs_repair('{"items": []}')
    assert not M.needs_repair('Here it is:\n```json\n{"items": [1, 2]}\n```')
    assert not M.needs_repair("no JSON at all")
    assert M.needs_repair('{"items": [{"a": 1} {"b": 2}]}')
    assert M.needs_repair('{"items": [{"a": 1},]}')
    assert M.needs_repair('{"items": [{"a": 1}')


def ev(seq: int, type_: str, **data: object) -> dict:
    return {"seq": seq, "type": type_, "ts": f"2026-12-23T03:00:{seq:02d}Z", "data": data}


def test_fallback_invalid_outputs_critic_and_rewrites() -> None:
    events = [
        ev(1, "mission.status", status="queued"),
        ev(2, "llm.call", role="planner", latency_ms=1000, finish_reason="error", usage={}),
        ev(3, "phase.finished", phase="planner", summary="invalid output", details=["the reply was not a tool call"]),
        ev(4, "llm.call", role="planner", latency_ms=1000, finish_reason="length", usage={}),
        ev(5, "phase.finished", phase="planner", summary="invalid output"),
        ev(6, "log", level="info", message="planner fallback: planner_invalid_output"),
        ev(7, "tool.result", tool="item_generate", ok=False, error={"code": "invalid_model_output"}),
        ev(8, "tool.result", tool="item_generate", ok=True, error=None),
        ev(9, "phase.finished", phase="critic", summary="problems",
           details=["q02: not answerable from the cited class segments", "q04: the key is wrong", "rewrite q02, q04"]),
        ev(10, "phase.finished", phase="critic", summary="passed"),
    ]
    assert M.fallback_code(events) == "planner_invalid_output"
    assert M.invalid_outputs(events) == {"planner": 2, "writer": 1}
    assert M.llm_calls(events)["finish_reasons"] == {"error": 1, "length": 1}
    assert M.critic_verdicts(events) == [{"summary": "problems", "flagged": ["q02", "q04"]},
                                         {"summary": "passed", "flagged": []}]
    assert M.rewrites(events) == {"after_validate": 0, "after_critic": 1, "questions": 2}


def test_a_mission_without_a_draft(tmp_path: Path) -> None:
    mdir = tmp_path / "m"
    write_json(mdir / "case.json", {"length_min": 70})
    write_json(mdir / "mission.json", {"status": "failed", "plan_source": "llm", "budget": {"wall_s": {"used": 40.0}},
                                       "interrupt": None})
    write_json(mdir / "events.json", {"events": [ev(1, "mission.status", status="queued"),
                                                 ev(41, "mission.status", status="failed")]})
    x = M.measure(mdir)
    assert x["draft"] is False and x["wall_s"] is None and x["ended_s"] == 40.0
    assert x["warnings"] == [] and x["class_span"] is None
    assert x["done_criterion"] == {"applies": True, "limit_s": 600, "met": False}


def test_questions_carry_the_requested_type_and_the_cited_times(run46: Path) -> None:
    qs = M.questions(run46)
    assert [q["slot_id"] for q in qs] == ["q01", "q02", "q03", "q04"]
    assert qs[0]["requested"] == {"type": "single_choice", "difficulty": "basic"}
    assert qs[0]["evidence"][0] == {"seg_id": "s0005", "start_s": 18.0, "end_s": 20.0}
    assert qs[0]["stem"] == "stem placeholder"


def test_remeasure_keeps_the_ratings(run46: Path) -> None:
    root = run46.parents[1]
    q = {**M.questions(run46)[1], "rating": {"verdicts": {"answerable": {"pass": True}}}}
    write_json(root / "results.json", {"missions": [{"dir": "missions/ptl-run46", "questions": [q]}]})
    out = M.remeasure(root)
    m = out["missions"][0]
    assert m["measurements"]["llm"]["total"] == 6
    assert m["questions"][1]["rating"] == q["rating"]
    assert "rating" not in m["questions"][0]
    assert json.loads((root / "results.json").read_text(encoding="utf-8"))["missions"][0]["questions"][1]["rating"]
