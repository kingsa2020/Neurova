# -*- coding: utf-8 -*-
"""AH-13 状态计划生命周期端点（自 knowledge_ontology.py 迁出，集成分支）。

计划行列表/存量候选、到期激活、驳回/晋升/采纳；本模块只依赖
`knowledge_ontology_common` 与下层 knowledge 包，不反向 import 主模块。
主模块保留同名再导出，AH-13 测试的历史导入路径不破。
"""

from typing import Dict

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, Field

from neurova.api.auth import get_current_user_or_service
from neurova.api.endpoints.knowledge_ontology_common import (
    _ontologyParts,
    _requireAdmin,
    _tenantOf,
)

router = APIRouter()




class StatePlanRejectBody(BaseModel):
    reason: str = Field(..., min_length=1, max_length=200)
    reason_category: str = Field(default="manual", max_length=40)


@router.get("/ontology/state-plans")
async def list_state_plans(
    agent_id: str = Query(""),
    status: str = Query(""),
    candidates: str = Query(""),
    current_user: Dict = Depends(get_current_user_or_service),
):
    """AH-13：计划行列表/存量候选（admin，仅登录租户）。"""
    _requireAdmin(current_user)
    tenant = _tenantOf(current_user)
    store, _registry, _engine = _ontologyParts()
    from neurova.core.tenant_scope import tenant_sql_where
    from neurova.core.time_utils import nowIso

    clause, params = tenant_sql_where(tenant)
    rows = []
    if candidates in ("upcoming", "overdue"):
        currentClause, currentParams = store.currentFactWhere()
        if candidates == "upcoming":
            sql = ("SELECT * FROM knowledge_facts WHERE %s AND status='active'"
                   " AND predicate_term_id='has_state' AND valid_from IS NOT NULL"
                   " AND valid_from > ?" % clause)
            qparams = [*params, nowIso()]
        else:
            sql = ("SELECT * FROM knowledge_facts WHERE %s AND status='active'"
                   " AND predicate_term_id='has_state' AND %s"
                   % (clause, currentClause))
            qparams = [*params, *currentParams]
        with store._lock:
            rows = [store._hydrate(r) for r in store._conn.execute(sql, qparams).fetchall()]
        if candidates == "overdue":
            groups = {}
            for row in rows:
                groups.setdefault((row["agent_id"], row["subject_key"]), []).append(row)
            rows = [r for members in groups.values() if len(members) >= 2 for r in members]
    else:
        sql = "SELECT * FROM knowledge_facts WHERE %s AND state_plan_status != ''" % clause
        qparams = list(params)
        if agent_id:
            sql += " AND agent_id = ?"
            qparams.append(agent_id)
        if status:
            sql += " AND state_plan_status = ?"
            qparams.append(status)
        sql += " ORDER BY valid_from, recorded_at, rowid"
        with store._lock:
            rows = [store._hydrate(r) for r in store._conn.execute(sql, qparams).fetchall()]
    items = [{"fact_id": r["fact_id"], "agent_id": r["agent_id"],
              "subject_key": r["subject_key"], "object_term": r["object_term"],
              "status": r["status"], "state_plan_status": r["state_plan_status"],
              "state_plan_reason": r["state_plan_reason"],
              "valid_from": r.get("valid_from")} for r in rows]
    return {"code": 0, "message": "success", "data": {"items": items, "count": len(items)}}


@router.post("/ontology/state-plans/activate")
async def activate_state_plans(
    agent_id: str = Query(..., min_length=1),
    current_user: Dict = Depends(get_current_user_or_service),
):
    """AH-13：激活本租户本 agent 的到期计划（admin）。"""
    from neurova.knowledge.foundation.knowledge_facts import StatePlanError
    from neurova.knowledge.foundation.state_plan_activation import activateDueStatePlans

    _requireAdmin(current_user)
    store, _registry, _engine = _ontologyParts()
    try:
        result = activateDueStatePlans(store, agent_id, _tenantOf(current_user))
    except (StatePlanError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(getattr(exc, "code", exc)))
    return {"code": 0, "message": "success", "data": {"items": result}}


@router.post("/ontology/state-plans/{fact_id}/reject")
async def reject_state_plan(
    fact_id: str = Path(...),
    body: StatePlanRejectBody = None,
    current_user: Dict = Depends(get_current_user_or_service),
):
    """AH-13：拒绝计划（admin，仅登录租户；404 不泄露跨租户存在性）。"""
    from neurova.knowledge.foundation.knowledge_facts import StatePlanError
    from neurova.knowledge.foundation.state_plan_activation import rejectStatePlan

    _requireAdmin(current_user)
    store, _registry, _engine = _ontologyParts()
    try:
        result = rejectStatePlan(
            store, fact_id, tenantId=_tenantOf(current_user),
            agentId=str((store.fact(fact_id) or {}).get("agent_id") or ""),
            reason=str(body.reason if body else "manual"))
    except StatePlanError as exc:
        code = 404 if exc.code == "state_plan_not_found" else 409
        raise HTTPException(status_code=code, detail=exc.code)
    if result.get("status") == "missing":
        raise HTTPException(status_code=404, detail="state_plan_not_found")
    return {"code": 0, "message": "success", "data": result}


@router.post("/ontology/state-plans/{fact_id}/promote")
async def promote_state_plan(
    fact_id: str = Path(...),
    agent_id: str = Query(""),
    current_user: Dict = Depends(get_current_user_or_service),
):
    """AH-13：K1 legacy active-future 行提升为 planned（admin）。"""
    from neurova.knowledge.foundation.knowledge_facts import StatePlanError
    from neurova.knowledge.foundation.state_plan_activation import promoteStatePlan

    _requireAdmin(current_user)
    store, _registry, _engine = _ontologyParts()
    try:
        result = promoteStatePlan(
            store, fact_id, tenantId=_tenantOf(current_user),
            agentId=agent_id or str((store.fact(fact_id) or {}).get("agent_id") or ""))
    except StatePlanError as exc:
        raise HTTPException(status_code=409, detail=exc.code)
    if result.get("status") == "missing":
        raise HTTPException(status_code=404, detail="state_plan_not_found")
    return {"code": 0, "message": "success", "data": result}


@router.post("/ontology/state-plans/{fact_id}/adopt")
async def adopt_state_plan(
    fact_id: str = Path(...),
    agent_id: str = Query(""),
    current_user: Dict = Depends(get_current_user_or_service),
):
    """AH-13：K1 overdue 双活收口（admin，仅登录租户）。"""
    from neurova.knowledge.foundation.knowledge_facts import StatePlanError
    from neurova.knowledge.foundation.state_plan_activation import adoptOverdueStatePlan

    _requireAdmin(current_user)
    store, _registry, _engine = _ontologyParts()
    try:
        result = adoptOverdueStatePlan(
            store, fact_id, tenantId=_tenantOf(current_user),
            agentId=agent_id or str((store.fact(fact_id) or {}).get("agent_id") or ""))
    except StatePlanError as exc:
        raise HTTPException(status_code=409, detail=exc.code)
    if result.get("status") == "missing":
        raise HTTPException(status_code=404, detail="state_plan_not_found")
    return {"code": 0, "message": "success", "data": result}
