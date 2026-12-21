# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

from .. import schemas, validators
from ..prompts import render
from .base import GenContext, Result, register


@register("summary")
def generate_summary(ctx: GenContext) -> Result:
    system = render("summary", ctx.language, instructions=ctx.instructions, audience=ctx.options.audience)

    def validate(obj: dict) -> dict:
        return validators.build_summary(obj).model_dump()

    content = ctx.llm.call(system, ctx.pack(reserve=2400), schemas.summary_schema(), validate, what="summary")
    return content, []
