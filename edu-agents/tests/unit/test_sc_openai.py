# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""The Smart Classroom LLM provider against a fake SC (httpx MockTransport).

The fake follows the SC rules the provider depends on (api/vlm_chat.py and components/vlm/tool_calls.py
in smart-classroom/Windows): every request uses the tool path, each assistant tool call is answered by
exactly one tool message, and busy / invalid-call / unsupported cases use SC's status codes.
"""

from __future__ import annotations

import json
import time
from typing import Any

import httpx
import jsonschema
import pytest
from pydantic import ValidationError

from edu_agents.config import LLMProfile
from edu_agents.errors import InfrastructureError, TimeLimitReached
from edu_agents.llm import ChatRequest, SerializedProvider
from edu_agents.llm.mock import MockLLM
from edu_agents.llm.sc_openai import SCOpenAIProvider, flatten, sc_schema
from edu_agents.testing import DryRun
from edu_agents.tools.builtin import SegmentsArgs
from edu_agents.util import schema_error

SESSION = {"session": {"sc_session_id": "demo-math-7"}}


def ok(content: str = "", tool_calls: list[dict[str, Any]] | None = None, **extra: Any) -> httpx.Response:
    msg: dict[str, Any] = {"role": "assistant", "content": content or None}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    msg.update(extra)
    return httpx.Response(200, json={
        "id": "x", "object": "chat.completion", "model": "Qwen3.5-9B-int4",
        "choices": [{"index": 0, "message": msg, "finish_reason": "tool_calls" if tool_calls else "stop"}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15}})


def provider(handler, **profile: Any) -> SCOpenAIProvider:
    p = SCOpenAIProvider(LLMProfile(**profile), transport=httpx.MockTransport(handler), probe_at_start=False)
    p.sleep = lambda s: None
    return p


# --- requests and replies --------------------------------------------------------------------------

def test_request_without_tools_still_uses_scs_tool_path() -> None:
    seen: list[httpx.Request] = []

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        return ok("hello")

    res = provider(handler, native_tools=True).chat(ChatRequest(
        messages=[{"role": "system", "content": "rules"}, {"role": "user", "content": "hi"}],
        max_tokens=700, temperature=0.2, enable_thinking=False))
    body = json.loads(seen[0].content)
    assert seen[0].url.path == "/v1/chat/completions"
    assert seen[0].headers["x-sc-stage"] == "edu_agents"
    assert body["tool_choice"] == "none" and "tools" not in body
    assert body["messages"] == [{"role": "user", "content": "rules\n\nhi"}]   # SC's plain path keeps one message
    assert body["max_completion_tokens"] == 700 and "max_tokens" not in body
    assert body["temperature"] == 0.2 and body["enable_thinking"] is False and body["stream"] is False
    assert res.content == "hello" and res.model == "Qwen3.5-9B-int4"
    assert res.usage == {"prompt_tokens": 12, "completion_tokens": 3}


def test_tool_request_and_reply() -> None:
    seen: list[dict[str, Any]] = []
    call = {"id": "call_1", "type": "function", "function": {"name": "f", "arguments": "{}"}}

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(json.loads(r.content))
        return ok(tool_calls=[call], reasoning_content="thinking")

    tools = [{"type": "function", "function": {"name": "f", "parameters": {"type": "object"}}}]
    res = provider(handler, native_tools=True).chat(ChatRequest(
        messages=[{"role": "user", "content": "x"}], tools=tools, tool_choice="required", parallel_tool_calls=True))
    assert seen[0]["tools"] == tools and seen[0]["tool_choice"] == "required" and seen[0]["parallel_tool_calls"] is True
    assert res.tool_calls == [call] and res.reasoning == "thinking" and res.finish_reason == "tool_calls"


def test_response_format_only_when_the_profile_allows_it() -> None:
    bodies: list[dict[str, Any]] = []

    def handler(r: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(r.content))
        return ok("{}")

    req = ChatRequest(messages=[{"role": "user", "content": "x"}], response_schema={"type": "object"})
    provider(handler, native_tools=True).chat(req)
    provider(handler, native_tools=True, structured_output=True).chat(req)
    assert "response_format" not in bodies[0]
    assert bodies[1]["response_format"]["json_schema"]["schema"] == {"type": "object"}


def test_flatten_keeps_every_turn_in_order() -> None:
    msgs = [{"role": "system", "content": "S"}, {"role": "user", "content": "U1"},
            {"role": "assistant", "content": "A1"}, {"role": "user", "content": [{"type": "text", "text": "U2"}]}]
    assert flatten(msgs) == [{"role": "user", "content": "S\n\nU1\n\n[Your earlier reply]\nA1\n\nU2"}]
    single = [{"role": "user", "content": "only"}]
    assert flatten(single) is single


# --- busy, errors, deadline ------------------------------------------------------------------------

def test_busy_sc_is_retried_after_its_retry_after() -> None:
    replies = [httpx.Response(503, headers={"Retry-After": "2"}, json={"detail": "Queue full (8)"}), ok("done")]
    p = provider(lambda r: replies.pop(0), native_tools=True)
    waits: list[float] = []
    p.sleep = waits.append
    assert p.chat(ChatRequest(messages=[{"role": "user", "content": "x"}])).content == "done"
    assert waits == [2.0]


def test_busy_sc_past_the_deadline_is_a_time_limit() -> None:
    p = provider(lambda r: httpx.Response(503, headers={"Retry-After": "5"}, json={"detail": "busy"}), native_tools=True)
    with pytest.raises(TimeLimitReached):
        p.chat(ChatRequest(messages=[{"role": "user", "content": "x"}], deadline=time.monotonic() + 1))


def test_invalid_tool_call_is_an_invalid_output_not_an_outage() -> None:
    p = provider(lambda r: httpx.Response(502, json={"error": {
        "message": "unterminated call", "type": "tool_call_validation_failed", "code": None}}), native_tools=True)
    res = p.chat(ChatRequest(messages=[{"role": "user", "content": "x"}], tools=[{"type": "function"}]))
    assert res.finish_reason == "error" and res.tool_calls == [] and res.content == ""


def test_rejected_request_is_an_infrastructure_error() -> None:
    p = provider(lambda r: httpx.Response(400, json={"error": "Invalid request: bad"}), native_tools=True)
    with pytest.raises(InfrastructureError, match="400"):
        p.chat(ChatRequest(messages=[{"role": "user", "content": "x"}]))


def test_refused_connection_is_retried_then_fails() -> None:
    attempts = []

    def handler(r: httpx.Request) -> httpx.Response:
        attempts.append(1)
        raise httpx.ConnectError("refused", request=r)

    with pytest.raises(InfrastructureError, match="not reachable"):
        provider(handler, native_tools=True).chat(ChatRequest(messages=[{"role": "user", "content": "x"}]))
    assert len(attempts) == 3


def test_read_timeout_is_not_retried() -> None:
    attempts = []

    def handler(r: httpx.Request) -> httpx.Response:
        attempts.append(1)
        raise httpx.ReadTimeout("slow", request=r)

    with pytest.raises(InfrastructureError, match="did not answer"):
        provider(handler, native_tools=True).chat(ChatRequest(messages=[{"role": "user", "content": "x"}]))
    assert len(attempts) == 1


# --- capability probe and health -------------------------------------------------------------------

def test_probe_detects_native_tool_calling() -> None:
    call = {"id": "call_1", "type": "function", "function": {"name": "ping", "arguments": "{}"}}
    probes = []

    def handler(r: httpx.Request) -> httpx.Response:
        if r.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        probes.append(json.loads(r.content))
        return ok(tool_calls=[call])

    p = provider(handler)
    assert p.capabilities().native_tools is True and p.capabilities().model == "Qwen3.5-9B-int4"
    assert len(probes) == 1 and probes[0]["tool_choice"] == "required"      # cached


def test_probe_detects_a_model_without_tool_calling() -> None:
    p = provider(lambda r: httpx.Response(200, json={"status": "ok"}) if r.url.path == "/health" else
                 httpx.Response(400, json={"error": {"message": "Phi-4 does not support tool calling",
                                                     "type": "invalid_request_error", "code": None}}))
    assert p.capabilities().native_tools is False


def test_probe_asks_again_when_sc_was_down() -> None:
    state = {"up": False}
    call = {"id": "c", "type": "function", "function": {"name": "ping", "arguments": "{}"}}

    def handler(r: httpx.Request) -> httpx.Response:
        if not state["up"]:
            raise httpx.ConnectError("refused", request=r)
        return ok(tool_calls=[call])

    p = provider(handler)
    p.capabilities()
    assert p._native is None                    # not cached while SC is down
    state["up"] = True
    p._health = None                            # the cached "down" has expired
    assert p.capabilities().native_tools is True and p._native is True


def test_no_probe_while_sc_is_down() -> None:
    paths = []

    def handler(r: httpx.Request) -> httpx.Response:
        paths.append(r.url.path)
        raise httpx.ConnectError("refused", request=r)

    p = provider(handler)
    for _ in range(3):
        p.capabilities()
    assert paths == ["/health"]                 # one health check, cached; no chat request


def test_health_uses_scs_health_endpoint() -> None:
    paths = []

    def handler(r: httpx.Request) -> httpx.Response:
        paths.append(r.url.path)
        return httpx.Response(200, json={"status": "ok"})

    p = provider(handler, native_tools=True)
    assert p.health() is None and p.health() is None
    assert paths == ["/health"]                 # cached for a few seconds

    down = provider(lambda r: (_ for _ in ()).throw(httpx.ConnectError("refused", request=r)), native_tools=True)
    why = down.health()
    assert "not reachable" in (why or "") and why.code == "sc_unreachable"
    starting = provider(lambda r: httpx.Response(503), native_tools=True)
    assert starting.health().code == "sc_unhealthy"


# --- a whole #106 mission over HTTP ----------------------------------------------------------------

# SC's accepted keywords, copied from SC's tool_calls.py on purpose (not imported from the provider).
SC_KEYS = {"type", "properties", "required", "items", "enum", "const", "additionalProperties",
           "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "minLength", "maxLength",
           "minItems", "maxItems", "uniqueItems", "anyOf", "oneOf", "allOf", "nullable",
           "title", "description", "default", "examples", "format", "$comment", "deprecated"}


LIMITS = {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "minLength", "maxLength",
          "minItems", "maxItems", "uniqueItems"}


def keywords(schema: Any) -> set[str]:
    """Every keyword used in ``schema`` and its subschemas."""
    if not isinstance(schema, dict):
        return set()
    found = set(schema)
    subs = list((schema.get("properties") or {}).values())
    subs += [schema[k] for k in ("items", "additionalProperties") if isinstance(schema.get(k), dict)]
    subs += [s for k in ("anyOf", "oneOf", "allOf") for s in schema.get(k) or []]
    for s in subs:
        found |= keywords(s)
    return found


def unsupported_keywords(schema: Any) -> set[str]:
    return keywords(schema) - SC_KEYS


def test_tool_schemas_are_sent_in_the_subset_sc_accepts() -> None:
    node = {"type": "object", "properties": {"id": {"type": "string", "pattern": "^q[0-9]+$"},
                                             "next": {"$ref": "#/$defs/Node"}}}
    schema = {"$schema": "https://json-schema.org/draft/2020-12/schema", "type": "object",
              "$defs": {"Node": node, "Slot": {"type": "object", "properties": {"n": {"type": "integer"}}}},
              "properties": {"slots": {"type": "array", "items": {"$ref": "#/$defs/Slot"}},
                             "root": {"$ref": "#/$defs/Node", "description": "the root"}}}
    out = sc_schema(schema)
    assert unsupported_keywords(out) == set()
    assert out["properties"]["slots"]["items"] == {"type": "object", "properties": {"n": {"type": "integer"}}}
    root = out["properties"]["root"]
    assert root["description"] == "the root"
    assert root["properties"]["id"] == {"type": "string", "description": "Must match the regular expression ^q[0-9]+$"}
    assert root["properties"]["next"] == {}      # a recursive reference stops at the first repeat


def test_limits_reach_sc_as_a_hint_and_are_checked_here() -> None:
    """SC would fail the whole reply without naming the limit; the executor's check names it."""
    out = sc_schema(SegmentsArgs.model_json_schema())
    assert not keywords(out) & LIMITS
    assert out["properties"]["seg_ids"]["anyOf"][0] == {"type": "array", "items": {"type": "string"},
                                                        "description": "At most 40 items"}
    assert out["properties"]["from_s"]["anyOf"][0] == {"type": "number", "description": "At least 0"}
    assert sc_schema({"type": "string", "maxLength": 5, "pattern": "^a", "description": "x"}) == {
        "type": "string", "description": "x (At most 5 characters; Must match the regular expression ^a)"}
    with pytest.raises(ValidationError, match="at most 40 items"):
        SegmentsArgs.model_validate({"seg_ids": [f"s{i:04d}" for i in range(41)]})
    plan = {"type": "object", "properties": {"evidence": {"type": "array", "maxItems": 8}}}
    errors = jsonschema.Draft202012Validator(plan).iter_errors({"evidence": [f"s{i}" for i in range(12)]})
    assert [schema_error(e) for e in errors] == ["evidence: at most 8 items, not 12"]


