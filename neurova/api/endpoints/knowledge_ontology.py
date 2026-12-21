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

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Path
from pydantic import BaseModel, Field

from neurova.api.auth import get_current_user_or_service
from neurova.api.deps import require_admin
from neurova.core.logger import get_logger
from neurova.core.tenant_scope import tenant_sql_where

logger = get_logger(__name__)
router = APIRouter()
from neurova.api.endpoints.knowledge_ontology_iri import router as _iriRouter
router.include_router(_iriRouter)
# UO-8：公开词汇表与契约版本读面（登录可读，字面路径）
from neurova.api.endpoints.knowledge_ontology_contract import router as _contractRouter
router.include_router(_contractRouter)

from neurova.api.endpoints.knowledge_ontology_common import (
    _actorOf,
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
    "StatePlanRejectBody",
    "approve_relation_candidate",
    "create_ontology_function",
    "create_state_machine",
    "export_ontology_turtle",
    "list_relation_candidates",
    "reject_relation_candidate",
    "activate_state_plans",
    "adopt_state_plan",
    "list_state_plans",
    "promote_state_plan",
    "reject_state_plan",
    "_requireKnowledgePack",
    "ontologySchemaData",
    "export_knowledge_pack",
    "import_knowledge_pack",
    "validate_knowledge_pack",
    "validateOntologyCandidates",
    "verify_knowledge_pack",
]

router.include_router(_knowledgePackRouter)
from neurova.api.endpoints.knowledge_ontology_state_plan import (
    StatePlanRejectBody,  # 再导出：AH-13 测试从主模块取
    activate_state_plans,  # 再导出
    adopt_state_plan,
    list_state_plans,  # 再导出
    promote_state_plan,
    reject_state_plan,  # 再导出
    router as _statePlanRouter,
)
router.include_router(_statePlanRouter)
# 历史属性面（cq_matrix 产品探针按主模块路径 hasattr）：随拆分区迁移后在此再导出
from neurova.api.endpoints.knowledge_ontology_read import export_ontology_turtle
from neurova.api.endpoints.knowledge_ontology_registry import (
    create_ontology_function,
    create_state_machine,
)
from neurova.api.endpoints.knowledge_ontology_write import (
    approve_relation_candidate,
    list_relation_candidates,
    reject_relation_candidate,
)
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
from neurova.api.endpoints.knowledge_ontology_read import (
    ontologySchemaData,  # 再导出：knowledge_graph_api 与历史测试从主模块取
    router as _readRouter,
)
router.include_router(_readRouter)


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
    # AJ-3：schema 编辑证据（可选；evidence_mode 默认 shadow 只记账）
    rationale: str = ""
    evidence_refs: List[str] = Field(default_factory=list)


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
    evidence_mode: str = "shadow",
):
    """登记形状（B10 L4）：与内置 6 项校验撞车即拒；写前/dry-run 同求值器。

    AJ-3：body 可带 rationale/evidence_refs；evidence_mode 默认 shadow。
    """
    _requireAdmin(current_user)
    from neurova.knowledge.ontology.schema_evidence import (
        SCHEMA_EVIDENCE_MODES, validateSchemaEditEvidence,
    )

    store, _, _ = _ontologyParts()
    tenant = _tenantOf(current_user)
    registry = _shapeRegistry(store)
    shapeId = str(body.shape_id or "").strip()
    if not shapeId:
        raise HTTPException(status_code=400, detail="shape_id 不能为空")
    mode = str(evidence_mode or "shadow").strip().lower()
    if mode not in SCHEMA_EVIDENCE_MODES:
        raise HTTPException(status_code=400, detail="evidence_mode 非法: %s" % evidence_mode)
    evidenceReport = None
    if mode != "off":
        evidenceReport = validateSchemaEditEvidence(
            store, tenant, [{
                "targetType": "shape", "targetId": shapeId,
                "rationale": body.rationale, "evidenceRefs": body.evidence_refs,
            }], shapes=registry)
        evidenceReport["mode"] = mode
        if mode == "enforce" and evidenceReport["verdict"] == "fail":
            raise HTTPException(status_code=400, detail={
                "message": "evidence fail：形状 %s 证据校验未通过" % shapeId,
                "evidence": evidenceReport})
    try:
        shape = registry.register(
            tenant, shapeId, body.target_kind, body.constraint_kind,
            body.constraint, pathJson=body.path, targetTermId=body.target_term_id,
            severity=body.severity, message=body.message, enabled=body.enabled,
            version=body.version, actorId=_actorOf(current_user),
            reason=str(body.rationale or body.message))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    activityId = _landActivity(store, "ontology_shape_write", current_user, "create",
                               {"shape_id": shapeId}, body.message)
    data = {"shape": shape, "activity_id": activityId}
    if evidenceReport is not None:
        data["evidence"] = evidenceReport
    return {"code": 0, "message": "success", "data": data}


