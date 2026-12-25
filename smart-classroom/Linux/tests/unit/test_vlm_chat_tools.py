# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""``POST /v1/chat/completions`` with tools: forwarded whole to OVMS (fake handler), in-process refused."""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import vlm_chat
from components.vlm.text_gen_handle import TextGenHandler
from components.vlm.text_gen_ovms import OvmsRequestRejected

PING = {"type": "function", "function": {"name": "ping", "parameters": {"type": "object", "properties": {}}}}
OVMS_REPLY = {
    "object": "chat.completion",
    "created": 1,
    "model": "Qwen/Qwen3.5-9B",
    "choices": [{
        "index": 0,
        "finish_reason": "tool_calls",
        "message": {"role": "assistant", "content": "", "tool_calls": [{
            "id": "F7NOcA7Zl", "type": "function",
            "function": {"name": "ping", "arguments": "{}"}}]},
    }],
    "usage": {"prompt_tokens": 258, "completion_tokens": 16, "total_tokens": 274},
}


class FakeHandler:
    def __init__(self, reply=None, error=None):
        self.reply, self.error = reply, error
        self.requests, self.prompts = [], []

    def chat_completion(self, request):
        self.requests.append(request)
        if self.error:
            raise self.error
        return dict(self.reply)

    def generate(self, prompt, **kwargs):
        self.prompts.append(prompt)
        return "plain answer"


@pytest.fixture
def client_for(monkeypatch):
    def make(handler):
        monkeypatch.setattr(vlm_chat, "ModelManager",
                            SimpleNamespace(instance=lambda: SimpleNamespace(text_gen=lambda: handler)))
        app = FastAPI()
        app.include_router(vlm_chat.router)
        return TestClient(app)
    return make


def test_tools_request_forwards_whole_conversation_and_returns_tool_calls(client_for):
    handler = FakeHandler(reply=OVMS_REPLY)
    messages = [
        {"role": "system", "content": "plan"},
        {"role": "user", "content": "start"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "ping", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "pong"},
        {"role": "user", "content": "go on"},
    ]
    resp = client_for(handler).post("/v1/chat/completions", json={
        "model": "anything", "messages": messages, "tools": [PING], "tool_choice": "required",
        "parallel_tool_calls": True, "max_completion_tokens": 900, "enable_thinking": False,
        "stream": False, "x_unknown": 1,
    })

    assert resp.status_code == 200
    body = resp.json()
    assert body["choices"][0]["message"]["tool_calls"] == OVMS_REPLY["choices"][0]["message"]["tool_calls"]
    assert body["choices"][0]["finish_reason"] == "tool_calls"
    assert body["id"]
    assert handler.requests == [{
        "messages": messages, "tools": [PING], "tool_choice": "required", "parallel_tool_calls": True,
        "max_completion_tokens": 900, "temperature": 0.0, "chat_template_kwargs": {"enable_thinking": False},
    }]


def test_client_temperature_is_kept_and_greedy_is_the_default(client_for):
    handler = FakeHandler(reply=OVMS_REPLY)
    client = client_for(handler)
    for extra in ({}, {"temperature": 0.7}):
        client.post("/v1/chat/completions",
                    json={"messages": [{"role": "user", "content": "x"}], "tools": [PING], **extra})
    assert [r["temperature"] for r in handler.requests] == [0.0, 0.7]


def test_explicit_chat_template_kwargs_win_over_enable_thinking(client_for):
    handler = FakeHandler(reply=OVMS_REPLY)
    client_for(handler).post("/v1/chat/completions", json={
        "messages": [{"role": "user", "content": "x"}], "tools": [PING], "enable_thinking": False,
        "chat_template_kwargs": {"enable_thinking": True, "other": 1},
    })
    assert handler.requests[0]["chat_template_kwargs"] == {"enable_thinking": True, "other": 1}


@pytest.mark.parametrize("extra", [
    {"tool_choice": "none"},
    {"messages": [{"role": "user", "content": "x"},
                  {"role": "assistant", "content": None, "tool_calls": [
                      {"id": "c1", "type": "function", "function": {"name": "ping", "arguments": "{}"}}]},
                  {"role": "tool", "tool_call_id": "c1", "content": "pong"}]},
])
def test_tool_choice_or_tool_turns_alone_take_the_tools_path(client_for, extra):
    handler = FakeHandler(reply=OVMS_REPLY)
    resp = client_for(handler).post("/v1/chat/completions",
                                    json={"messages": [{"role": "user", "content": "x"}], **extra})
    assert resp.status_code == 200
    assert len(handler.requests) == 1 and not handler.prompts


def test_request_without_tools_keeps_the_plain_path(client_for):
    handler = FakeHandler(reply=OVMS_REPLY)
    resp = client_for(handler).post("/v1/chat/completions", json={"messages": [
        {"role": "system", "content": "sys"}, {"role": "user", "content": "last question"}]})

    assert resp.status_code == 200
    assert resp.json()["choices"][0]["message"]["content"] == "plain answer"
    assert handler.prompts == ["last question"] and not handler.requests


def test_ovms_rejection_is_passed_back_in_openai_error_shape(client_for):
    handler = FakeHandler(error=OvmsRequestRejected(400, "tool_choice is not a valid JSON object or string"))
    resp = client_for(handler).post("/v1/chat/completions", json={
        "messages": [{"role": "user", "content": "x"}], "tools": [PING], "tool_choice": 3})

    assert resp.status_code == 400
    assert resp.json() == {"error": {"message": "tool_choice is not a valid JSON object or string",
                                     "type": "invalid_request_error", "code": None}}


def test_streaming_with_tools_is_refused(client_for):
    handler = FakeHandler(reply=OVMS_REPLY)
    resp = client_for(handler).post("/v1/chat/completions", json={
        "messages": [{"role": "user", "content": "x"}], "tools": [PING], "stream": True})
    assert resp.status_code == 400
    assert "streaming" in resp.json()["error"]["message"]
    assert not handler.requests


def test_in_process_provider_refuses_tools_naming_ovms_without_loading_a_model(client_for, monkeypatch):
    handler = TextGenHandler()
    monkeypatch.setattr(handler, "_resolve_provider", lambda: "in-process")
    monkeypatch.setattr(handler, "_get_runner", lambda: pytest.fail("must not load the model"))
    resp = client_for(handler).post("/v1/chat/completions", json={
        "messages": [{"role": "user", "content": "x"}], "tools": [PING], "tool_choice": "required"})

    assert resp.status_code == 400
    error = resp.json()["error"]
    assert error["type"] == "invalid_request_error"
    assert "provider: ovms" in error["message"] and "tool" in error["message"]
