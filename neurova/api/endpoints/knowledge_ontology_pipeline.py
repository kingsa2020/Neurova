# -*- coding: utf-8 -*-
"""本体校验 dry-run 与构建流水线端点（T6 第五刀自 knowledge_ontology.py 迁出）。

B2 只读校验面与 B6 流水线（termUpserts/规则登记/事实候选/运行/差异/回滚）
连同其请求模型整体迁出；本模块只依赖 `knowledge_ontology_common` 与下层
knowledge 包，不反向 import 主模块（由拆分契约测试反证）。
"""

from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from neurova.api.auth import get_current_user_or_service
from neurova.api.endpoints.knowledge_ontology_common import (
    _landActivity,
    _ontologyParts,
    _requireAdmin,
    _tenantOf,
)

router = APIRouter()


# ── B2 dry-run 只读出口 ──────────────────────────────────────


class OntologyValidateCandidate(BaseModel):
    subjectLabel: str
    subjectKey: str = ""
    predicateTermId: str
    objectTerm: str
    qualifier: Dict[str, Any] = Field(default_factory=dict)
    validFrom: Optional[str] = None
    validUntil: Optional[str] = None


class OntologyValidateRequest(BaseModel):
    tenantId: str = ""
    agentId: str = ""
    triples: List[OntologyValidateCandidate] = Field(default_factory=list)


@router.post("/ontology/validate")
async def validateOntologyCandidates(
    body: OntologyValidateRequest,
    current_user: Dict = Depends(get_current_user_or_service),
):
    """候选三元组 dry-run（B2，纯只读）：入库前试算五条校验，不落任何库。

    逐条回 `{index, subjectKey, findings, violations, verdict}` ＋ summary。
    violation 不抛异常——dry-run 只报告，拒写是唯一写咽喉（admission）的职责；
    unregistered 沿用校验器的保守原则：判不了 ≠ 不合法。校验路径与 B6 流水线
    共用同一份（`ontology/pipeline.dryRunFactCandidates`），无第二实现。
    """
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.pipeline import dryRunFactCandidates

    for index, candidate in enumerate(body.triples):
        if not str(candidate.subjectLabel or "").strip():
            raise HTTPException(
                status_code=400, detail="triples[%d].subjectLabel 不能为空" % index)
        if not str(candidate.predicateTermId or "").strip():
            raise HTTPException(
                status_code=400, detail="triples[%d].predicateTermId 不能为空" % index)
    store = get_knowledge_fact_store()
    try:
        results = dryRunFactCandidates(
            store,
            agentId=str(body.agentId or ""),
            tenantId=str(body.tenantId or "").strip() or _tenantOf(current_user),
            factCandidates=[candidate.model_dump() for candidate in body.triples],
        )
    except Exception as exc:  # noqa: BLE001 — 校验器故障显式 5xx 带原因，不吞不降级
        raise HTTPException(status_code=500, detail="validate 校验器异常: %s" % exc)
    summary = {
        "total": len(results),
        "passed": sum(1 for row in results if row["verdict"] == "pass"),
        "violated": sum(1 for row in results if row["verdict"] == "violation"),
        "unregistered": sum(
            1 for row in results
            if any(f.get("kind") == "unregistered" for f in row["findings"])),
    }
    return {"code": 0, "message": "success",
            "data": {"results": results, "summary": summary}}


# ── B6 本体构建流水线 ────────────────────────────────────────


class PipelineTermUpsert(BaseModel):
    termId: str
    kind: str
    label: str = ""
    parentTermId: Optional[str] = None
    domain: Optional[List[str]] = None
    rangeTerms: Optional[List[str]] = None
    rangeKinds: Optional[List[str]] = None
    cardinality: Optional[int] = None
    disjointWith: Optional[List[str]] = None
    requiredProps: Optional[List[str]] = None
    # B8 关系特征：批次面与单条写面对称——这里写不出来的字段等于没有写面。
    inverseOf: Optional[str] = None
    symmetric: Optional[bool] = None
    transitive: Optional[bool] = None
    aliases: Optional[List[str]] = None
    externalIris: Optional[List[Dict[str, str]]] = None
    datatype: Optional[str] = None
    deprecated: Optional[bool] = None
    replacedBy: Optional[str] = None
    # B10 L2 / B11 L3 声明字段：批次里写不出来的字段等于没有写面——发布路径与单条写面对齐。
    labels: Optional[Dict[str, str]] = None
    altLabels: Optional[Dict[str, list]] = None
    module: Optional[str] = None
    identityKeys: Optional[List[str]] = None
    qualifierSchema: Optional[Dict[str, Any]] = None
    conflictPolicy: Optional[str] = None
    # None = 保留现值（版本推进是治理动作，不该由不带 version 的批次顺手重置）
    version: Optional[str] = None
    # AJ-3：schema 编辑证据（可选；evidenceMode 默认 shadow 只记账不拒绝）
    rationale: str = ""
    evidenceRefs: List[str] = Field(default_factory=list)


