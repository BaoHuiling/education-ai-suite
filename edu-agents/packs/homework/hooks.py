# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""#106 homework / quiz hooks (runtime §10). Imports only the public pack API."""

from __future__ import annotations

import collections
import copy
import hashlib
import json
import math
import re
import unicodedata
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from edu_agents.pack_api import (
    ArtifactDraft,
    Candidate,
    ChatRequest,
    Critique,
    Ctx,
    DefaultHooks,
    EvidenceRef,
    InvalidEdit,
    MissionRequest,
    Need,
    Start,
    WorkItem,
    WorkRequest,
    WorkResult,
    parse_json,
    question_numbers,
    say,
)

SESSION = "sc.session"
OBJECTIVE = ("single_choice", "multiple_choice", "true_false", "fill_blank")
BATCH = 2                       # slots per write call (runtime §10.2; tuned in M2)
PLAN_TOKENS_PER_SLOT = 200      # captured plans: ~60 tokens per slot + ~8 per cited id, up to 16 ids
PER_TOPIC = 3                   # the fixed-step plan moves on to another topic after this many points in one
SAME_PASSAGE = 0.5              # cited passages this similar are the same content said twice (live calibration)
SAME_STEM = 0.6                 # question stems this similar are the same question (live calibration)
MIN_SHINGLES = 8                # shorter texts give noisy scores and are not compared
KP_WIDTH = 60                   # a knowledge point is a short phrase: 30 Chinese characters or 60 Latin ones
SUMMARY_CHARS = 1900            # the class summary in the brief, as session_get_summary returns it
BRIEF_CHARS = 6000              # the runtime keeps this much of the brief; the summary gets what the rest leaves
WINDOW_CHARS = 300              # speech after a cited line the writer and critic also see: planners cite where a point starts
EDITABLE = ("type", "stem", "options", "answer", "explanation", "knowledge_point", "difficulty")


class EditedItem(BaseModel):
    """One question as the teacher may change it. Evidence and bank links are kept from the draft."""

    model_config = ConfigDict(extra="ignore")
    slot_id: str
    type: Literal["single_choice", "multiple_choice", "true_false", "fill_blank", "short_answer"]
    stem: str = Field(min_length=1, max_length=4000)
    options: list[str] = Field(default_factory=list, max_length=10)
    answer: str = Field(max_length=4000)
    explanation: str = Field(default="", max_length=4000)
    knowledge_point: str = ""
    difficulty: str = "basic"


MSG = {
    "no_transcript": {"zh-CN": "这节课没有可用的转写内容，无法出题。", "en-US": "The session has no usable transcript."},
    "grade": {"zh-CN": "请填写年级（1-12）", "en-US": "Enter the grade (1-12)"},
    "unsure": {"zh-CN": "第 {n} 题：AI 生成的答案可能不准确，请核对。",
               "en-US": "Question {n}: the AI-generated answer may be inaccurate; please check it."},
}


def _msg(name: str, locale: str) -> str:
    return MSG[name].get(locale) or MSG[name]["en-US"]


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def _fmt(s: float) -> str:
    s = int(s)
    return f"{s // 60:02d}:{s % 60:02d}"


def _shingles(text: str, n: int = 3) -> set[str]:
    """Word n-grams; each CJK character counts as a word, so zh-CN and en-US text compare alike."""
    words = re.findall(r"[\u3400-\u9fff]|[^\W_]+", text.lower())
    return {" ".join(words[i:i + n]) for i in range(len(words) - n + 1)}


def _overlap(a: set[str], b: set[str]) -> float:
    """Share of the smaller set found in the other; robust to the two texts being cut differently."""
    return len(a & b) / min(len(a), len(b)) if a and b else 0.0


