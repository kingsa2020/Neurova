import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api.endpoints.memory import crud
from neurova.api.error_handlers import register_error_handlers
from neurova.cognitive_layers.memory_layer.manager import MemoryManager
from tests.auth_headers import bearerHeaders


def _agent(tmp_path, agentId, owner):
    manager = MemoryManager(
        str(tmp_path / f"{agentId}.db"), agent_id=agentId, enable_buffer=False,
    )
    return types.SimpleNamespace(
        memory_manager=manager,
        config=types.SimpleNamespace(owner_user_id=owner),
    )


def test_plainUserCannotWriteIntoForeignAgent(tmp_path, monkeypatch):
    own = _agent(tmp_path, "own", "alice")
    foreign = _agent(tmp_path, "foreign", "bob")
    state = types.SimpleNamespace(
        agents={"own": own, "foreign": foreign},
        get_agent=lambda *args, **kwargs: own,
    )
    monkeypatch.setattr("neurova.api.app.get_app_state", lambda: state)
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(crud.router, prefix="/api/v1/memory")

    with TestClient(app) as client:
        denied = client.post(
            "/api/v1/memory?agent_id=foreign",
            json={"content": "越界写入", "auto_classify": False},
            headers=bearerHeaders("alice"),
        )
        assert denied.status_code == 403, denied.text
        assert foreign.memory_manager.get_all_memories(scoped=False) == []

        allowed = client.post(
            "/api/v1/memory?agent_id=own",
            json={"content": "本人写入", "auto_classify": False},
            headers=bearerHeaders("alice"),
        )
        assert allowed.status_code == 200, allowed.text


def test_adminCanWriteForeignAgent(tmp_path, monkeypatch):
    foreign = _agent(tmp_path, "foreign", "bob")
    state = types.SimpleNamespace(
        agents={"foreign": foreign}, get_agent=lambda *args, **kwargs: foreign,
    )
    monkeypatch.setattr("neurova.api.app.get_app_state", lambda: state)
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(crud.router, prefix="/api/v1/memory")

    with TestClient(app) as client:
        response = client.post(
            "/api/v1/memory?agent_id=foreign",
            json={"content": "管理员代写", "auto_classify": False},
            headers=bearerHeaders("admin", role="admin"),
        )
        assert response.status_code == 200, response.text
