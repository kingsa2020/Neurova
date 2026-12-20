# -*- coding: utf-8 -*-
"""HS-07 巩固产物新鲜度、失效级联与源存活（升级计划 波 1 收官）。

钉住的契约：
- 写入钩子：remember 成功后同作用域内 evidence/basedOn 未包含新行、且关键词重叠
  ≥ 阈值的观察态实体与常驻答案 → 只标 stale=true / staleSince / staleReason="newEvidence"
  （只标不删、不调 LLM）；无关写入不误标；门控 NEUROVA_MEMORY_FRESHNESS=0 全静默；
- 读面消费：observationView / lookupStandingAnswer / standingAnswerMemories（注入内容带
  显式「可能已过时」提示）/ 召回融合 metadata 与 trace 记录；
- 失效级联：forget（软删/硬删）与 S16 supersede 等源移除点 → 部分依据失效标 stale、
  全部依据失效标 invalid + needsRecompute（排队重算），产物保留不物理删；lineage 复用
  现有 evidence/basedOn，不造第二套血缘；
- 源存活与并发：睡眠归纳提交前校验证据源仍在作用域且未失效（LLM 期间删源 → 中止该批
  source_lost）；作用域级写集锁 RLock 可重入且不同作用域互不阻塞；
- 无 stale 时行为逐位同旧（不加提示、不写标记）。
"""
from __future__ import annotations

import threading

import pytest

from neurova.cognitive_layers.memory_layer.dependency_graph import (
    DependencyGraph,
    EntityNode,
    get_dependency_graph,
    reset_dependency_graph,
)
from neurova.cognitive_layers.memory_layer.manager import MemoryManager

pytestmark = pytest.mark.timeout(300)


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    from neurova.cognitive_layers.memory_layer import standing_answers as sa

    reset_dependency_graph()
    monkeypatch.delenv("NEUROVA_MEMORY_FRESHNESS", raising=False)
    monkeypatch.delenv("NEUROVA_SLEEP_INDUCTION", raising=False)
    sa.setStandingGate(None)
    sa.setSynthesisGate(None)
    yield
    sa.setStandingGate(None)
    sa.setSynthesisGate(None)
    reset_dependency_graph()


def _mgr(tmp_path, name="fresh.db"):
    return MemoryManager(db_path=str(tmp_path / name), agent_id="agent-f", enable_buffer=False)


def _observation(
    obs_id="core_schema:agent-f:1",
    *,
    evidence=("m1", "m2"),
    pattern="部署失败后回滚到上一版本",
    name="部署失败回滚纪律",
):
    from neurova.cognitive_layers.memory_layer.observation_contract import (
        contractObservationMetadata,
    )

    scope = ("agent-f", "n1", "u1", "direct")
    return EntityNode(
        id=obs_id,
        name=name,
        entity_type="core_schema",
        agent_id=scope[0],
        neuser_id=scope[1],
        user_id=scope[2],
        chat_scope=scope[3],
        metadata=contractObservationMetadata(
            {
                "pattern": pattern,
                "evidence": list(evidence),
                "scope": [scope[0], scope[1], scope[2]],
                "induced_at": "2026-12-20T00:00:00+00:00",
                "name": name,
            },
            scope=scope,
        ),
    )


