# -*- coding: utf-8 -*-
"""服务商 / 凭据读面不得回显明文 API Key（admin/属主亦然）。

事故出处（2026-12-14 真端点验收）：`GET /api/v1/providers` 在 admin 鉴权下
回传明文 `api_key`（同一响应里已有 `api_key_masked`）；S1 凭据读面同样把
属主可见明文透出。读面只需要“是否已配置 + 掩码”，明文只允许写在请求体里。
"""

import os
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault(
    "NEUROVA_JWT_SECRET_KEY", "test_secret_key_for_provider_read_redaction_0123456789"
)

SECRET = "sk-live-SECRET-12345678"
MASKED = "sk-liv•••••78"


def _provider():
    credential = SimpleNamespace(
        credential_id="c1",
        label="main",
        maskedApiKey=MASKED,
        api_key=SECRET,
        enabled=True,
        priority=0,
        weight=1.0,
    )
    return SimpleNamespace(
        id="openai-1",
        name="OpenAI",
        provider="openai",
        base_url="https://api.openai.com/v1",
        enabled=True,
        health_status="healthy",
        models=["gpt-4o"],
        api_key=SECRET,
        weight=1.0,
        embedding_model=None,
        owner_scope="admin",
        shared_globally=False,
        shared_models=[],
        credentials=[credential],
    )


class _Manager:
    def __init__(self, provider):
        self._provider = provider

    def list_providers(self):
        return [self._provider]

    def get_provider(self, provider_id):
        return self._provider if provider_id == self._provider.id else None


@pytest.fixture
def client(monkeypatch):
    from neurova.api.auth import get_current_user
    from neurova.api.endpoints import provider as provider_module

    manager = _Manager(_provider())
    monkeypatch.setattr(
        provider_module, "_get_provider_manager", lambda current_user=None: manager
    )

    app = FastAPI()
    app.include_router(provider_module.router, prefix="/providers")
    app.dependency_overrides[get_current_user] = lambda: {
        "user_id": "u1",
        "username": "admin",
        "role": "admin",
    }
    with TestClient(app) as test_client:
        yield test_client


class TestProviderReadFace:
    def test_list_providers_never_returns_plaintext_key(self, client):
        response = client.get("/providers")
        assert response.status_code == 200, response.text
        assert SECRET not in response.text
        row = response.json()[0]
        assert row.get("api_key") is None
        assert row["api_key_configured"] is True
        assert row["api_key_masked"] == MASKED

    def test_get_provider_never_returns_plaintext_key(self, client):
        response = client.get("/providers/openai-1")
        assert response.status_code == 200, response.text
        assert SECRET not in response.text
        payload = response.json()
        assert payload.get("api_key") is None
        assert payload["api_key_configured"] is True
        assert payload["api_key_masked"] == MASKED


class TestCredentialReadFace:
    def test_list_credentials_never_returns_plaintext_key(self, client):
        response = client.get("/providers/openai-1/credentials")
        assert response.status_code == 200, response.text
        assert SECRET not in response.text
        row = response.json()[0]
        assert row.get("api_key") is None
        assert row["masked_api_key"] == MASKED