class PipelineRuleRegistration(BaseModel):
    ruleId: str
    headPredicate: str
    body: List[Dict[str, Any]] = Field(default_factory=list)
    headSubjectVar: str = "X"
    # 条件类规则（B1）也要能进流水线——写面两条路径的形状参数不许只有一半
    headObjectConst: str = ""
    enabled: bool = True
    version: str = "v1"
    # 发布批次也要能声明档位：写面两条路径的形状参数不许只有一半
    materialization: str = "observe"
    # AJ-3：schema 编辑证据（可选）
    rationale: str = ""
    evidenceRefs: List[str] = Field(default_factory=list)


class PipelineFactCandidate(BaseModel):
    subjectLabel: str
    subjectKey: str = ""
    predicateTermId: str
    objectTerm: str
    qualifier: Dict[str, Any] = Field(default_factory=dict)


class PipelineRunRequest(BaseModel):
    agentId: str = ""
    tenantId: str = ""
    termUpserts: List[PipelineTermUpsert] = Field(default_factory=list)
    ruleRegistrations: List[PipelineRuleRegistration] = Field(default_factory=list)
    factCandidates: List[PipelineFactCandidate] = Field(default_factory=list)
    reason: str = ""
    # AJ-3：schema 编辑证据处置档位（默认 shadow 只记账；enforce 证据失败整批拒）
    evidenceMode: Literal["off", "shadow", "enforce"] = "shadow"


@router.post("/ontology/pipeline/run")
async def runOntologyPipeline(
    body: PipelineRunRequest, request: Request,
    current_user: Dict = Depends(get_current_user_or_service),
):
    """本体构建流水线（B6，管理员）：一批变更单事务式成版。

    ① 候选事实先全部 dry-run（复用 B2 校验路径），任一 violation 整批拒绝、
    零落盘（400 带 rejections）；② 依次应用术语 upsert 与规则登记（只登记不
    触发求值，应用中途失败整批回滚）；③ 写一行 `knowledge_baselines` 快照
    （scope=ontology_pipeline，复用既有表）作为发布点。返回
    `{baselineId, applied, summary}`。
    """
    _requireAdmin(current_user)
    from neurova.knowledge.ontology.pipeline import OntologyPipeline

    store, registry, engine = _ontologyParts()
    pipeline = OntologyPipeline(store, registry=registry, engine=engine)
    try:
        result = pipeline.run(
            agentId=str(body.agentId or "").strip(),
            tenantId=str(body.tenantId or "").strip() or _tenantOf(current_user),
            termUpserts=[spec.model_dump() for spec in body.termUpserts],
            ruleRegistrations=[spec.model_dump() for spec in body.ruleRegistrations],
            factCandidates=[spec.model_dump() for spec in body.factCandidates],
            createdBy=str(current_user.get("user_id") or ""),
            reason=str(body.reason or ""),
            evidenceMode=str(body.evidenceMode),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not result.get("accepted"):
        detail = {"message": str(result.get("summary") or "本体流水线整批拒绝"),
                  "rejections": result.get("rejections") or []}
        if "evidence" in result:
            detail["evidence"] = result["evidence"]
        raise HTTPException(status_code=400, detail=detail)
    activityId = _landActivity(
        store, "ontology_pipeline_run", current_user, "run",
        {"baseline_id": result["baselineId"], **result["applied"]}, body.reason)
    return {"code": 0, "message": "success",
            "data": {**result, "activity_id": activityId}}


@router.get("/ontology/pipeline/diff")
async def getOntologyPipelineDiff(
    request: Request,
    fromBaseline: str = Query(..., description="起始基线 id（ontology_pipeline）"),
    toBaseline: str = Query("", description="目标基线 id；缺省对比当前实况"),
    current_user: Dict = Depends(get_current_user_or_service),
):
    """两基线（或基线↔当前实况）之间 terms/rules 差异（B6，只读）。"""
    from neurova.knowledge.ontology.pipeline import OntologyPipeline

    store, registry, engine = _ontologyParts()
    pipeline = OntologyPipeline(store, registry=registry, engine=engine)
    try:
        report = pipeline.diff(
            fromBaselineId=fromBaseline,
            toBaselineId=str(toBaseline or "").strip() or None)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"code": 0, "message": "success", "data": report}


class PipelineRollbackRequest(BaseModel):
    toBaselineId: str
    reason: str = ""


@router.post("/ontology/pipeline/rollback")
async def rollbackOntologyPipeline(
    body: PipelineRollbackRequest, request: Request,
    current_user: Dict = Depends(get_current_user_or_service),
):
    """回滚到基线（B12 L8，管理员）：terms/rules/shapes 逐字恢复＋审计＋推导撤销。"""
    _requireAdmin(current_user)
    from neurova.knowledge.ontology.pipeline import OntologyPipeline

    store, registry, engine = _ontologyParts()
    pipeline = OntologyPipeline(store, registry=registry, engine=engine)
    try:
        result = pipeline.rollback(
            toBaselineId=str(body.toBaselineId or "").strip(),
            tenantId=_tenantOf(current_user),
            actor=str(current_user.get("user_id") or ""))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    activityId = _landActivity(
        store, "ontology_pipeline_rollback", current_user, "rollback",
        {"baseline_id": body.toBaselineId, **result}, body.reason)
    return {"code": 0, "message": "success",
            "data": {**result, "activity_id": activityId}}