@router.put("/ontology/shapes/{shape_id}")
async def update_ontology_shape(
    shape_id: str, body: ShapeWriteRequest, request: Request,
    current_user: Dict = Depends(get_current_user_or_service),
    evidence_mode: str = "shadow",
):
    """更新形状（B10 L4）：不存在 404；不允许 PUT 静默新建。AJ-3 证据同 create。"""
    _requireAdmin(current_user)
    from neurova.knowledge.ontology.schema_evidence import (
        SCHEMA_EVIDENCE_MODES, validateSchemaEditEvidence,
    )

    store, _, _ = _ontologyParts()
    tenant = _tenantOf(current_user)
    registry = _shapeRegistry(store)
    shapeId = str(shape_id or "").strip()
    if not registry.get(shapeId, tenantId=tenant):
        raise HTTPException(status_code=404, detail="形状不存在: %s" % shapeId)
    mode = str(evidence_mode or "shadow").strip().lower()
    if mode not in SCHEMA_EVIDENCE_MODES:
        raise HTTPException(status_code=400, detail="evidence_mode 非法: %s" % evidence_mode)
    evidenceReport = None
    if mode != "off":
        evidenceReport = validateSchemaEditEvidence(
            store, tenant, [{
                "targetType": "shape", "targetId": shapeId,
                "rationale": body.rationale, "evidenceRefs": body.evidence_refs,
            }], shapes=registry)
        evidenceReport["mode"] = mode
        if mode == "enforce" and evidenceReport["verdict"] == "fail":
            raise HTTPException(status_code=400, detail={
                "message": "evidence fail：形状 %s 证据校验未通过" % shapeId,
                "evidence": evidenceReport})
    try:
        shape = registry.register(
            tenant, shapeId, body.target_kind, body.constraint_kind,
            body.constraint, pathJson=body.path, targetTermId=body.target_term_id,
            severity=body.severity, message=body.message, enabled=body.enabled,
            version=body.version, actorId=_actorOf(current_user),
            reason=str(body.rationale or body.message))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    activityId = _landActivity(store, "ontology_shape_write", current_user, "update",
                               {"shape_id": shapeId}, body.message)
    data = {"shape": shape, "activity_id": activityId}
    if evidenceReport is not None:
        data["evidence"] = evidenceReport
    return {"code": 0, "message": "success", "data": data}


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
    registry.delete(shapeId, tenantId=_tenantOf(current_user),
                    actorId=_actorOf(current_user), reason=basis)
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


@router.get("/ontology/gap-mining")
async def get_ontology_gap_mining(
    agent_id: str = Query("default"),
    limit: int = Query(200, ge=1, le=500),
    current_user: Dict = Depends(get_current_user_or_service),
):
    """AJ-5 只读缺口挖掘（管理员）：按关系公理外推报告缺失事实，不写任何状态。"""
    _requireAdmin(current_user)
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.gap_mining import mineOntologyGaps

    store = get_knowledge_fact_store()
    out = mineOntologyGaps(
        store, tenantId=_tenantOf(current_user),
        agentId=str(agent_id or "default").strip() or "default",
        limit=int(limit))
    return {"code": 0, "message": "success", "data": out}
