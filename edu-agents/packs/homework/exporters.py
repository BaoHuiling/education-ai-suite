# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Exporters of the homework pack: format -> callable(content, artifact, locale) -> (bytes, mime, ext)."""

from __future__ import annotations

from typing import Any

TYPE_LABEL = {
    "zh-CN": {"single_choice": "单选题", "multiple_choice": "多选题", "true_false": "判断题", "fill_blank": "填空题",
              "short_answer": "简答题"},
    "en-US": {"single_choice": "Single choice", "multiple_choice": "Multiple choice", "true_false": "True / false",
              "fill_blank": "Fill in the blank", "short_answer": "Short answer"},
}
TEXT = {
    "zh-CN": {"answers": "参考答案", "explanation": "解析", "evidence": "课堂出处"},
    "en-US": {"answers": "Answer key", "explanation": "Explanation", "evidence": "From the class"},
}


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
        if it.get("explanation"):
            out.append(f"   {TEXT[loc]['explanation']}: {it['explanation']}")
        if it.get("evidence"):
            out.append(f"   {TEXT[loc]['evidence']}: {', '.join(it['evidence'])}")
    return ("\n".join(out) + "\n").encode("utf-8"), "text/markdown", "md"


EXPORTERS = {"md": to_markdown}
