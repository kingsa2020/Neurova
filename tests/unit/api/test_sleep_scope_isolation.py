"""睡眠 HTTP 的 Agent 属主与四元作用域隔离（真实 MemoryManager）。"""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api.auth import create_access_token
from neurova.cognitive_layers.memory_layer.manager import MemoryManager
from neurova.cognitive_layers.memory_layer.sleep import SleepConsolidation
from neurova.core.turn_context import get_turn_chat_scope, set_turn_chat_scope


SCOPE_A = ("agent-a", "tenant-a", "user-a", "direct")
SCOPE_B = ("agent-a", "tenant-a", "user-b", "direct")
SCOPE_C = ("agent-a", "tenant-a", "user-a", "room:r")


def _headers(user="user-a"):
    return {"Authorization": "Bearer " + create_access_token({
        "sub": user, "username": user, "role": "user",
        "neuser_id": "tenant-a", "tenant_id": "tenant-a",
    })}


@pytest.fixture
def scopedApi(tmp_path):
    from neurova.api.endpoints import sleep as sleepApi

    manager = MemoryManager(
        db_path=str(tmp_path / "memory.db"), agent_id="agent-a",
        neuser_id="tenant-a", user_id="user-a", enable_buffer=False,
    )
    for scope, suffix in ((SCOPE_A, "a"), (SCOPE_B, "b"), (SCOPE_C, "c")):
        with manager.request_scope(neuser_id=scope[1], user_id=scope[2]):
            set_turn_chat_scope(scope[3])
            try:
                for index in (1, 2):
                    manager.remember(
                        f"用户偏好咖啡 {suffix}{index}", id=f"{suffix}{index}",
                        metadata={"chat_scope": scope[3]},
                    )
            finally:
                set_turn_chat_scope(None)

    sleep = SleepConsolidation(memory_manager=manager)
    sleep._dream_logs = [
        {"dream_id": f"dream-{label}", "agent_id": "agent-a", "timestamp": 1.0,
         "memories_involved": [f"{label}1", f"{label}2"]}
        for label in ("a", "b", "c")
    ]
    sleep._merge_history = [
        {"merge_id": f"merge-{label}", "agent_id": "agent-a", "timestamp": 1.0,
         "source_memories": [f"{label}1", f"{label}2"], "target_memory": f"{label}1"}
        for label in ("a", "b", "c")
    ]
    sleep._insights = [
        {"insight_id": f"insight-{label}", "dream_id": "", "agent_id": "agent-a",
         "timestamp": 1.0, "related_memories": [f"{label}1", f"{label}2"]}
        for label in ("a", "b", "c")
    ]
    sleep._conflict_resolutions = [
        {"id": f"conflict-{label}", "agent_id": "agent-a",
         "source_memories": [f"{label}1", f"{label}2"]}
        for label in ("a", "b", "c")
    ]
    # 无来源的旧记录既不能证明归属，也不能靠 agent_id 放行。
    sleep._merge_history.append({
        "merge_id": "merge-legacy", "agent_id": "agent-a", "timestamp": 0.0,
    })
    sleep._induction_logs = [
        {"timestamp": 1.0, "enabled": True, "scope": list(scope)}
        for scope in (SCOPE_A, SCOPE_B, SCOPE_C)
    ]
    agent = SimpleNamespace(
        config=SimpleNamespace(agent_id="agent-a", owner_user_id="user-a", neuser_id="tenant-a"),
        sleep_consolidation=sleep, memory_manager=manager,
    )
    app = FastAPI()
    app.include_router(sleepApi.router, prefix="/api/v1/sleep")
    client = TestClient(app)
    yield client, sleepApi, agent, manager, sleep
    manager.close()


