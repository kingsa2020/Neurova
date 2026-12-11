# -*- coding: utf-8 -*-
"""Provider 模型 schema 读面（N-05 第二半：model_runtime.schema 接生产消费方）。

契约：
- GET /providers/{provider_id}/models/{model}/schema 返回能力/上下文/参数规则；
- 严格 semver 无关：schema 由 `ontology` 同源目录（capability_detector/model_limits）
  组装，端点不另算一份；
- provider/model 不存在 → 404；manager 不可用 → 503。
"""

import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from unittest.mock import MagicMock, patch

os.environ.setdefault("NEUROVA_JWT_SECRET_KEY", "test_secret_key_for_p0_fixes_0123456789")


@pytest.fixture
def mock_manager():
    manager = MagicMock()
    provider = MagicMock()
    provider.id = "openai-1"
    provider.name = "OpenAI"
    provider.models = ["gpt-4", "gpt-3.5-turbo"]
    provider.default_model = "gpt-4"
    manager.get_provider.return_value = provider
    manager.list_providers.return_value = [provider]
    return manager


@pytest.fixture
def client(mock_manager):
    from neurova.api.auth import get_current_user
    from neurova.api.endpoints.provider import router

    app = FastAPI()
    app.include_router(router, prefix="/providers")
    app.dependency_overrides[get_current_user] = lambda: {
        "user_id": "u1", "username": "alice", "role": "admin"}
    with patch("neurova.api.endpoints.provider._get_provider_manager",
               return_value=mock_manager):
        yield TestClient(app)


def testModelSchemaReadFace(client):
    resp = client.get("/providers/openai-1/models/gpt-4/schema")
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["model_id"] == "gpt-4"
    assert data["capabilities"], "能力清单不得为空（未知模型按名称启发式）"
    assert "llm" in data["model_types"]
    assert data["parameter_rules"], "参数规则必须由 ModelSchema 统一给出"
    assert {r["name"] for r in data["parameter_rules"]} >= {"temperature", "max_tokens"}


def testUnknownProvider404():
    from neurova.api.auth import get_current_user
    from neurova.api.endpoints.provider import router

    manager = MagicMock()
    manager.get_provider.return_value = None
    app = FastAPI()
    app.include_router(router, prefix="/providers")
    app.dependency_overrides[get_current_user] = lambda: {
        "user_id": "u1", "username": "alice", "role": "admin"}
    with patch("neurova.api.endpoints.provider._get_provider_manager",
               return_value=manager):
        resp = TestClient(app).get("/providers/nope/models/gpt-4/schema")
    assert resp.status_code == 404, resp.text


def testUnknownModel404(client):
    resp = client.get("/providers/openai-1/models/not-a-model/schema")
    assert resp.status_code == 404, resp.text


def testManagerUnavailable503():
    from neurova.api.auth import get_current_user
    from neurova.api.endpoints.provider import router

    app = FastAPI()
    app.include_router(router, prefix="/providers")
    app.dependency_overrides[get_current_user] = lambda: {
        "user_id": "u1", "username": "alice", "role": "admin"}
    with patch("neurova.api.endpoints.provider._get_provider_manager",
               return_value=None):
        client = TestClient(app)
        resp = client.get("/providers/openai-1/models/gpt-4/schema")
    assert resp.status_code == 503, resp.text
