# -*- coding: utf-8 -*-
"""本体图导出/工件/导入/社区端点（T6 第四刀自 knowledge_ontology.py 迁出）。

四类图序列化导出、SPARQL、工件读/验、RDF 导入、溯因与社区查询/检测；
本模块只依赖 `knowledge_ontology_common` 与下层 knowledge 包，不反向
import 主模块（由拆分契约测试反证）。子路由由主模块 include。
"""

import asyncio
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response

from neurova.api.auth import get_current_user_or_service
from neurova.api.deps import require_admin
from neurova.api.endpoints.knowledge_ontology_common import (
    _ontologyParts,
    _requireAdmin,
    _tenantOf,
)

router = APIRouter()


@router.get("/ontology/export.graphml")
async def export_ontology_graphml(
    request: Request,
    current_user: Dict = Depends(get_current_user_or_service),
    agent_id: Optional[str] = Query(default=None),
):
    """W11：GraphML 导出（管理员）——与既有五格式同族，确定性序列化。"""
    _requireAdmin(current_user)
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.export.graph_exchange import exportGraphML

    text = exportGraphML(get_knowledge_fact_store(),
                         tenantId=_tenantOf(current_user), agentId=agent_id)
    return Response(content=text, media_type="application/graphml+xml; charset=utf-8")


@router.get("/ontology/export.gexf")
async def export_ontology_gexf(
    request: Request,
    current_user: Dict = Depends(get_current_user_or_service),
    agent_id: Optional[str] = Query(default=None),
):
    """W11：GEXF 导出（管理员）。"""
    _requireAdmin(current_user)
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.export.graph_exchange import exportGexf

    text = exportGexf(get_knowledge_fact_store(),
                      tenantId=_tenantOf(current_user), agentId=agent_id)
    return Response(content=text, media_type="application/gexf+xml; charset=utf-8")


@router.get("/ontology/export.cypher")
async def export_ontology_cypher(
    request: Request,
    current_user: Dict = Depends(get_current_user_or_service),
    agent_id: Optional[str] = Query(default=None),
):
    """W11：Cypher dump 导出（管理员，外部图库自行导入）。"""
    _requireAdmin(current_user)
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.export.graph_exchange import exportCypher

    text = exportCypher(get_knowledge_fact_store(),
                        tenantId=_tenantOf(current_user), agentId=agent_id)
    return Response(content=text, media_type="text/plain; charset=utf-8")


@router.get("/ontology/export.csv")
async def export_ontology_csv(
    request: Request,
    current_user: Dict = Depends(get_current_user_or_service),
    agent_id: Optional[str] = Query(default=None),
):
    """W11：CSV 节点/边导出（管理员）。"""
    _requireAdmin(current_user)
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.export.graph_exchange import exportCsv

    text = exportCsv(get_knowledge_fact_store(),
                     tenantId=_tenantOf(current_user), agentId=agent_id)
    return Response(content=text, media_type="text/csv; charset=utf-8")


@router.post("/ontology/sparql")
async def run_ontology_sparql(
    body: Dict[str, Any],
    current_user: Dict = Depends(get_current_user_or_service),
):
    """W9：SPARQL 只读查询（登录可读；rdflib 未装显式 501 not_supported）。

    AK-1：请求体可选 `diagnostics`（默认 True，只增响应 `diagnostics` 字段）
    与 `strict`（默认 False，error 级 finding 走 400）。OC-3：可选
    `include_metadata`（默认 False）发射事实元数据 reification 块。只读。"""
    from neurova.knowledge.ontology.sparql_query import (
        SparqlNotSupported,
        runSparqlQuery,
    )

    store, _registry, _engine = _ontologyParts()
    try:
        result = runSparqlQuery(
            store, str(body.get("query") or ""),
            agentId=str(current_user.get("agent_id") or "default"),
            tenantId=_tenantOf(current_user),
            diagnostics=bool(body.get("diagnostics", True)),
            strict=bool(body.get("strict", False)),
            includeMetadata=bool(body.get("include_metadata", False)))
    except SparqlNotSupported as exc:
        raise HTTPException(status_code=501, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"code": 0, "data": result, "request_id": ""}


@router.get("/ontology/artifacts")
async def list_ontology_artifacts(
    kind: Optional[str] = Query(default=None, description="工件种类闭集过滤"),
    limit: int = Query(default=100, ge=1, le=500),
    current_user: Dict = Depends(get_current_user_or_service),
):
    """C2：工件清单（元数据＋SHA-256 引用，不含字节）——按哈希引用的读数面。"""
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.artifact_store import listArtifacts

    rows = listArtifacts(get_knowledge_fact_store(), kind=kind,
                         tenantId=_tenantOf(current_user), limit=limit)
    return {"code": 0, "data": rows, "request_id": ""}