@pytest.mark.parametrize("method,path", [
    ("GET", "/status"), ("GET", "/settings"),
    ("PUT", "/settings"), ("GET", "/dreams"),
    ("GET", "/dreams/dream-a"), ("GET", "/insights"),
    ("GET", "/insights/insight-a"), ("GET", "/merges"),
    ("GET", "/merges/merge-a"), ("GET", "/conflicts"),
    ("GET", "/conflicts/conflict-a"),
    ("POST", "/conflicts/conflict-a/resolve"),
    ("GET", "/inductions"), ("POST", "/wake"), ("POST", "/sleep"),
])
def test_nonOwnerCannotUseAnySleepHandler(scopedApi, monkeypatch, method, path):
    client, sleepApi, agent, _manager, _sleep = scopedApi
    monkeypatch.setattr("neurova.api.endpoints.get_agent_instance", lambda agent_id: agent)
    response = client.request(method, f"/api/v1/sleep/agent-a{path}", headers=_headers("user-b"))
    assert response.status_code == 403


def test_historyOnlyDisclosesCurrentFourPartScope(scopedApi, monkeypatch):
    client, sleepApi, agent, _manager, _sleep = scopedApi
    monkeypatch.setattr("neurova.api.endpoints.get_agent_instance", lambda agent_id: agent)
    for collection, prefix in (("dreams", "dream"), ("merges", "merge"),
                               ("insights", "insight"), ("conflicts", "conflict"),
                               ("inductions", None)):
        response = client.get(f"/api/v1/sleep/agent-a/{collection}", headers=_headers())
        assert response.status_code == 200
        rows = response.json()
        if prefix:
            assert [row[f"{prefix}_id" if prefix != "conflict" else "id"] for row in rows] == [f"{prefix}-a"]
        else:
            assert [row["scope"] for row in rows] == [list(SCOPE_A)]
    for path, key in (("/dreams/dream-b", "dream_id"),
                      ("merges/merge-b", "merge_id"),
                      ("insights/insight-b", "insight_id"),
                      ("conflicts/conflict-b", "id")):
        response = client.get(f"/api/v1/sleep/agent-a{path}", headers=_headers())
        assert response.status_code == 404


def test_conflictResolveChecksOwnershipAndRequestScope(scopedApi, monkeypatch):
    client, sleepApi, agent, manager, sleep = scopedApi
    monkeypatch.setattr("neurova.api.endpoints.get_agent_instance", lambda agent_id: agent)
    response = client.post(
        "/api/v1/sleep/agent-a/conflicts/conflict-b/resolve",
        json={"resolution": "keep_longest", "apply_to_store": True}, headers=_headers(),
    )
    assert response.status_code == 404
    assert sleep.get_conflict_resolutions()[1].get("resolution") != "keep_longest"

    response = client.post(
        "/api/v1/sleep/agent-a/conflicts/conflict-a/resolve",
        json={"resolution": "keep_longest", "apply_to_store": True}, headers=_headers(),
    )
    assert response.status_code == 200
    assert response.json()["data"]["applied_to_store"] is True
    assert manager.get_memory("a1")["content"] == "用户偏好咖啡 a1"
    assert manager.get_memory("a2")["lifecycle_stage"] == "forgotten"
    with manager.request_scope(neuser_id="tenant-a", user_id="user-b"):
        assert manager.get_memory("b1") is not None
        assert manager.get_memory("b2") is not None
    assert get_turn_chat_scope() is None


def test_startSleepReadsAndWritesOnlyRequestScope(scopedApi, monkeypatch):
    client, sleepApi, agent, manager, sleep = scopedApi
    monkeypatch.setattr("neurova.api.endpoints.get_agent_instance", lambda agent_id: agent)
    response = client.post("/api/v1/sleep/agent-a/sleep?duration_minutes=10", headers=_headers())
    assert response.status_code == 200
    # a 组两条同内容前缀但非近等价，不应被合并；其他作用域必须原样保留。
    assert len(sleep._dream_logs) == 4
    assert set(sleep._dream_logs[0]["memories_involved"]) == {"a1", "a2"}
    assert manager.get_memory("a1") is not None
    assert manager.get_memory("a2") is not None
