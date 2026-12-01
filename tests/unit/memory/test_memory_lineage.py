"""T1 supersedes 链读路径化——memoryLineage 统一链读取函数

记忆模型论文启发 T1（docs/04-plans/2026-11-18-memory-model-inspiration-plan.md）：
世代链三处写点（S16 世代失效 ``memoryDiscipline.supersededBy``、导入取代
``superseded_by_ingest``、睡眠合并 ``merged_from``）此前**只写不读**——
recall 排除 FORGOTTEN 行后，"这条结论以前是什么、被谁修订"无法回答。

本测试钉住读面契约：
- 链上节点/边从任一代出发都可读出（正向指针 + 反向扫描双达）；
- supersede 边携带 basis/at（可解释），merge 边 relation=merged_into；
- max_depth 有界；成环不死循环；不存在的 id 返回 None（fail-closed）；
- 端点 GET /api/v1/memory/{id}/lineage 接线（404 与成功包络两态）。

边界：行号/字段名以 2026-11-18 工作树为锚。
"""

import os
import shutil
import tempfile
import types
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api.endpoints.memory import router as memory_router
from neurova.api.error_handlers import register_error_handlers
from neurova.cognitive_layers.memory_layer.lineage import (
    LINEAGE_MAX_DEPTH,
    addLineageDiffs,
    memoryLineage,
)
from neurova.cognitive_layers.memory_layer.manager import MemoryManager
from neurova.cognitive_layers.memory_layer.version_control import MemoryVersionControl
from tests.auth_headers import bearerHeaders


@pytest.fixture()
def mgr():
    tmpdir = tempfile.mkdtemp()
    try:
        yield MemoryManager(
            db_path=os.path.join(tmpdir, "lineage_test.db"),
            agent_id="agent_lineage",
            user_id="user_lineage",
        )
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _remember(mgr, content, **kwargs):
    kwargs.setdefault("auto_analyze_emotion", False)
    kwargs.setdefault("auto_classify", False)
    kwargs.setdefault("emotion", "neutral")
    return mgr.remember(content, **kwargs)


def _markSuperseded(mgr, old_id, new_id, basis="同一命题的否证"):
    """按 S16 世代失效的真实落点造数据（memoryDiscipline 浅合并键）。"""
    row = mgr.get_memory(old_id)
    assert row is not None, "造数据前提：旧代行存在"
    disc = dict((row.get("metadata") or {}).get("memoryDiscipline") or {})
    disc.update(
        {
            "status": "superseded",
            "supersededBy": new_id,
            "supersededAt": "2026-11-18T00:00:00+00:00",
            "supersededBasis": basis,
        }
    )
    assert mgr.update_memory(
        old_id, lifecycle_stage="forgotten", metadata={"memoryDiscipline": disc}
    )


def _markIngestSupersede(mgr, old_id, new_id):
    """按导入取代的真实落点造数据（superseded_by_ingest）。"""
    assert mgr.update_memory(
        old_id, lifecycle_stage="forgotten", metadata={"superseded_by_ingest": new_id}
    )


def _markMerged(mgr, product_id, source_ids):
    """按睡眠写回的真实落点造数据（产物行 merged_from）。"""
    assert mgr.update_memory(product_id, metadata={"merged_from": list(source_ids)})


def _edgeTriples(result):
    return [(e["from"], e["to"], e["relation"]) for e in result["edges"]]


# ────────────────────────────────────────────────────────────
# S16 世代失效链
# ────────────────────────────────────────────────────────────


def test_supersede_chain_readable_from_new_generation(mgr):
    """从新代出发能读出被它取代的旧代，依据随边携带。"""
    old_id = _remember(mgr, "用户的项目使用 PostgreSQL")
    new_id = _remember(mgr, "用户的项目已改用 MySQL")
    _markSuperseded(mgr, old_id, new_id, basis="同一属性 project 的取值互斥")

    result = memoryLineage(mgr, new_id)
    assert result is not None
    assert result["root_id"] == new_id
    node_ids = {n["id"] for n in result["nodes"]}
    assert old_id in node_ids and new_id in node_ids
    assert (old_id, new_id, "superseded_by") in _edgeTriples(result)
    edge = next(e for e in result["edges"] if e["to"] == new_id)
    assert edge["basis"] == "同一属性 project 的取值互斥"
    assert edge["at"] == "2026-11-18T00:00:00+00:00"