def test_the_planner_tools_reach_sc_without_unsupported_keywords() -> None:
    sc = FakeSC()
    with DryRun() as dry:
        inner = SCOpenAIProvider(LLMProfile(native_tools=True), transport=httpx.MockTransport(sc),
                                 probe_at_start=False)
        dry.services.providers["default"] = SerializedProvider(inner, 1)
        dry.run_to_end(dry.start("homework", SESSION, {"question_count": 2, "grade": 7}))
    planner = [b for b in sc.requests if b.get("tools")]
    assert planner and all(not unsupported_keywords(t["function"]["parameters"])
                           for b in planner for t in b["tools"])
    assert not any(keywords(t["function"]["parameters"]) & LIMITS for b in planner for t in b["tools"])


class FakeSC:
    """An OpenAI endpoint that answers with the mock LLM and behaves like SC.

    With tools it checks the tool-path rules (Windows). Without tools it keeps only the last user
    message, like the plain path both platforms have; so the mission only works if the provider
    put the system text and the earlier turns into that message.
    """

    def __init__(self, reject_tool_calls: int = 0) -> None:
        self.mock = MockLLM(LLMProfile(provider="mock"))
        self.requests: list[dict[str, Any]] = []
        self.reject_tool_calls = reject_tool_calls   # the first N tool-path replies fail SC's validation

    def __call__(self, r: httpx.Request) -> httpx.Response:
        if r.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        body = json.loads(r.content)
        self.requests.append(body)
        for i, t in enumerate(body.get("tools") or []):
            bad = unsupported_keywords(t["function"].get("parameters", {}))
            if bad:
                return httpx.Response(400, json={"error": {
                    "type": "invalid_request_error",
                    "message": f"tools[{i}]: unsupported JSON Schema keyword(s) {', '.join(sorted(bad))}"}})
        for i, m in enumerate(body["messages"]):
            if m["role"] == "assistant" and not m.get("content") and not m.get("tool_calls"):
                return httpx.Response(400, json={"error": {
                    "type": "invalid_request_error",
                    "message": f"messages[{i}]: assistant message needs content or tool_calls"}})
        if body.get("tools") and self.reject_tool_calls:
            self.reject_tool_calls -= 1
            return httpx.Response(502, json={"error": {
                "type": "tool_call_validation_failed",
                "message": "model produced invalid arguments: arguments.seg_ids: matches none of anyOf"}})
        if not body.get("tools"):
            last = next(m for m in reversed(body["messages"]) if m["role"] == "user")
            body = {**body, "messages": [last]}
        pending: set[str] = set()
        for m in body["messages"]:
            if m["role"] != "tool":
                assert not pending, f"tool calls {pending} have no tool result"
            if m["role"] == "assistant":
                pending = {c["id"] for c in m.get("tool_calls") or []}
            elif m["role"] == "tool":
                assert m["tool_call_id"] in pending
                pending.discard(m["tool_call_id"])
        text = "\n".join(str(m.get("content") or "") for m in body["messages"])
        if body.get("tools") or "Reply with exactly one JSON object" in text:
            role = "planner"
        elif "ITEMS:" in text:
            role = "critic"
        else:
            role = "writer"
        res = self.mock.chat(ChatRequest(messages=body["messages"], tools=body.get("tools"),
                                         tool_choice=body.get("tool_choice"), caller=f"m/{role}"))
        return ok(res.content, res.tool_calls)


