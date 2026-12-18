# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Rules the grammar cannot express: cross-field checks, normalisation, de-duplication."""

from __future__ import annotations

import re
from typing import Iterable, List, Sequence, Tuple

from .models import LessonPlanContent, SummaryContent


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", text or "")).strip().casefold()


def similar(a: str, b: str, threshold: int = 90) -> bool:
    """Near-duplicate test for two short texts."""
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    try:
        from rapidfuzz import fuzz

        return fuzz.token_sort_ratio(na, nb) >= threshold
    except ImportError:
        from difflib import SequenceMatcher

        return SequenceMatcher(None, na, nb).ratio() * 100 >= threshold


def dedupe_by(items: Sequence, key) -> Tuple[list, int]:
    kept: list = []
    for item in items:
        text = key(item)
        if not any(similar(text, key(other)) for other in kept):
            kept.append(item)
    return kept, len(items) - len(kept)


def keep_valid_refs(refs: Iterable[str], valid: set) -> List[str]:
    return [r for r in dict.fromkeys(refs or []) if r in valid]


# ---------------------------------------------------------------------------
# Lesson plan
# ---------------------------------------------------------------------------

# Post-lesson questions are fixed by the template, not written by the model.
REFLECTION_PROMPTS = {
    "en": (
        "Were the learning objectives achieved?",
        "Which concepts were difficult for students?",
        "How effective were the teaching methods?",
        "What improvements are required for the next session?",
    ),
    "zh": (
        "是否达成了学习目标？",
        "学生在哪些概念上感到困难？",
        "教学方法的效果如何？",
        "下一次课需要做哪些改进？",
    ),
}

def rescale_minutes(minutes: Sequence[int], total: int) -> List[int]:
    """Section minutes scaled so they sum to `total`, each at least 1."""
    if not minutes:
        return []
    count = len(minutes)
    total = max(total, count)
    weight = sum(max(1, m) for m in minutes)
    scaled = [max(1, round(max(1, m) * total / weight)) for m in minutes]
    diff = total - sum(scaled)
    order = sorted(range(count), key=lambda i: -scaled[i])
    index = 0
    while diff != 0:
        i = order[index % count]
        if diff > 0:
            scaled[i] += 1
            diff -= 1
        elif scaled[i] > 1:
            scaled[i] -= 1
            diff += 1
        index += 1
        if index > count * (abs(total) + 5):
            break
    return scaled


def build_lesson_plan(obj: dict, *, duration: int, valid_refs: set,
                      language: str = "en") -> Tuple[LessonPlanContent, List[str]]:
    warnings: List[str] = []
    sections = [s for s in obj.get("sections", []) if isinstance(s, dict)]
    if not sections:
        raise ValueError("the lesson plan has no sections")
    minutes = rescale_minutes([int(s.get("minutes", 1) or 1) for s in sections], duration)
    for section, value in zip(sections, minutes):
        section["minutes"] = value
        section["source_refs"] = keep_valid_refs(section.get("source_refs"), valid_refs)
    reflection = REFLECTION_PROMPTS.get(language, REFLECTION_PROMPTS["en"])
    plan = LessonPlanContent.model_validate(
        {**obj, "sections": sections, "duration_min": duration, "reflection": list(reflection)})
    if plan.sections[0].phase != "introduction":
        warnings.append("The plan does not open with an introduction.")
    if plan.sections[-1].phase != "closure":
        warnings.append("The plan does not end with a closure.")
    return plan, warnings


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------

def build_summary(obj: dict) -> SummaryContent:
    glossary, _ = dedupe_by(
        [g for g in obj.get("glossary", []) if isinstance(g, dict)],
        lambda g: str(g.get("term", "")),
    )
    return SummaryContent.model_validate({**obj, "glossary": glossary})
