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
from ..steplog import question_numbers, say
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
        return ToolResult(True, say("result.no_topics", "no topic list"), "The session has no topic list. Use session_search_transcript.",
                          {"topics": []}, progress=True)
    by_id = {s["seg_id"]: s for s in segs}
    lines, refs = [], []
    for t in topics:
        ids = t.get("seg_ids", [])
        span = f"segments {ids[0]}–{ids[-1]}" if ids else "no segments"
        lines.append(f"{t['topic_id']} [{_fmt_t(t['start_s'])}-{_fmt_t(t['end_s'])}] {t['title']} ({span})")
        for sid in {ids[0], ids[-1]} if ids else ():
            refs.append(_seg_ref(m, by_id[sid]))
    return ToolResult(True, say("result.topics", f"{len(topics)} topics", n=len(topics)), "\n".join(lines),
                      {"topics": topics}, refs)


# --- session_get_summary ------------------------------------------------------------------------

def _get_summary(ctx: ToolContext, args: _Args) -> ToolResult:
    m = ctx.first(SESSION)
    if m is None or m.file("summary") is None:
        return failed("not_available", "the session has no summary")
    text = ctx.store.read_file(m.ref(), "summary").decode("utf-8", "replace")
    ref = EvidenceRef(material_id=m.id, version=m.version, sha256=m.content_sha256, locator=Locator(kind="whole"))
    return ToolResult(True, say("result.summary", f"summary, {len(text)} chars", n=len(text)), text[:1900],
                      {"chars": len(text)}, [ref])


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
        return ToolResult(True, say("result.no_segments", "no matches"), f"No segment matches {args.query!r}.", {"seg_ids": []}, progress=False)
    hits.sort(key=lambda s: s["start_s"])
    return ToolResult(True, say("result.segments", f"{len(hits)} segments", n=len(hits)), "\n".join(_seg_line(s) for s in hits),
                      {"seg_ids": [s["seg_id"] for s in hits]}, [_seg_ref(m, s) for s in hits])


# --- session_get_segments -----------------------------------------------------------------------

class SegmentsArgs(_Args):
    topic_ids: list[str] | None = None
    seg_ids: list[str] | None = Field(default=None, max_length=40)
    from_s: float | None = Field(default=None, ge=0)
    to_s: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _one_of(self) -> SegmentsArgs:
        if not self.topic_ids and not self.seg_ids and (self.from_s is None or self.to_s is None):
            raise ValueError("give topic_ids, seg_ids, or both from_s and to_s")
        return self


# The limit is on characters, not segments or topics: a Chinese segment is about 40 characters, an English one
# several times that, and SC splits every class into 15-25 topics whatever its length.
READ_CHARS = 5500
MIN_TOPIC_CHARS = 100
SEG_LINE_CHARS = 160
TOPIC_READ_RUN = 4              # a long topic is sampled as runs of this many consecutive segments


