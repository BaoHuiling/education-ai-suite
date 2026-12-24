# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Mission API golden tests (contracts §2, §12): start, interrupts, every resume action, cancel, retry."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from edu_agents.runtime.graph import _submitted_plan
from edu_agents.testing import DryRun
from edu_agents.tools.builtin import READ_CHARS, _read_topics, _sample_runs

pytestmark = pytest.mark.contract

SESSION = {"session": {"sc_session_id": "demo-math-7"}}
PARAMS = {"question_count": 4, "grade": 7}


def draft(dry: DryRun, **kw: Any) -> dict[str, Any]:
    """Start a homework mission and wait for its first teacher step."""
    m = dry.start("homework", kw.pop("inputs", SESSION), kw.pop("params", PARAMS), **kw)
    return dry.wait(m["id"])


def artifact(dry: DryRun, m: dict[str, Any], version: int | None = None) -> dict[str, Any]:
    out = m["outputs"][0]
    path = f"/artifacts/{out['artifact_id']}" + (f"/versions/{version}" if version else "")
    return dry.api("GET", path).json()


def stems(art: dict[str, Any]) -> dict[str, str]:
    return {i["slot_id"]: i["stem"] for i in art["content"]["items"]}


# --- happy path ---------------------------------------------------------------------------------

def test_happy_path_reaches_review_then_completes(dry: DryRun) -> None:
    m = draft(dry)
    assert m["status"] == "waiting" and m["phase"] == "output_review"
    itr = m["interrupt"]
    assert itr["kind"] == "output_review"
    assert itr["actions"] == ["approve", "edit", "revise", "regenerate", "redirect", "reject"]
    assert itr["targets"] == ["q1", "q2", "q3", "q4"]
    assert m["plan_source"] == "llm" and m["round"] == 0
    assert m["budget"]["llm_calls"] == {"used": 5, "limit": 16}       # 2 planner + 2 writes + 1 critic
    assert m["inputs"]["session"][0]["sha256"].startswith("sha256:")

    art = artifact(dry, m)
    assert art["review"]["state"] == "in_review" and art["type"] == "core.assessment"
    assert len(art["content"]["items"]) == 4
    assert {e["locator"]["seg_id"] for e in art["evidence"]} <= {f"s{i:04d}" for i in range(1, 19)}
    assert [r["mission_id"] for r in dry.api("GET", "/reviews").json()] == [m["id"]]

    r = dry.resume(m, "approve")
    assert r.status_code == 202
    m = dry.wait(m["id"])
    assert m["status"] == "succeeded" and m["outcome"]["code"] == "completed"
    art = artifact(dry, m)
    assert art["review"]["state"] == "approved"
    assert art["review"]["approval_hash"] == art["content_sha256"] and art["review"]["approved_version"] == 1
    assert dry.api("GET", "/reviews").json() == []
    phases = [p["id"] for p in m["phases"]]
    for name in ("admit", "planner", "tools", "check_plan", "dispatch", "write", "collect", "validate", "critic",
                 "save_draft", "output_review", "finalize"):
        assert name in phases


def test_mission_list_and_get(dry: DryRun) -> None:
    m = draft(dry)
    listed = dry.api("GET", "/missions", params={"agent": "homework"}).json()
    assert [x["id"] for x in listed["items"]] == [m["id"]]
    assert dry.api("GET", "/missions", params={"status": "succeeded"}).json()["items"] == []
    assert dry.api("GET", "/missions/msn_nope").status_code == 404


# --- resume actions -----------------------------------------------------------------------------

def test_revise_rewrites_only_the_targets_and_binds_approval_to_a_version(dry: DryRun) -> None:
    m = draft(dry)
    v1 = stems(artifact(dry, m))
    first = m
    r = dry.resume(m, "revise", {"targets": ["q2"], "feedback": {"q2": "改成计算题"}})
    assert r.status_code == 202
    m = dry.wait(m["id"])
    assert m["status"] == "waiting" and m["round"] == 1
    art = artifact(dry, m)
    assert art["version"] == 2
    v2 = stems(art)
    assert v2["q2"] != v1["q2"] and "改成计算题" in v2["q2"]
    assert {k: v for k, v in v2.items() if k != "q2"} == {k: v for k, v in v1.items() if k != "q2"}
    assert m["budget"]["llm_calls"]["limit"] > 16                         # the round topped up the budget

    stale = dry.api("POST", f"/missions/{m['id']}/resume", json={
        "interrupt_id": m["interrupt"]["id"], "action": "approve", "artifact_version": 1})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "stale_version"
    closed = dry.resume(first, "approve", artifact_version=1)
    assert closed.status_code == 409 and closed.json()["error"]["code"] == "interrupt_closed"
    assert dry.resume(m, "approve").status_code == 202
    again = dry.resume(m, "approve")
    assert again.status_code == 409 and again.json()["error"]["code"] == "interrupt_closed"
    m = dry.wait(m["id"])
    assert m["status"] == "succeeded" and artifact(dry, m)["review"]["approved_version"] == 2