@router.get("/ontology/artifacts/{sha256}/content")
async def get_ontology_artifact_content(
    sha256: str = Path(..., description="工件 SHA-256（内容地址）"),
    current_user: Dict = Depends(get_current_user_or_service),
):
    """C1/C2：按哈希读工件原始字节（读时校验——损坏显式 500，不静默换字）。"""
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.artifact_store import getArtifact

    content = getArtifact(get_knowledge_fact_store(), sha256,
                          tenantId=_tenantOf(current_user))
    if content is None:
        raise HTTPException(status_code=404, detail=f"工件未登记: {sha256[:16]}")
    return Response(content=content, media_type="application/octet-stream",
                    headers={"X-Artifact-Sha256": sha256})


@router.get("/ontology/artifacts/{sha256}/verify")
async def verify_ontology_artifact(
    sha256: str = Path(...),
    current_user: Dict = Depends(get_current_user_or_service),
):
    """C2：工件完整性核验（ok/drift/missing）——读数不是修复。"""
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.artifact_store import verifyArtifact

    return {"code": 0, "data": verifyArtifact(get_knowledge_fact_store(), sha256,
                                                 tenantId=_tenantOf(current_user)),
            "request_id": ""}


@router.get("/ontology/import-artifact/latest")
async def get_latest_import_artifact(
    current_user: Dict = Depends(get_current_user_or_service),
    agent_id: Optional[str] = Query(default=None),
):
    """C1 字节级往返读数面：最近一次 RDF/XML 导入的原始字节（逐字节原样）。"""
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.artifact_store import latestArtifact

    store = get_knowledge_fact_store()
    tenant = _tenantOf(current_user)
    latest = (latestArtifact(store, "rdf_import", tenantId=tenant, agentId=agent_id or "")
              if agent_id else None) or latestArtifact(store, "rdf_import", tenantId=tenant)
    if latest is None:
        raise HTTPException(status_code=404, detail="尚无 RDF/XML 导入工件")
    return Response(content=latest["content"], media_type="application/octet-stream",
                    headers={"X-Original-Import-Sha256": latest["sha256"]})


