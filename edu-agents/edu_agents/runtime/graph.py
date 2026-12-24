# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The mission graph template and its builder (runtime §2).

``build_graph(pack, saver)`` turns a pack (manifest + hooks) into a compiled ``StateGraph``. The
template is the same for every pack; the manifest switches optional parts on or off (runtime §9):

    admit → intake → ensure → planner ⇄ tools (or scripted_plan) → check_plan → [plan_review]
          → dispatch → write×N (Send) → collect → validate → [critic] → save_draft → output_review → finalize

Each node writes its routing decision to ``state["route"]``; the routers read it after the global
guards (stop reasons, degradation once a candidate exists). All routing is conditional edges, so
``get_graph()`` shows every path.
"""

from __future__ import annotations

import copy
import json
import logging
import math
from collections.abc import Callable
from typing import Any

import jsonschema
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send, interrupt

from ..errors import BudgetExhausted, HookError, InvalidEdit, TimeLimitReached
from ..llm import ChatRequest
from ..models import EvidenceRef, MaterialDraft, MaterialRef, NewFile, Review, Source
from ..steplog import coded, collected, collecting, question_numbers, say
from ..util import canonical_json, now_iso, schema_error
from .context import Ctx, MissionDeps
from .state import RESET, MissionState, initial_counters, outcome
from .types import (
    ArtifactDraft,
    Candidate,
    Critique,
    MissionRequest,
    Need,
    Start,
    WorkItem,
    WorkRequest,
    WorkResult,
)

log = logging.getLogger(__name__)

Body = Callable[[dict[str, Any], Ctx], dict[str, Any]]

LABELS: dict[str, dict[str, str]] = {
    "admit": {"zh-CN": "准备输入", "en-US": "Prepare inputs"},
    "intake": {"zh-CN": "理解请求", "en-US": "Understand request"},
    "ensure": {"zh-CN": "检查输入", "en-US": "Check inputs"},
    "input_request": {"zh-CN": "等待补充信息", "en-US": "Waiting for input"},
    "planner": {"zh-CN": "规划", "en-US": "Plan"},
    "tools": {"zh-CN": "读取资料", "en-US": "Read materials"},
    "ask_teacher": {"zh-CN": "向老师提问", "en-US": "Ask the teacher"},
    "scripted_plan": {"zh-CN": "按固定步骤规划", "en-US": "Fixed-step plan"},
    "check_plan": {"zh-CN": "检查计划", "en-US": "Check plan"},
    "plan_review": {"zh-CN": "老师确认计划", "en-US": "Plan review"},
    "dispatch": {"zh-CN": "分配写作", "en-US": "Dispatch"},
    "write": {"zh-CN": "生成内容", "en-US": "Write"},
    "collect": {"zh-CN": "汇总", "en-US": "Collect"},
    "validate": {"zh-CN": "结构检查", "en-US": "Validate"},
    "critic": {"zh-CN": "质量检查", "en-US": "Critic"},
    "save_draft": {"zh-CN": "保存草稿", "en-US": "Save draft"},
    "output_review": {"zh-CN": "老师审阅", "en-US": "Review"},
    "finalize": {"zh-CN": "完成", "en-US": "Finalize"},
    "stop": {"zh-CN": "结束", "en-US": "Stop"},
}
KIND = {"planner": "llm", "write": "llm", "critic": "llm", "input_request": "interrupt", "ask_teacher": "interrupt",
        "plan_review": "interrupt", "output_review": "interrupt"}
CONTROL_TOOLS = ("finish_plan", "ask_teacher", "abstain")
MAX_DETAILS = 12                 # phase.finished details: lines for the step log (contracts §2.5)
DETAIL_CHARS = 240
FALLBACK_WHY = {"planner_exhausted": "the planner ran out of turns or budget",
                "planner_invalid_output": "the planner's replies were not valid tool calls",
                "planner_no_progress": "the planner kept reading nothing new",
                "plan_invalid": "the planner's plan still had problems after it was sent back"}
K_FULL_TURNS = 4
PROMPT_CHAR_CAP = 24000          # about 6,000 tokens (runtime §4.3)
BRIEF_CHAR_CAP = 6000
TIME_WARNING = "time limit reached; later checks were skipped"


# =============================================================================================
# node wrapper
# =============================================================================================

def node(name: str, body: Body, *, guarded: bool = True) -> Callable[..., dict[str, Any]]:
    """Wrap a node body (runtime §2.3 "The node wrapper").

    Before the body: mission-wide checks LangGraph does not have (cancel, wall clock). After it:
    refs collected from tool calls go into the evidence pool. ``GraphInterrupt`` from ``interrupt()``
    passes through untouched; hook failures become an ``outcome``.
    """

    def run(state: MissionState, runtime: Any) -> dict[str, Any]:
        with collecting():
            return _run(state, runtime)

    def _run(state: MissionState, runtime: Any) -> dict[str, Any]:
        deps: MissionDeps = runtime.context
        if guarded and (update := _guard(name, state, deps)) is not None:
            return update
        ctx = Ctx(dict(state), deps, name)
        interruptible = KIND.get(name) == "interrupt"
        if not interruptible:
            deps.emit("phase.started", {"phase": name})
        try:
            update = body(dict(state), ctx) or {}
        except BudgetExhausted as exc:
            update = _not_written(state, exc) if name == "write" else _budget_exhausted(state, exc)
        except HookError as exc:
            deps.emit("log", {"level": "error", "message": str(exc)})
            update = {"outcome": outcome("infrastructure", "the agent failed; see the log", retryable=False),
                      "route": "stop"}
        if ctx.refs:
            update["evidence_pool"] = ctx.refs
        if codes := collected():           # warnings and problems are shown later, by another node
            update["step_msgs"] = codes
        raw = [str(d) for d in update.pop("_details", None) or []][:MAX_DETAILS]
        details = [d[:DETAIL_CHARS] for d in raw]
        if not interruptible:
            summary = update.get("_summary", "")
            msgs = [coded(d) for d in raw]
            summary_msg = coded(summary)
            deps.emit("phase.finished", {"phase": name, "summary": summary,
                                         **({"summary_msg": summary_msg} if summary_msg else {}),
                                         **({"details": details} if details else {}),
                                         **({"details_msgs": msgs} if any(msgs) else {})})
        update.pop("_summary", None)
        return update

    run.__name__ = f"node_{name}"
    return run


def _has_candidate(state: dict[str, Any]) -> bool:
    return bool(state.get("candidate")) or bool(state.get("_has_candidate"))


def _guard(name: str, state: dict[str, Any], deps: MissionDeps) -> dict[str, Any] | None:
    if state.get("outcome"):
        return {}
    if deps.cancel_requested():
        return {"outcome": outcome("cancelled", "cancelled by the teacher"), "route": "stop"}
    if deps.wall.exceeded():
        if name == "write":       # keep the other items: collect merges what was written
            return _not_written(state, TimeLimitReached())
        if name == "collect":     # its body saves what was written as a degraded draft
            return None
        if _has_candidate(state):
            return {"degraded": True, "route": "save_draft", "warnings": _warn(state, say("warn.time_limit", TIME_WARNING))}
        return {"outcome": outcome("timeout", "the time limit was reached before a draft existed"), "route": "stop"}
    return None


def _budget_exhausted(state: dict[str, Any], exc: BudgetExhausted | None = None) -> dict[str, Any]:
    if isinstance(exc, TimeLimitReached):
        if _has_candidate(state):
            return {"degraded": True, "route": "save_draft", "warnings": _warn(state, say("warn.time_limit", TIME_WARNING))}
        return {"outcome": outcome("timeout", "the time limit was reached before a draft existed"), "route": "stop"}
    if _has_candidate(state):
        return {"degraded": True, "route": "save_draft",
                "warnings": _warn(state, say("warn.budget", "LLM call budget used up; later checks were skipped"))}
    return {"outcome": outcome("budget_exhausted", "the LLM call budget cannot cover the work"), "route": "stop"}


def _not_written(state: dict[str, Any], exc: BudgetExhausted) -> dict[str, Any]:
    """A write that ran out of time or calls: its targets get a problem, the other writes are kept."""
    timed_out = isinstance(exc, TimeLimitReached)
    why = "time limit reached" if timed_out else "LLM call budget used up"
    targets = (state.get("_item") or {}).get("targets") or []
    text = say("write.not_written_time" if timed_out else "write.not_written_budget", f"not written: {why}")
    return {"write_problems": {t: [text] for t in targets}}


def _msgs(state: dict[str, Any], texts: list[str]) -> list[dict[str, Any] | None] | None:
    """The message codes of texts made by earlier nodes, for the UI; None when none has one."""
    known = {**(state.get("step_msgs") or {}), **collected()}
    out = [known.get(t) for t in texts]
    return out if any(out) else None


def _warn(state: dict[str, Any], message: str) -> list[str]:
    warnings = list(state.get("warnings") or [])
    if message not in warnings:
        warnings.append(message)
    return warnings


# =============================================================================================
# routers
# =============================================================================================

def router(name: str, targets: list[str]) -> Callable[[MissionState], str]:
    def route(state: MissionState) -> str:
        if state.get("outcome"):
            return "stop"
        if state.get("degraded"):
            # limits hit after a candidate exists: the teacher still gets the draft (runtime §2.2)
            return "save_draft" if "save_draft" in targets else "stop"
        choice = state.get("route")
        if choice not in targets:
            raise RuntimeError(f"node {name} routed to {choice!r}, expected one of {targets}")
        return choice

    route.__name__ = f"route_after_{name}"
    return route


def fan_out(state: MissionState) -> Any:
    """``dispatch`` → one ``Send("write", …)`` per work item."""
    if state.get("outcome"):
        return "stop"
    if state.get("degraded"):
        return "save_draft"
    items = state.get("work_items") or []
    if not items:
        return "collect"
    view = {k: state.get(k) for k in ("mission_id", "agent", "locale", "params", "goal", "inputs", "limits",
                                      "work", "plan", "budget", "answers", "evidence_pool")}
    view["_has_candidate"] = bool(state.get("candidate"))
    return [Send("write", {**view, "_item": item}) for item in items]


# =============================================================================================
# prepare
# =============================================================================================

def admit(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
    """Resolve and freeze the inputs (id, version, sha256); import SC sessions given by ``sc_session_id``."""
    services, m = ctx.deps.services, ctx.manifest
    raw = state.get("request_inputs") or {}
    frozen: dict[str, list[dict[str, Any]]] = {}
    try:
        for slot in m.inputs:
            value = raw.get(slot.name)
            values = value if isinstance(value, list) else ([value] if value else [])
            refs = []
            for v in values:
                if isinstance(v, dict) and "sc_session_id" in v:
                    mat = services.importer.import_session(v["sc_session_id"], v.get("source"))
                else:
                    mat = services.store.get(MaterialRef.model_validate(v))
                if mat.type != slot.type:
                    raise ValueError(f"input {slot.name} expects {slot.type}")
                if mat.status != "active":
                    raise ValueError(f"input {slot.name} was deleted")
                refs.append(mat.ref().model_dump())
            if slot.required and not refs:
                raise ValueError(f"input {slot.name} is required")
            if refs:
                frozen[slot.name] = refs
    except Exception as exc:  # noqa: BLE001 - every resolution failure is an import failure
        retryable = bool(getattr(exc, "retryable", False))
        ctx.log(f"admit: {type(exc).__name__}: {exc}", "error")
        return {"outcome": outcome("import_failed", "an input could not be imported or resolved", retryable),
                "route": "stop"}
    n = sum(map(len, frozen.values()))
    return {"inputs": frozen, "route": "intake", "_summary": say("admit.inputs", f"{n} inputs", n=n)}


def intake(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
    req = MissionRequest(agent=ctx.manifest.id, params=ctx.params, goal=state.get("goal"), locale=ctx.locale)
    start = ctx.checked(ctx.hook("intake", req, ctx), Start, "intake")
    return {"work": start.work, "goal": start.goal, "route": "ensure"}


def ensure(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
    needs = [ctx.checked(n, Need, "ensure") for n in ctx.hook("ensure", ctx)]
    if any(not n.fixable for n in needs):
        reason = next(n for n in needs if not n.fixable)
        return {"needs": [n.model_dump() for n in needs], "route": "stop",
                "outcome": outcome("input_missing", reason.prompt.get(ctx.locale) or next(iter(reason.prompt.values())))}
    if needs:
        return {"needs": [n.model_dump() for n in needs], "route": "input_request"}
    nxt = "planner" if ctx.manifest.planner.kind == "llm" else "scripted_plan"
    return {"needs": [], "route": nxt}


def input_request(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
    needs = state.get("needs") or []
    schema = {"type": "object", "properties": {n["id"]: n["payload_schema"] for n in needs},
              "required": [n["id"] for n in needs], "additionalProperties": False}
    value = interrupt({
        "kind": "input_request", "origin": "ensure",
        "prompt": {"zh-CN": "请补充以下信息", "en-US": "Please provide the following"},
        "needs": [{"id": n["id"], "prompt": n["prompt"]} for n in needs],
        "actions": ["answer", "cancel"], "payload_schema": {"answer": schema},
    })
    if value.get("action") == "cancel":
        return {"outcome": outcome("cancelled", "cancelled by the teacher"), "route": "stop"}
    _validate_payload(value.get("payload"), schema)
    return {"answers": {**(state.get("answers") or {}), **value["payload"]}, "route": "ensure"}


# =============================================================================================
# plan loop
# =============================================================================================


def _offered_schema(ctx: Ctx) -> dict[str, Any]:
    return ctx.hook("planner_schema", copy.deepcopy(ctx.deps.pack.plan_schema), ctx)


def _control_specs(ctx: Ctx, plan_schema: dict[str, Any], allow_question: bool) -> list[dict[str, Any]]:
    specs = [
        {"type": "function", "function": {
            # The plan is the arguments: under a "plan" key a small model often wrote a list of its own fields.
            "name": "finish_plan", "description": "Submit the plan. Cite only segment or item IDs that tools returned.",
            "parameters": plan_schema}},
        {"type": "function", "function": {
            "name": "abstain", "description": "Stop because the inputs are unsuitable; the message is shown to the teacher.",
            "parameters": {"type": "object", "properties": {
                "reason_code": {"enum": ["off_topic", "too_short", "no_content", "other"]},
                "message": {"type": "string"}}, "required": ["reason_code", "message"]}}},
    ]
    if allow_question:
        specs.append({"type": "function", "function": {
            "name": "ask_teacher", "description": "Ask the teacher one question when the request is ambiguous.",
            "parameters": {"type": "object", "properties": {
                "question": {"type": "string"}, "options": {"type": "array", "items": {"type": "string"}},
                "why": {"type": "string"}}, "required": ["question"]}}})
    return specs


def _render_tools_for_prompt(specs: list[dict[str, Any]]) -> str:
    lines = []
    for s in specs:
        f = s["function"]
        lines.append(f"- name: {f['name']}\n  description: {f['description']}\n"
                     f"  arguments: {json.dumps(f['parameters'], ensure_ascii=False)}")
    return "\n".join(lines)


def _planner_messages(state: dict[str, Any], ctx: Ctx, specs: list[dict[str, Any]], native: bool,
                      notes: list[str]) -> list[dict[str, Any]]:
    c, lim = state["counters"], state["limits"]
    turns_left = lim["max_turns"] - c["planner_turns"]
    system = ctx.prompt("planner")
    system += f"\n\nOutput language for any text you write: {ctx.locale}."
    if not native:
        system += ("\n\nTools you can call:\n" + _render_tools_for_prompt(specs) +
                   '\n\nReply with exactly one JSON object and nothing else: {"tool": "<name>", "arguments": {...}}')
    brief = str(ctx.hook("brief", ctx))[:BRIEF_CHAR_CAP]
    # Status, problems and notes go last: a small model follows what is nearest to its reply.
    status = f"STATUS\nTurns left: {turns_left}. LLM calls left: {ctx.llm_left()}."
    problems = state.get("plan_problems") or []
    if problems:
        status += "\n\nPROBLEMS TO FIX\n" + "\n".join(f"- {p}" for p in problems)
    if notes:
        status += "\n\nNOTE\n" + "\n".join(notes)
    turns = state.get("turns") or []
    first = f"BRIEF\n{brief}" if turns else f"BRIEF\n{brief}\n\n{status}"
    messages: list[dict[str, Any]] = [{"role": "system", "content": system}, {"role": "user", "content": first}]

    history: list[list[dict[str, Any]]] = []
    for i, t in enumerate(turns):
        full = i >= len(turns) - K_FULL_TURNS
        history.append(_render_turn(t, ctx, native, full))
    # trim the oldest full turns first when over the cap; the brief stays
    def size() -> int:
        return sum(len(str(m.get("content") or "")) for m in messages) + sum(
            len(str(m.get("content") or "")) for h in history for m in h)
    i = 0
    while size() > PROMPT_CHAR_CAP and i < len(history):
        history[i] = _render_turn(turns[i], ctx, native, False)
        i += 1
    for h in history:
        messages.extend(h)
    if turns:
        messages.append({"role": "user", "content": status})
    return messages


def _render_turn(t: dict[str, Any], ctx: Ctx, native: bool, full: bool) -> list[dict[str, Any]]:
    if t.get("invalid"):
        why = f" ({t['error']})" if t.get("error") else ""
        note = {"role": "user", "content": f"That reply was not a valid tool call{why}. Call exactly one offered tool."}
        # An empty assistant turn is not a valid message (SC returns 400), e.g. after SC rejected the call.
        raw = t.get("raw", "")[:500]
        return [{"role": "assistant", "content": raw}, note] if raw.strip() else [note]
    if t.get("teacher_answer") is not None:
        return [{"role": "user", "content": f"TEACHER ANSWER: {json.dumps(t['teacher_answer'], ensure_ascii=False)}"}]
    results = {r["id"]: r for r in t.get("results", [])}

    def obs(call: dict[str, Any]) -> str:
        r = results.get(call["id"])
        if r is None:
            return "(no result)"
        if not full:
            return f"(earlier result, summary) {r['summary']}"
        stored = ctx.scratch.get(r["key"])
        return stored if isinstance(stored, str) else r["summary"]

    calls = t.get("calls", [])
    if native:
        out: list[dict[str, Any]] = [{"role": "assistant", "content": "", "tool_calls": [
            {"id": c["id"], "type": "function",
             "function": {"name": c["name"], "arguments": json.dumps(c["args"], ensure_ascii=False)}} for c in calls]}]
        out += [{"role": "tool", "tool_call_id": c["id"], "content": obs(c)} for c in calls]
        return out
    out = [{"role": "assistant", "content": json.dumps({"tool": c["name"], "arguments": c["args"]}, ensure_ascii=False)}
           for c in calls]
    out.append({"role": "user", "content": "\n\n".join(f"TOOL RESULT {c['name']}:\n{obs(c)}" for c in calls)})
    return out


def _parse_calls(res: Any, native: bool) -> list[dict[str, Any]] | None:
    """Tool calls from the reply, or None if the reply is not a valid call."""
    calls = []
    if native:
        for i, tc in enumerate(res.tool_calls or []):
            fn = tc.get("function", {})
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                return None
            if not isinstance(args, dict) or not fn.get("name"):
                return None
            calls.append({"id": tc.get("id") or f"c{i}", "name": fn["name"], "args": args})
        return calls or None
    from ..tools.builtin import parse_json
    try:
        obj = parse_json(res.content or "")
    except ValueError:
        return None
    if not isinstance(obj, dict) or not isinstance(obj.get("tool"), str) or not isinstance(obj.get("arguments", {}), dict):
        return None
    return [{"id": "c1", "name": obj["tool"], "args": obj.get("arguments", {})}]


def _submitted_plan(args: dict[str, Any], plan_schema: dict[str, Any]) -> dict[str, Any] | None:
    """``finish_plan``'s arguments are the plan; a plan wrapped in a ``plan`` key is accepted too."""
    wrapped = args.get("plan")
    if set(args) == {"plan"} and isinstance(wrapped, dict) and "plan" not in plan_schema.get("properties", {}):
        return wrapped
    return args or None


