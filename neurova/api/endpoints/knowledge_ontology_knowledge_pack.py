# -*- coding: utf-8 -*-
"""知识包端点（AH-9 P1–P4；T6 第三刀自 knowledge_ontology.py 迁出）。

校验/导出/导入/验证四个端点与 pack 专属 helper 不再占用主端点模块；
本模块只依赖 `knowledge_ontology_common` 与下层 knowledge 包，不反向
import 主模块（由拆分契约测试反证）。子路由由主模块 include。
"""

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from neurova.api.auth import get_current_user_or_service
from neurova.core.logger import get_logger
from neurova.api.endpoints.knowledge_ontology_common import (
    _actorOf,
    _ontologyParts,
    _requireAdmin,
    _tenantOf,
)

logger = get_logger(__name__)
router = APIRouter()


@router.post("/ontology/knowledge-pack/validate")
async def validate_knowledge_pack(
    request: Request,
    current_user: Dict = Depends(get_current_user_or_service),
):
    """AH-9 P1：知识包格式/闭集/摘要/限额校验（admin；有界读取）。"""
    from neurova.knowledge.ontology.knowledge_pack import (
        PackTooLarge,
        PackValidationError,
        readBoundedAsync,
        validatePackBytes,
    )

    _requireAdmin(current_user)
    _requireKnowledgePack("read")
    try:
        data = await readBoundedAsync(request.stream())
    except PackTooLarge as exc:
        raise HTTPException(status_code=413, detail=str(exc))
    try:
        report = validatePackBytes(data)
    except PackValidationError as exc:
        from neurova.core.metrics import get_metrics

        get_metrics().record_knowledge_pack_rejected(str(exc))
        raise HTTPException(status_code=400, detail=str(exc))
    return {"code": 0, "message": "success", "data": report}


@router.get("/ontology/knowledge-pack/export")
async def export_knowledge_pack(
    agent_id: str = Query(..., min_length=1),
    pack_id: str = Query(..., min_length=1),
    pack_version: str = Query(..., min_length=1),
    format_version: int = Query(1),
    tenant_id: str = Query(""),
    current_user: Dict = Depends(get_current_user_or_service),
):
    """AH-9 P2：按登录租户导出知识包（admin；跨租户留审计活动）。"""
    import json

    from neurova.knowledge.ontology.knowledge_pack import PackValidationError
    from neurova.knowledge.ontology.knowledge_pack_export import buildKnowledgePack

    _requireAdmin(current_user)
    _requireKnowledgePack("read")
    ownTenant = _tenantOf(current_user)
    targetTenant = str(tenant_id or "").strip() or ownTenant
    store, registry, _engine = _ontologyParts()
    schemaVersion = int(store._conn.execute("PRAGMA user_version").fetchone()[0])
    try:
        pack, stats = buildKnowledgePack(
            store, registry, tenantId=targetTenant, agentId=agent_id,
            packId=pack_id, packVersion=pack_version,
            formatVersion=int(format_version), schemaVersion=schemaVersion)
    except PackValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    body = json.dumps(pack, ensure_ascii=False, indent=2).encode("utf-8")
    store.insertActivity(
        "knowledge_pack_export",
        inputs={"pack_id": pack_id, "pack_version": pack_version,
                "format_version": int(format_version), "agent_id": agent_id,
                "target_tenant": targetTenant, "cross_tenant": targetTenant != ownTenant,
                "content_digest": pack["inventory"]["digest"],
                "stats": stats},
        basis="ah9-p2-export", toolVersion="knowledge-pack",
        tenantId=targetTenant)
    from neurova.core.metrics import get_metrics

    get_metrics().record_knowledge_pack_export()
    filename = "%s-%s.json" % (pack_id, pack_version)
    return Response(
        content=body, media_type="application/json",
        headers={
            "Content-Disposition": 'attachment; filename="%s"' % filename,
            "X-Knowledge-Pack-Digest": pack["inventory"]["digest"],
            "X-Knowledge-Pack-Stats": json.dumps(stats, ensure_ascii=False),
        })