def test_newEvidenceMarksObservationAndStandingStaleThenRefreshClears(tmp_path):
    from neurova.cognitive_layers.memory_layer import standing_answers as sa
    from neurova.cognitive_layers.memory_layer.freshness import memoryFreshnessEnabled
    from neurova.cognitive_layers.memory_layer.observation_contract import observationView

    assert memoryFreshnessEnabled() is True, "NEUROVA_MEMORY_FRESHNESS 未设置时默认 on"
    sa.setStandingGate(True)
    sa.setSynthesisGate(False)
    m = _mgr(tmp_path)
    graph = get_dependency_graph()
    with m.request_scope(neuser_id="n1", user_id="u1"):
        m1 = m.remember("流程：部署失败后回滚到上一版本", memory_type="episodic")
        m2 = m.remember("流程：部署失败后回滚到上一版本并通知", memory_type="episodic")
        assert graph.add_entity(_observation(evidence=(m1, m2)))
        written = sa.refreshStandingAnswers(m)
        assert written, "常驻答案应写入"
        topic = written[0]
        baselineHit = sa.lookupStandingAnswer(m, topic)
        assert baselineHit is not None and not baselineHit.get("stale")
        assert "可能已过时" not in sa.standingAnswerMemories(m, topic)[0]["content"]

        m3 = m.remember("流程：部署失败后回滚到上一版本并保留日志", memory_type="episodic")

        entity = graph.get_entity("core_schema:agent-f:1")
        assert entity is not None
        assert entity.metadata.get("stale") is True
        assert entity.metadata.get("staleReason") == "newEvidence"
        assert entity.metadata.get("staleSince")
        assert entity.metadata.get("staleSource") == m3
        assert entity.metadata.get("evidence") == [m1, m2], "只标不删、不改 evidence"
        assert entity.metadata.get("invalid") in (None, False)
        view = observationView(entity)
        assert view["stale"] is True and view["invalid"] is False
        assert "可能已过时" in view["freshnessHint"]

        hit = sa.lookupStandingAnswer(m, topic)
        assert hit is not None and hit.get("stale") is True
        assert "可能已过时" in hit.get("freshnessHint", "")
        assert hit["structured_body"].get("stale") is True
        rows = sa.standingAnswerMemories(m, topic)
        assert rows and "可能已过时" in rows[0]["content"]
        assert rows[0]["metadata"].get("stale") is True
        assert "可能已过时" in rows[0]["metadata"].get("freshness_hint", "")

        # 下次归纳重算（同主题刷新收进新证据）清除 stale 标记
        written2 = sa.refreshStandingAnswers(m)
        assert topic in written2
        hit2 = sa.lookupStandingAnswer(m, topic)
        assert not hit2.get("stale")
        block = hit2["structured_body"]["sections"][0]["blocks"][0]
        assert m3 in block["sourceIds"]


def test_unrelatedWriteAndGateOffKeepDefaultBehavior(tmp_path, monkeypatch):
    from neurova.cognitive_layers.memory_layer import standing_answers as sa
    from neurova.cognitive_layers.memory_layer.freshness import memoryFreshnessEnabled
    from neurova.cognitive_layers.memory_layer.observation_contract import observationView

    sa.setStandingGate(True)
    sa.setSynthesisGate(False)
    m = _mgr(tmp_path)
    graph = get_dependency_graph()
    with m.request_scope(neuser_id="n1", user_id="u1"):
        m1 = m.remember("流程：部署失败后回滚到上一版本", memory_type="episodic")
        m2 = m.remember("流程：部署失败后回滚到上一版本并通知", memory_type="episodic")
        graph.add_entity(_observation(evidence=(m1, m2)))
        topic = sa.refreshStandingAnswers(m)[0]
        plainContent = sa.standingAnswerMemories(m, topic)[0]["content"]

        m.remember("天文观测适合在冬季进行", memory_type="episodic")
        entity = graph.get_entity("core_schema:agent-f:1")
        view = observationView(entity)
        assert view["stale"] is False and view["invalid"] is False
        assert view["freshnessHint"] == ""
        assert not entity.metadata.get("stale")
        assert not sa.lookupStandingAnswer(m, topic).get("stale")
        assert sa.standingAnswerMemories(m, topic)[0]["content"] == plainContent

        monkeypatch.setenv("NEUROVA_MEMORY_FRESHNESS", "0")
        assert memoryFreshnessEnabled() is False
        m.remember("流程：部署失败后从上一版本恢复并保留日志", memory_type="episodic")
        entity2 = graph.get_entity("core_schema:agent-f:1")
        assert not entity2.metadata.get("stale")
        assert observationView(entity2)["stale"] is False
        assert not sa.lookupStandingAnswer(m, topic).get("stale")
        assert "可能已过时" not in sa.standingAnswerMemories(m, topic)[0]["content"]


