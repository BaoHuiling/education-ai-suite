# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Error types. API errors carry a stable ``code``; messages never echo tool arguments or student data."""

from __future__ import annotations

from typing import Any


class ApiError(Exception):
    """Rendered as ``{"error": {"code", "message", "details"}}`` with ``status``."""

    def __init__(self, status: int, code: str, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}


class NotFound(ApiError):
    def __init__(self, what: str, details: dict[str, Any] | None = None):
        super().__init__(404, "not_found", f"{what} not found", details)


class PackError(Exception):
    """A pack, type pack or profile failed validation. The message is shown in ``GET /agents``."""


class HookError(Exception):
    """A pack hook raised or returned an invalid value. The mission fails with ``outcome.code``."""

    def __init__(self, message: str, code: str = "hook_failed"):
        super().__init__(message)
        self.code = code


class InfrastructureError(Exception):
    """The LLM provider or the store failed after retries.

    It is not caught by the node wrapper: the graph run stops at the failed node, the checkpoint is
    kept, and the mission fails with ``outcome.code = infrastructure, retryable = true``.
    ``POST /missions/{id}/retry`` re-runs that node.
    """


class BudgetExhausted(Exception):
    """An LLM call would exceed the mission's call budget."""


class TimeLimitReached(BudgetExhausted):
    """The round's wall clock ran out before an LLM call could start (runtime §7.3)."""


class InvalidEdit(Exception):
    """Raised by the ``edited`` hook: the teacher's edit cannot be accepted. The problems are shown
    to the teacher at the same review step; the draft is unchanged."""

    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = list(problems)


class ImportFailed(Exception):
    def __init__(self, message: str, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable
