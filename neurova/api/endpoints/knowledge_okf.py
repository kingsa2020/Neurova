# -*- coding: utf-8 -*-
"""UO-8：OKF v0.2 bundle 互操作 REST 面（导出登录可读；导入仅管理员且缺省 dry-run）。

独立叶子（尺寸纪律）：只转交 `okf.py` 转换/校验单源；挂载走 `knowledge.py` 聚合器。
"""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from neurova.api.auth import get_current_user_or_service
from neurova.core.tenant_scope import resolve_tenant

router = APIRouter()


class OkfImportRequest(BaseModel):
    bundle: Any = None
    apply: bool = False
    reason: str = ""


def _tenantOf(current_user: Dict[str, Any]) -> str:
    return resolve_tenant(current_user)


def _requireAdmin(current_user: Dict[str, Any]) -> None:
    if str(current_user.get("role") or "") != "admin":
        raise HTTPException(status_code=403,
                            detail="OKF 导入是治理动作，仅管理员可执行")


@router.get("/ontology/export.okf")
async def exportOkf(
    current_user: Dict[str, Any] = Depends(get_current_user_or_service),
):
    """导出 OKF v0.2 bundle（登录可读）：`{okf_version, files: {路径: 文本}}`。"""
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.okf import (
        OKF_BUNDLE_FORMAT,
        OKF_VERSION,
        exportOkfBundle,
    )

    files = exportOkfBundle(get_knowledge_fact_store(), _tenantOf(current_user))
    return {"code": 0, "message": "success",
            "data": {"bundle_format": OKF_BUNDLE_FORMAT, "okf_version": OKF_VERSION,
                     "files": files}}


@router.post("/ontology/import-okf")
async def importOkf(
    body: OkfImportRequest,
    current_user: Dict[str, Any] = Depends(get_current_user_or_service),
):
    """导入 OKF bundle（仅管理员）：缺省 dry-run 零落库，apply=true 整批成版。"""
    _requireAdmin(current_user)
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.okf import importOkfBundle

    try:
        result = importOkfBundle(
            get_knowledge_fact_store(), body.bundle,
            tenantId=_tenantOf(current_user), apply=bool(body.apply),
            createdBy=str(current_user.get("user_id") or ""),
            reason=str(body.reason or ""))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"code": 0, "message": "success", "data": result}