def test_supersede_chain_readable_from_old_generation(mgr):
    """从旧代出发沿自身指针能读出新代（正向可达）。"""
    old_id = _remember(mgr, "旧结论：接口超时阈值 30 秒")
    new_id = _remember(mgr, "新结论：接口超时阈值 60 秒")
    _markSuperseded(mgr, old_id, new_id)

    result = memoryLineage(mgr, old_id)
    assert result is not None
    assert (old_id, new_id, "superseded_by") in _edgeTriples(result)
    node_ids = {n["id"] for n in result["nodes"]}
    assert node_ids == {old_id, new_id}


# ────────────────────────────────────────────────────────────
# 睡眠合并链
# ────────────────────────────────────────────────────────────


def test_merge_product_links_all_sources(mgr):
    """合并产物的每条源都有 merged_into 边；从源出发反向可达产物。"""
    s1 = _remember(mgr, "咖啡偏好记录一：用户喜欢拿铁")
    s2 = _remember(mgr, "咖啡偏好记录二：用户喜欢拿铁，常加燕麦奶")
    product = _remember(mgr, "咖啡偏好：用户喜欢拿铁，常加燕麦奶（合并版）")
    _markMerged(mgr, product, [s1, s2])

    result = memoryLineage(mgr, product)
    assert result is not None
    triples = _edgeTriples(result)
    assert (s1, product, "merged_into") in triples
    assert (s2, product, "merged_into") in triples

    back = memoryLineage(mgr, s1)
    assert back is not None
    pairs = {(e["from"], e["to"]) for e in back["edges"]}
    # 从任一源出发经产物可达合并家族全部成员（DAG 遍历语义）
    assert (s1, product) in pairs
    assert (s2, product) in pairs


# ────────────────────────────────────────────────────────────
# 导入取代链
# ────────────────────────────────────────────────────────────


def test_ingest_supersede_link(mgr):
    old_id = _remember(mgr, "导入前的事实：仓库地址在深圳")
    new_id = _remember(mgr, "导入后修订：仓库地址已迁东莞")
    _markIngestSupersede(mgr, old_id, new_id)

    result = memoryLineage(mgr, new_id)
    assert result is not None
    assert (old_id, new_id, "superseded_by") in _edgeTriples(result)


# ────────────────────────────────────────────────────────────
# 有界与防御
# ────────────────────────────────────────────────────────────


def test_depth_limit_bounds_traversal(mgr):
    a = _remember(mgr, "第一代结论")
    b = _remember(mgr, "第二代结论")
    c = _remember(mgr, "第三代结论")
    _markSuperseded(mgr, a, b)
    _markSuperseded(mgr, b, c)

    shallow = memoryLineage(mgr, c, max_depth=1)
    assert {n["id"] for n in shallow["nodes"]} == {b, c}
    full = memoryLineage(mgr, c, max_depth=LINEAGE_MAX_DEPTH)
    assert {n["id"] for n in full["nodes"]} == {a, b, c}


def test_cycle_does_not_hang(mgr):
    a = _remember(mgr, "环上甲")
    b = _remember(mgr, "环上乙")
    _markSuperseded(mgr, a, b)
    _markSuperseded(mgr, b, a)  # 人为成环：读面必须终止且不重复吞节点

    result = memoryLineage(mgr, a)
    assert result is not None
    assert {n["id"] for n in result["nodes"]} == {a, b}
    assert len(result["edges"]) == 2


def test_dangling_pointer_yields_no_ghost_node(mgr):
    """指针指向不存在/越权行时不得造出幽灵节点。"""
    only_id = _remember(mgr, "唯一一行，指针悬空")
    assert mgr.update_memory(
        only_id, metadata={"memoryDiscipline": {"supersededBy": "mem_ghost"}}
    )
    result = memoryLineage(mgr, only_id)
    assert result is not None
    assert {n["id"] for n in result["nodes"]} == {only_id}
    assert result["edges"] == []


def test_unknown_id_returns_none(mgr):
    assert memoryLineage(mgr, "mem_not_exists") is None


