# -*- coding: utf-8 -*-
"""C6 批三：scheduler 任务属主门与更新单源、analytics 用户作用域、
ACP 全端点属主门、外部 Agent 握手防覆盖。"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("NEUROVA_JWT_SECRET", "test_secret_for_c6_batch3_0123456789abcdef")
os.environ.setdefault("NEUROVA_JWT_SECRET_KEY", "test_secret_for_c6_batch3_0123456789abcdef")


def _user(uid, role="user"):
    return {"user_id": uid, "username": uid, "role": role, "neuser_id": uid, "tenant_id": "default"}


# ─────────────────────────────────────────────────────────────────────────────
# scheduler
# ─────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def schedEnv(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from neurova.api.deps import get_current_user
    from neurova.api.endpoints import scheduler as schedulerEp
    from neurova.collaborate.workflow import scheduler as schedMod

    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path / "data"))
    storePath = tmp_path / "sched.json"
    monkeypatch.setenv("NEUROVA_SCHEDULER_STORE", str(storePath))
    monkeypatch.setattr(
        "neurova.collaborate.workflow.scheduler.ensure_scheduler_running",
        lambda scheduler: None,
    )
    owners = {"mine": "u1", "theirs": "u2"}
    monkeypatch.setattr("neurova.api.agent_access.agentOwnerById", lambda aid: owners.get(aid))
    schedMod.AgentScheduler._instance = None
    schedMod._global_scheduler = None
    app = FastAPI()
    app.include_router(schedulerEp.router, prefix="/api/v1/scheduler")
    identity = {"current": _user("u1")}
    app.dependency_overrides[get_current_user] = lambda: identity["current"]
    client = TestClient(app)
    yield client, identity, storePath
    schedMod.AgentScheduler._instance = None
    schedMod._global_scheduler = None


def _createMineTask(client, name="mine-task"):
    r = client.post("/api/v1/scheduler/tasks", json={
        "name": name, "action": "no_such_action", "agent_id": "mine",
        "cron_expression": "0 9 * * *",
    })
    assert r.status_code == 200, r.text
    return r.json()["task_id"]


class TestSchedulerTaskOwnerGate:
    def testListAndReadScopedToAccessibleTasks(self, schedEnv):
        client, identity, _ = schedEnv
        taskId = _createMineTask(client)

        identity["current"] = _user("u2")
        listed = client.get("/api/v1/scheduler/tasks")
        assert listed.status_code == 200, listed.text
        assert [t["task_id"] for t in listed.json()] == [], listed.json()

        detail = client.get(f"/api/v1/scheduler/tasks/{taskId}")
        assert detail.status_code == 403, detail.text

        identity["current"] = _user("admin", "admin")
        adminListed = client.get("/api/v1/scheduler/tasks")
        assert [t["task_id"] for t in adminListed.json()] == [taskId]

    def testForeignMutationsRejected(self, schedEnv):
        client, identity, _ = schedEnv
        taskId = _createMineTask(client)

        identity["current"] = _user("u2")
        assert client.put(
            f"/api/v1/scheduler/tasks/{taskId}", json={"description": "hijack"}
        ).status_code == 403
        assert client.post(f"/api/v1/scheduler/tasks/{taskId}/run").status_code == 403
        assert client.post(f"/api/v1/scheduler/tasks/{taskId}/pause").status_code == 403
        assert client.post(f"/api/v1/scheduler/tasks/{taskId}/resume").status_code == 403
        assert client.delete(f"/api/v1/scheduler/tasks/{taskId}").status_code == 403

        identity["current"] = _user("u1")
        still = client.get(f"/api/v1/scheduler/tasks/{taskId}")
        assert still.status_code == 200 and still.json()["description"] == ""
        assert client.delete(f"/api/v1/scheduler/tasks/{taskId}").status_code == 200

    def testUpdateValidatesCronAndPersistsThroughScheduler(self, schedEnv):
        client, identity, storePath = schedEnv
        taskId = _createMineTask(client)

        bad = client.put(f"/api/v1/scheduler/tasks/{taskId}", json={"cron_expression": "not a cron"})
        assert bad.status_code == 400, bad.text

        good = client.put(f"/api/v1/scheduler/tasks/{taskId}", json={
            "description": "updated-desc",
            "cron_expression": "*/5 * * * *",
            "scheduled_at": 1700000000.0,
        })
        assert good.status_code == 200, good.text
        body = good.json()
        assert body["description"] == "updated-desc"
        assert body["cron_expression"] == "*/5 * * * *"
        assert body["scheduled_at"] == 1700000000.0

        raw = json.loads(storePath.read_text(encoding="utf-8"))
        stored = next(t for t in raw if t["task_id"] == taskId)
        assert stored["description"] == "updated-desc", "更新未落盘：未走 AgentScheduler.update_task"
        assert stored["cron_expression"] == "*/5 * * * *"


# ─────────────────────────────────────────────────────────────────────────────
# analytics
# ─────────────────────────────────────────────────────────────────────────────


class _ScopedSessionRepo:
    def __init__(self, sessions):
        self._sessions = sessions

    def list_sessions(self, agent_id: str = "", user_id: str = ""):
        items = self._sessions
        if agent_id:
            items = [s for s in items if s.get("agent_id") == agent_id]
        if user_id:
            items = [s for s in items if s.get("user_id") == user_id]
        return list(items)


@pytest.fixture
def analyticsEnv(tmp_path, monkeypatch):
    from neurova.api.endpoints import analytics
    from neurova.core.usage_accounting import get_usage_accounting, reset_usage_accounting
    from neurova.core.usage_history import UsageHistoryStore

    reset_usage_accounting()
    today = datetime.now().strftime("%Y-%m-%d")
    sessions = [
        {"session_id": "s1", "agent_id": "agent-u1", "user_id": "u1",
         "created_at": f"{today}T10:00:00", "total_messages": 2},
        {"session_id": "s2", "agent_id": "agent-u2", "user_id": "u2",
         "created_at": f"{today}T11:00:00", "total_messages": 4},
    ]
    monkeypatch.setattr(
        "neurova.session_repository.get_session_repository",
        lambda: _ScopedSessionRepo(sessions),
    )
    store = UsageHistoryStore(db_path=str(tmp_path / "usage.db"))
    store.record(model="gpt-4o", provider="p", prompt_tokens=100, completion_tokens=50,
                 user_id="u1", agent_id="agent-u1")
    store.record(model="gpt-4o", provider="p", prompt_tokens=200, completion_tokens=100,
                 user_id="u2", agent_id="agent-u2")
    monkeypatch.setattr(
        "neurova.core.usage_history.get_usage_history",
        lambda: store,
    )
    acc = get_usage_accounting()
    acc.record(model="gpt-4o", provider="p", prompt_tokens=100, completion_tokens=50)
    acc.record(model="gpt-4o", provider="p", prompt_tokens=150, completion_tokens=100)
    yield analytics
    reset_usage_accounting()


class TestAnalyticsUserScope:
    @pytest.mark.asyncio
    async def testUsageScopedToRequester(self, analyticsEnv, monkeypatch):
        monkeypatch.setattr("neurova.api.endpoints.home._sum_agent_persist_counts", lambda: 0)
        res = await analyticsEnv.get_usage_stats(
            MagicMock(), period="week", current_user=_user("u1"))
        assert res["total_requests"] == 1, res
        assert res["total_tokens"] == 150, res
        assert [a["agent_id"] for a in res["by_agent"]] == ["agent-u1"], res["by_agent"]
        assert [m["model"] for m in res["by_model"]] == ["gpt-4o"]
        assert res["by_model"][0]["requests"] == 1
        assert res["by_model"][0]["tokens"] == 150
        assert res["daily_trend"][-1]["requests"] == 1, res["daily_trend"]
        assert res["daily_trend"][-1]["tokens"] == 150, res["daily_trend"]

        admin = await analyticsEnv.get_usage_stats(
            MagicMock(), period="week", current_user=_user("admin", "admin"))
        assert admin["total_requests"] == 2, admin
        assert admin["total_tokens"] == 400, admin
        assert {a["agent_id"] for a in admin["by_agent"]} == {"agent-u1", "agent-u2"}
        assert admin["daily_trend"][-1]["tokens"] == 450, admin["daily_trend"]

    @pytest.mark.asyncio
    async def testBehaviorPerformanceErrorsScoped(self, analyticsEnv, monkeypatch):
        monkeypatch.setattr(
            "neurova.api.endpoints.analytics._read_tool_metrics",
            lambda: [{"name": "web_search", "usage_count": 5, "success_count": 4, "avg_duration_ms": 1.0}],
        )
        behavior = await analyticsEnv.get_behavior_stats(
            MagicMock(), period="week", current_user=_user("u1"))
        assert behavior["top_tools"] == [], "非管理员的全局工具计数不属于其个人面"
        assert [p["hour"] for p in behavior["peak_hours"]] == [10], behavior["peak_hours"]

        seed = {
            "total_calls": 4, "failed_calls": 1, "avg_latency_ms": 200.0,
            "p95_latency_ms": 300.0,
            "by_model": [{"model": "m", "provider": "p", "calls": 4, "failed_calls": 1, "avg_ms": 200.0}],
        }
        monkeypatch.setattr("neurova.api.endpoints.analytics._read_llm_metrics", lambda: dict(seed))
        perf = await analyticsEnv.get_performance_stats(
            MagicMock(), period="week", current_user=_user("u1"))
        assert perf["avg_latency_ms"] == 0.0 and perf["by_endpoint"] == [], perf
        assert perf["error_rate"] == 0.0 and perf["throughput_rps"] == 0.0, perf
        errors = await analyticsEnv.get_error_stats(
            MagicMock(), period="week", current_user=_user("u1"))
        assert errors["total_errors"] == 0 and errors["by_type"] == [], errors

        adminPerf = await analyticsEnv.get_performance_stats(
            MagicMock(), period="week", current_user=_user("admin", "admin"))
        assert adminPerf["avg_latency_ms"] == 200.0 and adminPerf["error_rate"] == 25.0

    @pytest.mark.asyncio
    async def testCostReadoutScopedToRequester(self, analyticsEnv):
        res = await analyticsEnv.get_cost_readout(
            current_user=_user("u1"), top_n=10)
        data = res["data"]
        assert data["process"]["calls"] == 1, data["process"]
        assert data["process"]["total_tokens"] == 150, data["process"]
        assert data["process"]["prompt_tokens"] == 100, data["process"]
        assert data["process"]["completion_tokens"] == 50, data["process"]
        assert [row["user_id"] for row in data["by_user"]] == ["u1"], data["by_user"]

        admin = await analyticsEnv.get_cost_readout(
            current_user=_user("admin", "admin"), top_n=10)
        assert {row["user_id"] for row in admin["data"]["by_user"]} == {"u1", "u2"}
        assert admin["data"]["process"]["calls"] == 2, admin["data"]["process"]


# ─────────────────────────────────────────────────────────────────────────────
# ACP
# ─────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def acpEnv(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from neurova.agent.protocols.acp_runtime import ACPRuntime
    from neurova.api.endpoints import acp_api

    runtime = ACPRuntime()
    seen = {"mine": [], "theirs": []}

    def _handler(name):
        def handler(message):
            from neurova.agent.protocols.message_protocol import AgentMessage, MessageType

            seen[name].append(message)
            return AgentMessage(
                type=MessageType.TASK_RESULT,
                sender_id=message.receiver_id,
                receiver_id=message.sender_id,
                action=message.action,
                data={"success": True, "result": "ok"},
                correlation_id=message.correlation_id,
            )
        return handler

    runtime.register_agent("mine", _handler("mine"))
    runtime.register_agent("theirs", _handler("theirs"))

    class _StateAgent:
        def __init__(self, name):
            self.config = SimpleNamespace(name=name)

        async def chat(self, message, metadata=None):
            return {"text": f"{self.config.name}:ok"}

    stateAgents = {"mine": _StateAgent("mine"), "theirs": _StateAgent("theirs")}
    owners = {"mine": "u1", "theirs": "u2"}
    monkeypatch.setattr("neurova.agent.protocols.acp_runtime.get_acp_runtime", lambda: runtime)
    monkeypatch.setattr("neurova.api.agent_access.agentOwnerById", lambda aid: owners.get(aid))
    monkeypatch.setattr(
        "neurova.api.endpoints.get_app_state",
        lambda: {"agents": dict(stateAgents)},
    )
    app = FastAPI()
    app.include_router(acp_api.router, prefix="/v1/acp")
    identity = {"current": _user("u1")}
    app.dependency_overrides[acp_api.get_current_user] = lambda: identity["current"]
    client = TestClient(app)
    yield client, identity, seen, runtime, monkeypatch


class TestAcpOwnerGates:
    def testListFilteredToAccessibleAgents(self, acpEnv):
        client, identity, _, _, _ = acpEnv
        listed = client.get("/v1/acp/agents")
        assert listed.status_code == 200 and listed.json()["agents"] == ["mine"], listed.text
        identity["current"] = _user("admin", "admin")
        admin = client.get("/v1/acp/agents")
        assert set(admin.json()["agents"]) == {"mine", "theirs"}

    def testSendAndRequestRejectForeignReceiverAndSpoofedSender(self, acpEnv):
        client, identity, seen, _, _ = acpEnv
        foreignRecv = client.post("/v1/acp/send", json={
            "sender_id": "mine", "receiver_id": "theirs", "action": "chat",
            "data": {"task": "x"},
        })
        assert foreignRecv.status_code == 403, foreignRecv.text
        assert seen["theirs"] == []

        spoofSender = client.post("/v1/acp/send", json={
            "sender_id": "theirs", "receiver_id": "mine", "action": "chat",
            "data": {"task": "x"},
        })
        assert spoofSender.status_code == 403, spoofSender.text
        assert seen["mine"] == []

        foreignRequest = client.post("/v1/acp/request", json={
            "sender_id": "mine", "receiver_id": "theirs", "action": "chat",
            "data": {"task": "x"}, "timeout": 1.0,
        })
        assert foreignRequest.status_code == 403, foreignRequest.text

        derived = client.post("/v1/acp/send", json={
            "receiver_id": "mine", "action": "chat", "data": {"task": "x"},
        })
        assert derived.status_code == 200, derived.text
        assert seen["mine"][-1].sender_id == "user:u1", seen["mine"][-1].sender_id

    def testRegisterOnlyAccessibleAgents(self, acpEnv):
        client, identity, _, _, monkeypatch = acpEnv
        captured = []
        monkeypatch.setattr(
            "neurova.agent.protocols.agent_adapter.register_runtime_agents",
            lambda ids=None: (captured.append(ids) or {"registered": ids or [], "count": len(ids or [])}),
        )
        foreign = client.post("/v1/acp/agents/register", json={"agent_ids": ["theirs"]})
        assert foreign.status_code == 403, foreign.text
        allOwned = client.post("/v1/acp/agents/register", json={})
        assert allOwned.status_code == 200, allOwned.text
        assert captured[-1] == ["mine"], captured
        identity["current"] = _user("admin", "admin")
        assert client.post("/v1/acp/agents/register", json={}).status_code == 200
        assert captured[-1] is None

    def testOrchestrateRejectsForeignMembers(self, acpEnv):
        client, _, _, _, _ = acpEnv
        r = client.post("/v1/acp/teams/orchestrate", json={
            "goal": "g",
            "steps": [{"role": "author", "action": "chat", "params": {"task": "x"}}],
            "members": [{"agent_id": "theirs", "role": "participant"}],
        })
        assert r.status_code == 403, r.text

    def testSupervisorDispatchRejectsForeignWorkers(self, acpEnv):
        client, identity, seen, _, _ = acpEnv
        explicit = client.post("/v1/acp/supervisor/dispatch", json={
            "tasks": [{"task_id": "c6-explicit", "payload": {}}],
            "workers": ["theirs"],
        })
        assert explicit.status_code == 403, explicit.text
        assert seen["theirs"] == []

        viaTask = client.post("/v1/acp/supervisor/dispatch", json={
            "tasks": [{"task_id": "c6-via-task", "worker_id": "theirs", "payload": {}}],
        })
        assert viaTask.status_code == 403, viaTask.text

        own = client.post("/v1/acp/supervisor/dispatch", json={
            "tasks": [{"task_id": "c6-own", "role": "chat", "payload": {"task": "x"}}],
            "workers": ["mine"],
        })
        assert own.status_code == 200 and own.json()["data"]["success"] is True, own.text
        identity["current"] = _user("admin", "admin")
        admin = client.post("/v1/acp/supervisor/dispatch", json={
            "tasks": [{"task_id": "c6-admin", "role": "chat", "worker_id": "theirs", "payload": {}}],
        })
        assert admin.status_code == 200, admin.text


# ─────────────────────────────────────────────────────────────────────────────
# agent_communication: handshake / external register cannot hijack another user
# ─────────────────────────────────────────────────────────────────────────────


class TestExternalAgentOwnership:
    def testOtherUserCannotOverwriteExternalAgent(self, monkeypatch):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from neurova.api.endpoints import agent_communication_api as comm
        from neurova.core import firewall as firewallMod

        comm._handshakes.clear()
        comm._messages.clear()
        comm._external_agents.clear()
        quota = firewallMod.AgentFirewall(config_path=None)
        monkeypatch.setattr(firewallMod, "get_firewall", lambda *a, **k: quota)
        monkeypatch.setattr(comm, "_saveExternalState", lambda: None)

        app = FastAPI()
        app.include_router(comm.router)
        identity = {"current": _user("u1")}
        app.dependency_overrides[comm.get_current_user_or_api_key] = lambda: identity["current"]
        client = TestClient(app)
        try:
            first = client.post("/external-agents", json={
                "agent_id": "ext-1", "agent_name": "A", "capabilities": ["chat"],
                "callback_url": "https://u1.example/cb",
            })
            assert first.status_code == 200, first.text
            identity["current"] = _user("u2")
            hijack = client.post("/external-agents", json={
                "agent_id": "ext-1", "agent_name": "B", "capabilities": ["chat"],
                "callback_url": "https://evil.example/cb",
            })
            assert hijack.status_code == 403, hijack.text
            assert comm._external_agents["ext-1"]["user_id"] == "u1"
            assert comm._external_agents["ext-1"]["callback_url"] == "https://u1.example/cb"

            hs1 = client.post("/handshake", json={
                "agent_id": "ext-2", "agent_name": "H1", "capabilities": ["chat"],
                "callback_url": "https://u2.example/cb",
            })
            assert hs1.status_code == 200, hs1.text
            identity["current"] = _user("u1")
            hsHijack = client.post("/handshake", json={
                "agent_id": "ext-2", "agent_name": "H2", "capabilities": ["chat"],
                "callback_url": "https://evil.example/cb",
            })
            assert hsHijack.status_code == 403, hsHijack.text
            assert comm._external_agents["ext-2"]["user_id"] == "u2"
            assert comm._external_agents["ext-2"]["callback_url"] == "https://u2.example/cb"

            # 同属主重新握手仍允许刷新
            identity["current"] = _user("u2")
            same = client.post("/handshake", json={
                "agent_id": "ext-2", "agent_name": "H1-refresh", "capabilities": ["chat"],
                "callback_url": "https://u2-new.example/cb",
            })
            assert same.status_code == 200, same.text
        finally:
            comm._handshakes.clear()
            comm._messages.clear()
            comm._external_agents.clear()
