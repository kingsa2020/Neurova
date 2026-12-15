# -*- coding: utf-8 -*-
"""O1 模拟生产域（全 25 CQ）的模拟数据源与 expected/actual 对拍。

只用于观察管道：临时 KnowledgeFactStore + 真 gate/engine/注册表；期望答案由本
模块 fixture 与本模块常量给出，全部标记 `simulated=true`，不写生产 CQ 矩阵、
不冒充产品正确率。基线 CQ-01/02/03/04/05/06/08/10/12/13/14/15 由
`cq_simulated_domain` 提供；本模块补齐 CQ-07/09/11/16..25 的数据源与期望值。

真值来源两类，逐条在 `TRUTH_KIND_BY_CQ` 标注：
- `independent`：expected 由 fixture 设计直接给出（手写闭包/分组/允许值/映射），
  actual 来自仓内真实模块 API——两套来源不共享计算路径；
- `roundtrip`：expected 是同一内容的另一份表示（导出文本读回、增量 vs 全量），
  只证一致性/无损，不证业务语义正确。
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List

from neurova.benchmark.cq_simulated_domain import (
    SIMULATED_SOURCE,
    buildSimulatedDomain,
    evaluateSimulatedDomain,
)
from neurova.knowledge.foundation.admission import (
    AdmissionRequest,
    productionAdmissionGate,
)
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

#: 模拟域数据源标识（与基线域同族、不同版本号，便于读数时区分覆盖面）
SIMULATED_SOURCE_ALL = "simulated-sources-v1"

#: 本模块补齐的 13 个 CQ（基线域之外的缺口）
EXTRA_CQ_IDS = (
    "CQ-07", "CQ-09", "CQ-11", "CQ-16", "CQ-17", "CQ-18", "CQ-19",
    "CQ-20", "CQ-21", "CQ-22", "CQ-23", "CQ-24", "CQ-25",
)

#: 每条 CQ 的真值来源：independent＝fixture 设计真值 vs 模块 API；
#: roundtrip＝同一内容两套表示的一致性（导出读回/增量与全量）。
TRUTH_KIND_BY_CQ: Dict[str, str] = {
    "CQ-01": "independent", "CQ-02": "independent", "CQ-03": "independent",
    "CQ-04": "independent", "CQ-05": "independent", "CQ-06": "independent",
    "CQ-07": "roundtrip", "CQ-08": "independent", "CQ-09": "independent",
    "CQ-10": "independent", "CQ-11": "independent", "CQ-12": "independent",
    "CQ-13": "independent", "CQ-14": "independent", "CQ-15": "independent",
    "CQ-16": "independent", "CQ-17": "independent", "CQ-18": "independent",
    "CQ-19": "independent", "CQ-20": "independent", "CQ-21": "independent",
    "CQ-22": "independent", "CQ-23": "independent", "CQ-24": "independent",
    "CQ-25": "independent",
}

#: CQ-16 决策因果链 fixture（a → b → c，caused 边）
DECISION_CHAIN = ("sim_d16_a", "sim_d16_b", "sim_d16_c")

#: CQ-19 社区 fixture：两簇各三条互证边，簇间仅一条弱链
COMMUNITY_CLUSTERS = (["A1", "A2", "A3"], ["B1", "B2", "B3"])
COMMUNITY_EDGES = [
    ("A1", "A2", "linked_a"), ("A2", "A1", "linked_a"),
    ("A2", "A3", "linked_b"), ("A3", "A2", "linked_a"),
    ("A3", "A1", "linked_b"), ("A1", "A3", "linked_a"),
    ("B1", "B2", "linked_a"), ("B2", "B1", "linked_a"),
    ("B2", "B3", "linked_b"), ("B3", "B2", "linked_a"),
    ("B3", "B1", "linked_b"), ("B1", "B3", "linked_a"),
    ("A1", "B1", "linked_b"),
]

#: CQ-20 消解 fixture：device 近形对（词面不同）+ person 同词对；跨类型对不进候选
RESOLUTION_NODES = [
    ("n1", "RouterA1", "device"),
    ("n2", "router a1", "device"),
    ("n3", "SwitchB1", "device"),
    ("n4", "CustomerProfile", "person"),
    ("n5", "customer profile", "person"),
]
RESOLUTION_EXPECTED_PAIRS = (("n1", "n2"), ("n4", "n5"))

#: CQ-21 semi-naive fixture：A21 → B21 → C21 的传递闭包（独立手算真值）
REACHABLE_CHAIN = (("A21", "B21"), ("B21", "C21"))
REACHABLE_EXPECTED = (("A21", "B21"), ("A21", "C21"), ("B21", "C21"))

#: CQ-22 SPARQL fixture：链式 linked 事实与投影查询应返回的客体（独立手写真值）
SPARQL_CHAIN = (("A22", "B22"), ("B22", "C22"))
SPARQL_EXPECTED_OBJECTS = ("B22", "C22")

#: CQ-23 企业摄取 fixture：源行 → 主体/谓词/客体映射（expected 由行手写）
INGEST_ROWS = (("alpha", "open"), ("beta", "closed"))

#: CQ-18 切块 fixture：三句中文文本按 sentence 策略切（expected 手写）
CHUNK_TEXT = "甲。乙。丙。"

#: CQ-11 形状 fixture：has_risk 允许值闭集与越界探针值（expected 由允许值手写）
RISK_ALLOWED = ("High", "Low")
RISK_REJECTED = "Medium"

#: CQ-09 upper-lite 父链（expected 按上层本体设计手写，actual 读注册表）
UPPER_LITE_PARENTS = {
    "Continuant": "Entity",
    "Occurrent": "Entity",
    "Agent": "Continuant",
    "Document": "Continuant",
    "Concept": "Continuant",
    "Event": "Occurrent",
}


def _admitFor(gate: Any, agentId: str, subject: str, predicate: str,
              obj: str) -> str:
    """经生产装配闸在指定 agent 圈域写一条三元组（模拟域 fixture 专用）。"""
    content = "%s %s %s" % (subject, predicate, obj)
    return gate.admit(
        AdmissionRequest(
            agentId=agentId,
            subjectLabel=subject,
            predicateTermId=predicate,
            objectTerm=obj,
            content=content,
            assertions=[{
                "actorType": "pipeline",
                "actorId": "simulated-sources",
                "mediumRef": "sim:domain",
                "statementText": content,
            }],
        ),
        allowPendingSegments=True,
    ).factId


def _buildTurtleFixture(store: Any, registry: Any, gate: Any) -> Dict[str, Any]:
    """CQ-07：Turtle 导出/读回 fixture（ASCII 标签，主体 IRI 可无损读回）。"""
    registry.register("device", "concept", label="设备")
    _admitFor(gate, "sim-cq07", "RouterA1", "located_in", "RoomA1")
    _admitFor(gate, "sim-cq07", "RouterA1", "is_a", "device")
    return {"agentId": "sim-cq07", "subjectLabel": "RouterA1"}


def _buildShapeFixture(store: Any, registry: Any, gate: Any) -> Dict[str, Any]:
    """CQ-11：形状注册表 fixture——has_risk 允许值闭集，先写一条合规事实。"""
    from neurova.knowledge.ontology.shapes import ShapeRegistry

    registry.registerMany([
        {"termId": "has_risk", "kind": "relation"},
    ])
    ShapeRegistry(store).register(
        tenantId="default",
        shapeId="sim_risk_enum",
        targetKind="relation",
        targetTermId="has_risk",
        pathJson={"predicate": "has_risk"},
        constraintKind="in",
        constraintJson={"values": list(RISK_ALLOWED)},
        severity="violation",
        message="风险等级取值越界（模拟域）",
    )
    _admitFor(gate, "sim-cq11", "RiskProbe", "has_risk", "High")
    return {"agentId": "sim-cq11", "subjectLabel": "RiskProbe",
            "predicate": "has_risk"}


def _buildDecisionFixture(store: Any) -> Dict[str, Any]:
    """CQ-16/17/25：决策台账 fixture——因果链、判例语料、追责主体。"""
    from neurova.knowledge.ontology.decision_ledger import DecisionLedger

    ledger = DecisionLedger(store)
    ledger.recordDecision(
        tenantId="default", category="shipping",
        scenario="大促延迟发货", reasoning="运力不足，批准延迟发货",
        outcome="approved", confidence=0.8, decisionMaker="ops",
        ownerId="ops", decisionId=DECISION_CHAIN[0],
    )
    ledger.recordDecision(
        tenantId="default", category="shipping",
        scenario="启动备用运力", reasoning="延迟触发运力调度",
        outcome="approved", confidence=0.7, decisionMaker="ops",
        ownerId="ops", decisionId=DECISION_CHAIN[1],
    )
    ledger.recordDecision(
        tenantId="default", category="service",
        scenario="客户通知", reasoning="延迟后通知客户",
        outcome="done", confidence=0.9, decisionMaker="ops",
        ownerId="ops", decisionId=DECISION_CHAIN[2],
    )
    ledger.linkDecisions(DECISION_CHAIN[0], DECISION_CHAIN[1], "caused",
                         tenantId="default")
    ledger.linkDecisions(DECISION_CHAIN[1], DECISION_CHAIN[2], "caused",
                         tenantId="default")
    ledger.recordDecision(
        tenantId="default", category="ops",
        scenario="coldchain temperature excursion",
        reasoning="coldchain sensor drift approved reroute",
        outcome="approved", confidence=0.75, decisionMaker="ops",
        ownerId="ops", decisionId="sim_d17_cold",
    )
    ledger.recordDecision(
        tenantId="default", category="ops",
        scenario="warehouse power outage",
        reasoning="night outage approved manual logging",
        outcome="approved", confidence=0.6, decisionMaker="ops",
        ownerId="ops", decisionId="sim_d17_power",
    )
    ledger.recordDecision(
        tenantId="default", category="audit",
        scenario="追责演练", reasoning="谁依据什么改了什么（模拟域）",
        outcome="reviewed", confidence=0.9, decisionMaker="alice25",
        ownerId="alice25", decisionId="sim_d25",
    )
    return {"chain": DECISION_CHAIN, "precedentQuery": "coldchain",
            "precedentExpected": ["sim_d17_cold"], "actor": "alice25",
            "decisionAction": "audit: 追责演练"}


def _buildCommunityFixture(store: Any, registry: Any, gate: Any) -> Dict[str, Any]:
    """CQ-19：两簇互证图（簇内多边加权、簇间单弱链），独立 agent 圈域。"""
    registry.registerMany([
        {"termId": "linked_a", "kind": "relation"},
        {"termId": "linked_b", "kind": "relation"},
    ])
    for src, dst, predicate in COMMUNITY_EDGES:
        _admitFor(gate, "sim-cq19", src, predicate, dst)
    return {"agentId": "sim-cq19"}


def _buildResolutionFixture() -> Dict[str, Any]:
    """CQ-20：消解候选节点（GraphNode 真类；blocking 是鸭子类型 API）。"""
    from neurova.cognitive_layers.knowledge_graph.manager import GraphNode

    nodes = [
        GraphNode(node_id=nodeId, label=label, node_type=nodeType)
        for nodeId, label, nodeType in RESOLUTION_NODES
    ]
    return {"nodes": nodes}


def _buildReachabilityFixture(store: Any, registry: Any, gate: Any,
                              engine: Any) -> Dict[str, Any]:
    """CQ-21：互递归传递闭包 fixture（semi-naive 增量 vs 独立手算闭包）。"""
    registry.registerMany([
        {"termId": "linked", "kind": "relation"},
        {"termId": "reachable", "kind": "relation"},
    ])
    engine.registerRule(
        "sim_reach_base", "reachable",
        body=[{"atom": "linked", "subject": "S", "object": "O"}],
        headSubjectVar="S", materialization="enforce", tenantId="default",
    )
    engine.registerRule(
        "sim_reach_rec", "reachable",
        body=[{"atom": "linked", "subject": "S", "object": "M"},
              {"atom": "reachable", "subject": "M", "object": "O"}],
        headSubjectVar="S", materialization="enforce", tenantId="default",
    )
    for subject, obj in REACHABLE_CHAIN:
        _admitFor(gate, "sim-cq21", subject, "linked", obj)
    return {"agentId": "sim-cq21"}


def _buildSparqlFixture(store: Any, registry: Any, gate: Any) -> Dict[str, Any]:
    """CQ-22：SPARQL 投影/溯因 fixture（真实导出投影 + 只读查询）。

    链式两条（A22→B22→C22）：同主体同谓词的多客体会被冲突裁决取代成一行，
    链式分布让投影里两条事实都可见。
    """
    registry.registerMany([
        {"termId": "linked", "kind": "relation"},
    ])
    for subject, obj in SPARQL_CHAIN:
        _admitFor(gate, "sim-cq22", subject, "linked", obj)
    return {"agentId": "sim-cq22", "subject": "A22", "object": "B22",
            "predicate": "linked"}


def _buildEnterpriseFixture(store: Any, registry: Any) -> Dict[str, Any]:
    """CQ-23/24：fake adapter → EnterpriseIngestor → admission 摄取管道。

    行集经进程内 fake adapter 取出（不联网），映射见 descriptor；期望事实由
    fixture 行手写（order:<id> has_status <status>），actual 读库与导出面。
    """
    from neurova.knowledge.enterprise.fake_adapter import FakeEnterpriseAdapter
    from neurova.knowledge.enterprise.registry import EnterpriseIngestor

    registry.registerMany([
        {"termId": "Order", "kind": "concept"},
        {"termId": "has_status", "kind": "relation", "domain": ["Order"]},
    ])
    rows = [{"order_id": orderId, "status": status}
            for orderId, status in INGEST_ROWS]
    adapter = FakeEnterpriseAdapter(sourceId="sim_lake", rows=rows)
    batch = asyncio.run(adapter.fetchBatch(None, 100))
    descriptor = {
        "sourceId": "sim_lake",
        "tenantId": "default",
        "sourceType": "http_pull",
        "logicalTable": "orders",
        "subject": {"template": "order:{order_id}",
                    "externalKey": "{order_id}"},
        "predicate": {"termId": "has_status"},
        "object": {"column": "status", "kind": "column"},
        "qualifiers": {},
        "enabled": True,
        "agentId": "sim-cq23",
    }
    result = EnterpriseIngestor(store, registry=registry).ingestBatch(
        descriptor, batch.rows)
    return {"agentId": "sim-cq23", "admitted": int(result["admitted"])}


def buildSimulatedAllCqs(store: Any) -> Dict[str, Any]:
    """在基线模拟域上补齐 13 个缺口 CQ 的 fixture，并给出全部 expected。

    调用方负责临时库生命周期；同一 store 上 `evaluateSimulatedAllCqs` 只跑一次
    （含动作执行与写入门，重复运行会改变状态——与基线域同口径）。
    """
    base = buildSimulatedDomain(store)
    registry = OntologyTermRegistry(store)
    gate = productionAdmissionGate(store)
    engine = base["engine"]

    sources: Dict[str, Any] = {
        "cq07": _buildTurtleFixture(store, registry, gate),
        "cq11": _buildShapeFixture(store, registry, gate),
        "decisions": _buildDecisionFixture(store),
        "cq19": _buildCommunityFixture(store, registry, gate),
        "cq20": _buildResolutionFixture(),
        "cq21": _buildReachabilityFixture(store, registry, gate, engine),
        "cq22": _buildSparqlFixture(store, registry, gate),
        "cq23": _buildEnterpriseFixture(store, registry),
    }

    # CQ-07 expected：主体 IRI 来自身份键（同一主体在导出与解析两处必须同一 IRI）
    from neurova.knowledge.ontology.turtle import iri, literal

    turtleKey = store.resolveSubjectKey("sim-cq07", "RouterA1")
    expected: Dict[str, Any] = {
        "CQ-07": {
            "triples": sorted([
                [iri(turtleKey), "kbg:located_in", literal("RoomA1")],
                [iri(turtleKey), "rdf:type", iri("device")],
            ]),
            "byteIdentical": True,
        },
        "CQ-09": {"parents": dict(UPPER_LITE_PARENTS), "allSeeded": True},
        "CQ-11": {"findingCounts": {"High": 0, RISK_REJECTED: 1},
                  "allowedAdmitted": True},
        "CQ-16": {
            "up": [[DECISION_CHAIN[1], "caused", "up"],
                   [DECISION_CHAIN[0], "caused", "up"]],
            "down": [[DECISION_CHAIN[1], "caused", "down"],
                     [DECISION_CHAIN[2], "caused", "down"]],
        },
        "CQ-17": list(sources["decisions"]["precedentExpected"]),
        "CQ-18": ["甲。", "乙。", "丙。"],
        "CQ-19": sorted([sorted(cluster) for cluster in COMMUNITY_CLUSTERS]),
        "CQ-20": {
            "pairs": sorted([sorted(pair) for pair in RESOLUTION_EXPECTED_PAIRS]),
            "subsetOfFullScan": True,
        },
        "CQ-21": sorted([list(pair) for pair in REACHABLE_EXPECTED]),
        "CQ-22": {"sparql": list(SPARQL_EXPECTED_OBJECTS),
                  "abductionSatisfied": True},
        "CQ-23": {
            "admitted": 2,
            "facts": sorted([
                ["order:%s" % orderId, "has_status", status]
                for orderId, status in INGEST_ROWS
            ]),
        },
        "CQ-24": {
            "edges": sorted([
                ["order:%s" % orderId, status, "has_status"]
                for orderId, status in INGEST_ROWS
            ]),
            "deterministic": True,
        },
        "CQ-25": {"decisionEvents": 1,
                  "action": sources["decisions"]["decisionAction"]},
    }
    base["expected"].update(expected)
    base["sources"] = sources
    return base


def _evaluateExtraCqs(store: Any, context: Dict[str, Any]) -> Dict[str, Any]:
    """13 个缺口 CQ 的 actual：全部走仓内真实模块 API（只读或只写模拟域）。"""
    from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore

    sources = context["sources"]
    actual: Dict[str, Any] = {}

    # CQ-07：全库导出两次逐字节一致；读回后主体三元组与期望表示对齐
    from neurova.knowledge.ontology.turtle import iri, parseTurtle, serializeAll

    cq07 = sources["cq07"]
    first = serializeAll(store, tenantId="default", agentId=cq07["agentId"])
    second = serializeAll(store, tenantId="default", agentId=cq07["agentId"])
    turtleKey = store.resolveSubjectKey(cq07["agentId"], cq07["subjectLabel"])
    actual["CQ-07"] = {
        "triples": sorted([
            [subject, predicate, obj]
            for subject, predicate, obj in parseTurtle(first)
            if subject == iri(turtleKey)
        ]),
        "byteIdentical": first == second,
    }

    # CQ-09：upper-lite 种子父链（actual 读注册表，expected 按设计手写）
    registry = OntologyTermRegistry(store)
    parents = {}
    allSeeded = True
    for termId in context["expected"]["CQ-09"]["parents"]:
        row = registry.term(termId, tenantId="default")
        allSeeded = allSeeded and row is not None
        parents[termId] = str((row or {}).get("parent_term_id") or "")
    actual["CQ-09"] = {"parents": parents, "allSeeded": allSeeded}

    # CQ-11：形状求值器的 findings（允许值闭集命中；越界值出 violation）
    from neurova.knowledge.ontology.shapes import ShapeRegistry

    cq11 = sources["cq11"]
    subjectKey = store.resolveSubjectKey(cq11["agentId"], cq11["subjectLabel"])
    shapes = ShapeRegistry(store)
    findingCounts = {}
    for value in ("High", RISK_REJECTED):
        content = "%s %s %s" % (cq11["subjectLabel"], cq11["predicate"], value)
        findings = shapes.evaluateForRequest(
            AdmissionRequest(
                agentId=cq11["agentId"],
                subjectLabel=cq11["subjectLabel"],
                predicateTermId=cq11["predicate"],
                objectTerm=value,
                content=content,
                assertions=[{
                    "actorType": "pipeline",
                    "actorId": "simulated-sources",
                    "mediumRef": "sim:domain",
                    "statementText": content,
                }],
            ),
            subjectKey, registry,
        )
        findingCounts[value] = len(findings)
    currentClause, currentParams = KnowledgeFactStore.currentFactWhere("f")
    allowed = store.queryReadOnly(
        "SELECT f.fact_id FROM knowledge_facts f"
        " WHERE f.agent_id = ? AND f.predicate_term_id = ?"
        " AND f.object_term = ? AND " + currentClause
        + " AND f.record_kind = 'triple'",
        (cq11["agentId"], cq11["predicate"], "High", *currentParams),
    )
    actual["CQ-11"] = {"findingCounts": findingCounts,
                       "allowedAdmitted": bool(allowed)}

    # CQ-16：因果链上溯/下探（同时携带 link_kind 与方向）
    from neurova.knowledge.ontology.decision_ledger import DecisionLedger

    ledger = DecisionLedger(store)
    chain = sources["decisions"]["chain"]
    actual["CQ-16"] = {
        "up": [[row["decision_id"], row["link_kind"], row["side"]]
               for row in ledger.traceDecisionChain(
                   chain[2], direction="up", tenantId="default")],
        "down": [[row["decision_id"], row["link_kind"], row["side"]]
                 for row in ledger.traceDecisionChain(
                     chain[0], direction="down", tenantId="default")],
    }

    # CQ-17：判例检索（词法计分；fixture 词元唯一，命中集可全等）
    cq17 = sources["decisions"]
    actual["CQ-17"] = [
        row["decision_id"]
        for row in ledger.findPrecedents(
            cq17["precedentQuery"], limit=5, tenantId="default")
    ]

    # CQ-18：声明式切块（sentence kind）
    from neurova.knowledge.chunk_dispatch import dispatchChunk

    actual["CQ-18"] = dispatchChunk(
        store, CHUNK_TEXT, strategy={"kind": "sentence"})

    # CQ-19：标签传播社区分区（独立 agent 圈域）
    from neurova.knowledge.community_graph import CommunityGraphBuilder

    communities = CommunityGraphBuilder(
        store, agentId=sources["cq19"]["agentId"], tenantId="default"
    ).detect()
    actual["CQ-19"] = sorted([
        sorted(str(label) for label in community["member_labels"])
        for community in communities
    ])

    # CQ-20：blocking 候选对（⊆ 全对扫且跨类型对不进候选）
    from neurova.knowledge.resolution import (
        candidatePairsBlocking,
        candidatePairsFullScan,
    )

    nodes = sources["cq20"]["nodes"]
    blocked = candidatePairsBlocking(nodes)
    blockedSets = {frozenset(pair) for pair in blocked}
    fullSets = {frozenset(pair) for pair in candidatePairsFullScan(nodes)}
    actual["CQ-20"] = {
        "pairs": sorted([sorted(pair) for pair in blockedSets]),
        "subsetOfFullScan": blockedSets <= fullSets,
    }

    # CQ-21：semi-naive 增量求值到不动点；结论与独立手算闭包全等
    engine = context["engine"]
    engine.fireAll(agentId=sources["cq21"]["agentId"], tenantId="default")
    currentClause, currentParams = KnowledgeFactStore.currentFactWhere("f")
    reachable = store.queryReadOnly(
        "SELECT s.canonical_label AS subject, f.object_term AS object"
        " FROM knowledge_facts f JOIN knowledge_subjects s"
        " ON s.subject_key = f.subject_key"
        " WHERE f.agent_id = ? AND f.predicate_term_id = 'reachable'"
        " AND " + currentClause + " AND f.record_kind = 'triple'",
        (sources["cq21"]["agentId"], *currentParams),
    )
    actual["CQ-21"] = sorted([
        [str(row["subject"]), str(row["object"])] for row in reachable
    ])

    # CQ-22：SPARQL 只读投影 + 溯因解释（rdflib 为生产可选依赖，本环境已装）
    from neurova.knowledge.ontology.abduction import explainGoal
    from neurova.knowledge.ontology.sparql_query import runSparqlQuery

    cq22 = sources["cq22"]
    query = "SELECT ?o WHERE { ?s kbg:linked ?o }"
    result = runSparqlQuery(
        store, query, agentId=cq22["agentId"], tenantId="default")
    explanation = explainGoal(
        store, cq22["subject"], cq22["predicate"], cq22["object"],
        agentId=cq22["agentId"], tenantId="default")
    actual["CQ-22"] = {
        "sparql": [str(row["o"]) for row in result["rows"]],
        "abductionSatisfied": bool(explanation["satisfied"]),
    }

    # CQ-23：摄取管道落库读数（admitted 由真实 ingestBatch 返回）
    cq23 = sources["cq23"]
    currentClause, currentParams = KnowledgeFactStore.currentFactWhere("f")
    ingested = store.queryReadOnly(
        "SELECT s.canonical_label AS subject, f.predicate_term_id AS predicate,"
        " f.object_term AS object FROM knowledge_facts f"
        " JOIN knowledge_subjects s ON s.subject_key = f.subject_key"
        " WHERE f.agent_id = ? AND f.predicate_term_id = 'has_status'"
        " AND " + currentClause + " AND f.record_kind = 'triple'",
        (cq23["agentId"], *currentParams),
    )
    actual["CQ-23"] = {
        "admitted": cq23["admitted"],
        "facts": sorted([
            [str(row["subject"]), str(row["predicate"]), str(row["object"])]
            for row in ingested
        ]),
    }

    # CQ-24：多格式导出（CSV 边段 + 四格式两次导出逐字节一致）
    from neurova.knowledge.ontology.export.graph_exchange import (
        exportCsv,
        exportCypher,
        exportGexf,
        exportGraphML,
    )

    csvFirst = exportCsv(store, tenantId="default", agentId=cq23["agentId"])
    csvSecond = exportCsv(store, tenantId="default", agentId=cq23["agentId"])
    deterministic = csvFirst == csvSecond
    for exportFunc in (exportGraphML, exportGexf, exportCypher):
        deterministic = deterministic and exportFunc(
            store, tenantId="default", agentId=cq23["agentId"]
        ) == exportFunc(store, tenantId="default", agentId=cq23["agentId"])
    edgeRows: List[List[str]] = []
    inEdges = False
    for line in csvFirst.splitlines():
        if line.strip() == "=== edges ===":
            inEdges = True
            continue
        if inEdges and line.strip() and not line.startswith("source,"):
            edgeRows.append(line.split(","))
    actual["CQ-24"] = {
        "edges": sorted(edgeRows),
        "deterministic": deterministic,
    }

    # CQ-25：跨账聚合（actor 过滤后决策账事件；两个记账主体语义如实标注）
    from neurova.knowledge.ontology.accountability import accountabilityQuery

    accountability = accountabilityQuery(
        store, actor=sources["decisions"]["actor"], tenantId="default")
    decisionEvents = [event for event in accountability["events"]
                      if event.get("ledger") == "decision_ledger"]
    actual["CQ-25"] = {
        "decisionEvents": len(decisionEvents),
        "action": str(decisionEvents[0]["action"]) if decisionEvents else "",
    }

    return actual


def evaluateSimulatedAllCqs(store: Any, context: Dict[str, Any]) -> Dict[str, Any]:
    """25 个 CQ 全量对拍：基线 12 条（基域）+ 本模块 13 条，全部 `simulated`。"""
    baseReport = evaluateSimulatedDomain(store, context)
    expected = context["expected"]
    actual = _evaluateExtraCqs(store, context)

    cases: List[Dict[str, Any]] = [
        dict(case, simulated=True) for case in baseReport["cases"]
    ]
    for cqId in EXTRA_CQ_IDS:
        cases.append({
            "cqId": cqId,
            "expected": expected[cqId],
            "actual": actual[cqId],
            "exact": actual[cqId] == expected[cqId],
            "simulated": True,
            "truthKind": TRUTH_KIND_BY_CQ[cqId],
        })
    cases.sort(key=lambda case: case["cqId"])
    for case in cases:
        case.setdefault("truthKind", TRUTH_KIND_BY_CQ[case["cqId"]])
    passed = sum(1 for case in cases if case["exact"])
    return {
        "source": SIMULATED_SOURCE_ALL,
        "baseSource": SIMULATED_SOURCE,
        "simulated": True,
        "caseCount": len(cases),
        "passed": passed,
        "accuracy": round(passed / len(cases), 4) if cases else None,
        "cases": cases,
        # 基线域的独立 oracle 读数原样透传（CQ-01/02/03/05/10）
        "auto": baseReport["auto"],
    }


#: 仍需真实域数据、当前只用虚拟 fixture 判据的 CQ（CQ-15/19 已升生产 oracle）。
VIRTUAL_ONLY_CQ_IDS = (
    "CQ-04", "CQ-11", "CQ-12", "CQ-14", "CQ-18", "CQ-21", "CQ-23",
)


def virtualMissingDomainReport(store: Any, context: Dict[str, Any]) -> Dict[str, Any]:
    """虚拟补齐缺失域数据的读面：只跑 fixture-only 的 CQ，`simulated=true`。

    生产矩阵不得消费本报告；它只证明这些 CQ 的模拟数据与判据完备。
    """
    report = evaluateSimulatedAllCqs(store, context)
    cases = [case for case in report["cases"]
             if case["cqId"] in VIRTUAL_ONLY_CQ_IDS]
    passed = sum(1 for case in cases if case.get("exact"))
    return {
        "simulated": True,
        "source": "virtual-fixture-only-v1",
        "caseCount": len(cases),
        "passed": passed,
        "accuracy": round(passed / len(cases), 4) if cases else None,
        "cases": cases,
    }


def simulatedCqMatrixRows(store: Any, context: Dict[str, Any]) -> Dict[str, Any]:
    """25 行 CQ 名册 + 模拟 accuracy（`simulated=true`，不写生产矩阵）。

    与 `simulatedProductionRows` 的区别：后者只把生产 oracle 可算的 5 行
    转 measured；本函数用 25-CQ 模拟域把其余 20 行也标成模拟 measured，
    供能力矩阵/前端在“模拟生产域”口径下查看，绝不回写生产库。

    与 `evaluateSimulatedAllCqs` 同一 store 上只跑一次（内部即调用它；
    重复运行会二次执行动作写入门，改变 CQ-15 观测状态）。
    """
    from neurova.knowledge.ontology.cq_matrix import cqTraceRows

    report = evaluateSimulatedAllCqs(store, context)
    cases = {case["cqId"]: case for case in report["cases"]}
    rows = cqTraceRows()
    for row in rows:
        case = cases.get(str(row.get("cqId") or ""))
        if case is None:
            continue
        row["accuracy"] = 1.0 if case["exact"] else 0.0
        row["accuracyState"] = "measured"
        row["accuracyBasis"] = "simulated:%s" % case.get("truthKind", "")
        row["simulated"] = True
        row["truthKind"] = case.get("truthKind", "")
    return {
        "simulated": True,
        "source": SIMULATED_SOURCE_ALL,
        "caseCount": report["caseCount"],
        "passed": report["passed"],
        "rows": rows,
    }


__all__ = [
    "EXTRA_CQ_IDS",
    "SIMULATED_SOURCE_ALL",
    "TRUTH_KIND_BY_CQ",
    "buildSimulatedAllCqs",
    "evaluateSimulatedAllCqs",
    "simulatedCqMatrixRows",
    "VIRTUAL_ONLY_CQ_IDS",
    "virtualMissingDomainReport",
]
