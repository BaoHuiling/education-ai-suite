# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""JSON schemas handed to the decoder as grammars, one per model call.

They are written out rather than derived from the pydantic models: the decoder
takes plain, reference-free schemas, and the grammar only needs to guarantee
the shape the model must write. Cross-field rules live in validators.py.
"""

from __future__ import annotations

import json
from typing import List, Optional

LESSON_PHASES = ["introduction", "concept_introduction", "guided_learning", "application", "closure"]

OUTLINE_MIN_TOPICS = 5
OUTLINE_MAX_TOPICS = 12


def _str(min_len: int = 1, max_len: Optional[int] = None) -> dict:
    schema: dict = {"type": "string", "minLength": min_len}
    if max_len:
        schema["maxLength"] = max_len
    return schema


def _int(minimum: int, maximum: int) -> dict:
    return {"type": "integer", "minimum": minimum, "maximum": maximum}


def _arr(item: dict, min_items: int = 0, max_items: Optional[int] = None) -> dict:
    schema: dict = {"type": "array", "items": item, "minItems": min_items}
    if max_items is not None:
        schema["maxItems"] = max_items
    return schema


def _obj(properties: dict, required: Optional[List[str]] = None) -> dict:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties) if required is None else required,
        "additionalProperties": False,
    }


def _dump(schema: dict) -> str:
    return json.dumps(schema)


# ---------------------------------------------------------------------------
# Outline
# ---------------------------------------------------------------------------

def _topic_props(with_refs: bool) -> dict:
    props = {
        "title": _str(1, 120),
        "summary": _str(1, 600),
        "key_points": _arr(_str(1, 300), 2, 6),
        "keywords": _arr(_str(1, 60), 2, 6),
    }
    if with_refs:
        props["source_refs"] = _arr(_str(1, 80), 0, 8)
    return props


def outline_schema(min_topics: int = OUTLINE_MIN_TOPICS) -> str:
    """Whole outline from material that fits one call."""
    return _dump(_obj({
        "title": _str(1, 160),
        "subject": _str(1, 80),
        "learning_objectives": _arr(_str(1, 300), 2, 6),
        "topics": _arr(_obj(_topic_props(True)), min(min_topics, OUTLINE_MAX_TOPICS), OUTLINE_MAX_TOPICS),
    }))


def outline_map_schema() -> str:
    """Topics of one passage, when the material is split across calls."""
    return _dump(_obj({
        "title": _str(1, 160),
        "topics": _arr(_obj(_topic_props(True)), 1, 6),
    }))


def outline_reduce_schema(n_inputs: int) -> str:
    """Merge numbered passage topics into the final outline."""
    merged = dict(_topic_props(False))
    merged["from"] = _arr(_int(1, max(1, n_inputs)), 1, 12)
    return _dump(_obj({
        "title": _str(1, 160),
        "subject": _str(1, 80),
        "learning_objectives": _arr(_str(1, 300), 2, 6),
        "topics": _arr(_obj(merged), 1, OUTLINE_MAX_TOPICS),
    }))


# ---------------------------------------------------------------------------
# Outputs
# ---------------------------------------------------------------------------

def summary_schema() -> str:
    return _dump(_obj({
        "overview": _str(1, 2000),
        "key_points": _arr(_str(1, 300), 3, 10),
        "glossary": _arr(_obj({"term": _str(1, 120), "definition": _str(1, 400)}), 0, 12),
    }))


def lesson_plan_schema() -> str:
    section = _obj({
        "phase": {"type": "string", "enum": LESSON_PHASES},
        "minutes": _int(1, 240),
        "title": _str(1, 160),
        "objective": _str(1, 300),
        "teacher_activity": _str(1, 900),
        "student_activity": _str(1, 600),
        "source_refs": _arr(_str(1, 80), 0, 6),
    })
    return _dump(_obj({
        "title": _str(1, 160),
        "subject": _str(0, 80),
        "grade": _str(0, 80),
        "textbook": _str(0, 160),
        "unit": _str(0, 160),
        "teaching_mode": _str(0, 80),
        "curriculum": _obj({
            "alignment": _str(1, 400),
            "competencies": _str(1, 400),
            "learning_domain": _str(1, 300),
            "interdisciplinary": _str(1, 300),
        }),
        "learner": _obj({
            "prior_knowledge": _str(1, 400),
            "readiness": _str(1, 400),
            "needs": _str(1, 400),
            "engagement": _str(1, 400),
        }),
        "objectives": _arr(_str(1, 300), 2, 5),
        "teaching_focus": _str(1, 400),
        "teaching_challenges": _str(1, 400),
        "key_concepts": _arr(_obj({"topic": _str(1, 120), "concepts": _str(1, 400)}), 2, 6),
        "resources": _arr(_str(1, 200), 2, 8),
        "sections": _arr(section, 5, 5),
        "engagement_activities": _arr(_str(1, 250), 3, 6),
        "assessment": _obj({
            "formative": _str(1, 500),
            "summative": _str(1, 500),
            "criteria": _str(1, 500),
        }),
        "expected_outcomes": _arr(_str(1, 250), 3, 5),
        "homework": _obj({
            "core_assignment": _str(1, 500),
            "extension_activity": _str(1, 500),
            "additional_resources": _str(1, 400),
        }),
        "board_plan": _arr(_str(1, 250), 3, 6),
    }))

