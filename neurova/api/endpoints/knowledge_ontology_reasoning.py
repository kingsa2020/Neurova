# -*- coding: utf-8 -*-
"""本体推理/质量/图查询端点（T6 第六刀自 knowledge_ontology.py 迁出）。

SHACL 校验、事实批量装载、质量门、目标证明、事实解释、图邻接/路径/总览/
社区读数与查询统计；本模块只依赖 `knowledge_ontology_common` 与下层
knowledge 包，不反向 import 主模块（由拆分契约测试反证）。
"""

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query

from neurova.api.auth import get_current_user_or_service
from neurova.api.agent_access import requireAgentOwner
from neurova.api.endpoints.knowledge_ontology_common import (
    _ontologyParts,
    _tenantOf,
)

router = APIRouter()


# ── 升级计划收口（U1/U3/U6/U12/U13）：新能力的 REST 读/写面 ─────────────
# 全部薄转交既有处理函数（业务单点在各自主模块，端点不复制逻辑）；
# 租户一律取登录态，调用方不能自报租户。

@router.post("/ontology/validate/shacl")
async def validate_ontology_shacl(
    body: Dict[str, Any] = None,
    current_user: Dict = Depends(get_current_user_or_service),
):
    """SHACL 运行时校验 dry-run（U1）：形状单源=注册表→exportShaclShapes，
    数据图缺省按 subject_key 圈定主体邻域子图；mode 显式传参（off/shadow/
    enforce），不读环境档——本端点是「想跑就跑」的体检面。"""
    from neurova.knowledge.ontology.shacl_runtime import validateShapesRuntime

    payload = body or {}
    agentId = str(payload.get("agent_id") or "").strip()
    if agentId:
        requireAgentOwner(agentId, current_user, action="校验本体形状")
    store, _registry, _engine = _ontologyParts()
    subjectKey = str(payload.get("subject_key") or "") or None
    report = validateShapesRuntime(
        store, _tenantOf(current_user),
        agentId=str(payload.get("agent_id") or "") or None,
        mode=str(payload.get("mode") or "enforce"),
        dataGraphTtl=str(payload.get("data_graph_ttl") or "") or None,
        subjectKeys=[subjectKey] if subjectKey else None)
    return {"code": 0, "message": "success", "data": report}


@router.post("/ontology/facts/bulk")
async def bulk_load_ontology_facts(
    body: Dict[str, Any] = None,
    current_user: Dict = Depends(get_current_user_or_service),
):
    """事实批量装载（U3）：两段式——先全量干跑校验，任一行违规整批零落盘；
    逐行仍走准入咽喉。租户强制取登录态（行内自报 tenantId 一律覆盖）。"""
    from neurova.knowledge.ontology.bulk_load import bulkLoadFacts

    payload = body or {}
    rows = payload.get("rows")
    if not isinstance(rows, list):
        raise HTTPException(status_code=400, detail="rows 必须是对象数组")
    tenant = _tenantOf(current_user)
    safeRows = []
    for row in rows:
        if not isinstance(row, dict):
            raise HTTPException(status_code=400, detail="rows 元素必须是对象")
        rowAgent = str(row.get("agentId") or "default")
        requireAgentOwner(rowAgent, current_user, action="批量装载本体事实")
        safeRows.append({**row, "tenantId": tenant, "agentId": rowAgent})
    store, _registry, _engine = _ontologyParts()
    try:
        receipt = bulkLoadFacts(
            store, safeRows,
            batchSize=int(payload.get("batch_size") or 500),
            dryRun=bool(payload.get("dry_run", True)),
            onError=str(payload.get("on_error") or "abort").strip().lower())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"code": 0, "message": "success", "data": receipt}


@router.post("/ontology/quality/gate")
async def check_ontology_quality_gate(
    body: Dict[str, Any] = None,
    current_user: Dict = Depends(get_current_user_or_service),
):
    """质量门阈值判定（U6）：报告仍是 ontologyQualityReport 那一份计算，
    本端点补 thresholds 判定（min_coverage/max_findings/max_orphan_rate），
    threshold_failures 按固定顺序回执。"""
    from neurova.knowledge.ontology.quality import (
        ontologyQualityReport,
        qualityGateCheck,
    )

    payload = body or {}
    thresholds = payload.get("thresholds")
    if thresholds is not None and not isinstance(thresholds, dict):
        raise HTTPException(status_code=400, detail="thresholds 必须是对象")
    store, _registry, _engine = _ontologyParts()
    report = ontologyQualityReport(store, tenantId=_tenantOf(current_user))
    try:
        gate = qualityGateCheck(report, thresholds or {})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"code": 0, "message": "success",
            "data": {"report": report, "gate": gate}}


