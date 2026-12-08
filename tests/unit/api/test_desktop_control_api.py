# -*- coding: utf-8 -*-
"""C1-2+D4（reference_ag 加固批）：桌面会话接管态 REST 面与审批属主放宽。

验收（计划 §3 C1-2）：
- 四端点 /computer/desktop/pause|resume|takeover|release（属主或 admin）；
- takeover = 暂停位 + 前台租约人工持有（owner=manual:<uid>）：agent 咽喉
  desktop_paused 拒 + agent 领租约 controller_busy——双保险；
- release：本人接管直释；agent 持租约时属主可强制剥夺；
- 归属校验：非属主非 admin 403；未知会话 404；
- 事件：pause/takeover 后 computer_action 广播 paused/controller 可选键；
- D4：desktop_review 审批端点属主可批自己的单（放宽），他用户仍 403。
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture
def client(monkeypatch, tmp_path):
    """装置：自建 FastAPI 挂 computer+governance 路由，身份可切换。"""
    from neurova.api.endpoints import computer as computer_api
    from neurova.api.endpoints import governance as governance_api

    app = FastAPI()
    app.include_router(computer_api.router, prefix="/api/v1/computer")
    app.include_router(governance_api.router, prefix="/api/v1")
    holder = {"user": {"user_id": "alice", "role": "user"}}
    app.dependency_overrides[computer_api.get_current_user] = lambda: holder["user"]
    app.dependency_overrides[governance_api.get_current_user] = lambda: holder["user"]
    # 会话摘要反查（sidecar 形态替身）
    from neurova.session_manager import get_session_manager

    monkeypatch.setattr(
        get_session_manager(), "list_sessions",
        lambda agent_id="", user_id="": [
            {"session_id": "sess-a1", "user_id": "alice", "agent_id": "ag1"},
            {"session_id": "sess-b2", "user_id": "bob", "agent_id": "ag2"},
        ],
    )
    yield TestClient(app), holder


def _identity(client, uid, role="user"):
    # 身份替身只造 dict；装配面取数一律走 tests.route_table（口径单源），
    # 这里不再裸读 client.app.routes（挂载包装没有 .path，读了也拿不到叶子）。
    client.app.dependency_overrides  # noqa: B018 - 保持 overrides 存活性可读
    return {"user_id": uid, "role": role}


class TestDesktopControlEndpoints:
    def test_owner_can_pause_and_agent_lane_rejects(self, client, monkeypatch):
        tc, holder = client
        holder["user"] = {"user_id": "alice", "role": "user"}
        resp = tc.post("/api/v1/computer/desktop/pause", json={"session_id": "sess-a1"})
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["paused"] is True
        # agent 咽喉同会话被拒（同租户上下文）
        from neurova.auth.user_group_model import currentUserTenantId
        from neurova.computer_use.actions import _holdDesktopLane
        from neurova.core.turn_context import set_turn_identity
        from neurova.computer_use import desktop_pause as dp

        monkeypatch.setattr(
            "neurova.auth.user_group_model.currentUserTenantId",
            lambda: dp.__dict__.get("_t", None) or currentUserTenantId(),
        )
        set_turn_identity("", session_id="sess-a1")
        with pytest.raises(Exception) as exc:
            _holdDesktopLane("computer_click")
        assert getattr(exc.value, "code", "") == "desktop_paused"

    def test_non_owner_non_admin_403(self, client):
        tc, holder = client
        holder["user"] = {"user_id": "mallory", "role": "user"}
        resp = tc.post("/api/v1/computer/desktop/pause", json={"session_id": "sess-b2"})
        assert resp.status_code == 403, resp.text

    def test_unknown_session_404(self, client):
        tc, holder = client
        holder["user"] = {"user_id": "alice", "role": "user"}
        resp = tc.post("/api/v1/computer/desktop/pause", json={"session_id": "nope"})
        assert resp.status_code == 404, resp.text

    def test_takeover_dual_guard(self, client, monkeypatch):
        """takeover：暂停位 + 租约人工持有——agent 咽喉与领租约双双被拒。"""
        tc, holder = client
        holder["user"] = {"user_id": "alice", "role": "user"}
        from neurova.computer_use import foreground_lease

        foreground_lease.resetForTest()
        resp = tc.post("/api/v1/computer/desktop/takeover", json={"session_id": "sess-a1"})
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["controller"] == "manual:alice"
        # agent 路径双闸
        from neurova.core.turn_context import set_turn_identity
        from neurova.computer_use.actions import _holdDesktopLane

        set_turn_identity("", session_id="sess-a1")
        with pytest.raises(Exception) as exc:
            _holdDesktopLane("computer_click")
        assert getattr(exc.value, "code", "") == "desktop_paused"
        assert foreground_lease.acquireForegroundLease("agent-session") is None
        # release 恢复
        resp = tc.post("/api/v1/computer/desktop/release", json={"session_id": "sess-a1"})
        assert resp.status_code == 200, resp.text
        assert foreground_lease.currentOwner() is None

    def test_release_forcibly_deprivates_agent_lease(self, client):
        """agent 持租约时，属主 release 强制剥夺（会话内控制权切换）。"""
        tc, holder = client
        holder["user"] = {"user_id": "alice", "role": "user"}
        from neurova.computer_use import foreground_lease

        foreground_lease.resetForTest()
        assert foreground_lease.acquireForegroundLease("sess-a1") is not None
        resp = tc.post("/api/v1/computer/desktop/release", json={"session_id": "sess-a1"})
        assert resp.status_code == 200, resp.text
        assert foreground_lease.currentOwner() is None


class TestBroadcastCarriesState:
    def test_pause_broadcasts_paused_key(self, client, monkeypatch):
        tc, holder = client
        holder["user"] = {"user_id": "alice", "role": "user"}
        from neurova.sync import session_sync_manager as ssm

        captured = {}

        class _FakeManager:
            def register_or_create_session(self, **kwargs):
                return None

            async def broadcast_event(self, session_id, event):
                captured.setdefault("payloads", []).append(event.payload)

        monkeypatch.setattr(ssm, "get_session_sync_manager", lambda: _FakeManager())
        tc.post("/api/v1/computer/desktop/pause", json={"session_id": "sess-a1"})
        payloads = captured.get("payloads") or []
        assert payloads and payloads[-1].get("paused") is True, payloads
        assert payloads[-1].get("controller") == "user"


class TestApproveOwnerWidening:
    def test_owner_can_approve_own_review(self, client, monkeypatch):
        """D4：desktop_review 单据属主可批（原 admin-only）。"""
        tc, holder = client
        holder["user"] = {"user_id": "alice", "role": "user"}
        from neurova.security.approval_manager import get_approval_manager

        am = get_approval_manager()
        rid = am.create_approval_request(
            agent_id="ag1", user_id="alice", command="desktop::computer_click",
            metadata={"kind": "desktop_review", "tool_name": "computer_click",
                      "params": {"x": 1, "y": 2}},
        ).request_id
        resp = tc.post(f"/api/v1/approvals/{rid}/approve", json={"approved_by": "alice"})
        assert resp.status_code == 200, resp.text

    def test_other_user_still_403(self, client):
        tc, holder = client
        holder["user"] = {"user_id": "mallory", "role": "user"}
        from neurova.security.approval_manager import get_approval_manager

        am = get_approval_manager()
        rid = am.create_approval_request(
            agent_id="ag1", user_id="alice", command="desktop::computer_click",
            metadata={"kind": "desktop_review", "tool_name": "computer_click",
                      "params": {"x": 1, "y": 2}},
        ).request_id
        resp = tc.post(f"/api/v1/approvals/{rid}/approve", json={"approved_by": "mallory"})
        assert resp.status_code == 403, resp.text