def test_node_content_is_previewed_not_infinite(mgr):
    from neurova.cognitive_layers.memory_layer.lineage import (
        LINEAGE_CONTENT_PREVIEW_CHARS,
    )

    long_text = "长" * (LINEAGE_CONTENT_PREVIEW_CHARS * 3)
    mid = _remember(mgr, long_text)
    result = memoryLineage(mgr, mid)
    node = next(n for n in result["nodes"] if n["id"] == mid)
    assert len(node["content"]) <= LINEAGE_CONTENT_PREVIEW_CHARS + 1  # +1 为省略号


# ────────────────────────────────────────────────────────────
# 端点接线（GET /api/v1/memory/{memory_id}/lineage）
# ────────────────────────────────────────────────────────────


class _StubManager:
    """只提供 lineage 读取所需的两只读方法的桩。"""

    def __init__(self, rows):
        self._rows = {str(r["id"]): r for r in rows}

    def get_memory(self, memory_id, agent_wide=False):
        return self._rows.get(str(memory_id))

    def get_all_memories(self, scoped=False):
        return list(self._rows.values())


def _endpoint_client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from neurova.api.auth import requireIdentityForMemoryFace
    from neurova.api.endpoints.memory import router as memory_router

    app = FastAPI()
    app.include_router(memory_router, prefix="/api/v1/memory")
    # 与主 app 同款异常处理器：APIError.not_found → 404 包络（否则裸 app 下变 500）
    from neurova.api.error_handlers import register_error_handlers

    register_error_handlers(app)
    app.dependency_overrides[requireIdentityForMemoryFace] = lambda: {
        "user_id": "u1",
        "neuser_id": "n1",
        "role": "user",
        "username": "u1",
    }
    return TestClient(app)


def test_lineage_endpoint_success_and_404():
    from neurova.api.endpoints.memory import lineage as lineage_ep

    rows = [
        {
            "id": "m_old",
            "content": "旧代",
            "lifecycle_stage": "forgotten",
            "created_at": "2026-11-17T00:00:00",
            "metadata": {
                "memoryDiscipline": {
                    "status": "superseded",
                    "supersededBy": "m_new",
                    "supersededBasis": "依据X",
                }
            },
        },
        {
            "id": "m_new",
            "content": "新代",
            "lifecycle_stage": "active",
            "created_at": "2026-11-18T00:00:00",
            "metadata": {},
        },
    ]
    client = _endpoint_client()
    with patch.object(lineage_ep, "get_memory_manager", return_value=_StubManager(rows)):
        resp = client.get("/api/v1/memory/m_new/lineage")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["data"]["root_id"] == "m_new"
        assert ("m_old", "m_new", "superseded_by") in _edgeTriples(body["data"])

        resp404 = client.get("/api/v1/memory/m_missing/lineage")
        assert resp404.status_code == 404


# ────────────────────────────────────────────────────────────
# L1 每跳正文 diff（memory_versions 优先，持久化世代行兜底）
# ────────────────────────────────────────────────────────────


@pytest.fixture()
def lineageStack(tmp_path, monkeypatch):
    manager = MemoryManager(
        db_path=str(tmp_path / "lineage_l1.db"),
        agent_id="agent_l1",
        neuser_id="tenant_a",
        user_id="alice",
    )
    version_control = MemoryVersionControl()
    agent = types.SimpleNamespace(memory_manager=manager, version_control=version_control)
    state = types.SimpleNamespace(
        agents={"agent_l1": agent},
        get_agent=lambda *args, **kwargs: agent,
    )
    monkeypatch.setattr("neurova.api.app.get_app_state", lambda: state)

    app = FastAPI()
    register_error_handlers(app)
    app.include_router(memory_router, prefix="/api/v1/memory")
    return TestClient(app), manager, version_control


def _ownerHeaders():
    return bearerHeaders("alice", neuser_id="tenant_a")


_SNAPSHOT_SCOPE = {
    "agent_id": "agent_l1",
    "neuser_id": "tenant_a",
    "user_id": "alice",
    "chat_scope": "direct",
}