def test_forgetCascadesPartialStaleAndTotalInvalid(tmp_path):
    from neurova.cognitive_layers.memory_layer import standing_answers as sa

    sa.setStandingGate(True)
    sa.setSynthesisGate(False)
    m = _mgr(tmp_path)
    graph = get_dependency_graph()
    with m.request_scope(neuser_id="n1", user_id="u1"):
        a = m.remember("报销审批需要直属上级与财务双签", memory_type="episodic")
        b = m.remember("报销审批需在周五前提交", memory_type="episodic")
        c = m.remember("报销发票需上传电子凭证", memory_type="episodic")
        graph.add_entity(_observation(
            "core_schema:agent-f:cascade",
            evidence=(a, b), pattern="报销审批双签", name="报销审批",
        ))
        graph.add_entity(_observation(
            "core_schema:agent-f:hard",
            evidence=(c,), pattern="报销发票上传", name="报销发票",
        ))
        assert sa.upsertStandingAnswer(m, "报销审批流程", "直属上级与财务双签", [a, b])

        m.forget(a)
        node = graph.get_entity("core_schema:agent-f:cascade")
        assert node is not None, "级联只标不物理删"
        assert node.metadata.get("stale") is True
        assert node.metadata.get("staleReason") == "evidenceInvalid"
        assert not node.metadata.get("invalid")
        hitPartial = sa.lookupStandingAnswer(m, "报销审批流程")
        assert hitPartial.get("stale") is True and not hitPartial.get("invalid")

        m.forget(b)
        node = graph.get_entity("core_schema:agent-f:cascade")
        assert node is not None
        assert node.metadata.get("invalid") is True
        assert node.metadata.get("invalidReason") == "evidenceInvalid"
        assert node.metadata.get("needsRecompute") is True
        assert not node.metadata.get("stale")
        hitAll = sa.lookupStandingAnswer(m, "报销审批流程")
        assert hitAll.get("invalid") is True
        assert "已失效" in hitAll.get("freshnessHint", "")

        m.forget(c, soft=False)
        hard = graph.get_entity("core_schema:agent-f:hard")
        assert hard is not None and hard.metadata.get("invalid") is True
        assert hard.metadata.get("needsRecompute") is True


def test_supersedeCascadeMarksDependentObservationInvalid(tmp_path, monkeypatch):
    import neurova.memory_discipline as md
    from neurova.cognitive_layers.memory_layer import conflict

    m = _mgr(tmp_path)
    graph = get_dependency_graph()
    with m.request_scope(neuser_id="n1", user_id="u1"):
        old = m.remember("口径：报销需要纸质单", memory_type="episodic")
        new = m.remember("口径：报销不需要纸质单", memory_type="episodic")
        graph.add_entity(_observation(
            "core_schema:agent-f:sup",
            evidence=(old,), pattern="报销需要纸质单", name="报销口径",
        ))
        monkeypatch.setattr(
            conflict, "judgeClauseConflict",
            lambda a, b: ("conflict", a, b, "monkeypatch-basis"),
        )
        md._supersedeContradictions(
            m, new, "口径：报销不需要纸质单", {"chat_scope": "direct"}, taskKey=None,
        )
        oldMem = m._memories.get(old)
        assert oldMem is not None
        stage = str(getattr(oldMem.lifecycle_stage, "value", oldMem.lifecycle_stage)).lower()
        assert "forgotten" in stage
        node = graph.get_entity("core_schema:agent-f:sup")
        assert node is not None and node.metadata.get("invalid") is True
        assert node.metadata.get("needsRecompute") is True


def test_inductionAbortsWhenEvidenceSourceLostMidBatch(monkeypatch):
    monkeypatch.setenv("NEUROVA_SLEEP_INDUCTION", "1")
    from neurova.cognitive_layers.memory_layer.sleep_induction import runSleepInduction

    rows = [
        {
            "id": "m1", "content": "部署失败后回滚到上一版本",
            "embedding": [1.0, 0.0], "lifecycle_stage": "active",
            "memory_type": "semantic", "category": "general",
            "agent_id": "a1", "neuser_id": "n1", "user_id": "u1",
            "temperature": 50.0,
        },
        {
            "id": "m2", "content": "发布出错时回滚上一版本",
            "embedding": [0.99, 0.1], "lifecycle_stage": "active",
            "memory_type": "semantic", "category": "general",
            "agent_id": "a1", "neuser_id": "n1", "user_id": "u1",
            "temperature": 50.0,
        },
    ]

    class _FakeManager:
        def get_all_memories(self, scoped=False):
            return list(rows)

    def _llm(prompt):
        rows[0]["lifecycle_stage"] = "forgotten"
        return '{"name": "回滚纪律", "pattern": "部署失败后回滚到上一版本"}'

    graph = DependencyGraph()
    stats = runSleepInduction(_FakeManager(), _llm, graph=graph)
    assert stats["schemas"] == 0 and stats["entities"] == []
    assert stats.get("source_lost") == 1
    assert not [
        e for e in graph.entities.values() if e.entity_type == "schema"
    ], "源失效时该批不得写图"


