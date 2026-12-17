# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import pytest

from edu_agents.testing import DryRun

SESSION = {"session": {"sc_session_id": "demo-math-7"}}
PARAMS = {"question_count": 4, "grade": 7}


@pytest.fixture
def backend() -> Iterator[Callable[..., DryRun]]:
    """Factory: ``backend(behaviour={...}, native_tools=False)`` -> a started DryRun."""
    opened: list[DryRun] = []

    def make(**kw: Any) -> DryRun:
        run = DryRun(**kw).__enter__()
        opened.append(run)
        return run

    yield make
    for run in opened:
        run.__exit__(None, None, None)


@pytest.fixture
def dry(backend: Callable[..., DryRun]) -> DryRun:
    return backend()