@router.post("/ontology/import-rdf")
async def import_ontology_rdf(
    request: Request,
    current_user: Dict = Depends(require_admin()),
):
    """C1：RDF/XML 导入（管理员，inert 姿态——不执行 SHACL/OWL；原始字节保留）。
    DOCTYPE/ENTITY 拒／资源上限超限拒／rdflib 未装 501。"""
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.rdf_import import (
        RdfImportLimitError,
        RdfImportNotSupported,
        RdfImportSecurityError,
        importRdfXml,
    )

    body = await request.body()
    store = get_knowledge_fact_store()
    try:
        result = importRdfXml(body, agentId=str(current_user.get("agent_id") or "default"),
                              tenantId=_tenantOf(current_user))
    except RdfImportSecurityError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RdfImportLimitError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RdfImportNotSupported as exc:
        raise HTTPException(status_code=501, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    # C1：原始字节进不可变工件存储（content-addressed，write-once）
    from neurova.knowledge.ontology.artifact_store import putArtifact

    artifact = putArtifact(store, "rdf_import", result.original_bytes,
                           sourceRef="import-rdf", tenantId=_tenantOf(current_user),
                           agentId=str(current_user.get("agent_id") or "default"))
    return {
        "code": 0,
        "data": {
            "triple_count": result.triple_count,
            "inert": result.inert,
            "unsupported_count": len(result.unsupported),
            "unsupported": result.unsupported[:20],
            "original_bytes": len(result.original_bytes),
            "sha256": result.sha256,
            "artifact_sha256": artifact["sha256"],
            "artifact_created": artifact["created"],
        },
        "request_id": "",
    }


@router.get("/ontology/imports/{sha256}/preview")
async def preview_ontology_rdf_import(
    sha256: str = Path(...),
    current_user: Dict = Depends(require_admin()),
):
    """OC-5：RDF/XML 导入只读预览（管理员，按租户隔离，inert 姿态不改任何业务表）。

    重新解析不可变工件并按 OWL/SHACL/谓词/命名空间分类摘要；跨租户/不存在统一 404。
    """
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.artifact_store import getArtifactForTenant
    from neurova.knowledge.ontology.rdf_import import (
        RdfImportLimitError,
        RdfImportNotSupported,
        RdfImportSecurityError,
        importRdfXml,
        summarizeRdfImport,
    )

    store = get_knowledge_fact_store()
    tenant = _tenantOf(current_user)
    try:
        content = getArtifactForTenant(store, sha256, tenant, kind="rdf_import")
    except ValueError as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    if content is None:
        raise HTTPException(status_code=404, detail="导入工件不存在: %s" % sha256[:16])
    try:
        result = importRdfXml(
            content, agentId=str(current_user.get("agent_id") or "default"),
            tenantId=tenant)
    except RdfImportSecurityError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RdfImportLimitError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RdfImportNotSupported as exc:
        raise HTTPException(status_code=501, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    summary = summarizeRdfImport(result)
    summary["sha256"] = result.sha256
    summary["artifact_kind"] = "rdf_import"
    return {"code": 0, "message": "success", "data": summary, "request_id": ""}


@router.post("/ontology/abduce")
async def run_ontology_abduce(
    body: Dict[str, Any],
    current_user: Dict = Depends(get_current_user_or_service),
):
    """W9：溯因反向搜索（登录可读，只读零写）。"""
    from neurova.knowledge.ontology.abduction import explainGoal

    store, _registry, _engine = _ontologyParts()
    result = explainGoal(store,
                         subjectLabel=str(body.get("subject_label") or ""),
                         predicate=str(body.get("predicate") or ""),
                         objectTerm=str(body.get("object_term") or ""),
                         agentId=str(current_user.get("agent_id") or "default"),
                         tenantId=_tenantOf(current_user))
    return {"code": 0, "data": result, "request_id": ""}


@router.post("/ontology/community-search")
async def search_ontology_community(
    body: Dict[str, Any],
    current_user: Dict = Depends(get_current_user_or_service),
):
    """W8：社区检索（登录可读）——global/drift 两种模式。"""
    from neurova.knowledge.community_graph import (
        communityDriftSearch,
        communityGlobalSearch,
    )

    store, _registry, _engine = _ontologyParts()
    agentId = str(current_user.get("agent_id") or "default")
    tenant = _tenantOf(current_user)
    query = str(body.get("query") or "")
    mode = str(body.get("mode") or "global")
    limit = int(body.get("limit") or 5)
    if mode == "global":
        hits = communityGlobalSearch(store, query, agentId=agentId,
                                     tenantId=tenant, limit=limit)
    elif mode == "drift":
        hits = communityDriftSearch(store, query, agentId=agentId,
                                    tenantId=tenant, limit=limit)
    else:
        raise HTTPException(status_code=400, detail="mode 只支持 global|drift")
    return {"code": 0, "data": hits, "request_id": ""}


@router.post("/ontology/communities/detect")
async def detect_ontology_communities(
    current_user: Dict = Depends(require_admin()),
):
    """W8：社区检测手动触发（管理员）——标签传播＋持久化，返回社区行清单。

    检测缺省 off（读数面只出不进），本端点是唯一手动入口；摄取后增量另计。

    P2-14：改走 `rebuildIfDrifted(driftThreshold=1.0)` 的替换式落库（同事务
    先删该 (tenant, level) 旧行再插新行）——旧 `detect()` 每次用全新
    community_id 落行、旧行不清，管理员多次点击即同批节点存多套 community_id，
    社区读数与 global/drift 检索被重复污染。阈值取 1.0＝"首建或结构全换才
    重建，否则如实返回现况"：本端点是**幂等快照入口**，增量漂移维护走
    `/communities/refresh`（阈值 0.3）。响应仍是社区行清单（与旧契约同形，
    GraphWorkbench 的 detect→list 链不变）。
    """
    from neurova.knowledge.community_graph import CommunityGraphBuilder

    store, _registry, _engine = _ontologyParts()
    builder = CommunityGraphBuilder(store, agentId=str(current_user.get("agent_id") or "default"),
                                    tenantId=_tenantOf(current_user))
    # P3-4：标签传播是同步 CPU 计算，放线程池执行——不阻塞事件循环
    #（只包计算，不改算法）。
    await asyncio.to_thread(builder.rebuildIfDrifted, driftThreshold=1.0)
    return {"code": 0, "data": builder.loadCommunities(), "request_id": ""}


@router.post("/ontology/communities/refresh")
async def refresh_ontology_communities(
    current_user: Dict = Depends(require_admin()),
):
    """社区图增量维护（C5，管理员）：漂移超阈值才全量替换（同事务先删后插，
    不累积重复行）。返回 `{"refreshed", "drift", "communities"}` 读数。"""
    from neurova.knowledge.community_graph import CommunityGraphBuilder

    store, _registry, _engine = _ontologyParts()
    report = CommunityGraphBuilder(
        store, agentId=str(current_user.get("agent_id") or "default"),
        tenantId=_tenantOf(current_user)).rebuildIfDrifted()
    return {"code": 0, "data": report, "request_id": ""}


@router.get("/ontology/communities")
async def list_ontology_communities(
    current_user: Dict = Depends(get_current_user_or_service),
):
    """W8：社区读数（登录可读；检测手动触发/摄取后增量，缺省 off）。"""
    from neurova.knowledge.community_graph import CommunityGraphBuilder

    store, _registry, _engine = _ontologyParts()
    rows = CommunityGraphBuilder(store, agentId=str(current_user.get("agent_id") or "default"),
                                 tenantId=_tenantOf(current_user)).loadCommunities()
    return {"code": 0, "data": rows, "request_id": ""}
