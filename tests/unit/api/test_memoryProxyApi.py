# -*- coding: utf-8 -*-
"""P0-1 记忆代理 API 测试（先红后绿）。

覆盖：
- 服务端身份（不信任 body 自报身份）+ Agent 属主门 + API key 绑定 agent 门；
- OpenAI / Anthropic 非流式请求：注入记忆块、协议形状回写、轮次捕获；
- 两种协议流式 SSE；
- 上游失败时按协议返回错误信封；
- 无凭证 401。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api.endpoints import memory_proxy_api
from neurova.llm_client import LLMResponse


class FakeAgent:
    def __init__(self, agent_id="agt-1", owner="alice"):
        self.agent_id = agent_id
        self.config = SimpleNamespace(agent_id=agent_id, owner_user_id=owner, llm_model="test-model")


class FakeLlmClient:
    def __init__(self, response=None, chunks=None, fail=None):
        self.response = response or LLMResponse(content="world", model="resp-model",
                                                finish_reason="stop",
                                                usage={"prompt_tokens": 2, "completion_tokens": 3,
                                                       "total_tokens": 5})
        self.chunks = list(chunks or [])
        self.fail = fail
        self.chatCalls = []
        self.streamCalls = []

    async def chat(self, messages, model=None, **kwargs):
        self.chatCalls.append({"messages": messages, "model": model, "kwargs": kwargs})
        if self.fail:
            return {"success": False, "error": self.fail}
        return {"success": True, "response": self.response, "model": self.response.model,
                "provider": "fake"}

    async def chat_stream(self, messages, model=None, **kwargs):
        self.streamCalls.append({"messages": messages, "model": model, "kwargs": kwargs})
        if self.fail:
            yield {"error": self.fail}
            return
        for c in self.chunks:
            yield c


def _identity(user_id="alice", role="user", tenant_id="t1", agent_id="", auth_source="jwt",
              permissions=None):
    return {
        "user_id": user_id, "username": user_id, "role": role, "neuser_id": user_id,
        "tenant_id": tenant_id, "agent_id": agent_id, "auth_source": auth_source,
        "permissions": list(permissions or ["read", "write"]),
    }


@pytest.fixture()
def env(monkeypatch):
    fake_agent = FakeAgent()
    fake_llm = FakeLlmClient()
    captured = []
    memory_queries = []

    monkeypatch.setattr(memory_proxy_api, "getProxyAgent", lambda agent_id: fake_agent)
    monkeypatch.setattr(memory_proxy_api, "agentOwnerById", lambda agent_id: "alice")
    monkeypatch.setattr(memory_proxy_api, "getProxyLlmClient", lambda: fake_llm)

    def _recall(agent, ctx, query):
        memory_queries.append({"agent": agent, "ctx": ctx, "query": query})
        return "<relevant-memories>\n[记忆] 历史规则：先读档\n</relevant-memories>", ["m1"]

    def _capture(agent, ctx, user_text, assistant_text, model):
        captured.append({"agent": agent, "ctx": ctx, "userText": user_text,
                         "assistantText": assistant_text, "model": model})
        return True

    monkeypatch.setattr(memory_proxy_api, "collectProxyMemoryContext", _recall)
    monkeypatch.setattr(memory_proxy_api, "captureProxyTurn", _capture)
    current = {"identity": _identity()}

    app = FastAPI()
    app.include_router(memory_proxy_api.router, prefix="/api/v1")
    app.dependency_overrides[memory_proxy_api.get_proxy_caller] = lambda: current["identity"]

    client = TestClient(app)
    return SimpleNamespace(client=client, identity=current, llm=fake_llm,
                           agent=fake_agent, captured=captured, queries=memory_queries)


def testOpenAINonStreamInjectsMemoryAndCaptures(env):
    r = env.client.post(
        "/api/v1/memory-proxy/agt-1/v1/chat/completions",
        json={"model": "gpt-x", "messages": [{"role": "user", "content": "hello"}]},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["object"] == "chat.completion"
    assert body["choices"][0]["message"]["content"] == "world"
    assert env.llm.chatCalls, "LLM 未被调用"
    call = env.llm.chatCalls[0]
    joined = "\n".join(str(m.get("content", "")) for m in call["messages"])
    assert "历史规则：先读档" in joined
    assert call["model"] == "gpt-x"
    assert env.queries and env.queries[0]["query"] == "hello"
    assert env.captured and env.captured[0]["userText"] == "hello"
    assert env.captured[0]["assistantText"] == "world"
    assert env.captured[0]["ctx"]["user_id"] == "alice"
    assert env.captured[0]["ctx"]["tenant_id"] == "t1"


def testAnthropicNonStreamInjectsSystemAndReturnsAnthropicShape(env):
    r = env.client.post(
        "/api/v1/memory-proxy/agt-1/v1/messages",
        json={"model": "claude-x", "max_tokens": 64, "system": "base",
              "messages": [{"role": "user", "content": "hello"}]},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["type"] == "message"
    assert body["content"] == [{"type": "text", "text": "world"}]
    assert body["stop_reason"] == "end_turn"
    call = env.llm.chatCalls[0]
    assert call["messages"][0]["role"] == "system"
    assert "base" in call["messages"][0]["content"]
    assert "历史规则：先读档" in call["messages"][0]["content"]


def testIdentityIsServerDerivedNotFromBody(env):
    r = env.client.post(
        "/api/v1/memory-proxy/agt-1/v1/chat/completions",
        json={"model": "gpt-x", "user": "mallory", "user_id": "mallory", "tenant_id": "evil",
              "metadata": {"user_id": "mallory"},
              "messages": [{"role": "user", "content": "hello"}]},
    )
    assert r.status_code == 200, r.text
    assert env.captured[0]["ctx"]["user_id"] == "alice"
    assert env.captured[0]["ctx"]["tenant_id"] == "t1"


def testAgentOwnerGateDeniesOtherUser(env):
    env.identity["identity"] = _identity(user_id="bob")
    r = env.client.post(
        "/api/v1/memory-proxy/agt-1/v1/chat/completions",
        json={"model": "gpt-x", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert r.status_code == 403, r.text
    assert not env.llm.chatCalls and not env.captured


def testApiKeyBoundToDifferentAgentDenied(env):
    env.identity["identity"] = _identity(agent_id="other-agent", auth_source="api_key")
    r = env.client.post(
        "/api/v1/memory-proxy/agt-1/v1/chat/completions",
        json={"model": "gpt-x", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert r.status_code == 403, r.text
    assert not env.llm.chatCalls


def testReadOnlyApiKeyDenied(env):
    env.identity["identity"] = _identity(auth_source="api_key", permissions=["read"])
    r = env.client.post(
        "/api/v1/memory-proxy/agt-1/v1/chat/completions",
        json={"model": "gpt-x", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert r.status_code == 403, r.text


def testOpenAIStreamForwardsSSE(env):
    env.llm.chunks = [
        LLMResponse(content="he", model="resp-model", finish_reason=None),
        LLMResponse(content="llo", model="resp-model", finish_reason="stop",
                    usage={"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3}),
    ]
    r = env.client.post(
        "/api/v1/memory-proxy/agt-1/v1/chat/completions",
        json={"model": "gpt-x", "stream": True,
              "messages": [{"role": "user", "content": "hello"}]},
    )
    assert r.status_code == 200, r.text
    assert "text/event-stream" in r.headers.get("content-type", "")
    text = r.text
    assert "chat.completion.chunk" in text
    assert "he" in text and "llo" in text
    assert "data: [DONE]" in text
    assert env.captured and env.captured[0]["assistantText"] == "hello"


def testAnthropicStreamEmitsEventSequence(env):
    env.llm.chunks = [
        LLMResponse(content="he", model="resp-model", finish_reason=None),
        LLMResponse(content="llo", model="resp-model", finish_reason="stop",
                    usage={"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3}),
    ]
    r = env.client.post(
        "/api/v1/memory-proxy/agt-1/v1/messages",
        json={"model": "claude-x", "max_tokens": 32, "stream": True,
              "messages": [{"role": "user", "content": "hello"}]},
    )
    assert r.status_code == 200, r.text
    assert "text/event-stream" in r.headers.get("content-type", "")
    text = r.text
    assert "event: message_start" in text
    assert "event: content_block_delta" in text
    assert "event: message_stop" in text
    assert "he" in text and "llo" in text
    assert env.captured and env.captured[0]["assistantText"] == "hello"


def testUpstreamFailureMapsProtocolError(env):
    env.llm.fail = "upstream down"
    r = env.client.post(
        "/api/v1/memory-proxy/agt-1/v1/chat/completions",
        json={"model": "gpt-x", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert r.status_code == 502, r.text
    assert "upstream down" in r.json()["error"]["message"]

    r2 = env.client.post(
        "/api/v1/memory-proxy/agt-1/v1/messages",
        json={"model": "claude-x", "max_tokens": 8,
              "messages": [{"role": "user", "content": "hi"}]},
    )
    assert r2.status_code == 502, r2.text
    assert "upstream down" in r2.json()["error"]["message"]


def testUnauthenticatedRequestReturns401():
    app = FastAPI()
    app.include_router(memory_proxy_api.router, prefix="/api/v1")
    client = TestClient(app)
    r = client.post("/api/v1/memory-proxy/agt-1/v1/chat/completions",
                    json={"model": "m", "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 401, r.text


def testProxyRoutesAreRegisteredInEndpointRegistry():
    from neurova.api.endpoints import ENDPOINT_MODULES

    assert any(m[0] == "neurova.api.endpoints.memory_proxy_api" for m in ENDPOINT_MODULES)