def _seedSupersedePair(manager, *, old_content="旧代正文", new_content="新代正文"):
    with manager.request_scope(neuser_id="tenant_a", user_id="alice"):
        old_id = _remember(manager, old_content)
        new_id = _remember(manager, new_content)
        _markSuperseded(manager, old_id, new_id)
    return old_id, new_id


def test_lineage_edge_exposes_full_text_diff_from_versions(lineageStack):
    """版本快照含完整正文时，diff 不受节点 200 字预览截断。"""
    client, manager, version_control = lineageStack
    old_text = "旧版标题\n共同证据\n" + "旧细节" * 100
    new_text = "新版标题\n共同证据\n" + "新细节" * 100
    old_id, new_id = _seedSupersedePair(manager, old_content=old_text, new_content=new_text)
    before = version_control.create_snapshot(
        old_id, old_text, metadata=_SNAPSHOT_SCOPE, description="修订前"
    )
    after = version_control.create_snapshot(
        new_id, new_text, metadata=_SNAPSHOT_SCOPE, description="修订后"
    )

    response = client.get(
        f"/api/v1/memory/{new_id}/lineage", headers=_ownerHeaders()
    )

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    edge = next(e for e in data["edges"] if e["from"] == old_id and e["to"] == new_id)
    assert edge["diff"] == {
        "before": old_text,
        "after": new_text,
        "text_diff": (
            "--- before\n+++ after\n@@ -1,3 +1,3 @@\n"
            "-旧版标题\n+新版标题\n 共同证据\n"
            "-" + "旧细节" * 100 + "\n+" + "新细节" * 100
        ),
        "before_version_id": before.version_id,
        "after_version_id": after.version_id,
        "before_source": "memory_versions",
        "after_source": "memory_versions",
    }
    node = next(n for n in data["nodes"] if n["id"] == old_id)
    assert len(node["content"]) <= 201


def test_lineage_diff_selects_last_before_and_first_after_snapshot(lineageStack):
    """一条边取旧代最后快照与新代最早快照，不能拿后续改写冒充跃迁点。"""
    client, manager, version_control = lineageStack
    old_id, new_id = _seedSupersedePair(manager)
    version_control.create_snapshot(
        old_id, "旧代中间稿", metadata=_SNAPSHOT_SCOPE, description="中间稿"
    )
    before = version_control.create_snapshot(
        old_id, "旧代定稿", metadata=_SNAPSHOT_SCOPE, description="定稿"
    )
    after = version_control.create_snapshot(
        new_id, "新代首稿", metadata=_SNAPSHOT_SCOPE, description="首稿"
    )
    version_control.create_snapshot(
        new_id, "新代后续稿", metadata=_SNAPSHOT_SCOPE, description="后续稿"
    )

    response = client.get(
        f"/api/v1/memory/{new_id}/lineage", headers=_ownerHeaders()
    )

    assert response.status_code == 200, response.text
    edge = response.json()["data"]["edges"][0]
    assert edge["diff"]["before"] == "旧代定稿"
    assert edge["diff"]["after"] == "新代首稿"
    assert edge["diff"]["before_version_id"] == before.version_id
    assert edge["diff"]["after_version_id"] == after.version_id


def test_lineage_diff_finds_first_snapshot_beyond_default_history_limit(lineageStack):
    """保留历史超过列表默认 50 条时，仍取真正最早的新代快照。"""
    client, manager, version_control = lineageStack
    old_id, new_id = _seedSupersedePair(manager)
    version_control.create_snapshot(
        old_id, "旧代定稿", metadata=_SNAPSHOT_SCOPE, description="定稿"
    )
    first = version_control.create_snapshot(
        new_id, "新代第 0 稿", metadata=_SNAPSHOT_SCOPE
    )
    for index in range(1, 55):
        version_control.create_snapshot(
            new_id, f"新代第 {index} 稿", metadata=_SNAPSHOT_SCOPE
        )

    response = client.get(
        f"/api/v1/memory/{new_id}/lineage", headers=_ownerHeaders()
    )

    assert response.status_code == 200, response.text
    diff = response.json()["data"]["edges"][0]["diff"]
    assert diff["after"] == "新代第 0 稿"
    assert diff["after_version_id"] == first.version_id


