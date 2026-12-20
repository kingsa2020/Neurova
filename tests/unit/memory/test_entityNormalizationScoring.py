# -*- coding: utf-8 -*-
"""HS-11 实体归一复合评分（共现 + 时间邻近 + 归一文本编辑距离 + 硬门 + 防过合并）。

覆盖：
1. 单源常量、默认 on 开关 NEUROVA_MEMORY_ENTITY_SCORE 与安全回退；
2. 复合评分正例（同轮共现+时间邻近+高编辑/缩写相似度、共享图邻居共现、保留小X/显式 alias 强信号）；
3. 防过合并负例（张三/小张/张三丰、李雷/韩雷、不同实体类型、label 绝不模糊合并、
   仅时间/共现无文本相似度、文本相似但时间久远且无共现、identity/subject_key 冲突）；
4. 候选生成扩展（非前缀别名能进同作用域候选集）与跨作用域绝不合并；
5. 只影响新写入、不回写历史；
6. 归一决策 trace/audit 读面闭环（lastNormalizationTrace 与 metadata.normalizationAudit）。
"""
from __future__ import annotations

import pytest

from neurova.cognitive_layers.memory_layer import entity_normalization as en
from neurova.cognitive_layers.memory_layer.dependency_graph import (
    DependencyEdge,
    DependencyGraph,
    DependencyType,
    EntityNode,
    reset_dependency_graph,
)

SCOPE_A = ("agent-a", "tenant-a", "user-a", "direct")
SCOPE_B = ("agent-b", "tenant-a", "user-a", "direct")
SCOPE_TENANT_B = ("agent-a", "tenant-b", "user-a", "direct")
SCOPE_ROOM = ("agent-a", "tenant-a", "user-a", "room:r1")

T0 = 1_760_000_000.0


@pytest.fixture(autouse=True)
def _cleanGraph():
    reset_dependency_graph()
    yield
    reset_dependency_graph()


def _node(
    entityId: str,
    name: str,
    scope=SCOPE_A,
    *,
    entityType: str = "organization",
    createdAt: float = T0,
    subjectKey: str = "",
    **metadata,
) -> EntityNode:
    return EntityNode(
        id=entityId,
        name=name,
        entity_type=entityType,
        agent_id=scope[0],
        neuser_id=scope[1],
        user_id=scope[2],
        chat_scope=scope[3],
        created_at=createdAt,
        updated_at=createdAt,
        subject_key=subjectKey,
        metadata=metadata,
    )


def test_constantsAndEnvSwitchSingleSource(monkeypatch):
    """单源常量与默认 on 开关 NEUROVA_MEMORY_ENTITY_SCORE。"""
    assert en.ENTITY_SCORE_ENV == "NEUROVA_MEMORY_ENTITY_SCORE"
    assert 0.7 <= en.MERGE_THRESHOLD <= 0.9
    assert en.WEIGHT_TEXT + en.WEIGHT_COOCCURRENCE + en.WEIGHT_TEMPORAL == pytest.approx(1.0)

    monkeypatch.delenv(en.ENTITY_SCORE_ENV, raising=False)
    assert en.entityScoringEnabled() is True
    monkeypatch.setenv(en.ENTITY_SCORE_ENV, "off")
    assert en.entityScoringEnabled() is False
    monkeypatch.setenv(en.ENTITY_SCORE_ENV, "1")
    assert en.entityScoringEnabled() is True


def test_compositeScoringMergesCooccurringTemporalCloseVariants():
    """同作用域、同轮共现 + 时间邻近 + 高归一文本编辑距离的机构/项目别名应合并。"""
    graph = DependencyGraph()
    assert graph.add_entity(_node(
        "org-1", "Acme Corp", memory_id="m-100", occurred_at="2026-12-20T10:00:00+00:00",
    ))
    assert graph.add_entity(_node(
        "org-2", "Acme Corporation", memory_id="m-100", occurred_at="2026-12-20T10:15:00+00:00",
    ))
    assert "org-2" not in graph.entities
    canonical = graph.get_entity("org-1", scope=SCOPE_A)
    assert canonical is not None
    assert "acmecorporation" in canonical.metadata["aliases"]

    # 非前缀中文变体 + 共现 + 时间邻近（原候选召回与旧子串一刀切均无法合并）
    assert graph.add_entity(_node(
        "dept-1", "上海研发中心", memory_id="m-200", occurred_at="2026-12-20T11:00:00+00:00",
    ))
    assert graph.add_entity(_node(
        "dept-2", "上海研发部", memory_id="m-200", occurred_at="2026-12-20T11:05:00+00:00",
    ))
    assert "dept-2" not in graph.entities
    dept = graph.get_entity("dept-1", scope=SCOPE_A)
    assert dept is not None
    assert "上海研发部" in dept.metadata["aliases"]


