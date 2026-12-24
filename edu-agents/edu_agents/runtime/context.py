# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Run context (LangGraph ``context_schema``) and the ``ctx`` that node bodies and hooks receive."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from langgraph.config import get_config
from langgraph.errors import GraphBubbleUp
from pydantic import BaseModel, ValidationError

from ..errors import BudgetExhausted, HookError, InfrastructureError, InvalidEdit, PackError, TimeLimitReached
from ..llm import ChatRequest, ChatResult, LLMCapabilities
from ..models import EvidenceRef, Material, MaterialRef
from ..retrieval import ReadOnlyRetrieval
from ..steplog import coded
from ..tools import ReadOnlyStore, ToolContext, ToolResult
from ..tools.executor import ToolExecutor
from ..util import digest

if TYPE_CHECKING:
    from ..packs import Pack
    from ..services import Services

log = logging.getLogger(__name__)


class WallClock:
    """Running time of the current round. Waiting time is not counted (runtime §6.2)."""

    def __init__(self, used_s: float, limit_s: float):
        self.base = used_s
        self.limit = limit_s
        self.started = time.monotonic()

    def used(self) -> float:
        return self.base + (time.monotonic() - self.started)

    def exceeded(self) -> bool:
        return self.used() > self.limit

    def deadline(self) -> float:
        """The end of the round as a ``time.monotonic()`` value."""
        return self.started + (self.limit - self.base)

    def new_round(self, limit_s: float) -> None:
        self.base, self.limit, self.started = 0.0, limit_s, time.monotonic()


@dataclass
class MissionDeps:
    """Per-mission dependencies. Not checkpointed: the runner rebuilds them on every start, resume, retry."""

    mission_id: str
    pack: Pack
    services: Services
    wall: WallClock
    extra: dict[str, Any] = field(default_factory=dict)

    def emit(self, type_: str, data: dict[str, Any]) -> None:
        self.services.events.emit(self.mission_id, type_, data)

    def cancel_requested(self) -> bool:
        return self.services.missions.cancel_requested(self.mission_id)


class Scratch:
    """``mission_scratch``: full tool outputs, LLM responses and the call ledger (runtime §8.4)."""

    def __init__(self, services: Services, mission_id: str):
        self.services = services
        self.mission_id = mission_id

    def get(self, key: str) -> Any:
        return self.services.missions.scratch_get(self.mission_id, key)

    def put(self, key: str, kind: str, value: Any) -> None:
        self.services.missions.scratch_put(self.mission_id, key, kind, value)

    def count(self, kind: str) -> int:
        return self.services.missions.scratch_count(self.mission_id, kind)


