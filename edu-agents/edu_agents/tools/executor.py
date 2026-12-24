# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Tool executor (contracts §4.3). Every call, from the planner or from a node, passes this gate."""

from __future__ import annotations

import concurrent.futures
import contextvars
import json
import logging
from collections.abc import Callable
from typing import Any

from pydantic import ValidationError

from ..errors import BudgetExhausted, InfrastructureError
from ..steplog import coded, say
from ..util import digest, new_id
from . import ToolContext, ToolResult, ToolSpec, failed

log = logging.getLogger(__name__)
_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="tool")


class ToolExecutor:
    """Bound to one mission and one node. ``allow`` is the set of tools this caller may use."""

    def __init__(self, *, registry: dict[str, ToolSpec], allow: set[str], ctx: ToolContext,
                 emit: Callable[[str, dict[str, Any]], None], scratch: Any,
                 llm_calls_left: Callable[[], int], external_allowed: bool = False):
        self.registry = registry
        self.allow = allow
        self.ctx = ctx
        self.emit = emit
        self.scratch = scratch
        self.llm_calls_left = llm_calls_left
        self.external_allowed = external_allowed

    def offered(self, side_effects: tuple[str, ...] = ("read",)) -> list[ToolSpec]:
        """Tools to offer the planner: allowlisted, of the given side effects, and available now."""
        out = []
        for name in sorted(self.allow):
            spec = self.registry.get(name)
            if spec and spec.side_effect in side_effects and self._unavailable(spec) is None:
                out.append(spec)
        return out

    def _unavailable(self, spec: ToolSpec) -> str | None:
        if spec.needs_types and not any(self.ctx.materials(t) for t in spec.needs_types):
            return f"no input of type {', '.join(spec.needs_types)}"
        return spec.available(self.ctx)

    def call(self, name: str, args: dict[str, Any] | str | None, *, call_id: str | None = None) -> ToolResult:
        call_id = call_id or new_id("call")
        if isinstance(args, str):
            try:
                args = json.loads(args or "{}")
            except json.JSONDecodeError:
                return self._finish(name, call_id, "-", failed("invalid_args", "arguments are not valid JSON"))
        args = args or {}
        args_digest = digest({"tool": name, "args": args})
        display = self._display(name, args)
        msg = coded(display)
        self.emit("tool.called", {"tool": name, "call_id": call_id, "args_digest": args_digest, "display": display,
                                  **({"display_msg": msg} if msg else {})})

        # 1. allowlist and availability
        spec = self.registry.get(name)
        if spec is None or name not in self.allow:
            return self._finish(name, call_id, args_digest, failed("tool_not_allowed", f"{name} is not offered"))
        if (why := self._unavailable(spec)) is not None:
            return self._finish(name, call_id, args_digest, failed("tool_unavailable", why))
        if spec.side_effect == "external" and not self.external_allowed:
            return self._finish(name, call_id, args_digest, failed("external_disabled", "external tools are off"))
        # 2. arguments
        try:
            parsed = spec.args.model_validate(args)
        except ValidationError as exc:
            msg = "; ".join(f"{'.'.join(map(str, e['loc'])) or 'args'}: {e['msg']}" for e in exc.errors()[:5])
            return self._finish(name, call_id, args_digest, failed("invalid_args", msg))
        # 3. precondition
        if (why := spec.precondition(self.ctx, parsed)) is not None:
            return self._finish(name, call_id, args_digest, failed("precondition_failed", why))
        # 4. budget: a model tool reserves its worst case
        if spec.cost.llm_calls and self.llm_calls_left() < spec.cost.llm_calls:
            raise BudgetExhausted(f"{name} needs {spec.cost.llm_calls} LLM calls")
        # 5. duplicates (read and compute only: a teacher's "regenerate" must call the model again)
        cache_key = f"tool:{name}:{args_digest}"
        if spec.side_effect in ("read", "compute") and spec.idempotent:
            cached = self.scratch.get(cache_key)
            if cached is not None:
                result = ToolResult.from_public(cached)
                result.progress = False
                result.summary = say("tool.repeat", f"{result.summary} (repeat)")
                return self._finish(name, call_id, args_digest, result)
        # 6. run with a timeout; a tool exception becomes an observation, infrastructure errors propagate
        try:
            if spec.side_effect == "model":
                result = spec.run(self.ctx, parsed)    # bounded by the provider's own timeout
            else:
                # the copied context shares the node's step-log codes with the worker thread
                result = _POOL.submit(contextvars.copy_context().run, spec.run, self.ctx, parsed).result(
                    timeout=spec.timeout_s)
        except (InfrastructureError, BudgetExhausted):
            raise
        except concurrent.futures.TimeoutError:
            result = failed("tool_timeout", f"{name} did not finish in {spec.timeout_s:.0f} s", retryable=True)
        except Exception as exc:  # noqa: BLE001 - tool bugs must not crash the mission
            log.exception("tool %s failed", name)
            result = failed("tool_failed", type(exc).__name__)
        if len(result.observation) > spec.max_observation:
            result.observation = result.observation[: spec.max_observation - 20] + "\n…(truncated)"
        if result.ok and spec.side_effect in ("read", "compute") and spec.idempotent:
            self.scratch.put(cache_key, "tool", result.public())
        return self._finish(name, call_id, args_digest, result)

    def _display(self, name: str, args: dict[str, Any]) -> str:
        spec = self.registry.get(name)
        if spec is None:
            return ""
        try:
            return str(spec.display(spec.args.model_validate(args)))[:200]
        except Exception:  # noqa: BLE001 - invalid arguments are reported by the call itself
            return ""

    def _finish(self, name: str, call_id: str, args_digest: str, result: ToolResult) -> ToolResult:
        msg = coded(result.summary)
        self.emit("tool.result", {
            "tool": name, "call_id": call_id, "ok": result.ok, "summary": result.summary,
            **({"summary_msg": msg} if msg else {}),
            "refs": [r.model_dump(mode="json") for r in result.refs[:20]],
            "error": {"code": result.error.code} if result.error else None,
        })
        return result