def test_graphNeighborCooccurrenceContributesToCompositeMerge():
    """同作用域共享图邻居（共现）+ 时间邻近 + 高文本相似度应触发归一合并。"""
    graph = DependencyGraph()
    graph.add_entity(_node("hub", "数据库", entityType="object", memory_id="m-hub"))
    graph.add_entity(_node("p1", "Neurova平台", entityType="project", memory_id="m-1"))
    graph.add_dependency(DependencyEdge(
        id="e1", source_id="p1", target_id="hub",
        dep_type=DependencyType.PREREQUISITE,
        agent_id=SCOPE_A[0], neuser_id=SCOPE_A[1], user_id=SCOPE_A[2], chat_scope=SCOPE_A[3],
    ))

    assert graph.add_entity(_node("p2", "Neurova框架", entityType="project", memory_id="m-2"))
    # p2 尚无邻居，此时单靠文本与时间不应盲合（验证保守阈值）
    assert "p2" in graph.entities

    # 当 p2 也连向同一邻居 hub 形成图共现后，新写入别名 p3 经邻居共现归一
    graph.add_dependency(DependencyEdge(
        id="e2", source_id="p2", target_id="hub",
        dep_type=DependencyType.PREREQUISITE,
        agent_id=SCOPE_A[0], neuser_id=SCOPE_A[1], user_id=SCOPE_A[2], chat_scope=SCOPE_A[3],
    ))
    # 用带邻居共现的新写入验证复合分达标
    pCandidate = _node("p3", "Neurova框架", entityType="project", memory_id="m-3")
    existing = graph.get_entity("p2", scope=SCOPE_A)
    score = en.normalizationScore(pCandidate, existing, sharedNeighbors={"hub"})
    assert score >= en.MERGE_THRESHOLD


def test_overmergeGuardsHardGatesAndNegativeSamples():
    """硬门与防过合并：张三/小张/张三丰、李雷/韩雷、不同类型、label、无文本/久远时间均不合并。"""
    graph = DependencyGraph()

    # 1. 防过合并经典样本：张三 / 小张 合并，但 张三丰 绝不合并
    graph.add_entity(_node("zs", "张三", entityType="person", memory_id="m-p1"))
    graph.add_entity(_node("xz", "小张", entityType="person", memory_id="m-p1"))
    graph.add_entity(_node("zsf", "张三丰", entityType="person", memory_id="m-p1"))
    assert "xz" not in graph.entities
    assert "zsf" in graph.entities

    # 2. 同尾不同人 + 同轮同时间：李雷 vs 韩雷 绝不合并
    graph.add_entity(_node("li", "李雷", entityType="person", memory_id="m-p1"))
    graph.add_entity(_node("han", "韩雷", entityType="person", memory_id="m-p1"))
    assert {"li", "han"} <= set(graph.entities)

    # 3. 硬门：label / 类型不同 绝不合并（含直接调用 normalizationScore 与同 ID 篡改防线）
    pOrg = _node("same-org", "Acme", entityType="organization", memory_id="m-x")
    pPer = _node("same-per", "Acme", entityType="person", memory_id="m-x")
    assert en.normalizationScore(pOrg, pPer) == 0.0
    graph.add_entity(pOrg)
    graph.add_entity(pPer)
    assert {"same-org", "same-per"} <= set(graph.entities)

    # 同 ID 但不同 entity_type 必须硬拒，不得原地覆写类型
    pTamper = _node("same-org", "Acme", entityType="person", memory_id="m-x")
    assert graph.add_entity(pTamper) is False
    assert graph.get_entity("same-org", scope=SCOPE_A).entity_type == "organization"

    lbl1 = _node("lbl-1", "Release", entityType="label", memory_id="m-x")
    lbl2 = _node("lbl-2", "Release Candidate", entityType="label", memory_id="m-x")
    assert en.normalizationScore(lbl1, lbl2) == 0.0
    graph.add_entity(lbl1)
    graph.add_entity(lbl2)
    assert {"lbl-1", "lbl-2"} <= set(graph.entities)

    # 4. 同轮同秒但文本不相似：绝不因共现+时间被拉过阈值
    graph.add_entity(_node("loc-1", "北京", entityType="location", memory_id="m-loc"))
    graph.add_entity(_node("loc-2", "上海", entityType="location", memory_id="m-loc"))
    assert {"loc-1", "loc-2"} <= set(graph.entities)

    # 5. 文本相似但时间久远（30 天前）且无共现：绝不误合并
    graph.add_entity(_node("proj-1", "星辰计划A", entityType="project", memory_id="m-old"))
    graph.add_entity(_node("proj-2", "星辰计划B", entityType="project", createdAt=T0 + 30 * 86400, memory_id="m-new"))
    assert {"proj-1", "proj-2"} <= set(graph.entities)

    # 6. 显式 identity / subject_key 冲突：硬门 0.0
    sk1 = _node("sk-1", "Acme Corp", entityType="organization", memory_id="m-sk", subjectKey="subj:1")
    sk2 = _node("sk-2", "Acme Corporation", entityType="organization", memory_id="m-sk", subjectKey="subj:2")
    assert en.normalizationScore(sk1, sk2) == 0.0
    id1 = _node("id-1", "Acme Corp", entityType="organization", memory_id="m-id", entity_id="e1")
    id2 = _node("id-2", "Acme Corporation", entityType="organization", memory_id="m-id", entity_id="e2")
    assert en.normalizationScore(id1, id2) == 0.0


