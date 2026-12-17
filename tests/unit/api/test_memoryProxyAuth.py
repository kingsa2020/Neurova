# -*- coding: utf-8 -*-
"""P0-1 记忆代理凭证门测试：JWT / API key（Bearer 与 X-API-Key 两形态）与只读拒绝。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api.api_key_manager import get_api_key_manager, reset_api_key_manager
from neurova.api.auth import create_access_token
from neurova.api.endpoints import memory_proxy_api
from neurova.llm_client import LLMResponse


class _FakeAgent:
    def __init__(self, agent_id="agt-1", owner="alice"):
        self.agent_id = agent_id
        self.config = SimpleNamespace(agent_id=agent_id, owner_user_id=owner, llm_model="m")


class _FakeLlm:
    async def chat(self, messages, model=None, **kwargs):
        return {"success": True, "response": LLMResponse(
            content="ok", model="m", finish_reason="stop",
            usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        )}


def _app(monkeypatch):
    monkeypatch.setattr(memory_proxy_api, "getProxyAgent", lambda agent_id: _FakeAgent())
    monkeypatch.setattr(memory_proxy_api, "agentOwnerById", lambda agent_id: "alice")
    monkeypatch.setattr(memory_proxy_api, "getProxyLlmClient", lambda: _FakeLlm())
    monkeypatch.setattr(memory_proxy_api, "collectProxyMemoryContext", lambda a, c, q: ("", []))
    monkeypatch.setattr(memory_proxy_api, "captureProxyTurn", lambda *a, **k: True)
    app = FastAPI()
    app.include_router(memory_proxy_api.router, prefix="/api/v1")
    return app


@pytest.fixture()
def cleanKeys(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path))
    reset_api_key_manager()
    yield
    reset_api_key_manager()


BODY = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}


def testApiKeyInXApiKeyHeaderAuthenticates(cleanKeys, monkeypatch):
    raw, _key = get_api_key_manager().generate_key(
        agent_id="agt-1", user_id="alice", name="k1", permissions=["read", "write"],
        tenant_id="t1",
    )
    client = TestClient(_app(monkeypatch))
    r = client.post("/api/v1/memory-proxy/agt-1/v1/chat/completions",
                    json=BODY, headers={"X-API-Key": raw})
    assert r.status_code == 200, r.text


def testApiKeyInBearerHeaderAuthenticates(cleanKeys, monkeypatch):
    raw, _key = get_api_key_manager().generate_key(
        agent_id="agt-1", user_id="alice", name="k1", permissions=["*"], tenant_id="t1",
    )
    client = TestClient(_app(monkeypatch))
    r = client.post("/api/v1/memory-proxy/agt-1/v1/chat/completions",
                    json=BODY, headers={"Authorization": f"Bearer {raw}"})
    assert r.status_code == 200, r.text


def testReadOnlyApiKeyRejected(cleanKeys, monkeypatch):
    raw, _key = get_api_key_manager().generate_key(
        agent_id="agt-1", user_id="alice", name="ro", permissions=["read"], tenant_id="t1",
    )
    client = TestClient(_app(monkeypatch))
    r = client.post("/api/v1/memory-proxy/agt-1/v1/chat/completions",
                    json=BODY, headers={"Authorization": f"Bearer {raw}"})
    assert r.status_code == 403, r.text


def testJwtAuthenticates(cleanKeys, monkeypatch):
    token = create_access_token({
        "sub": "alice", "username": "alice", "role": "user", "neuser_id": "alice",
    })
    client = TestClient(_app(monkeypatch))
    r = client.post("/api/v1/memory-proxy/agt-1/v1/chat/completions",
                    json=BODY, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200, r.text


def testBadBearerIs401(cleanKeys, monkeypatch):
    client = TestClient(_app(monkeypatch))
    r = client.post("/api/v1/memory-proxy/agt-1/v1/chat/completions",
                    json=BODY, headers={"Authorization": "Bearer not-a-real-key"})
    assert r.status_code == 401, r.text
