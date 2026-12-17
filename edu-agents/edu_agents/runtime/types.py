# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Plain values that hooks receive and return. Hooks never see LangGraph objects."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..models import EvidenceRef, MaterialRef


class MissionRequest(BaseModel):
    """``POST /missions`` body (contracts §2.2)."""

    model_config = ConfigDict(extra="forbid")
    agent: str
    inputs: dict[str, Any] = Field(default_factory=dict)
    params: dict[str, Any] = Field(default_factory=dict)
    goal: str | None = Field(default=None, max_length=2000)
    locale: Literal["zh-CN", "en-US"] | None = None
    idempotency_key: str | None = Field(default=None, max_length=128)
    review_plan: bool = False        # ask for plan review when the pack's plan_review is "optional"


class Start(BaseModel):
    """``intake`` result: the pack's initial working state and the goal it will use."""

    work: dict[str, Any] = Field(default_factory=dict)
    goal: str | None = None


class Need(BaseModel):
    """Something ``ensure`` found missing. Fixable needs open an ``input_request``; others stop the mission."""

    id: str
    prompt: dict[str, str]
    fixable: bool = True
    payload_schema: dict[str, Any] = Field(default_factory=lambda: {"type": "string", "minLength": 1})


class WorkRequest(BaseModel):
    reason: Literal["plan", "rewrite", "teacher_revise", "teacher_regenerate"] = "plan"
    targets: list[str] = Field(default_factory=list)          # empty = all targets of the plan
    feedback: dict[str, str] = Field(default_factory=dict)


class WorkItem(BaseModel):
    id: str
    targets: list[str]                                        # e.g. question slots written by this call
    payload: dict[str, Any] = Field(default_factory=dict)


class WorkResult(BaseModel):
    item_id: str
    outputs: dict[str, dict[str, Any]] = Field(default_factory=dict)   # target id -> output
    problems: dict[str, list[str]] = Field(default_factory=dict)        # target id -> problems found while writing


class Candidate(BaseModel):
    content: dict[str, Any]
    targets: list[str] = Field(default_factory=list)          # what the teacher can revise, in order
    evidence: list[EvidenceRef] = Field(default_factory=list)


class Critique(BaseModel):
    items: dict[str, list[str]] = Field(default_factory=dict)   # target id -> problems (rewrite these)
    general: list[str] = Field(default_factory=list)            # problems with the plan as a whole
    warnings: list[str] = Field(default_factory=list)           # shown to the teacher, no action

    def clean(self) -> bool:
        return not self.items and not self.general

    def merged(self, other: Critique) -> Critique:
        items = {k: list(v) for k, v in self.items.items()}
        for k, v in other.items.items():
            items.setdefault(k, []).extend(v)
        return Critique(items=items, general=self.general + other.general, warnings=self.warnings + other.warnings)


class ArtifactDraft(BaseModel):
    """What ``artifact`` returns: the draft saved for review. The runtime adds source, review and version."""

    type: str
    title: str
    fields: dict[str, Any] = Field(default_factory=dict)
    content: dict[str, Any]                                   # stored as the "content" JSON file
    evidence: list[EvidenceRef] = Field(default_factory=list)


Inputs = dict[str, list[MaterialRef]]