def test_coreSchemaRefineClearsFreshnessMarks():
    from neurova.cognitive_layers.memory_layer import sleep_induction as si

    graph = DependencyGraph()
    si._upsertCoreSchema(
        graph, scope=("agentA", "neu1", "u1"),
        parsed={"name": "发布节奏", "pattern": "发布日固定为周五"},
        evidence=["mem-1"],
    )
    node = next(e for e in graph.entities.values() if e.metadata.get("name") == "发布节奏")
    node.metadata.update({
        "stale": True, "staleSince": "2026-12-20T00:00:00+00:00",
        "staleReason": "newEvidence", "invalid": True,
        "invalidSince": "2026-12-20T00:00:00+00:00",
        "invalidReason": "evidenceInvalid", "needsRecompute": True,
    })
    si._upsertCoreSchema(
        graph, scope=("agentA", "neu1", "u1"),
        parsed={"name": "发布节奏", "pattern": "发布日固定为周二"},
        evidence=["mem-2"], member_ids=["schema-1"],
    )
    assert not node.metadata.get("stale")
    assert not node.metadata.get("invalid")
    assert not node.metadata.get("needsRecompute")
    assert node.metadata.get("proofCount") == 2


def test_scopeWriteLockReentrantAndPerScope():
    from neurova.cognitive_layers.memory_layer.freshness import (
        getScopeWriteLock,
        scopeWriteLock,
    )

    scopeA = ("agent-f", "n1", "u1", "direct")
    scopeB = ("agent-f", "n1", "u1", "room:x")
    lockA = getScopeWriteLock(scopeA)
    lockB = getScopeWriteLock(scopeB)
    assert lockA is getScopeWriteLock(scopeA)
    assert lockA is not lockB

    held = threading.Event()
    release = threading.Event()

    def _worker():
        with scopeWriteLock(scopeA):
            held.set()
            release.wait(2)

    thread = threading.Thread(target=_worker)
    thread.start()
    try:
        assert held.wait(2), "工作线程应取得作用域锁"
        assert lockB.acquire(blocking=False), "不同作用域互不阻塞"
        lockB.release()
        assert lockA.acquire(blocking=False) is False, "同作用域并发写应互斥"
    finally:
        release.set()
        thread.join(2)
    assert lockA.acquire(blocking=False)
    lockA.release()
    with scopeWriteLock(scopeA):
        with scopeWriteLock(scopeA):
            assert lockA.acquire(blocking=False), "同线程应可重入"
            lockA.release()


def test_recallFuseSurfacesFreshnessHintAndTrace(tmp_path):
    from neurova.cognitive_layers.memory_layer.neurova_recall import (
        NeurovaRecallEngine,
        RecalledMemory,
        RecallChannel,
    )

    engine = NeurovaRecallEngine(_mgr(tmp_path), use_plugins=False)
    mem = RecalledMemory(
        memory_id="obs-1",
        content="部署失败回滚纪律",
        score=0.5,
        channel=RecallChannel.GRAPH,
        metadata={
            "stale": True,
            "staleReason": "newEvidence",
            "staleSince": "2026-12-20T00:00:00+00:00",
        },
    )
    fused = engine._fuseResults("部署失败", [mem], {}, None, 5)
    assert fused and "可能已过时" in fused[0].content
    assert fused[0].metadata.get("freshness", {}).get("stale") is True
    assert fused[0].metadata.get("freshness", {}).get("hint")
    trace = engine.last_trace.get("freshness") or {}
    assert trace.get("stale") == ["obs-1"]
    assert trace.get("hint_count") == 1