@router.post("/ontology/prove")
async def prove_ontology_goal(
    body: Dict[str, Any] = None,
    current_user: Dict = Depends(get_current_user_or_service),
):
    """反向链定理证明（U12）：从目标三元组反向搜索证明树。严格只读——
    不写表、不产生派生事实；missing 如实记录 unproven/cycle/depth。"""
    from neurova.knowledge.ontology.backward_chaining import proveGoal

    payload = body or {}
    subject = str(payload.get("subject") or "")
    predicate = str(payload.get("predicate") or "")
    obj = str(payload.get("object") or "")
    if not (subject and predicate and obj):
        raise HTTPException(status_code=400, detail="subject/predicate/object 均必填")
    maxDepth = payload.get("max_depth")
    agentId = str(payload.get("agent_id") or "") or "default"
    requireAgentOwner(agentId, current_user, action="证明本体目标")
    store, _registry, _engine = _ontologyParts()
    proof = proveGoal(
        store, subject, predicate, obj,
        tenantId=_tenantOf(current_user),
        agentId=agentId,
        maxDepth=int(maxDepth) if maxDepth else None)
    return {"code": 0, "message": "success", "data": proof}


@router.get("/ontology/explain/{fact_id}")
async def explain_ontology_fact(
    fact_id: str = Path(...),
    current_user: Dict = Depends(get_current_user_or_service),
):
    """推导解释（U13）：沿推导账本回溯已落库结论的实际来路（只读投影，
    steps 树+中文模板文本）。"""
    from neurova.knowledge.ontology.explanation import explainDerivation

    store, _registry, _engine = _ontologyParts()
    try:
        explanation = explainDerivation(store, fact_id, tenantId=_tenantOf(current_user))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"code": 0, "message": "success", "data": explanation}


@router.get("/ontology/graph/neighbors")
async def ontology_graph_neighbors(
    subject: str = Query(..., description="起点（主体规范标签或客体词）"),
    max_hops: int = Query(default=2, ge=1, le=6),
    limit: int = Query(default=200, ge=1, le=1000),
    agent_id: Optional[str] = Query(default="default"),
    current_user: Dict = Depends(get_current_user_or_service),
):
    """k 跳邻域（P1-3，只读）：从起点沿 active triple 无向走 k 跳，返回逐层
    节点与触及边。分析面与 community_graph 同一份数据形状，零写入。"""
    from neurova.knowledge.ontology.graph_analytics import kHopNeighbors

    requireAgentOwner(agent_id or "default", current_user, action="查看本体图邻域")
    store, _registry, _engine = _ontologyParts()
    return {"code": 0, "message": "success", "data": kHopNeighbors(
        store, agentId=(agent_id or None), tenantId=_tenantOf(current_user),
        startLabel=subject, maxHops=max_hops, limit=limit)}


@router.get("/ontology/graph/path")
async def ontology_graph_path(
    from_label: str = Query(..., description="起点标签"),
    to_label: str = Query(..., description="终点标签"),
    max_depth: int = Query(default=6, ge=1, le=6),
    agent_id: Optional[str] = Query(default="default"),
    current_user: Dict = Depends(get_current_user_or_service),
):
    """最短路（P1-3，只读）：两实体间沿事实边的无向最短路径（BFS）。"""
    from neurova.knowledge.ontology.graph_analytics import shortestPath

    requireAgentOwner(agent_id or "default", current_user, action="查看本体图路径")
    store, _registry, _engine = _ontologyParts()
    return {"code": 0, "message": "success", "data": shortestPath(
        store, agentId=(agent_id or None), tenantId=_tenantOf(current_user),
        fromLabel=from_label, toLabel=to_label, maxDepth=max_depth)}


@router.get("/ontology/graph/overview")
async def ontology_graph_overview(
    top_k: int = Query(default=10, ge=1, le=50),
    agent_id: Optional[str] = Query(default="default"),
    current_user: Dict = Depends(get_current_user_or_service),
):
    """图概览（P1-3，只读）：节点/边计数、谓词分布、无向度 Top-K。"""
    from neurova.knowledge.ontology.graph_analytics import graphOverview

    requireAgentOwner(agent_id or "default", current_user, action="查看本体图概览")
    store, _registry, _engine = _ontologyParts()
    return {"code": 0, "message": "success", "data": graphOverview(
        store, agentId=(agent_id or None), tenantId=_tenantOf(current_user),
        topK=top_k)}


@router.get("/ontology/graph/communities")
async def ontology_graph_communities(
    max_communities: int = Query(default=20, ge=1, le=100),
    agent_id: Optional[str] = Query(default="default"),
    current_user: Dict = Depends(get_current_user_or_service),
):
    """社区检测（P1-3，只读投影）：复用既有标签传播实现，不落库。"""
    from neurova.knowledge.ontology.graph_analytics import detectOntologyCommunities

    requireAgentOwner(agent_id or "default", current_user, action="查看本体图社区")
    store, _registry, _engine = _ontologyParts()
    return {"code": 0, "message": "success", "data": detectOntologyCommunities(
        store, agentId=(agent_id or None), tenantId=_tenantOf(current_user),
        maxCommunities=max_communities)}


@router.get("/ontology/query/stats")
async def ontology_query_stats(
    current_user: Dict = Depends(get_current_user_or_service),
):
    """查询缓存统计（P2-5，只读）：行集缓存（U2）与投影图缓存（P1-1）
    两层的命中/未命中/重建/增量拼接计数合并读数——运维可观测面。"""
    from neurova.knowledge.ontology.sparql_query import (
        graphCacheFor,
        projectionCacheFor,
    )

    store, _registry, _engine = _ontologyParts()
    return {"code": 0, "message": "success", "data": {
        "row_cache": projectionCacheFor(store).stats(),
        "graph_cache": graphCacheFor(store).stats(),
    }}
