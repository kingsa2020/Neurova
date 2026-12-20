# -*- coding: utf-8 -*-
"""HS-09 近重复对账与证据迁移（升级计划 波 2）。

钉住的契约：
- 确定性对账：同作用域、同实体类型的观察态产物（schema/core_schema）两两对账——
  归一化文本编辑相似度 ≥0.97（阈值单源常量）→ 合并；``judgeClauseConflict`` 命中
  → 冲突候选记录（不自动合并；可选 LLM 全文确认默认关，确定性优先零 LLM）；
- 证据迁移：合并后 evidenceIds 并集去重、proofCount 合并、basedOn/member_schemas 一并
  迁移；被合并方不物理删除，写 ``supersededBy/mergedInto``，合并方写
  ``merged_from/supersedes``，历史 pattern 与版本快照保留（lineage 可回放）；
- 跨作用域绝不互并；非近重复不合并；阈值常量为单源；
- 睡眠归纳入口（``runSleepInduction``）在批次开始与作用域收尾执行对账，接入 stats。
"""
from __future__ import annotations

import pytest

from neurova.cognitive_layers.memory_layer.dependency_graph import (
    DependencyGraph,
    EntityNode,
    reset_dependency_graph,
)

pytestmark = pytest.mark.timeout(300)

SCOPE = ("a1", "n1", "u1", "direct")
NEAR_A = "每次发布失败后必须立即回滚到上一个稳定版本并记录失败原因操作人以及发生时间"
NEAR_B = "每次发布失败后必须立即回滚到上一个稳定版本并记录失败原因操作人以及发生时段"
BELOW_A = "部署失败后必须立即回滚到上一稳定版本并记录失败原因与操作人以及时间"
BELOW_B = "部署失败后必须立即回滚到上一稳定版本并记录失败原因与操作人以及时段"
CONFLICT_A = "部署失败后必须回滚到上一版本"
CONFLICT_B = "部署失败后不能回滚到上一版本"

_AUDIT_CALLS: list = []


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    from neurova.cognitive_layers.memory_layer.version_control import (
        reset_all_version_control,
    )

    reset_dependency_graph()
    reset_all_version_control()
    monkeypatch.setenv(
        "NEUROVA_GOVERNANCE_SETTINGS", str(tmp_path / "governance_settings.json")
    )
    monkeypatch.delenv("NEUROVA_MEMORY_RECONCILE", raising=False)
    monkeypatch.delenv("NEUROVA_MEMORY_RECONCILE_LLM", raising=False)
    monkeypatch.delenv("NEUROVA_SLEEP_INDUCTION", raising=False)

    import neurova.security.audit_logger as audit

    _AUDIT_CALLS.clear()

    def _fakeLog(*args, **kwargs):
        _AUDIT_CALLS.append({"args": args, "kwargs": kwargs})
        return True

    monkeypatch.setattr(audit, "log_audit", _fakeLog)
    yield
    reset_dependency_graph()
    reset_all_version_control()


def _obs(
    obs_id,
    pattern,
    evidence,
    member_schemas=None,
    *,
    entity_type="core_schema",
    scope=SCOPE,
    name=None,
):
    from neurova.cognitive_layers.memory_layer.observation_contract import (
        contractObservationMetadata,
    )

    metadata = {
        "pattern": pattern,
        "evidence": list(evidence),
        "scope": list(scope[:3]),
        "induced_at": "2026-12-20T08:00:00+00:00",
        "name": name or f"产物-{obs_id}",
    }
    if member_schemas is not None:
        metadata["member_schemas"] = list(member_schemas)
    return EntityNode(
        id=obs_id,
        name=name or f"产物-{obs_id}",
        entity_type=entity_type,
        agent_id=scope[0],
        neuser_id=scope[1],
        user_id=scope[2],
        chat_scope=scope[3],
        metadata=contractObservationMetadata(metadata, scope=scope),
    )


