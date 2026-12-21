# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from ..context import Budget, build_pack, passages_of
from ..llm import JsonLLM
from ..models import GenOptions, Material, Outline, Topic

#: What a generator returns: the content to store, and warnings for the teacher.
Result = Tuple[dict, List[str]]


@dataclass
class GenContext:
    llm: JsonLLM
    outline: Outline
    materials: Sequence[Material]
    options: GenOptions
    language: str
    budget: Budget
    instructions: Optional[str] = None
    _tags: Optional[set] = field(default=None, repr=False)

    @property
    def valid_tags(self) -> set:
        if self._tags is None:
            self._tags = {p.tag for p in passages_of(self.materials)}
        return self._tags

    def pack(self, reserve: int, topic: Optional[Topic] = None) -> str:
        return build_pack(self.outline, self.materials, self.budget, reserve, topic=topic)


Generator = Callable[[GenContext], Result]

GENERATORS: Dict[str, Generator] = {}


def register(kind: str):
    def wrap(fn: Generator) -> Generator:
        GENERATORS[kind] = fn
        return fn

    return wrap
