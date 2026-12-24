# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Pack-level tests of #106, run with the core's test kit (contracts §12)."""

from __future__ import annotations

import json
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


def test_the_writer_sees_no_evidence_ids_and_items_keep_the_plan_citations() -> None:
    import json
    import re
    with DryRun(behaviour={"writer": "bad_answer_first"}) as dry:     # a rewrite sends PREVIOUS too
        m = dry.run_to_end(dry.start("homework", SESSION, {"question_count": 2, "grade": 7,
                                                           "question_types": ["single_choice"]}))
        art = dry.api("GET", f"/artifacts/{m['outputs'][0]['artifact_id']}").json()["content"]
        writer = [c for c in dry.mock.calls if c.caller.endswith("/writer")]
        assert len(writer) == 2
        assert not any(re.search(r"s\d{4}", json.dumps(c.messages, ensure_ascii=False)) for c in writer)
        assert [i["evidence"] for i in art["items"]] == [s["evidence"] for s in art["plan"]["slots"]]
        # the teacher sees the class text the writer saw, with its time
        for it in art["items"]:
            assert [e["seg_id"] for e in it["excerpts"]] == it["evidence"]
            assert all(e["text"] and e["end_s"] >= e["start_s"] for e in it["excerpts"])


def plan_review(dry: DryRun, params: dict[str, Any]) -> dict[str, Any]:
    return dry.wait(dry.start("homework", SESSION, params, review_plan=True)["id"])


