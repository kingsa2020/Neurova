# -*- coding: utf-8 -*-
"""本体读面端点（T6 第九刀自 knowledge_ontology.py 迁出）。

schema 投影（`ontologySchemaData`/`_termsView`/`_schemaVersion`）、事件读面、
术语列表、schema/质量读数与五种 RDF 序列化导出；本模块只依赖
`knowledge_ontology_common` 与下层 knowledge 包，不反向 import 主模块
（由拆分契约测试反证）。主模块保留 `ontologySchemaData` 再导出。
"""

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from neurova.api.auth import get_current_user_or_service
from neurova.api.endpoints.knowledge_ontology_common import (
    _ontologyParts,
    _requireAdmin,
    _tenantOf,
)

router = APIRouter()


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


@router.get("/ontology/terms/{term_id}/derived")
async def get_ontology_term_derived(
    term_id: str,
    current_user: Dict = Depends(get_current_user_or_service),
):
    """AK-2 术语派生属性只读视图：祖先/子孙（传递闭包）/域值域/关系特征。

    与注册表 `derivedAttributes()` 单源；未登记 404（诚实拒绝，不造空图）。"""
    _store, registry, _engine = _ontologyParts()
    view = registry.derivedAttributes(term_id, tenantId=_tenantOf(current_user))
    if view is None:
        raise HTTPException(status_code=404, detail="术语未登记: %s" % term_id)
    return {"code": 0, "message": "success", "data": view}


class RelaxedQueryRequest(BaseModel):
    predicate_term_id: str = ""
    concept_term_id: str = ""
    subject_key: str = ""
    max_steps: int = Field(default=3, ge=0, le=3)


@router.post("/ontology/query/relaxed")
async def query_ontology_relaxed(
    body: RelaxedQueryRequest,
    current_user: Dict = Depends(get_current_user_or_service),
):
    """AK-3 精确查无结果时的松弛阶梯（只读）：GEN 父链/子孙 + SIB 兄弟。

    显式调用才执行（既有查询不自动回落）；每步带 kind/from/to/similarity/hit。"""
    from neurova.knowledge.ontology.query_relaxation import relaxFactQuery

    store, _registry, _engine = _ontologyParts()
    try:
        result = relaxFactQuery(
            store, agentId=str(current_user.get("agent_id") or "default"),
            tenantId=_tenantOf(current_user),
            predicateTermId=body.predicate_term_id,
            conceptTermId=body.concept_term_id,
            subjectKey=body.subject_key,
            maxSteps=body.max_steps)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"code": 0, "message": "success", "data": result}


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


@router.get("/ontology/conflict-advice")
async def getConflictAdvice(
    subject_key: str = Query(..., min_length=1),
    predicate_term_id: str = Query(..., min_length=1),
    strategy: Optional[str] = Query(
        default=None,
        description="消解策略闭集；缺省按置信/票数自动选择，证据不足升级人工",
    ),
    current_user: Dict = Depends(get_current_user_or_service),
):
    """同 (主体, 谓词) 多源冲突的**只读**消解建议（U6）。

    事实源 `ontology/conflict_advice.py::adviseConflict`：不写表、不取代事实；
    真正落裁决仍归 `conflict_judge` / 人工处置面。租户取登录态，调用方不能自报。
    """
    from neurova.knowledge.ontology.conflict_advice import adviseConflict

    store, _registry, _engine = _ontologyParts()
    try:
        advice = adviseConflict(
            store, _tenantOf(current_user), subject_key, predicate_term_id,
            strategy=strategy)
    except ValueError as exc:  # 策略不在闭集
        raise HTTPException(status_code=400, detail=str(exc))
    return {"code": 0, "message": "success", "data": advice}


@router.get("/ontology/temporal-relations")
async def listTemporalRelations(
    fact_ids: str = Query(..., min_length=1,
                          description="逗号分隔的事实 id（2..50 条）"),
    current_user: Dict = Depends(get_current_user_or_service),
):
    """时效事实两两 Allen 关系（U4，只读）。

    事实源 `ontology/temporal_algebra.py::relationsForFacts`（13 关系闭集）；
    端点只做取行 + 租户过滤，不生成派生事实。端点缺失有效期的配对不产出结果。
    """
    from neurova.knowledge.ontology.temporal_algebra import relationsForFacts

    ids = [part.strip() for part in str(fact_ids or "").split(",") if part.strip()]
    if len(ids) < 2:
        raise HTTPException(status_code=422, detail="fact_ids 至少需要 2 个事实 id")
    if len(ids) > 50:
        raise HTTPException(status_code=422, detail="fact_ids 最多 50 个事实 id")
    store, _registry, _engine = _ontologyParts()
    tenant = _tenantOf(current_user)
    facts = [f for f in store.factsByIds(ids)
             if str(f.get("tenant_id") or "default") == tenant]
    return {"code": 0, "message": "success", "data": {
        "relations": relationsForFacts(facts),
        "facts": [{"factId": f.get("fact_id"),
                   "validFrom": f.get("valid_from"),
                   "validUntil": f.get("valid_until")} for f in facts],
    }}


class OntologyRecommendRequest(BaseModel):
    """反馈文本 → 偏好约束 → 产品推荐（B-L-F F-1/F-2 的只读消费口）。"""

    feedback_text: str = ""
    customer_id: str = ""
    products: List[Dict[str, Any]] = Field(default_factory=list)


@router.post("/ontology/recommend")
async def recommendFromFeedback(
    body: OntologyRecommendRequest,
    current_user: Dict = Depends(get_current_user_or_service),
):
    """从客户反馈文本抽取偏好约束，按约束推理给产品推荐（确定性、零 ML）。

    事实源：`preference_extractor.extractPreferences`（反馈→Constraint）与
    `recommender.OntologyRecommender`（硬过滤→软排序→理由）。无写路径。
    """
    from neurova.knowledge.ontology.preference_extractor import extractPreferences
    from neurova.knowledge.ontology.recommender import (
        CustomerPreferenceProfile,
        OntologyRecommender,
        ProductFact,
    )

    constraints = extractPreferences(body.feedback_text)
    profile = CustomerPreferenceProfile(
        customerId=str(body.customer_id or "anonymous"),
        hardConstraints=[c for c in constraints if c.priority == "hard"],
        softPreferences=[c for c in constraints if c.priority == "soft"],
    )
    products = [
        ProductFact(
            productId=str(item.get("product_id") or ""),
            attributes={
                str(key): str(value)
                for key, value in dict(item.get("attributes") or {}).items()
            },
        )
        for item in body.products
        if isinstance(item, dict)
    ]
    recommendations = OntologyRecommender().recommend(profile, products)
    return {"code": 0, "message": "success", "data": {
        "preferences": [
            {"attribute": c.attribute, "operator": c.operator,
             "value": c.value, "priority": c.priority}
            for c in constraints
        ],
        "recommendations": [
            {"productId": r.productId, "score": r.score, "rank": r.rank,
             "matchedConstraints": r.matchedConstraints,
             "violatedSoftPreferences": r.violatedSoftPreferences,
             "rationale": r.rationale}
            for r in recommendations
        ],
    }}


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
