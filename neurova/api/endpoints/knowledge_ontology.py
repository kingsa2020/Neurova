"""本体类型系统读写面（S1 读 / S2 写）：图谱工作台调色板与编辑器的数据源。

这里不留第二份类型清单。术语的形状、父子、定义域/值域、基数、不相交与必填属性
全部由 `OntologyTermRegistry` 那一张表回答，规则由 `ForwardChainingEngine` 回答，
schema 版本由 `db_migration` 的版本域回答——前端拿到的是同一份事实源的一个视图。

值域有两种粒度并存：`range_terms` 逐个点名，`range_kinds` 按类别声明（`is_a` 就只说
"客体是 concept 这一类"）。读面把两者都如实带出，并额外给出**展开后**的
`range_terms_effective`——展开在读取时算，所以新登记一种概念不需要动 `is_a` 一行。

S2 开写面：术语/规则 CRUD、删除前影响面、变更留痕。判据全部在上游：
非法结构由注册表/规则引擎在写入处拒（端点只转 400），删除被引用术语在端点按
两处权威读数（registry.impactOf + engine.ruleReferences）裁 409，不许静默制造
悬空引用；每次写变更落 activity（操作人、动作、目标、依据），依据取调用方声明的
`basis`，不替调用方编一个。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, Path
from pydantic import BaseModel, Field

from neurova.api.auth import get_current_user_or_service
from neurova.api.deps import require_admin
from neurova.core.logger import get_logger
from neurova.core.tenant_scope import tenant_sql_where

logger = get_logger(__name__)
router = APIRouter()
from neurova.api.endpoints.knowledge_ontology_iri import router as _iriRouter
router.include_router(_iriRouter)

from neurova.api.endpoints.knowledge_ontology_common import (
    _landActivity,
    _ontologyParts,
    _requireAdmin,
    _tenantOf,
)
from neurova.api.endpoints.knowledge_ontology_knowledge_pack import (
    _requireKnowledgePack,  # 再导出：历史测试仍从主模块导入这枚门函数
    export_knowledge_pack,
    import_knowledge_pack,
    router as _knowledgePackRouter,
    validate_knowledge_pack,
    verify_knowledge_pack,
)

#: 再导出契约（T6 第三刀）：历史测试按原路径取端点函数/门函数；
#: pyflakes 视 __all__ 成员为已用，不另造第二份定义。
__all__ = [
    "OntologyValidateRequest",
    "_requireKnowledgePack",
    "export_knowledge_pack",
    "import_knowledge_pack",
    "validate_knowledge_pack",
    "validateOntologyCandidates",
    "verify_knowledge_pack",
]

router.include_router(_knowledgePackRouter)
from neurova.api.endpoints.knowledge_ontology_graph_io import router as _graphIoRouter
router.include_router(_graphIoRouter)
from neurova.api.endpoints.knowledge_ontology_pipeline import (
    OntologyValidateRequest,  # 再导出：历史测试从主模块取校验请求模型
    router as _pipelineRouter,
    validateOntologyCandidates,  # 再导出：历史测试从主模块取校验端点
)
router.include_router(_pipelineRouter)
from neurova.api.endpoints.knowledge_ontology_reasoning import router as _reasoningRouter
router.include_router(_reasoningRouter)
from neurova.api.endpoints.knowledge_ontology_registry import router as _registryRouter
router.include_router(_registryRouter)
from neurova.api.endpoints.knowledge_ontology_write import router as _writeRouter
router.include_router(_writeRouter)


def _schemaVersion() -> int:
    """schema 版本的唯一出处是版本域注册表，不在这里写死数字。"""
    from neurova.core.db_migration import latest_version
    from neurova.knowledge.foundation.narratives import NARRATIVE_DOMAIN

    return latest_version(NARRATIVE_DOMAIN)


def ontologySchemaData(tenantId: str = "default") -> Dict[str, Any]:
    """本体类型系统的读面数据（schema 端点与图谱 studio 共用的单一出处）。

    自 v25 起本体按租户分区：读面只报本租户的类型表；`tenant_scoped` 如实翻真。
    """
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.rule_engine import ForwardChainingEngine
    from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

    store = get_knowledge_fact_store()
    tenant = str(tenantId or "default")
    registry = OntologyTermRegistry(store)
    engine = ForwardChainingEngine(store)
    return {
        "terms": [
            {**t, "range_terms_effective": registry.rangeOf(t["term_id"], tenantId=tenant)}
            for t in registry.terms(tenantId=tenant)
        ],
        "rules": engine.rules(tenantId=tenant),
        "schema_version": _schemaVersion(),
        "tenant_scoped": True,
    }


def _termsView(registry: Any) -> List[Dict[str, Any]]:
    terms: List[Dict[str, Any]] = []
    for term in registry.terms():
        row = dict(term)
        # 声明形状留在 row 里不动；展开另起一个键，两者并存才说得清"值域从哪来"。
        row["range_terms_effective"] = registry.rangeOf(row["term_id"])
        terms.append(row)
    return terms


@router.get("/ontology/events")
async def list_ontology_events(
    entry_id: str = Query(..., min_length=1),
    agent_id: str = Query("default"),
    current_user: Dict = Depends(get_current_user_or_service),
):
    """AH-6 E2b：按 entry 的事件最小读面（租户取登录态，调用方不能自报租户）。"""
    from neurova.knowledge.foundation.event_abox import eventsForEntry

    if not str(entry_id or "").strip():
        raise HTTPException(status_code=400, detail="entry_id 不能为空")
    store, _registry, _engine = _ontologyParts()
    try:
        items = eventsForEntry(store, agent_id, _tenantOf(current_user), entry_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"code": 0, "message": "success", "data": {"items": items}}


@router.get("/ontology/terms")
async def list_ontology_terms(
    limit: int = Query(100, ge=1, le=500),
    cursor: str = Query(""),
    fields: str = Query(""),
    current_user: Dict = Depends(get_current_user_or_service),
):
    """术语列表（B12 L6）：cursor 键集分页 + fields 投影（缺省全字段兼容旧读数）。"""
    store, registry, _engine = _ontologyParts()
    tenant = _tenantOf(current_user)
    terms = sorted(registry.terms(tenantId=tenant), key=lambda t: t["term_id"])
    if cursor:
        terms = [t for t in terms if t["term_id"] > cursor]
    page = terms[:limit]
    nextCursor = page[-1]["term_id"] if len(terms) > limit else ""
    fieldsSet = {f.strip() for f in fields.split(",") if f.strip()} if fields else None
    if fieldsSet:
        page = [{k: v for k, v in t.items() if k in fieldsSet} for t in page]
    return {"code": 0, "message": "success",
            "data": {"items": page, "total": len(terms), "next_cursor": nextCursor}}


@router.get("/ontology/schema")
async def get_ontology_schema(
    request: Request,
    current_user: Dict = Depends(get_current_user_or_service),
):
    """读取本体类型系统（术语 + 规则 + 版本）。只读；无写入口。"""

    # 与生产装配同款：类型判据的权威是注册表，拿不到就没有"这个类型合法吗"可答。
    return {
        "code": 0,
        "message": "success",
        "data": ontologySchemaData(_tenantOf(current_user)),
    }


@router.get("/ontology/quality")
async def getOntologyQualityReport(
    current_user: Dict = Depends(get_current_user_or_service),
):
    """本体质量报告（B13 L9，只读）：OOPS! 结构子集＋可计算指标。

    事实源是 `ontology/quality.py::ontologyQualityReport` 那一份计算，端点不自己
    数第二本账（教义第 6 条）。报告只覆盖**可计算**的形状缺陷（缺 label、孤儿类、
    逆关系单边、label 重复）；完整 OOPS!/OntoClean/OQuaRE 认证不在本仓承诺面
    （升级计划 §6 不纳入项），检索侧 NDCG/A-B 走 `/evaluation/*` 与 `/audit/*`。
    """
    from neurova.knowledge.ontology.quality import ontologyQualityReport

    store, _registry, _engine = _ontologyParts()
    return {"code": 0, "message": "success",
            "data": ontologyQualityReport(store, tenantId=_tenantOf(current_user))}


@router.get("/ontology/export.ttl")
async def export_ontology_turtle(
    request: Request,
    current_user: Dict = Depends(get_current_user_or_service),
    agent_id: Optional[str] = Query(
        default=None, description="只导该 agent 的事实段；缺省导本租户全部"),
):
    """全库 Turtle 导出（升级计划 B5，A4 标准栈互通面）：只读、按租户分区、治理面。

    导出的是 `ontology/turtle.py::serializeAll` 那一份文本，端点不自己拼第三份
    序列化（教义第 6 条）。**语法子集边界**（对外承诺面，与 docs/02-api 同条）：

    - 文档头固定 `@prefix kbg: <https://neurova.local/knowledge/>`；
    - 主语＝`kbg:<subject_key>`（IRI 安全的 ASCII 唯一键，不用中文标签，
      否则不同主体在 `iri()` 收字形时互相吞并）；
    - 谓词＝`kbg:<数据里的术语名>`，客体一律字符串字面量（**不出 IRI 客体、
      不出集合/匿名节点、不出 xsd 数据类型标记、不出 owl/rdf 模式词汇**）；
    - 事实段只收 `status='active' AND record_kind='triple'`：撤回态与叙述行不进导出；
    - 排序只来自固定 ORDER BY，时间戳与写入次序不进文本 ⇒ 同一库内容两次导出逐字节一致。

    互操作对拍（rdflib round-trip）是**可选测试**，产品侧零第三方依赖不变。
    """
    _requireAdmin(current_user)
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.turtle import serializeAll

    text = serializeAll(get_knowledge_fact_store(), tenantId=_tenantOf(current_user),
                        agentId=agent_id)
    # C1 字节级往返：响应头引用最近一次 RDF/XML 导入工件（单源＝ontology_artifacts，
    # 先按导出 agent 收窄，缺省回落本租户最近一次）
    from neurova.knowledge.foundation import get_knowledge_fact_store as _gkfs
    from neurova.knowledge.ontology.artifact_store import latestArtifact as _latestArtifact

    _store = _gkfs()
    _tenant = _tenantOf(current_user)
    latest = (_latestArtifact(_store, "rdf_import", tenantId=_tenant, agentId=agent_id or "")
              if agent_id else None) or _latestArtifact(_store, "rdf_import", tenantId=_tenant)
    headers = {}
    if latest is not None:
        headers["X-Original-Import-Sha256"] = latest["sha256"]
    return Response(content=text, media_type="text/turtle; charset=utf-8",
                    headers=headers)


@router.get("/ontology/export.jsonld")
async def export_ontology_jsonld(
    request: Request,
    current_user: Dict = Depends(get_current_user_or_service),
    agent_id: Optional[str] = Query(default=None),
):
    """JSON-LD 导出（B12 L7）：@context + @graph，逐字节确定。"""
    _requireAdmin(current_user)
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.export.jsonld import exportJsonLd

    text = exportJsonLd(get_knowledge_fact_store(), tenantId=_tenantOf(current_user),
                        agentId=agent_id or "")
    return Response(content=text, media_type="application/ld+json; charset=utf-8")


@router.get("/ontology/export.owl")
async def export_ontology_owl(
    request: Request,
    current_user: Dict = Depends(get_current_user_or_service),
    version: str = Query(default=""),
):
    """OWL 2 RL 可规则化公理导出（B12 L7）：互操作声明，不是运行时承诺。"""
    _requireAdmin(current_user)
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.export.owl import exportOwlAxioms

    text = exportOwlAxioms(get_knowledge_fact_store(), tenantId=_tenantOf(current_user),
                           version=version)
    return Response(content=text, media_type="text/turtle; charset=utf-8")


@router.get("/ontology/export.shacl")
async def export_ontology_shacl(
    request: Request,
    current_user: Dict = Depends(get_current_user_or_service),
):
    """SHACL shapes 导出（B12 L7）：形状注册表镜像。"""
    _requireAdmin(current_user)
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.export.shacl import exportShaclShapes

    text = exportShaclShapes(get_knowledge_fact_store(), tenantId=_tenantOf(current_user))
    return Response(content=text, media_type="text/turtle; charset=utf-8")


@router.get("/ontology/export.prov")
async def export_ontology_prov(
    request: Request,
    current_user: Dict = Depends(get_current_user_or_service),
):
    """PROV-O 导出（B12 L7）：assertions/activities/derivations。"""
    _requireAdmin(current_user)
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.export.prov import exportProv

    text = exportProv(get_knowledge_fact_store(), tenantId=_tenantOf(current_user))
    return Response(content=text, media_type="text/turtle; charset=utf-8")


# ── 形状注册表（B10 L4）──────────────────────────────────────

class ShapeWriteRequest(BaseModel):
    shape_id: str = ""
    target_kind: str
    target_term_id: str = ""
    path: Dict[str, Any] = Field(default_factory=dict)
    constraint_kind: str
    constraint: Dict[str, Any] = Field(default_factory=dict)
    severity: str = "violation"
    message: str = ""
    enabled: bool = True
    version: str = "v1"


def _shapeRegistry(store: Any):
    from neurova.knowledge.ontology.shapes import ShapeRegistry

    return ShapeRegistry(store)



@router.get("/ontology/blocking-stats")
async def get_blocking_stats(
    agent_id: str = Query(default="default", description="图谱所属 agent"),
    node_limit: int = Query(default=500, ge=1, le=2000, alias="nodeLimit"),
    current_user: Dict = Depends(get_current_user_or_service),
):
    """U3 消解队列 blocking 读数（登录可读）：候选对数/全对数对比。

    节点源与消解队列同源（KnowledgeGraphManager per-agent，教义第 6 条），
    不另造第二份节点读取。
    """
    from neurova.api.endpoints.knowledge_graph_api import _get_kg_manager
    from neurova.knowledge.resolution import candidatePairsBlocking, candidatePairsFullScan

    manager = _get_kg_manager(str(agent_id or "default"), _tenantOf(current_user))
    nodes = (manager.nodesSnapshot(limit=max(1, min(int(node_limit), 2000)))
             if manager is not None else [])
    full = candidatePairsFullScan(nodes)
    blocked = candidatePairsBlocking(nodes)
    return {"code": 0, "data": {"full_scan": len(full), "blocking": len(blocked),
                                "reduction_pct": round((1 - len(blocked) / max(len(full), 1)) * 100)},
            "request_id": ""}


@router.get("/ontology/conflict-policy/{term_id}")
async def get_conflict_policy(
    term_id: str = Path(...),
    current_user: Dict = Depends(get_current_user_or_service),
):
    """U3 冲突队列 conflict_policy 声明读数（登录可读）。"""
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

    store = get_knowledge_fact_store()
    term = OntologyTermRegistry(store).term(term_id, tenantId=_tenantOf(current_user))
    if term is None:
        raise HTTPException(status_code=404, detail=f"术语未登记: {term_id}")
    return {"code": 0, "data": {"term_id": term_id,
                                "conflict_policy": term.get("conflict_policy") or "default"},
            "request_id": ""}


@router.get("/ontology/accountability")
async def query_ontology_accountability(
    subject: Optional[str] = Query(default=None),
    actor: Optional[str] = Query(default=None),
    start: Optional[str] = Query(default=None),
    end: Optional[str] = Query(default=None),
    current_user: Dict = Depends(require_admin()),
):
    """W12：跨五账聚合追责查询（仅管理员，只读）——两个记账主体如实标注。"""
    from neurova.knowledge.ontology.accountability import accountabilityQuery

    store, _registry, _engine = _ontologyParts()
    result = accountabilityQuery(store, subject=subject, actor=actor,
                                 timeWindowStart=start, timeWindowEnd=end,
                                 tenantId=_tenantOf(current_user))
    return {"code": 0, "data": result, "request_id": ""}


@router.post("/ontology/decisions")
async def create_ontology_decision(
    body: Dict[str, Any],
    current_user: Dict = Depends(get_current_user_or_service),
):
    """W7：决策登记（登录可写，身份按请求边界 sender）。"""
    from neurova.knowledge.ontology.decision_ledger import DecisionLedger

    store, _registry, _engine = _ontologyParts()
    try:
        row = DecisionLedger(store).recordDecision(
            tenantId=_tenantOf(current_user),
            category=str(body.get("category") or ""),
            scenario=str(body.get("scenario") or ""),
            reasoning=str(body.get("reasoning") or ""),
            outcome=str(body.get("outcome") or ""),
            confidence=float(body.get("confidence", 0.5)),
            decisionMaker=str(current_user.get("username") or ""),
            ownerId=str(body.get("owner_id") or current_user.get("user_id") or ""),
            metadata=body.get("metadata") or {})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"code": 0, "data": row, "request_id": ""}


@router.get("/ontology/decisions")
async def list_ontology_decisions(
    limit: int = Query(default=50, le=200),
    current_user: Dict = Depends(get_current_user_or_service),
):
    """W7：决策清单（登录可读，租户隔离）。"""
    from neurova.knowledge.ontology.decision_ledger import DecisionLedger

    store, _registry, _engine = _ontologyParts()
    rows = DecisionLedger(store).list(tenantId=_tenantOf(current_user), limit=limit)
    return {"code": 0, "data": rows, "request_id": ""}


@router.post("/ontology/decisions/{decision_id}/links")
async def link_ontology_decisions(
    decision_id: str = Path(...),
    body: Dict[str, Any] = None,
    current_user: Dict = Depends(get_current_user_or_service),
):
    """W7：决策链接（caused/influenced/precedent 闭集；无环硬校验）。"""
    from neurova.knowledge.ontology.decision_ledger import DecisionLedger

    store, _registry, _engine = _ontologyParts()
    payload = body or {}
    try:
        row = DecisionLedger(store).linkDecisions(
            decision_id, str(payload.get("target_decision_id") or ""),
            str(payload.get("link_kind") or ""),
            tenantId=_tenantOf(current_user),
            createdBy=str(current_user.get("username") or ""))
    except (ValueError, LookupError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"code": 0, "data": row, "request_id": ""}


@router.get("/ontology/decisions/{decision_id}/trace")
async def trace_ontology_decision(
    decision_id: str = Path(...),
    direction: str = Query(default="both"),
    current_user: Dict = Depends(get_current_user_or_service),
):
    """W7：因果链读数（影响图＝下游闭包，不建独立引擎）。"""
    from neurova.knowledge.ontology.decision_ledger import DecisionLedger

    store, _registry, _engine = _ontologyParts()
    chain = DecisionLedger(store).traceDecisionChain(
        decision_id, direction=direction, tenantId=_tenantOf(current_user))
    return {"code": 0, "data": {"decision_id": decision_id,
                                "direction": direction, "chain": chain},
            "request_id": ""}


@router.get("/ontology/decisions/precedents")
async def search_decision_precedents(
    q: str = Query(default=""),
    limit: int = Query(default=5, le=50),
    current_user: Dict = Depends(get_current_user_or_service),
):
    """W7：判例检索（词法混合计分——嵌入接入前承载，偏差登记台账）。"""
    from neurova.knowledge.ontology.decision_ledger import DecisionLedger

    store, _registry, _engine = _ontologyParts()
    hits = DecisionLedger(store).findPrecedents(
        q, limit=limit, tenantId=_tenantOf(current_user))
    return {"code": 0, "data": hits, "request_id": ""}


@router.post("/ontology/simulations")
async def run_ontology_simulation(
    body: Dict[str, Any],
    admin: Dict = Depends(require_admin()),
):
    """W5：运行推演（仅管理员）——生产零写（台账追加除外），diff 报告回执。"""
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.simulation import ScopeTooLargeError, runSimulation

    store = get_knowledge_fact_store()
    tenant = _tenantOf(admin)
    scope = dict(body.get("scope") or {})
    scope.setdefault("tenantId", tenant)
    scope.setdefault("agentId", str(body.get("agent_id") or "default"))
    try:
        report = runSimulation(store, scope=scope,
                               hypotheses=body.get("hypotheses") or {})
    except ScopeTooLargeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"code": 0, "data": report, "request_id": ""}


@router.get("/ontology/chunk-strategies")
async def list_chunk_strategies(
    current_user: Dict = Depends(get_current_user_or_service),
):
    """W8：切块策略清单（登录可读，preview 选择器的服务端名册）。"""
    from neurova.knowledge.chunk_dispatch import ChunkStrategyRegistry

    store, _registry, _engine = _ontologyParts()
    rows = ChunkStrategyRegistry(store).list(tenantId=_tenantOf(current_user))
    return {"code": 0, "data": rows, "request_id": ""}


@router.post("/ontology/chunk-strategies")
async def create_chunk_strategy(
    body: Dict[str, Any],
    admin: Dict = Depends(require_admin()),
):
    """W8：登记切块策略（仅管理员，十三 kind 闭集；非法参数 400）。"""
    from neurova.knowledge.chunk_dispatch import ChunkStrategyRegistry

    store, _registry, _engine = _ontologyParts()
    try:
        row = ChunkStrategyRegistry(store).register(
            strategyId=str(body.get("strategy_id") or ""),
            tenantId=_tenantOf(admin), kind=str(body.get("kind") or ""),
            params=body.get("params") or {},
            enabled=bool(body.get("enabled", True)))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"code": 0, "data": row, "request_id": ""}


@router.delete("/ontology/chunk-strategies/{strategy_id}")
async def delete_chunk_strategy(
    strategy_id: str = Path(...),
    admin: Dict = Depends(require_admin()),
):
    """W8：删切块策略（仅管理员）。"""
    from neurova.knowledge.chunk_dispatch import ChunkStrategyRegistry

    store, _registry, _engine = _ontologyParts()
    if not ChunkStrategyRegistry(store).delete(strategy_id, tenantId=_tenantOf(admin)):
        raise HTTPException(status_code=404, detail=f"策略未登记: {strategy_id}")
    return {"code": 0, "data": {"strategy_id": strategy_id}, "request_id": ""}


@router.get("/ontology/simulations")
async def list_ontology_simulations(
    limit: int = Query(default=50, le=200),
    current_user: Dict = Depends(require_admin()),
):
    """W5：推演台账（仅管理员，只读）——scope/假设/diff 摘要读数。"""
    from neurova.knowledge.foundation import get_knowledge_fact_store

    store = get_knowledge_fact_store()
    tenant = _tenantOf(current_user)
    # 租户过滤单源（S5 批一）：tenant 由 _tenantOf resolve 恒非空，参数序不变
    tenantClause, tenantParams = tenant_sql_where(tenant)
    rows = store.queryReadOnly(
        "SELECT simulation_id, agent_id, scope_json, hypothesis_json,"
        " diff_summary_json, created_at FROM ontology_simulations"
        " WHERE %s ORDER BY created_at DESC LIMIT ?" % tenantClause,
        [*tenantParams, int(limit)])
    import json as _json

    items = []
    for row in rows:
        items.append({
            "simulation_id": str(row["simulation_id"]),
            "agent_id": str(row["agent_id"]),
            "scope": _json.loads(row["scope_json"] or "{}"),
            "hypotheses": _json.loads(row["hypothesis_json"] or "[]"),
            "diff_summary": _json.loads(row["diff_summary_json"] or "{}"),
            "created_at": str(row["created_at"]),
        })
    return {"code": 0, "data": items, "request_id": ""}


@router.delete("/ontology/state-machines/{term_id}")
async def delete_state_machine(
    term_id: str = Path(...),
    admin: Dict = Depends(require_admin()),
):
    """W3：删状态机（仅管理员）；存量 has_state 事实不动（迁移约束随机器退场）。"""
    from neurova.knowledge.ontology.state_machine_registry import StateMachineRegistry

    store, _registry, _engine = _ontologyParts()
    tenant = _tenantOf(admin)
    if not StateMachineRegistry(store).delete(term_id, tenantId=tenant):
        raise HTTPException(status_code=404, detail=f"状态机未登记: {term_id}")
    return {"code": 0, "data": {"term_id": term_id}, "request_id": ""}


@router.get("/ontology/namespaces")
async def list_ontology_namespaces(
    current_user: Dict = Depends(get_current_user_or_service),
):
    """G4：可用 IRI 命名空间注册表（前缀 → 基座）——术语表单下拉与领域包导入的
    选项源；空 namespace 语义（缺省 kbg:）由前端固定项表达，不进注册表。"""
    from neurova.knowledge.ontology.term_registry import NAMESPACE_REGISTRY

    return {"code": 0, "data": dict(NAMESPACE_REGISTRY), "request_id": ""}


@router.get("/ontology/shapes")
async def list_ontology_shapes(
    request: Request,
    current_user: Dict = Depends(get_current_user_or_service),
    enabled_only: bool = Query(default=False),
):
    """形状列表（B10 L4）：只读，按租户分区。"""
    store, _, _ = _ontologyParts()
    shapes = _shapeRegistry(store).list(
        tenantId=_tenantOf(current_user), enabledOnly=bool(enabled_only))
    return {"code": 0, "message": "success",
            "data": {"items": shapes, "total": len(shapes)}}


@router.post("/ontology/shapes")
async def create_ontology_shape(
    body: ShapeWriteRequest, request: Request,
    current_user: Dict = Depends(get_current_user_or_service),
):
    """登记形状（B10 L4）：与内置 6 项校验撞车即拒；写前/dry-run 同求值器。"""
    _requireAdmin(current_user)
    store, _, _ = _ontologyParts()
    shapeId = str(body.shape_id or "").strip()
    if not shapeId:
        raise HTTPException(status_code=400, detail="shape_id 不能为空")
    try:
        shape = _shapeRegistry(store).register(
            _tenantOf(current_user), shapeId, body.target_kind, body.constraint_kind,
            body.constraint, pathJson=body.path, targetTermId=body.target_term_id,
            severity=body.severity, message=body.message, enabled=body.enabled,
            version=body.version)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    activityId = _landActivity(store, "ontology_shape_write", current_user, "create",
                               {"shape_id": shapeId}, body.message)
    return {"code": 0, "message": "success",
            "data": {"shape": shape, "activity_id": activityId}}


@router.put("/ontology/shapes/{shape_id}")
async def update_ontology_shape(
    shape_id: str, body: ShapeWriteRequest, request: Request,
    current_user: Dict = Depends(get_current_user_or_service),
):
    """更新形状（B10 L4）：不存在 404；不允许 PUT 静默新建。"""
    _requireAdmin(current_user)
    store, _, _ = _ontologyParts()
    tenant = _tenantOf(current_user)
    registry = _shapeRegistry(store)
    shapeId = str(shape_id or "").strip()
    if not registry.get(shapeId, tenantId=tenant):
        raise HTTPException(status_code=404, detail="形状不存在: %s" % shapeId)
    try:
        shape = registry.register(
            tenant, shapeId, body.target_kind, body.constraint_kind,
            body.constraint, pathJson=body.path, targetTermId=body.target_term_id,
            severity=body.severity, message=body.message, enabled=body.enabled,
            version=body.version)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    activityId = _landActivity(store, "ontology_shape_write", current_user, "update",
                               {"shape_id": shapeId}, body.message)
    return {"code": 0, "message": "success",
            "data": {"shape": shape, "activity_id": activityId}}


@router.delete("/ontology/shapes/{shape_id}")
async def delete_ontology_shape(
    shape_id: str, request: Request,
    current_user: Dict = Depends(get_current_user_or_service),
    basis: str = Query(default=""),
):
    """删除形状（B10 L4）：不存在 404。"""
    _requireAdmin(current_user)
    store, _, _ = _ontologyParts()
    registry = _shapeRegistry(store)
    shapeId = str(shape_id or "").strip()
    if not registry.get(shapeId, tenantId=_tenantOf(current_user)):
        raise HTTPException(status_code=404, detail="形状不存在: %s" % shapeId)
    registry.delete(shapeId, tenantId=_tenantOf(current_user))
    activityId = _landActivity(store, "ontology_shape_write", current_user, "delete",
                               {"shape_id": shapeId}, basis)
    return {"code": 0, "message": "success", "data": {"activity_id": activityId}}


# ── S3 实例编辑写面 ──────────────────────────────────────────


class InstanceWriteRequest(BaseModel):
    agent_id: str
    subject_label: str
    predicate_term_id: str
    object_term: str
    content: str = ""
    entry_id: str = ""
    evidence_text: str = ""
    valid_from: Optional[str] = None
    valid_until: Optional[str] = None
    # W1：工作台建边可带 qualifier（数值键经咽喉写入口归一成 canonical 量值）
    qualifier: Optional[Dict[str, Any]] = None
    basis: str = ""


@router.post("/graph/instances")
async def create_graph_instance(
    body: InstanceWriteRequest, request: Request,
    current_user: Dict = Depends(get_current_user_or_service),
):
    """2D 新建实例关系（S3）：经唯一咽喉落底座事实，返回 fact_id/activity_id。

    工作台不自己写图、更不写 JSON 投影——投影由事实派生，直接改会被 rebuild
    静默覆盖。逐字可核闸照常生效：断言里的精确标识符必须在声明依据里逐字存在。
    """
    _requireAdmin(current_user)
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.foundation.admission import (
        AdmissionError,
        AdmissionRequest,
        productionAdmissionGate,
    )
    from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

    agentId = str(body.agent_id or "").strip()
    subject = str(body.subject_label or "").strip()
    objTerm = str(body.object_term or "").strip()
    predicate = str(body.predicate_term_id or "").strip()
    if not agentId:
        raise HTTPException(status_code=400, detail="agent_id 不能为空")
    if not subject or not objTerm:
        raise HTTPException(status_code=400, detail="主体与客体都不能为空")
    # 底座对管线的未登记谓词"免检"（validation 的 unregistered 不是 violation），
    # 那是抽取宽容；人工治理面没有这个宽容——类型系统外的边进底座就是
    # 读不出来源的无义事实，先登记谓词再建边。
    store = get_knowledge_fact_store()
    instanceTenant = str(current_user.get("tenant_id") or "default")
    if not OntologyTermRegistry(store).term(predicate, tenantId=instanceTenant):
        raise HTTPException(
            status_code=400,
            detail="谓词未登记: %s（先在 /ontology/terms 登记关系类型再建边）" % predicate)
    statement = str(body.content or "").strip() or "%s %s %s" % (subject, predicate, objTerm)
    evidence = str(body.evidence_text or "").strip()
    # 咽喉的逐字核闸"没声明就不查"——那是给管线写入的宽容；2D 人工建边没有
    # 依据就是不可审计的边，写入口必须先拒，不能借咽喉的宽容溜进去。
    if not evidence:
        raise HTTPException(
            status_code=400,
            detail="工作台建边必须声明依据（evidence_text）：无依据的边不可审计")
    entryId = str(body.entry_id or "").strip()

    store = get_knowledge_fact_store()
    gate = productionAdmissionGate(store, toolVersion="ontology-studio")
    assertion = {
        "actorType": "user",
        "actorId": str(current_user.get("user_id") or ""),
        "mediumRef": "entry:%s" % entryId if entryId else "",
        "statementText": statement,
    }
    try:
        receipt = gate.admit(AdmissionRequest(
            agentId=agentId,
            tenantId=instanceTenant,
            subjectLabel=subject,
            predicateTermId=predicate,
            objectTerm=objTerm,
            content=statement,
            # W1：声明数值 schema 的谓词，qualifier 在咽喉写入口单点归一
            qualifier=dict(body.qualifier or {}),
            relationKind="entity",
            assertions=[assertion],
            sourceTurnId="entry:%s" % entryId if entryId else "",
            evidenceText=evidence,
            validFrom=body.valid_from,
            validUntil=body.valid_until,
            activityKind="admit",
            activityBasis=str(body.basis or "") or "2D 工作台实例编辑",
        ))
    except AdmissionError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    # W3：is_a 建边后把主类型挂到主体列——与抽取路径（graph_bridge
    # _assignSubjectType）同一语义；状态机迁移约束按主体类型 term 查找，
    # 工作台建边不挂类型会让约束静默失明（就近裁定，待追认）。
    if predicate == "is_a":
        try:
            OntologyTermRegistry(store).assignSubjectType(
                receipt.subjectKey, objTerm, tenantId=instanceTenant)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    return {
        "code": 0,
        "message": "success",
        "data": {
            "fact_id": receipt.factId,
            "subject_key": receipt.subjectKey,
            "activity_id": receipt.activityId,
            "pending_segments": receipt.pendingSegments,
            "deduped_by_content": receipt.dedupedByContent,
            "segments_applied": receipt.segmentsApplied,
            "audit_ids": list(receipt.auditIds),
            "reason": (
                "deferred" if "state_transition_deferred" in receipt.segmentsApplied
                else receipt.reason
            ),
        },
    }
