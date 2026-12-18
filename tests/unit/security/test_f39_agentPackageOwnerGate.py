# -*- coding: utf-8 -*-
"""F-39：agent_package / agent_migration 导出统一走 agent_access 归属门（无主仅 admin）。"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api import auth as authMod
from neurova.api.endpoints import agent_migration, agent_package, set_app_state

BASE = "/v1/agents"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("NEUROVA_AGENT_WORKSPACES_DIR", str(tmp_path / "agent_workspaces"))
    from neurova.agent_config import reset_config_manager

    reset_config_manager()
    set_app_state(None)
    monkeypatch.setattr(
        agent_package, "_SkillService",
        lambda agent_id: SimpleNamespace(list_skills=lambda: []),
    )
    monkeypatch.setattr(agent_package, "_list_scheduler_tasks", lambda: [])
    monkeypatch.setattr(agent_package, "_list_mcp_servers", lambda: [])
    yield tmp_path
    set_app_state(None)
    reset_config_manager()


def _runtime_agent(owner: str):
    return SimpleNamespace(
        config=SimpleNamespace(
            agent_id="orphan", name="Orphan", description="d",
            owner_user_id=owner, workspace_path="", llm_config=SimpleNamespace(model="m"),
            llm_provider="p", personality="", constitution="",
        ),
        memory_manager=None,
    )


def _client(identity_holder):
    app = FastAPI()
    app.include_router(agent_package.router, prefix=BASE)
    app.include_router(agent_migration.router, prefix=BASE)
    app.dependency_overrides[authMod.get_current_user] = lambda: identity_holder["user"]
    return TestClient(app)


def _user(uid, role="user"):
    return {"user_id": uid, "username": uid, "role": role, "neuser_id": uid}


class TestAgentPackageOwnerGate:
    def testUnownedRuntimeAgentExportRejectedForNonAdmin(self, env):
        set_app_state({"agents": {"orphan": _runtime_agent("")}})
        holder = {"user": _user("attacker")}
        client = _client(holder)

        resp = client.get(f"{BASE}/orphan/export-package")
        assert resp.status_code == 403, resp.text

        holder["user"] = _user("admin", "admin")
        assert client.get(f"{BASE}/orphan/export-package").status_code == 200

    def testUnownedConfigOnlyAgentExportRejectedForNonAdmin(self, env):
        from neurova.agent_config import get_config_manager

        get_config_manager().create_agent(
            agent_id="cfg-orphan", name="CfgOrphan", description="d",
            config={"model": "m", "provider": "p"},
        )
        holder = {"user": _user("attacker")}
        client = _client(holder)

        resp = client.get(f"{BASE}/cfg-orphan/export-package")
        assert resp.status_code == 403, resp.text

        holder["user"] = _user("admin", "admin")
        assert client.get(f"{BASE}/cfg-orphan/export-package").status_code == 200

    def testOwnedAgentAllowsOwnerAndRejectsForeignUser(self, env):
        set_app_state({"agents": {"orphan": _runtime_agent("u_owner")}})
        holder = {"user": _user("u_owner")}
        client = _client(holder)
        assert client.get(f"{BASE}/orphan/export-package").status_code == 200

        holder["user"] = _user("u_other")
        assert client.get(f"{BASE}/orphan/export-package").status_code == 403

    def testOwnedConfigOnlyAllowsOwner(self, env):
        from neurova.agent_config import get_config_manager

        get_config_manager().create_agent(
            agent_id="cfg-owned", name="CfgOwned", description="d",
            config={"model": "m", "provider": "p"}, owner_user_id="u_owner",
        )
        holder = {"user": _user("u_owner")}
        client = _client(holder)
        resp = client.get(f"{BASE}/cfg-owned/export-package")
        assert resp.status_code == 200, resp.text

        holder["user"] = _user("u_other")
        assert client.get(f"{BASE}/cfg-owned/export-package").status_code == 403

    def testUnownedMigrationExportRejectedForNonAdmin(self, env):
        set_app_state({"agents": {"orphan": _runtime_agent("")}})
        holder = {"user": _user("attacker")}
        client = _client(holder)

        resp = client.get(f"{BASE}/orphan/export-migration")
        assert resp.status_code == 403, resp.text
