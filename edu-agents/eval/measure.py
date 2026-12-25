# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Measurements of one mission (M2-plan §4.2), from the files ``run.py`` saved in its folder.

usage: python eval/measure.py <results folder>      re-measure every mission and rewrite results.json
"""

from __future__ import annotations

import collections
import json
import re
import sys
from pathlib import Path
from typing import Any

from common import read_json, ts, write_json

DONE_LIMIT_S = 600           # the M2 done criterion: request -> draft on a class of 60 minutes or more
DONE_MIN_LENGTH_MIN = 60
PLANNER_INVALID = ("invalid output", "invalid control call")
WRITER_TOOLS = ("item_generate", "item_revise")
SLOT_LINE = re.compile(r"^(q\d+):")


def events_of(mdir: Path) -> list[dict[str, Any]]:
    ev = read_json(mdir / "events.json", [])
    return ev.get("events", []) if isinstance(ev, dict) else ev


def draft_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The events up to the first output review: what it took to produce the draft."""
    for i, e in enumerate(events):
        if e["type"] == "interrupt.opened" and (e["data"].get("interrupt") or {}).get("kind") == "output_review":
            return events[: i + 1]
    return events


def measure(mdir: Path) -> dict[str, Any]:
    case = read_json(mdir / "case.json", {})
    mission = read_json(mdir / "mission.json", {})
    events = events_of(mdir)
    draft = draft_events(events)
    reached = bool(draft) and draft[-1]["type"] == "interrupt.opened" \
        and (draft[-1]["data"].get("interrupt") or {}).get("kind") == "output_review"
    ended = ts(events[-1]["ts"]) - ts(events[0]["ts"]) if events and not reached else None
    artifact = read_json(mdir / "artifact.json")
    segments = read_json(mdir / "segments.json", [])
    wall = ts(draft[-1]["ts"]) - ts(draft[0]["ts"]) if reached else None
    length_min = case.get("length_min") or 0
    return {
        "draft": reached,
        "wall_s": wall,
        "ended_s": ended,
        "runtime_wall_s": ((mission.get("budget") or {}).get("wall_s") or {}).get("used"),
        "llm": llm_calls(draft),
        "plan_source": mission.get("plan_source"),
        "fallback": fallback_code(draft),
        "invalid_outputs": invalid_outputs(draft),
        "writer_json_repairs": writer_json_repairs(mdir / "captures", events),
        "rewrites": rewrites(draft),
        "critic": critic_verdicts(draft),
        "warnings": list((mission.get("interrupt") or {}).get("warnings") or []) if reached else [],
        "class_span": class_span(artifact, segments),
        "done_criterion": {
            "applies": length_min >= DONE_MIN_LENGTH_MIN, "limit_s": DONE_LIMIT_S,
            "met": bool(reached and wall is not None and wall <= DONE_LIMIT_S) if length_min >= DONE_MIN_LENGTH_MIN
                   else None,
        },
    }


def llm_calls(events: list[dict[str, Any]]) -> dict[str, Any]:
    roles: dict[str, dict[str, float]] = {}
    reasons: collections.Counter[str] = collections.Counter()
    for e in events:
        if e["type"] != "llm.call":
            continue
        d = e["data"]
        r = roles.setdefault(d.get("role") or "?", {"calls": 0, "seconds": 0.0, "prompt_tokens": 0,
                                                    "completion_tokens": 0})
        usage = d.get("usage") or {}
        r["calls"] += 1
        r["seconds"] = round(r["seconds"] + (d.get("latency_ms") or 0) / 1000, 1)
        r["prompt_tokens"] += usage.get("prompt_tokens") or 0
        r["completion_tokens"] += usage.get("completion_tokens") or 0
        reasons[d.get("finish_reason") or "?"] += 1
    return {"total": sum(int(r["calls"]) for r in roles.values()), "by_role": roles,
            "finish_reasons": dict(reasons)}


def fallback_code(events: list[dict[str, Any]]) -> str | None:
    for e in events:
        if e["type"] == "log":
            m = re.match(r"planner fallback: (\S+)", e["data"].get("message", ""))
            if m:
                return m.group(1)
    return None


def invalid_outputs(events: list[dict[str, Any]]) -> dict[str, int]:
    planner = sum(1 for e in events if e["type"] == "phase.finished" and e["data"].get("phase") == "planner"
                  and e["data"].get("summary") in PLANNER_INVALID)
    writer = sum(1 for e in events if e["type"] == "tool.result" and e["data"].get("tool") in WRITER_TOOLS
                 and not e["data"].get("ok") and _error_code(e["data"].get("error")) == "invalid_model_output")
    return {"planner": planner, "writer": writer}


def _error_code(error: Any) -> str | None:
    if isinstance(error, dict):
        return error.get("code")
    return str(error) if error else None


def rewrites(events: list[dict[str, Any]]) -> dict[str, int]:
    """Rewrite rounds sent back by the structural check and by the critic, and the questions they covered."""
    out = {"after_validate": 0, "after_critic": 0, "questions": 0}
    for e in events:
        d = e["data"]
        if e["type"] != "phase.finished" or d.get("phase") not in ("validate", "critic"):
            continue
        for line in d.get("details") or []:
            if str(line).startswith("rewrite "):
                out["after_" + d["phase"]] += 1
                out["questions"] += len([t for t in str(line)[8:].split(",") if t.strip()])
    return out


