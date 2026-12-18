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


def _hooks(segments: list[dict[str, Any]]) -> Any:
    import importlib.util
    spec = importlib.util.spec_from_file_location("hw_hooks", PACK / "hooks.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    class Hooks(mod.HomeworkHooks):
        def _segments(self, ctx: Any) -> list[dict[str, Any]]:
            return segments
    return mod, Hooks()


READING = "A man is literally what he thinks, his character being the complete sum of all his thoughts."
SEGMENTS = [
    {"seg_id": "s1", "start_s": 60, "end_s": 70, "text": READING},
    {"seg_id": "s2", "start_s": 400, "end_s": 410, "text": "Circumstance does not make the man; it reveals him to himself."},
    {"seg_id": "s3", "start_s": 3300, "end_s": 3310, "text": "a man is literally what he thinks his character being the "
                                                             "complete sum of all his thought"},
]


def _slot(sid: str, evidence: list[str], **kw: Any) -> dict[str, Any]:
    return {"id": sid, "type": "single_choice", "difficulty": "basic", "source": "generate", "bank_item_id": None,
            "evidence": evidence, **kw}


def test_two_slots_on_a_passage_read_twice_are_a_plan_problem() -> None:
    _, hooks = _hooks(SEGMENTS)
    problems = hooks._repeats([_slot("q1", ["s1"]), _slot("q2", ["s2"]), _slot("q3", ["s3"])], None)
    assert len(problems) == 1 and problems[0].startswith("q1 (01:00) and q3 (55:00) cite the same content")
    # several questions on the very same segments stay allowed (the per-topic cap limits them)
    assert hooks._repeats([_slot("q1", ["s1"]), _slot("q2", ["s1"])], None) == []


def test_the_fixed_step_plan_skips_a_topic_that_repeats_another() -> None:
    from types import SimpleNamespace
    _, hooks = _hooks(SEGMENTS)
    topics = [{"topic_id": "t1", "start_s": 0, "end_s": 300, "seg_ids": ["s1"]},
              {"topic_id": "t2", "start_s": 300, "end_s": 3000, "seg_ids": ["s2"]},
              {"topic_id": "t3", "start_s": 3000, "end_s": 3600, "seg_ids": ["s3"]}]

    def call_tool(name: str, args: dict[str, Any]) -> Any:
        return SimpleNamespace(data={"topics": topics} if name == "session_get_topics" else {"seg_ids": args["seg_ids"]})
    ctx = SimpleNamespace(params={"question_count": 4}, call_tool=call_tool)
    plan = hooks.scripted_plan(ctx)
    cited = {e for s in plan["slots"] for e in s["evidence"]}
    assert cited == {"s2", "s3"}            # t1 (s1) repeats the longer t3, so only one of them is used
    assert hooks._repeats(plan["slots"], ctx) == []


def test_repeated_questions_rewrite_the_later_one_never_a_bank_item() -> None:
    mod, _ = _hooks([])
    q = "A cage holds chickens and rabbits with 35 heads and 94 feet; how many rabbits are there?"
    items = [{"slot_id": "q1", "stem": q}, {"slot_id": "q2", "stem": "Why does the teacher check the answer?"},
             {"slot_id": "q3", "stem": q.replace("how many", "how many of them")}]
    assert list(mod._repeated_questions(items)) == ["q3"]
    items[2]["bank_item_id"] = "mat_1"
    assert list(mod._repeated_questions(items)) == ["q1"]


def test_a_repeated_question_is_rewritten_before_the_draft() -> None:
    with DryRun(behaviour={"writer": "same_question_first"}) as dry:
        m = dry.start("homework", SESSION, {"question_count": 2, "grade": 7, "question_types": ["single_choice"]})
        m = dry.wait(m["id"])
        assert m["status"] == "waiting" and m["interrupt"]["kind"] == "output_review", m
        items = dry.api("GET", f"/artifacts/{m['outputs'][0]['artifact_id']}").json()["content"]["items"]
        assert items[0]["stem"].startswith("[q1 v1] A cage holds")
        # the mock pastes the feedback (which quotes q1) into the stem, so it may take a second rewrite
        assert not items[1]["stem"].startswith("[q2 v1]") and "nearly the same question as q1" in items[1]["stem"]
        # the step log says why q2 was written again
        events = dry.api("GET", f"/missions/{m['id']}/events", headers={"Accept": "application/json"}).json()["events"]
        validate = next(e["data"] for e in events if e["type"] == "phase.finished" and e["data"]["phase"] == "validate")
        assert validate["details"][0].startswith("q2: nearly the same question as q1") and validate["details"][-1] == "rewrite q2"
        rewrite = [e["data"] for e in events if e["type"] == "phase.finished" and e["data"]["phase"] == "dispatch"][1]
        assert any(d.startswith("q2: nearly the same question as q1") for d in rewrite["details"])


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
