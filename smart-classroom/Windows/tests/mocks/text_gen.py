# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""A stand-in for TextGenHandler that answers the content-generation schemas."""

from __future__ import annotations

import itertools
import json
import re
from typing import Callable, Dict, Optional

_TAG = re.compile(r"\[(m\d+:[A-Za-z]+-?\d+)\]")


class FakeTextGen:
    """Dispatches on the JSON schema the engine sends; `overrides` replaces an answer by kind."""

    def __init__(self, overrides: Optional[Dict[str, Callable]] = None) -> None:
        self.calls: list = []
        self.overrides = overrides or {}
        self._counter = itertools.count(1)

    @staticmethod
    def kind_of(schema: dict) -> str:
        props = schema.get("properties", {})
        if "overview" in props:
            return "summary"
        if "sections" in props:
            return "lesson_plan"
        if "topics" in props:
            item = props["topics"]["items"]["properties"]
            if "from" in item:
                return "outline_reduce"
            return "outline" if "learning_objectives" in props else "outline_map"
        return "unknown"

    def generate(self, prompt=None, *, messages=None, json_schema=None, **kwargs):
        schema = json.loads(json_schema) if json_schema else {}
        kind = self.kind_of(schema)
        user = "\n".join(m["content"] for m in messages if m["role"] == "user")
        self.calls.append({"kind": kind, "messages": messages, "kwargs": kwargs, "schema": schema})
        if kind in self.overrides:
            return self.overrides[kind](schema, user, len([c for c in self.calls if c["kind"] == kind]))
        return json.dumps(getattr(self, f"_{kind}")(schema, user))

    # -- canned answers -----------------------------------------------------

    def _topics(self, schema, user, count: int, with_refs: bool = True):
        tags = _TAG.findall(user)
        topics = []
        for i in range(count):
            topic = {
                "title": f"Topic {next(self._counter)}",
                "summary": "A summary of the topic.",
                "key_points": ["First point", "Second point", "Third point"],
                "keywords": ["alpha", "beta"],
            }
            if with_refs:
                topic["source_refs"] = tags[i:i + 1] + ["m9:p99"]   # one real tag and one invented
            topics.append(topic)
        return topics

    def _outline(self, schema, user):
        minimum = schema["properties"]["topics"]["minItems"]
        return {"title": "Photosynthesis", "subject": "Biology",
                "learning_objectives": ["Students will be able to explain it.", "Students will be able to draw it."],
                "topics": self._topics(schema, user, max(minimum, 3))}

    def _outline_map(self, schema, user):
        return {"title": "Part", "topics": self._topics(schema, user, 2)}

    def _outline_reduce(self, schema, user):
        n = len(re.findall(r"^\d+\. ", user, re.M))
        merged = [dict(t, **{"from": [i + 1]}) for i, t in enumerate(self._topics(schema, user, min(n, 4), False))]
        return {"title": "Merged lesson", "subject": "Science",
                "learning_objectives": ["Students will be able to merge.", "Students will be able to split."],
                "topics": merged}

    def _summary(self, schema, user):
        return {"overview": "An overview.", "key_points": ["a", "b", "c"],
                "glossary": [{"term": "Term", "definition": "Definition"}, {"term": "term", "definition": "Again"}]}

    def _lesson_plan(self, schema, user):
        tag = (_TAG.findall(user) or ["m1:p1"])[0]
        phases = ["introduction", "concept_introduction", "guided_learning", "application", "closure"]
        return {"title": "Lesson", "subject": "Biology", "grade": "", "textbook": "", "unit": "", "teaching_mode": "Interactive",
                "curriculum": {"alignment": "A", "competencies": "B", "learning_domain": "C", "interdisciplinary": "D"},
                "learner": {"prior_knowledge": "A", "readiness": "B", "needs": "C", "engagement": "D"},
                "objectives": ["Do it", "Know it"], "teaching_focus": "Focus", "teaching_challenges": "Hard part",
                "key_concepts": [{"topic": "T1", "concepts": "c1"}, {"topic": "T2", "concepts": "c2"}],
                "resources": ["Board", "Slides"],
                "sections": [{"phase": p, "minutes": 10, "title": p.title(), "objective": "Aim", "teacher_activity": "Teach",
                              "student_activity": "Learn", "source_refs": [tag, "m7:p7"]} for p in phases],
                "engagement_activities": ["Pairs", "Quiz", "Build"],
                "assessment": {"formative": "Exit ticket", "summative": "Test", "criteria": "Rubric"},
                "expected_outcomes": ["Knows", "Explains", "Applies"],
                "homework": {"core_assignment": "Read more", "extension_activity": "Research", "additional_resources": "Book"},
                "board_plan": ["Title", "Definition", "Diagram"]}