def test_lineage_without_versions_uses_persisted_generation_rows(lineageStack):
    """生产版本组件缺席/无快照时，接既有 memories 持久正文，不伪造版本号。"""
    client, manager, _ = lineageStack
    old_id, new_id = _seedSupersedePair(
        manager, old_content="持久旧代\n共同行", new_content="持久新代\n共同行"
    )

    response = client.get(
        f"/api/v1/memory/{new_id}/lineage", headers=_ownerHeaders()
    )

    assert response.status_code == 200, response.text
    diff = response.json()["data"]["edges"][0]["diff"]
    assert diff["before"] == "持久旧代\n共同行"
    assert diff["after"] == "持久新代\n共同行"
    assert diff["text_diff"] == (
        "--- before\n+++ after\n@@ -1,2 +1,2 @@\n-持久旧代\n+持久新代\n 共同行"
    )
    assert diff["before_version_id"] is None
    assert diff["after_version_id"] is None
    assert diff["before_source"] == "memory_row"
    assert diff["after_source"] == "memory_row"


def test_lineage_missing_both_snapshot_and_row_body_returns_null_diff():
    """版本与持久行都没有正文时诚实返回 null，不拿空串冒充快照。"""
    from neurova.api.endpoints.memory import lineage as lineage_ep

    rows = [
        {
            "id": "m_old",
            "lifecycle_stage": "forgotten",
            "created_at": "2026-11-17T00:00:00",
            "metadata": {"memoryDiscipline": {"supersededBy": "m_new"}},
        },
        {
            "id": "m_new",
            "lifecycle_stage": "active",
            "created_at": "2026-11-18T00:00:00",
            "metadata": {},
        },
    ]
    client = _endpoint_client()
    with patch.object(lineage_ep, "get_memory_manager", return_value=_StubManager(rows)):
        response = client.get("/api/v1/memory/m_new/lineage")
    assert response.status_code == 200, response.text
    assert response.json()["data"]["edges"][0]["diff"] is None


@pytest.mark.parametrize(
    ("claims", "query"),
    [
        ({"sub": "alice", "neuser_id": "tenant_b"}, ""),
        ({"sub": "bob", "neuser_id": "tenant_a"}, ""),
        ({"sub": "alice", "neuser_id": "tenant_a"}, "?agent_id=agent_missing"),
    ],
    ids=["cross-tenant", "cross-user", "cross-agent"],
)
def test_lineage_scope_denial_stays_404_without_diff(lineageStack, claims, query):
    """跨租户/用户/agent 一律继承 404，不展开版本或泄漏正文。"""
    client, manager, version_control = lineageStack
    old_id, new_id = _seedSupersedePair(
        manager, old_content="私有旧代秘密", new_content="私有新代秘密"
    )
    version_control.create_snapshot(old_id, "私有旧代秘密")
    version_control.create_snapshot(new_id, "私有新代秘密")

    response = client.get(
        f"/api/v1/memory/{new_id}/lineage{query}",
        headers=bearerHeaders(
            claims["sub"], neuser_id=claims["neuser_id"]
        ),
    )

    assert response.status_code == 404, response.text
    assert "私有旧代秘密" not in response.text
    assert "私有新代秘密" not in response.text
    assert "diff" not in response.text


def test_lineage_chat_scope_denial_and_matching_room(lineageStack):
    """chat_scope 复用 collaboration.memory_scope：单聊看不到房间链，同房间可读。"""
    client, manager, _ = lineageStack
    from neurova.core.turn_context import set_turn_chat_scope

    with manager.request_scope(neuser_id="tenant_a", user_id="alice"):
        set_turn_chat_scope("room:room_a")
        try:
            old_id = _remember(
                manager, "房间旧代", metadata={"chat_scope": "room:room_a"}
            )
            new_id = _remember(
                manager, "房间新代", metadata={"chat_scope": "room:room_a"}
            )
            _markSuperseded(manager, old_id, new_id)
        finally:
            set_turn_chat_scope(None)

    denied = client.get(
        f"/api/v1/memory/{new_id}/lineage", headers=_ownerHeaders()
    )
    assert denied.status_code == 404, denied.text
    assert "房间旧代" not in denied.text and "房间新代" not in denied.text

    allowed = client.get(
        f"/api/v1/memory/{new_id}/lineage?chat_scope=room:room_a",
        headers=_ownerHeaders(),
    )
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["data"]["edges"][0]["diff"]["before"] == "房间旧代"
    assert allowed.json()["data"]["edges"][0]["diff"]["after"] == "房间新代"


