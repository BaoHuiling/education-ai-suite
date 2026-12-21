# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Generic material tools (contracts §4.5): ``material_query``, ``material_search``, ``material_read``.

They work on any type, over the mission's inputs only. The model names a material by its input
handle, ``<input>#<n>`` (``bank#2``), never by ID. Search and read return evidence references
with the chunk's locator, so what the model read can be cited.
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..models import EvidenceRef, Locator, Material
from ..retrieval import SearchFilters
from . import Cost, ToolContext, ToolResult, ToolSpec, failed

HANDLE = r"^[A-Za-z0-9_-]+#\d+$"
TEXT_MIME = ("text/", "application/json", "application/x-ndjson")


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _t(s: Any) -> str:
    s = int(float(s))
    return f"{s // 60:02d}:{s % 60:02d}"


def _where(loc: dict[str, Any]) -> str:
    """A locator as the model and the teacher read it."""
    kind = loc.get("kind")
    if kind == "range":
        span = f"{loc.get('start')}–{loc.get('end')}"
        return f"{span} {_t(loc['start_s'])}-{_t(loc['end_s'])}" if "start_s" in loc and "end_s" in loc else span
    if kind == "segment":
        return str(loc.get("seg_id", ""))
    if kind in ("page", "slide", "row"):
        return f"{kind} {loc.get(kind, '')}"
    if kind == "item":
        return f"item {loc.get('item_id', '')}"
    return ""


def _ref(m: Material, loc: dict[str, Any]) -> EvidenceRef:
    try:
        locator = Locator.model_validate(loc)
    except ValidationError:
        locator = Locator(kind="whole")
    return EvidenceRef(material_id=m.id, version=m.version, sha256=m.content_sha256, locator=locator)


def _inputs(ctx: ToolContext, types: list[str] | None = None) -> dict[str, Material]:
    out = {}
    for handle, ref in ctx.handles().items():
        m = ctx.store.get(ref)
        if not types or m.type in types:
            out[handle] = m
    return out


def _short(value: Any, limit: int = 60) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text if len(text) <= limit else text[:limit] + "…"


# --- material_query -----------------------------------------------------------------------------

class QueryArgs(_Args):
    type: str | None = Field(default=None, max_length=80)
    fields: dict[str, str | int | float | bool] = Field(default_factory=dict, max_length=8)
    k: int = Field(default=20, ge=1, le=50)


def _matches(m: Material, fields: dict[str, Any]) -> bool:
    for key, want in fields.items():
        have = m.fields.get(key)
        if isinstance(have, list) and want in have:
            continue
        if have != want:
            return False
    return True


def _query(ctx: ToolContext, args: QueryArgs) -> ToolResult:
    found = [(h, m) for h, m in _inputs(ctx, [args.type] if args.type else None).items() if _matches(m, args.fields)]
    if not found:
        return ToolResult(True, "no materials", "No input material matches.", {"materials": []}, progress=False)
    lines = []
    for h, m in found[: args.k]:
        shown = ", ".join(f"{k}={_short(v)}" for k, v in list(m.fields.items())[:8])
        lines.append(f"{h} · {m.type} · {m.title}" + (f" · {shown}" if shown else ""))
    more = f"\n… {len(found) - args.k} more" if len(found) > args.k else ""
    return ToolResult(True, f"{len(found)} materials", "\n".join(lines) + more,
                      {"materials": [h for h, _ in found[: args.k]], "total": len(found)})


# --- material_search ----------------------------------------------------------------------------

class SearchArgs(_Args):
    query: str = Field(min_length=1, max_length=200)
    types: list[str] = Field(default_factory=list, max_length=5)
    k: int = Field(default=5, ge=1, le=10)


def _search(ctx: ToolContext, args: SearchArgs) -> ToolResult:
    if ctx.retrieval is None:
        return failed("not_available", "search is not available")
    mats = _inputs(ctx, args.types or None)
    if not mats:
        return ToolResult(True, "no materials", "No input material of these types.", {"hits": []}, progress=False)
    by_key = {(m.id, m.version): (h, m) for h, m in mats.items()}
    hits, mode = ctx.retrieval.search(args.query, SearchFilters(refs=list(by_key), types=args.types or None,
                                                                school=next(iter(mats.values())).scope.school), args.k)
    if not hits:
        return ToolResult(True, "no matches", f"Nothing in the inputs matches {args.query!r}.", {"hits": [], "mode": mode},
                          progress=False)
    lines, refs, data = [], [], []
    for hit in hits:
        h, m = by_key[(hit.material_id, hit.version)]
        text = hit.text if len(hit.text) <= 300 else hit.text[:300] + "…"
        where = _where(hit.locator)
        lines.append(f"{h} {hit.chunk_id}{f' [{where}]' if where else ''}: {text}")
        refs.append(_ref(m, hit.locator))
        data.append({"material": h, "chunk_id": hit.chunk_id, "locator": hit.locator, "score": hit.score,
                     "matched": hit.matched})
    return ToolResult(True, f"{len(hits)} hits ({mode})", "\n".join(lines), {"hits": data, "mode": mode}, refs)


