# -*- coding: utf-8 -*-
"""P0-2：记忆资产与 Agent Loadout REST 面（服务端身份 + ACL 单源）。

所有身份（owner/tenant/role/agent）只取自鉴权依赖返回的 `current_user`；
请求体不接受 `owner_user_id`/`tenant_id` 覆盖（多传字段被忽略，不参与授权）。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from neurova.api.agent_access import agentOwnerById, can_access_agent
from neurova.api.auth import get_current_user
from neurova.core.logger import get_logger
from neurova.core.memory_asset_store import (
    ASSET_TYPES,
    INJECTION_MODES,
    INJECTION_SUMMARY,
    VISIBILITY_PRIVATE,
    MemoryAssetError,
    actorFromUser,
    get_memory_asset_store,
)

logger = get_logger(__name__)

router = APIRouter(prefix="/memory-assets", tags=["memory-assets"])


class AssetCreateRequest(BaseModel):
    asset_type: str = Field(..., description="chat_memory | skill | wiki | code_graph")
    name: str = Field(..., min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)
    content_text: str = Field(default="", max_length=20000)
    visibility: str = Field(default=VISIBILITY_PRIVATE, description="private | team | restricted | agent")
    agent_id: str = Field(default="", description="属主 Agent（visibility=agent 时必填）")
    metadata: Dict[str, Any] = Field(default_factory=dict)


class AssetUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, max_length=200)
    description: Optional[str] = Field(default=None, max_length=4000)
    content_text: Optional[str] = Field(default=None, max_length=20000)
    visibility: Optional[str] = Field(default=None)
    metadata: Optional[Dict[str, Any]] = Field(default=None)


class AclGrantRequest(BaseModel):
    principal_type: str = Field(..., description="user | role | agent")
    principal_id: str = Field(..., min_length=1, max_length=200)
    permission: str = Field(default="read", description="read | use | admin")


class BindingRequest(BaseModel):
    agent_id: str = Field(..., min_length=1, max_length=200)
    injection_mode: str = Field(default=INJECTION_SUMMARY, description="direct | summary | tool | reference")
    priority: int = Field(default=50, ge=0, le=100)


def _actor(user: Dict[str, Any]) -> Dict[str, str]:
    try:
        return actorFromUser(user)
    except MemoryAssetError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc


def _assertAgentAccess(agentId: str, user: Dict[str, Any]) -> None:
    agent = str(agentId or "").strip()
    if not agent:
        raise HTTPException(status_code=400, detail="agent_id 不能为空")
    owner = agentOwnerById(agent)
    if not can_access_agent(
        str(user.get("user_id") or ""), str(user.get("role") or ""), owner,
    ):
        raise HTTPException(status_code=403, detail="无权访问该 Agent")


def _assetForUpdate(assetId: str, actor: Dict[str, str]) -> Dict[str, Any]:
    asset = get_memory_asset_store().getAsset(assetId, actor=actor)
    if asset is None:
        raise HTTPException(status_code=404, detail="资产不存在")
    if "admin" not in (asset.get("permissions") or []):
        raise HTTPException(status_code=403, detail="无权管理该资产")
    return asset


@router.post("", summary="创建记忆资产（owner/tenant 由服务端身份派生）")
async def create_memory_asset(
    body: AssetCreateRequest,
    user: Dict[str, Any] = Depends(get_current_user),
):
    actor = _actor(user)
    if body.asset_type not in ASSET_TYPES:
        raise HTTPException(status_code=400, detail=f"非法 asset_type: {body.asset_type}")
    if body.visibility == "agent":
        if not body.agent_id:
            raise HTTPException(status_code=400, detail="visibility=agent 需要 agent_id")
        _assertAgentAccess(body.agent_id, user)
    elif body.agent_id:
        _assertAgentAccess(body.agent_id, user)
    try:
        return get_memory_asset_store().createAsset(
            actor=actor,
            assetType=body.asset_type,
            name=body.name,
            description=body.description,
            contentText=body.content_text,
            visibility=body.visibility,
            ownerAgentId=body.agent_id,
            metadata=body.metadata,
        )
    except MemoryAssetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("", summary="列出调用方可见的记忆资产")
async def list_memory_assets(
    asset_type: str = Query(default=""),
    include_archived: bool = Query(default=False),
    user: Dict[str, Any] = Depends(get_current_user),
):
    actor = _actor(user)
    if asset_type and asset_type not in ASSET_TYPES:
        raise HTTPException(status_code=400, detail=f"非法 asset_type: {asset_type}")
    items = get_memory_asset_store().listAccessible(
        actor, assetType=asset_type, includeArchived=include_archived,
    )
    return {"items": items, "total": len(items)}


@router.get("/loadout/{agent_id}", summary="读取 Agent 固定装配的资产与渲染块")
async def get_agent_loadout(
    agent_id: str,
    user: Dict[str, Any] = Depends(get_current_user),
):
    _assertAgentAccess(agent_id, user)
    actor = _actor(user)
    store = get_memory_asset_store()
    items = store.resolveLoadout(agent_id, actor=actor)
    blocks = store.renderLoadoutBlocks(items) if items else []
    return {"agent_id": agent_id, "items": items, "blocks": blocks}


@router.get("/{asset_id}", summary="读取单条记忆资产")
async def get_memory_asset(
    asset_id: str,
    user: Dict[str, Any] = Depends(get_current_user),
):
    asset = get_memory_asset_store().getAsset(asset_id, actor=_actor(user))
    if asset is None:
        raise HTTPException(status_code=404, detail="资产不存在")
    return asset


@router.patch("/{asset_id}", summary="更新记忆资产（owner/admin）")
async def update_memory_asset(
    asset_id: str,
    body: AssetUpdateRequest,
    user: Dict[str, Any] = Depends(get_current_user),
):
    actor = _actor(user)
    _assetForUpdate(asset_id, actor)
    fields: Dict[str, Any] = {}
    if body.name is not None:
        fields["name"] = body.name
    if body.description is not None:
        fields["description"] = body.description
    if body.content_text is not None:
        fields["contentText"] = body.content_text
    if body.visibility is not None:
        fields["visibility"] = body.visibility
    if body.metadata is not None:
        fields["metadata"] = body.metadata
    try:
        return get_memory_asset_store().updateAsset(asset_id, actor=actor, **fields)
    except MemoryAssetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/{asset_id}", summary="软删除记忆资产（owner/admin）")
async def delete_memory_asset(
    asset_id: str,
    user: Dict[str, Any] = Depends(get_current_user),
):
    actor = _actor(user)
    _assetForUpdate(asset_id, actor)
    deleted = get_memory_asset_store().deleteAsset(asset_id, actor=actor)
    if not deleted:
        raise HTTPException(status_code=404, detail="资产不存在")
    return {"deleted": True, "asset_id": asset_id}


@router.post("/{asset_id}/acl", summary="授予资产 ACL（owner/admin）")
async def grant_asset_acl(
    asset_id: str,
    body: AclGrantRequest,
    user: Dict[str, Any] = Depends(get_current_user),
):
    actor = _actor(user)
    _assetForUpdate(asset_id, actor)
    try:
        return get_memory_asset_store().grantAcl(
            asset_id, actor=actor,
            principalType=body.principal_type,
            principalId=body.principal_id,
            permission=body.permission,
        )
    except MemoryAssetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/{asset_id}/acl", summary="撤销资产 ACL（owner/admin）")
async def revoke_asset_acl(
    asset_id: str,
    principal_type: str = Query(...),
    principal_id: str = Query(...),
    permission: str = Query(default="read"),
    user: Dict[str, Any] = Depends(get_current_user),
):
    actor = _actor(user)
    _assetForUpdate(asset_id, actor)
    try:
        return get_memory_asset_store().revokeAcl(
            asset_id, actor=actor,
            principalType=principal_type,
            principalId=principal_id,
            permission=permission,
        )
    except MemoryAssetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{asset_id}/bind", summary="将资产固定装配到 Agent（owner/admin）")
async def bind_asset_to_agent(
    asset_id: str,
    body: BindingRequest,
    user: Dict[str, Any] = Depends(get_current_user),
):
    actor = _actor(user)
    _assetForUpdate(asset_id, actor)
    _assertAgentAccess(body.agent_id, user)
    if body.injection_mode not in INJECTION_MODES:
        raise HTTPException(status_code=400, detail=f"非法 injection_mode: {body.injection_mode}")
    try:
        binding = get_memory_asset_store().bindAsset(
            asset_id, actor=actor,
            agentId=body.agent_id,
            injectionMode=body.injection_mode,
            priority=body.priority,
        )
    except MemoryAssetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {**binding, "asset_id": asset_id}


@router.delete("/{asset_id}/bind/{agent_id}", summary="解除 Agent 装配（owner/admin）")
async def unbind_asset_from_agent(
    asset_id: str,
    agent_id: str,
    user: Dict[str, Any] = Depends(get_current_user),
):
    actor = _actor(user)
    _assetForUpdate(asset_id, actor)
    _assertAgentAccess(agent_id, user)
    removed = get_memory_asset_store().unbindAsset(asset_id, actor=actor, agentId=agent_id)
    return {"unbound": bool(removed), "asset_id": asset_id, "agent_id": agent_id}
