# -*- coding: utf-8 -*-
"""术语/规则写面与未知关系候选审核端点（T6 第八刀自 knowledge_ontology.py 迁出）。

S2 写面（术语 CRUD、规则 CRUD、删除前影响面）与 B8 候选审核（推导链、候选
清单/批准/拒绝）；本模块只依赖 `knowledge_ontology_common` 与下层 knowledge
包，不反向 import 主模块（由拆分契约测试反证）。
"""

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from neurova.api.auth import get_current_user_or_service
from neurova.api.endpoints.knowledge_ontology_common import (
    _actorOf,
    _landActivity,
    _ontologyParts,
    _requireAdmin,
    _tenantOf,
)

router = APIRouter()


# ── S2 写面 ──────────────────────────────────────────────────


class TermWriteRequest(BaseModel):
    term_id: str = ""
    kind: str
    label: str = ""
    parent_term_id: Optional[str] = None
    # 未提供（None）在 PUT 里意味着"保留现值"；显式空列表才是"清空声明"。
    domain: Optional[List[str]] = None
    range_terms: Optional[List[str]] = None
    range_kinds: Optional[List[str]] = None
    cardinality: Optional[int] = None
    disjoint_with: Optional[List[str]] = None
    required_props: Optional[List[str]] = None
    # B8 关系映射：关系特征/别名/外部 IRI/退役语义。None = PUT 保留现值。
    inverse_of: Optional[str] = None
    symmetric: Optional[bool] = None
    transitive: Optional[bool] = None
    aliases: Optional[List[str]] = None
    # G3 结构化列表：[{"kind": EXTERNAL_IRI_KINDS 闭集, "iri": IRI}]（校验在注册表）
    external_iris: Optional[List[Dict[str, str]]] = None
    # G1：定义描述项（表 1/表 2 第 4 项）；None = PUT 保留现值
    definition: Optional[str] = None
    # G2：数据属性基本类型（5.5 表 3 闭集，仅 property 可声明）；None = PUT 保留现值
    datatype: Optional[str] = None
    # G4：IRI 命名空间（NAMESPACE_REGISTRY 闭集；空 = 缺省 kbg:）；None = PUT 保留现值
    namespace: Optional[str] = None
    deprecated: Optional[bool] = None
    replaced_by: Optional[str] = None
    # B10 L2 / B11 L3：SKOS 多语言标签、模块归属、身份判据、限定关系 schema。
    # 与上面同一口径：None = PUT 保留现值，显式空容器才是清空声明。
    labels: Optional[Dict[str, str]] = None
    alt_labels: Optional[Dict[str, list]] = None
    module: Optional[str] = None
    identity_keys: Optional[List[str]] = None
    qualifier_schema: Optional[Dict[str, Any]] = None
    conflict_policy: Optional[str] = None
    version: Optional[str] = None
    basis: str = ""


class RuleWriteRequest(BaseModel):
    rule_id: str = ""
    head_predicate: str
    head_subject_var: Optional[str] = None
    # 条件类（升级计划 B1）：head 客体常量非空 ⇒ 形状是 conjunction（X is_a 该类）。
    # 留空 = 既有 relay 语义，存量调用方一位不改。
    head_object_const: Optional[str] = None
    # B8：显式形状（relay/conjunction/inverse）；缺省按 head_object_const 推断。
    # inverse 要求 head 主语变元 = 正原子客体变元（X A Y ⇒ Y <head> X）。
    shape: Optional[str] = None
    body: Optional[List[Dict[str, Any]]] = None
    enabled: Optional[bool] = None
    version: Optional[str] = None
    # v35 物化档位：observe（缺省，不进主路）/ enforce（灰度 off 也进主路）
    materialization: Optional[str] = None
    basis: str = ""