def test_lineage_rejects_invalid_chat_scope(lineageStack):
    """非法作用域标签是请求错误，不能静默回落 direct。"""
    client, manager, _ = lineageStack
    memory_id = _remember(manager, "普通记忆")
    response = client.get(
        f"/api/v1/memory/{memory_id}/lineage?chat_scope=room:",
        headers=_ownerHeaders(),
    )
    assert response.status_code == 422, response.text


@pytest.mark.parametrize(
    "snapshot_scope",
    [
        {"agent_id": "agent_other", "neuser_id": "tenant_a", "user_id": "alice", "chat_scope": "direct"},
        {"agent_id": "agent_l1", "neuser_id": "tenant_b", "user_id": "alice", "chat_scope": "direct"},
        {"agent_id": "agent_l1", "neuser_id": "tenant_a", "user_id": "bob", "chat_scope": "direct"},
        {"agent_id": "agent_l1", "neuser_id": "tenant_a", "user_id": "alice", "chat_scope": "room:other"},
        None,
    ],
    ids=["cross-agent", "cross-tenant", "cross-user", "cross-chat-scope", "unscoped-collision"],
)
def test_lineage_diff_rejects_snapshot_from_another_scope(snapshot_scope):
    """共享版本控制器下 id 重号时，异作用域/无主快照不能覆盖本域持久正文。"""
    rows = [
        {
            "id": "m_old",
            "agent_id": "agent_l1",
            "neuser_id": "tenant_a",
            "user_id": "alice",
            "content": "本域旧代",
            "lifecycle_stage": "forgotten",
            "metadata": {"memoryDiscipline": {"supersededBy": "m_new"}},
        },
        {
            "id": "m_new",
            "agent_id": "agent_l1",
            "neuser_id": "tenant_a",
            "user_id": "alice",
            "content": "本域新代",
            "lifecycle_stage": "active",
            "metadata": {},
        },
    ]
    version_control = MemoryVersionControl()
    version_control.create_snapshot(
        "m_old", "异作用域旧代秘密", metadata=snapshot_scope or {}
    )
    version_control.create_snapshot(
        "m_new", "异作用域新代秘密", metadata=snapshot_scope or {}
    )
    manager = _StubManager(rows)
    result = memoryLineage(manager, "m_new")

    assert result is not None
    addLineageDiffs(manager, result, version_control)

    diff = result["edges"][0]["diff"]
    assert diff["before"] == "本域旧代"
    assert diff["after"] == "本域新代"
    assert diff["before_source"] == "memory_row"
    assert diff["after_source"] == "memory_row"
    assert diff["before_version_id"] is None
    assert diff["after_version_id"] is None


def test_lineage_does_not_attribute_unscoped_snapshot_even_when_text_matches():
    """正文撞同不能证明快照归属；无四元作用域仍回退本域行，不外吐版本号。"""
    rows = [
        {
            "id": "m_old",
            "agent_id": "agent_l1",
            "neuser_id": "tenant_a",
            "user_id": "alice",
            "content": "同文旧代",
            "metadata": {"memoryDiscipline": {"supersededBy": "m_new"}},
        },
        {
            "id": "m_new",
            "agent_id": "agent_l1",
            "neuser_id": "tenant_a",
            "user_id": "alice",
            "content": "同文新代",
            "metadata": {},
        },
    ]
    version_control = MemoryVersionControl()
    version_control.create_snapshot("m_old", "同文旧代")
    version_control.create_snapshot("m_new", "同文新代")
    manager = _StubManager(rows)
    result = memoryLineage(manager, "m_new")

    assert result is not None
    addLineageDiffs(manager, result, version_control)

    diff = result["edges"][0]["diff"]
    assert diff["before_source"] == "memory_row"
    assert diff["after_source"] == "memory_row"
    assert diff["before_version_id"] is None
    assert diff["after_version_id"] is None
