# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""LLM provider for Smart Classroom's OpenAI-compatible ``/v1/chat/completions`` (contracts §7).

How SC's endpoint behaves, and what this provider does about it:

- **History.** SC's plain chat path keeps only the last user message; system messages and earlier
  turns are dropped. On Windows, requests with ``tools`` or ``tool_choice`` take the tool path,
  which renders the whole conversation. Linux SC has only the plain path and ignores both fields
  until it adds tool calling (SC change 1). So a request without tools is sent as one user message
  that carries the system text and the earlier turns, and ``tool_choice: "none"``; that works on
  both platforms. A request with tools is sent as it is: it is only made when SC does native tool
  calling, and that path keeps the history.
- **Length.** SC fills ``max_completion_tokens`` with a server default, which wins over the older
  ``max_tokens`` field, so the limit is sent as ``max_completion_tokens``.
- **Busy.** SC queues requests for its one model slot. A full queue, an admission timeout and memory
  pressure all return 503 with ``Retry-After``. The provider waits and retries, but never past the
  mission's deadline: a call that would start too late raises ``TimeLimitReached``, so the runtime
  can still hand over a draft.
- **Invalid tool call.** When the model's tool call fails SC's validation, SC returns 502
  ``tool_call_validation_failed``. That is the model's output, not an outage: the provider returns an
  empty result with ``finish_reason = "error"``, which the planner counts as an invalid output.
- **Native tools.** Unless the profile says so, one small forced tool call is sent the first time
  the capabilities are needed. A reply with ``tool_calls`` means native tool calling; a 400 saying
  the model does not support tools means the JSON protocol. Only a clear answer is cached.
- **Tool schemas.** SC checks tool parameters against a JSON Schema subset and returns 400 for any
  other keyword (``$schema``, ``$ref``/``$defs``, ``pattern``, ...). Tool schemas are sent in that
  subset: references are inlined and other keywords dropped; a ``pattern`` is kept as a hint in the
  description. This only loosens SC's own check; the runtime still validates against the full schema.
- **Proxy.** SC runs on this machine, so system proxy settings are ignored.
- **Attribution.** Calls carry ``x-sc-stage: edu_agents``, so SC's processing stats show them.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterator
from typing import Any

import httpx

from ..config import SC_LOCAL_URL, LLMProfile
from ..errors import InfrastructureError, TimeLimitReached
from . import ChatDelta, ChatRequest, ChatResult, LLMCapabilities, Unavailable

log = logging.getLogger(__name__)

STAGE_HEADER = {"x-sc-stage": "edu_agents"}
HEALTH_TTL_S = 5.0
# Windows takes about 2 s to refuse a connection to a closed local port; SC that is down must not
# make every /health and /agents request that slow.
HEALTH_CONNECT_S = 0.5
CONNECT_RETRIES = 2            # a refused connection is retried this often before the call fails
MAX_RETRY_AFTER_S = 30.0       # cap on one Retry-After wait
PROBE_TIMEOUT_S = 20.0         # the probe runs at startup and must not hold /health for long
PROBE_TOOL = {"type": "function", "function": {
    "name": "ping", "description": "Reply to a ping.", "parameters": {"type": "object", "properties": {}}}}


def _root(base_url: str) -> str:
    """``http://host:8000/v1`` -> ``http://host:8000`` (where SC serves ``/health``)."""
    url = base_url.rstrip("/")
    return url[: -len("/v1")] if url.endswith("/v1") else url


