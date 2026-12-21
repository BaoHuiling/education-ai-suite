# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Referenced passages and the token-budgeted grounding text sent with each call."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence

from .ingest import estimate_tokens
from .models import Material, Outline, Topic
from .prompts import block

_WORD_RE = re.compile(r"[a-z0-9]{3,}", re.IGNORECASE)
_CJK_RE = re.compile(r"[\u3400-\u9fff]+")

DEFAULT_PROMPT_TOKENS = 6000


@dataclass(frozen=True)
class Passage:
    tag: str            # "m1:p3": material alias + section ref
    text: str
    filename: str
    ref: str
    tokens: int


@dataclass(frozen=True)
class Budget:
    """Tokens one call may hold: prompt, material and answer together."""

    prompt_tokens: int = DEFAULT_PROMPT_TOKENS

    def usable(self, reserve: int) -> int:
        # The reserve may take at most half, so a tight budget still leaves room for content.
        return max(1, self.prompt_tokens - min(max(0, reserve), self.prompt_tokens // 2))


def resolve_budget() -> Budget:
    """From models.text_gen.chunking, as the summarizer does; a conservative default if unreadable."""
    try:
        from utils.config_loader import config
        from utils.text_chunker import budget_from_config

        text_gen = config.models.text_gen
        return Budget(int(budget_from_config(getattr(text_gen, "chunking", None), str(text_gen.device))))
    except Exception:
        return Budget()


def alias(index: int) -> str:
    return f"m{index + 1}"


def passages_of(materials: Sequence[Material]) -> List[Passage]:
    out: List[Passage] = []
    for index, material in enumerate(materials):
        for section in material.sections:
            out.append(Passage(
                tag=f"{alias(index)}:{section.ref}",
                text=section.text,
                filename=material.filename,
                ref=section.ref,
                tokens=estimate_tokens(section.text) + 6,
            ))
    return out


def passage_line(passage: Passage) -> str:
    return f"[{passage.tag}] {passage.text}"


def source_labels(materials: Sequence[Material]) -> Dict[str, str]:
    """Tag -> readable source ("photosynthesis.pptx slide 3") for exports and the UI."""
    labels: Dict[str, str] = {}
    for p in passages_of(materials):
        labels[p.tag] = f"{p.filename} {_ref_words(p.ref)}"
    return labels


def _ref_words(ref: str) -> str:
    if ref.startswith("p") and ref[1:].isdigit():
        return f"page {ref[1:]}"
    if ref.startswith("s") and ref[1:].isdigit():
        return f"slide {ref[1:]}"
    return ref


def outline_text(outline: Outline) -> str:
    lines: List[str] = []
    if outline.title:
        lines.append(f"Title: {outline.title}")
    if outline.subject:
        lines.append(f"Subject: {outline.subject}")
    if outline.learning_objectives:
        lines.append("Objectives:")
        lines += [f"- {o}" for o in outline.learning_objectives]
    for topic in outline.topics:
        lines.append(f"\nTopic {topic.id}: {topic.title}")
        if topic.summary:
            lines.append(topic.summary)
        lines += [f"- {p}" for p in topic.key_points]
    return "\n".join(lines)


def _terms(text: str) -> set:
    terms = {w.lower() for w in _WORD_RE.findall(text)}
    for run in _CJK_RE.findall(text):
        terms.update(run[i:i + 2] for i in range(max(1, len(run) - 1)))
    return terms


def refs_by_overlap(topic: Topic, passages: Iterable[Passage], limit: int = 3) -> List[str]:
    """The passages sharing the most terms with a topic; used when the model gave no valid refs."""
    wanted = _terms(" ".join([topic.title, " ".join(topic.keywords), " ".join(topic.key_points)]))
    if not wanted:
        return []
    scored = []
    for passage in passages:
        score = len(wanted & _terms(passage.text))
        if score:
            scored.append((score, passage.tag))
    scored.sort(key=lambda item: -item[0])
    return [tag for _, tag in scored[:limit]]


def total_tokens(passages: Iterable[Passage]) -> int:
    return sum(p.tokens for p in passages)


def trim_to_tokens(text: str, tokens: int) -> str:
    if estimate_tokens(text) <= tokens:
        return text
    cut = max(1, int(len(text) * tokens / max(1, estimate_tokens(text))))
    return text[:cut].rstrip() + " ..."


def _fit(passages: List[Passage], allowance: int) -> List[str]:
    lines: List[str] = []
    used = 0
    for p in passages:
        remaining = allowance - used
        if remaining <= 40:
            break
        line = passage_line(p)
        if p.tokens > remaining:
            line = trim_to_tokens(line, remaining)
            used = allowance
        else:
            used += p.tokens
        lines.append(line)
    return lines


def build_pack(
    outline: Outline,
    materials: Sequence[Material],
    budget: Budget,
    reserve_tokens: int,
    *,
    topic: Optional[Topic] = None,
) -> str:
    """Outline plus source text, fitted to the budget.

    Everything goes in when it fits. Otherwise each topic gets an equal share and
    contributes the passages it cites, which keeps a 200-page deck within one call.
    """
    passages = passages_of(materials)
    by_tag = {p.tag: p for p in passages}
    outline_block = outline_text(outline if topic is None else Outline(
        title=outline.title, subject=outline.subject,
        learning_objectives=outline.learning_objectives, topics=[topic]))
    usable = budget.usable(reserve_tokens) - estimate_tokens(outline_block) - 20
    usable = max(usable, 200)

    if topic is None and total_tokens(passages) <= usable:
        chosen = [passage_line(p) for p in passages]
    else:
        topics = [topic] if topic is not None else list(outline.topics)
        allowance = max(120, usable // max(1, len(topics)))
        seen: set = set()
        chosen = []
        for t in topics:
            tags = [tag for tag in t.source_refs if tag in by_tag] or refs_by_overlap(t, passages)
            picked = [by_tag[tag] for tag in tags if tag not in seen]
            seen.update(p.tag for p in picked)
            chosen += _fit(picked, allowance)

    return f"{block('outline', outline_block)}\n\n{block('material', chr(10).join(chosen))}"
