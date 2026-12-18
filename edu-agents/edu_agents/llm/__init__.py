# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""LLM providers (contracts §7). All LLM calls go through :class:`LLMProvider`."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol

from ..config import LLMProfile
from ..errors import TimeLimitReached


@dataclass
class LLMCapabilities:
    native_tools: bool
    structured_output: bool
    streaming: bool
    max_context_tokens: int
    max_concurrency: int
    model: str

    def public(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ChatRequest:
    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]] | None = None
    tool_choice: str | dict[str, Any] | None = None
    parallel_tool_calls: bool | None = None
    response_schema: dict[str, Any] | None = None
    max_tokens: int = 1024
    temperature: float | None = None
    enable_thinking: bool | None = None
    caller: str = ""                     # "<mission_id>/<role>"
    deadline: float | None = None        # time.monotonic() after which the call must not start

    def digest_view(self) -> dict[str, Any]:
        d = asdict(self)
        d.pop("caller")
        d.pop("deadline")
        return d


@dataclass
class ChatResult:
    content: str
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    reasoning: str | None = None
    finish_reason: str = "stop"
    usage: dict[str, int] = field(default_factory=dict)
    model: str = ""
    latency_ms: int = 0
    error: str | None = None   # with finish_reason "error": why the output was rejected (no user data)


@dataclass
class ChatDelta:
    content: str


class Unavailable(str):
    """A ``health()`` reason with a stable code, so a UI can say what to do without parsing the text.

    Codes: ``sc_unreachable`` (nothing answers at SC's address: SC is not running), ``sc_unhealthy``
    (SC answers but is not ready). It is a ``str``, so callers that only show the reason are unchanged.
    """

    code: str

    def __new__(cls, code: str, reason: str) -> Unavailable:
        obj = super().__new__(cls, reason)
        obj.code = code
        return obj


class LLMProvider(Protocol):
    def capabilities(self) -> LLMCapabilities: ...
    def chat(self, req: ChatRequest) -> ChatResult: ...
    def stream(self, req: ChatRequest) -> Iterator[ChatDelta]: ...
    def health(self) -> str | None: ...  # None = ok, else the reason it is unavailable (maybe an Unavailable)


class SerializedProvider:
    """One in-flight request per profile (``max_concurrency``); further callers queue."""

    def __init__(self, inner: LLMProvider, max_concurrency: int):
        self.inner = inner
        self._sem = threading.Semaphore(max(1, max_concurrency))

    def capabilities(self) -> LLMCapabilities:
        return self.inner.capabilities()

    def chat(self, req: ChatRequest) -> ChatResult:
        with self._sem:
            # a call that waited in the queue past the deadline is not sent (SC serves one at a time)
            if req.deadline is not None and time.monotonic() > req.deadline:
                raise TimeLimitReached("time limit reached while waiting for the model")
            return self.inner.chat(req)

    def stream(self, req: ChatRequest) -> Iterator[ChatDelta]:
        with self._sem:
            yield from self.inner.stream(req)

    def health(self) -> str | None:
        return self.inner.health()


def make_provider(profile: LLMProfile) -> LLMProvider:
    if profile.provider == "mock":
        from .mock import MockLLM
        inner: LLMProvider = MockLLM(profile)
    else:
        from .sc_openai import SCOpenAIProvider
        inner = SCOpenAIProvider(profile)
    return SerializedProvider(inner, profile.max_concurrency)