def test_scopedIsolationAndNoHistoricalRewrite(monkeypatch):
    """跨作用域绝不合并；新写入不回写历史既有实体；关闭开关安全回退旧规则。"""
    graph = DependencyGraph()
    # 历史两条独立实体先写入（不同时间、不同 memory）
    graph.add_entity(_node("h1", "Acme Corp", memory_id="m-old-1", createdAt=T0 - 40 * 86400))
    graph.add_entity(_node("h2", "Acme Corporation", memory_id="m-old-2", createdAt=T0 - 39 * 86400))
    assert {"h1", "h2"} <= set(graph.entities)

    # 跨作用域同轮同名变体绝不跨桶合并
    graph.add_entity(_node("other-scope", "Acme Corporation", scope=SCOPE_B, memory_id="m-cur"))
    graph.add_entity(_node("other-tenant", "Acme Corporation", scope=SCOPE_TENANT_B, memory_id="m-cur"))
    graph.add_entity(_node("other-room", "Acme Corporation", scope=SCOPE_ROOM, memory_id="m-cur"))
    assert {"h1", "h2"} <= set(graph.entities)

    # 新写入在同作用域与 h1 共现且时间接近 → 合并到 h1，但历史实体 h2 不被回写/删除
    graph.add_entity(_node("cur-1", "Acme Corporation", memory_id="m-old-1", createdAt=T0))
    assert "cur-1" not in graph.entities
    assert "h2" in graph.entities

    # 关闭复合评分开关：回退旧规则（仅显式身份/同名/alias/小X）
    graph2 = DependencyGraph()
    monkeypatch.setenv(en.ENTITY_SCORE_ENV, "off")
    graph2.add_entity(_node("off-1", "Acme Corp", memory_id="m-off"))
    graph2.add_entity(_node("off-2", "上海研发中心", memory_id="m-off"))
    graph2.add_entity(_node("off-3", "上海研发部", memory_id="m-off"))
    assert "off-3" in graph2.entities


def test_normalizationDecisionTraceAndAuditExposedOnReadFace():
    """候选合并/新建决策必须记录 trace 与 metadata.normalizationAudit 供读面查询。"""
    graph = DependencyGraph()
    graph.add_entity(_node("org-a", "Acme Corp", memory_id="m-audit"))
    graph.add_entity(_node("org-b", "Acme Corporation", memory_id="m-audit"))

    trace = graph.lastNormalizationTrace()
    assert trace is not None
    assert trace["action"] == "merge"
    assert trace["canonicalId"] == "org-a"
    assert trace["score"] >= en.MERGE_THRESHOLD
    assert trace["signals"]["cooccurrence"] > 0.0
    assert trace["signals"]["temporalProximity"] > 0.0
    assert trace["signals"]["textSimilarity"] >= en.MIN_TEXT_SIMILARITY_FLOOR

    canonical = graph.get_entity("org-a", scope=SCOPE_A)
    audit = canonical.metadata.get("normalizationAudit")
    assert isinstance(audit, dict)
    assert audit["action"] == "merge"
    assert audit["score"] >= en.MERGE_THRESHOLD

    # 新建不合并的实体也要有 create trace 与审计
    graph.add_entity(_node("org-c", "独立机构", memory_id="m-solo"))
    traceCreate = graph.lastNormalizationTrace()
    assert traceCreate["action"] == "create"
    assert traceCreate["canonicalId"] == "org-c"
    createdNode = graph.get_entity("org-c", scope=SCOPE_A)
    assert createdNode.metadata["normalizationAudit"]["action"] == "create"
