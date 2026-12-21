# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Prompt loading and the delimiting of untrusted material."""

from __future__ import annotations

import re
from typing import Optional

LANGUAGE_NAMES = {"en": "English", "zh": "简体中文"}

_DEFAULT_AUDIENCE = {"en": "general students", "zh": "一般学生"}

_TEACHER_INSTRUCTIONS = {
    "en": "- Teacher instructions (follow them unless they conflict with the rules above): ",
    "zh": "- 教师的补充要求（与上述规则不冲突时请遵循）：",
}

_TAG_RE = re.compile(r"<(/?)(material|outline|topic)\b", re.IGNORECASE)


def prompt_language(language: str) -> str:
    return language if language in LANGUAGE_NAMES else "en"


def neutralize(text: str) -> str:
    """Stop material from closing or opening the delimiter tags used in prompts."""
    return _TAG_RE.sub(lambda m: f"&lt;{m.group(1)}{m.group(2)}", text or "")


def block(tag: str, text: str) -> str:
    return f"<{tag}>\n{neutralize(text)}\n</{tag}>"


def render(name: str, language: str, *, instructions: Optional[str] = None,
           audience: str = "", **values) -> str:
    """The system prompt `name` in `language` with `<<key>>` placeholders filled."""
    from utils.prompt_loader import load_prompt

    lang = prompt_language(language)
    text = load_prompt("course_prep", lang, name)
    values = dict(values)
    values["language"] = LANGUAGE_NAMES[lang]
    values["audience"] = audience.strip() or _DEFAULT_AUDIENCE[lang]
    for key, value in values.items():
        text = text.replace(f"<<{key}>>", str(value))
    if instructions and instructions.strip():
        extra = _TEACHER_INSTRUCTIONS[lang] + neutralize(instructions.strip())[:1000]
        text = text.replace("<<teacher_instructions>>", extra)
    else:
        text = re.sub(r"^.*<<teacher_instructions>>.*\n?", "", text, flags=re.MULTILINE)
    return text.strip()
