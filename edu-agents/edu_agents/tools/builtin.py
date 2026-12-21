# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Core tools for M1–M2 (contracts §4.5, runtime §5.3).

Read tools take their material from the mission's inputs, so the model never names a material ID.
The generic material tools (``material_query``, ``material_search``, ``material_read``) are in materials.py.
"""

from __future__ import annotations

import json
import re
from typing import Any, Literal

import json_repair
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from ..llm import ChatRequest
from ..models import EvidenceRef, Locator, Material
from . import Cost, ToolContext, ToolResult, ToolSpec, failed
from .materials import material_tools

SESSION = "sc.session"
ITEM = "core.item"
QUESTION_TYPES = ("single_choice", "multiple_choice", "true_false", "fill_blank", "short_answer")
OBJECTIVE = ("single_choice", "multiple_choice", "true_false", "fill_blank")


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _fmt_t(s: float) -> str:
    s = int(s)
    return f"{s // 60:02d}:{s % 60:02d}"


def _seg_ref(m: Material, seg: dict[str, Any]) -> EvidenceRef:
    return EvidenceRef(material_id=m.id, version=m.version, sha256=m.content_sha256,
                       locator=Locator(kind="segment", seg_id=seg["seg_id"], start_s=seg["start_s"], end_s=seg["end_s"]))


def _session(ctx: ToolContext) -> tuple[Material, list[dict[str, Any]]]:
    m = ctx.first(SESSION)
    if m is None:
        raise LookupError("no session input")
    return m, ctx.store.read_derived(m.ref(), "segments")


def _seg_line(seg: dict[str, Any], limit: int = 240) -> str:
    text = seg["text"] if len(seg["text"]) <= limit else seg["text"][:limit] + "…"
    return f"{seg['seg_id']} [{_fmt_t(seg['start_s'])}-{_fmt_t(seg['end_s'])}] {seg['role']}: {text}"


# --- session_get_topics -------------------------------------------------------------------------

def _get_topics(ctx: ToolContext, args: _Args) -> ToolResult:
    m, segs = _session(ctx)
    topics = ctx.store.read_derived(m.ref(), "topics") if "topics" in m.derived else []
    if not topics:
        return ToolResult(True, "no topic list", "The session has no topic list. Use session_search_transcript.",
                          {"topics": []}, progress=True)
    by_id = {s["seg_id"]: s for s in segs}
    lines, refs = [], []
    for t in topics:
        ids = t.get("seg_ids", [])
        span = f"segments {ids[0]}–{ids[-1]}" if ids else "no segments"
        lines.append(f"{t['topic_id']} [{_fmt_t(t['start_s'])}-{_fmt_t(t['end_s'])}] {t['title']} ({span})")
        for sid in {ids[0], ids[-1]} if ids else ():
            refs.append(_seg_ref(m, by_id[sid]))
    return ToolResult(True, f"{len(topics)} topics", "\n".join(lines), {"topics": topics}, refs)


# --- session_get_summary ------------------------------------------------------------------------

def _get_summary(ctx: ToolContext, args: _Args) -> ToolResult:
    m = ctx.first(SESSION)
    if m is None or m.file("summary") is None:
        return failed("not_available", "the session has no summary")
    text = ctx.store.read_file(m.ref(), "summary").decode("utf-8", "replace")
    ref = EvidenceRef(material_id=m.id, version=m.version, sha256=m.content_sha256, locator=Locator(kind="whole"))
    return ToolResult(True, f"summary, {len(text)} chars", text[:1900], {"chars": len(text)}, [ref])


# --- session_search_transcript ------------------------------------------------------------------

class SearchArgs(_Args):
    query: str = Field(min_length=1, max_length=200)
    k: int = Field(default=5, ge=1, le=10)
    role: Literal["teacher", "student", "unknown"] | None = None


def _terms(text: str) -> set[str]:
    text = text.lower()
    words = set(re.findall(r"[a-z0-9]{2,}", text))
    cjk = re.sub(r"[^一-鿿]", "", text)
    return words | {cjk[i:i + 2] for i in range(len(cjk) - 1)} | set(cjk)


def _search(ctx: ToolContext, args: SearchArgs) -> ToolResult:
    m, segs = _session(ctx)
    q = _terms(args.query)
    scored = []
    for seg in segs:
        if args.role and seg["role"] != args.role:
            continue
        overlap = len(q & _terms(seg["text"]))
        if overlap:
            scored.append((overlap, -seg["start_s"], seg))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    hits = [s for _, _, s in scored[: args.k]]
    if not hits:
        return ToolResult(True, "no matches", f"No segment matches {args.query!r}.", {"seg_ids": []}, progress=False)
    hits.sort(key=lambda s: s["start_s"])
    return ToolResult(True, f"{len(hits)} segments", "\n".join(_seg_line(s) for s in hits),
                      {"seg_ids": [s["seg_id"] for s in hits]}, [_seg_ref(m, s) for s in hits])


# --- session_get_segments -----------------------------------------------------------------------

class SegmentsArgs(_Args):
    topic_ids: list[str] | None = Field(default=None, max_length=4)
    seg_ids: list[str] | None = Field(default=None, max_length=40)
    from_s: float | None = Field(default=None, ge=0)
    to_s: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _one_of(self) -> SegmentsArgs:
        if not self.topic_ids and not self.seg_ids and (self.from_s is None or self.to_s is None):
            raise ValueError("give topic_ids, seg_ids, or both from_s and to_s")
        return self


TOPIC_READ_SEGMENTS = 24        # per call, shared by the requested topics
TOPIC_READ_RUN = 4              # a long topic is sampled as runs of this many consecutive segments


def _sample_runs(ids: list[str], budget: int) -> list[str]:
    """``ids`` if they fit, else evenly spaced runs of consecutive IDs, so a long topic is read across its span."""
    if len(ids) <= budget:
        return ids
    runs = max(1, budget // TOPIC_READ_RUN)
    step = (len(ids) - TOPIC_READ_RUN) / max(1, runs - 1)
    out: list[str] = []
    for r in range(runs):
        start = round(r * step)
        out += [i for i in ids[start:start + TOPIC_READ_RUN] if i not in out]
    return out


def _get_segments(ctx: ToolContext, args: SegmentsArgs) -> ToolResult:
    m, segs = _session(ctx)
    note = ""
    if args.topic_ids:
        topics = {t["topic_id"]: t for t in (ctx.store.read_derived(m.ref(), "topics") if "topics" in m.derived else [])}
        unknown = [t for t in args.topic_ids if t not in topics]
        if unknown:
            return failed("unknown_topic", f"no topic {', '.join(unknown)}; topic IDs are listed in the BRIEF")
        share = TOPIC_READ_SEGMENTS // len(args.topic_ids)
        wanted = set()
        for tid in args.topic_ids:
            ids = topics[tid].get("seg_ids", [])
            wanted |= set(_sample_runs(ids, share))
            if len(ids) > share:
                note = "\n(long topics are shown as samples across their span)"
        picked = [s for s in segs if s["seg_id"] in wanted]
    elif args.seg_ids:
        wanted = set(args.seg_ids)
        picked = [s for s in segs if s["seg_id"] in wanted]
    else:
        picked = [s for s in segs if s["end_s"] > args.from_s and s["start_s"] < args.to_s]
    truncated = len(picked) > 40
    picked = picked[:40]
    if not picked:
        return ToolResult(True, "no segments", "No segments match.", {"seg_ids": []}, progress=False)
    obs = "\n".join(_seg_line(s, 160) for s in picked) + note
    if truncated:
        obs += "\n(more segments in this range; narrow it)"
    return ToolResult(True, f"{len(picked)} segments", obs, {"seg_ids": [s["seg_id"] for s in picked]},
                      [_seg_ref(m, s) for s in picked])


# --- item_search --------------------------------------------------------------------------------

class ItemSearchArgs(_Args):
    knowledge_points: list[str] = Field(default_factory=list, max_length=10)
    type: Literal[QUESTION_TYPES] | None = None  # type: ignore[valid-type]
    query: str | None = Field(default=None, max_length=200)
    k: int = Field(default=5, ge=1, le=10)


def _item_search(ctx: ToolContext, args: ItemSearchArgs) -> ToolResult:
    hits = []
    q = _terms(args.query) if args.query else set()
    for m in ctx.materials(ITEM):
        f = m.fields
        if f.get("status", "approved") != "approved":
            continue
        if args.type and f.get("type") != args.type:
            continue
        if args.knowledge_points and not set(args.knowledge_points) & set(f.get("knowledge_points", [])):
            continue
        score = len(q & _terms(f.get("stem", ""))) if q else 1
        if score:
            hits.append((score, m))
    hits.sort(key=lambda x: x[0], reverse=True)
    hits = hits[: args.k]
    if not hits:
        return ToolResult(True, "no bank items", "No approved bank item matches.", {"items": []}, progress=False)
    lines = [f"{m.id} ({m.fields.get('type')}) {m.fields.get('stem', '')[:120]} kp={m.fields.get('knowledge_points', [])}"
             for _, m in hits]
    refs = [EvidenceRef(material_id=m.id, version=m.version, sha256=m.content_sha256,
                        locator=Locator(kind="item", item_id=m.id)) for _, m in hits]
    return ToolResult(True, f"{len(hits)} bank items", "\n".join(lines), {"items": [m.id for _, m in hits]}, refs)


# --- item_generate / item_revise ----------------------------------------------------------------

class SlotSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    type: Literal[QUESTION_TYPES]  # type: ignore[valid-type]
    knowledge_point: str = ""
    difficulty: str = "basic"
    intent: str = ""
    evidence: list[str] = Field(default_factory=list)


class EvidenceText(BaseModel):
    model_config = ConfigDict(extra="forbid")
    seg_id: str
    text: str
    start_s: float | None = None


class GenerateArgs(_Args):
    slots: list[SlotSpec] = Field(min_length=1, max_length=4)
    evidence: list[EvidenceText] = Field(default_factory=list, max_length=60)
    feedback: dict[str, str] = Field(default_factory=dict)
    previous: list[dict[str, Any]] = Field(default_factory=list)   # item_revise: the items to change


class GeneratedItem(BaseModel):
    model_config = ConfigDict(extra="ignore")
    slot_id: str
    type: Literal[QUESTION_TYPES]  # type: ignore[valid-type]
    stem: str = Field(min_length=1)
    options: list[str] = Field(default_factory=list)
    answer: str
    explanation: str = ""
    knowledge_point: str = ""
    difficulty: str = "basic"
    evidence: list[str] = Field(default_factory=list)


ITEMS_SCHEMA = {"type": "object", "properties": {"items": {"type": "array", "items": GeneratedItem.model_json_schema()}},
                "required": ["items"]}


def parse_json(content: str) -> Any:
    text = content.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    start = min((i for i in (text.find("{"), text.find("[")) if i >= 0), default=-1)
    if start < 0:
        raise ValueError("no JSON in the reply")
    try:
        return json.JSONDecoder().raw_decode(text[start:])[0]
    except ValueError:
        # small models drop commas, leave trailing ones or stop mid-object; repair only what strict parsing rejects
        fixed = json_repair.loads(text[start:])
        if not isinstance(fixed, dict | list) or not fixed:
            raise ValueError("the reply is not valid JSON and could not be repaired") from None
        return fixed


def _normalize_item(raw: Any) -> dict[str, Any] | None:
    """One writer item in the shape ``GeneratedItem`` expects, or None if it can't be read.

    Small models vary the shape: options as {"A": "..."}, evidence as "s1, s2" or "s1: text".
    """
    if not isinstance(raw, dict):
        return None
    item = dict(raw)
    options = item.get("options")
    if isinstance(options, dict):
        item["options"] = [v if str(v).strip().upper().startswith(f"{str(k).strip().upper()}.") else f"{k}. {v}"
                           for k, v in options.items()]
    elif options is None:
        item["options"] = []
    evidence = item.get("evidence")
    if isinstance(evidence, str):
        evidence = re.split(r"[,;\s]+", evidence)
    if isinstance(evidence, list):
        ids = [str(e).split(":", 1)[0].strip() for e in evidence if isinstance(e, (str, int))]
        item["evidence"] = [i for i in ids if i]
    try:
        return GeneratedItem.model_validate(item).model_dump()
    except ValidationError:
        return None


def _generate(ctx: ToolContext, args: GenerateArgs, role: str = "writer") -> ToolResult:
    spec = {"slots": [s.model_dump() for s in args.slots], "feedback": args.feedback, "previous": args.previous,
            "output_language": ctx.locale}
    evidence = "\n".join(f"{e.seg_id}: {e.text}" for e in args.evidence)
    caps = ctx.capabilities(role)
    req = ChatRequest(
        messages=[
            {"role": "system", "content": ctx.prompt("item_writer")},
            {"role": "user", "content": f"EVIDENCE:\n{evidence}\n\nSPEC: {json.dumps(spec, ensure_ascii=False)}\n\n"
                                        "Reply with JSON only: {\"items\": [...]}, one item per slot."},
        ],
        response_schema=ITEMS_SCHEMA if caps.structured_output else None,
        max_tokens=1500,
    )
    res = ctx.chat(role, req)
    try:
        raw = parse_json(res.content)
        entries = raw["items"] if isinstance(raw, dict) else raw
        items = [i for i in (_normalize_item(e) for e in entries) if i is not None]
    except (ValueError, KeyError, TypeError):
        items = []
    if not items:
        return failed("invalid_model_output", "the writer reply is not the expected JSON", retryable=True)
    wanted = {s.id for s in args.slots}
    items = [i for i in items if i["slot_id"] in wanted]
    missing = wanted - {i["slot_id"] for i in items}
    summary = f"{len(items)} items" + (f", missing {sorted(missing)}" if missing else "")
    return ToolResult(True, summary, summary, {"items": items, "missing": sorted(missing)})


# --- assessment_validate ------------------------------------------------------------------------

class ValidateArgs(_Args):
    items: list[dict[str, Any]]
    plan: dict[str, Any]
    question_types: list[str] = Field(default_factory=list)


def check_item(item: dict[str, Any]) -> list[str]:
    problems = []
    qtype, options, answer = item.get("type"), item.get("options") or [], str(item.get("answer", "")).strip()
    if not str(item.get("stem", "")).strip():
        problems.append("empty stem")
    if not answer:
        problems.append("empty answer")
    if qtype in ("single_choice", "multiple_choice"):
        letters = [str(o).strip()[:1].upper() for o in options]
        if len(options) < 3:
            problems.append("needs at least 3 options")
        if len(set(letters)) != len(letters):
            problems.append("duplicate option letters")
        given = [a.strip().upper() for a in answer.split(",") if a.strip()]
        if not given or any(a not in letters for a in given):
            problems.append("answer is not among the options")
        if qtype == "single_choice" and len(given) != 1:
            problems.append("single choice needs exactly one answer")
    if qtype == "true_false" and answer.lower() not in ("true", "false", "对", "错"):
        problems.append("true/false answer must be true or false")
    if not item.get("evidence"):
        problems.append("no evidence cited")
    leaked = _leaked_ids(item)
    if leaked:
        problems.append(f"mentions evidence ids {', '.join(leaked)}; students never see them")
    return problems


def _leaked_ids(item: dict[str, Any]) -> list[str]:
    """Cited evidence ids that appear in text the student reads (stem, options, answer, explanation)."""
    visible = " ".join([str(item.get(k, "")) for k in ("stem", "answer", "explanation")]
                       + [str(o) for o in item.get("options") or []])
    ids = [str(e) for e in item.get("evidence") or [] if str(e).strip()]
    return [i for i in ids if re.search(rf"(?<![0-9A-Za-z]){re.escape(i)}(?![0-9A-Za-z])", visible)]


def _validate(ctx: ToolContext, args: ValidateArgs) -> ToolResult:
    per_item: dict[str, list[str]] = {}
    general: list[str] = []
    slots = {s["id"]: s for s in args.plan.get("slots", [])}
    seen_stems: dict[str, str] = {}
    for item in args.items:
        sid = item.get("slot_id", "?")
        probs = check_item(item)
        if sid in slots and slots[sid].get("type") != item.get("type"):
            probs.append(f"type {item.get('type')} differs from the plan ({slots[sid].get('type')})")
        stem = re.sub(r"\s+", "", str(item.get("stem", "")))
        if stem and stem in seen_stems:
            probs.append(f"duplicate of {seen_stems[stem]}")
        seen_stems.setdefault(stem, sid)
        if probs:
            per_item[sid] = probs
    missing = sorted(set(slots) - {i.get("slot_id") for i in args.items})
    if missing:
        general.append(f"missing items for slots {missing}")
        for sid in missing:
            per_item.setdefault(sid, []).append("item missing")
    n = sum(len(v) for v in per_item.values())
    summary = "no problems" if not n and not general else f"{n} item problems, {len(general)} general"
    obs = summary + "".join(f"\n{k}: {'; '.join(v)}" for k, v in per_item.items())
    return ToolResult(True, summary, obs, {"items": per_item, "general": general})


def _ids(ids: list[str]) -> str:
    return ", ".join(ids) if len(ids) <= 4 else f"{ids[0]} … {ids[-1]} ({len(ids)})"


def _show_segments(a: SegmentsArgs) -> str:
    if a.topic_ids:
        return f"topics {_ids(a.topic_ids)}"
    if a.seg_ids:
        return f"segments {_ids(a.seg_ids)}"
    return f"from {_fmt_t(a.from_s or 0)} to {_fmt_t(a.to_s or 0)}"


def _show_search(a: SearchArgs) -> str:      # the query is the model's own text: not shown
    return f"keyword search, up to {a.k}" + (f", {a.role} speech" if a.role else "")


def _show_item_search(a: ItemSearchArgs) -> str:
    parts = [f"type {a.type}"] if a.type else []
    if a.knowledge_points:
        parts.append(f"{len(a.knowledge_points)} knowledge points")
    return "item bank" + (f": {', '.join(parts)}" if parts else "") + f", up to {a.k}"


def _show_generate(a: GenerateArgs) -> str:
    slots = _ids([s.id for s in a.slots])
    if a.feedback:
        return f"rewrite {slots} following feedback"
    return f"write {slots} from {len(a.evidence)} segments"


def builtin_tools() -> dict[str, ToolSpec]:
    specs = [
        ToolSpec("session_get_topics", "1.0.0",
                 "List the topics of the class session with their time ranges and first/last segment IDs.",
                 {"zh-CN": "读取课堂主题", "en-US": "Read session topics"}, _Args, None, "read", Cost(),
                 _get_topics, needs_types=(SESSION,), reads_pii=True, display=lambda a: "all topics"),
        ToolSpec("session_get_summary", "1.0.0", "Read the summary of the class session.",
                 {"zh-CN": "读取课堂摘要", "en-US": "Read session summary"}, _Args, None, "read", Cost(),
                 _get_summary, needs_types=(SESSION,), display=lambda a: "class summary"),
        ToolSpec("session_search_transcript", "1.0.0",
                 "Search the class transcript. Returns matching segments with IDs, times, speaker role and text.",
                 {"zh-CN": "检索课堂转写", "en-US": "Search transcript"}, SearchArgs, None, "read", Cost(),
                 _search, needs_types=(SESSION,), reads_pii=True, display=_show_search),
        ToolSpec("session_get_segments", "1.0.0",
                 "Read transcript segments: by topic_ids (e.g. [\"t3\"], up to 4 topics; long topics are sampled), "
                 "by seg_ids, or by a time range from_s..to_s in seconds. At most 40 segments.",
                 {"zh-CN": "读取转写片段", "en-US": "Read transcript segments"}, SegmentsArgs, None, "read", Cost(),
                 _get_segments, needs_types=(SESSION,), reads_pii=True, max_observation=6000,
                 display=_show_segments),
        ToolSpec("item_search", "1.0.0",
                 "Find approved questions in the item bank by knowledge points, type or text.",
                 {"zh-CN": "检索题库", "en-US": "Search item bank"}, ItemSearchArgs, None, "read", Cost(),
                 _item_search, needs_types=(ITEM,), display=_show_item_search),
        ToolSpec("item_generate", "1.0.0", "Write questions for plan slots from evidence segments.",
                 {"zh-CN": "生成题目", "en-US": "Write questions"}, GenerateArgs, None, "model",
                 Cost(llm_calls=1, seconds=60), _generate, idempotent=False, timeout_s=180, display=_show_generate),
        ToolSpec("item_revise", "1.0.0", "Rewrite questions following the feedback per slot.",
                 {"zh-CN": "修改题目", "en-US": "Revise questions"}, GenerateArgs, None, "model",
                 Cost(llm_calls=1, seconds=60), _generate, idempotent=False, timeout_s=180, display=_show_generate),
        ToolSpec("assessment_validate", "1.0.0",
                 "Check items: answer among options, duplicates, plan coverage, evidence present.",
                 {"zh-CN": "检查作业", "en-US": "Check assessment"}, ValidateArgs, None, "compute", Cost(),
                 _validate, max_observation=4000,
                 display=lambda a: f"check {len(a.items)} questions"),
    ]
    specs += material_tools()
    return {s.name: s for s in specs}
