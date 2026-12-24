# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Deterministic mock LLM for tests, the pack test kit and offline demos.

It plays the three roles of the #106 template from what it finds in the request:

- planner: reads topics, then segments, then calls ``finish_plan`` citing segment IDs it was shown;
- writer: answers the ``SPEC:`` JSON block with one item per slot;
- critic: answers the ``ITEMS:`` JSON block, solving each item from its options.

It serves both tool paths: native tool calls when ``tools`` is sent, and a JSON decision in
``content`` when the tools are rendered into the prompt.

``behaviour`` (from the profile) switches in failure modes, e.g. ``{"planner": "garbage"}``, or a
slow model with ``{"delay_s": {"writer": 1.0}}``.
"""

from __future__ import annotations

import itertools
import json
import re
import threading
import time
from collections.abc import Iterator
from typing import Any

from ..config import LLMProfile
from ..errors import InfrastructureError
from . import ChatDelta, ChatRequest, ChatResult, LLMCapabilities, Unavailable

SEG = re.compile(r"\bs\d{4}\b")


class MockLLM:
    def __init__(self, profile: LLMProfile):
        self.profile = profile
        self.behaviour: dict[str, Any] = dict(profile.behaviour)
        self.calls: list[ChatRequest] = []
        self._ids = itertools.count(1)
        self._lock = threading.Lock()
        self._fail_once = set(self.behaviour.get("infra_once", []))
        self._generations: dict[str, int] = {}

    # --- protocol ----------------------------------------------------------------------------
    def capabilities(self) -> LLMCapabilities:
        native = True if self.profile.native_tools is None else self.profile.native_tools
        return LLMCapabilities(native, self.profile.structured_output, True, self.profile.max_context_tokens,
                               self.profile.max_concurrency, self.profile.model or "mock-llm")

    def health(self) -> str | None:
        why = self.behaviour.get("offline")       # a reason; with "offline_code", as SC's provider reports it
        code = self.behaviour.get("offline_code")
        return Unavailable(code, why) if why and code else why

    def stream(self, req: ChatRequest) -> Iterator[ChatDelta]:
        yield ChatDelta(self.chat(req).content)

    def chat(self, req: ChatRequest) -> ChatResult:
        role = req.caller.rsplit("/", 1)[-1] if req.caller else ""
        with self._lock:
            self.calls.append(req)
            if role in self._fail_once:
                self._fail_once.discard(role)
                raise InfrastructureError("mock: model server unavailable")
        delay = float((self.behaviour.get("delay_s") or {}).get(role, 0))
        if delay:                  # a slow model, e.g. {"delay_s": {"writer": 1.0}}
            time.sleep(delay)
        if role == "planner":
            name, args = self._plan(req)
            return self._decision(req, name, args)
        if role == "critic":
            return self._json(self._critic(req))
        return self._json(self._writer(req))

    # --- output helpers ----------------------------------------------------------------------
    def _decision(self, req: ChatRequest, name: str | None, args: dict[str, Any]) -> ChatResult:
        model = self.capabilities().model
        if name is None:
            return ChatResult(content="I think the homework should cover the lesson.", model=model,
                              usage={"prompt_tokens": 50, "completion_tokens": 10})
        if req.tools is not None:
            call = {"id": f"call_{next(self._ids)}", "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}
            return ChatResult(content="", tool_calls=[call], finish_reason="tool_calls", model=model,
                              usage={"prompt_tokens": 200, "completion_tokens": 40})
        return ChatResult(content=json.dumps({"tool": name, "arguments": args}, ensure_ascii=False), model=model,
                          usage={"prompt_tokens": 220, "completion_tokens": 40})

    def _json(self, value: Any) -> ChatResult:
        return ChatResult(content=json.dumps(value, ensure_ascii=False), model=self.capabilities().model,
                          usage={"prompt_tokens": 300, "completion_tokens": 120})

    # --- planner -----------------------------------------------------------------------------
    def _plan(self, req: ChatRequest) -> tuple[str | None, dict[str, Any]]:
        mode = self.behaviour.get("planner", "normal")
        text = "\n".join(_text(m) for m in req.messages)
        offered = _offered_tools(req)
        rounds = sum(1 for m in req.messages if m.get("role") == "tool") or text.count("TOOL RESULT")
        asked = "TEACHER ANSWER" in text or "Teacher answer" in text
        if mode == "garbage":
            return None, {}
        if mode == "abstain":
            return "abstain", {"reason_code": "no_content", "message": "The session has too little teaching content."}
        brief = next((_text(m) for m in req.messages if _text(m).startswith("BRIEF")), "")
        topic_ids = re.findall(r"^\s+(t\d+) \[", brief, re.MULTILINE)
        first_read = {"topic_ids": topic_ids} if topic_ids else {"from_s": 0, "to_s": 600}
        if mode == "loop":
            return "session_get_segments", first_read
        if mode == "reread" and "session_get_segments" in offered:   # like Qwen3.5-9B: reads until reading is taken away
            return "session_get_segments", first_read
        if mode == "by_topic" and rounds == 0:
            return "session_get_segments", {"topic_ids": ["t1", "t2"]}
        if mode == "ask" and not asked and "ask_teacher" in offered:
            return "ask_teacher", {"question": {"zh-CN": "作业更侧重哪个主题？", "en-US": "Which topic should the homework focus on?"},
                                   "options": ["topic 1", "topic 2"], "why": "two topics of equal length"}
        if rounds == 0 and "session_get_segments" in offered:
            return "session_get_segments", first_read
        seen = list(dict.fromkeys(SEG.findall(_tool_text(req))))
        if mode == "bank" and rounds == 1 and "item_search" in offered:
            return "item_search", {"k": 5}
        plan = self._make_plan(text, seen, mode)
        bank_ids = re.findall(r"\bmat_[0-9A-Z]+", _tool_text(req))
        if mode == "bank" and bank_ids:   # reuse the first bank item for q1
            plan["slots"][0].update(source="bank", bank_item_id=bank_ids[0], evidence=[bank_ids[0]])
        return "finish_plan", plan

    @staticmethod
    def _make_plan(text: str, seen: list[str], mode: str) -> dict[str, Any]:
        m = re.search(r'"question_count":\s*(\d+)', text)
        n = int(m.group(1)) if m else 4
        m = re.search(r'"question_types":\s*(\[[^\]]*\])', text)
        types = json.loads(m.group(1)) if m else ["single_choice"]
        evidence = seen or ["s0001"]
        slots = []
        for i in range(n):
            cited = [evidence[i * len(evidence) // n]]      # spread over what was read
            if mode == "invent":
                cited = ["s9999"]
            slots.append({
                "id": f"q{i + 1}", "type": types[i % len(types)], "knowledge_point": f"kp-{i + 1}",
                "difficulty": "basic" if i % 2 == 0 else "medium", "source": "generate", "bank_item_id": None,
                "evidence": cited, "intent": f"check point {i + 1} of the lesson",
            })
        return {"lesson_knowledge_points": [s["knowledge_point"] for s in slots], "slots": slots, "notes": "mock plan"}

    # --- writer ------------------------------------------------------------------------------
    def _writer(self, req: ChatRequest) -> dict[str, Any]:
        spec = _block(req, "SPEC:")
        slots = spec.get("slots", []) if isinstance(spec, dict) else []
        bad = self.behaviour.get("writer") == "bad_answer_first"
        same = self.behaviour.get("writer") == "same_question_first"   # every first version asks the same thing
        feedback = spec.get("feedback", {}) if isinstance(spec, dict) else {}
        items = []
        for slot in slots:
            sid, qtype = slot["id"], slot["type"]
            with self._lock:   # each write of a slot gives a new text, so revisions are visible
                gen = self._generations[sid] = self._generations.get(sid, 0) + 1
            options = ["A. 12", "B. 14", "C. 16", "D. 18"] if qtype in ("single_choice", "multiple_choice") else []
            answer = {"single_choice": "B", "multiple_choice": "B,C", "true_false": "true",
                      "fill_blank": "14", "short_answer": "Set up equations and solve."}.get(qtype, "B")
            if bad and gen == 1 and sid == "q1" and options:   # q1's first version only (writes run in any order)
                answer = "E"           # not among the options: validate flags it
            stem = f"[{sid} v{gen}] {slot.get('intent') or 'question'}" + (f" ({feedback[sid]})" if sid in feedback else "")
            if same and gen == 1:
                stem = f"[{sid} v1] A cage holds chickens and rabbits with 35 heads and 94 feet; how many rabbits are there?"
            items.append({
                "slot_id": sid, "type": qtype,
                "stem": stem,
                "options": options, "answer": answer, "explanation": "Follows from the worked example.",
                "knowledge_point": slot.get("knowledge_point", ""), "difficulty": slot.get("difficulty", "basic"),
            })
        return {"items": items}

    # --- critic ------------------------------------------------------------------------------
    def _critic(self, req: ChatRequest) -> dict[str, Any]:
        items = _block(req, "ITEMS:")
        items = items if isinstance(items, list) else []
        mode = self.behaviour.get("critic", "agree")
        with self._lock:
            first = not self.behaviour.get("_critic_done")
            self.behaviour["_critic_done"] = True
        out = []
        for it in items:
            guess = {"single_choice": "B", "multiple_choice": "B,C", "true_false": "true",
                     "fill_blank": "14"}.get(it.get("type", ""), "")
            if mode == "disagree_first" and first and it.get("slot_id") == "q1":
                guess = "A"
            out.append({"slot_id": it.get("slot_id"), "note": "",
                        **({"correct": True} if "reference_answer" in it else {"answer": guess})})
        return {"items": out}


def _text(m: dict[str, Any]) -> str:
    c = m.get("content")
    return c if isinstance(c, str) else json.dumps(c, ensure_ascii=False) if c is not None else ""


def _tool_text(req: ChatRequest) -> str:
    parts = [_text(m) for m in req.messages if m.get("role") == "tool"]
    if not parts:  # JSON protocol: results come back as user messages, or flattened into one message
        parts = [t[t.index("TOOL RESULT"):] for t in (_text(m) for m in req.messages) if "TOOL RESULT" in t]
    return "\n".join(parts)


def _offered_tools(req: ChatRequest) -> set[str]:
    if req.tools is not None:
        return {t["function"]["name"] for t in req.tools}
    text = _text(req.messages[0]) if req.messages else ""
    return set(re.findall(r"^- name: ([a-z_]+)", text, re.MULTILINE))


def _block(req: ChatRequest, marker: str) -> Any:
    for m in reversed(req.messages):
        text = _text(m)
        idx = text.find(marker)
        if idx >= 0:
            raw = text[idx + len(marker):].strip()
            try:
                return json.JSONDecoder().raw_decode(raw)[0]
            except json.JSONDecodeError:
                return {}
    return {}