def test_teacher_edit_becomes_the_next_version_without_a_model_call(dry: DryRun) -> None:
    m = draft(dry)
    used = m["budget"]["llm_calls"]["used"]
    items = artifact(dry, m)["content"]["items"]
    items[1]["stem"] = "老师改过的题干"
    edited = [items[1], items[0], items[3]]                       # reorder and drop q3
    assert dry.resume(m, "edit", {"content": {"items": edited}}).status_code == 202
    m = dry.wait(m["id"])
    assert m["status"] == "waiting" and m["round"] == 0              # not a round: no model call
    assert m["budget"]["llm_calls"]["used"] == used
    art = artifact(dry, m)
    assert art["version"] == 2 and m["interrupt"]["targets"] == ["q2", "q1", "q4"]
    got = {i["slot_id"]: i for i in art["content"]["items"]}
    assert got["q2"]["stem"] == "老师改过的题干" and got["q2"]["teacher_edited"] is True
    assert "teacher_edited" not in got["q1"] and got["q1"]["evidence"] == items[0]["evidence"]
    assert got["q2"]["excerpts"] == items[1]["excerpts"]          # the class text stays with an edited question
    page = dry.api("GET", f"/missions/{m['id']}/events", headers={"Accept": "application/json"}).json()["events"]
    assert [e["data"]["by"] for e in page if e["type"] == "artifact.version"] == ["agent", "teacher"]
    assert dry.resume(m, "approve").status_code == 202
    m = dry.wait(m["id"])
    assert m["status"] == "succeeded" and artifact(dry, m)["review"]["approved_version"] == 2


def test_invalid_teacher_edit_keeps_the_draft_and_explains(dry: DryRun) -> None:
    m = draft(dry)
    items = artifact(dry, m)["content"]["items"]
    bad = [{**items[0], "stem": ""}, {**items[1], "slot_id": "q9"}]
    assert dry.resume(m, "edit", {"content": {"items": bad}}).status_code == 202
    m = dry.wait(m["id"])
    assert m["status"] == "waiting" and m["interrupt"]["artifact"]["version"] == 1
    problems = m["interrupt"]["edit_problems"]
    assert len(problems) == 2 and "question 1: stem" in problems[0] and "q9" in problems[1]
    r = dry.resume(m, "edit", {"items": items})                     # payload without "content"
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_payload"


def test_teacher_edit_with_a_structural_problem_is_saved_with_a_warning(dry: DryRun) -> None:
    m = draft(dry)
    items = artifact(dry, m)["content"]["items"]
    items[0]["answer"] = "E"                                         # not among the options
    dry.resume(m, "edit", {"content": {"items": items}})
    m = dry.wait(m["id"])
    assert m["interrupt"]["artifact"]["version"] == 2                 # the teacher's text is kept, not rewritten
    assert any(w.startswith("q1:") for w in m["interrupt"]["warnings"])


def test_regenerate_writes_every_item_again(dry: DryRun) -> None:
    m = draft(dry)
    v1 = stems(artifact(dry, m))
    assert dry.resume(m, "regenerate").status_code == 202
    m = dry.wait(m["id"])
    v2 = stems(artifact(dry, m))
    assert m["round"] == 1 and all(v2[k] != v1[k] for k in v1)


def test_redirect_plans_again(dry: DryRun) -> None:
    m = draft(dry)
    r = dry.resume(m, "redirect", {"comment": "更侧重第二个例题"})
    assert r.status_code == 202
    m = dry.wait(m["id"])
    assert m["status"] == "waiting" and m["round"] == 1 and artifact(dry, m)["version"] == 2
    planner_calls = [c for c in dry.mock.calls if c.caller.endswith("/planner")]
    assert "Teacher: 更侧重第二个例题" in planner_calls[-1].messages[-1]["content"]   # STATUS, last