@pytest.mark.parametrize("edit,problem", [
    (lambda s: s.__setitem__("type", "short_answer"), "was not selected by the teacher"),
    (lambda s: s.__setitem__("difficulty", "advanced"), "outside the requested range"),
    (lambda s: s.__setitem__("evidence", ["s0999"]), "cites s0999, which no tool returned"),
    (lambda s: s.update(source="bank", bank_item_id="mat_missing"), "no item bank is attached"),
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


def test_questions_spread_over_the_knowledge_points_at_hand() -> None:
    from types import SimpleNamespace
    segs = [{"seg_id": f"s{i}", "start_s": i, "end_s": i + 1, "text": t} for i, t in enumerate([
        "Diamond is an allotrope of carbon.", "Chirality: a hand is not its mirror image.",
        "Benzene has delocalized electrons."])]
    _, hooks = _hooks(segs)

    def ctx(read: tuple[int, ...], types: list[str]) -> Any:
        pool = [SimpleNamespace(locator=SimpleNamespace(key=lambda i=i: f"s{i}")) for i in read]
        return SimpleNamespace(params={"question_types": types}, evidence_pool=pool, materials=lambda t: [])

    def slot(i: int, point: str, qtype: str) -> dict[str, Any]:
        return {"id": f"q{i}", "type": qtype, "knowledge_point": point, "source": "generate", "evidence": ["s0"]}

    listed = ["carbon allotropes", "chirality", "benzene"]
    plan = {"lesson_knowledge_points": listed, "slots": [
        slot(1, "carbon allotropes", "single_choice"), slot(2, "carbon allotropes", "short_answer"),
        slot(3, "chirality", "single_choice")]}
    both = ["single_choice", "short_answer"]
    # benzene was read, so three points are at hand for three questions: one each
    assert hooks._spread(plan, ctx((0, 1, 2), both)) == [
        "q1, q2 test the same knowledge point; with 3 points at hand, at most 1 questions may test one. "
        "Test other points of the list."]
    # benzene never read: two points at hand, two questions on one point are its even share
    assert hooks._spread(plan, ctx((0, 1), both)) == []
    plan["slots"][1]["type"] = "single_choice"
    assert hooks._spread(plan, ctx((0, 1), both)) == [
        "q1, q2 test the same knowledge point with the same type; use another type"]
    assert hooks._spread(plan, ctx((0, 1), ["single_choice"])) == []     # no other type allowed


def test_slots_added_by_code_always_pass_the_spread_rule() -> None:
    from types import SimpleNamespace
    segs = [{"seg_id": f"s{i}", "start_s": i, "end_s": i + 1, "text": f"line {i}"} for i in range(4)]
    _, hooks = _hooks(segs)
    pool = [SimpleNamespace(locator=SimpleNamespace(key=lambda i=i: f"s{i}")) for i in range(4)]
    for types in (["single_choice"], ["single_choice", "short_answer"], ["true_false", "fill_blank", "short_answer"]):
        for n in (4, 7, 10):
            ctx = SimpleNamespace(params={"question_count": n, "question_types": types}, evidence_pool=pool,
                                  materials=lambda t: [])
            plan = {"lesson_knowledge_points": ["kp a", "kp b", "never read"], "slots": [
                {"id": "q1", "type": types[0], "knowledge_point": "kp a", "difficulty": "basic",
                 "source": "generate", "bank_item_id": None, "evidence": ["s0"]},
                {"id": "q2", "type": types[-1], "knowledge_point": "kp b", "difficulty": "basic",
                 "source": "generate", "bank_item_id": None, "evidence": ["s1"]}]}
            plan, _ = hooks.normalize_plan(plan, ctx)
            assert len(plan["slots"]) == n and hooks._spread(plan, ctx) == [], (types, n, plan["slots"])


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


def _hooks(segments: list[dict[str, Any]], topics: list[dict[str, Any]] | None = None) -> Any:
    import importlib.util
    spec = importlib.util.spec_from_file_location("hw_hooks", PACK / "hooks.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    class Hooks(mod.HomeworkHooks):
        def _segments(self, ctx: Any) -> list[dict[str, Any]]:
            return segments

        def _topics(self, ctx: Any) -> list[dict[str, Any]]:
            return topics or []

        def _summary(self, ctx: Any, room: int = 0) -> str:
            return ""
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
    _, hooks = _hooks(SEGMENTS, [{"topic_id": "t1", "title": "Reading", "start_s": 0, "end_s": 300, "seg_ids": ["s1"]},
                                 {"topic_id": "t2", "title": "Circumstance", "start_s": 300, "end_s": 3000, "seg_ids": ["s2"]},
                                 {"topic_id": "t3", "title": "Reading again", "start_s": 3000, "end_s": 3600,
                                  "seg_ids": ["s3"]}])

    def call_tool(name: str, args: dict[str, Any]) -> Any:
        return SimpleNamespace(data={"seg_ids": args["seg_ids"]})
    ctx = SimpleNamespace(params={"question_count": 4}, call_tool=call_tool)
    plan = hooks.scripted_plan(ctx)
    cited = {e for s in plan["slots"] for e in s["evidence"]}
    assert cited == {"s2", "s3"}            # t1 (s1) repeats the longer t3, so only one of them is used
    assert [s["knowledge_point"] for s in plan["slots"]][:2] == ["Circumstance", "Reading again"]
    assert hooks._repeats(plan["slots"], ctx) == []


def test_a_cited_line_carries_what_was_said_after_it() -> None:
    segs = [{"seg_id": f"s{i}", "start_s": i, "end_s": i + 1, "text": t} for i, t in enumerate(
        ["Which way did the shadow move?", "It got longer.", "And thinner.", "Next topic.",
         "Name a shadow.", "x" * 350, "not reached", "First line.", "Second line."])]
    topics = [{"topic_id": "t1", "start_s": 0, "end_s": 2, "seg_ids": ["s0", "s1"]},
              {"topic_id": "t2", "start_s": 3, "end_s": 6, "seg_ids": ["s3", "s4", "s5", "s6"]}]
    _, hooks = _hooks(segs, topics)
    got = {s["seg_id"]: s["text"] for s in hooks._evidence(["s0", "s4", "s7", "s8"], None)}
    assert got["s0"] == "Which way did the shadow move? It got longer. And thinner."   # s2 is in no topic; t2 ends it
    assert got["s4"] == "Name a shadow. " + "x" * 350                                   # stops after WINDOW_CHARS
    assert got["s7"] == "First line." and got["s8"] == "Second line."                   # no overlap with the next citation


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


class _CriticCtx:
    """What ``critique`` uses of a Ctx: the critic replies with ``solves``; the scratch outlives a pass."""

    def __init__(self, solves: dict[str, dict[str, Any]]):
        self.solves, self.asked, self.sent, self.store = solves, [], [], {}
        self.locale = "en-US"
        self.state = {"counters": {"rewrites": 0, "replans": 0, "teacher_rounds": 0}}
        self.scratch = self

    def get(self, key: str) -> Any:
        return self.store.get(key)

    def put(self, key: str, kind: str, value: Any) -> None:
        self.store[key] = value

    def prompt(self, name: str) -> str:
        return ""

    def chat(self, role: str, req: Any) -> Any:
        import json
        from types import SimpleNamespace
        items = json.loads(req.messages[1]["content"].removeprefix("ITEMS: "))
        self.asked.append([i["slot_id"] for i in items])
        self.sent += items
        return SimpleNamespace(content=json.dumps({"items": [
            {"slot_id": i["slot_id"], "note": "", **self.solves[i["slot_id"]]} for i in items]}))


def _item(sid: str, qtype: str, stem: str, answer: str) -> dict[str, Any]:
    return {"slot_id": sid, "type": qtype, "stem": stem, "options": ["A. x", "B. y"] if qtype == "single_choice" else [],
            "answer": answer, "evidence": ["s1"]}


def test_the_critic_rewrites_only_a_wrong_key_and_solves_each_question_once() -> None:
    from edu_agents.pack_api import Candidate
    from edu_agents.steplog import coded, collecting
    _, hooks = _hooks(SEGMENTS)
    ctx = _CriticCtx({"q1": {"answer": "A"}, "q2": {"answer": "B"}, "q3": {"correct": False}, "q4": {"correct": True}})
    items = [_item("q1", "single_choice", "Which?", "B"), _item("q2", "single_choice", "Who?", "B"),
             _item("q3", "short_answer", "Why?", "Thoughts make the man."),
             _item("q4", "short_answer", "How?", "By thinking.")]
    with collecting():
        crit = hooks.critique(Candidate(content={"items": items}), ctx)
        unsure = coded(crit.warnings[0])
    assert unsure == {"code": "critic.unsure", "values": {"question": 3}}     # shown in the teacher's UI language
    # objective questions are solved without the key; a short answer's reference answer is judged
    assert "answer" not in ctx.sent[0] and ctx.sent[2]["reference_answer"] == "Thoughts make the man."
    # a wrong key is rewritten; a short answer judged wrong goes to the teacher
    assert list(crit.items) == ["q1"] and "a blind solve gave 'A', but the key is 'B'" in crit.items["q1"][0]
    assert crit.warnings == ["Question 3: the AI-generated answer may be inaccurate; please check it."]
    ctx.state["counters"]["rewrites"] = 1

    # the rewrite came back unchanged: nothing is solved again, and the teacher checks q1 too
    crit = hooks.critique(Candidate(content={"items": items}), ctx)
    assert ctx.asked == [["q1", "q2", "q3", "q4"]] and crit.items == {}
    assert [w.split(":")[0] for w in crit.warnings] == ["Question 1", "Question 3"]

    # a changed question is solved again, alone
    items[0] = _item("q1", "single_choice", "Which one?", "B")
    ctx.solves["q1"] = {"answer": "B"}
    crit = hooks.critique(Candidate(content={"items": items}), ctx)
    assert ctx.asked[-1] == ["q1"] and crit.items == {} and len(crit.warnings) == 1


def test_a_replayed_critic_pass_still_asks_for_the_rewrite() -> None:
    from edu_agents.pack_api import Candidate
    _, hooks = _hooks(SEGMENTS)
    ctx = _CriticCtx({"q1": {"answer": "A"}})
    cand = Candidate(content={"items": [_item("q1", "single_choice", "Which?", "B")]})
    first, again = hooks.critique(cand, ctx), hooks.critique(cand, ctx)
    assert list(first.items) == list(again.items) == ["q1"] and ctx.asked == [["q1"]]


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
        brief = next(c for c in dry.mock.calls if c.caller.endswith("/planner")).messages[1]["content"]
        assert '"source": "bank"' in brief                     # the bank rule is shown only with a bank


def test_the_brief_puts_the_class_summary_before_the_topics() -> None:
    with DryRun() as dry:
        dry.wait(dry.start("homework", SESSION, {"question_count": 2, "grade": 7})["id"])
        brief = next(c for c in dry.mock.calls if c.caller.endswith("/planner")).messages[1]["content"]
        assert (brief.index("params:") < brief.index("class summary") < brief.index("本节课学习用两种方法解决鸡兔同笼问题")
                < brief.index("topics (where"))
        assert "item bank" not in brief
        assert "session_get_summary" not in json.dumps(dry.mock.calls[0].tools)


def test_bank_item_not_returned_by_a_tool_is_rejected() -> None:
    """The evidence guard applies to every plan, including a teacher's edit (runtime §3)."""
    with DryRun() as dry:
        item = _bank_item(dry)
        m = dry.wait(dry.start("homework", {**SESSION, "bank": [{"material_id": item.id}]},
                               {"question_count": 2, "grade": 7, "question_types": ["fill_blank"]},
                               review_plan=True)["id"])
        plan = m["interrupt"]["plan"]
        plan["slots"][0].update(source="bank", bank_item_id=item.id)
        plan["slots"][1].update(source="bank", bank_item_id="mat_missing")
        assert dry.resume(m, "edit", {"plan": plan}).status_code == 202
        m = dry.wait(m["id"])
        assert m["interrupt"]["kind"] == "plan_review"
        assert any(f"cites {item.id}" in p for p in m["interrupt"]["problems"])
        assert any("q2: bank item mat_missing is not an approved item" in p for p in m["interrupt"]["problems"])


def test_a_long_summary_is_trimmed_so_every_topic_stays_in_the_brief() -> None:
    from types import SimpleNamespace
    mod, _ = _hooks([])
    topics = [{"topic_id": f"t{i}", "start_s": i * 60, "end_s": i * 60 + 50, "title": f"topic number {i} " * 3}
              for i in range(1, 61)]

    class Hooks(mod.HomeworkHooks):
        def _session(self, ctx: Any) -> Any:
            return SimpleNamespace(title="class", fields={"duration_s": 3600})

        def _topics(self, ctx: Any) -> list[dict[str, Any]]:
            return topics

        def _summary(self, ctx: Any, room: int = mod.SUMMARY_CHARS) -> str:
            return "S" * room

    ctx = SimpleNamespace(params={"question_count": 4, "grade": 7}, answers={}, goal=None, materials=lambda t: [])
    brief = Hooks().brief(ctx)
    assert len(brief) <= mod.BRIEF_CHARS and "S" * 100 in brief and brief.rstrip().endswith(topics[-1]["title"].rstrip())


def test_normalize_plan_fixes_citations_bank_slots_and_the_slot_count() -> None:
    from types import SimpleNamespace
    segs = [{"seg_id": f"s{i:04d}", "start_s": i, "end_s": i + 1, "text": f"line {i}"} for i in range(1, 9)]
    _, hooks = _hooks(segs)
    pool = [SimpleNamespace(locator=SimpleNamespace(key=lambda i=i: f"s{i:04d}")) for i in (1, 2, 3, 5, 6)]
    ctx = SimpleNamespace(params={"question_count": 4, "question_types": ["single_choice", "short_answer"],
                                  "difficulty": ["basic", "medium"]}, evidence_pool=pool, materials=lambda t: [])
    plan = {"lesson_knowledge_points": ["kp a", "kp b"], "slots": [
        {"id": "q01", "type": "single_choice", "knowledge_point": "kp a", "difficulty": "basic", "source": "bank",
         "bank_item_id": None, "evidence": ["s0001-s0003", "s0005-07:33-07:41 some words", "kp a itself"]},
        {"id": "q02", "type": "short_answer", "knowledge_point": "kp b", "difficulty": "medium", "source": "generate",
         "bank_item_id": None, "evidence": ["s0006"]}]}
    plan, notes = hooks.normalize_plan(plan, ctx)
    q1, q2, q3, q4 = plan["slots"]
    assert [s["id"] for s in plan["slots"]] == ["q1", "q2", "q3", "q4"]
    assert q1["source"] == "generate" and q1["evidence"] == ["s0001", "s0002", "s0003", "s0005"]
    assert q2["evidence"] == ["s0006"]
    # the added slots reuse a knowledge point and its citations, with the type that point does not have yet
    assert (q3["knowledge_point"], q3["type"], q3["evidence"]) == ("kp a", "short_answer", q1["evidence"])
    assert (q4["knowledge_point"], q4["type"]) == ("kp b", "single_choice")
    assert len(notes) == 3

    plan["slots"] += [dict(q4, id="q5")]
    plan, notes = hooks.normalize_plan(plan, ctx)
    assert len(plan["slots"]) == 4 and notes == ["5 slots for 4 questions: kept the first 4"]


def test_missing_slots_go_first_to_listed_knowledge_points_no_slot_tests() -> None:
    from types import SimpleNamespace
    segs = [{"seg_id": f"s{i}", "start_s": i, "end_s": i + 1, "text": t} for i, t in enumerate([
        "Diamond is an allotrope of carbon.", "Chirality: a hand is not its mirror image.",
        "Benzene has delocalized electrons.", "Quantum dots glow."])]
    _, hooks = _hooks(segs)
    pool = [SimpleNamespace(locator=SimpleNamespace(key=lambda i=i: f"s{i}")) for i in (0, 1, 2)]
    ctx = SimpleNamespace(params={"question_count": 4, "question_types": ["single_choice", "short_answer"]},
                          evidence_pool=pool, materials=lambda t: [])
    slot = {"id": "q1", "type": "single_choice", "knowledge_point": "carbon allotropes", "difficulty": "basic",
            "source": "generate", "bank_item_id": None, "evidence": ["s0"]}
    plan = {"lesson_knowledge_points": ["carbon allotropes", "chirality", "benzene electrons", "quantum dots"],
            "slots": [slot]}
    plan, notes = hooks.normalize_plan(plan, ctx)
    # quantum dots were never read (s3 is not in the pool), so the last slot reuses a tested point
    assert [(s["knowledge_point"], s["evidence"]) for s in plan["slots"]] == [
        ("carbon allotropes", ["s0"]), ("chirality", ["s1"]), ("benzene electrons", ["s2"]), ("carbon allotropes", ["s0"])]
    assert notes == ["1 slots for 4 questions: added 2 on knowledge points of the list no slot tested",
                     "1 slots for 4 questions: added 1 on the same knowledge points with other question types"]


def test_knowledge_point_length_counts_a_chinese_character_as_two() -> None:
    mod, _ = _hooks([])
    assert mod._point_width("影子形状与物体姿态和光源角度的关系") == 34 <= mod.KP_WIDTH
    assert mod._point_width("Carbon allotropes and their properties") == 38 <= mod.KP_WIDTH
    assert mod._point_width("影" * 31) > mod.KP_WIDTH and mod._clip_point("影" * 31) == "影" * 30


def test_without_an_item_bank_the_planner_is_offered_only_new_questions() -> None:
    from types import SimpleNamespace
    mod, hooks = _hooks([])
    schema = json.loads((PACK / "schemas" / "plan.json").read_text(encoding="utf-8"))
    offered = hooks.planner_schema(json.loads(json.dumps(schema)), SimpleNamespace(materials=lambda t: []))
    slot = offered["properties"]["slots"]["items"]["properties"]
    assert slot["source"] == {"enum": ["generate"]} and "bank_item_id" not in slot
    with_bank = hooks.planner_schema(json.loads(json.dumps(schema)), SimpleNamespace(materials=lambda t: ["item"]))
    assert with_bank == schema


def test_the_fixed_step_plan_asks_about_the_summary_keywords_where_the_class_mentions_them() -> None:
    from types import SimpleNamespace
    segs = [{"seg_id": f"s{i}", "start_s": i * 10, "end_s": i * 10 + 9, "text": t} for i, t in enumerate([
        "Welcome everyone, phones away.", "Today: carbon allotropes.", "Diamond and graphite are allotropes of carbon.",
        "Now chirality.", "A chiral molecule is not its mirror image.", "Homework is due Friday."])]
    topics = [{"topic_id": "t1", "title": "Class rules and welcome", "start_s": 0, "end_s": 9, "seg_ids": ["s0"]},
              {"topic_id": "t2", "title": "Carbon", "start_s": 10, "end_s": 29, "seg_ids": ["s1", "s2"]},
              {"topic_id": "t3", "title": "Chirality", "start_s": 30, "end_s": 59, "seg_ids": ["s3", "s4", "s5"]}]
    mod, _ = _hooks(segs, topics)
    summary = "## Teacher Summary\n- Talk about carbon\n## Keywords\n- Carbon Allotrope\n- Chirality\n- Quantum dots\n"

    class Hooks(mod.HomeworkHooks):
        def _segments(self, ctx: Any) -> list[dict[str, Any]]:
            return segs

        def _topics(self, ctx: Any) -> list[dict[str, Any]]:
            return topics

        def _summary(self, ctx: Any, room: int = 0) -> str:
            return summary

    ctx = SimpleNamespace(params={"question_count": 3, "question_types": ["single_choice"]},
                          call_tool=lambda name, args: SimpleNamespace(data={"seg_ids": args["seg_ids"]}))
    plan = Hooks().scripted_plan(ctx)
    assert plan["lesson_knowledge_points"] == ["Carbon Allotrope", "Chirality"]      # quantum dots: never mentioned
    assert [s["knowledge_point"] for s in plan["slots"]] == ["Carbon Allotrope", "Chirality", "Carbon Allotrope"]
    assert plan["slots"][0]["evidence"][0] == "s1" and plan["slots"][1]["evidence"][0] == "s3"
    assert mod._summary_points("## 关键词\n- 影子的形成条件\n## 重难点\n- 光沿直线传播\n## 课程结构\n- 导入") == [
        "影子的形成条件", "光沿直线传播"]
    assert mod._mentions("影子是怎么形成的？需要什么条件", "影子的形成条件")