# --- material_read ------------------------------------------------------------------------------

class ReadArgs(_Args):
    material: str = Field(pattern=HANDLE)
    chunk_id: str | None = Field(default=None, max_length=40)
    part: str | None = Field(default=None, max_length=60)
    max_chars: int = Field(default=2000, ge=200, le=6000)


def _parts(m: Material) -> list[str]:
    return [f.role for f in m.files] + sorted(m.derived)


def _read_part(ctx: ToolContext, h: str, m: Material, args: ReadArgs) -> ToolResult:
    part = args.part or ""
    entry = m.file(part)
    if entry is not None:
        if not entry.mime.startswith(TEXT_MIME) and not entry.mime.endswith(("+json", "markdown")):
            return failed("not_text", f"{part} is {entry.mime}, not text")
        text = ctx.store.read_file(m.ref(), part).decode("utf-8", "replace")
    elif part in m.derived:
        text = json.dumps(ctx.store.read_derived(m.ref(), part), ensure_ascii=False)
    else:
        return failed("unknown_part", f"{h} has no part {part!r}; parts: {', '.join(_parts(m)) or 'none'}")
    more = len(text) - args.max_chars
    obs = text[: args.max_chars] + (f"\n… {more} more characters" if more > 0 else "")
    return ToolResult(True, f"{part}, {len(text)} chars", obs, {"material": h, "part": part, "chars": len(text)},
                      [_ref(m, {"kind": "whole"})])


def _read(ctx: ToolContext, args: ReadArgs) -> ToolResult:
    handles = ctx.handles()
    if args.material not in handles:
        return failed("unknown_material", f"no input {args.material}; inputs: {', '.join(handles) or 'none'}")
    m = ctx.store.get(handles[args.material])
    if args.part:
        return _read_part(ctx, args.material, m, args)
    chunks = ctx.retrieval.chunks(m.id, m.version) if ctx.retrieval is not None else []
    if not chunks:
        return failed("no_text", f"{args.material} has no indexed text; read a part: {', '.join(_parts(m)) or 'none'}")
    start = 0
    if args.chunk_id:
        ids = [c.chunk_id for c in chunks]
        if args.chunk_id not in ids:
            return failed("unknown_chunk", f"{args.material} has chunks {ids[0]}…{ids[-1]}")
        start = ids.index(args.chunk_id)
    lines, refs, used, n = [], [], 0, start
    while n < len(chunks):                    # whole chunks; only a first chunk longer than max_chars is cut
        c = chunks[n]
        if n > start and used + len(c.text) > args.max_chars:
            break
        text = c.text[: args.max_chars]
        where = _where(c.locator)
        lines.append(f"[{c.chunk_id}{f' {where}' if where else ''}]\n{text}")
        refs.append(_ref(m, c.locator))
        used += len(text)
        n += 1
    nxt = chunks[n].chunk_id if n < len(chunks) else None
    obs = "\n".join(lines) + (f"\n… more from chunk_id={nxt}" if nxt else "")
    return ToolResult(True, f"{n - start} chunks", obs, {"material": args.material, "next_chunk": nxt}, refs)


# --- declarations -------------------------------------------------------------------------------

def _show_query(a: QueryArgs) -> str:
    parts = ([a.type] if a.type else []) + [f"{k}={_short(v, 20)}" for k, v in a.fields.items()]
    return "inputs" + (f": {', '.join(parts)}" if parts else "")


def _show_search(a: SearchArgs) -> str:      # the query is the model's own text: not shown
    types = f" ({', '.join(a.types)})" if a.types else ""
    return f"search inputs{types}, up to {a.k}"


def _show_read(a: ReadArgs) -> str:
    return f"{a.material}" + (f" {a.part}" if a.part else f" from {a.chunk_id}" if a.chunk_id else "")


def material_tools() -> list[ToolSpec]:
    return [
        ToolSpec("material_query", "1.0.0",
                 "List the mission's input materials, optionally by type and field values (a list field matches "
                 "if it contains the value). Each has a handle such as bank#2 for material_read.",
                 {"zh-CN": "列出输入资料", "en-US": "List input materials"}, QueryArgs, None, "read", Cost(),
                 _query, display=_show_query),
        ToolSpec("material_search", "1.0.0",
                 "Search the text of the mission's input materials (keyword and semantic). Returns passages with "
                 "their material handle, chunk_id and location.",
                 {"zh-CN": "检索输入资料", "en-US": "Search input materials"}, SearchArgs, None, "read", Cost(),
                 _search, reads_pii=True, display=_show_search),
        ToolSpec("material_read", "1.0.0",
                 "Read an input material by handle: its text from chunk_id on (default the start), or one part "
                 "(a file or derived form) by name, up to max_chars.",
                 {"zh-CN": "阅读输入资料", "en-US": "Read input material"}, ReadArgs, None, "read", Cost(),
                 _read, reads_pii=True, max_observation=6500, display=_show_read),
    ]