def test_reject_cancels_and_marks_the_draft(dry: DryRun) -> None:
    m = draft(dry)
    assert dry.resume(m, "reject").status_code == 202
    m = dry.wait(m["id"])
    assert m["status"] == "cancelled" and m["outcome"]["code"] == "rejected"
    assert artifact(dry, m)["review"]["state"] == "rejected"


def test_invalid_resume_requests(dry: DryRun) -> None:
    m = draft(dry)
    bad_action = dry.resume(m, "answer")
    assert bad_action.status_code == 400 and bad_action.json()["error"]["code"] == "invalid_action"
    bad_target = dry.resume(m, "revise", {"targets": ["q9"]})
    assert bad_target.status_code == 400 and bad_target.json()["error"]["code"] == "invalid_payload"
    no_comment = dry.resume(m, "redirect", {})
    assert no_comment.status_code == 400
    unknown = dry.api("POST", f"/missions/{m['id']}/resume", json={"interrupt_id": "itr_x", "action": "approve"})
    assert unknown.status_code == 404


def test_teacher_rounds_are_limited(backend: Callable[..., DryRun], tmp_path: Any) -> None:
    dry = backend(packs_dir=pack_variant(tmp_path, {"limits": {"teacher_rounds": 1}}))
    m = draft(dry)
    assert dry.resume(m, "regenerate").status_code == 202
    m = dry.wait(m["id"])
    assert m["interrupt"]["actions"] == ["approve", "edit", "reject"] and m["interrupt"]["rounds_note"]


# --- plan review and input requests -------------------------------------------------------------

def test_plan_review_edit_then_approve(dry: DryRun) -> None:
    m = draft(dry, review_plan=True)
    itr = m["interrupt"]
    assert itr["kind"] == "plan_review" and itr["actions"] == ["approve", "edit", "redirect", "reject"]
    plan = itr["plan"]
    plan["slots"][0]["intent"] = "teacher-edited intent"
    assert dry.resume(m, "edit", {"plan": plan}).status_code == 202
    m = dry.wait(m["id"])
    assert m["interrupt"]["kind"] == "output_review"          # an edited, valid plan is not reviewed twice
    assert "teacher-edited intent" in stems(artifact(dry, m))["q1"]


def test_plan_review_invalid_edit_comes_back(dry: DryRun) -> None:
    m = draft(dry, review_plan=True)
    plan = m["interrupt"]["plan"]
    plan["slots"] = plan["slots"][:2]                         # fewer slots than question_count
    assert dry.resume(m, "edit", {"plan": plan}).status_code == 202
    m = dry.wait(m["id"])
    assert m["interrupt"]["kind"] == "plan_review" and "expected 4 slots" in m["interrupt"]["problems"][0]


@pytest.mark.parametrize("action,payload,status", [
    ("approve", None, "waiting"), ("redirect", {"comment": "focus on example 2"}, "waiting"),
    ("reject", None, "cancelled")])
def test_plan_review_actions(dry: DryRun, action: str, payload: Any, status: str) -> None:
    m = draft(dry, review_plan=True)
    assert dry.resume(m, action, payload).status_code == 202
    m = dry.wait(m["id"])
    assert m["status"] == status
    if action == "redirect":
        assert m["interrupt"]["kind"] == "plan_review" and m["interrupt"]["plan"]


def test_input_request_for_a_missing_param(dry: DryRun) -> None:
    m = draft(dry, params={"question_count": 2})
    itr = m["interrupt"]
    assert itr["kind"] == "input_request" and itr["origin"] == "ensure"
    assert [n["id"] for n in itr["needs"]] == ["grade"]
    bad = dry.resume(m, "answer", {"grade": 99})
    assert bad.status_code == 400
    assert dry.resume(m, "answer", {"grade": 7}).status_code == 202
    m = dry.wait(m["id"])
    assert m["interrupt"]["kind"] == "output_review" and len(artifact(dry, m)["content"]["items"]) == 2


def test_input_request_cancel(dry: DryRun) -> None:
    m = draft(dry, params={"question_count": 2})
    assert dry.resume(m, "cancel").status_code == 202
    assert dry.wait(m["id"])["outcome"]["code"] == "cancelled"