class _FakeVersionControl:
    def __init__(self):
        self.snapshots = []

    def create_snapshot(self, memory_id, content, metadata=None, author="", description=""):
        self.snapshots.append({
            "memory_id": memory_id,
            "content": content,
            "metadata": dict(metadata or {}),
            "author": author,
            "description": description,
        })
        return True


def _activeEntities(graph, entity_type=None):
    out = []
    for entity in graph.entities.values():
        if entity_type is not None and entity.entity_type != entity_type:
            continue
        if (entity.metadata or {}).get("supersededBy") or (entity.metadata or {}).get("mergedInto"):
            continue
        out.append(entity)
    return out


def test_nearDuplicateMergesEvidenceProofAndLineage():
    from neurova.cognitive_layers.memory_layer.near_duplicate_reconcile import (
        reconcileNearDuplicateObservations,
    )
    from neurova.cognitive_layers.memory_layer.observation_contract import observationView

    graph = DependencyGraph()
    vc = _FakeVersionControl()
    a = _obs("core_schema:a:1", NEAR_A, ["m1"], ["s1"])
    b = _obs("core_schema:a:2", NEAR_B, ["m2"], ["s2"])
    graph.add_entity(a)
    graph.add_entity(b)

    result = reconcileNearDuplicateObservations(graph, SCOPE, version_control=vc)
    assert result["enabled"] is True
    assert result["merged"] == 1, result
    assert result["candidates"] >= 1

    active = _activeEntities(graph)
    losers = [
        e for e in graph.entities.values()
        if (e.metadata or {}).get("supersededBy")
    ]
    assert len(active) == 1 and len(losers) == 1, "只合并为一条且旧产物保留不删"
    winner, loser = active[0], losers[0]
    view = observationView(winner)
    assert set(view["evidenceIds"]) == {"m1", "m2"}, "证据必须并集去重"
    assert winner.metadata["proofCount"] == 2
    assert set(winner.metadata["basedOn"]) == {"s1", "s2"}
    assert loser.id in (winner.metadata.get("merged_from") or [])
    assert loser.id in (winner.metadata.get("supersedes") or [])
    assert loser.metadata["supersededBy"] == winner.id
    assert loser.metadata["mergedInto"] == winner.id
    loserView = observationView(loser)
    assert loserView["supersededBy"] == winner.id
    assert loserView["mergedInto"] == winner.id
    assert loserView["evidenceIds"] == ["m2"], "被合并方原证据不改写"
    loserPattern = str(loser.metadata.get("pattern") or "")
    assert loserPattern in (winner.metadata.get("history") or [])
    # lineage 可回放：从被合并方沿 mergedInto 回到存活方并取回全部证据
    replay = observationView(graph.get_entity(loserView["mergedInto"], scope=SCOPE))
    assert replay is not None and set(replay["evidenceIds"]) == {"m1", "m2"}
    # 历史保留：合并方与被合并方均落版本快照
    snapshotIds = {item["memory_id"] for item in vc.snapshots}
    assert {winner.id, loser.id} <= snapshotIds


def test_nonNearDuplicateDoesNotMergeAndThresholdSingleSource(monkeypatch):
    from neurova.cognitive_layers.memory_layer import near_duplicate_reconcile as ndr

    assert ndr.NEAR_DUPLICATE_SIMILARITY_THRESHOLD == 0.97

    graph = DependencyGraph()
    graph.add_entity(_obs("core_schema:n:1", BELOW_A, ["m1"], ["s1"]))
    graph.add_entity(_obs("core_schema:n:2", BELOW_B, ["m2"], ["s2"]))
    result = ndr.reconcileNearDuplicateObservations(graph, SCOPE)
    assert result["merged"] == 0
    assert len(_activeEntities(graph)) == 2
    assert not any((e.metadata or {}).get("supersededBy") for e in graph.entities.values())

    # 阈值常量单源：抬高阈值后同一对不再合并，恢复后合并
    graph2 = DependencyGraph()
    graph2.add_entity(_obs("core_schema:t:1", NEAR_A, ["m1"], ["s1"]))
    graph2.add_entity(_obs("core_schema:t:2", NEAR_B, ["m2"], ["s2"]))
    monkeypatch.setattr(ndr, "NEAR_DUPLICATE_SIMILARITY_THRESHOLD", 0.98)
    assert ndr.reconcileNearDuplicateObservations(graph2, SCOPE)["merged"] == 0
    monkeypatch.setattr(ndr, "NEAR_DUPLICATE_SIMILARITY_THRESHOLD", 0.97)
    assert ndr.reconcileNearDuplicateObservations(graph2, SCOPE)["merged"] == 1