def _fallback(state: dict[str, Any], ctx: Ctx, code: str) -> dict[str, Any]:
    ctx.log(say("note.fallback", f"planner fallback: {code}", reason=code))
    if ctx.manifest.planner.fallback == "scripted":
        return {"fallback": code, "route": "scripted_plan",
                "_summary": say("planner.fallback", f"fallback ({code})", reason=code),
                "_details": [say("planner.fallback_why", FALLBACK_WHY.get(code, code) + "; the fixed-step plan takes over",
                                 reason=code)]}
    return {"fallback": code, "outcome": outcome(code, "the planner could not produce a plan"), "route": "stop"}


def planner(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
    c = dict(state["counters"])
    lim = state["limits"]
    notes: list[str] = []
    if c["planner_turns"] >= lim["max_turns"]:
        return _fallback(state, ctx, "planner_exhausted")
    if c["invalid_outputs"] >= lim["max_invalid_outputs"]:
        return _fallback(state, ctx, "planner_invalid_output")
    if c["no_progress"] >= lim["max_no_progress"]:
        if c["forced_finish"]:
            return _fallback(state, ctx, "planner_no_progress")
        c["forced_finish"] = 1
        notes.append("The last tool calls returned nothing new. Call finish_plan now.")
    why = [say("planner.reading_ended", "code ended the reading: the last calls returned nothing new")] if notes else []
    reserve = int(ctx.hook("estimate_write_calls", None, ctx)) + (1 if ctx.manifest.critic == "llm" else 0)
    used, limit = ctx.llm_used(), ctx.llm_limit()
    if used + 1 + reserve > limit:
        return _fallback(state, ctx, "planner_exhausted")
    last = used + 2 + reserve > limit or lim["max_turns"] - c["planner_turns"] == 1
    if last:
        notes.append("Budget: this is your last turn. Call finish_plan now.")
        why.append(say("planner.last_turn", "last planner turn within the budget: only finish_plan or abstain offered"))

    allow_question = c["questions"] < lim["max_questions"]
    if last or c["forced_finish"]:
        # Code ends the reading, not the model: only finish_plan and abstain are offered.
        specs = _control_specs(ctx, _offered_schema(ctx), False)
    else:
        reads = ctx.executor({t for t in ctx.manifest.tools}).offered(("read",))
        specs = [s.openai() for s in reads] + _control_specs(ctx, _offered_schema(ctx), allow_question)
    native = ctx.capabilities("planner").native_tools
    req = ChatRequest(messages=_planner_messages(state, ctx, specs, native, notes),
                      tools=specs if native else None, tool_choice="required" if native else None,
                      parallel_tool_calls=True if native else None,
                      max_tokens=int(ctx.hook("planner_max_tokens", ctx)))
    res = ctx.chat("planner", req)
    c["planner_turns"] += 1
    turns = list(state.get("turns") or [])
    calls = _parse_calls(res, native)
    if calls is None:
        c["invalid_outputs"] += 1
        turns.append({"invalid": True, "raw": (res.content or "")[:500], "error": (res.error or "")[:300] or None})
        return {"counters": c, "turns": turns, "route": "planner", "_summary": say("planner.invalid", "invalid output"),
                "_details": [*why, say("planner.not_a_call", "the reply was not a valid tool call"
                                       + (f" ({res.error[:150]})" if res.error else ""))]}
    # SC rejects a call to a tool it was not given; another provider may not
    offered = {s["function"]["name"] for s in specs}
    stray = list(dict.fromkeys(x["name"] for x in calls if x["name"] not in offered))
    calls = [x for x in calls if x["name"] in offered]
    if not calls:
        c["invalid_outputs"] += 1
        turns.append({"invalid": True, "raw": "", "error": f"{', '.join(stray)} is not offered in this turn"})
        return {"counters": c, "turns": turns, "route": "planner", "_summary": say("planner.invalid", "invalid output"),
                "_details": [*why, say("planner.not_offered", f"the reply called {', '.join(stray)}, which was not offered",
                                       tools=stray)]}
    if stray:
        ctx.log(f"planner: dropped calls to tools not offered: {stray}")
    c["invalid_outputs"] = 0

    control = next((x for x in calls if x["name"] in CONTROL_TOOLS), None)
    if control is not None:
        dropped = [x["name"] for x in calls if x is not control]
        if dropped:
            ctx.log(f"planner: control tool {control['name']} wins; dropped {dropped}")
        name, args = control["name"], control["args"]
        plan = _submitted_plan(args, ctx.deps.pack.plan_schema) if name == "finish_plan" else None
        if plan is not None:
            return {"counters": c, "turns": turns, "decision": {"kind": "finish_plan"}, "plan": plan,
                    "plan_source": "llm", "plan_version": int(state.get("plan_version") or 0) + 1,
                    "plan_problems": [], "route": "check_plan", "_summary": say("planner.plan", "plan proposed"),
                    "_details": [*why, *_plan_lines(plan, ctx)]}
        if name == "ask_teacher" and allow_question and args.get("question"):
            return {"counters": c, "turns": turns, "decision": {"kind": "ask_teacher", **args},
                    "route": "ask_teacher", "_summary": say("planner.ask", "question for the teacher")}
        if name == "abstain":
            msg = str(args.get("message") or args.get("reason_code") or "")[:500]
            return {"counters": c, "turns": turns, "decision": {"kind": "abstain", **args},
                    "outcome": outcome("abstained", msg), "route": "stop"}
        c["invalid_outputs"] += 1
        turns.append({"invalid": True, "raw": json.dumps(control, ensure_ascii=False)[:500]})
        return {"counters": c, "turns": turns, "route": "planner",
                "_summary": say("planner.invalid", "invalid control call")}
    turns.append({"calls": calls, "results": []})
    return {"counters": c, "turns": turns, "pending_calls": calls, "route": "tools",
            "_summary": say("planner.reads", ", ".join(x["name"] for x in calls), tools=[x["name"] for x in calls]),
            "_details": why}


def tools_node(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
    """Run the planner's read calls through the executor. Allowlist: the pack's read tools."""
    c = dict(state["counters"])
    registry = ctx.tools
    executor = ctx.executor({n for n in ctx.manifest.tools if n in registry and registry[n].side_effect == "read"})
    turns = list(state.get("turns") or [])
    current = dict(turns[-1]) if turns else {"calls": [], "results": []}
    results, lines, refs, progress = [], [], [], False
    for call in state.get("pending_calls") or []:
        r = executor.call(call["name"], call["args"], call_id=call["id"])
        key = f"obs:{call['id']}:{c['planner_turns']}"
        obs = r.observation
        if r.ok and not r.progress and r.summary.endswith("(repeat)"):
            obs = ("You already made this exact call; the result has not changed (shown again below). "
                   "Read something else or call finish_plan.\n" + obs)
        ctx.scratch.put(key, "obs", obs)
        results.append({"id": call["id"], "name": call["name"], "summary": r.summary, "key": key, "ok": r.ok})
        lines.append(f"{call['name']}: {r.summary}")
        refs += [x.model_dump(mode="json") for x in r.refs]
        progress = progress or (r.ok and r.progress)
    current["results"] = results
    turns[-1:] = [current]
    c["no_progress"] = 0 if progress else c["no_progress"] + 1
    if progress:
        c["forced_finish"] = 0
    return {"counters": c, "turns": turns, "pending_calls": [], "observations": lines,
            "evidence_pool": refs, "route": "planner"}


def ask_teacher(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
    d = state.get("decision") or {}
    question = d.get("question")
    prompt = question if isinstance(question, dict) else {ctx.locale: str(question)}
    schema = {"type": "object", "properties": {"text": {"type": "string"}, "choice": {"type": "string"}},
              "additionalProperties": False}
    value = interrupt({"kind": "input_request", "origin": "planner", "prompt": prompt,
                       "options": d.get("options") or [], "why": d.get("why", ""),
                       "actions": ["answer", "cancel"], "payload_schema": {"answer": schema}})
    if value.get("action") == "cancel":
        return {"outcome": outcome("cancelled", "cancelled by the teacher"), "route": "stop"}
    _validate_payload(value.get("payload"), schema)
    c = dict(state["counters"])
    c["questions"] += 1
    turns = list(state.get("turns") or [])
    turns.append({"teacher_answer": value.get("payload")})
    return {"counters": c, "turns": turns, "decision": None, "route": "planner"}


def scripted_plan(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
    """Run the pack's ``scripted_plan`` hook. Its tool calls are restricted to ``scripted_steps``;
    calls the LLM planner already made come from the duplicate cache (runtime §7.4)."""
    plan = ctx.hook("scripted_plan", ctx)
    if not isinstance(plan, dict):
        raise HookError("hook scripted_plan must return a dict")
    source = "scripted_fallback" if state.get("fallback") else "scripted"
    return {"plan": plan, "plan_source": source, "plan_version": int(state.get("plan_version") or 0) + 1,
            "plan_problems": [], "route": "check_plan", "_summary": say(f"plan.{source}", source),
            "_details": _plan_lines(plan, ctx)}


def check_plan(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
    plan = state.get("plan") or {}
    teacher_edit = (state.get("review") or {}).get("action") == "edit"
    tidied: list[str] = []
    if state.get("plan_source") == "llm" and not teacher_edit and isinstance(plan, dict):
        plan, notes = ctx.hook("normalize_plan", copy.deepcopy(plan), ctx)
        tidied = [str(n) for n in notes]
    out = _check_plan(state, ctx, plan, teacher_edit)
    if tidied:
        out = {**out, "plan": plan, "_details": [*tidied, *(out.get("_details") or [])]}
    return out


def _check_plan(state: dict[str, Any], ctx: Ctx, plan: Any, teacher_edit: bool) -> dict[str, Any]:
    problems = [_prefixed("plan ", schema_error(e))
                for e in jsonschema.Draft202012Validator(ctx.deps.pack.plan_schema).iter_errors(plan)][:10]
    if not problems:
        problems += [str(p) for p in ctx.hook("accept", plan, ctx)]
        pool = {EvidenceRef.model_validate(r).locator.key() for r in state.get("evidence_pool") or []}
        unknown = [e for e in dict.fromkeys(ctx.hook("cited", plan)) if e not in pool]
        problems += [say("check.uncited", f"cites {e}, which no tool returned in this mission") for e in unknown]
    c = dict(state["counters"])
    if not problems:
        m = ctx.manifest
        wants_review = m.review.plan_review == "required" or (
            m.review.plan_review == "optional" and state.get("review_plan"))
        nxt = "plan_review" if wants_review and not teacher_edit else ("dispatch" if m.writes else "collect")
        return {"plan_problems": [], "work_request": WorkRequest(reason="plan").model_dump(),
                "review": None, "route": nxt, "_summary": say("check.accepted", "plan accepted")}
    if teacher_edit:
        return {"plan_problems": problems, "route": "plan_review",
                "_summary": say("check.problems", f"{len(problems)} problems", n=len(problems)), "_details": problems}
    if state.get("plan_source") == "llm" and c["replans"] < state["limits"]["max_replans"]:
        c["replans"] += 1
        return {"plan_problems": problems, "counters": c, "route": "planner",
                "_summary": say("check.problems", f"{len(problems)} problems", n=len(problems)),
                "_details": [*problems, say("check.sent_back", "sent back to the planner to fix")]}
    ctx.log(say("note.plan_invalid", "plan invalid: " + "; ".join(problems)[:400], n=len(problems)), "warning")
    if state.get("plan_source") == "llm" and ctx.manifest.planner.fallback == "scripted":
        fallback = _fallback(state, ctx, "plan_invalid")
        return {**fallback, "plan_problems": [], "_details": [*problems, *fallback["_details"]]}
    return {"plan_problems": problems, "outcome": outcome("plan_invalid", "no valid plan could be made"),
            "route": "stop", "_details": problems}


def plan_review(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
    plan_schema = ctx.deps.pack.plan_schema
    comment = {"type": "object", "properties": {"comment": {"type": "string", "minLength": 1}}, "required": ["comment"]}
    value = interrupt({
        "kind": "plan_review", "prompt": {"zh-CN": "请确认计划", "en-US": "Review the plan"},
        "plan": state.get("plan"), "plan_version": state.get("plan_version"), "problems": state.get("plan_problems"),
        "problems_msgs": _msgs(state, state.get("plan_problems") or []),
        "actions": ["approve", "edit", "redirect", "reject"],
        "payload_schema": {"edit": {"type": "object", "properties": {"plan": plan_schema}, "required": ["plan"]},
                           "redirect": comment},
    })
    action = value.get("action")
    review = {"action": action, "comment": value.get("comment") or (value.get("payload") or {}).get("comment")}
    if action == "approve":
        return {"review": review, "route": "dispatch" if ctx.manifest.writes else "collect",
                "work_request": WorkRequest(reason="plan").model_dump()}
    if action == "edit":
        plan = (value.get("payload") or {}).get("plan")
        _validate_payload(plan, plan_schema)
        return {"review": review, "plan": plan, "plan_version": int(state.get("plan_version") or 0) + 1,
                "route": "check_plan"}
    if action == "redirect":
        return {"review": review, "plan_problems": [say("plan.teacher", f"Teacher: {review['comment']}", comment=review["comment"])],
                "route": "planner" if ctx.manifest.planner.kind == "llm" else "scripted_plan"}
    return {"review": review, "outcome": outcome("rejected", "the teacher rejected the plan"), "route": "stop"}


# =============================================================================================
# write and check
# =============================================================================================

def dispatch(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
    req = WorkRequest.model_validate(state.get("work_request") or {"reason": "plan"})
    items = [ctx.checked(i, WorkItem, "work_items") for i in ctx.hook("work_items", state.get("plan") or {}, req, ctx)]
    if ctx.llm_used() + len(items) > ctx.llm_limit():
        return _budget_exhausted(state)
    details = [say("dispatch.batch", f"{i.id}: {', '.join(i.targets)}", n=k, questions=question_numbers(i.targets))
               for k, i in enumerate(items, 1)]
    details += [_question_line(t, fb) for t, fb in req.feedback.items()]          # why these are written again
    update: dict[str, Any] = {"work_items": [i.model_dump() for i in items], "route": "write",
                              "_summary": say(f"dispatch.{req.reason}", f"{len(items)} work items ({req.reason})",
                                              n=len(items)),
                              "_details": details}
    if req.reason in ("plan", "teacher_regenerate"):
        update["results"] = {RESET: True}
        update["write_problems"] = {RESET: True}
    else:   # rewrite only the targets; clear their earlier problems
        update["write_problems"] = {t: [] for i in items for t in i.targets}
    return update


def write(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
    item = WorkItem.model_validate(state["_item"])
    result = ctx.checked(ctx.hook("write", item, ctx), WorkResult, "write")
    return {"results": result.outputs, "write_problems": result.problems}


def collect(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
    results = dict(state.get("results") or {})
    late = ctx.deps.wall.exceeded()
    if late and not results:
        return _budget_exhausted(state, TimeLimitReached())
    cand = ctx.checked(ctx.hook("merge", results, ctx), Candidate, "merge")
    update = {"candidate": cand.model_dump(mode="json"), "route": "validate",
              "_summary": say("collect.targets", f"{len(cand.targets)} targets", n=len(cand.targets))}
    if late:   # what was written becomes the draft; the targets not written are listed for the teacher
        missing = [_question_line(t, "; ".join(p), p) for t, p in (state.get("write_problems") or {}).items() if p]
        update.update(degraded=True, route="save_draft",
                      warnings=[*_warn(state, say("warn.time_limit", TIME_WARNING)), *missing],
                      _summary=say("collect.targets_late", f"{len(cand.targets)} targets, time limit reached",
                                   n=len(cand.targets)))
    return update


def _crit_lines(crit: Critique) -> list[str]:
    return [_question_line(t, "; ".join(p), p) for t, p in crit.items.items()] + list(crit.general) + list(crit.warnings)


def _prefixed(prefix: str, text: str) -> str:
    m = coded(text)
    return say(m["code"], prefix + text, **m["values"]) if m else prefix + text


def _question_line(target: str, text: str, parts: list[str] | None = None) -> str:
    """``q2: problem`` for the step log, with each problem's own message code when it has one."""
    problems = [{**(coded(p) or {}), "text": p} for p in (parts if parts is not None else [text])]
    return say("question.problems", f"{target}: {text}", question=question_numbers([target])[0], problems=problems)


def _rewrite_line(targets: list[str]) -> str:
    return say("check.rewrite", f"rewrite {', '.join(sorted(targets))}", questions=question_numbers(sorted(targets)))


def _plan_lines(plan: Any, ctx: Ctx) -> list[str]:
    """The pack's description of a plan for the step log; a broken description never stops the mission."""
    if not isinstance(plan, dict):
        return []
    try:
        return [str(x) for x in ctx.hook("describe_plan", plan, ctx) or []]
    except HookError:
        return []


def _afford_rewrite(ctx: Ctx, targets: list[str]) -> bool:
    """A rewrite costs about one write call per two targets (the #106 batch size)."""
    return ctx.llm_used() + max(1, math.ceil(len(targets) / 2)) <= ctx.llm_limit()


def _rewrite(state: dict[str, Any], critique: Critique) -> dict[str, Any]:
    c = dict(state["counters"])
    c["rewrites"] += 1
    feedback = {t: "; ".join(p) for t, p in critique.items.items()}
    return {"counters": c, "route": "dispatch",
            "work_request": WorkRequest(reason="rewrite", targets=sorted(critique.items), feedback=feedback).model_dump()}


def validate(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
    cand = Candidate.model_validate(state["candidate"])
    crit = ctx.checked(ctx.hook("validate", cand, ctx), Critique, "validate")
    written = {t: p for t, p in (state.get("write_problems") or {}).items() if p}
    crit = crit.merged(Critique(items=written))
    update: dict[str, Any] = {"critique": crit.model_dump(), "_summary": say("validate.clean", "clean") if crit.clean()
                              else say("validate.problems", f"{len(crit.items)} items with problems", n=len(crit.items))}
    c, lim = state["counters"], state["limits"]
    update["_details"] = _crit_lines(crit)
    if crit.items and c["rewrites"] < lim["max_rewrites"] and _afford_rewrite(ctx, list(crit.items)):
        update["_details"].append(_rewrite_line(list(crit.items)))
        return {**update, **_rewrite(state, crit)}
    if crit.clean() and ctx.manifest.critic == "llm":
        if ctx.llm_left() >= 1:
            return {**update, "route": "critic"}
        return {**update, "route": "save_draft", "warnings": _warn(state, say("warn.critic_skipped", "critic skipped: LLM call budget used up"))}
    if crit.items:
        update["_details"].append(say("check.no_rewrite_left", "no rewrite left: kept as warnings for the teacher"))
    warnings = list(state.get("warnings") or [])
    warnings += [_question_line(t, "; ".join(p), p) for t, p in crit.items.items()] + crit.general + crit.warnings
    return {**update, "warnings": warnings, "route": "save_draft"}


def critic(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
    cand = Candidate.model_validate(state["candidate"])
    crit = ctx.checked(ctx.hook("critique", cand, ctx), Critique, "critique")
    update: dict[str, Any] = {"critique": crit.model_dump(),
                              "_summary": say("critic.passed", "passed") if crit.clean() else say("critic.problems", "problems"),
                              "_details": _crit_lines(crit)}
    c, lim = state["counters"], state["limits"]
    if crit.clean():
        return {**update, "route": "save_draft", "warnings": list(state.get("warnings") or []) + crit.warnings}
    if crit.items and c["rewrites"] < lim["max_rewrites"] and _afford_rewrite(ctx, list(crit.items)):
        update["_details"].append(_rewrite_line(list(crit.items)))
        return {**update, **_rewrite(state, crit)}
    if crit.general and ctx.manifest.planner.kind == "llm" and c["replans"] < lim["max_replans"]:
        c2 = dict(c)
        c2["replans"] += 1
        update["_details"].append(say("critic.replan", "sent back to the planner"))
        return {**update, "counters": c2, "plan_problems": crit.general, "route": "planner"}
    update["_details"].append(say("check.no_rewrite_left", "no rewrite left: kept as warnings for the teacher"))
    warnings = list(state.get("warnings") or [])
    warnings += [_question_line(t, "; ".join(p), p) for t, p in crit.items.items()] + crit.general + crit.warnings
    return {**update, "warnings": warnings, "route": "save_draft"}


# =============================================================================================
# review and finish
# =============================================================================================

def save_draft(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
    """Save the candidate as a new artifact version (``in_review``). Idempotent: the same content
    gives the same version, so a replay after a crash does not add one."""
    cand = Candidate.model_validate(state["candidate"])
    draft = ctx.checked(ctx.hook("artifact", cand, ctx), ArtifactDraft, "artifact")
    previous = state.get("artifact")
    content = canonical_json(draft.content)
    mat = ctx.deps.services.store.put(MaterialDraft(
        type=draft.type, title=draft.title, material_id=previous["artifact_id"] if previous else None,
        source=Source(kind="agent", mission_id=ctx.mission_id, agent=f"{ctx.manifest.id}@{ctx.manifest.version}"),
        fields=draft.fields, files=[NewFile(role="content", name="content.json", mime="application/json", data=content)],
        review=Review(state="in_review"), evidence=draft.evidence,
    ))
    ref = {"artifact_id": mat.id, "version": mat.version, "sha256": mat.content_sha256}
    if not previous or previous["version"] != mat.version:
        by = "teacher" if (state.get("review") or {}).get("action") == "edit" else "agent"
        ctx.deps.emit("artifact.version", {**ref, "by": by})
    return {"artifact": ref, "degraded": False, "route": "output_review", "_summary": say("draft.version", f"version {mat.version}", n=mat.version)}


def output_review(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
    m = ctx.manifest
    art = state["artifact"]
    cand = Candidate.model_validate(state["candidate"])
    c = dict(state["counters"])
    rounds_left = c["teacher_rounds"] < state["limits"]["teacher_rounds"]
    actions = ["approve", "edit"]       # a teacher edit needs no model call, so it is not a round
    if rounds_left:
        actions += (["revise", "regenerate"] if m.writes else []) + ["redirect"]
    actions.append("reject")
    edit = {"type": "object", "properties": {"content": {"type": "object"}}, "required": ["content"],
            "additionalProperties": False}
    revise = {"type": "object", "properties": {
        "targets": {"type": "array", "items": {"enum": cand.targets}, "minItems": 1, "uniqueItems": True},
        "feedback": {"type": "object", "additionalProperties": {"type": "string"}}},
        "required": ["targets"], "additionalProperties": False}
    redirect = {"type": "object", "properties": {"comment": {"type": "string", "minLength": 1}}, "required": ["comment"]}
    value = interrupt({
        "kind": "output_review", "prompt": {"zh-CN": "请审阅草稿", "en-US": "Review the draft"},
        "artifact": art, "targets": cand.targets, "warnings": state.get("warnings") or [],
        "warnings_msgs": _msgs(state, state.get("warnings") or []),
        "edit_problems": state.get("edit_problems") or [],
        "edit_problems_msgs": _msgs(state, state.get("edit_problems") or []), "actions": actions,
        "round": c["teacher_rounds"],
        "rounds_note": None if rounds_left else {"zh-CN": "修改次数已用完：可以通过、自己修改或拒绝", "en-US": "No revision rounds left: approve, edit or reject"},
        "payload_schema": {"edit": edit, "revise": revise, "redirect": redirect},
    })
    action = value.get("action")
    if action not in actions:
        raise HookError(f"action {action} is not allowed here")
    store = ctx.deps.services.store
    ref = MaterialRef(material_id=art["artifact_id"], version=art["version"])
    review = {"action": action, "comment": value.get("comment")}
    if action == "approve":
        if value.get("artifact_version") != art["version"]:
            raise HookError("approval names a different version")
        approved = store.set_review(ref, Review(state="approved", approved_by="local", approved_at=now_iso(),
                                                approval_hash=art["sha256"], approved_version=art["version"]))
        try:                                  # approved output can be another mission's input: make it searchable
            ctx.deps.services.retrieval.index(approved)
        except Exception as exc:              # search is a convenience; the approval stands
            log.warning("indexing the approved artifact %s failed: %s", approved.id, exc)
        return {"review": review, "route": "finalize"}
    if action == "reject":
        store.set_review(ref, Review(state="rejected"))
        return {"review": review, "outcome": outcome("rejected", "the teacher rejected the draft"), "route": "stop"}
    if action == "edit":
        return _teacher_edit(state, ctx, cand, value.get("payload") or {}, edit, review)

    # a new round: fresh wall clock, LLM budget topped up by the cost of the requested work
    c["teacher_rounds"] += 1
    budget = dict(state["budget"])
    budget["round"] = int(budget.get("round", 0)) + 1
    plan = state.get("plan") or {}
    payload = value.get("payload") or {}
    if action == "revise":
        _validate_payload(payload, revise)
        req = WorkRequest(reason="teacher_revise", targets=payload["targets"], feedback=payload.get("feedback") or {})
        topup = math.ceil(len(req.targets) / 2) + (1 if m.critic == "llm" else 0)
        route = "dispatch"
    elif action == "regenerate":
        req = WorkRequest(reason="teacher_regenerate")
        topup = int(ctx.hook("estimate_write_calls", plan, ctx)) + (1 if m.critic == "llm" else 0)
        route = "dispatch"
    else:
        _validate_payload(payload, redirect)
        review["comment"] = payload["comment"]
        req = WorkRequest(reason="plan")
        topup = m.limits.max_turns + int(ctx.hook("estimate_write_calls", plan, ctx)) + 1
        route = "planner" if m.planner.kind == "llm" else "scripted_plan"
        for k in ("planner_turns", "invalid_outputs", "no_progress", "forced_finish", "replans"):
            c[k] = 0
    # the topped-up limit counts from what is already used
    budget["llm_calls_limit"] = max(int(budget["llm_calls_limit"]), ctx.llm_used()) + topup
    c["rewrites"] = 0
    ctx.deps.wall.new_round(m.limits.round_wall_s)
    update = {"review": review, "counters": c, "budget": budget, "work_request": req.model_dump(), "route": route,
              "warnings": [], "degraded": False}
    if action == "redirect":
        update["plan_problems"] = [f"Teacher: {payload['comment']}"]
        update["fallback"] = None
    return update


MAX_EDIT_BYTES = 1_000_000


def _teacher_edit(state: dict[str, Any], ctx: Ctx, cand: Candidate, payload: dict[str, Any],
                  schema: dict[str, Any], review: dict[str, Any]) -> dict[str, Any]:
    """The teacher's own text becomes the next version. The pack's ``edited`` hook checks it and
    rebuilds the candidate; evidence must still come from the pool. Structural problems found by
    ``validate`` are shown as warnings: nothing is rewritten by the model."""
    _validate_payload(payload, schema)
    try:
        if len(canonical_json(payload["content"])) > MAX_EDIT_BYTES:
            raise InvalidEdit(["the edited content is too large"])
        new = ctx.checked(ctx.hook("edited", payload["content"], cand, ctx), Candidate, "edited")
        pool = {EvidenceRef.model_validate(r).locator.key() for r in state.get("evidence_pool") or []}
        unknown = sorted({e.locator.key() for e in new.evidence} - pool)
        if unknown:
            raise InvalidEdit([f"cites {e}, which no tool returned in this mission" for e in unknown])
    except InvalidEdit as exc:
        return {"edit_problems": exc.problems[:20], "route": "output_review"}
    crit = ctx.checked(ctx.hook("validate", new, ctx), Critique, "validate")
    warnings = [f"{t}: {'; '.join(p)}" for t, p in crit.items.items()] + crit.general + crit.warnings
    return {"candidate": new.model_dump(mode="json"), "warnings": warnings, "edit_problems": [],
            "review": review, "route": "save_draft"}


def finalize(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
    art = state["artifact"]
    material = ctx.deps.services.store.get(MaterialRef(material_id=art["artifact_id"], version=art["version"]))
    ctx.hook("finalize", material, ctx)
    return {"outcome": outcome("completed", "draft approved")}


def stop(state: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
    if state.get("outcome"):
        return {}
    code = state.get("fallback") or "infrastructure"
    return {"outcome": outcome(code, "the mission stopped")}


def _validate_payload(value: Any, schema: dict[str, Any]) -> None:
    """Resume values are validated by the API and again here: a checkpoint may be resumed by a later
    backend version (runtime §6.2)."""
    try:
        jsonschema.validate(value, schema)
    except jsonschema.ValidationError as exc:
        raise HookError(f"invalid resume payload: {exc.message}") from exc


# =============================================================================================
# builder
# =============================================================================================

def build_graph(pack: Any, saver: Any) -> Any:
    """Compile the template for one pack (runtime §2.3). Cached per pack id@version by the caller."""
    m = pack.manifest
    g = StateGraph(MissionState, context_schema=MissionDeps)

    def add(name: str, body: Body, targets: list[str] | None, *, guarded: bool = True) -> None:
        g.add_node(name, node(name, body, guarded=guarded))
        if targets is not None:
            g.add_conditional_edges(name, router(name, targets), targets)

    llm_planner = m.planner.kind == "llm"
    plan_review_on = m.review.plan_review != "off"
    after_plan = (["plan_review"] if plan_review_on else []) + (["dispatch"] if m.writes else ["collect"])
    replan = ["planner"] if llm_planner else []
    late = ["save_draft"]          # limits hit in a later teacher round: show the existing draft
    redo_plan = ["planner"] if llm_planner else ["scripted_plan"]

    g.add_edge(START, "admit")
    add("admit", admit, ["intake", "stop"])
    add("intake", intake, ["ensure", "stop"])
    add("ensure", ensure, ["input_request", "stop"] + (["planner"] if llm_planner else ["scripted_plan"]))
    add("input_request", input_request, ["ensure", "stop"], guarded=False)
    if llm_planner:
        add("planner", planner, ["tools", "ask_teacher", "check_plan", "planner", "stop", *late] +
            (["scripted_plan"] if m.planner.fallback == "scripted" else []))
        add("tools", tools_node, ["planner", "stop", *late])
        add("ask_teacher", ask_teacher, ["planner", "stop"], guarded=False)
    if not llm_planner or m.planner.fallback == "scripted":
        add("scripted_plan", scripted_plan, ["check_plan", "stop", *late])
    add("check_plan", check_plan, [*after_plan, *replan, "stop", *late] +
        (["scripted_plan"] if llm_planner and m.planner.fallback == "scripted" else []))
    if plan_review_on:
        add("plan_review", plan_review, sorted({*(["dispatch"] if m.writes else ["collect"]), "check_plan",
                                                *redo_plan, "stop"}), guarded=False)
    if m.writes:
        add("dispatch", dispatch, None)
        g.add_conditional_edges("dispatch", fan_out, ["write", "collect", "save_draft", "stop"])
        add("write", write, None)
        g.add_edge("write", "collect")
    add("collect", collect, ["validate", "save_draft", "stop"])
    v_targets = ["save_draft", "stop"] + (["dispatch"] if m.writes else []) + (["critic"] if m.critic == "llm" else [])
    add("validate", validate, v_targets)
    if m.critic == "llm":
        add("critic", critic, ["save_draft", "stop"] + (["dispatch"] if m.writes else []) + replan)
    add("save_draft", save_draft, ["output_review", "stop"], guarded=False)
    review_targets = ["finalize", "stop", "save_draft", "output_review"] + (["dispatch"] if m.writes else []) + redo_plan
    add("output_review", output_review, sorted(set(review_targets)), guarded=False)
    add("finalize", finalize, None, guarded=False)
    g.add_edge("finalize", END)
    add("stop", stop, None, guarded=False)
    g.add_edge("stop", END)
    return g.compile(checkpointer=saver)


def initial_state(mission_id: str, pack: Any, req: MissionRequest, locale: str) -> dict[str, Any]:
    m = pack.manifest
    return {
        "mission_id": mission_id, "agent": {"id": m.id, "version": m.version}, "locale": locale,
        "params": req.params, "goal": req.goal, "request_inputs": req.inputs, "inputs": {},
        "limits": m.limits.model_dump(), "review_plan": req.review_plan, "work": {}, "needs": [], "answers": {},
        "turns": [], "pending_calls": [], "decision": None, "observations": [], "evidence_pool": [],
        "plan": None, "plan_version": 0, "plan_problems": [], "edit_problems": [], "plan_source": None, "fallback": None,
        "work_request": None, "work_items": [], "results": {}, "write_problems": {}, "candidate": None,
        "critique": None, "warnings": [], "artifact": None, "review": None, "counters": initial_counters(),
        "budget": {"llm_calls_limit": m.budget.llm_calls, "round": 0}, "route": None, "degraded": False,
        "outcome": None,
    }


__all__ = ["build_graph", "initial_state", "LABELS", "KIND"]
