# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Key-topic extraction: one call when the material fits, map-reduce when it does not."""

from __future__ import annotations

import logging
from typing import Callable, List, Optional, Sequence, Tuple

from . import schemas
from .context import Budget, Passage, passage_line, passages_of, refs_by_overlap, total_tokens
from .ingest import estimate_tokens
from .llm import JsonLLM
from .models import Material, Outline, Topic
from .prompts import block, render

logger = logging.getLogger(__name__)

# Tokens held back for the instructions and the model's answer.
_SINGLE_RESERVE = 2600
_MAP_RESERVE = 2300
_REDUCE_RESERVE = 2600

MAX_TOPICS = schemas.OUTLINE_MAX_TOPICS

Progress = Callable[..., None]  # (stage, detail="")


def _min_topics(tokens: int) -> int:
    """Short material cannot support many distinct topics; do not force padding."""
    if tokens < 600:
        return 2
    if tokens < 2500:
        return 3
    return schemas.OUTLINE_MIN_TOPICS


def _clean_list(values, limit: int) -> List[str]:
    out: List[str] = []
    for value in values or []:
        text = str(value).strip()
        if text and text not in out:
            out.append(text)
    return out[:limit]


def _topic_from(raw: dict, valid_tags: set) -> Topic:
    title = str(raw.get("title", "")).strip()
    if not title:
        raise ValueError("a topic has no title")
    refs = [r for r in _clean_list(raw.get("source_refs"), 8) if r in valid_tags]
    return Topic(
        id="",
        title=title[:120],
        summary=str(raw.get("summary", "")).strip(),
        key_points=_clean_list(raw.get("key_points"), 6),
        keywords=_clean_list(raw.get("keywords"), 6),
        source_refs=refs,
    )


def _finish(topics: List[Topic], passages: Sequence[Passage]) -> List[Topic]:
    """Number the topics and make sure each one cites something real."""
    done: List[Topic] = []
    kept = topics[:MAX_TOPICS]
    for index, topic in enumerate(kept, start=1):
        refs = topic.source_refs or refs_by_overlap(topic, passages)
        if not refs and passages:
            # Topics follow the material's order, so position is a better guess than nothing.
            refs = [passages[min(len(passages) - 1, (index - 1) * len(passages) // len(kept))].tag]
        done.append(topic.model_copy(update={"id": f"t{index}", "source_refs": refs}))
    return done


def extract_outline(
    llm: JsonLLM,
    materials: Sequence[Material],
    *,
    language: str,
    budget: Budget,
    audience: str = "",
    on_progress: Optional[Progress] = None,
) -> Tuple[Outline, List[str]]:
    """Outline and warnings. Raises `GenerationError` when the model cannot produce one."""
    from utils.text_chunker import chunk_lines  # lazy: pulls in model path helpers

    note = on_progress or (lambda *_args: None)
    note("prepare")
    passages = passages_of(materials)
    if not passages:
        raise ValueError("no material text to analyse")
    tag_set = {p.tag for p in passages}
    lines = [passage_line(p) for p in passages]
    chunks = chunk_lines(
        lines,
        budget_tokens=budget.prompt_tokens,
        overlap_lines=0,
        reserve_tokens=_SINGLE_RESERVE,
        stage_reserve_tokens=_MAP_RESERVE,
        label="topic chunk",
    )

    if len(chunks) <= 1:
        note("analyse")
        outline = _single_pass(llm, lines, passages, tag_set, language, audience)
        return outline, []

    mapped: List[Topic] = []
    first_title = ""
    for chunk in chunks:
        note("analyse", f"{chunk.index + 1}/{chunk.total}")
        title, topics = _map_pass(llm, chunk.text, tag_set, language, audience, chunk.index + 1, chunk.total)
        first_title = first_title or title
        mapped += topics
    note("merge", f"{len(chunks)}")
    return _reduce_pass(llm, mapped, passages, first_title, language, audience)


def _single_pass(llm, lines, passages, tag_set, language, audience) -> Outline:
    min_topics = _min_topics(total_tokens(passages))
    system = render("outline", language, audience=audience, min_topics=min_topics)
    user = block("material", "\n".join(lines))

    def validate(obj: dict) -> Outline:
        topics = [_topic_from(t, tag_set) for t in obj.get("topics", []) if isinstance(t, dict)]
        if len(topics) < min(min_topics, 2):
            raise ValueError("too few topics")
        return Outline(
            title=str(obj.get("title", "")).strip()[:160],
            subject=str(obj.get("subject", "")).strip()[:80],
            learning_objectives=_clean_list(obj.get("learning_objectives"), 6),
            topics=_finish(topics, passages),
        )

    return llm.call(system, user, schemas.outline_schema(min_topics), validate, what="outline")


def _map_pass(llm, text, tag_set, language, audience, number, total) -> Tuple[str, List[Topic]]:
    system = render("outline_map", language, audience=audience)
    user = f"Part {number} of {total}.\n" + block("material", text)

    def validate(obj: dict):
        topics = [_topic_from(t, tag_set) for t in obj.get("topics", []) if isinstance(t, dict)]
        if not topics:
            raise ValueError("no topics")
        return str(obj.get("title", "")).strip(), topics

    return llm.call(system, user, schemas.outline_map_schema(), validate, what=f"outline part {number}")


def _numbered(topics: Sequence[Topic], points: int) -> str:
    lines = []
    for number, topic in enumerate(topics, start=1):
        lines.append(f"{number}. {topic.title}: {topic.summary}")
        lines += [f"   - {p}" for p in topic.key_points[:points]]
    return "\n".join(lines)


def _reduce_pass(llm, mapped, passages, first_title, language, audience) -> Tuple[Outline, List[str]]:
    # A very long document yields many part topics; fewer points keep the merge inside one call.
    points = 4
    while points > 1 and estimate_tokens(_numbered(mapped, points)) > 9000:
        points -= 1
    system = render("outline_reduce", language, audience=audience)
    user = block("material", _numbered(mapped, points))

    def validate(obj: dict) -> Outline:
        groups = [g for g in obj.get("topics", []) if isinstance(g, dict)]
        topics: List[Topic] = []
        for group in groups:
            base = _topic_from({**group, "source_refs": []}, set())
            indexes = [i for i in group.get("from", []) if isinstance(i, int) and 1 <= i <= len(mapped)]
            refs: List[str] = []
            for i in indexes:
                refs += [r for r in mapped[i - 1].source_refs if r not in refs]
            topics.append(base.model_copy(update={"source_refs": refs[:12]}))
        if not topics:
            raise ValueError("no topics")
        return Outline(
            title=str(obj.get("title", "")).strip()[:160] or first_title,
            subject=str(obj.get("subject", "")).strip()[:80],
            learning_objectives=_clean_list(obj.get("learning_objectives"), 6),
            topics=_finish(topics, passages),
        )

    try:
        outline = llm.call(system, user, schemas.outline_reduce_schema(len(mapped)), validate, what="outline merge")
        return outline, []
    except Exception as exc:  # noqa: BLE001
        from .errors import JobCancelled

        if isinstance(exc, JobCancelled):
            raise
        logger.warning("Topic merge failed (%s); using the topics of each part in order.", exc)
        step = max(1, -(-len(mapped) // MAX_TOPICS))
        fallback = Outline(title=first_title, topics=_finish(mapped[::step], passages))
        return fallback, ["Topics were not merged by the model; they follow the order of the material."]
