"""P1-2 记忆待确认队列 API 契约测试。

端点契约（/api/v1/memory 前缀）：
- GET  /pending              → 待审清单（本人提议；admin 全量）
- POST /pending/{id}/confirm → 确认入主库（调真实 remember；admin/提议人）
- POST /pending/{id}/reject  → 拒绝记指纹（admin/提议人）
- GET  /pending/decisions    → 裁决历史（仅 admin）
"""

from tests.auth_headers import bearerHeaders
import os
import types
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("NEUROVA_JWT_SECRET_KEY", "test_secret_key_for_p0_fixes_0123456789")

from neurova.api import auth as memory_auth
from neurova.api.endpoints.memory import router as memory_router
from neurova.api.error_handlers import register_error_handlers
from neurova.memory.pending_memory import PendingMemoryStore
from neurova.cognitive_layers.memory_layer.manager import MemoryManager

ALICE = {"user_id": "1", "username": "alice", "role": "user", "neuser_id": "1"}
ADMIN = {"user_id": "9", "username": "admin", "role": "admin", "neuser_id": "9"}

PREFIX = "/api/v1/memory"


@pytest.fixture
def api(tmp_path, monkeypatch):
    store = PendingMemoryStore(db_path=str(tmp_path / "pending.db"))
    monkeypatch.setattr(
        "neurova.memory.pending_memory.get_pending_memory_store", lambda: store
    )
    mm = MagicMock()
    mm.remember.return_value = "mem_confirmed"
    app = FastAPI()
    app.include_router(memory_router, prefix=PREFIX)
    register_error_handlers(app)
    holder = {"user": dict(ALICE)}
    app.dependency_overrides[memory_auth.get_current_user_or_default] = lambda: holder["user"]
    client = TestClient(app, headers=bearerHeaders("1"))
    return client, holder, store, mm


def _propose(store, content="待确认内容", by="1"):
    return store.propose(
        content=content, proposed_by=by, scope=("default", "1", "1", "direct"),
    )