def test_deterministicPathZeroLlmAndGateOff(monkeypatch):
    from neurova.cognitive_layers.memory_layer.near_duplicate_reconcile import (
        reconcileNearDuplicateObservations,
    )

    def _boom(prompt):
        raise AssertionError("确定性路径不得调用 LLM")

    graph = DependencyGraph()
    graph.add_entity(_obs("core_schema:z:1", NEAR_A, ["m1"], ["s1"]))
    graph.add_entity(_obs("core_schema:z:2", NEAR_B, ["m2"], ["s2"]))
    result = reconcileNearDuplicateObservations(graph, SCOPE, llm_fn=_boom)
    assert result["merged"] == 1
    assert result["llm_confirmed"] == 0 and result["llm_rejected"] == 0

    graphOff = DependencyGraph()
    graphOff.add_entity(_obs("core_schema:o:1", NEAR_A, ["m1"], ["s1"]))
    graphOff.add_entity(_obs("core_schema:o:2", NEAR_B, ["m2"], ["s2"]))
    monkeypatch.setenv("NEUROVA_MEMORY_RECONCILE", "0")
    offResult = reconcileNearDuplicateObservations(graphOff, SCOPE, llm_fn=_boom)
    assert offResult["enabled"] is False and offResult["merged"] == 0
    assert len(_activeEntities(graphOff)) == 2


def test_crossScopeNearDuplicatesNeverMerge():
    from neurova.cognitive_layers.memory_layer.near_duplicate_reconcile import (
        reconcileAllObservationScopes,
        reconcileNearDuplicateObservations,
    )

    scopeB = ("a1", "n2", "u2", "direct")
    graph = DependencyGraph()
    graph.add_entity(_obs("core_schema:x:1", NEAR_A, ["m1"], ["s1"], scope=SCOPE))
    graph.add_entity(_obs("core_schema:x:2", NEAR_B, ["m2"], ["s2"], scope=scopeB))
    assert reconcileNearDuplicateObservations(graph, SCOPE)["merged"] == 0
    allResult = reconcileAllObservationScopes(graph)
    assert allResult["merged"] == 0
    assert len(_activeEntities(graph)) == 2
    assert all(not (e.metadata or {}).get("supersededBy") for e in graph.entities.values())
    assert sorted(e.metadata["evidence"][0] for e in graph.entities.values()) == ["m1", "m2"]


def test_conflictCandidateRecordedAndOptionalLlmConfirmed(monkeypatch):
    from neurova.cognitive_layers.memory_layer.near_duplicate_reconcile import (
        reconcileNearDuplicateObservations,
    )

    def _boom(prompt):
        raise AssertionError("默认关闭 LLM 确认时不得调用")

    graph = DependencyGraph()
    graph.add_entity(_obs("core_schema:c:1", CONFLICT_A, ["m1"], ["s1"]))
    graph.add_entity(_obs("core_schema:c:2", CONFLICT_B, ["m2"], ["s2"]))
    result = reconcileNearDuplicateObservations(graph, SCOPE, llm_fn=_boom)
    assert result["merged"] == 0, "冲突候选不得被确定性路径自动合并"
    assert len(result["conflicts"]) == 1
    assert result["conflicts"][0]["kind"] == "negation_conflict"
    assert len(_activeEntities(graph)) == 2
    actions = [entry["kwargs"].get("action") for entry in _AUDIT_CALLS]
    assert "memory_near_duplicate_conflict" in actions

    monkeypatch.setenv("NEUROVA_MEMORY_RECONCILE_LLM", "1")
    calls = []
    rejected = reconcileNearDuplicateObservations(
        graph, SCOPE, llm_fn=lambda p: calls.append(p) or '{"same": false}',
    )
    assert len(calls) == 1
    assert rejected["merged"] == 0 and rejected["llm_rejected"] == 1
    assert len(_activeEntities(graph)) == 2
    actions = [entry["kwargs"].get("action") for entry in _AUDIT_CALLS]
    assert "memory_near_duplicate_llm_reject" in actions

    accepted = reconcileNearDuplicateObservations(
        graph, SCOPE, llm_fn=lambda p: calls.append(p) or '{"same": true}',
    )
    assert len(calls) == 2
    assert accepted["merged"] == 1 and accepted["llm_confirmed"] == 1
    active = _activeEntities(graph)
    assert len(active) == 1
    assert set(active[0].metadata["evidence"]) == {"m1", "m2"}
    actions = [entry["kwargs"].get("action") for entry in _AUDIT_CALLS]
    assert "memory_near_duplicate_merge" in actions


