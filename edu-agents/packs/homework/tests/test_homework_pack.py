# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Pack-level tests of #106, run with the core's test kit (contracts §12)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from edu_agents.testing import DryRun, validate_pack

PACK = Path(__file__).resolve().parents[1]
SESSION = {"session": {"sc_session_id": "demo-math-7"}}


def test_static_kit() -> None:
    assert validate_pack(PACK) == []


@pytest.mark.parametrize("locale", ["zh-CN", "en-US"])
def test_dry_run_to_an_approved_draft(locale: str) -> None:
    with DryRun() as dry:
        m = dry.start("homework", SESSION, {"question_count": 3, "grade": 7,
                                            "question_types": ["single_choice", "true_false", "fill_blank"]},
                      locale=locale)
        m = dry.run_to_end(m)
        assert m["status"] == "succeeded"
        art = dry.api("GET", f"/artifacts/{m['outputs'][0]['artifact_id']}").json()
        items = art["content"]["items"]
        assert [i["type"] for i in items] == ["single_choice", "true_false", "fill_blank"]
        assert art["fields"]["locale"] == locale and art["fields"]["grade"] == 7
        assert all(i["evidence"] for i in items)
        writer = next(c for c in dry.mock.calls if c.caller.endswith("/writer"))
        assert f'"output_language": "{locale}"' in writer.messages[1]["content"]


def plan_review(dry: DryRun, params: dict[str, Any]) -> dict[str, Any]:
    return dry.wait(dry.start("homework", SESSION, params, review_plan=True)["id"])


@pytest.mark.parametrize("edit,problem", [
    (lambda s: s.__setitem__("type", "short_answer"), "was not selected by the teacher"),
    (lambda s: s.__setitem__("difficulty", "advanced"), "outside the requested range"),
    (lambda s: s.__setitem__("evidence", ["s0999"]), "cites s0999, which no tool returned"),
    (lambda s: s.update(source="bank", bank_item_id="mat_missing"), "not an approved item"),
])
def test_accept_rules(edit: Any, problem: str) -> None:
    with DryRun() as dry:
        m = plan_review(dry, {"question_count": 2, "grade": 7, "question_types": ["single_choice"],
                              "difficulty": ["basic", "medium"]})
        plan = m["interrupt"]["plan"]
        edit(plan["slots"][0])
        assert dry.resume(m, "edit", {"plan": plan}).status_code == 202
        m = dry.wait(m["id"])
        assert m["interrupt"]["kind"] == "plan_review"
        assert any(problem in p for p in m["interrupt"]["problems"]), m["interrupt"]["problems"]


def test_at_most_three_questions_per_topic() -> None:
    with DryRun() as dry:
        m = plan_review(dry, {"question_count": 4, "grade": 7, "question_types": ["single_choice"]})
        plan = m["interrupt"]["plan"]
        assert m["interrupt"]["problems"] == []          # the fixed-step plan spreads over both topics
        for s in plan["slots"]:
            s["evidence"] = list(plan["slots"][0]["evidence"])
        dry.resume(m, "edit", {"plan": plan})
        m = dry.wait(m["id"])
        assert any("at most 3 questions may come from one topic" in p and "at least 2 topics" in p
                   for p in m["interrupt"]["problems"]), m["interrupt"]["problems"]


def test_class_times_merge_neighbouring_segments() -> None:
    import importlib.util
    spec = importlib.util.spec_from_file_location("hw_exporters", PACK / "exporters.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    class_times = mod.class_times
    ref = lambda i, a, b: {"locator": {"kind": "segment", "seg_id": i, "start_s": a, "end_s": b}}  # noqa: E731
    art = {"evidence": [ref("s1", 192, 200), ref("s2", 202, 220), ref("s3", 605, 620), ref("s4", 3700, 3710)]}
    assert class_times(["s3", "s1", "s2", "s4"], art) == "03:12-03:40, 10:05-10:20, 1:01:40-1:01:50"
    assert class_times(["s9"], art) == "s9"


def _bank_item(dry: DryRun) -> Any:
    from edu_agents.models import MaterialDraft, Source
    return dry.services.store.put(MaterialDraft(type="core.item", title="bank q", source=Source(kind="upload"), fields={
        "stem": "鸡兔共 10 只，脚 28 只，兔有几只？", "type": "fill_blank", "answer": "4", "status": "approved",
        "knowledge_points": ["kp-1"]}))


def test_bank_item_found_by_the_planner_is_reused_without_a_write_call() -> None:
    with DryRun(behaviour={"planner": "bank"}) as dry:
        item = _bank_item(dry)
        m = dry.wait(dry.start("homework", {**SESSION, "bank": [{"material_id": item.id}]},
                               {"question_count": 2, "grade": 7, "question_types": ["fill_blank"]})["id"])
        assert m["interrupt"]["kind"] == "output_review"
        art = dry.api("GET", f"/artifacts/{m['outputs'][0]['artifact_id']}").json()
        q1, q2 = art["content"]["items"]
        assert q1["stem"].startswith("鸡兔共 10 只") and q1["bank_item_id"] == item.id
        writer_slots = [c.messages[1]["content"] for c in dry.mock.calls if c.caller.endswith("/writer")]
        assert len(writer_slots) == 1 and '"id": "q2"' in writer_slots[0] and '"id": "q1"' not in writer_slots[0]


def test_bank_item_not_returned_by_a_tool_is_rejected() -> None:
    """The evidence guard applies to every plan, including a teacher's edit (runtime §3)."""
    with DryRun() as dry:
        item = _bank_item(dry)
        m = dry.wait(dry.start("homework", {**SESSION, "bank": [{"material_id": item.id}]},
                               {"question_count": 2, "grade": 7, "question_types": ["fill_blank"]},
                               review_plan=True)["id"])
        plan = m["interrupt"]["plan"]
        plan["slots"][0].update(source="bank", bank_item_id=item.id)
        assert dry.resume(m, "edit", {"plan": plan}).status_code == 202
        m = dry.wait(m["id"])
        assert m["interrupt"]["kind"] == "plan_review"
        assert any(f"cites {item.id}" in p for p in m["interrupt"]["problems"])
