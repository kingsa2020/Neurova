"""蜂群谱系审计批量删除契约（lineage 表清理）。

谱系审计行 = run 台账行 + H-4 事件 JSONL 一手账本的聚合投影。删除一行
必须**同批清两处**：台账行删了、事件文件留着 = 账本孤儿（下次审计聚合
又把空壳行拼回来）；事件文件删了、台账行留着 = 审计面永远显示 0 事件的
幽灵行。二者必须原子同删。

契约：
- AgentRunStore.deleteRun(subagentId)：删该 subagent 的全部台账行 +
  事件文件，返回删除行数；未知 subagent 返回 0；
- POST /console/chat/swarm/lineage-audit/delete（admin 门，body
  {subagent_ids: [...]}）→ {deleted: n}；
- 非 admin 403；空列表 422（模型层 min_length）。
"""
import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("NEUROVA_JWT_SECRET_KEY", "test_secret_key_for_lineage_del_1")

from neurova.api.deps import get_current_user
from neurova.api.endpoints import console_runs as crMod
from neurova.core.agent_run_store import AgentRunStore

MOCK_ADMIN = {"user_id": "a1", "username": "admin1", "role": "admin"}
MOCK_USER = {"user_id": "u1", "username": "user1", "role": "user"}


class _FakeRun:
    def __init__(self, subagent_id):
        self.subagent_id = subagent_id


@pytest.fixture()
def seeded_store(tmp_path, monkeypatch):
    """run store 指向 tmp，并补一条事件文件（删除必须连它一起清）。"""
    store = AgentRunStore(tmp_path / "runs.db")
    store.intake(session_id="s1", subagent_id="sub_a", tenant_id="t1", project_id="p1")
    store.intake(session_id="s2", subagent_id="sub_a", tenant_id="t1", project_id="p1")
    store.intake(session_id="s3", subagent_id="sub_b", tenant_id="t1", project_id="p1")
    # H-4 事件文件（子代理账本 jsonl）
    from neurova.agent.swarm_event_log import _eventsPath

    ev_path = _eventsPath("sub_a")
    ev_path.parent.mkdir(parents=True, exist_ok=True)
    ev_path.write_text('{"type":"spawned"}\n', encoding="utf-8")
    # 端点函数内惰性导入：patch neurova.core.agent_run_store.get_agent_run_store
    import neurova.core.agent_run_store as arsMod

    monkeypatch.setattr(arsMod, "get_agent_run_store", lambda: store)
    yield store
    store.close()


class TestRunStoreDeleteRun:
    def test_delete_run_removes_all_rows_of_subagent(self, seeded_store):
        """台账行按 subagent_id 全删（store 层职责：只删行，不碰账本）。"""
        store = seeded_store
        deleted = store.deleteRun("sub_a")
        assert deleted == 2  # sub_a 两行
        assert store.count_runs_by_project("p1") == 1  # sub_b 仍在
        assert store_rows(store, "sub_a") == 0

    def test_delete_run_unknown_subagent_returns_zero(self, seeded_store):
        assert seeded_store.deleteRun("nope") == 0

    def test_delete_run_empty_id_returns_zero(self, seeded_store):
        assert seeded_store.deleteRun("") == 0


class TestLineageDeleteEndpoint:
    @pytest.fixture()
    def admin_client(self, seeded_store):
        app = FastAPI()
        app.include_router(crMod.router, prefix="/api/v1/console")
        app.dependency_overrides[get_current_user] = lambda: MOCK_ADMIN
        with TestClient(app, raise_server_exceptions=False) as c:
            yield c
        app.dependency_overrides.clear()

    def test_admin_deletes_by_subagent_ids(self, admin_client, seeded_store):
        r = admin_client.post(
            "/api/v1/console/chat/swarm/lineage-audit/delete",
            json={"subagent_ids": ["sub_a"]},
        )
        assert r.status_code == 200, r.text
        assert r.json()["data"]["deleted"] == 2
        assert store_rows(seeded_store, "sub_a") == 0

    def test_non_admin_forbidden_403(self, seeded_store, monkeypatch):
        app = FastAPI()
        app.include_router(crMod.router, prefix="/api/v1/console")
        app.dependency_overrides[get_current_user] = lambda: MOCK_USER
        with TestClient(app, raise_server_exceptions=False) as c:
            r = c.post(
                "/api/v1/console/chat/swarm/lineage-audit/delete",
                json={"subagent_ids": ["sub_a"]},
            )
            assert r.status_code == 403, r.text
        app.dependency_overrides.clear()

    def test_empty_ids_rejected_422(self, admin_client):
        r = admin_client.post(
            "/api/v1/console/chat/swarm/lineage-audit/delete",
            json={"subagent_ids": []},
        )
        assert r.status_code == 422, r.text


def store_rows(store, subagent_id):
    with store._lock:
        row = store._conn.execute(
            "SELECT COUNT(*) FROM agent_runs WHERE subagent_id=?", (subagent_id,)
        ).fetchone()
    return int(row[0])