# -*- coding: utf-8 -*-
"""Ossie 风格语义模型互操作 REST 面（P2-4，2026-11-15）。

独立叶子（尺寸纪律），挂载走 `knowledge.py` 聚合器。
导出登录可读（与 export.* 家族同门）；导入是治理动作（仅管理员），
**缺省 dry-run 零落库**，apply=true 才经本体流水线整批成版。
"""

from __future__ import annotations

from typing import Any, Dict, Literal

import yaml
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field

from neurova.api.auth import get_current_user_or_service
from neurova.core.tenant_scope import resolve_tenant

router = APIRouter()


class OssieImportRequest(BaseModel):
    document: str = Field(min_length=1, description="YAML 文档原文")
    apply: bool = False
    reason: str = ""


def _tenantOf(current_user: Dict[str, Any]) -> str:
    return resolve_tenant(current_user)


def _requireAdmin(current_user: Dict[str, Any]) -> None:
    if str(current_user.get("role") or "") != "admin":
        raise HTTPException(status_code=403,
                            detail="语义模型导入是治理动作，仅管理员可执行")


@router.get("/ontology/export.ossie.yaml")
async def exportOssieYaml(
    profile: Literal["native", "ossie"] = Query(
        default="native",
        description="native=本仓风格语义模型；ossie=Apache Ossie ontology 规范文档"),
    current_user: Dict[str, Any] = Depends(get_current_user_or_service),
):
    """导出语义模型文档（登录可读）。

    - `profile=native`（缺省）：术语/规则/形状一份 YAML（neurova-ontology-ossie/1）；
    - `profile=ossie`：Apache Ossie ontology 规范文档（0.3.0.dev0 形状，扩展进
      annotations.neurova）。
    """
    from neurova.knowledge.foundation import get_knowledge_fact_store

    store = get_knowledge_fact_store()
    tenant = _tenantOf(current_user)
    if profile == "ossie":
        from neurova.knowledge.ontology.ossie_official import exportOssieOntology

        document = exportOssieOntology(store, tenant)
    else:
        from neurova.knowledge.ontology.ossie import exportOssie

        document = exportOssie(store, tenant)
    body = yaml.safe_dump(document, allow_unicode=True, sort_keys=False)
    return Response(content=body, media_type="application/yaml")


@router.post("/ontology/import-ossie")
async def importOssieYaml(
    body: OssieImportRequest,
    current_user: Dict[str, Any] = Depends(get_current_user_or_service),
):
    """导入语义模型文档（仅管理员）：缺省 dry-run，apply=true 整批成版。

    自动识别两种文档：`semantic_layer` 原生风格，或顶层 `concepts` 的 Apache Ossie
    ontology 规范文档；错误显式 400。
    """
    _requireAdmin(current_user)
    from neurova.knowledge.foundation import get_knowledge_fact_store

    store = get_knowledge_fact_store()
    tenant = _tenantOf(current_user)
    try:
        parsed = yaml.safe_load(body.document)
    except yaml.YAMLError as exc:
        raise HTTPException(status_code=400, detail="YAML 解析失败: %s" % exc)
    try:
        if isinstance(parsed, dict) and "semantic_layer" not in parsed \
                and isinstance(parsed.get("concepts"), list):
            from neurova.knowledge.ontology.ossie_official import importOssieOntology

            result = importOssieOntology(
                store, parsed, tenantId=tenant, apply=body.apply,
                createdBy=str(current_user.get("user_id") or ""),
                reason=body.reason)
        else:
            from neurova.knowledge.ontology.ossie import importOssie

            result = importOssie(
                store, body.document, tenantId=tenant, apply=body.apply,
                createdBy=str(current_user.get("user_id") or ""),
                reason=body.reason)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"code": 0, "message": "success", "data": result}
