# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from components.content_gen.models import GenOptions


class CourseCreate(BaseModel):
    title: str = Field("", max_length=200)
    language: Optional[Literal["en", "zh"]] = None
    audience: str = Field("", max_length=120)


class CourseUpdate(BaseModel):
    title: Optional[str] = Field(None, max_length=200)
    language: Optional[Literal["en", "zh"]] = None
    audience: Optional[str] = Field(None, max_length=120)


class OutputEdit(BaseModel):
    content: Dict[str, Any]
    base_revision: int = Field(ge=0)


class RegenerateRequest(BaseModel):
    instructions: Optional[str] = Field(None, max_length=1000)
    options: GenOptions = Field(default_factory=GenOptions)
