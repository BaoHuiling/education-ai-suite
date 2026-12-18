# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

from .. import schemas, validators
from ..prompts import render
from .base import GenContext, Result, register


@register("lesson_plan")
def generate_lesson_plan(ctx: GenContext) -> Result:
    duration = ctx.options.lesson.duration_min
    system = render("lesson_plan", ctx.language, instructions=ctx.instructions,
                    audience=ctx.options.audience, duration=duration)
    warnings: list = []

    def validate(obj: dict) -> dict:
        plan, found = validators.build_lesson_plan(obj, duration=duration, valid_refs=ctx.valid_tags,
                                                   language=ctx.language)
        warnings[:] = found
        return plan.model_dump()

    content = ctx.llm.call(system, ctx.pack(reserve=6500), schemas.lesson_plan_schema(), validate,
                           what="lesson plan", max_new_tokens=6000)
    return content, warnings
