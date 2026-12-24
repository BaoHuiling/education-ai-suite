# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Step-log texts with a message code, so the reference UI can show them as sentences in the teacher's language.

The texts stay plain English strings: they also go to logs, to the model as feedback and into the mission state.
``say`` remembers the code and values of a text while a graph node runs; the node wrapper and the tool executor
look them up when they emit events. Values are IDs, counts and numbers only, never class text.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

_CODES: ContextVar[dict[str, dict[str, Any]] | None] = ContextVar("steplog_codes", default=None)


def say(code: str, text: str, **values: Any) -> str:
    """Return ``text``; within a node, also remember its message ``code`` and ``values`` for the step log."""
    codes = _CODES.get()
    if codes is not None:
        codes[text] = {"code": code, "values": values}
    return text


def coded(text: str) -> dict[str, Any] | None:
    """The message code and values ``say`` remembered for ``text`` in this node, if any."""
    codes = _CODES.get()
    return codes.get(text) if codes else None


def collected() -> dict[str, dict[str, Any]]:
    """Every text ``say`` remembered in this node, with its code and values."""
    return dict(_CODES.get() or {})


@contextmanager
def collecting() -> Iterator[None]:
    token = _CODES.set({})
    try:
        yield
    finally:
        _CODES.reset(token)


def question_numbers(slot_ids: Any) -> list[int | str]:
    """``["q1", "q02"]`` -> ``[1, 2]``; an ID without a number is kept as it is."""
    out: list[int | str] = []
    for s in slot_ids:
        m = re.search(r"\d+", str(s))
        out.append(int(m.group(0)) if m else str(s))
    return out