def test_planner_question_to_the_teacher(backend: Callable[..., DryRun]) -> None:
    dry = backend(behaviour={"planner": "ask"})
    m = draft(dry)
    itr = m["interrupt"]
    assert itr["kind"] == "input_request" and itr["origin"] == "planner" and itr["options"]
    assert dry.resume(m, "answer", {"choice": "topic 2"}).status_code == 202
    m = dry.wait(m["id"])
    assert m["interrupt"]["kind"] == "output_review"


def test_unusable_session_fails_with_input_missing(dry: DryRun) -> None:
    m = draft(dry, inputs={"session": {"sc_session_id": "empty-class"}})
    assert m["status"] == "failed" and m["outcome"]["code"] == "input_missing"
    assert m["outcome"]["retryable"] is False


def test_unknown_session_fails_with_import_failed(dry: DryRun) -> None:
    m = draft(dry, inputs={"session": {"sc_session_id": "no-such-session"}})
    assert m["status"] == "failed" and m["outcome"]["code"] == "import_failed"


# --- planner failures and fallbacks -------------------------------------------------------------

@pytest.mark.parametrize("mode,reason", [("garbage", "planner_invalid_output"), ("loop", "planner_no_progress")])
def test_planner_failure_falls_back_to_the_scripted_plan(backend: Callable[..., DryRun], mode: str, reason: str) -> None:
    dry = backend(behaviour={"planner": mode})
    m = draft(dry)
    assert m["status"] == "waiting" and m["plan_source"] == "scripted_fallback"
    logs = [e["data"]["message"] for e in events(dry, m["id"]) if e["type"] == "log"]
    assert any(reason in x for x in logs)
    assert len(artifact(dry, m)["content"]["items"]) == 4


def test_a_call_to_a_tool_not_offered_is_not_run(backend: Callable[..., DryRun]) -> None:
    dry = backend(behaviour={"planner": "loop"})      # keeps reading after only finish_plan and abstain are offered
    m = draft(dry)
    evs = events(dry, m["id"])
    reads = [e for e in evs if e["type"] == "tool.called" and e["data"]["display"].startswith("topics")]
    assert len(reads) == 3                             # the read on the last turn was not run
    details = [d for e in evs if e["type"] == "phase.finished" for d in e["data"].get("details", [])]
    assert "the reply called session_get_segments, which was not offered" in details


def test_the_planner_reply_limit_grows_with_the_question_count(dry: DryRun) -> None:
    draft(dry, params={"question_count": 2, "grade": 7})
    draft(dry, params={"question_count": 10, "grade": 7})
    limits = {c.max_tokens for c in dry.mock.calls if c.caller.endswith("/planner")}
    assert limits == {100 + 200 * 2, 100 + 200 * 10}


def test_planner_abstains(backend: Callable[..., DryRun]) -> None:
    dry = backend(behaviour={"planner": "abstain"})
    m = draft(dry)
    assert m["status"] == "failed" and m["outcome"]["code"] == "abstained"
    assert "too little" in m["outcome"]["message"]


def test_invented_citations_are_sent_back_then_the_fixed_step_plan_takes_over(backend: Callable[..., DryRun]) -> None:
    dry = backend(behaviour={"planner": "invent"})
    m = draft(dry)
    assert m["status"] == "waiting" and m["plan_source"] == "scripted_fallback"
    planner_calls = [c for c in dry.mock.calls if c.caller.endswith("/planner")]
    assert "cites s9999, which no tool returned" in planner_calls[-1].messages[-1]["content"]   # one replan
    assert any("plan_invalid" in e["data"]["message"] for e in events(dry, m["id"]) if e["type"] == "log")


def test_an_invalid_plan_stops_the_mission_without_a_fallback(backend: Callable[..., DryRun], tmp_path: Any) -> None:
    dry = backend(behaviour={"planner": "invent"},
                  packs_dir=pack_variant(tmp_path, {"planner": {"kind": "llm", "fallback": "none",
                                                                "scripted_steps": ["session_get_segments"]}}))
    m = draft(dry)
    assert m["status"] == "failed" and m["outcome"]["code"] == "plan_invalid"


def test_code_ends_the_reading_when_the_planner_makes_no_progress(backend: Callable[..., DryRun]) -> None:
    dry = backend(behaviour={"planner": "reread"})
    m = draft(dry)
    assert m["status"] == "waiting" and m["plan_source"] == "llm"
    last = [c for c in dry.mock.calls if c.caller.endswith("/planner")][-1]
    assert {t["function"]["name"] for t in last.tools} == {"finish_plan", "abstain"}
    assert last.messages[-1]["content"].startswith("STATUS") and "nothing new" in last.messages[-1]["content"]
    repeat = [m for m in last.messages if m.get("role") == "tool"][-1]["content"]
    assert repeat.startswith("You already made this exact call")