class TestPendingApi:
    def test_list_shows_own_proposals_only(self, api):
        client, holder, store, mm = api
        _propose(store, "alice 的提议", by="1")
        _propose(store, "bob 的提议", by="2")

        resp = client.get(f"{PREFIX}/pending")
        assert resp.status_code == 200
        items = resp.json()["data"]["items"]
        assert [i["content"] for i in items] == ["alice 的提议"]

        holder["user"] = dict(ADMIN)
        items = client.get(f"{PREFIX}/pending").json()["data"]["items"]
        assert len(items) == 2

    def test_list_filters_scoped_rows_for_non_admin(self, api):
        client, holder, store, mm = api
        scope_a = ("agent-a", "1", "1", "direct")
        scope_b = ("agent-a", "2", "2", "direct")
        store.propose("A 的候选", proposed_by="1", scope=scope_a)
        store.propose("B 的候选", proposed_by="1", scope=scope_b)
        items = client.get(f"{PREFIX}/pending", params={"agent_id": "agent-a"}).json()["data"]["items"]
        assert [item["content"] for item in items] == ["A 的候选"]

    def test_unscoped_legacy_row_is_not_visible_to_non_admin(self, api):
        client, holder, store, mm = api
        _propose(store, "无作用域历史候选", by="1")
        items = client.get(f"{PREFIX}/pending", params={"agent_id": "agent-b"}).json()["data"]["items"]
        assert items == []

    def test_admin_list_is_scoped_by_agent_and_chat(self, api):
        client, holder, store, _mm = api
        holder["user"] = dict(ADMIN)
        direct = store.propose(
            "direct 候选", proposed_by="distiller",
            scope=("agent-a", "1", "1", "direct"),
        )
        store.propose(
            "room 候选", proposed_by="distiller",
            scope=("agent-a", "1", "1", "room:r"),
        )
        store.propose(
            "其他 Agent 候选", proposed_by="distiller",
            scope=("agent-b", "1", "1", "direct"),
        )
        store.propose("无作用域候选", proposed_by="distiller")
        items = client.get(
            f"{PREFIX}/pending", params={"agent_id": "agent-a", "chat_scope": "direct"},
        ).json()["data"]["items"]
        assert [item["id"] for item in items] == [direct["id"]]

    def test_admin_decisions_are_scoped_by_agent_and_chat(self, api):
        client, holder, store, _mm = api
        holder["user"] = dict(ADMIN)
        direct = store.propose(
            "direct 拒绝候选", proposed_by="distiller",
            scope=("agent-a", "1", "1", "direct"),
        )
        room = store.propose(
            "room 拒绝候选", proposed_by="distiller",
            scope=("agent-a", "1", "1", "room:r"),
        )
        store.reject(direct["id"])
        store.reject(room["id"])
        items = client.get(
            f"{PREFIX}/pending/decisions",
            params={"status": "rejected", "agent_id": "agent-a", "chat_scope": "direct"},
        ).json()["data"]["items"]
        assert [item["id"] for item in items] == [direct["id"]]

    def test_admin_confirm_uses_candidate_owner_scope(self, api):
        client, holder, store, mm = api
        holder["user"] = dict(ADMIN)
        rec = store.propose(
            "A 的候选", proposed_by="distiller",
            scope=("agent-a", "1", "1", "direct"),
        )
        with patch("neurova.api.endpoints.memory.pending.get_memory_manager", return_value=mm) as resolve:
            resp = client.post(
                f"{PREFIX}/pending/{rec['id']}/confirm", json={"note": ""},
                params={"agent_id": "agent-a"},
            )
        assert resp.status_code == 200, resp.text
        assert resolve.call_args.args[0] == "agent-a"
        assert resolve.call_args.args[1]["user_id"] == "1"

    def test_admin_confirm_rejects_scope_mismatch_and_unscoped_row(self, api):
        client, holder, store, mm = api
        holder["user"] = dict(ADMIN)
        room = store.propose(
            "房间候选", proposed_by="distiller",
            scope=("default", "1", "1", "room:r"),
        )
        unscoped = store.propose("无作用域候选", proposed_by="distiller")
        with patch("neurova.api.endpoints.memory.pending.get_memory_manager", return_value=mm):
            assert client.post(
                f"{PREFIX}/pending/{room['id']}/confirm", json={},
            ).status_code == 403
            assert client.post(
                f"{PREFIX}/pending/{unscoped['id']}/confirm", json={},
            ).status_code == 403

    def test_confirm_calls_remember_and_returns_memory_id(self, api):
        client, holder, store, mm = api
        rec = _propose(store, by="1")
        with patch("neurova.api.endpoints.memory.pending.get_memory_manager", return_value=mm):
            resp = client.post(f"{PREFIX}/pending/{rec['id']}/confirm", json={"note": ""})
        assert resp.status_code == 200
        assert resp.json()["data"]["memory_id"] == "mem_confirmed"
        mm.remember.assert_called_once()
        assert store.list_pending() == []

    def test_room_candidate_requires_matching_scope_and_confirms_with_metadata(self, api):
        client, holder, store, mm = api
        rec = store.propose(
            "房间候选", proposed_by="1", scope=("default", "1", "1", "room:r"),
        )
        assert client.get(f"{PREFIX}/pending").json()["data"]["items"] == []
        visible = client.get(
            f"{PREFIX}/pending", params={"chat_scope": "room:r"},
        ).json()["data"]["items"]
        assert [item["id"] for item in visible] == [rec["id"]]
        assert client.post(f"{PREFIX}/pending/{rec['id']}/confirm", json={}).status_code == 403
        with patch("neurova.api.endpoints.memory.pending.get_memory_manager", return_value=mm):
            resp = client.post(
                f"{PREFIX}/pending/{rec['id']}/confirm", json={},
                params={"chat_scope": "room:r"},
            )
        assert resp.status_code == 200, resp.text
        assert mm.remember.call_args.kwargs["metadata"]["chat_scope"] == "room:r"

    def test_confirm_preserves_event_time(self, api):
        """蒸馏事件日期经待审、裁决进入主记忆 occurred_at，不能退化成当前时间。"""
        client, holder, store, mm = api
        holder["user"] = dict(ADMIN)
        rec = store.propose(
            "用户将在下周五前往上海出差", proposed_by="distiller",
            scope=("default", "1", "1", "direct"), event_time="2026-12-11",
        )
        assert store.get(rec["id"])["event_time"] == "2026-12-11"
        with patch("neurova.api.endpoints.memory.pending.get_memory_manager", return_value=mm):
            resp = client.post(f"{PREFIX}/pending/{rec['id']}/confirm", json={"note": ""})
        assert resp.status_code == 200, resp.text
        assert mm.remember.call_args.kwargs["occurred_at"] == "2026-12-11"

    def test_entities_survive_restart_and_reach_confirmed_memory(self, api):
        client, holder, store, mm = api
        rec = store.propose(
            "张三将在上海发布项目", proposed_by="1",
            scope=("default", "1", "1", "direct"), entities=["张三", "上海"],
        )
        assert store.get(rec["id"])["entities"] == ["张三", "上海"]
        reopened = PendingMemoryStore(db_path=store._db_path)
        try:
            assert reopened.get(rec["id"])["entities"] == ["张三", "上海"]
        finally:
            reopened.close()
        with patch("neurova.api.endpoints.memory.pending.get_memory_manager", return_value=mm):
            resp = client.post(f"{PREFIX}/pending/{rec['id']}/confirm", json={})
        assert resp.status_code == 200, resp.text
        assert mm.remember.call_args.kwargs["metadata"]["entities"] == ["张三", "上海"]

    def test_confirm_stranger_forbidden(self, api):
        client, holder, store, mm = api
        rec = _propose(store, by="1")
        holder["user"] = {"user_id": "2", "username": "bob", "role": "user", "neuser_id": "2"}
        resp = client.post(f"{PREFIX}/pending/{rec['id']}/confirm", json={"note": ""})
        assert resp.status_code == 403

    def test_admin_confirm_writes_real_candidate_owner_scope(self, tmp_path, monkeypatch):
        store = PendingMemoryStore(db_path=str(tmp_path / "pending-real.db"))
        manager = MemoryManager(
            db_path=str(tmp_path / "memory-real.db"), agent_id="default",
            neuser_id="default", user_id="default", enable_buffer=False,
        )
        agent = types.SimpleNamespace(
            memory_manager=manager,
            config=types.SimpleNamespace(owner_user_id="9"),
        )
        state = types.SimpleNamespace(agents={"default": agent}, get_agent=lambda *a, **k: agent)
        monkeypatch.setattr("neurova.api.app.get_app_state", lambda: state)
        monkeypatch.setattr("neurova.memory.pending_memory.get_pending_memory_store", lambda: store)
        app = FastAPI()
        app.include_router(memory_router, prefix=PREFIX)
        register_error_handlers(app)
        app.dependency_overrides[memory_auth.get_current_user_or_default] = lambda: dict(ADMIN)
        rec = store.propose(
            "真实属主写入", proposed_by="distiller",
            scope=("default", "1", "1", "direct"),
        )
        try:
            with TestClient(app, headers=bearerHeaders("9")) as client:
                resp = client.post(f"{PREFIX}/pending/{rec['id']}/confirm", json={})
            assert resp.status_code == 200, resp.text
            memoryId = resp.json()["data"]["memory_id"]
            with manager.request_scope(neuser_id="1", user_id="1"):
                assert manager.get_memory(memoryId)["content"] == "真实属主写入"
            with manager.request_scope(neuser_id="9", user_id="9"):
                assert manager.get_memory(memoryId) is None
        finally:
            store.close()

    def test_reject_blocks_reproposals(self, api):
        client, holder, store, mm = api
        rec = _propose(store, "会拒绝的内容", by="1")
        resp = client.post(f"{PREFIX}/pending/{rec['id']}/reject", json={"note": "不准确"})
        assert resp.status_code == 200

        # 同内容再提议：被指纹拦下（不产生新待审）
        store.propose(
            content="会拒绝的内容", proposed_by="1",
            scope=("default", "1", "1", "direct"),
        )
        assert store.list_pending() == []

    def test_decisions_admin_only(self, api):
        client, holder, store, mm = api
        rec = _propose(store, by="1")
        with patch("neurova.api.endpoints.memory.pending.get_memory_manager", return_value=mm):
            confirm_resp = client.post(f"{PREFIX}/pending/{rec['id']}/confirm", json={"note": ""})
        assert confirm_resp.status_code == 200, confirm_resp.text

        assert client.get(f"{PREFIX}/pending/decisions").status_code == 403
        holder["user"] = dict(ADMIN)
        resp = client.get(f"{PREFIX}/pending/decisions")
        assert resp.status_code == 200
        assert len(resp.json()["data"]["items"]) == 1