def flatten(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One user message with the system text and every turn, for SC's plain chat path.

    A conversation that is already a single user message is returned unchanged.
    """
    if len(messages) == 1 and messages[0].get("role") == "user":
        return messages
    parts = []
    for m in messages:
        text = m.get("content")
        if isinstance(text, list):   # OpenAI content parts: keep the text
            text = "\n".join(str(p.get("text") or "") for p in text if isinstance(p, dict))
        text = str(text or "").strip()
        if not text:
            continue
        role = m.get("role")
        if role == "assistant":
            text = f"[Your earlier reply]\n{text}"
        elif role == "tool":
            text = f"[Tool result]\n{text}"
        parts.append(text)
    return [{"role": "user", "content": "\n\n".join(parts)}]


# The JSON Schema keywords SC accepts in tool parameters (SC components/vlm/tool_calls.py).
SC_SCHEMA_KEYS = frozenset({
    "type", "properties", "required", "items", "enum", "const", "additionalProperties",
    "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "minLength", "maxLength",
    "minItems", "maxItems", "uniqueItems", "anyOf", "oneOf", "allOf", "nullable",
    "title", "description", "default", "examples", "format", "$comment", "deprecated",
})
_SUBSCHEMA_LISTS = ("anyOf", "oneOf", "allOf")
# SC rejects the whole reply on a broken limit, naming none for an optional field ("matches none of anyOf"),
# so the model repeats the call. Limits become a hint; edu-agents checks them and names the one broken.
_LIMIT_HINTS = {
    "minimum": "At least {}", "maximum": "At most {}", "exclusiveMinimum": "More than {}",
    "exclusiveMaximum": "Less than {}", "minLength": "At least {} characters", "maxLength": "At most {} characters",
    "minItems": "At least {} items", "maxItems": "At most {} items", "uniqueItems": "No repeated items",
}


def sc_schema(schema: Any, defs: dict[str, Any] | None = None, seen: tuple[str, ...] = ()) -> Any:
    """``schema`` in the subset SC accepts: ``$ref`` inlined, unsupported keywords dropped, limits and
    ``pattern`` turned into a hint in the description.

    A recursive reference becomes ``{}`` (any value), since SC cannot express it.
    """
    if not isinstance(schema, dict):
        return schema
    if defs is None:
        defs = {**schema.get("definitions", {}), **schema.get("$defs", {})}
    ref = schema.get("$ref")
    if isinstance(ref, str):
        name = ref.rsplit("/", 1)[-1]
        if name in seen or name not in defs:
            return {}
        inlined = sc_schema(defs[name], defs, (*seen, name))
        extra = sc_schema({k: v for k, v in schema.items() if k != "$ref"}, defs, seen)
        return {**inlined, **extra}
    out: dict[str, Any] = {}
    for key, value in schema.items():
        if key == "properties" and isinstance(value, dict):
            out[key] = {k: sc_schema(v, defs, seen) for k, v in value.items()}
        elif key in ("items", "additionalProperties") and isinstance(value, dict):
            out[key] = sc_schema(value, defs, seen)
        elif key in _SUBSCHEMA_LISTS and isinstance(value, list):
            out[key] = [sc_schema(v, defs, seen) for v in value]
        elif key in SC_SCHEMA_KEYS and key not in _LIMIT_HINTS:
            out[key] = value
    hints = [_LIMIT_HINTS[k].format(v) for k, v in schema.items() if k in _LIMIT_HINTS and v is not False]
    pattern = schema.get("pattern")
    if isinstance(pattern, str):
        hints.append(f"Must match the regular expression {pattern}")
    if hints:
        hint = "; ".join(hints)
        out["description"] = f"{out['description']} ({hint})" if out.get("description") else hint
    return out


def _sc_tool(tool: dict[str, Any]) -> dict[str, Any]:
    fn = tool.get("function")
    if not isinstance(fn, dict) or "parameters" not in fn:
        return tool
    return {**tool, "function": {**fn, "parameters": sc_schema(fn["parameters"])}}


def _error_text(resp: httpx.Response) -> tuple[str, str]:
    """(type, message) from an SC error body, whichever of its error shapes it uses."""
    try:
        body = resp.json()
    except ValueError:
        return "", resp.text[:300]
    err = body.get("error") if isinstance(body, dict) else None
    if isinstance(err, dict):
        return str(err.get("type") or ""), str(err.get("message") or "")[:300]
    if isinstance(err, str):
        return "", err[:300]
    if isinstance(body, dict) and "detail" in body:
        return str(body.get("reason") or ""), str(body["detail"])[:300]
    return "", resp.text[:300]


class SCOpenAIProvider:
    def __init__(self, profile: LLMProfile, transport: httpx.BaseTransport | None = None,
                 probe_at_start: bool = True):
        self.profile = profile
        self.base_url = profile.base_url or f"{SC_LOCAL_URL}/v1"   # Settings fills it from `sc`; tests may not
        self._client = httpx.Client(
            base_url=self.base_url.rstrip("/"), transport=transport, trust_env=False,
            timeout=httpx.Timeout(profile.timeout_s, connect=5.0), headers=STAGE_HEADER)
        self._health_client = httpx.Client(base_url=_root(self.base_url), transport=transport,
                                           trust_env=False, timeout=httpx.Timeout(2.0, connect=HEALTH_CONNECT_S))
        self._lock = threading.Lock()
        self._native: bool | None = profile.native_tools
        self._model = profile.model
        self._health: tuple[float, str | None] | None = None
        self.sleep = time.sleep         # replaced in tests
        if probe_at_start and self._native is None:
            threading.Thread(target=self._probe, name="sc-probe", daemon=True).start()

    # --- protocol ------------------------------------------------------------------------------
    def capabilities(self) -> LLMCapabilities:
        # No probe while SC is down: each try waits for the refused connection, and /health asks here.
        native = self._native if self._native is not None else (self._probe() if self.health() is None else True)
        p = self.profile
        return LLMCapabilities(bool(native), p.structured_output, False, p.max_context_tokens,
                               p.max_concurrency, self._model or "sc-text-gen")

    def health(self) -> str | None:
        now = time.monotonic()
        if self._health is not None and now - self._health[0] < HEALTH_TTL_S:
            return self._health[1]
        try:
            resp = self._health_client.get("/health")
            reason = None if resp.status_code == 200 else Unavailable(
                "sc_unhealthy", f"Smart Classroom health check returned {resp.status_code}")
        except httpx.HTTPError:
            reason = Unavailable("sc_unreachable", f"Smart Classroom is not reachable at {_root(self.base_url)}")
        self._health = (now, reason)
        return reason

    def stream(self, req: ChatRequest) -> Iterator[ChatDelta]:
        yield ChatDelta(self.chat(req).content)

    def chat(self, req: ChatRequest) -> ChatResult:
        body = self._body(req)
        t0 = time.monotonic()
        resp = self._post(body, req.deadline)
        if resp.status_code == 502 and _error_text(resp)[0] == "tool_call_validation_failed":
            reason = _error_text(resp)[1]
            log.warning("SC rejected the model's tool call: %s", reason)
            return ChatResult(content="", finish_reason="error", model=self._model, error=reason,
                              latency_ms=int((time.monotonic() - t0) * 1000))
        if resp.status_code != 200:
            kind, msg = _error_text(resp)
            raise InfrastructureError(f"Smart Classroom returned {resp.status_code}: {msg or kind}")
        return self._result(resp, t0)

    # --- request and reply ---------------------------------------------------------------------
    def _body(self, req: ChatRequest) -> dict[str, Any]:
        messages = req.messages if req.tools else flatten(req.messages)
        body: dict[str, Any] = {"messages": messages, "max_completion_tokens": req.max_tokens, "stream": False}
        if req.temperature is not None:
            body["temperature"] = req.temperature
        if req.enable_thinking is not None:
            body["enable_thinking"] = req.enable_thinking
        if req.tools:
            body["tools"] = [_sc_tool(t) for t in req.tools]
            body["tool_choice"] = req.tool_choice or "auto"
            if req.parallel_tool_calls is not None:
                body["parallel_tool_calls"] = req.parallel_tool_calls
        else:
            body["tool_choice"] = "none"      # SC's tool path keeps the system messages and the history
        if req.response_schema and self.profile.structured_output:
            body["response_format"] = {"type": "json_schema",
                                       "json_schema": {"name": "result", "schema": req.response_schema}}
        return body

    def _result(self, resp: httpx.Response, t0: float) -> ChatResult:
        try:
            data = resp.json()
            choice = data["choices"][0]
            msg = choice.get("message") or {}
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise InfrastructureError("Smart Classroom returned a reply that is not a chat completion") from exc
        if data.get("model"):
            self._model = str(data["model"])
        usage = data.get("usage") or {}
        return ChatResult(
            content=msg.get("content") or "",
            tool_calls=list(msg.get("tool_calls") or []),
            reasoning=msg.get("reasoning_content"),
            finish_reason=str(choice.get("finish_reason") or "stop"),
            usage={k: int(v) for k, v in usage.items() if k in ("prompt_tokens", "completion_tokens") and v is not None},
            model=self._model,
            latency_ms=int((time.monotonic() - t0) * 1000),
        )

    def _post(self, body: dict[str, Any], deadline: float | None) -> httpx.Response:
        """POST with retries for a refused connection and for SC being busy (503 / 429)."""
        refused = 0
        while True:
            if deadline is not None and time.monotonic() > deadline:
                raise TimeLimitReached("time limit reached before Smart Classroom accepted the call")
            try:
                resp = self._client.post("/chat/completions", json=body)
            except httpx.ConnectError as exc:
                refused += 1
                if refused > CONNECT_RETRIES:
                    raise InfrastructureError(
                        f"Smart Classroom is not reachable at {_root(self.base_url)}") from exc
                self._wait(float(refused), deadline)
                continue
            except httpx.TimeoutException as exc:
                # not retried: SC may still be generating, and a second request would queue behind it
                raise InfrastructureError(
                    f"Smart Classroom did not answer within {self.profile.timeout_s:.0f} s") from exc
            except httpx.HTTPError as exc:
                raise InfrastructureError(f"call to Smart Classroom failed: {type(exc).__name__}") from exc
            if resp.status_code not in (429, 503):
                return resp
            try:
                wait = float(resp.headers.get("retry-after") or 2)
            except ValueError:
                wait = 2.0
            log.info("Smart Classroom is busy (%s); retrying in %.0f s", resp.status_code, wait)
            self._wait(min(max(wait, 0.5), MAX_RETRY_AFTER_S), deadline)

    def _wait(self, seconds: float, deadline: float | None) -> None:
        if deadline is not None and time.monotonic() + seconds > deadline:
            raise TimeLimitReached("time limit reached while Smart Classroom was busy")
        self.sleep(seconds)

    # --- capability probe ----------------------------------------------------------------------
    def _probe(self) -> bool:
        """Whether SC's current model does native tool calling. Cached once the answer is clear."""
        with self._lock:
            if self._native is not None:
                return self._native
            body = {"messages": [{"role": "user", "content": "Call the ping tool."}], "tools": [PROBE_TOOL],
                    "tool_choice": "required", "max_completion_tokens": 32, "enable_thinking": False, "stream": False}
            try:
                resp = self._client.post("/chat/completions", json=body, timeout=PROBE_TIMEOUT_S)
            except httpx.HTTPError:
                return True   # SC is down or busy: no answer yet. Calls fail with InfrastructureError anyway.
            if resp.status_code == 200:
                try:
                    data = resp.json()
                    self._model = str(data.get("model") or self._model)
                    self._native = bool(data["choices"][0]["message"].get("tool_calls"))
                except (ValueError, KeyError, IndexError, TypeError):
                    self._native = False
            elif resp.status_code == 502:
                self._native = True    # the template renders tools; this one reply was just malformed
            elif resp.status_code == 400 and "tool" in _error_text(resp)[1].lower():
                self._native = False
            else:
                return True            # busy or unexpected: ask again next time
            log.info("Smart Classroom model %s: native tool calling %s", self._model or "?",
                     "yes" if self._native else "no (JSON protocol)")
            return self._native