def test_the_planner_reads_a_topic_by_its_id(backend: Callable[..., DryRun]) -> None:
    dry = backend(behaviour={"planner": "by_topic"})
    m = draft(dry)
    assert m["status"] == "waiting" and m["plan_source"] == "llm"
    calls = [e["data"] for e in events(dry, m["id"]) if e["type"] == "tool.result" and e["data"]["tool"] == "session_get_segments"]
    assert calls and calls[0]["ok"] and calls[0]["refs"]


def test_a_long_topic_is_sampled_across_its_span() -> None:
    ids = [f"s{i:04d}" for i in range(100)]
    got = _sample_runs(ids, 24)
    assert len(got) == 24 and got[:4] == ids[:4] and got[-4:] == ids[-4:]
    assert _sample_runs(ids[:10], 24) == ids[:10]
    assert _sample_runs(ids, 2) == ids[:2] and _sample_runs(ids, 1) == ids[:1]


def test_the_plan_is_the_arguments_of_finish_plan(dry: DryRun) -> None:
    draft(dry)
    spec = next(t for t in dry.mock.calls[0].tools if t["function"]["name"] == "finish_plan")["function"]
    assert "slots" in spec["parameters"]["properties"]          # a "plan" wrapper made the model write a list
    schema = dry.services.packs.get("homework").plan_schema
    plan = {"slots": [{"id": "q1"}]}
    assert _submitted_plan(plan, schema) == plan and _submitted_plan({"plan": plan}, schema) == plan
    assert _submitted_plan({}, schema) is None


def test_many_topics_share_the_read_budget() -> None:
    """SC gives a 20-minute class 15 topics, some inside others; Chinese segments are short."""
    segs = {f"s{i:04d}": {"seg_id": f"s{i:04d}", "start_s": i * 2.5, "end_s": i * 2.5 + 2, "role": "teacher",
                          "text": "影子是怎么产生的呢同学们"} for i in range(1, 400)}
    ids = list(segs)

    def topic(n: int, a: int, b: int) -> dict[str, Any]:
        return {"topic_id": f"t{n}", "start_s": a * 2.5, "end_s": b * 2.5, "title": f"topic {n}", "seg_ids": ids[a:b]}
    topics = [topic(1, 0, 33), topic(2, 15, 29)] + [topic(n, 33 + 30 * (n - 3), 63 + 30 * (n - 3)) for n in range(3, 15)]
    topics.append(topic(15, 393, 395))
    lines, picked, sampled = _read_topics(topics, segs)
    assert sampled and sum(len(x) + 1 for x in lines) <= READ_CHARS
    heads = [i for i, x in enumerate(lines) if x.startswith("t")]
    assert [lines[i].split(" ")[0] for i in heads] == [t["topic_id"] for t in topics]
    assert all(b - a > 1 for a, b in zip(heads, heads[1:] + [len(lines)], strict=True))     # every topic shows some
    assert len(picked) == len(set(picked))                                       # an overlap is shown once
    assert {x.split(" ")[0] for x in lines[heads[1] + 1:heads[2]]} <= set(ids[15:29])   # under the narrower topic
    assert set(ids[393:395]) <= set(picked)                                      # a short topic is read whole
    shown = [b - a - 1 for a, b in zip(heads, heads[1:] + [len(lines)], strict=True)]
    assert shown[2] > shown[1] > shown[14]                                       # room goes by length
    alone, _, sampled = _read_topics([topics[2]], segs)
    assert not sampled and len(alone) == 31                                      # one topic alone: all of it


def test_planner_without_fallback_stops(backend: Callable[..., DryRun], tmp_path: Any) -> None:
    dry = backend(behaviour={"planner": "garbage"}, packs_dir=pack_variant(tmp_path, {"planner": {
        "kind": "llm", "fallback": "none", "scripted_steps": []}}))
    m = draft(dry)
    assert m["outcome"]["code"] == "planner_invalid_output"


# --- write-stage checks -------------------------------------------------------------------------