@router.post("/ontology/knowledge-pack/import")
async def import_knowledge_pack(
    request: Request,
    current_user: Dict = Depends(get_current_user_or_service),
):
    """AH-9 P3：导入知识包（admin；目标租户/agent 显式，跨租户需精确映射）。

    请求体为信封 `{"pack": {...}, "targetTenantId": "...", "targetAgentId": "...",
    "tenantMapping": {"from": "...", "to": "..."}}`；20MB 有界读取。
    """
    import json

    from neurova.knowledge.ontology.knowledge_pack import (
        PackTooLarge, PackValidationError, readBoundedAsync,
    )
    from neurova.knowledge.ontology.knowledge_pack_import import importKnowledgePack

    _requireAdmin(current_user)
    _requireKnowledgePack("import")
    ownTenant = _tenantOf(current_user)
    store, _registry, _engine = _ontologyParts()
    try:
        data = await readBoundedAsync(request.stream())
    except PackTooLarge as exc:
        raise HTTPException(status_code=413, detail=str(exc))
    try:
        body = json.loads(data.decode("utf-8"))
        if not isinstance(body, dict) or not isinstance(body.get("pack"), dict):
            raise PackValidationError("invalid_pack_envelope")
        targetTenant = str(body.get("targetTenantId") or "").strip()
        targetAgent = str(body.get("targetAgentId") or "").strip()
        mapping = body.get("tenantMapping")
        if mapping is not None and not isinstance(mapping, dict):
            raise PackValidationError("tenant_mapping_invalid")
        receipt = importKnowledgePack(
            store, body["pack"], targetTenantId=targetTenant,
            targetAgentId=targetAgent, tenantMapping=mapping,
            dropScopeFn=_dropKnowledgePackScope,
            actorId=_actorOf(current_user))
    except PackTooLarge as exc:
        raise HTTPException(status_code=413, detail=str(exc))
    except (PackValidationError, ValueError, json.JSONDecodeError) as exc:
        from neurova.core.metrics import get_metrics

        get_metrics().record_knowledge_pack_rejected(str(exc))
        raise HTTPException(status_code=400, detail=str(exc))
    store.insertActivity(
        "knowledge_pack_import",
        inputs={"pack_id": body["pack"].get("packId"),
                "pack_version": body["pack"].get("packVersion"),
                "target_tenant": targetTenant, "target_agent": targetAgent,
                "source_tenant": (body["pack"].get("inventory") or {}).get("tenantId"),
                "cross_tenant": targetTenant != ownTenant,
                "remapped": receipt.get("remapped", False),
                "content_digest": receipt.get("contentDigest"),
                "stats": receipt},
        basis="ah9-p3-import", toolVersion="knowledge-pack",
        tenantId=targetTenant)
    from neurova.core.metrics import get_metrics

    get_metrics().record_knowledge_pack_import(receipt, len(data))
    if targetTenant != ownTenant or receipt.get("remapped"):
        _auditPackImport(request, current_user, targetTenant, targetAgent,
                         body["pack"], receipt)
    return {"code": 0, "message": "success", "data": receipt}


def _auditPackImport(request: Request, current_user: Dict[str, Any],
                     targetTenant: str, targetAgent: str,
                     pack: Dict[str, Any], receipt: Dict[str, Any]) -> None:
    """跨租户导入落安全审计（fail-open：审计写失败只告警，不回滚已提交导入）。"""
    try:
        from neurova.security.audit_logger import (
            AuditEventType, AuditLogEntry, AuditSeverity, get_audit_logger,
        )

        get_audit_logger().log(AuditLogEntry(
            event_type=AuditEventType.SECURITY_EVENT,
            severity=AuditSeverity.HIGH,
            user_id=str(current_user.get("user_id") or ""),
            action="knowledge_pack_import",
            details={
                "pack_id": pack.get("packId"),
                "pack_version": pack.get("packVersion"),
                "source_tenant": (pack.get("inventory") or {}).get("tenantId"),
                "target_tenant": targetTenant,
                "target_agent": targetAgent,
                "remapped": receipt.get("remapped", False),
                "content_digest": receipt.get("contentDigest"),
            },
            ip_address=request.client.host if request.client else "",
            resource_type="knowledge_pack",
            resource_id="%s@%s" % (pack.get("packId"), pack.get("packVersion")),
        ))
    except Exception as exc:  # noqa: BLE001 - 审计失败不阻断已提交导入
        logger.warning("knowledge_pack 导入安全审计写入失败: %s", exc)


@router.get("/ontology/knowledge-pack/verify")
async def verify_knowledge_pack(
    pack_id: str = Query(...),
    pack_version: str = Query(...),
    agent_id: str = Query(...),
    tenant_id: str = Query(""),
    current_user: Dict = Depends(get_current_user_or_service),
):
    """AH-9 P3：按 v63 registry 核对知识包内容摘要（admin）。"""
    from neurova.knowledge.ontology.knowledge_pack import (
        PackValidationError, validatePack,
    )
    from neurova.knowledge.ontology.knowledge_pack_export import buildKnowledgePack
    from neurova.knowledge.ontology.knowledge_pack_import import verifyKnowledgePack

    _requireAdmin(current_user)
    _requireKnowledgePack("read")
    own = _tenantOf(current_user)
    target = str(tenant_id or "").strip() or own
    store, registry, _engine = _ontologyParts()
    schemaVersion = int(store._conn.execute("PRAGMA user_version").fetchone()[0])
    try:
        pack, _stats = buildKnowledgePack(
            store, registry, tenantId=target, agentId=agent_id,
            packId=pack_id, packVersion=pack_version,
            formatVersion=1, schemaVersion=schemaVersion)
        validatePack(pack, requireSchemaVersion=schemaVersion)
    except (PackValidationError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    result = verifyKnowledgePack(store, tenantId=target, packId=pack_id,
                                 packVersion=pack_version, pack=pack)
    return {"code": 0, "message": "success", "data": result}


def _requireKnowledgePack(action: str) -> None:
    """D-25 门：off 全拒；export 只放只读面；full 才放导入。"""
    from neurova.knowledge.ontology.domain_pack import knowledgePackMode

    mode = knowledgePackMode()
    if mode == "off" or (action == "import" and mode != "full"):
        raise HTTPException(status_code=403, detail="knowledge_pack_disabled")


def _dropKnowledgePackScope(tenantId: str, agentId: str) -> Dict[str, int]:
    """导入后丢弃目标作用域索引分片，让检索按新事实重建（失败由导入器记告警）。"""
    from neurova.knowledge.foundation.subject_recall import get_ontology_vector_index

    index = get_ontology_vector_index()
    if index is None:
        return {"files": 0}
    return index.dropScope(tenantId, agentId)
