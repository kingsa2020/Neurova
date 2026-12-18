# -*- coding: utf-8 -*-
"""F-18：usage-overview 需登录且普通用户仅 user 作用域；预算/成本全局读面收 admin。"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api.endpoints import budget_api, cost_rollup_api, stats as statsEndpoint
from neurova.core.usage_history import get_usage_history, reset_usage_history
from tests.auth_headers import bearerHeaders

ALICE = {"user_id": "u1", "username": "alice", "role": "user", "neuser_id": "u1"}
ADMIN = {"user_id": "admin", "username": "admin", "role": "admin", "neuser_id": "admin"}


@pytest.fixture(autouse=True)
def _clean_history():
    reset_usage_history()
    yield
    reset_usage_history()


def _record(user_id: str, tokens: int, provider: str = "p"):
    store = get_usage_history()
    d = date.today().isoformat()
    store.record(
        ts=f"{d}T10:00:00Z", usage_date=d, user_id=user_id,
        model="sample-model", provider=provider,
        prompt_tokens=tokens, completion_tokens=0,
    )


def _empty_repo(monkeypatch):
    monkeypatch.setattr(
        "neurova.session_repository.get_session_repository",
        lambda: SimpleNamespace(list_sessions=lambda user_id="", agent_id="": []),
    )


class TestUsageOverviewScope:
    @pytest.mark.asyncio
    async def testAnonymousDirectCallDoesNotExposeGlobal(self, monkeypatch):
        _record("u1", 100)
        _record("u2", 900)
        _empty_repo(monkeypatch)
        res = await statsEndpoint.get_usage_overview(
            MagicMock(), days=7, trend_days=7, current_user=None
        )
        assert res["scope"] == "user", "匿名/缺身份不得落到 global 作用域"
        assert res["summary"]["total_tokens"] == 0, "匿名读取了全站用量"
        assert res["by_model"] == []

    @pytest.mark.asyncio
    async def testAdminSeesGlobalAndUserSeesOwn(self, monkeypatch):
        _record("u1", 100)
        _record("u2", 900)
        _empty_repo(monkeypatch)
        admin = await statsEndpoint.get_usage_overview(
            MagicMock(), days=7, trend_days=7, current_user=dict(ADMIN)
        )
        assert admin["scope"] == "global"
        assert admin["summary"]["total_tokens"] == 1000
        user = await statsEndpoint.get_usage_overview(
            MagicMock(), days=7, trend_days=7, current_user=dict(ALICE)
        )
        assert user["scope"] == "user"
        assert user["summary"]["total_tokens"] == 100

    def testHttpRequiresStrictLoginNotAnonymousOrQueryToken(self, monkeypatch):
        _record("u1", 100)
        _empty_repo(monkeypatch)
        app = FastAPI()
        app.include_router(statsEndpoint.router, prefix="/api/v1/stats")
        client = TestClient(app)
        assert client.get("/api/v1/stats/usage-overview").status_code == 401

        headers = bearerHeaders("u1", role="user")
        token = headers["Authorization"].split(" ", 1)[1]
        byQuery = client.get("/api/v1/stats/usage-overview", params={"access_token": token})
        assert byQuery.status_code == 401, "usage-overview 仍接受 URL query token"
        byHeader = client.get("/api/v1/stats/usage-overview", headers=headers)
        assert byHeader.status_code == 200, byHeader.text
        assert byHeader.json()["scope"] == "user"


class _BudgetFake:
    def __init__(self):
        self._initialized = True
        self.manager = SimpleNamespace(
            _budgets={}, _alert_configs=[],
            get_alert_history=lambda limit=100: [],
        )

    def get_all_budget_statuses(self):
        return {}

    def get_agent_budget_status(self, agent_id):
        return {"agent_id": agent_id, "scope": "agent"}


class _RollupFake:
    def __init__(self):
        self.status = {"store_ready": True}


@pytest.fixture
def costEnv(monkeypatch):
    app = FastAPI()
    app.include_router(budget_api.router)
    app.include_router(cost_rollup_api.router)
    app.dependency_overrides[budget_api.get_budget_service] = lambda: _BudgetFake()
    monkeypatch.setattr(cost_rollup_api, "get_rollup_manager", lambda: _RollupFake())
    holder = {"user": dict(ALICE)}
    app.dependency_overrides[budget_api.get_current_user] = lambda: holder["user"]
    return TestClient(app), holder


class TestBudgetCostGlobalReadsAdminOnly:
    def testUserCannotReadGlobalBudgetOrCostSurfaces(self, costEnv):
        client, _ = costEnv
        paths = [
            "/budgets/status/all",
            "/budgets/status/agent_x",
            "/budgets/agent/agent_x/status",
            "/budgets/alerts",
            "/budgets/health",
            "/cost-rollup/dashboard/metrics",
            "/cost-rollup/rollup/status",
            "/cost-rollup/queries/daily_cost_by_agent",
            "/cost-rollup/history/daily",
            "/cost-rollup/history/hourly",
            "/cost-rollup/agent/agent_x/cost",
        ]
        leaks = []
        for path in paths:
            resp = client.get(path)
            if resp.status_code != 403:
                leaks.append(f"{path} -> {resp.status_code}")
        assert leaks == [], "普通用户仍可读取全局预算/成本面：\n" + "\n".join(leaks)

    def testAdminCanReadGlobalBudgetStatusAndRollupStatus(self, costEnv):
        client, holder = costEnv
        holder["user"] = dict(ADMIN)
        assert client.get("/budgets/status/all").status_code == 200
        assert client.get("/budgets/alerts").status_code == 200
        assert client.get("/cost-rollup/rollup/status").status_code == 200