@pytest.mark.parametrize("behaviour", [{"writer": "bad_answer_first"}, {"critic": "disagree_first"}])
def test_problems_found_by_checks_rewrite_only_that_item(backend: Callable[..., DryRun], behaviour: dict[str, str]) -> None:
    dry = backend(behaviour=behaviour)
    m = draft(dry)
    assert m["status"] == "waiting"
    dispatches = [e["data"]["summary"] for e in events(dry, m["id"]) if e["type"] == "phase.finished"
                  and e["data"]["phase"] == "dispatch"]
    assert dispatches == ["2 work items (plan)", "1 work items (rewrite)"]
    art = artifact(dry, m)
    assert art["version"] == 1 and "v2" in stems(art)["q1"] and "v1" in stems(art)["q2"]


# --- limits -------------------------------------------------------------------------------------

def test_budget_too_small_for_the_write_stage(backend: Callable[..., DryRun], tmp_path: Any) -> None:
    dry = backend(packs_dir=pack_variant(tmp_path, {"budget": {"llm_calls": 1, "wall_s": 600}}))
    m = draft(dry)
    assert m["status"] == "failed" and m["outcome"]["code"] == "budget_exhausted"
    assert m["plan_source"] == "scripted_fallback"


def test_budget_runs_out_after_a_draft_exists(backend: Callable[..., DryRun], tmp_path: Any) -> None:
    dry = backend(packs_dir=pack_variant(tmp_path, {"budget": {"llm_calls": 2, "wall_s": 600}}))
    m = draft(dry)
    assert m["status"] == "waiting"                           # the teacher still gets the draft
    assert any("critic skipped" in w for w in m["interrupt"]["warnings"])


def test_time_limit_before_a_draft(backend: Callable[..., DryRun], tmp_path: Any) -> None:
    dry = backend(packs_dir=pack_variant(tmp_path, {"budget": {"llm_calls": 16, "wall_s": 0.001}}))
    m = draft(dry)
    assert m["status"] == "failed" and m["outcome"]["code"] == "timeout"


def test_time_limit_during_writes_keeps_what_was_written(backend: Callable[..., DryRun], tmp_path: Any) -> None:
    # 3 write calls of 1 s each through a one-at-a-time model; the round ends after 1.5 s, so at
    # least the third call is still queued at the deadline and is not sent
    dry = backend(behaviour={"delay_s": {"writer": 1.0}},
                  packs_dir=pack_variant(tmp_path, {"budget": {"llm_calls": 16, "wall_s": 1.5}}))
    m = draft(dry, params={"question_count": 6, "grade": 7})
    assert m["status"] == "waiting" and m["interrupt"]["kind"] == "output_review"
    warnings = m["interrupt"]["warnings"]
    assert "time limit reached; later checks were skipped" in warnings
    missing = [w for w in warnings if "not written: time limit reached" in w]
    written = artifact(dry, m)["content"]["items"]
    assert len(written) >= 2 and len(missing) >= 2 and len(written) + len(missing) == 6
    assert m["budget"]["llm_calls"]["used"] == 2 + len(written) // 2       # skipped calls are not counted
    assert m["interrupt"]["targets"] == [f"q{i}" for i in range(1, 7)]      # the missing ones can be revised


# --- cancel and retry ---------------------------------------------------------------------------

def test_cancel_is_idempotent(dry: DryRun) -> None:
    m = draft(dry)
    for _ in range(2):
        assert dry.api("POST", f"/missions/{m['id']}/cancel").status_code == 202
    m = dry.wait(m["id"])
    assert m["status"] == "cancelled" and m["outcome"]["code"] == "cancelled" and m["interrupt"] is None
    assert dry.resume({**m, "interrupt": {"id": "itr_x", "kind": "x"}}, "approve").status_code == 404


def test_retry_after_an_infrastructure_failure(backend: Callable[..., DryRun]) -> None:
    dry = backend(behaviour={"infra_once": ["writer"]})
    m = draft(dry)
    assert m["status"] == "failed" and m["outcome"] == {
        "status": "failed", "code": "infrastructure", "retryable": True,
        "message": "a service was unavailable; the mission can be retried"}
    assert dry.api("POST", f"/missions/{m['id']}/retry").status_code == 202
    m = dry.wait(m["id"])
    assert m["status"] == "waiting" and m["interrupt"]["kind"] == "output_review"
    planner_calls = [c for c in dry.mock.calls if c.caller.endswith("/planner")]
    assert len(planner_calls) == 2                            # the planner turns were not paid twice


