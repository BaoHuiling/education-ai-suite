# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""#106 homework / quiz hooks (runtime §10). Imports only the public pack API."""

from __future__ import annotations

import json
import math
import re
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
)

SESSION = "sc.session"
OBJECTIVE = ("single_choice", "multiple_choice", "true_false", "fill_blank")
BATCH = 2                       # slots per write call (runtime §10.2; tuned in M2)
PER_TOPIC = 3                   # at most this many generated questions per topic (coverage)
SAME_PASSAGE = 0.5              # cited passages this similar are the same content said twice (live calibration)
SAME_STEM = 0.6                 # question stems this similar are the same question (live calibration)
MIN_SHINGLES = 8                # shorter texts give noisy scores and are not compared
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
}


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
        topics = ctx.read_derived(m.ref(), "topics") if "topics" in m.derived else []
        lines = [f"session: {m.title}", f"duration: {_fmt(m.fields.get('duration_s', 0))}",
                 f"spoken language: {m.fields.get('language', 'unknown')}", f"grade: {self._grade(ctx)}"]
        if ctx.params.get("subject"):
            lines.append(f"subject: {ctx.params['subject']}")
        lines.append("topics:" if topics else "topics: (none; search the transcript)")
        lines += [f"  {t['topic_id']} [{_fmt(t['start_s'])}-{_fmt(t['end_s'])}] {t['title']}" for t in topics[:25]]
        params = {k: ctx.params[k] for k in ("question_count", "question_types", "difficulty") if k in ctx.params}
        lines.append(f"params: {json.dumps(params, ensure_ascii=False)}")
        lines.append(f"teacher goal: {ctx.goal or '-'}")
        if ctx.materials("core.item"):
            lines.append("an item bank is attached: item_search can reuse approved questions (source: bank)")
        return "\n".join(lines)

    # --- plan ----------------------------------------------------------------------------------
    def scripted_plan(self, ctx: Ctx) -> dict[str, Any]:
        """Spread the questions over the topics, longest first, citing each topic's first segments."""
        n = int(ctx.params.get("question_count", 4))
        types = list(ctx.params.get("question_types") or ["single_choice"])
        levels = list(ctx.params.get("difficulty") or ["basic"])
        topics = ctx.call_tool("session_get_topics", {}).data.get("topics") or []
        topics = sorted(topics, key=lambda t: t["end_s"] - t["start_s"], reverse=True)
        groups: list[list[str]] = [t["seg_ids"][:6] for t in topics if t.get("seg_ids")]
        segs = self._segments(ctx)
        if not groups:
            step = max(1, len(segs) // max(1, n))
            groups = [[s["seg_id"] for s in segs[i:i + 6]] for i in range(0, len(segs), step)][:n] or [[segs[0]["seg_id"]]]
        texts = {s["seg_id"]: s["text"] for s in segs}
        kept: list[tuple[list[str], set[str]]] = []
        for g in groups:   # skip a topic whose opening repeats one already chosen (a passage read twice)
            text = _shingles(" ".join(texts.get(i, "") for i in g[:3]))
            if not any(_same(text, other, SAME_PASSAGE) for _, other in kept):
                kept.append((g, text))
        groups = [g for g, _ in kept]
        slots = []
        for i in range(n):
            ids = groups[i % len(groups)]
            seen = ctx.call_tool("session_get_segments", {"seg_ids": ids}).data.get("seg_ids") or ids
            slots.append({"id": f"q{i + 1}", "type": types[i % len(types)], "knowledge_point": "",
                          "difficulty": levels[i % len(levels)], "source": "generate", "bank_item_id": None,
                          "evidence": seen[:3], "intent": ""})
        return {"slots": slots, "notes": "fixed-step plan"}

    def accept(self, plan: dict[str, Any], ctx: Ctx) -> list[str]:
        slots = plan.get("slots", [])
        n = int(ctx.params.get("question_count", 4))
        types = set(ctx.params.get("question_types") or [])
        levels = set(ctx.params.get("difficulty") or [])
        problems = []
        if len(slots) != n:
            problems.append(f"expected {n} slots, got {len(slots)}")
        ids = [s["id"] for s in slots]
        if len(ids) != len(set(ids)):
            problems.append("slot ids must be unique")
        for s in slots:
            if types and s["type"] not in types:
                problems.append(f"{s['id']}: type {s['type']} was not selected by the teacher")
            if levels and s["difficulty"] not in levels:
                problems.append(f"{s['id']}: difficulty {s['difficulty']} is outside the requested range")
            if s["source"] == "bank":
                bank = {m.id: m for m in ctx.materials("core.item")}
                item = bank.get(s.get("bank_item_id") or "")
                if item is None or item.fields.get("status", "approved") != "approved":
                    problems.append(f"{s['id']}: bank item {s.get('bank_item_id')} is not an approved item in the bank")
        problems += self._coverage(slots, ctx)
        problems += self._repeats(slots, ctx)
        kps = [(s.get("knowledge_point") or "", s["type"]) for s in slots if s.get("knowledge_point")]
        distinct = {k for k, _ in kps}
        if len(kps) != len(set(kps)) and len(slots) <= len(distinct):
            problems.append("two slots test the same knowledge point with the same type")
        return problems

    def _coverage(self, slots: list[dict[str, Any]], ctx: Ctx) -> list[str]:
        """Spread generated questions over the class: at most PER_TOPIC per topic, so Y questions
        need ceil(Y / PER_TOPIC) topics. A short class with fewer topics raises the cap to fit."""
        m = self._session(ctx)
        topics = ctx.read_derived(m.ref(), "topics") if m and "topics" in m.derived else []
        of = {sid: t["topic_id"] for t in topics for sid in t.get("seg_ids", [])}
        gen = [s for s in slots if s.get("source") != "bank"]
        if not of or not gen:
            return []
        cap = max(PER_TOPIC, math.ceil(len(gen) / len(topics)))
        by_topic: dict[str, list[str]] = {}
        for s in gen:
            hits = [of[str(e)] for e in s.get("evidence", []) if str(e) in of]
            if hits:
                by_topic.setdefault(max(set(hits), key=hits.count), []).append(s["id"])
        need = math.ceil(len(gen) / cap)
        return [f"{', '.join(ids)} all cite topic {tid}; at most {cap} questions may come from one topic, "
                f"so {len(gen)} questions need at least {need} topics. Move some to other topics."
                for tid, ids in by_topic.items() if len(ids) > cap]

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
                    problems.append(f"{a['id']} ({_fmt(segs[ea[0]]['start_s'])}) and {b['id']} "
                                    f"({_fmt(segs[eb[0]]['start_s'])}) cite the same content said twice in the "
                                    "class, so they would get the same question. Pick different content for one.")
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
            if s.get("source") == "bank":
                where = "from the item bank"
            elif ev and ev[0] in start:
                where = " ".join(x for x in (of.get(ev[0], ""), _fmt(start[ev[0]])) if x)
            else:
                where = f"{len(ev)} citations"
            lines.append(f"{s.get('id')}: {s.get('type')}, {s.get('difficulty')}, {where}")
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
        wanted = {e for s in slots for e in s.get("evidence", [])}
        evidence = [{"seg_id": s["seg_id"], "text": s["text"][:600], "start_s": s["start_s"]}
                    for s in self._segments(ctx) if s["seg_id"] in wanted]
        tool = "item_revise" if item.payload.get("feedback") else "item_generate"
        res = ctx.call_tool(tool, {"slots": slots, "evidence": evidence, "feedback": item.payload.get("feedback", {}),
                                   "previous": item.payload.get("previous", [])})
        if not res.ok:
            code = res.error.code if res.error else "failed"
            return WorkResult(item_id=item.id, problems={s["id"]: [f"writer failed ({code})"] for s in slots})
        outputs = {}
        for it in res.data.get("items", []):
            slot = next(s for s in slots if s["id"] == it["slot_id"])
            it["evidence"] = [e for e in it.get("evidence") or slot["evidence"] if e in wanted] or slot["evidence"]
            it["knowledge_point"] = it.get("knowledge_point") or slot.get("knowledge_point", "")
            outputs[it["slot_id"]] = it
        problems = {sid: ["the writer returned no item"] for sid in res.data.get("missing", [])}
        return WorkResult(item_id=item.id, outputs=outputs, problems=problems)

    def merge(self, results: dict[str, dict[str, Any]], ctx: Ctx) -> Candidate:
        plan = ctx.plan or {"slots": []}
        order = [s["id"] for s in plan["slots"]]
        items = [results[sid] for sid in order if sid in results]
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
        """Blind solve: the critic answers without the key; code compares (runtime §10.3)."""
        items = cand.content.get("items", [])
        segs = {s["seg_id"]: s["text"][:400] for s in self._segments(ctx)}
        blind = [{"slot_id": i["slot_id"], "type": i["type"], "stem": i["stem"], "options": i.get("options", []),
                  "evidence": [segs[e] for e in i.get("evidence", []) if e in segs]} for i in items]
        req = ChatRequest(messages=[
            {"role": "system", "content": ctx.prompt("critic")},
            {"role": "user", "content": "ITEMS: " + json.dumps(blind, ensure_ascii=False)},
        ], max_tokens=1200)
        res = ctx.chat("critic", req)
        try:
            answers = {a["slot_id"]: a for a in parse_json(res.content)["items"]}
        except (ValueError, KeyError, TypeError):
            return Critique(warnings=["the critic reply could not be read; answers were not double-checked"])
        problems: dict[str, list[str]] = {}
        for it in items:
            a = answers.get(it["slot_id"])
            if a is None:
                continue
            found = []
            if it["type"] in OBJECTIVE and not _same_answer(it["type"], a.get("answer", ""), it["answer"]):
                found.append(f"a blind solve gave {a.get('answer')!r}, but the key is {it['answer']!r}")
            if a.get("ambiguous"):
                found.append("the question is ambiguous" + (f": {a['note']}" if a.get("note") else ""))
            if a.get("answerable") is False:
                found.append("not answerable from the cited class segments")
            if found:
                problems[it["slot_id"]] = found
        return Critique(items=problems)

    def edited(self, content: dict[str, Any], previous: Candidate, ctx: Ctx) -> Candidate:
        """The teacher's own edit. Items may be changed, reordered or removed, not added; the
        citations stay those of the draft. Changed items are marked ``teacher_edited``."""
        items = content.get("items")
        if not isinstance(items, list) or not items:
            raise InvalidEdit(["the draft needs at least one question"])
        before = {i["slot_id"]: i for i in previous.content.get("items", [])}
        problems: list[str] = []
        out: list[dict[str, Any]] = []
        for n, raw in enumerate(items, 1):
            try:
                item = EditedItem.model_validate(raw).model_dump()
            except ValidationError as exc:
                err = exc.errors()[0]
                problems.append(f"question {n}: {'.'.join(map(str, err['loc']))}: {err['msg']}")
                continue
            old = before.get(item["slot_id"])
            if old is None or any(o["slot_id"] == item["slot_id"] for o in out):
                problems.append(f"question {n}: unknown or repeated slot {item['slot_id']}")
                continue
            changed = any(item[k] != old.get(k, "" if k != "options" else []) for k in EDITABLE)
            item["evidence"] = old.get("evidence", [])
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