class Ctx:
    """What a hook sees: plain values and a few capabilities. Never LangGraph objects."""

    def __init__(self, state: dict[str, Any], deps: MissionDeps, node: str):
        self.state = state
        self.deps = deps
        self.node = node
        self._seq = 0
        self.scratch = Scratch(deps.services, deps.mission_id)
        self.refs: list[dict[str, Any]] = []      # refs returned by tools this node called -> evidence_pool

    # --- values --------------------------------------------------------------------------------
    @property
    def mission_id(self) -> str:
        return self.deps.mission_id

    @property
    def manifest(self) -> Any:
        return self.deps.pack.manifest

    @property
    def locale(self) -> str:
        return self.state.get("locale", "zh-CN")

    @property
    def params(self) -> dict[str, Any]:
        return self.state.get("params", {})

    @property
    def goal(self) -> str | None:
        return self.state.get("goal")

    @property
    def answers(self) -> dict[str, Any]:
        return self.state.get("answers", {})

    @property
    def work(self) -> dict[str, Any]:
        return self.state.get("work", {})

    @property
    def plan(self) -> dict[str, Any] | None:
        return self.state.get("plan")

    @property
    def round(self) -> int:
        return self.state.get("budget", {}).get("round", 0)

    @property
    def inputs(self) -> dict[str, list[MaterialRef]]:
        return {k: [MaterialRef.model_validate(r) for r in v] for k, v in self.state.get("inputs", {}).items()}

    @property
    def evidence_pool(self) -> list[EvidenceRef]:
        return [EvidenceRef.model_validate(r) for r in self.state.get("evidence_pool", [])]

    @property
    def scripted_steps(self) -> list[str]:
        return list(self.manifest.planner.scripted_steps)

    @property
    def output_types(self) -> list[str]:
        return [o.type for o in self.manifest.outputs]

    def agent_title(self) -> str:
        t = self.manifest.title
        return t.get(self.locale) or next(iter(t.values()))

    # --- materials (read only) -------------------------------------------------------------------
    def materials(self, type_id: str) -> list[Material]:
        return self.tool_context().materials(type_id)

    def material(self, ref: MaterialRef) -> Material:
        return self.deps.services.store.get(ref)

    def read_file(self, ref: MaterialRef, role: str) -> bytes:
        return self.deps.services.store.read_file(ref, role)

    def read_derived(self, ref: MaterialRef, name: str) -> Any:
        return self.deps.services.store.read_derived(ref, name)

    # --- prompts and models ----------------------------------------------------------------------
    def prompt(self, name: str) -> str:
        return self.deps.pack.prompt(name, self.locale)

    def capabilities(self, role: str) -> LLMCapabilities:
        return self.deps.services.provider(self.manifest.role(role).profile).capabilities()

    def llm_limit(self) -> int:
        return int(self.state.get("budget", {}).get("llm_calls_limit", self.manifest.budget.llm_calls))

    def llm_used(self) -> int:
        return self.scratch.count("llm")

    def llm_left(self) -> int:
        return self.llm_limit() - self.llm_used()

    def chat(self, role: str, req: ChatRequest) -> ChatResult:
        """One LLM call: role defaults, call ledger (replay returns the stored reply), budget, ``llm.call``."""
        cfg = self.manifest.role(role)
        if req.temperature is None:
            req.temperature = cfg.temperature
        if req.enable_thinking is None:
            req.enable_thinking = cfg.enable_thinking
        req.caller = f"{self.mission_id}/{role}"
        self._seq += 1
        try:
            step = get_config().get("metadata", {}).get("langgraph_step", 0)
        except RuntimeError:
            step = 0
        key = f"llm:{step}:{self.node}:{self._seq}:{digest(req.digest_view())}"
        stored = self.scratch.get(key)
        if stored is not None:
            return ChatResult(**stored)
        if self.llm_left() <= 0:
            raise BudgetExhausted(f"no LLM calls left for {role}")
        if self.deps.wall.exceeded():
            raise TimeLimitReached(f"time limit reached before a {role} call")
        req.deadline = self.deps.wall.deadline()
        provider = self.deps.services.provider(cfg.profile)
        t0 = time.monotonic()
        res = provider.chat(req)          # InfrastructureError propagates: the mission fails, retryable
        res.latency_ms = res.latency_ms or int((time.monotonic() - t0) * 1000)
        self.scratch.put(key, "llm", res.__dict__)
        self.deps.emit("llm.call", {"role": role, "model": res.model, "usage": res.usage,
                                    "latency_ms": res.latency_ms, "finish_reason": res.finish_reason,
                                    "node": self.node})
        return res

    # --- tools -----------------------------------------------------------------------------------
    def tool_context(self) -> ToolContext:
        return ToolContext(mission_id=self.mission_id, locale=self.locale, params=self.params, inputs=self.inputs,
                           store=ReadOnlyStore(self.deps.services.store), llm=self.chat, prompt=self.prompt,
                           capabilities=self.capabilities, retrieval=ReadOnlyRetrieval(self.deps.services.retrieval))

    @property
    def tools(self) -> dict[str, Any]:
        """The core tools plus the pack's own tools (``tools.py``)."""
        return {**self.deps.services.tools, **self.deps.pack.tools}

    def executor(self, allow: set[str] | None = None) -> ToolExecutor:
        m = self.manifest
        if allow is None:
            allow = set(m.planner.scripted_steps) if self.node == "scripted_plan" else set(m.tools)
        return ToolExecutor(
            registry=self.tools, allow=allow & set(m.tools), ctx=self.tool_context(),
            emit=self.deps.emit, scratch=self.scratch, llm_calls_left=self.llm_left,
            external_allowed=self.deps.services.profile.privacy.external_tools == "on",
        )

    def call_tool(self, name: str, args: dict[str, Any] | None = None) -> ToolResult:
        result = self.executor().call(name, args or {})
        self.refs.extend(r.model_dump(mode="json") for r in result.refs)
        return result

    # --- hooks -----------------------------------------------------------------------------------
    def hook(self, name: str, *args: Any) -> Any:
        """Call a pack hook. Its exceptions become ``HookError``; LangGraph control flow, budget and
        infrastructure errors pass through."""
        try:
            return getattr(self.deps.pack.hooks, name)(*args)
        except (GraphBubbleUp, InfrastructureError, BudgetExhausted, HookError, InvalidEdit):
            raise
        except (ValidationError, PackError, Exception) as exc:  # noqa: B014 - spell out what is caught
            log.exception("hook %s of pack %s failed", name, self.deps.pack.id)
            raise HookError(f"hook {name} failed: {type(exc).__name__}") from exc

    def checked(self, value: Any, model: type[BaseModel], hook: str) -> Any:
        if isinstance(value, model):
            return value
        try:
            return model.model_validate(value)
        except ValidationError as exc:
            raise HookError(f"hook {hook} returned an invalid {model.__name__}") from exc

    def log(self, message: str, level: str = "info") -> None:
        msg = coded(message)
        self.deps.emit("log", {"level": level, "message": message[:500], **({"msg": msg} if msg else {})})
