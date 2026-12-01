# -*- coding: utf-8 -*-
"""C2：evidence/proofCount + refine 不覆盖（超越计划批次三）。

问题：sleep_induction 的 cross_sweep core schema 每次归纳都新建节点——
同主题矛盾证据到达（pattern 从「用户用 X」变「用户改用 Y」）时旧节点与
新节点并列、语义演化断链；proof 证据计数缺位（对照批 proof_count 参与召
回权重的形态）。C2：core 节点落 proofCount=len(unique evidence)；同 scope
同 name 的既有节点**refine**——证据并集+确定性演化文本（judgeClauseConflict
判矛盾时合成「此前…本次…」）+history 追加，不再新建并列节点。

隔离：refine 只在同一 scope 三元组内比对（跨作用域 schema 永不互并）。
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from neurova.cognitive_layers.memory_layer.dependency_graph import DependencyGraph, EntityNode

pytestmark = pytest.mark.timeout(300)

NOW = datetime(2026, 11, 30, 8, 0, 0, tzinfo=timezone.utc)


def _graph():
    return DependencyGraph()


def test_coreSchemaCarriesProofCount(tmp_path):
    """core 节点 metadata 落 proofCount=len(unique evidence)。"""
    from neurova.cognitive_layers.memory_layer import sleep_induction as si

    graph = _graph()
    si._upsertCoreSchema(
        graph,
        scope=("agentA", "neu1", "u1"),
        parsed={"name": "发布节奏", "pattern": "发布日固定为周五"},
        evidence=["mem-1", "mem-2", "mem-1"],  # 重复 id 应去重
    )
    nodes = [
        e for e in graph.entities.values()
        if e.metadata.get("scope") == ["agentA", "neu1", "u1"]
        and e.metadata.get("name") == "发布节奏"
    ]
    assert len(nodes) == 1
    assert nodes[0].metadata.get("proofCount") == 2
    assert nodes[0].metadata.get("evidence") == ["mem-1", "mem-2"]


def test_conflictingPatternRefinesNotDuplicates(tmp_path):
    """矛盾 pattern 到达：既有节点合成演化文本 + history 保留旧 pattern，不新建。"""
    from neurova.cognitive_layers.memory_layer import sleep_induction as si
    from neurova.cognitive_layers.memory_layer.conflict import judgeClauseConflict

    graph = _graph()
    si._upsertCoreSchema(
        graph,
        scope=("agentA", "neu1", "u1"),
        parsed={"name": "发布节奏", "pattern": "发布日固定为周五"},
        evidence=["mem-1"],
    )
    old_pattern = "发布日固定为周五"
    new_pattern = "发布日固定为周二"
    # 确认两 pattern 是确定性可判的矛盾（判据单源复核）
    assert judgeClauseConflict(old_pattern, new_pattern) is not None

    si._upsertCoreSchema(
        graph,
        scope=("agentA", "neu1", "u1"),
        parsed={"name": "发布节奏", "pattern": new_pattern},
        evidence=["mem-2"],
    )
    nodes = [
        e for e in graph.entities.values()
        if e.metadata.get("scope") == ["agentA", "neu1", "u1"]
        and e.metadata.get("name") == "发布节奏"
    ]
    # 不新建并列节点（refine 而非覆盖）
    assert len(nodes) == 1, f"矛盾 pattern 应 refine 既有节点，实际 {len(nodes)} 个"
    node = nodes[0]
    # 演化文本合成：新 pattern 是正文，旧 pattern 进 history 且仍可回放
    assert new_pattern in node.metadata.get("pattern", "")
    history = node.metadata.get("history") or []
    assert any(old_pattern in h for h in history), f"旧 pattern 应进 history：{history}"
    # evidence 并集 + proofCount 增长
    assert set(node.metadata.get("evidence") or []) == {"mem-1", "mem-2"}
    assert node.metadata.get("proofCount") == 2


def test_nonConflictingSameNameUpdatesEvidenceOnly(tmp_path):
    """同 name 非矛盾 pattern：证据并集 + pattern 取新，history 不追加矛盾项。"""
    from neurova.cognitive_layers.memory_layer import sleep_induction as si

    graph = _graph()
    si._upsertCoreSchema(
        graph,
        scope=("agentA", "neu1", "u1"),
        parsed={"name": "发布节奏", "pattern": "发布日固定为周五"},
        evidence=["mem-1"],
    )
    si._upsertCoreSchema(
        graph,
        scope=("agentA", "neu1", "u1"),
        parsed={"name": "发布节奏", "pattern": "发布日固定为周五下午"},
        evidence=["mem-3"],
    )
    nodes = [
        e for e in graph.entities.values()
        if e.metadata.get("scope") == ["agentA", "neu1", "u1"]
        and e.metadata.get("name") == "发布节奏"
    ]
    assert len(nodes) == 1
    assert set(nodes[0].metadata.get("evidence") or []) == {"mem-1", "mem-3"}
    assert nodes[0].metadata.get("proofCount") == 2


def test_refineScopeIsolation(tmp_path):
    """隔离：同 name 跨 scope 的节点不互 refine（各自独立演化）。"""
    from neurova.cognitive_layers.memory_layer import sleep_induction as si

    graph = _graph()
    si._upsertCoreSchema(
        graph,
        scope=("agentA", "neu1", "u1"),
        parsed={"name": "发布节奏", "pattern": "发布日固定为周五"},
        evidence=["mem-1"],
    )
    si._upsertCoreSchema(
        graph,
        scope=("agentB", "neu1", "u1"),
        parsed={"name": "发布节奏", "pattern": "发布日固定为周五"},
        evidence=["mem-9"],
    )
    nodes = [
        e for e in graph.entities.values()
        if e.metadata.get("name") == "发布节奏"
    ]
    assert len(nodes) == 2, "跨 scope 不得互 refine"


def test_refinedSchemaSurvivesGraphReload(tmp_path):
    """refine 必须落盘：重建图后 pattern、history、证据计数仍可读。"""
    from neurova.cognitive_layers.memory_layer import sleep_induction as si

    db_path = str(tmp_path / "refine.db")
    graph = DependencyGraph(db_path=db_path)
    si._upsertCoreSchema(
        graph,
        scope=("agentA", "neu1", "u1"),
        parsed={"name": "发布节奏", "pattern": "发布日固定为周五"},
        evidence=["mem-1"],
    )
    si._upsertCoreSchema(
        graph,
        scope=("agentA", "neu1", "u1"),
        parsed={"name": "发布节奏", "pattern": "发布日固定为周二"},
        evidence=["mem-2"],
        member_ids=["schema-1"],
    )

    reloaded = DependencyGraph(db_path=db_path)
    nodes = [
        e for e in reloaded.entities.values()
        if e.name == "发布节奏" and e.metadata.get("name") == "发布节奏"
    ]
    assert len(nodes) == 1
    assert "发布日固定为周二" in nodes[0].metadata["pattern"]
    assert nodes[0].metadata["history"] == ["发布日固定为周五"]
    assert nodes[0].metadata["proofCount"] == 2
    assert set(nodes[0].metadata["evidence"]) == {"mem-1", "mem-2"}
    assert nodes[0].metadata["member_schemas"] == ["schema-1"]
