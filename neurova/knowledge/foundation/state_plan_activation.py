# -*- coding: utf-8 -*-
"""AH-13：状态计划行激活/拒绝/提升（K2 批 3）。

计划行是 `knowledge_facts.status='planned'`；当前读面由 status='active' 单点排除。
本模块只做生命周期编排，迁移/guard 求值复用 `validation.stateTransitionFindings`。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from neurova.core.logger import get_logger
from neurova.core.tenant_scope import requireTenant, tenant_sql_where
from neurova.core.time_utils import nowIso as _now

logger = get_logger(__name__)
_HAS_STATE = "has_state"


def _machineFor(store: Any, subjectKey: str, tenantId: str):
    from neurova.knowledge.ontology.state_machine_registry import StateMachineRegistry

    with store._lock:
        row = store._conn.execute(
            "SELECT type_term_id FROM knowledge_subjects"
            " WHERE subject_key = ? AND tenant_id = ?",
            (subjectKey, tenantId)).fetchone()
    typeTerm = str(row["type_term_id"] or "") if row is not None else ""
    if not typeTerm:
        return None
    return StateMachineRegistry(store).get(typeTerm, tenantId=tenantId)


def _validator(store: Any):
    from neurova.knowledge.ontology.term_registry import OntologyTermRegistry
    from neurova.knowledge.ontology.validation import OntologyValidationReport

    return OntologyValidationReport(OntologyTermRegistry(store))


_REASON_CATEGORIES = frozenset({
    "manual", "window_expired", "illegal_transition", "machine_missing",
    "guard_missing", "lifecycle_invalid",
})


def _inc(name: str, reason: str = "") -> None:
    try:
        from neurova.core.metrics import get_metrics

        metric = getattr(get_metrics(), name)
        if reason:
            category = reason if reason in _REASON_CATEGORIES else "manual"
            metric.labels(reason=category).inc()
        else:
            metric.inc()
    except Exception:  # noqa: BLE001 - 指标失败不阻断生命周期
        logger.debug("state plan metric failed: %s", name)


def _reject(store: Any, row: Dict[str, Any], tenantId: str, agentId: str,
            reason: str) -> Dict[str, Any]:
    result = store.transitionStatePlan(
        str(row["fact_id"]), tenantId=tenantId, agentId=agentId,
        expectedStatus="planned", newStatus="retracted", planStatus="rejected",
        reason=reason, activityKind="state_plan_rejected")
    result["reason"] = reason
    _inc("state_plan_rejected_total", reason)
    return result


def activateStatePlan(store: Any, factId: str, *, tenantId: str, agentId: str,
                      now: Optional[str] = None,
                      early: bool = False,
                      activateFrom: Optional[str] = None) -> Dict[str, Any]:
    """单条计划激活：锁内重读→重校验→CAS→supersede 旧值。

    非 planned 返回 skipped（幂等，不误 reject）；窗口过期/机器缺失/迁移非法走
    reject；其余异常上抛，由调用方记 finding。
    """
    tenant = requireTenant(tenantId)
    agent = str(agentId or "").strip()
    if not agent:
        raise ValueError("agent_required")
    stamp = str(now or _now())
    with store.batchScope():
        row = store.fact(factId)
        if row is None or str(row.get("tenant_id")) != tenant \
                or str(row.get("agent_id")) != agent:
            return {"fact_id": factId, "status": "missing"}
        if str(row.get("status")) != "planned":
            return {"fact_id": factId, "status": "skipped",
                    "state_plan_status": row.get("state_plan_status")}
        if str(row.get("predicate_term_id") or "") != _HAS_STATE:
            return _reject(store, row, tenant, agent, "predicate_not_state")
        validFrom = str(row.get("valid_from") or "")
        validUntil = str(row.get("valid_until") or "")
        if not early and validFrom and validFrom > stamp:
            return {"fact_id": factId, "status": "not_due"}
        if validUntil and validUntil <= stamp:
            return _reject(store, row, tenant, agent, "window_expired")
        if not _machineFor(store, str(row["subject_key"]), tenant):
            return _reject(store, row, tenant, agent, "machine_missing")
        request = SimpleNamespace(
            agentId=agent, tenantId=tenant, predicateTermId=_HAS_STATE,
            objectTerm=str(row.get("object_term") or ""),
            qualified=False)
        findings = _validator(store).stateTransitionFindings(
            request, str(row["subject_key"]), tenant)
        if findings:
            reason = str(findings[0].get("rule") or "illegal_transition")
            if reason == "stateTransition":
                reason = "illegal_transition"
            return _reject(store, row, tenant, agent, reason)
        result = store.transitionStatePlan(
            factId, tenantId=tenant, agentId=agent,
            expectedStatus="planned", newStatus="active",
            planStatus="activated", activatedAt=stamp,
            validFrom=activateFrom if early else None,
            activityKind="state_plan_activated")
        superseded = []
        for old in store.activeStateRows(agent, tenant, str(row["subject_key"]),
                                         _HAS_STATE):
            oldId = str(old.get("fact_id") or "")
            if oldId and oldId != factId:
                store.supersede(factId, oldId,
                                reason="AH-13 状态计划激活退旧值")
                superseded.append(oldId)
        result["superseded"] = superseded
        result["conflict_judgement"] = "skipped_state_plan_activation"
        _inc("state_plan_activated_total")
        return result


def activateDueStatePlans(store: Any, agentId: str, tenantId: str, *,
                          subjectKey: Optional[str] = None,
                          now: Optional[str] = None) -> List[Dict[str, Any]]:
    """按 due 顺序激活；未到期不查/reject，单条失败不拖整批。"""
    tenant = requireTenant(tenantId)
    agent = str(agentId or "").strip()
    if not agent:
        raise ValueError("agent_required")
    from neurova.knowledge.foundation.conflict_judge import temporalConflictWindowMode

    if temporalConflictWindowMode() != "on":
        return []
    stamp = str(now or _now())
    tenantClause, tenantParams = tenant_sql_where(tenant)
    sql = ("SELECT fact_id FROM knowledge_facts WHERE agent_id = ? AND %s"
           " AND status = 'planned' AND state_plan_status = 'planned'"
           " AND valid_from IS NOT NULL AND valid_from <= ?" % tenantClause)
    params: List[Any] = [agent, *tenantParams, stamp]
    if subjectKey:
        sql += " AND subject_key = ?"
        params.append(str(subjectKey))
    sql += " ORDER BY valid_from, recorded_at, rowid"
    with store._lock:
        rows = [str(r["fact_id"]) for r in store._conn.execute(sql, params).fetchall()]
    out: List[Dict[str, Any]] = []
    for factId in rows:
        try:
            out.append(activateStatePlan(
                store, factId, tenantId=tenant, agentId=agent, now=stamp))
        except Exception as exc:  # noqa: BLE001 - 单条 finding 不拖整批
            logger.warning("AH-13 计划激活失败 %s: %s", factId, exc)
            out.append({"fact_id": factId, "status": "error",
                        "reason": type(exc).__name__})
    return out


def rejectStatePlan(store: Any, factId: str, *, tenantId: str, agentId: str,
                    reason: str) -> Dict[str, Any]:
    """显式拒绝（保留行/版本/活动）；非 planned 409。"""
    tenant = requireTenant(tenantId)
    with store.batchScope():
        row = store.fact(factId)
        if row is None or str(row.get("tenant_id")) != tenant \
                or str(row.get("agent_id")) != str(agentId or ""):
            return {"fact_id": factId, "status": "missing"}
        if str(row.get("status")) != "planned":
            from neurova.knowledge.foundation.knowledge_facts import StatePlanError

            raise StatePlanError("state_plan_not_pending", "计划状态已变化")
        return _reject(store, row, tenant, str(agentId), reason)


def promoteStatePlan(store: Any, factId: str, *, tenantId: str, agentId: str,
                     now: Optional[str] = None) -> Dict[str, Any]:
    """K1 legacy active-future 行提升为 planned（人工确认；CAS）。"""
    tenant = requireTenant(tenantId)
    stamp = str(now or _now())
    with store.batchScope():
        row = store.fact(factId)
        if row is None or str(row.get("tenant_id")) != tenant \
                or str(row.get("agent_id")) != str(agentId or ""):
            return {"fact_id": factId, "status": "missing"}
        if str(row.get("status")) != "active" \
                or str(row.get("predicate_term_id") or "") != _HAS_STATE:
            from neurova.knowledge.foundation.knowledge_facts import StatePlanError

            raise StatePlanError("state_plan_promote_invalid", "仅 active has_state 可提升")
        if not str(row.get("valid_from") or "") or str(row["valid_from"]) <= stamp:
            from neurova.knowledge.foundation.knowledge_facts import StatePlanError

            raise StatePlanError("state_plan_promote_due", "已到期行不 promote，走 adopt")
        if not _machineFor(store, str(row["subject_key"]), tenant):
            from neurova.knowledge.foundation.knowledge_facts import StatePlanError

            raise StatePlanError("machine_missing", "主体无启用状态机")
        slot = store.findPlannedSlot(str(agentId), str(row["subject_key"]), _HAS_STATE, tenant)
        if slot is not None:
            from neurova.knowledge.foundation.knowledge_facts import StatePlanError

            raise StatePlanError("state_plan_already_pending", "同槽已有计划")
        result = store.transitionStatePlan(
            factId, tenantId=tenant, agentId=str(agentId),
            expectedStatus="active", newStatus="planned",
            planStatus="planned", reason="promoted",
            activityKind="state_plan_promoted")
        _inc("state_plan_planned_total")
        return result


def adoptOverdueStatePlan(store: Any, factId: str, *, tenantId: str,
                          agentId: str, now: Optional[str] = None) -> Dict[str, Any]:
    """K1 overdue 双活收口：把较新的 active has_state 标 activated 并退旧值。

    只处理同槽 ≥2 条 current-effective 的存量双活；单条健康当前不是候选。
    """
    tenant = requireTenant(tenantId)
    stamp = str(now or _now())
    with store.batchScope():
        row = store.fact(factId)
        if row is None or str(row.get("tenant_id")) != tenant                 or str(row.get("agent_id")) != str(agentId or ""):
            return {"fact_id": factId, "status": "missing"}
        if str(row.get("status")) != "active"                 or str(row.get("predicate_term_id") or "") != _HAS_STATE:
            from neurova.knowledge.foundation.knowledge_facts import StatePlanError

            raise StatePlanError("state_plan_adopt_invalid", "仅 active has_state 可 adopt")
        if not _machineFor(store, str(row["subject_key"]), tenant):
            from neurova.knowledge.foundation.knowledge_facts import StatePlanError

            raise StatePlanError("machine_missing", "主体无启用状态机")
        current = store.currentStateFacts(agentId, tenant, str(row["subject_key"]), _HAS_STATE)
        if len(current) < 2:
            from neurova.knowledge.foundation.knowledge_facts import StatePlanError

            raise StatePlanError("state_plan_adopt_not_overdue", "同槽无双活，不需 adopt")
        old = [f for f in current if str(f.get("fact_id")) != factId]
        if not old:
            from neurova.knowledge.foundation.knowledge_facts import StatePlanError

            raise StatePlanError("state_plan_adopt_not_overdue", "目标不是较新行")
        request = SimpleNamespace(
            agentId=agentId, tenantId=tenant, predicateTermId=_HAS_STATE,
            objectTerm=str(row.get("object_term") or ""), qualified=False,
            excludeFactId=factId)
        findings = _validator(store).stateTransitionFindings(
            request, str(row["subject_key"]), tenant)
        if findings:
            from neurova.knowledge.foundation.knowledge_facts import StatePlanError

            raise StatePlanError("state_plan_adopt_invalid_transition", findings[0].get("rule", ""))
        result = store.transitionStatePlan(
            factId, tenantId=tenant, agentId=agentId,
            expectedStatus="active", newStatus="active",
            planStatus="activated", activatedAt=stamp,
            activityKind="state_plan_activated")
        superseded = []
        for candidate in old:
            oldId = str(candidate.get("fact_id") or "")
            if oldId:
                store.supersede(factId, oldId, reason="AH-13 legacy overdue adopt")
                superseded.append(oldId)
        result["superseded"] = superseded
        _inc("state_plan_activated_total")
        return result
