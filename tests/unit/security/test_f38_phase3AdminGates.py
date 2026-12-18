# -*- coding: utf-8 -*-
"""F-38：phase3 全局运维面收 admin；agent_id 作用域动作过 requireAgentOwner；逐端点权限矩阵。"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api import auth as authMod
from neurova.api.endpoints import phase3_api

BASE = "/v1/phase3"
U1 = {"user_id": "u1", "username": "u1", "role": "user", "neuser_id": "u1"}
U2 = {"user_id": "u2", "username": "u2", "role": "user", "neuser_id": "u2"}
ADMIN = {"user_id": "admin", "username": "admin", "role": "admin", "neuser_id": "admin"}


class _FakeEvent:
    def to_dict(self):
        return {"event_id": "evt_1", "event_type": "x", "agent_id": "mine"}


class _FakeOutbox:
    def __init__(self):
        self.calls = []

    def publish(self, **kwargs):
        self.calls.append(("publish", kwargs))
        return _FakeEvent()

    def get_agent_events(self, agent_id, status_filter=None):
        self.calls.append(("get_agent_events", agent_id, status_filter))
        return [_FakeEvent()]

    def process_pending_events(self):
        self.calls.append(("process_pending_events",))
        return 0

    def get_stats(self):
        self.calls.append(("get_stats",))
        return {"total_events": 0, "success_rate": 0.0}

    def cleanup_old_events(self, keep_days=7):
        self.calls.append(("cleanup_old_events", keep_days))
        return 0


class _FakeAlerts:
    def __init__(self):
        self.calls = []

    def set_threshold(self, agent_id, threshold_usd):
        self.calls.append(("set_threshold", agent_id, threshold_usd))

    def check_threshold(self, agent_id, cost_usd):
        self.calls.append(("check_threshold", agent_id, cost_usd))
        return False

    def reset_spend(self, agent_id):
        self.calls.append(("reset_spend", agent_id))


@pytest.fixture
def phase3Env(monkeypatch):
    outbox = _FakeOutbox()
    alerts = _FakeAlerts()
    hookCalls = []
    monkeypatch.setattr(phase3_api, "get_outbox_handler", lambda: outbox)
    monkeypatch.setattr(phase3_api, "get_cost_alert_system", lambda: alerts)
    monkeypatch.setattr(phase3_api, "reset_outbox_handler", lambda: hookCalls.append("reset_outbox"))
    monkeypatch.setattr(phase3_api, "reset_cost_alert_system", lambda: hookCalls.append("reset_alerts"))
    import neurova.collaboration.cost_ledger_integration as cli
    monkeypatch.setattr(cli, "on_agent_created", lambda *a, **k: hookCalls.append(("agent_created", a)))
    monkeypatch.setattr(cli, "on_session_started", lambda *a, **k: hookCalls.append(("session_started", a)))
    monkeypatch.setattr(cli, "on_task_completed", lambda *a, **k: hookCalls.append(("task_completed", a)))
    monkeypatch.setattr(
        "neurova.api.agent_access.agentOwnerById",
        lambda aid: {"mine": "u1", "theirs": "u2"}.get(aid),
    )
    holder = {"user": dict(U1)}
    app = FastAPI()
    app.include_router(phase3_api.router, prefix="/v1")
    app.dependency_overrides[authMod.get_current_user] = lambda: holder["user"]
    return TestClient(app), holder, outbox, alerts, hookCalls


class TestGlobalOpsAdminOnly:
    def testNonAdminRejectedOnOutboxAndResetOperations(self, phase3Env):
        client, holder, outbox, alerts, hookCalls = phase3Env
        holder["user"] = dict(U1)
        publish = client.post(
            f"{BASE}/outbox/publish",
            params={"event_type": "x", "agent_id": "mine"},
            json={},
        )
        process = client.post(f"{BASE}/outbox/process-pending")
        stats = client.get(f"{BASE}/outbox/stats")
        cleanup = client.post(f"{BASE}/cleanup-old-events")
        reset = client.post(f"{BASE}/reset")
        assert publish.status_code == 403, publish.text
        assert process.status_code == 403, process.text
        assert stats.status_code == 403, stats.text
        assert cleanup.status_code == 403, cleanup.text
        assert reset.status_code == 403, reset.text
        assert outbox.calls == [], f"非管理员触达了 outbox 运行态：{outbox.calls}"
        assert hookCalls == [], f"非管理员触达了 reset：{hookCalls}"

    def testAdminCanRunGlobalOps(self, phase3Env):
        client, holder, outbox, alerts, hookCalls = phase3Env
        holder["user"] = dict(ADMIN)
        publish = client.post(
            f"{BASE}/outbox/publish",
            params={"event_type": "x", "agent_id": "mine"},
            json={},
        )
        assert publish.status_code == 200, publish.text
        assert client.post(f"{BASE}/outbox/process-pending").status_code == 200
        assert client.get(f"{BASE}/outbox/stats").status_code == 200
        assert client.post(f"{BASE}/cleanup-old-events").status_code == 200
        assert client.post(f"{BASE}/reset").status_code == 200
        assert len(outbox.calls) == 4
        assert set(hookCalls) == {"reset_outbox", "reset_alerts"}


class TestAgentScopedOwnerGates:
    def testEventsReadOwnerScoped(self, phase3Env):
        client, holder, outbox, _, _ = phase3Env
        holder["user"] = dict(U2)
        assert client.get(f"{BASE}/outbox/events/mine").status_code == 403
        assert outbox.calls == [], "非属主读取了他人 agent 事件"
        holder["user"] = dict(U1)
        assert client.get(f"{BASE}/outbox/events/mine").status_code == 200
        holder["user"] = dict(ADMIN)
        assert client.get(f"{BASE}/outbox/events/mine").status_code == 200

    def testAlertsMutationsOwnerScoped(self, phase3Env):
        client, holder, _, alerts, _ = phase3Env
        holder["user"] = dict(U2)
        calls = [
            client.post(f"{BASE}/alerts/threshold/set",
                        params={"agent_id": "mine", "threshold_usd": 5.0}),
            client.post(f"{BASE}/alerts/check/mine", params={"cost_usd": 1.0}),
            client.post(f"{BASE}/alerts/reset/mine"),
        ]
        assert [r.status_code for r in calls] == [403, 403, 403], [r.text for r in calls]
        assert alerts.calls == [], f"非属主改动了他人成本告警态：{alerts.calls}"

        holder["user"] = dict(U1)
        assert client.post(f"{BASE}/alerts/threshold/set",
                           params={"agent_id": "mine", "threshold_usd": 5.0}).status_code == 200
        assert client.post(f"{BASE}/alerts/check/mine", params={"cost_usd": 1.0}).status_code == 200
        assert client.post(f"{BASE}/alerts/reset/mine").status_code == 200
        assert len(alerts.calls) == 3

    def testHooksRequireAgentOwner(self, phase3Env):
        client, holder, _, _, hookCalls = phase3Env
        holder["user"] = dict(U2)
        assert client.post(f"{BASE}/hooks/agent-created",
                           params={"agent_id": "mine", "company_id": "c"}).status_code == 403
        assert client.post(f"{BASE}/hooks/session-started",
                           params={"session_id": "s1", "agent_id": "mine", "user_id": "u2"}).status_code == 403
        assert client.post(f"{BASE}/hooks/task-completed",
                           params={"task_id": "t1", "agent_id": "mine"}).status_code == 403
        assert hookCalls == [], "非属主触发了他人 agent 生命周期 hook"

        holder["user"] = dict(U1)
        assert client.post(f"{BASE}/hooks/agent-created",
                           params={"agent_id": "mine", "company_id": "c"}).status_code == 200
        assert client.post(f"{BASE}/hooks/session-started",
                           params={"session_id": "s1", "agent_id": "mine", "user_id": "u1"}).status_code == 200
        assert client.post(f"{BASE}/hooks/task-completed",
                           params={"task_id": "t1", "agent_id": "mine"}).status_code == 200
        assert len(hookCalls) == 3

    def testUnownedAgentOnlyAdmin(self, phase3Env):
        client, holder, _, _, _ = phase3Env
        holder["user"] = dict(U1)
        assert client.get(f"{BASE}/outbox/events/default").status_code == 403
        assert client.post(f"{BASE}/alerts/reset/default").status_code == 403
        assert client.post(f"{BASE}/hooks/task-completed",
                           params={"task_id": "t1", "agent_id": "default"}).status_code == 403
        holder["user"] = dict(ADMIN)
        assert client.get(f"{BASE}/outbox/events/default").status_code == 200
        assert client.post(f"{BASE}/alerts/reset/default").status_code == 200