def test_sleepInductionEntryReconcilesExistingNearDuplicates(monkeypatch):
    monkeypatch.setenv("NEUROVA_SLEEP_INDUCTION", "1")
    from neurova.cognitive_layers.memory_layer.sleep_induction import runSleepInduction

    graph = DependencyGraph()
    graph.add_entity(_obs(
        "core_schema:e:1", NEAR_A, ["m1"], ["s1"],
        entity_type="core_schema",
    ))
    graph.add_entity(_obs(
        "core_schema:e:2", NEAR_B, ["m2"], ["s2"],
        entity_type="core_schema",
    ))

    class _FakeManager:
        def get_all_memories(self, scoped=False):
            return []

    def _mustNotCall(prompt):
        raise AssertionError("无候选时不应调用归纳 LLM")

    stats = runSleepInduction(_FakeManager(), _mustNotCall, graph=graph, scope=SCOPE)
    assert stats["reconciled"]["merged"] == 1, stats.get("reconciled")
    active = _activeEntities(graph)
    assert len(active) == 1
    assert set(active[0].metadata["evidence"]) == {"m1", "m2"}


def test_sleepInductionMergesNewSchemaWithExistingNearDuplicate(monkeypatch):
    monkeypatch.setenv("NEUROVA_SLEEP_INDUCTION", "1")
    from neurova.cognitive_layers.memory_layer.sleep_induction import runSleepInduction

    graph = DependencyGraph()
    graph.add_entity(_obs(
        "schema:old:1", NEAR_A, ["old-1"], None,
        entity_type="schema", name="旧回滚纪律",
    ))

    class _FakeManager:
        def get_all_memories(self, scoped=False):
            return [
                {
                    "id": "m1", "content": "发布失败后需要回滚", "embedding": [1.0, 0.0],
                    "lifecycle_stage": "active", "memory_type": "semantic",
                    "category": "general", "agent_id": "a1", "neuser_id": "n1",
                    "user_id": "u1", "temperature": 50.0,
                },
                {
                    "id": "m2", "content": "发布出错需要回滚", "embedding": [0.99, 0.1],
                    "lifecycle_stage": "active", "memory_type": "semantic",
                    "category": "general", "agent_id": "a1", "neuser_id": "n1",
                    "user_id": "u1", "temperature": 50.0,
                },
            ]

    calls = []

    def _llm(prompt):
        calls.append(prompt)
        return '{"name": "回滚纪律", "pattern": "%s"}' % NEAR_B

    stats = runSleepInduction(_FakeManager(), _llm, graph=graph, scope=SCOPE)
    assert len(calls) == 1
    assert stats["schemas"] == 1
    assert stats["reconciled"]["merged"] >= 1
    active = [e for e in _activeEntities(graph) if e.entity_type == "schema"]
    assert len(active) == 1, "新写入的 near-dup schema 应在作用域收尾并入已有产物"
    assert set(active[0].metadata["evidence"]) == {"old-1", "m1", "m2"}
    assert active[0].metadata["proofCount"] == 3