def _registerTerm(registry: Any, termId: str, body: TermWriteRequest,
                  tenantId: str, *, actorId: str = "", reason: str = "") -> Dict[str, Any]:
    return registry.register(
        termId, body.kind, label=body.label, parentTermId=body.parent_term_id,
        domain=body.domain, rangeTerms=body.range_terms, rangeKinds=body.range_kinds,
        cardinality=body.cardinality, disjointWith=body.disjoint_with,
        requiredProps=body.required_props, version=body.version or "v1",
        inverseOf=body.inverse_of, symmetric=bool(body.symmetric),
        transitive=bool(body.transitive), aliases=body.aliases,
        externalIris=body.external_iris, definition=body.definition or "",
        datatype=body.datatype or "", namespace=body.namespace or "",
        deprecated=bool(body.deprecated),
        replacedBy=body.replaced_by or "",
        labels=body.labels, altLabels=body.alt_labels,
        module=body.module or "", identityKeys=body.identity_keys,
        qualifierSchema=body.qualifier_schema, conflictPolicy=body.conflict_policy or "",
        tenantId=tenantId, actorId=actorId, reason=reason)


def _putDeclaration(body: TermWriteRequest) -> Dict[str, Any]:
    """PUT 的请求体 → 注册表 `declarePartial` 的声明字典。

    这里**只投影不合并**：None 意为「这一栏没写」，补齐现值由 `declarePartial` 单点做
    （REST PUT 与流水线 termUpserts 共用同一份合并口径，端点不再抄第二份字段清单）。
    """
    return {
        "label": body.label, "parentTermId": body.parent_term_id,
        "domain": body.domain, "rangeTerms": body.range_terms,
        "rangeKinds": body.range_kinds, "cardinality": body.cardinality,
        "disjointWith": body.disjoint_with, "requiredProps": body.required_props,
        "inverseOf": body.inverse_of, "symmetric": body.symmetric,
        "transitive": body.transitive, "aliases": body.aliases,
        "externalIris": body.external_iris, "definition": body.definition,
        "datatype": body.datatype, "namespace": body.namespace,
        "deprecated": body.deprecated,
        "replacedBy": body.replaced_by, "identityKeys": body.identity_keys,
        "labels": body.labels, "altLabels": body.alt_labels,
        "module": body.module, "qualifierSchema": body.qualifier_schema,
        "conflictPolicy": body.conflict_policy,
        "version": body.version,
    }


def _fullImpact(registry: Any, engine: Any, termId: str,
                tenantId: str) -> Dict[str, Any]:
    impact = registry.impactOf(termId, tenantId=tenantId)
    impact["referencing_rules"] = engine.ruleReferences(termId, tenantId=tenantId)
    return impact


def _impactBlocksDelete(impact: Dict[str, Any]) -> bool:
    return bool(
        impact.get("fact_count") or impact.get("typed_subject_count")
        or impact.get("child_terms") or impact.get("referencing_rules"))


@router.post("/ontology/terms")
async def create_ontology_term(
    body: TermWriteRequest, request: Request,
    current_user: Dict = Depends(get_current_user_or_service),
):
    """登记术语（S2 写面）。已存在即 409——更新走 PUT，POST 不做静默改写。"""
    _requireAdmin(current_user)
    store, registry, engine = _ontologyParts()
    tenant = _tenantOf(current_user)
    termId = str(body.term_id or "").strip()
    if not termId:
        raise HTTPException(status_code=400, detail="term_id 不能为空")
    if registry.term(termId, tenantId=tenant):
        raise HTTPException(status_code=409, detail="术语已存在: %s（更新走 PUT）" % termId)
    try:
        term = _registerTerm(registry, termId, body, tenant,
                             actorId=_actorOf(current_user), reason=body.basis)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    # B8：关系特征声明即推理——术语落定后把 auto_* 规则幂等对齐（含撤声明退场）。
    engine.ensureAutoRules(tenantId=tenant, actorId=_actorOf(current_user),
                           reason=body.basis)
    activityId = _landActivity(store, "ontology_term_write", current_user,
                               "create", {"term_id": termId}, body.basis)
    return {"code": 0, "message": "success",
            "data": {"term": term, "activity_id": activityId}}