def critic_verdicts(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One entry per critic pass: its summary and the questions it flagged."""
    out = []
    for e in events:
        d = e["data"]
        if e["type"] == "phase.finished" and d.get("phase") == "critic":
            flagged = sorted({m.group(1) for line in d.get("details") or [] if (m := SLOT_LINE.match(str(line)))})
            out.append({"summary": d.get("summary", ""), "flagged": flagged})
    return out


def class_span(artifact: dict[str, Any] | None, segments: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The part of the class the questions cite: first and last cited second, against the class length."""
    if not artifact or not segments:
        return None
    by_id = {s["seg_id"]: s for s in segments}
    cited = [by_id[e] for it in (artifact.get("content") or {}).get("items", []) for e in it.get("evidence") or []
             if e in by_id]
    length = max(s["end_s"] for s in segments)
    if not cited:
        return {"start_s": None, "end_s": None, "span_s": 0.0, "class_s": length, "fraction": 0.0}
    start, end = min(s["start_s"] for s in cited), max(s["end_s"] for s in cited)
    return {"start_s": start, "end_s": end, "span_s": end - start, "class_s": length,
            "fraction": round((end - start) / length, 3) if length else None}


# --- JSON repairs, from the model-call captures ---------------------------------------------------

def captures_of(folder: Path) -> list[dict[str, Any]]:
    return [json.loads(f.read_text(encoding="utf-8")) for f in sorted(folder.glob("*.json"))] if folder.is_dir() else []


def capture_roles(captures: list[dict[str, Any]], events: list[dict[str, Any]]) -> list[str | None]:
    """The role of each capture. Answered calls (200, and 502 for a rejected tool call) pair in order with the
    ``llm.call`` events; if the counts differ (a call outside the mission, a lost capture) or a pair contradicts the
    request's content (calls of different roles overlapping), the request's content decides."""
    roles = [e["data"].get("role") for e in events if e["type"] == "llm.call"]
    answered = [i for i, c in enumerate(captures) if c.get("status") in (200, 502) and not _is_probe(c)]
    by_request = [_role_from_request(c) for c in captures]
    out: list[str | None] = [None] * len(captures)
    if len(answered) == len(roles):
        for i, role in zip(answered, roles, strict=True):
            out[i] = role
        if all(by_request[i] in (None, out[i]) for i in answered):
            return out
    return by_request


def _is_probe(capture: dict[str, Any]) -> bool:
    tools = (capture.get("request") or {}).get("tools") or []
    return [t.get("function", {}).get("name") for t in tools] == ["ping"]


def _role_from_request(capture: dict[str, Any]) -> str | None:
    req = capture.get("request") or {}
    if not isinstance(req, dict) or _is_probe(capture):
        return None
    if req.get("tools"):
        return "planner"
    text = " ".join(str(m.get("content", "")) for m in req.get("messages", []))
    if "ITEMS:" in text:
        return "critic"
    if "SPEC:" in text:
        return "writer"
    return None


def reply_text(capture: dict[str, Any]) -> str:
    try:
        return capture["response"]["choices"][0]["message"].get("content") or ""
    except (KeyError, IndexError, TypeError):
        return ""


def needs_repair(text: str) -> bool:
    """Whether a reply with JSON in it goes to json-repair: the same strict step as edu-agents' ``parse_json``
    (code fence, first ``{`` or ``[``, ``raw_decode``, so text after the JSON is ignored)."""
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    start = min((i for i in (text.find("{"), text.find("[")) if i >= 0), default=-1)
    if start < 0:
        return False
    try:
        json.JSONDecoder().raw_decode(text[start:])
        return False
    except ValueError:
        return True


def writer_json_repairs(folder: Path, events: list[dict[str, Any]]) -> dict[str, Any]:
    captures = captures_of(folder)
    if not captures:
        return {"measured": False, "replies": 0, "repaired": 0}
    roles = capture_roles(captures, events)
    replies = [c for c, r in zip(captures, roles, strict=True) if r == "writer" and c.get("status") == 200]
    return {"measured": True, "replies": len(replies), "repaired": sum(needs_repair(reply_text(c)) for c in replies)}


# --- questions, for the reviewer and the report ----------------------------------------------------

def questions(mdir: Path) -> list[dict[str, Any]]:
    artifact = read_json(mdir / "artifact.json")
    if not artifact:
        return []
    content = artifact.get("content") or {}
    slots = {s.get("id"): s for s in (content.get("plan") or {}).get("slots", [])}
    by_id = {s["seg_id"]: s for s in read_json(mdir / "segments.json", [])}
    out = []
    for it in content.get("items", []):
        slot = slots.get(it.get("slot_id"), {})
        out.append({
            "slot_id": it.get("slot_id"), "type": it.get("type"), "difficulty": it.get("difficulty"),
            "requested": {"type": slot.get("type"), "difficulty": slot.get("difficulty")},
            "stem": it.get("stem"), "options": it.get("options") or [], "answer": it.get("answer"),
            "explanation": it.get("explanation"), "knowledge_point": it.get("knowledge_point"),
            "evidence": [{"seg_id": e, "start_s": by_id[e]["start_s"], "end_s": by_id[e]["end_s"]}
                         if e in by_id else {"seg_id": e} for e in it.get("evidence") or []],
        })
    return out


def remeasure(results_dir: Path) -> dict[str, Any]:
    results = read_json(results_dir / "results.json")
    for m in results["missions"]:
        mdir = results_dir / m["dir"]
        m["measurements"] = measure(mdir)
        old = {q["slot_id"]: q for q in m.get("questions") or []}
        m["questions"] = [{**q, **({"rating": old[q["slot_id"]]["rating"]} if "rating" in old.get(q["slot_id"], {})
                                   else {})} for q in questions(mdir)]
    write_json(results_dir / "results.json", results)
    return results


if __name__ == "__main__":
    remeasure(Path(sys.argv[1]))
    print("rewrote", Path(sys.argv[1]) / "results.json")
