# -*- coding: utf-8 -*-
"""F-45：memory.base.get_memory_manager 缺省 agent_id 也须过 Agent 属主门（无主仅 admin）。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api.endpoints.memory.base import get_memory_manager
from neurova.api.endpoints.memory import router as memoryRouter
from neurova.api.error_handlers import register_error_handlers
from neurova.interfaces.api_standard import APIError, ErrorCodes
from tests.auth_headers import bearerHeaders

OWNER = {"user_id": "u_owner", "username": "owner", "role": "user", "neuser_id": "u_owner"}
ATTACKER = {"user_id": "u_attacker", "username": "attacker", "role": "user", "neuser_id": "u_attacker"}
ADMIN = {"user_id": "admin", "username": "admin", "role": "admin", "neuser_id": "admin"}


class _StubManager:
    def recall(self, **kwargs):
        return []


def _agent(owner: str, agent_id: str = "default"):
    return SimpleNamespace(
        memory_manager=_StubManager(),
        config=SimpleNamespace(agent_id=agent_id, owner_user_id=owner),
    )


def _install_state(monkeypatch, agent):
    state = SimpleNamespace(
        agents={agent.config.agent_id: agent},
        get_agent=lambda *a, **k: agent,
    )
    monkeypatch.setattr("neurova.api.app.get_app_state", lambda: state)
    return state


class TestMemoryManagerDefaultAgentOwnerGate:
    def testOmittedAgentIdRejectedForNonOwner(self, monkeypatch):
        _install_state(monkeypatch, _agent("u_owner"))
        with pytest.raises(APIError) as ei:
            get_memory_manager(None, ATTACKER)
        assert ei.value.code == ErrorCodes.PERMISSION_DENIED

        with pytest.raises(APIError) as ei2:
            get_memory_manager("default", ATTACKER)
        assert ei2.value.code == ErrorCodes.PERMISSION_DENIED

    def testUnownedAgentRejectedForNonAdminOnBothPaths(self, monkeypatch):
        _install_state(monkeypatch, _agent(""))
        with pytest.raises(APIError) as omitted:
            get_memory_manager(None, ATTACKER)
        assert omitted.value.code == ErrorCodes.PERMISSION_DENIED
        with pytest.raises(APIError) as explicit:
            get_memory_manager("default", ATTACKER)
        assert explicit.value.code == ErrorCodes.PERMISSION_DENIED
        assert get_memory_manager(None, ADMIN) is not None
        assert get_memory_manager("default", ADMIN) is not None

    def testOwnerAndAdminAllowed(self, monkeypatch):
        _install_state(monkeypatch, _agent("u_owner"))
        assert get_memory_manager(None, OWNER) is not None
        assert get_memory_manager(None, ADMIN) is not None

    def testHttpOmittedAgentIdRejectsNonOwner(self, monkeypatch):
        _install_state(monkeypatch, _agent("u_owner"))
        app = FastAPI()
        register_error_handlers(app)
        app.include_router(memoryRouter, prefix="/api/v1/memory")
        client = TestClient(app)

        attackerResp = client.get("/api/v1/memory", headers=bearerHeaders("u_attacker"))
        assert attackerResp.status_code == 403, attackerResp.text
        ownerResp = client.get("/api/v1/memory", headers=bearerHeaders("u_owner"))
        assert ownerResp.status_code == 200, ownerResp.text
        adminResp = client.get("/api/v1/memory", headers=bearerHeaders("admin", role="admin"))
        assert adminResp.status_code == 200, adminResp.text
