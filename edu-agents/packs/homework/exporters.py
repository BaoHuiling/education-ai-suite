# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Exporters of the homework pack: format -> callable(content, artifact, locale) -> (bytes, mime, ext)."""

from __future__ import annotations

from typing import Any

from edu_agents.pack_api import DOCX_MIME, DocxWriter

TYPE_LABEL = {
    "zh-CN": {"single_choice": "单选题", "multiple_choice": "多选题", "true_false": "判断题", "fill_blank": "填空题",
              "short_answer": "简答题"},
    "en-US": {"single_choice": "Single choice", "multiple_choice": "Multiple choice", "true_false": "True / false",
              "fill_blank": "Fill in the blank", "short_answer": "Short answer"},
}
TEXT = {
    "zh-CN": {"answers": "参考答案", "knowledge_point": "知识点", "explanation": "解析", "evidence": "课堂出处"},
    "en-US": {"answers": "Answer key", "knowledge_point": "Knowledge point", "explanation": "Explanation",
              "evidence": "From the class"},
}


GAP_S = 5     # segments closer than this read as one passage


def _clock(s: float) -> str:
    s = int(s)
    h, m = divmod(s // 60, 60)
    return f"{h}:{m:02d}:{s % 60:02d}" if h else f"{m:02d}:{s % 60:02d}"


def class_times(seg_ids: list[str], artifact: dict[str, Any]) -> str:
    """Cited segments as class time ranges, e.g. ``03:12-03:40, 10:05-10:20``. The times come from
    the artifact's evidence refs; a segment without one is shown by its id."""
    spans = {}
    for ref in artifact.get("evidence") or []:
        loc = ref.get("locator") or {}
        if loc.get("kind") == "segment" and "start_s" in loc and "end_s" in loc:
            spans[loc.get("seg_id")] = (float(loc["start_s"]), float(loc["end_s"]))
    known = sorted(spans[i] for i in seg_ids if i in spans)
    ranges: list[list[float]] = []
    for a, b in known:
        if ranges and a - ranges[-1][1] <= GAP_S:
            ranges[-1][1] = max(ranges[-1][1], b)
        else:
            ranges.append([a, b])
    return ", ".join([f"{_clock(a)}-{_clock(b)}" for a, b in ranges] + [i for i in seg_ids if i not in spans])


def to_markdown(content: dict[str, Any], artifact: dict[str, Any], locale: str) -> tuple[bytes, str, str]:
    loc = locale if locale in TEXT else "en-US"
    items = content.get("items", [])
    out = [f"# {artifact.get('title', '')}", ""]
    for n, it in enumerate(items, 1):
        out.append(f"**{n}. ({TYPE_LABEL[loc].get(it['type'], it['type'])})** {it['stem']}")
        out += [f"   - {o}" for o in it.get("options", [])]
        out.append("")
    out += [f"## {TEXT[loc]['answers']}", ""]
    for n, it in enumerate(items, 1):
        out.append(f"{n}. {it['answer']}")
        if it.get("knowledge_point"):
            out.append(f"   {TEXT[loc]['knowledge_point']}: {it['knowledge_point']}")
        if it.get("explanation"):
            out.append(f"   {TEXT[loc]['explanation']}: {it['explanation']}")
        if it.get("evidence"):
            out.append(f"   {TEXT[loc]['evidence']}: {class_times(it['evidence'], artifact)}")
    return ("\n".join(out) + "\n").encode("utf-8"), "text/markdown", "md"


def to_docx(content: dict[str, Any], artifact: dict[str, Any], locale: str) -> tuple[bytes, str, str]:
    """The same layout as the Markdown export, as a Word document a teacher can edit and print."""
    loc = locale if locale in TEXT else "en-US"
    items = content.get("items", [])
    doc = DocxWriter(loc)
    doc.heading(artifact.get("title", ""), level=0)
    for n, it in enumerate(items, 1):
        doc.paragraph(it["stem"], lead=f"{n}. ({TYPE_LABEL[loc].get(it['type'], it['type'])})")
        for o in it.get("options", []):
            doc.paragraph(str(o), indent=True)
    doc.heading(TEXT[loc]["answers"], level=1)
    for n, it in enumerate(items, 1):
        doc.paragraph(str(it["answer"]), lead=f"{n}.")
        if it.get("knowledge_point"):
            doc.paragraph(it["knowledge_point"], lead=f"{TEXT[loc]['knowledge_point']}:", indent=True)
        if it.get("explanation"):
            doc.paragraph(it["explanation"], lead=f"{TEXT[loc]['explanation']}:", indent=True)
        if it.get("evidence"):
            doc.paragraph(class_times(it["evidence"], artifact), lead=f"{TEXT[loc]['evidence']}:", indent=True)
    return doc.to_bytes(), DOCX_MIME, "docx"


EXPORTERS = {"md": to_markdown, "docx": to_docx}
