# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

from typing import List, Literal, Optional

from pydantic import BaseModel, Field, model_validator

from components.content_gen.models import GenOptions, OutputKind


class SourceSpec(BaseModel):
    type: Literal["course", "text", "session"]
    course_id: Optional[str] = Field(None, max_length=64)
    session_id: Optional[str] = Field(None, max_length=128)
    text: Optional[str] = Field(None, max_length=1_000_000)
    name: Optional[str] = Field(None, max_length=120)

    @model_validator(mode="after")
    def _needs_its_field(self):
        required = {"course": "course_id", "session": "session_id", "text": "text"}[self.type]
        if not getattr(self, required):
            raise ValueError(f"source.{required} is required for a {self.type} source")
        return self


class JobRequest(BaseModel):
    source: SourceSpec
    outputs: List[OutputKind] = Field(min_length=1, max_length=2)
    options: GenOptions = Field(default_factory=GenOptions)
    instructions: Optional[str] = Field(None, max_length=1000)
    rebuild_outline: bool = False


class JobAccepted(BaseModel):
    job_id: str
    status: str