def _sample_runs(ids: list[str], budget: int) -> list[str]:
    """``ids`` if they fit, else evenly spaced runs of consecutive IDs, so a long topic is read across its span."""
    if len(ids) <= budget:
        return ids
    run = max(1, min(TOPIC_READ_RUN, budget))
    runs = max(1, budget // run)
    step = (len(ids) - run) / max(1, runs - 1)
    out: list[str] = []
    for r in range(runs):
        start = round(r * step)
        out += [i for i in ids[start:start + run] if i not in out]
    return out


def _size(lines: list[str]) -> int:
    return sum(len(x) + 1 for x in lines)


def _fit(lines: list[str], budget: int) -> int:
    """How many of ``lines`` fit in ``budget`` characters, in order."""
    used = 0
    for n, x in enumerate(lines):
        used += len(x) + 1
        if used > budget:
            return n
    return len(lines)


def _read_topics(topics: list[dict[str, Any]], by_id: dict[str, dict[str, Any]]) -> tuple[list[str], list[str], bool]:
    """Topics under their headers, sharing ``READ_CHARS`` by length after a line or two each, so the long
    teaching topics are not crowded out by short routine ones; a topic that does not fit is sampled across
    its span. Returns lines, segment IDs, sampled."""
    own: dict[str, list[str]] = {}
    taken: set[str] = set()
    for t in sorted(topics, key=lambda t: len(t.get("seg_ids", []))):    # overlaps go to the narrower topic
        own[t["topic_id"]] = [i for i in t.get("seg_ids", []) if i in by_id and i not in taken]
        taken.update(own[t["topic_id"]])
    header = {t["topic_id"]: f"{t['topic_id']} [{_fmt_t(t['start_s'])}-{_fmt_t(t['end_s'])}] {t['title']}"
              for t in topics}
    full = {tid: [_seg_line(by_id[i], SEG_LINE_CHARS) for i in ids] for tid, ids in own.items()}
    need = {tid: _size(lines) for tid, lines in full.items()}
    floor = {tid: min(n, MIN_TOPIC_CHARS) for tid, n in need.items()}
    room = max(0, READ_CHARS - _size(list(header.values())) - sum(floor.values()))
    extra = sum(need.values()) - sum(floor.values())
    f = min(1.0, room / extra) if extra else 1.0
    share = {tid: floor[tid] + int((need[tid] - floor[tid]) * f) for tid in need}
    lines, picked, sampled = [], [], False
    for t in topics:
        tid, ids = t["topic_id"], own[t["topic_id"]]
        keep = ids
        if _size(full[tid]) > share[tid]:
            sampled = True
            k = max(1, len(ids) * share[tid] // max(1, _size(full[tid])))
            while k > 1 and _size([_seg_line(by_id[i], SEG_LINE_CHARS) for i in _sample_runs(ids, k)]) > share[tid]:
                k -= 1
            keep = _sample_runs(ids, k)
        lines.append(header[tid])
        lines += [_seg_line(by_id[i], SEG_LINE_CHARS) for i in keep]
        picked += keep
    return lines, picked, sampled


def _get_segments(ctx: ToolContext, args: SegmentsArgs) -> ToolResult:
    m, segs = _session(ctx)
    by_id = {s["seg_id"]: s for s in segs}
    note = ""
    if args.topic_ids:
        topics = {t["topic_id"]: t for t in (ctx.store.read_derived(m.ref(), "topics") if "topics" in m.derived else [])}
        unknown = [t for t in args.topic_ids if t not in topics]
        if unknown:
            return failed("unknown_topic", f"no topic {', '.join(unknown)}; topic IDs are listed in the BRIEF")
        lines, ids, sampled = _read_topics([topics[t] for t in dict.fromkeys(args.topic_ids)], by_id)
        if sampled:
            note = "\n(long topics are shown as samples across their span; read one topic alone for more of it)"
    else:
        if args.seg_ids:
            wanted = set(args.seg_ids)
            picked = [s for s in segs if s["seg_id"] in wanted]
        else:
            picked = [s for s in segs if s["end_s"] > args.from_s and s["start_s"] < args.to_s]
        lines = [_seg_line(s, SEG_LINE_CHARS) for s in picked]
        n = _fit(lines, READ_CHARS)
        if n < len(lines):
            lines, picked = lines[:n], picked[:n]
            note = "\n(more segments in this range; narrow it)"
        ids = [s["seg_id"] for s in picked]
    if not ids:
        return ToolResult(True, say("result.no_segments", "no segments"), "No segments match.", {"seg_ids": []},
                          progress=False)
    return ToolResult(True, say("result.segments", f"{len(ids)} segments", n=len(ids)), "\n".join(lines) + note,
                      {"seg_ids": ids},
                      [_seg_ref(m, by_id[i]) for i in ids])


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
        return ToolResult(True, say("result.no_bank_items", "no bank items"), "No approved bank item matches.", {"items": []}, progress=False)
    lines = [f"{m.id} ({m.fields.get('type')}) {m.fields.get('stem', '')[:120]} kp={m.fields.get('knowledge_points', [])}"
             for _, m in hits]
    refs = [EvidenceRef(material_id=m.id, version=m.version, sha256=m.content_sha256,
                        locator=Locator(kind="item", item_id=m.id)) for _, m in hits]
    return ToolResult(True, say("result.bank_items", f"{len(hits)} bank items", n=len(hits)), "\n".join(lines), {"items": [m.id for _, m in hits]}, refs)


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

    Small models vary the shape, e.g. options as {"A": "..."}.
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
    try:
        return GeneratedItem.model_validate(item).model_dump()
    except ValidationError:
        return None


def _generate(ctx: ToolContext, args: GenerateArgs, role: str = "writer") -> ToolResult:
    # The writer sees no evidence ids, so it cannot write them into what students read; code keeps the citations.
    texts = {e.seg_id: e.text for e in args.evidence}
    evidence = "\n\n".join(f"[{s.id}]\n" + "\n".join(f"- {texts[i]}" for i in s.evidence if i in texts)
                           for s in args.slots)
    previous = [{k: p[k] for k in GeneratedItem.model_fields if k in p} for p in args.previous]
    spec = {"slots": [s.model_dump(exclude={"evidence"}) for s in args.slots], "feedback": args.feedback,
            "previous": previous, "output_language": ctx.locale}
    caps = ctx.capabilities(role)
    req = ChatRequest(
        messages=[
            {"role": "system", "content": ctx.prompt("item_writer")},
            {"role": "user", "content": f"BACKGROUND:\n{evidence}\n\nSPEC: {json.dumps(spec, ensure_ascii=False)}\n\n"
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
    cited = {s.id: s.evidence for s in args.slots}
    items = [{**i, "evidence": cited[i["slot_id"]]} for i in items if i["slot_id"] in cited]
    missing = set(cited) - {i["slot_id"] for i in items}
    summary = say("result.items_missing" if missing else "result.items", f"{len(items)} items" + (f", missing {sorted(missing)}" if missing else ""),
                  n=len(items), missing=question_numbers(sorted(missing)))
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
        problems.append(say("item.empty_stem", "empty stem"))
    if not answer:
        problems.append(say("item.empty_answer", "empty answer"))
    if qtype in ("single_choice", "multiple_choice"):
        letters = [str(o).strip()[:1].upper() for o in options]
        if len(options) < 3:
            problems.append(say("item.few_options", "needs at least 3 options"))
        if len(set(letters)) != len(letters):
            problems.append(say("item.duplicate_letters", "duplicate option letters"))
        given = [a.strip().upper() for a in answer.split(",") if a.strip()]
        if not given or any(a not in letters for a in given):
            problems.append(say("item.answer_not_option", "answer is not among the options"))
        if qtype == "single_choice" and len(given) != 1:
            problems.append(say("item.single_answer", "single choice needs exactly one answer"))
    if qtype == "true_false" and answer.lower() not in ("true", "false", "对", "错"):
        problems.append(say("item.true_false", "true/false answer must be true or false"))
    if not item.get("evidence"):
        problems.append(say("item.no_evidence", "no evidence cited"))
    leaked = _leaked_ids(item)
    if leaked:
        problems.append(say("item.leaked_ids", f"mentions evidence ids {', '.join(leaked)}; students never see them"))
    source = _SOURCE_TALK.search(f"{item.get('answer', '')} {item.get('explanation', '')}")
    if source:
        problems.append(say("item.source_talk", f'the explanation refers to the class material ("{source.group(0)}"); '
                            "students never see it, explain from subject knowledge instead", words=source.group(0)))
    talk = _CLASS_TALK.search(str(item.get("stem", "")))
    if talk:
        problems.append(say("item.stem_talk", f'the question refers to the class itself ("{talk.group(0)}"); ask about '
                            "the knowledge point, not about the lecture or the speaker", words=talk.group(0)))
    return problems


# "the material" alone is subject wording in physics and chemistry; only phrases that cite it as a source count.
_MATERIAL_REF = (r"\b(?:(?:mentioned|described|discussed|presented|stated|given|shown) in|according to) "
                 r"the (?:provided |given |class )?materials?\b")
# Words that point at the writer's background material rather than at the subject; plain "evidence" is left out
# because science explanations use it.
_SOURCE_TALK = re.compile(r"\bBACKGROUND\b|\bEVIDENCE\b|(?i:\btranscripts?\b|\bbackground (?:material|text)s?\b|"
                          rf"\bthe (?:talk|lecture|speaker|lecturer|presenter)\b|{_MATERIAL_REF})|转写|课堂片段|讲座|演讲者|主讲人")
# The same in a stem: a question about the lecture or its speaker tests what happened, not the knowledge point.
_CLASS_TALK = re.compile(rf"(?i:\bthe (?:talk|lecture|speaker|lecturer|presenter)\b|{_MATERIAL_REF})|讲座|演讲者|主讲人")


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
            probs.append(say("item.type_changed", f"type {item.get('type')} differs from the plan ({slots[sid].get('type')})",
                             type=item.get("type"), planned=slots[sid].get("type")))
        stem = re.sub(r"\s+", "", str(item.get("stem", "")))
        if stem and stem in seen_stems:
            probs.append(say("item.duplicate", f"duplicate of {seen_stems[stem]}",
                             question=question_numbers([seen_stems[stem]])[0]))
        seen_stems.setdefault(stem, sid)
        if probs:
            per_item[sid] = probs
    missing = sorted(set(slots) - {i.get("slot_id") for i in args.items})
    if missing:
        general.append(say("item.missing_many", f"missing items for slots {missing}", questions=question_numbers(missing)))
        for sid in missing:
            per_item.setdefault(sid, []).append(say("item.missing", "item missing"))
    n = sum(len(v) for v in per_item.values())
    summary = (say("result.no_problems", "no problems") if not n and not general else
               say("result.problems", f"{n} item problems, {len(general)} general", n=n, general=len(general)))
    obs = summary + "".join(f"\n{k}: {'; '.join(v)}" for k, v in per_item.items())
    return ToolResult(True, summary, obs, {"items": per_item, "general": general})


def _ids(ids: list[str]) -> str:
    return ", ".join(ids) if len(ids) <= 4 else f"{ids[0]} … {ids[-1]} ({len(ids)})"


def _show_segments(a: SegmentsArgs) -> str:
    if a.topic_ids:
        return say("show.topics", f"topics {_ids(a.topic_ids)}", topics=question_numbers(a.topic_ids))
    if a.seg_ids:
        return say("show.segments", f"segments {_ids(a.seg_ids)}", n=len(a.seg_ids))
    start, end = _fmt_t(a.from_s or 0), _fmt_t(a.to_s or 0)
    return say("show.time_range", f"from {start} to {end}", start=start, end=end)


def _show_search(a: SearchArgs) -> str:      # the query is the model's own text: not shown
    return say("show.search", f"keyword search, up to {a.k}" + (f", {a.role} speech" if a.role else ""), k=a.k)


def _show_item_search(a: ItemSearchArgs) -> str:
    parts = [f"type {a.type}"] if a.type else []
    if a.knowledge_points:
        parts.append(f"{len(a.knowledge_points)} knowledge points")
    return say("show.item_search", "item bank" + (f": {', '.join(parts)}" if parts else "") + f", up to {a.k}", k=a.k)


def _show_generate(a: GenerateArgs) -> str:
    slots, numbers = _ids([s.id for s in a.slots]), question_numbers([s.id for s in a.slots])
    if a.feedback:
        return say("show.revise", f"rewrite {slots} following feedback", questions=numbers)
    return say("show.generate", f"write {slots} from {len(a.evidence)} segments", questions=numbers, n=len(a.evidence))


def builtin_tools() -> dict[str, ToolSpec]:
    specs = [
        ToolSpec("session_get_topics", "1.0.0",
                 "List the topics of the class session with their time ranges and first/last segment IDs.",
                 {"zh-CN": "读取课堂主题", "en-US": "Read session topics"}, _Args, None, "read", Cost(),
                 _get_topics, needs_types=(SESSION,), reads_pii=True, display=lambda a: say("show.all_topics", "all topics")),
        ToolSpec("session_get_summary", "1.0.0", "Read the summary of the class session.",
                 {"zh-CN": "读取课堂摘要", "en-US": "Read session summary"}, _Args, None, "read", Cost(),
                 _get_summary, needs_types=(SESSION,), display=lambda a: say("show.summary", "class summary")),
        ToolSpec("session_search_transcript", "1.0.0",
                 "Search the class transcript. Returns matching segments with IDs, times, speaker role and text.",
                 {"zh-CN": "检索课堂转写", "en-US": "Search transcript"}, SearchArgs, None, "read", Cost(),
                 _search, needs_types=(SESSION,), reads_pii=True, display=_show_search),
        ToolSpec("session_get_segments", "1.0.0",
                 "Read transcript segments: by topic_ids (e.g. [\"t3\", \"t5\"]; when they do not all fit, long "
                 "topics are sampled across their span), by seg_ids, or by a time range from_s..to_s in seconds. "
                 f"Returns up to about {READ_CHARS} characters.",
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
                 display=lambda a: say("show.validate", f"check {len(a.items)} questions",
                                                        n=len(a.items))),
    ]
    specs += material_tools()
    return {s.name: s for s in specs}