class HomeworkHooks(DefaultHooks):
    # --- prepare -------------------------------------------------------------------------------
    def _session(self, ctx: Ctx) -> Any:
        found = ctx.materials(SESSION)
        return found[0] if found else None

    def _segments(self, ctx: Ctx) -> list[dict[str, Any]]:
        m = self._session(ctx)
        return ctx.read_derived(m.ref(), "segments") if m and "segments" in m.derived else []

    def _topics(self, ctx: Ctx) -> list[dict[str, Any]]:
        m = self._session(ctx)
        return (ctx.read_derived(m.ref(), "topics") if m and "topics" in m.derived else None) or []

    def _evidence(self, ids: list[str], ctx: Ctx) -> list[dict[str, Any]]:
        """The cited segments in class order, each with what was said after it up to WINDOW_CHARS,
        the next cited segment or the start of another topic."""
        segs = self._segments(ctx)
        of = {sid: t["topic_id"] for t in self._topics(ctx) for sid in t.get("seg_ids", [])}
        cited = set(ids)
        out = []
        for i, s in enumerate(segs):
            if s["seg_id"] not in cited:
                continue
            parts, added, end = [s["text"]], 0, s["end_s"]
            for nxt in segs[i + 1:]:
                topic = of.get(nxt["seg_id"])
                if added >= WINDOW_CHARS or nxt["seg_id"] in cited or (topic and topic != of.get(s["seg_id"])):
                    break
                parts.append(nxt["text"])
                added += len(nxt["text"])
                end = nxt["end_s"]
            out.append({**s, "text": " ".join(parts), "end_s": end})
        return out

    def _summary(self, ctx: Ctx, room: int = SUMMARY_CHARS) -> str:
        m = self._session(ctx)
        if m is None or m.file("summary") is None or room <= 0:
            return ""
        text = ctx.read_file(m.ref(), "summary").decode("utf-8", "replace").strip()
        return text if len(text) <= room else text[:room] + "…"

    def _grade(self, ctx: Ctx) -> int | None:
        m = self._session(ctx)
        return ctx.params.get("grade") or ctx.answers.get("grade") or (m.fields.get("grade") if m else None)

    def intake(self, req: MissionRequest, ctx: Ctx) -> Start:
        m = self._session(ctx)
        return Start(work={"session": m.id if m else None}, goal=(req.goal or "").strip() or None)

    def ensure(self, ctx: Ctx) -> list[Need]:
        if not self._segments(ctx):
            return [Need(id="transcript", prompt=MSG["no_transcript"], fixable=False)]
        if self._grade(ctx) is None:
            return [Need(id="grade", prompt=MSG["grade"], payload_schema={"type": "integer", "minimum": 1, "maximum": 12})]
        return []

    def brief(self, ctx: Ctx) -> str:
        m = self._session(ctx)
        topics = self._topics(ctx)
        head = [f"session: {m.title}", f"duration: {_fmt(m.fields.get('duration_s', 0))}",
                f"spoken language: {m.fields.get('language', 'unknown')}", f"grade: {self._grade(ctx)}"]
        if ctx.params.get("subject"):
            head.append(f"subject: {ctx.params['subject']}")
        params = {k: ctx.params[k] for k in ("question_count", "question_types", "difficulty") if k in ctx.params}
        head.append(f"params: {json.dumps(params, ensure_ascii=False)}")
        head.append(f"teacher goal: {ctx.goal or '-'}")
        if ctx.materials("core.item"):
            head.append('an item bank is attached: item_search finds approved questions; to reuse one, set "source": '
                        '"bank" and its "bank_item_id"')
        tail = (["topics (where each part of the class is; use them to find where a knowledge point was taught):"]
                + [f"  {t['topic_id']} [{_fmt(t['start_s'])}-{_fmt(t['end_s'])}] {t['title']}" for t in topics]
                if topics else ["topics: (none; search the transcript)"])
        title = "class summary (what the class taught; list the knowledge points from it):"
        rest = len("\n".join(head + tail)) + len(title) + 4
        summary = self._summary(ctx, min(SUMMARY_CHARS, BRIEF_CHARS - rest))
        return "\n".join(head + ([title, summary] if summary else []) + tail)

    def planner_max_tokens(self, ctx: Ctx) -> int:
        """Room for the largest valid plan and no more, so a runaway reply stops early."""
        return 100 + PLAN_TOKENS_PER_SLOT * int(ctx.params.get("question_count", 4))

    # --- plan ----------------------------------------------------------------------------------
    def scripted_plan(self, ctx: Ctx) -> dict[str, Any]:
        """Spread the questions over the knowledge points of the class summary (its keywords and key difficulty
        points), citing where the transcript mentions them; without those, over the topics, longest first."""
        n = int(ctx.params.get("question_count", 4))
        types = list(ctx.params.get("question_types") or ["single_choice"])
        levels = list(ctx.params.get("difficulty") or ["basic"])
        topics = sorted(self._topics(ctx), key=lambda t: t["end_s"] - t["start_s"], reverse=True)
        segs = self._segments(ctx)
        texts = {s["seg_id"]: s["text"] for s in segs}
        groups = self._point_groups(ctx, segs) or [(t["seg_ids"][:6], t["title"]) for t in topics if t.get("seg_ids")]
        if not groups:
            step = max(1, len(segs) // max(1, n))
            runs = [[s["seg_id"] for s in segs[i:i + 6]] for i in range(0, len(segs), step)][:n] or [[segs[0]["seg_id"]]]
            groups = [(ids, texts.get(ids[0], "")) for ids in runs]
        kept: list[tuple[tuple[list[str], str], set[str]]] = []
        for g in groups:   # skip a topic whose opening repeats one already chosen (a passage read twice)
            text = _shingles(" ".join(texts.get(i, "") for i in g[0][:3]))
            if not any(_same(text, other, SAME_PASSAGE) for _, other in kept):
                kept.append((g, text))
        groups = [g for g, _ in kept]
        slots = []
        for i in range(n):
            ids, title = groups[i % len(groups)]
            k = i % len(groups) + i // len(groups)      # a point asked again gets the next type
            seen = ctx.call_tool("session_get_segments", {"seg_ids": ids}).data.get("seg_ids") or ids
            slots.append({"id": f"q{i + 1}", "type": types[k % len(types)], "knowledge_point": _clip_point(title) or "-",
                          "difficulty": levels[k % len(levels)], "source": "generate", "bank_item_id": None,
                          "evidence": seen[:3], "intent": ""})
        points = list(dict.fromkeys(s["knowledge_point"] for s in slots))
        return {"lesson_knowledge_points": points, "slots": slots, "notes": "fixed-step plan"}

    def planner_schema(self, schema: dict[str, Any], ctx: Ctx) -> dict[str, Any]:
        """Without an item bank, a slot's source can only be "generate"."""
        if not ctx.materials("core.item"):
            slot = schema["properties"]["slots"]["items"]["properties"]
            slot["source"] = {"enum": ["generate"]}
            slot.pop("bank_item_id", None)
        return schema

    def normalize_plan(self, plan: dict[str, Any], ctx: Ctx) -> tuple[dict[str, Any], list[str]]:
        """Fix the planner's mechanical slips before the plan is checked: citations written as ranges or with
        their text, item-bank slots without a bank, and a slot count other than the question count."""
        slots = [s for s in plan.get("slots") or [] if isinstance(s, dict)]
        if not slots:
            return plan, []
        notes: list[str] = []
        order = [s["seg_id"] for s in self._segments(ctx)]
        pos = {sid: i for i, sid in enumerate(order)}
        pool = {r.locator.key() for r in ctx.evidence_pool}
        has_bank = bool(ctx.materials("core.item"))
        for s in slots:
            if s.get("source") == "bank" and not has_bank:
                s["source"], s["bank_item_id"] = "generate", None
                notes.append(say("tidy.no_bank", f"{s.get('id')}: no item bank is attached, made a new question",
                                 question=_qn(s.get("id"))))
            if s.get("source") != "bank" and isinstance(s.get("evidence"), list):
                cleaned = _clean_citations(s["evidence"], pos, order, pool)
                if cleaned != s["evidence"]:
                    s["evidence"] = cleaned
                    notes.append(say("tidy.citations", f"{s.get('id')}: citations reduced to segment IDs",
                                     question=_qn(s.get("id"))))
        n = int(ctx.params.get("question_count", 4))
        if len(slots) > n:
            notes.append(say("tidy.trimmed", f"{len(slots)} slots for {n} questions: kept the first {n}",
                             got=len(slots), expected=n))
            slots = slots[:n]
        elif len(slots) < n:
            got = len(slots)
            fresh = self._fill_points(slots, n, plan.get("lesson_knowledge_points"), pool, ctx)
            if fresh:
                notes.append(say("tidy.filled_points", f"{got} slots for {n} questions: added {fresh} on knowledge "
                                 "points of the list no slot tested", got=got, expected=n, n=fresh))
            if len(slots) < n:
                more = n - len(slots)
                self._fill(slots, n, ctx)
                notes.append(say("tidy.filled", f"{got} slots for {n} questions: added {more} on the same knowledge "
                                 "points with other question types", got=got, expected=n, n=more))
        for i, s in enumerate(slots, 1):
            s["id"] = f"q{i}"
        points = plan.get("lesson_knowledge_points")
        tested = list(dict.fromkeys(s["knowledge_point"] for s in slots if s.get("knowledge_point")))
        if not isinstance(points, list) or not points:
            plan["lesson_knowledge_points"] = tested
            notes.append(say("tidy.points", "the list of knowledge points was missing: taken from the slots"))
        elif missing := [p for p in tested if p not in points]:
            plan["lesson_knowledge_points"] = [*points, *missing]
            notes.append(say("tidy.points_added", f"{len(missing)} knowledge points the slots test were not in the "
                             "list: added", n=len(missing)))
        plan["slots"] = slots
        return plan, notes

    def _fill_points(self, slots: list[dict[str, Any]], n: int, points: Any, pool: set[str], ctx: Ctx) -> int:
        """Add slots up to ``n`` on listed knowledge points no slot tests, each citing where the segments the
        planner read mention it; returns how many were added."""
        tested = {s.get("knowledge_point") for s in slots}
        unused = [p for p in dict.fromkeys(points if isinstance(points, list) else [])
                  if isinstance(p, str) and p.strip() and p not in tested]
        types = _allowed_types(slots, ctx)
        levels = list(ctx.params.get("difficulty") or []) or list(dict.fromkeys(s.get("difficulty") for s in slots))
        read = [s for s in self._segments(ctx) if s["seg_id"] in pool]
        added = 0
        for point in unused:
            if len(slots) >= n:
                break
            hits = _read_hits(point, read)
            if not hits:
                continue
            k = len(slots)
            slots.append({"id": f"q{k + 1}", "type": types[k % len(types)], "knowledge_point": point,
                          "difficulty": levels[k % len(levels)], "source": "generate", "bank_item_id": None,
                          "evidence": hits[:3], "intent": ""})
            added += 1
        return added

    def _fill(self, slots: list[dict[str, Any]], n: int, ctx: Ctx) -> None:
        """Add slots up to ``n``, each on the knowledge point tested least so far (with that slot's citations), with
        a question type (and, where the teacher allowed more than one, a difficulty) that point does not have yet."""
        types = _allowed_types(slots, ctx)
        levels = list(ctx.params.get("difficulty") or []) or list(dict.fromkeys(s.get("difficulty") for s in slots))
        base = [s for s in slots if s.get("source") != "bank"] or list(slots)
        while len(slots) < n:
            count = collections.Counter(s.get("knowledge_point") for s in slots if s.get("source") != "bank")
            src = min(base, key=lambda s: count[s.get("knowledge_point")])
            kp = src.get("knowledge_point")
            have = {s.get("type") for s in slots if s.get("knowledge_point") == kp}
            qtype = next((t for t in types if t not in have), types[len(slots) % len(types)])
            level = next((lv for lv in levels if lv != src.get("difficulty")), src.get("difficulty"))
            slots.append({**copy.deepcopy(src), "type": qtype, "difficulty": level, "source": "generate",
                          "bank_item_id": None, "intent": ""})

    def _point_groups(self, ctx: Ctx, segs: list[dict[str, Any]]) -> list[tuple[list[str], str]]:
        """(cited segment IDs, knowledge point) for each summary keyword or difficulty point the transcript mentions,
        preferring a topic that has fewer than PER_TOPIC points already."""
        of = {sid: t["topic_id"] for t in self._topics(ctx) for sid in t.get("seg_ids", [])}
        used: dict[str, int] = {}
        groups = []
        for point in _summary_points(self._summary(ctx, 100_000)):
            # a segment of its own first; a window of three only when none does (short transcript lines)
            hits = [i for i, s in enumerate(segs) if _mentions(s["text"], point)] or [
                i for i in range(len(segs)) if _mentions(" ".join(s["text"] for s in segs[i:i + 3]), point)]
            if not hits:
                continue
            by_topic: dict[str, list[int]] = {}
            for i in hits:
                by_topic.setdefault(of.get(segs[i]["seg_id"], ""), []).append(i)
            topic = min(by_topic, key=lambda t: (used.get(t, 0) >= PER_TOPIC, -len(by_topic[t]), by_topic[t][0]))
            used[topic] = used.get(topic, 0) + 1
            first = by_topic[topic][0]
            ids = [s["seg_id"] for s in segs[first:first + 3] if of.get(s["seg_id"], "") == topic]
            groups.append((ids, _clip_point(point)))
        return groups

    def accept(self, plan: dict[str, Any], ctx: Ctx) -> list[str]:
        slots = plan.get("slots", [])
        n = int(ctx.params.get("question_count", 4))
        types = set(ctx.params.get("question_types") or [])
        levels = set(ctx.params.get("difficulty") or [])
        problems = []
        if len(slots) != n:
            problems.append(say("plan.slot_count", f"expected {n} slots, got {len(slots)}", expected=n, got=len(slots)))
        for i, point in enumerate(plan.get("lesson_knowledge_points") or [], 1):
            if _point_width(str(point)) > KP_WIDTH:
                problems.append(say("plan.lesson_point_long", f"lesson_knowledge_points {i}: a knowledge point is a "
                                    "short phrase, at most 30 Chinese or 60 Latin characters", index=i))
        for s in slots:
            if _point_width(str(s.get("knowledge_point") or "")) > KP_WIDTH:
                problems.append(say("plan.point_long", f"{s['id']}: the knowledge point is a short phrase, at most 30 "
                                    "Chinese or 60 Latin characters", question=_qn(s["id"])))
        ids = [s["id"] for s in slots]
        if len(ids) != len(set(ids)):
            problems.append(say("plan.duplicate_ids", "slot ids must be unique"))
        for s in slots:
            if types and s["type"] not in types:
                problems.append(say("plan.type_not_selected", f"{s['id']}: type {s['type']} was not selected by the teacher",
                                    question=_qn(s["id"]), type=s["type"]))
            if levels and s["difficulty"] not in levels:
                problems.append(say("plan.difficulty_out", f"{s['id']}: difficulty {s['difficulty']} is outside the requested range",
                                    question=_qn(s["id"]), difficulty=s["difficulty"]))
            if s["source"] == "bank":
                bank = {m.id: m for m in ctx.materials("core.item")}
                item = bank.get(s.get("bank_item_id") or "")
                if not bank:
                    problems.append(say("plan.no_bank", f'{s["id"]}: no item bank is attached; use "source": "generate"',
                                        question=_qn(s["id"])))
                elif item is None or item.fields.get("status", "approved") != "approved":
                    problems.append(say("plan.bank_item", f"{s['id']}: bank item {s.get('bank_item_id')} is not an approved item "
                                        "in the bank", question=_qn(s["id"])))
        problems += self._spread(plan, ctx)
        problems += self._repeats(slots, ctx)
        return problems

    def _spread(self, plan: dict[str, Any], ctx: Ctx) -> list[str]:
        """Generated questions test different knowledge points while there are enough at hand (tested by a slot,
        or listed and mentioned in what the planner read); otherwise each point gets at most its even share, and a
        point tested twice changes type while the teacher allowed another. normalize_plan fills by the same rule."""
        gen = [s for s in plan.get("slots", []) if s.get("source") != "bank" and s.get("knowledge_point")]
        if not gen:
            return []
        pool = {r.locator.key() for r in ctx.evidence_pool}
        read = [s for s in self._segments(ctx) if s["seg_id"] in pool]
        listed = [p for p in plan.get("lesson_knowledge_points") or [] if isinstance(p, str) and p.strip()]
        by_point: dict[str, list[dict[str, Any]]] = {}
        for s in gen:
            by_point.setdefault(s["knowledge_point"], []).append(s)
        at_hand = set(by_point) | {p for p in listed if _read_hits(p, read)}
        cap = math.ceil(len(gen) / len(at_hand))
        types = _allowed_types(gen, ctx)
        problems = []
        for same in by_point.values():
            ids = [s["id"] for s in same]
            if len(same) > cap:
                problems.append(say("plan.point_repeated", f"{', '.join(ids)} test the same knowledge point; with "
                                    f"{len(at_hand)} points at hand, at most {cap} questions may test one. Test other "
                                    "points of the list.", questions=question_numbers(ids), n=len(at_hand), cap=cap))
            elif len({s["type"] for s in same}) < min(len(same), len(types)):
                problems.append(say("plan.same_point", f"{', '.join(ids)} test the same knowledge point with the same "
                                    "type; use another type", questions=question_numbers(ids)))
        return problems

    def _repeats(self, slots: list[dict[str, Any]], ctx: Ctx) -> list[str]:
        """Two slots that cite different places with the same text (a passage read or quoted twice)
        would get the same question. Several slots on the very same segments are allowed."""
        segs = {s["seg_id"]: s for s in self._segments(ctx)}
        gen = [(s, [str(e) for e in s.get("evidence", []) if str(e) in segs]) for s in slots if s.get("source") != "bank"]
        text = {s["id"]: _shingles(" ".join(segs[e]["text"] for e in ids)) for s, ids in gen}
        problems = []
        for k, (a, ea) in enumerate(gen):
            for b, eb in gen[k + 1:]:
                if ea and eb and not set(ea) & set(eb) and _same(text[a["id"]], text[b["id"]], SAME_PASSAGE):
                    problems.append(say("plan.same_passage", f"{a['id']} ({_fmt(segs[ea[0]]['start_s'])}) and {b['id']} "
                                        f"({_fmt(segs[eb[0]]['start_s'])}) cite the same content said twice in the "
                                        "class, so they would get the same question. Pick different content for one.",
                                        questions=question_numbers([a["id"], b["id"]])))
        return problems

    def describe_plan(self, plan: dict[str, Any], ctx: Ctx) -> list[str]:
        """``q1: single_choice, basic, t6 34:19`` per slot: where in the class each question comes from."""
        m = self._session(ctx)
        topics = ctx.read_derived(m.ref(), "topics") if m and "topics" in m.derived else []
        of = {sid: t["topic_id"] for t in topics for sid in t.get("seg_ids", [])}
        start = {s["seg_id"]: s["start_s"] for s in self._segments(ctx)}
        lines = []
        for s in plan.get("slots", []):
            ev = [str(e) for e in s.get("evidence", [])]
            values = {"question": _qn(s.get("id")), "type": s.get("type"), "difficulty": s.get("difficulty")}
            if s.get("source") == "bank":
                where, code = "from the item bank", "plan.slot_bank"
            elif ev and ev[0] in start:
                topic = of.get(ev[0], "")
                where, code = " ".join(x for x in (topic, _fmt(start[ev[0]])) if x), "plan.slot" if topic else "plan.slot_time"
                values.update(topic=_qn(topic) if topic else "", time=_fmt(start[ev[0]]))
            else:
                where, code = f"{len(ev)} citations", "plan.slot_cited"
                values["n"] = len(ev)
            lines.append(say(code, f"{s.get('id')}: {s.get('type')}, {s.get('difficulty')}, {where}", **values))
        return lines

    def cited(self, plan: dict[str, Any]) -> list[str]:
        out = []
        for s in plan.get("slots", []):
            out += [str(e) for e in s.get("evidence", [])]
            if s.get("source") == "bank" and s.get("bank_item_id"):
                out.append(str(s["bank_item_id"]))
        return out

    def estimate_write_calls(self, plan: dict[str, Any] | None, ctx: Ctx) -> int:
        n = len(plan.get("slots", [])) if plan else int(ctx.params.get("question_count", 4))
        return math.ceil(n / BATCH)

    # --- write ---------------------------------------------------------------------------------
    def work_items(self, plan: dict[str, Any], req: WorkRequest, ctx: Ctx) -> list[WorkItem]:
        slots = [s for s in plan.get("slots", []) if not req.targets or s["id"] in req.targets]
        bank = [s for s in slots if s["source"] == "bank"]
        gen = [s for s in slots if s["source"] != "bank"]
        previous = {i["slot_id"]: i for i in ((ctx.state.get("candidate") or {}).get("content") or {}).get("items", [])}
        items = [WorkItem(id=f"bank-{s['id']}", targets=[s["id"]], payload={"bank": s}) for s in bank]
        for k in range(0, len(gen), BATCH):
            group = gen[k:k + BATCH]
            ids = [s["id"] for s in group]
            items.append(WorkItem(id=f"w{k // BATCH + 1}-{'-'.join(ids)}", targets=ids, payload={
                "slots": group, "feedback": {i: req.feedback[i] for i in ids if i in req.feedback},
                "previous": [previous[i] for i in ids if i in previous and req.reason != "teacher_regenerate"],
                "reason": req.reason}))
        return items

    def write(self, item: WorkItem, ctx: Ctx) -> WorkResult:
        if "bank" in item.payload:
            slot = item.payload["bank"]
            bank = {m.id: m for m in ctx.materials("core.item")}
            f = bank[slot["bank_item_id"]].fields
            out = {"slot_id": slot["id"], "type": f["type"], "stem": f["stem"], "options": f.get("options", []),
                   "answer": f["answer"], "explanation": f.get("explanation", ""),
                   "knowledge_point": ", ".join(f.get("knowledge_points", [])), "difficulty": f.get("difficulty", "basic"),
                   "evidence": slot["evidence"], "bank_item_id": slot["bank_item_id"]}
            return WorkResult(item_id=item.id, outputs={slot["id"]: out})
        slots = item.payload["slots"]
        texts: dict[str, dict[str, Any]] = {}
        for slot in slots:     # each slot's windows stop at its own next citation; two slots may share a line
            for seg in self._evidence(slot.get("evidence", []), ctx):
                if len(seg["text"]) > len(texts.get(seg["seg_id"], {}).get("text", "")):
                    texts[seg["seg_id"]] = seg
        evidence = [{"seg_id": s["seg_id"], "text": s["text"][:600], "start_s": s["start_s"]}
                    for s in sorted(texts.values(), key=lambda s: s["start_s"])]
        tool = "item_revise" if item.payload.get("feedback") else "item_generate"
        res = ctx.call_tool(tool, {"slots": slots, "evidence": evidence, "feedback": item.payload.get("feedback", {}),
                                   "previous": item.payload.get("previous", [])})
        if not res.ok:
            code = res.error.code if res.error else "failed"
            return WorkResult(item_id=item.id, problems={s["id"]: [say("write.failed", f"writer failed ({code})")]
                                                         for s in slots})
        outputs = {}
        for it in res.data.get("items", []):
            slot = next(s for s in slots if s["id"] == it["slot_id"])
            it["knowledge_point"] = it.get("knowledge_point") or slot.get("knowledge_point", "")
            outputs[it["slot_id"]] = it
        problems = {sid: [say("write.missing", "the writer returned no item")] for sid in res.data.get("missing", [])}
        return WorkResult(item_id=item.id, outputs=outputs, problems=problems)

    def merge(self, results: dict[str, dict[str, Any]], ctx: Ctx) -> Candidate:
        plan = ctx.plan or {"slots": []}
        order = [s["id"] for s in plan["slots"]]
        items = [results[sid] for sid in order if sid in results]
        slots = {s["id"]: s for s in plan["slots"]}
        for it in items:    # the class text the writer saw, kept so the teacher can check the source without the recording
            if not it.get("bank_item_id"):
                ids = slots.get(it["slot_id"], {}).get("evidence") or it.get("evidence", [])
                it["excerpts"] = [{"seg_id": e["seg_id"], "start_s": e["start_s"], "end_s": e["end_s"],
                                   "text": e["text"][:600]} for e in self._evidence(ids, ctx)]
        cited = {e for it in items for e in it.get("evidence", [])}
        evidence = [r for r in ctx.evidence_pool if r.locator.kind == "segment" and r.locator.key() in cited]
        return Candidate(content={"plan": plan, "items": items}, targets=order,
                         evidence=[EvidenceRef.model_validate(r.model_dump()) for r in evidence])

    # --- check ---------------------------------------------------------------------------------
    def validate(self, cand: Candidate, ctx: Ctx) -> Critique:
        res = ctx.call_tool("assessment_validate", {
            "items": cand.content.get("items", []), "plan": cand.content.get("plan", {}),
            "question_types": ctx.params.get("question_types", [])})
        repeats = Critique(items=_repeated_questions(cand.content.get("items", [])))
        if not res.ok:
            return Critique(warnings=["structural check could not run"]).merged(repeats)
        return Critique(items=res.data.get("items", {}), general=res.data.get("general", [])).merged(repeats)

    def critique(self, cand: Candidate, ctx: Ctx) -> Critique:
        """Blind solve: the critic answers objective questions without the key and code compares
        (runtime §10.3); it judges a short answer's reference answer.

        Only a wrong key on an objective question is rewritten; a short answer judged wrong goes to the
        teacher. Each question is checked once, so a rewrite is the only thing checked again, and one that
        comes back unchanged goes to the teacher."""
        items = cand.content.get("items", [])
        cited = {s["id"]: s.get("evidence", []) for s in (cand.content.get("plan") or {}).get("slots", [])}
        blind = {i["slot_id"]: {"slot_id": i["slot_id"], "type": i["type"], "stem": i["stem"],
                                **({"options": i.get("options", [])} if i["type"] in OBJECTIVE
                                   else {"reference_answer": i["answer"]}),
                                "evidence": [s["text"][:600] for s in
                                             self._evidence(cited.get(i["slot_id"]) or i.get("evidence", []), ctx)]}
                 for i in items}
        key = {sid: "critic:" + _digest({k: v for k, v in b.items() if k != "slot_id"}) for sid, b in blind.items()}
        solved = {sid: ctx.scratch.get(k) for sid, k in key.items()}
        # a replayed pass finds its own solves stored; only those of an earlier pass are "solved before"
        this_pass = "{rewrites}.{replans}.{teacher_rounds}".format(**ctx.state["counters"])
        ask = [b for sid, b in blind.items() if solved[sid] is None]
        if ask:
            res = ctx.chat("critic", ChatRequest(messages=[
                {"role": "system", "content": ctx.prompt("critic")},
                {"role": "user", "content": "ITEMS: " + json.dumps(ask, ensure_ascii=False)},
            ], max_tokens=1200))
            try:
                answers = {a["slot_id"]: a for a in parse_json(res.content)["items"]}
            except (ValueError, KeyError, TypeError):
                return Critique(warnings=[say("critic.unreadable",
                                              "the critic reply could not be read; answers were not double-checked")])
            for b in ask:
                a = answers.get(b["slot_id"])
                if isinstance(a, dict):
                    solved[b["slot_id"]] = {"answer": str(a.get("answer", "")), "correct": a.get("correct"),
                                            "note": str(a.get("note") or ""), "pass": this_pass}
                    ctx.scratch.put(key[b["slot_id"]], "critic", solved[b["slot_id"]])
        problems: dict[str, list[str]] = {}
        unsure: list[str] = []
        for n, it in enumerate(items, 1):
            s = solved.get(it["slot_id"])
            if s is None:
                continue
            if it["type"] in OBJECTIVE:
                if _same_answer(it["type"], s["answer"], it["answer"]):
                    continue
                if s["pass"] == this_pass:
                    problems[it["slot_id"]] = [say("critic.mismatch_note" if s["note"] else "critic.mismatch", f"a blind solve gave {s['answer']!r}, but the key is "
                                                   f"{it['answer']!r}" + (f" ({s['note']})" if s["note"] else ""),
                                                   solved=s["answer"], key=it["answer"], note=s["note"])]
                    continue
            elif s.get("correct") is not False:
                continue
            unsure.append(say("critic.unsure", _msg("unsure", ctx.locale).format(n=n), question=n))
        return Critique(items=problems, warnings=unsure)

    def edited(self, content: dict[str, Any], previous: Candidate, ctx: Ctx) -> Candidate:
        """The teacher's own edit. Items may be changed, reordered or removed, not added; the
        citations stay those of the draft. Changed items are marked ``teacher_edited``."""
        items = content.get("items")
        if not isinstance(items, list) or not items:
            raise InvalidEdit([say("edit.empty", "the draft needs at least one question")])
        before = {i["slot_id"]: i for i in previous.content.get("items", [])}
        problems: list[str] = []
        out: list[dict[str, Any]] = []
        for n, raw in enumerate(items, 1):
            try:
                item = EditedItem.model_validate(raw).model_dump()
            except ValidationError as exc:
                err = exc.errors()[0]
                field = ".".join(map(str, err["loc"]))
                problems.append(say("edit.field", f"question {n}: {field}: {err['msg']}", question=n, field=field))
                continue
            old = before.get(item["slot_id"])
            if old is None or any(o["slot_id"] == item["slot_id"] for o in out):
                problems.append(say("edit.slot", f"question {n}: unknown or repeated slot {item['slot_id']}", question=n))
                continue
            changed = any(item[k] != old.get(k, "" if k != "options" else []) for k in EDITABLE)
            item["evidence"] = old.get("evidence", [])
            if old.get("excerpts"):
                item["excerpts"] = old["excerpts"]
            if old.get("bank_item_id"):
                item["bank_item_id"] = old["bank_item_id"]
            if changed or old.get("teacher_edited"):
                item["teacher_edited"] = True
            out.append(item)
        if problems:
            raise InvalidEdit(problems)
        cited = {e for it in out for e in it["evidence"]}
        return Candidate(content={"plan": previous.content.get("plan", {}), "items": out},
                         targets=[i["slot_id"] for i in out],
                         evidence=[e for e in previous.evidence if e.locator.key() in cited])

    # --- output --------------------------------------------------------------------------------
    def artifact(self, cand: Candidate, ctx: Ctx) -> ArtifactDraft:
        m = self._session(ctx)
        fields: dict[str, Any] = {"locale": ctx.locale, "item_count": len(cand.content.get("items", [])),
                                  "question_types": sorted({i["type"] for i in cand.content.get("items", [])}),
                                  "warnings": list(ctx.state.get("warnings") or [])[:20]}
        if m is not None:
            fields["session_material_id"] = m.id
        if self._grade(ctx):
            fields["grade"] = int(self._grade(ctx))
        if ctx.params.get("subject"):
            fields["subject"] = ctx.params["subject"]
        title = f"{ctx.agent_title()} · {m.title if m else ''}".strip(" ·")
        return ArtifactDraft(type="core.assessment", title=title, fields=fields, content=cand.content,
                             evidence=cand.evidence)


# The sections of Smart Classroom's summary (prompts/summarizer) that list the subject knowledge taught
_POINT_SECTIONS = ("keywords", "key difficulty points", "关键词", "重难点")


def _summary_points(summary: str) -> list[str]:
    """The bullets under the summary's keyword and key-difficulty headings, in order, without repeats."""
    points, take = [], False
    for line in summary.splitlines():
        head = re.match(r"\s*#+\s*(.+?)\s*$", line)
        if head:
            take = head.group(1).strip().lower() in _POINT_SECTIONS
            continue
        item = re.match(r"\s*[-*•]\s*(.+?)\s*$", line)
        if take and item:
            points.append(item.group(1).strip("*`\"' "))
    return list(dict.fromkeys(p for p in points if p))


def _allowed_types(slots: list[dict[str, Any]], ctx: Ctx) -> list[str]:
    return list(ctx.params.get("question_types") or []) or list(dict.fromkeys(s.get("type") for s in slots))


def _read_hits(point: str, read: list[dict[str, Any]]) -> list[str]:
    """Segments the planner read that mention ``point``."""
    return [s["seg_id"] for s in read if _mentions(s["text"], point)]


def _point_width(text: str) -> int:
    """Display width: a Chinese (wide) character counts two, so 30 of them and 60 Latin letters both fit KP_WIDTH."""
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def _clip_point(text: str) -> str:
    out, width = "", 0
    for c in text:
        width += _point_width(c)
        if width > KP_WIDTH:
            break
        out += c
    return out


def _mentions(text: str, point: str) -> bool:
    """Whether ``text`` talks about ``point``: the phrase itself, every longer word of it (by its first five
    letters, so plurals match), or for Chinese at least half of its character pairs."""
    t, p = text.lower(), point.lower().strip()
    if not p:
        return False
    if p in t:
        return True
    words = [w[:5] for w in re.findall(r"[a-z][a-z0-9]+", p) if len(w) > 3]
    if words:
        return all(w in t for w in words)
    cjk = re.sub(r"[^\u4e00-\u9fff]|[的和与及]", "", p)
    pairs = {cjk[i:i + 2] for i in range(len(cjk) - 1)}
    return bool(pairs) and sum(x in t for x in pairs) / len(pairs) >= 0.5


def _clean_citations(evidence: list[Any], pos: dict[str, int], order: list[str], pool: set[str]) -> list[str]:
    """Segment IDs only: ``s0199-s0200`` becomes the returned segments of that range, ``s0199-07:33 text`` becomes
    ``s0199``; an entry that is neither an ID nor contains a known one is dropped. At most 16, the plan schema's limit."""
    out: list[str] = []
    for e in evidence:
        e = str(e).strip()
        if e in pos or e in pool or re.fullmatch(r"[A-Za-z_]*\d+", e):   # a clean ID, known or not: the check judges it
            out.append(e)
            continue
        ids = [t for t in re.findall(r"[A-Za-z_]*\d+", e) if t in pos]
        if len(ids) == 2 and re.fullmatch(r"\s*\S+\s*[-–~～]\s*\S+\s*", e):
            a, b = sorted((pos[ids[0]], pos[ids[1]]))
            out += [sid for sid in order[a:b + 1] if sid in pool]
        else:
            out += ids
    return list(dict.fromkeys(out))[:16]


def _qn(sid: Any) -> int | str:
    return question_numbers([sid])[0]


def _same(a: set[str], b: set[str], threshold: float) -> bool:
    return min(len(a), len(b)) >= MIN_SHINGLES and _overlap(a, b) >= threshold


def _repeated_questions(items: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Written questions that ask the same thing. The later one is rewritten; a bank question is
    never the one rewritten (it cannot be)."""
    stems = [_shingles(it.get("stem", "")) for it in items]
    found: dict[str, list[str]] = {}
    for k, it in enumerate(items):
        for j in range(k):
            if not _same(stems[k], stems[j], SAME_STEM):
                continue
            target, other = (it, items[j]) if not it.get("bank_item_id") else (items[j], it)
            if target.get("bank_item_id") or target["slot_id"] in found:
                continue
            found[target["slot_id"]] = [f"nearly the same question as {other['slot_id']} "
                                        f"(\"{other.get('stem', '')[:80]}\"); ask about a different point"]
    return found


def _same_answer(qtype: str, given: Any, key: Any) -> bool:
    g, k = str(given).strip(), str(key).strip()
    if qtype in ("single_choice", "multiple_choice"):
        norm = lambda x: sorted(p.strip().upper()[:1] for p in x.replace("，", ",").split(",") if p.strip())  # noqa: E731
        return norm(g) == norm(k)
    if qtype == "true_false":
        t = {"true": True, "对": True, "正确": True, "false": False, "错": False, "错误": False}
        return t.get(g.lower()) == t.get(k.lower())
    return g.replace(" ", "").lower() == k.replace(" ", "").lower()