@router.put("/ontology/terms/{term_id}")
async def update_ontology_term(
    term_id: str, body: TermWriteRequest, request: Request,
    current_user: Dict = Depends(get_current_user_or_service),
):
    """更新术语（S2 写面）。不存在即 404——新建走 POST，PUT 不做静默新建。"""
    _requireAdmin(current_user)
    store, registry, engine = _ontologyParts()
    tenant = _tenantOf(current_user)
    termId = str(term_id or "").strip()
    if not registry.term(termId, tenantId=tenant):
        raise HTTPException(status_code=404, detail="术语未登记: %s" % term_id)
    try:
        term = registry.declarePartial(
            termId, body.kind, _putDeclaration(body), tenant,
            actorId=_actorOf(current_user), reason=body.basis)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    # B8：特征翻转/撤除在这里生效——auto 规则随之重建或退场（结论经账本精确撤销）。
    engine.ensureAutoRules(tenantId=tenant, actorId=_actorOf(current_user),
                           reason=body.basis)
    activityId = _landActivity(store, "ontology_term_write", current_user,
                               "update", {"term_id": termId}, body.basis)
    return {"code": 0, "message": "success",
            "data": {"term": term, "activity_id": activityId}}


@router.delete("/ontology/terms/{term_id}")
async def delete_ontology_term(
    term_id: str, request: Request,
    current_user: Dict = Depends(get_current_user_or_service),
    basis: str = Query(""),
):
    """删除术语（S2 写面）。被事实/主体类型/子术语/规则引用时返回 409 + 影响面，
    不提供强行删除——先清引用再删，悬空引用不可逆。"""
    _requireAdmin(current_user)
    store, registry, engine = _ontologyParts()
    tenant = _tenantOf(current_user)
    termId = str(term_id or "").strip()
    if not registry.term(termId, tenantId=tenant):
        raise HTTPException(status_code=404, detail="术语未登记: %s" % termId)
    impact = _fullImpact(registry, engine, termId, tenant)
    if _impactBlocksDelete(impact):
        raise HTTPException(
            status_code=409,
            detail={"message": "术语被引用，先清引用再删", "impact": impact})
    try:
        registry.dropTerm(termId, tenantId=tenant, actorId=_actorOf(current_user),
                          reason=basis)
    except (LookupError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    # B8：术语删了，它的 auto_* 规则不能还在对外推理（结论经账本精确撤销）。
    engine.ensureAutoRules(tenantId=tenant, actorId=_actorOf(current_user),
                           reason=basis)
    activityId = _landActivity(store, "ontology_term_write", current_user,
                               "delete", {"term_id": termId}, basis)
    return {"code": 0, "message": "success",
            "data": {"term_id": termId, "activity_id": activityId}}


# ── B8：未知关系候选审核面 ──────────────────────────────────────────

@router.get("/ontology/derivations/{fact_id}")
async def get_derivation_chain(
    fact_id: str,
    current_user: Dict = Depends(get_current_user_or_service),
):
    """解释链（B11 L5 设计 4）：推导结论回溯到规则与前提，账本单源。

    derived=False 表示这是观察事实（无推导边）；不伪造解释。
    """
    store, _registry, _engine = _ontologyParts()
    fact = store.fact(str(fact_id or "").strip())
    if fact is None:
        raise HTTPException(status_code=404, detail="事实不存在: %s" % fact_id)
    ledger = getattr(store, "_derivationLedger", None)
    premises = ledger.premisesOf(str(fact_id or "").strip()) if ledger else []
    return {"code": 0, "message": "success",
            "data": {"fact_id": str(fact_id or "").strip(),
                     "derived": bool(premises),
                     "rule_id": premises[0]["rule_id"] if premises else "",
                     "rule_version": premises[0]["rule_version"] if premises else "",
                     "premise_count": len(premises),
                     "premises": premises,
                     "confidence": fact.get("confidence"),
                     "derivation_kind": (fact.get("qualifier") or {}).get("shape", "")}}


@router.get("/ontology/relation-candidates")
async def list_relation_candidates(
    status: str = Query("pending"),
    limit: int = Query(100, ge=1, le=500),
    current_user: Dict = Depends(get_current_user_or_service),
):
    """候选列表（读面，登录即可见）：pending/approved/rejected 三态。"""
    store, _registry, _engine = _ontologyParts()
    from neurova.knowledge.ontology.relation_candidates import RelationCandidateStore

    try:
        items = RelationCandidateStore(store).list(
            tenantId=_tenantOf(current_user), status=status, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"code": 0, "message": "success", "data": {"items": items}}


@router.post("/ontology/relation-candidates/{candidate_id}/approve")
async def approve_relation_candidate(
    candidate_id: str, request: Request,
    current_user: Dict = Depends(get_current_user_or_service),
    basis: str = Query(""),
    evidence_hash: str = Query(""),
):
    """批准候选：登记术语并回填 promoted_term_id（审批流走注册表，不另造登记路径）。

    evidence_hash（P3-1a）：候选绑定证据内容哈希，审批请求必须回带同一哈希——
    防「批准时看的证据 ≠ 生效时用的证据」；存量空哈希行不带哈希放行。
    """
    _requireAdmin(current_user)
    store, registry, engine = _ontologyParts()
    from neurova.knowledge.ontology.relation_candidates import RelationCandidateStore

    try:
        candidate = RelationCandidateStore(store).approve(
            str(candidate_id or "").strip(), tenantId=_tenantOf(current_user),
            reviewedBy=str(current_user.get("username") or current_user.get("user_id") or ""),
            termRegistry=registry, evidenceHash=str(evidence_hash or "").strip(),
            reason=basis)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    # 批准即登记术语：特征对齐一次（新术语此刻特征全关，登记面可再声明）。
    engine.ensureAutoRules(tenantId=_tenantOf(current_user),
                           actorId=_actorOf(current_user), reason=basis)
    activityId = _landActivity(store, "ontology_candidate_review", current_user,
                               "approve", {"candidate_id": str(candidate_id).strip(),
                                           "promoted_term_id": candidate.get("promoted_term_id")},
                               basis)
    return {"code": 0, "message": "success",
            "data": {"candidate": candidate, "activity_id": activityId}}


@router.post("/ontology/relation-candidates/{candidate_id}/reject")
async def reject_relation_candidate(
    candidate_id: str, request: Request,
    current_user: Dict = Depends(get_current_user_or_service),
    basis: str = Query(""),
    evidence_hash: str = Query(""),
):
    """拒绝候选：保留审计行不删除（拒绝过什么与批准过什么是同一本账的两面）。

    evidence_hash（P3-1a）：与批准同纪律——绑定审批时读到的证据。
    """
    _requireAdmin(current_user)
    store, _registry, _engine = _ontologyParts()
    from neurova.knowledge.ontology.relation_candidates import RelationCandidateStore

    try:
        candidate = RelationCandidateStore(store).reject(
            str(candidate_id or "").strip(), tenantId=_tenantOf(current_user),
            reviewedBy=str(current_user.get("username") or current_user.get("user_id") or ""),
            evidenceHash=str(evidence_hash or "").strip())
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    activityId = _landActivity(store, "ontology_candidate_review", current_user,
                               "reject", {"candidate_id": str(candidate_id).strip()},
                               basis)
    return {"code": 0, "message": "success",
            "data": {"candidate": candidate, "activity_id": activityId}}


@router.post("/ontology/rules")
async def create_ontology_rule(
    body: RuleWriteRequest, request: Request,
    current_user: Dict = Depends(get_current_user_or_service),
):
    """登记规则（S2 写面）。形状/变元/分层由引擎在写入处判，坏规则进不了表。"""
    _requireAdmin(current_user)
    store, _registry, engine = _ontologyParts()
    tenant = _tenantOf(current_user)
    ruleId = str(body.rule_id or "").strip()
    if not ruleId:
        raise HTTPException(status_code=400, detail="rule_id 不能为空")
    if engine.rule(ruleId, tenantId=tenant):
        raise HTTPException(status_code=409, detail="规则已存在: %s（更新走 PUT）" % ruleId)
    try:
        rule = engine.registerRule(
            ruleId, body.head_predicate, body.body or [],
            headSubjectVar=body.head_subject_var or "X",
            headObjectConst=body.head_object_const or "",
            shape=body.shape or "",
            materialization=body.materialization or "observe",
            enabled=True if body.enabled is None else body.enabled,
            version=body.version or "v1", tenantId=tenant,
            actorId=_actorOf(current_user), reason=body.basis)
    except (ValueError,) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    activityId = _landActivity(store, "ontology_rule_write", current_user,
                               "create", {"rule_id": ruleId}, body.basis)
    return {"code": 0, "message": "success",
            "data": {"rule": rule, "activity_id": activityId}}


@router.put("/ontology/rules/{rule_id}")
async def update_ontology_rule(
    rule_id: str, body: RuleWriteRequest, request: Request,
    current_user: Dict = Depends(get_current_user_or_service),
):
    """更新规则（S2 写面）。改版即旧版结论由引擎自动撤回重推。"""
    _requireAdmin(current_user)
    store, _registry, engine = _ontologyParts()
    tenant = _tenantOf(current_user)
    if not engine.rule(str(rule_id or "").strip(), tenantId=tenant):
        raise HTTPException(status_code=404, detail="规则未登记: %s" % rule_id)
    existing = engine.rule(str(rule_id).strip(), tenantId=tenant) or {}
    try:
        rule = engine.registerRule(
            str(rule_id).strip(), body.head_predicate,
            # 未提供 body 时保留现值，但现值是读面形状，必须先换回写面形状——
            # 两套形状互咬报出来的 400 长得像"调用方传了坏 body"（见 toAuthoringBody）
            body.body if body.body is not None
            else engine.toAuthoringBody(existing.get("body") or []),
            headSubjectVar=(body.head_subject_var
                            or existing.get("head_subject_var") or "X"),
            headObjectConst=(body.head_object_const
                             if body.head_object_const is not None
                             else existing.get("head_object_const") or ""),
            shape=(body.shape if body.shape is not None
                   else existing.get("shape") or ""),
            materialization=(body.materialization if body.materialization is not None
                             else existing.get("materialization") or "observe"),
            enabled=(body.enabled if body.enabled is not None
                     else bool(existing.get("enabled", True))),
            version=body.version or existing.get("version") or "v1",
            tenantId=tenant, actorId=_actorOf(current_user), reason=body.basis)
    except (ValueError,) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    activityId = _landActivity(store, "ontology_rule_write", current_user,
                               "update", {"rule_id": str(rule_id).strip()}, body.basis)
    return {"code": 0, "message": "success",
            "data": {"rule": rule, "activity_id": activityId}}


@router.delete("/ontology/rules/{rule_id}")
async def delete_ontology_rule(
    rule_id: str, request: Request,
    current_user: Dict = Depends(get_current_user_or_service),
    basis: str = Query(""),
):
    """删除规则（S2 写面）。它推过的结论由派生账一并撤回，不留死规则的输出。"""
    _requireAdmin(current_user)
    store, _registry, engine = _ontologyParts()
    try:
        engine.dropRule(str(rule_id or "").strip(), basis,
                        tenantId=_tenantOf(current_user),
                        actorId=_actorOf(current_user))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    activityId = _landActivity(store, "ontology_rule_write", current_user,
                               "delete", {"rule_id": str(rule_id).strip()}, basis)
    return {"code": 0, "message": "success",
            "data": {"rule_id": str(rule_id).strip(), "activity_id": activityId}}


@router.get("/ontology/impact")
async def get_ontology_impact(
    request: Request,
    term: str = Query(...),
    current_user: Dict = Depends(get_current_user_or_service),
):
    """术语影响面（S2）：谓词事实、主体类型断言、子术语、引用规则四路读数。
    删除前决策依据；读面不改动任何数据。"""
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.rule_engine import ForwardChainingEngine
    from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

    store = get_knowledge_fact_store()
    tenant = _tenantOf(current_user)
    registry = OntologyTermRegistry(store)
    termId = str(term or "").strip()
    if not registry.term(termId, tenantId=tenant):
        raise HTTPException(status_code=404, detail="术语未登记: %s" % termId)
    impact = _fullImpact(registry, ForwardChainingEngine(store), termId, tenant)
    return {"code": 0, "message": "success", "data": impact}