def test_retry_is_refused_when_not_retryable(backend: Callable[..., DryRun]) -> None:
    dry = backend(behaviour={"planner": "abstain"})
    m = draft(dry)
    r = dry.api("POST", f"/missions/{m['id']}/retry")
    assert r.status_code == 409 and r.json()["error"]["code"] == "not_retryable"


def test_retry_after_sc_was_unreachable_at_import(backend: Callable[..., DryRun], tmp_path: Any) -> None:
    sessions = tmp_path / "sessions"
    dry = backend(sessions_dir=sessions)                       # the SC directory does not exist yet
    m = draft(dry)
    assert m["outcome"]["code"] == "import_failed" and m["outcome"]["retryable"] is True
    import shutil

    from edu_agents.testing import FIXTURE_SESSIONS
    shutil.copytree(FIXTURE_SESSIONS, sessions)
    assert dry.api("POST", f"/missions/{m['id']}/retry").status_code == 202
    assert dry.wait(m["id"])["interrupt"]["kind"] == "output_review"


# --- the two tool-calling paths -----------------------------------------------------------------

def test_json_protocol_gives_the_same_plan_as_native_tools(backend: Callable[..., DryRun]) -> None:
    native, plain = backend(native_tools=True), backend(native_tools=False)
    a, b = draft(native), draft(plain)
    assert stems(artifact(native, a)) == stems(artifact(plain, b))
    assert all(c.tools is not None for c in native.mock.calls if c.caller.endswith("/planner"))
    assert all(c.tools is None for c in plain.mock.calls if c.caller.endswith("/planner"))
    assert "Tools you can call" in plain.mock.calls[0].messages[0]["content"]


# --- request validation and idempotency ---------------------------------------------------------

def test_start_validation(dry: DryRun) -> None:
    def start(body: dict[str, Any]) -> Any:
        return dry.api("POST", "/missions", json={"agent": "homework", "inputs": SESSION, **body})

    r = start({"params": {"question_count": 99}})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_params"
    assert "question_count" in r.json()["error"]["details"]["errors"][0]
    r = start({"inputs": {"lesson": {"material_id": "mat_x"}}})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_inputs"
    r = start({"inputs": {"session": {"material_id": "mat_x"}}})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_inputs"
    r = dry.api("POST", "/missions", json={"agent": "nope", "inputs": {}})
    assert r.status_code == 404 and r.json()["error"]["code"] == "unknown_agent"
    r = start({"locale": "fr-FR"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_request"


def test_same_idempotency_key_returns_the_same_mission(dry: DryRun) -> None:
    a = dry.start("homework", SESSION, PARAMS, idempotency_key="ui-1")
    b = dry.start("homework", SESSION, PARAMS, idempotency_key="ui-1")
    assert a["id"] == b["id"]
    assert len(dry.api("GET", "/missions").json()["items"]) == 1


def test_existing_material_as_input(dry: DryRun) -> None:
    imp = dry.api("POST", "/materials/import/sc-session", json={"sc_session_id": "demo-math-7"}).json()
    mat = imp["material"]
    m = draft(dry, inputs={"session": {"material_id": mat["id"]}})
    assert m["inputs"]["session"][0] == {"material_id": mat["id"], "version": 1, "sha256": mat["content_sha256"]}


# --- helpers ------------------------------------------------------------------------------------

def events(dry: DryRun, mission_id: str) -> list[dict[str, Any]]:
    return dry.api("GET", f"/missions/{mission_id}/events", headers={"Accept": "application/json"}).json()["events"]


def pack_variant(tmp_path: Any, changes: dict[str, Any]) -> Any:
    """A copy of the homework pack with manifest changes, in its own packs directory."""
    import shutil

    import yaml

    from edu_agents.config import REPO_ROOT
    root = tmp_path / "packs"
    shutil.copytree(REPO_ROOT / "packs" / "homework", root / "homework",
                    ignore=shutil.ignore_patterns("__pycache__", "tests"))
    path = root / "homework" / "manifest.yaml"
    manifest = yaml.safe_load(path.read_text(encoding="utf-8"))
    for key, value in changes.items():
        if isinstance(value, dict) and isinstance(manifest.get(key), dict):
            manifest[key] = {**manifest[key], **value}
        else:
            manifest[key] = value
    path.write_text(yaml.safe_dump(manifest, allow_unicode=True), encoding="utf-8")
    return root