@pytest.mark.parametrize("native", [True, False])
def test_a_homework_mission_runs_through_the_sc_provider(native: bool) -> None:
    sc = FakeSC()
    with DryRun() as dry:
        inner = SCOpenAIProvider(LLMProfile(native_tools=native), transport=httpx.MockTransport(sc),
                                 probe_at_start=False)
        dry.services.providers["default"] = SerializedProvider(inner, 1)
        m = dry.start("homework", SESSION, {"question_count": 3, "grade": 7})
        m = dry.run_to_end(m)
        assert m["status"] == "succeeded", m.get("outcome")
    assert any(b.get("tools") for b in sc.requests) is native
    assert all(b["messages"][0]["role"] == "system" for b in sc.requests if b.get("tools"))
    assert all(len(b["messages"]) == 1 for b in sc.requests if not b.get("tools"))


def test_the_planner_recovers_after_sc_rejects_a_tool_call() -> None:
    sc = FakeSC(reject_tool_calls=1)
    with DryRun() as dry:
        inner = SCOpenAIProvider(LLMProfile(native_tools=True), transport=httpx.MockTransport(sc),
                                 probe_at_start=False)
        dry.services.providers["default"] = SerializedProvider(inner, 1)
        m = dry.run_to_end(dry.start("homework", SESSION, {"question_count": 2, "grade": 7}))
        assert m["status"] == "succeeded", m.get("outcome")
    retry = next(b for b in sc.requests[1:] if b.get("tools"))
    note, status = retry["messages"][-2:]
    assert note["role"] == "user" and "arguments.seg_ids" in note["content"]
    assert status["content"].startswith("STATUS")
