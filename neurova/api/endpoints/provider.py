from __future__ import annotations

"""
LLM 服务商管理接口 - Provider Endpoint

功能:
1. 列出所有服务商 (GET /api/v1/providers)
2. 获取服务商详情 (GET /api/v1/providers/{provider_id})
3. 添加服务商 (POST /api/v1/providers)
4. 更新服务商 (PUT /api/v1/providers/{provider_id})
5. 删除服务商 (DELETE /api/v1/providers/{provider_id})
6. 激活模型 (POST /api/v1/providers/activate-model)
7. 获取当前活跃模型 (GET /api/v1/providers/active-model)
8. 发现模型 (GET /api/v1/providers/{provider_id}/models/discover)
9. 多模态探测 (POST /api/v1/providers/{provider_id}/models/{model}/probe-multimodal)
10. 检查连接 (POST /api/v1/providers/{provider_id}/check-connection)
11. 模型连接检查 (POST /api/v1/providers/{provider_id}/models/{model}/check-connection)
"""

from neurova.core.logger import get_logger
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Path, Request
from pydantic import BaseModel, Field

from neurova.api.auth import get_current_user
from neurova.llm.provider_manager import KEYLESS_PROVIDER_IDS

logger = get_logger(__name__)

router = APIRouter()


class ProviderInfo(BaseModel):
    """服务商信息"""

    provider_id: str
    name: str
    provider_type: str = ""
    base_url: str = ""
    is_active: bool = False
    status: str = "unknown"
    models_count: int = 0
    health: str = "unknown"
    # 聊天模型切换器过滤依据：未配置 key 的种子服务商模型不可联通
    api_key_configured: bool = False
    # 属主可见明文（仅归属作用域回填；选用方恒 None 只见已配置态）
    api_key: Optional[str] = None
    api_key_masked: str = ""
    # D-R2/R11 收尾：读投影回带配置现值（PC/移动端表单回填依赖；
    # 旧配置缺属性时回退 1.0/None，存量行为不变）
    weight: float = 1.0
    embedding_model: Optional[str] = None
    # S3：归属与发布位（shared_globally 项对选用方只读）
    owner_scope: str = "admin"
    shared_globally: bool = False
    shared_models: List[str] = []
    readonly_shared: bool = False


def _providerWeight(value: Any) -> float:
    """weight 读数防御：非数值（测试桩自动属性/异常配置）回退 1.0，负值钳 0。"""
    try:
        w = float(value)
    except (TypeError, ValueError):
        return 1.0
    return max(0.0, w)


def _providerEmbeddingModel(value: Any) -> Optional[str]:
    """embedding_model 读数防御：仅收非空字符串，其余（桩/空串）归一 None。"""
    return value if isinstance(value, str) and value else None


class CreateProviderRequest(BaseModel):
    """创建服务商请求"""

    name: str = Field(..., description="服务商名称")
    provider_type: str = Field(..., description="服务商类型 (openai, anthropic, gemini, ollama, openrouter)")
    base_url: Optional[str] = Field(default=None, description="API 基础 URL")
    api_key: Optional[str] = Field(default=None, description="API Key")
    # D-R2：同优先级组内流量份额（0=仅兜底，failover 链仍可达；缺省=1.0）
    weight: Optional[float] = Field(default=None, description="同优先级组内加权分流份额")
    # R11 收尾：服务商级嵌入模型声明（设置即启用远程向量通道）
    embedding_model: Optional[str] = Field(default=None, description="服务商级嵌入模型声明")
    config: Dict[str, Any] = Field(default_factory=dict, description="额外配置")


class UpdateProviderRequest(BaseModel):
    """更新服务商请求"""

    name: Optional[str] = Field(default=None, description="服务商名称")
    provider_type: Optional[str] = Field(default=None, description="服务商协议类型")
    base_url: Optional[str] = Field(default=None, description="API 基础 URL")
    api_key: Optional[str] = Field(default=None, description="API Key")
    config: Dict[str, Any] = Field(default_factory=dict, description="额外配置")
    # P1-13 断链修复: 真账单采集开关（None=不改动；true=开启该 provider 的
    # 后台账单拉取，/stats/provider-usage 才会采集它）
    usage_collection: Optional[bool] = Field(default=None, description="真账单采集开关")
    # compat 显式声明位（键名 = ProviderCompat 字段）。此前只有代码里的静态表能声明，
    # 撞上一台新的低容忍网关要发版；现在 providers.json / 本端点都能写。
    # 拼错的键名由 manager 拒绝、本端点转成 400 点名（不许兜底成 500）。
    compat: Optional[Dict[str, Any]] = Field(
        default=None, description="provider 兼容开关显式声明（ProviderCompat 字段名）"
    )
    # D-R2：同优先级组内流量份额（None=不改动；0=仅兜底）
    weight: Optional[float] = Field(default=None, description="同优先级组内加权分流份额")
    # R11 收尾：服务商级嵌入模型声明（None=不改动；空串=清除）
    embedding_model: Optional[str] = Field(default=None, description="服务商级嵌入模型声明")
    # S3 发布位（仅归属作用域可改；None=不改动）
    shared_globally: Optional[bool] = Field(default=None, description="是否发布为全局共用（仅管理员归属可改）")
    shared_models: Optional[List[str]] = Field(default=None, description="模型级发布清单（空=整条开放）")


class CredentialInfo(BaseModel):
    """S1 凭据读面（选用方只见掩码；属主回明文供眼睛揭示，S6 增）"""

    credential_id: str
    label: str = ""
    masked_api_key: str = ""
    api_key: Optional[str] = None
    enabled: bool = True
    priority: int = 0
    weight: float = 1.0
    blocked_remaining_seconds: Optional[float] = None


class CreateCredentialRequest(BaseModel):
    """新增凭据请求"""

    api_key: str = Field(..., description="API Key 明文（仅写入，不回显）")
    label: str = Field(default="", description="凭据标签")
    priority: int = Field(default=0, description="池内优先级")
    weight: float = Field(default=1.0, description="池内流量份额")


class UpdateCredentialRequest(BaseModel):
    """更新凭据请求（字段 None=不改；api_key 空=不改）"""

    api_key: Optional[str] = Field(default=None, description="API Key 明文（空=不改）")
    label: Optional[str] = Field(default=None, description="凭据标签")
    enabled: Optional[bool] = Field(default=None, description="是否启用")
    priority: Optional[int] = Field(default=None, description="池内优先级")
    weight: Optional[float] = Field(default=None, description="池内流量份额")


class ActivateModelRequest(BaseModel):
    """激活模型请求"""

    provider_id: str = Field(..., description="服务商 ID")
    model_id: str = Field(..., description="模型 ID")


class FilterModelsRequest(BaseModel):
    """筛选模型请求"""

    providers: List[str] = Field(default_factory=list, description="系列前缀,如 ['openai']")
    input_modalities: List[str] = Field(default_factory=list, description="必需输入模态,如 ['image']")
    output_modalities: List[str] = Field(default_factory=list, description="必需输出模态")
    max_prompt_price: Optional[float] = Field(
        default=None,
        description="prompt 价格上限(每 1M tokens)",
    )
    is_free: Optional[bool] = Field(default=None, description="仅免费模型")


class MergeDiscoveredRequest(BaseModel):
    """并入发现候选请求"""

    model_ids: Optional[List[str]] = Field(
        default=None,
        description="要并入的候选模型 id;None 表示并入全部候选",
    )


def _model_to_json(model) -> Dict[str, Any]:
    """ModelInfo → JSON 安全 dict(capabilities/provider_type 转字符串)。"""
    data = model.to_dict()
    data["capabilities"] = [
        c.value if hasattr(c, "value") else str(c)
        for c in (data.get("capabilities") or [])
    ]
    provider_type = data.get("provider_type")
    if hasattr(provider_type, "value"):
        data["provider_type"] = provider_type.value
    return data


def _get_request_id(request: Request) -> str:
    """安全获取 request_id"""
    return getattr(request.state, "request_id", str(uuid.uuid4()))


def _refreshRuntimeProviderClients(provider_id: str) -> None:
    """provider 配置改完，让运行态客户端跟着重建。

    为什么需要：`ModelClient` 里烘的是建请求时解析好的 `LLMConfig`（compat 声明、
    api_key、base_url 全在内），而 `update_provider` 过去只失效 manager 侧的 provider
    实例缓存（L-05）。实测：compat 声明经 API 写进 `providers.json` 后，缓存客户端的
    `compat.supports_tools` 不变，手工 refresh 才翻（工单集 §41）——声明只到磁盘就等于
    要求运维重启进程，那不算接完。跨 scope 的清扫在
    `multi_model_client.refreshProviderClients` 单源做，本函数只管"改完就刷"。
    重建失败不改写"配置已保存"这个事实，只在日志点名。
    """
    try:
        from neurova.llm.multi_model_client import refreshProviderClients

        refreshProviderClients(provider_id)
    except Exception as e:  # noqa: BLE001 - 重建失败不影响本次更新结果
        logger.warning("Provider %s 运行态客户端重建失败（配置已保存）: %s", provider_id, e)


def _get_provider_manager(current_user: Optional[Dict[str, Any]] = None):
    """获取(按用户隔离的)Provider 管理器。

    隔离模型:
    - admin 角色 → 全局 admin scope(最高权限)
    - 普通用户 → user:<user_id> scope(仅自己的配置)
    - 未认证/无用户上下文 → app_state 注入的全局实例(存量行为,兼容测试与启动链路)
    """
    if isinstance(current_user, dict):
        from neurova.llm.provider_manager import get_provider_manager_for_user

        return get_provider_manager_for_user(current_user)
    return _get_app_state_manager()


def _get_app_state_manager():
    """获取 app_state 注入的全局实例(启动链路/测试环境)。"""
    from neurova.api.endpoints import get_provider_manager

    return get_provider_manager()


def _own_scope(current_user) -> str:
    from neurova.llm.provider_manager import scopeForUser
    return scopeForUser(current_user)


def _merged_providers(current_user):
    """S3 合并读面：本作用域 manager + 已发布项（只读投影）。"""
    own = _get_provider_manager(current_user)
    if own is None:
        return []
    own_scope = _own_scope(current_user) if isinstance(current_user, dict) else "admin"
    if own_scope == "admin":
        return own.list_providers()
    try:
        from neurova.llm.provider_manager import get_provider_manager, mergedProvidersForScope

        return mergedProvidersForScope(own, get_provider_manager(scope="admin"))
    except Exception:  # noqa: BLE001 — 合并失败回落私有表，不阻断列表
        return own.list_providers()


def _maskApiKey(key: Optional[str]) -> str:
    if not key:
        return ""
    if len(key) <= 8:
        return "••••••"
    return key[:6] + "•••••" + key[-2:]


def _providerInfo(provider, provider_id: str = "", *, readonly_shared: bool = False, status: str = "unknown",
                  include_plaintext_key: bool = False) -> ProviderInfo:
    _raw_key = getattr(provider, "api_key", None)
    return ProviderInfo(
        provider_id=getattr(provider, "id", provider_id) or provider_id,
        name=getattr(provider, "name", "Unknown"),
        provider_type=getattr(provider, "provider", ""),
        base_url=getattr(provider, "base_url", ""),
        is_active=getattr(provider, "enabled", False),
        status=status if status != "unknown" else getattr(provider, "health_status", "unknown"),
        models_count=len(getattr(provider, "models", []) or []),
        api_key_configured=bool(_raw_key),
        api_key=_raw_key if include_plaintext_key else None,
        api_key_masked=_maskApiKey(_raw_key),
        weight=_providerWeight(getattr(provider, "weight", 1.0)),
        embedding_model=_providerEmbeddingModel(getattr(provider, "embedding_model", None)),
        owner_scope=getattr(provider, "owner_scope", "admin") or "admin",
        shared_globally=bool(getattr(provider, "shared_globally", False)),
        shared_models=list(getattr(provider, "shared_models", None) or []),
        readonly_shared=bool(readonly_shared),
    )


def _providerOwnedBy(provider, scope: str) -> bool:
    owner = getattr(provider, "owner_scope", None)
    return owner == scope if owner else False


def _guardSharedWrite(current_user, provider_id: str) -> None:
    """S3 写闸：普通用户写非本作用域条目 → 403 点名。"""
    own_scope = _own_scope(current_user) if isinstance(current_user, dict) else "admin"
    if own_scope == "admin":
        return
    try:
        from neurova.llm.provider_manager import get_provider_manager

        target = get_provider_manager(scope="admin").get_provider(provider_id)
    except Exception:  # noqa: BLE001
        target = None
    if target is not None and not _providerOwnedBy(target, own_scope):
        raise HTTPException(
            status_code=403,
            detail=f"Provider '{provider_id}' is shared read-only and cannot be modified")


@router.get("/scopes")
async def list_provider_scopes(
    request: Request,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """管理员查看所有用户 LLM 配置的 scope 清单(普通用户 403)。"""
    _get_request_id(request)

    role = (current_user or {}).get("role", "user")
    if role != "admin":
        raise HTTPException(
            status_code=403,
            detail="Admin role required",
        )

    try:
        from neurova.llm.provider_manager import list_available_scopes

        scopes = list_available_scopes()
        return {
            "code": 0,
            "data": {
                "scopes": scopes,
            },
        }
    except Exception as e:
        logger.error(f"List provider scopes error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to list scopes: {str(e)}")


@router.get("", response_model=List[ProviderInfo])
async def list_providers(request: Request, current_user: Dict[str, Any] = Depends(get_current_user)):
    """列出所有服务商"""
    _get_request_id(request)

    providers = []
    try:
        own_scope = _own_scope(current_user) if isinstance(current_user, dict) else "admin"
        for provider in _merged_providers(current_user):
            owned = own_scope == "admin" or _providerOwnedBy(provider, own_scope)
            readonly = (own_scope != "admin" and not owned
                        and bool(getattr(provider, "shared_globally", False)))
            providers.append(_providerInfo(provider, readonly_shared=readonly,
                                           include_plaintext_key=owned))
    except Exception as e:
        logger.warning("List providers error: %s", e)

    return providers


@router.post("/activate-model")
async def activate_model(
    request: Request,
    body: ActivateModelRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """激活模型"""
    _get_request_id(request)

    provider_manager = _get_provider_manager(current_user)
    if not provider_manager:
        raise HTTPException(status_code=503, detail="Provider manager not available")

    try:
        if hasattr(provider_manager, "activate_model"):
            success = provider_manager.activate_model(body.provider_id, body.model_id)
            if success:
                return {
                    "code": 0,
                    "message": "Model activated",
                    "data": {
                        "provider_id": body.provider_id,
                        "model_id": body.model_id,
                    },
                }
    except Exception as e:
        logger.error(f"Activate model error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to activate model: {str(e)}")

    raise HTTPException(status_code=500, detail="Failed to activate model")


@router.get("/active-model")
async def get_active_model(request: Request, current_user: Dict[str, Any] = Depends(get_current_user)):
    """获取当前活跃模型"""
    _get_request_id(request)

    provider_manager = _get_provider_manager(current_user)
    if not provider_manager:
        return {"code": 0, "data": {"model": None, "provider": None}}

    try:
        if hasattr(provider_manager, "get_active_model"):
            active = provider_manager.get_active_model()
            return {"code": 0, "data": active}
    except Exception as e:
        logger.warning("Get active model error: %s", e)

    return {"code": 0, "data": {"model": None, "provider": None}}


@router.get("/{provider_id}", response_model=ProviderInfo)
async def get_provider(
    request: Request,
    provider_id: str = Path(...),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """获取服务商详情"""
    _get_request_id(request)

    provider_manager = _get_provider_manager(current_user)
    if not provider_manager:
        raise HTTPException(status_code=503, detail="Provider manager not available")

    try:
        own_scope = _own_scope(current_user)
        provider = provider_manager.get_provider(provider_id)
        readonly = False
        if provider is None and own_scope != "admin":
            hit = next((p for p in _merged_providers(current_user) if p.id == provider_id), None)
            if hit is not None:
                provider = hit
                readonly = not _providerOwnedBy(hit, own_scope)
        if provider:
            owned = own_scope == "admin" or _providerOwnedBy(provider, own_scope)
            return _providerInfo(provider, provider_id, readonly_shared=readonly,
                                 include_plaintext_key=owned)
    except HTTPException:
        raise
    except Exception as e:
        logger.warning("Get provider error: %s", e)

    raise HTTPException(status_code=404, detail=f"Provider '{provider_id}' not found")


@router.post("", response_model=ProviderInfo)
async def create_provider(
    request: Request,
    body: CreateProviderRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """添加服务商"""
    _get_request_id(request)

    provider_manager = _get_provider_manager(current_user)
    if not provider_manager:
        raise HTTPException(status_code=503, detail="Provider manager not available")

    try:
        if hasattr(provider_manager, "add_provider"):
            logger.info(f"Creating provider: name={body.name}, provider_type={body.provider_type}, base_url={body.base_url}")
            provider = provider_manager.add_provider(
                name=body.name,
                provider=body.provider_type,
                base_url=body.base_url or "",
                api_key=body.api_key,
                weight=body.weight,
                embedding_model=body.embedding_model,
            )
            logger.info(f"Provider created successfully: {provider.id}")

            return ProviderInfo(
                provider_id=getattr(provider, "id", ""),
                name=getattr(provider, "name", body.name),
                provider_type=getattr(provider, "provider", body.provider_type),
                base_url=getattr(provider, "base_url", ""),
                is_active=getattr(provider, "enabled", True),
                status="created",
                api_key_configured=bool(getattr(provider, "api_key", None)),
                api_key=getattr(provider, "api_key", None),
                api_key_masked=_maskApiKey(getattr(provider, "api_key", None)),
                weight=_providerWeight(getattr(provider, "weight", 1.0)),
                embedding_model=_providerEmbeddingModel(getattr(provider, "embedding_model", None)),
            )
        else:
            logger.error("Provider manager does not have add_provider method")
            raise HTTPException(status_code=500, detail="Provider manager not properly initialized")
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Create provider error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to create provider: {str(e)}")

    raise HTTPException(status_code=500, detail="Failed to create provider")


@router.put("/{provider_id}", response_model=ProviderInfo)
async def update_provider(
    request: Request,
    provider_id: str = Path(...),
    body: UpdateProviderRequest = Body(...),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """更新服务商"""
    _get_request_id(request)

    provider_manager = _get_provider_manager(current_user)
    if not provider_manager:
        raise HTTPException(status_code=503, detail="Provider manager not available")

    _guardSharedWrite(current_user, provider_id)
    try:
        # 处理 config 中的特殊指令
        config = body.config or {}
        add_model_id = config.get("add_model")

        if hasattr(provider_manager, "update_provider"):
            # 构建更新参数
            update_kwargs: dict = {"provider_id": provider_id}
            if body.name is not None:
                update_kwargs["name"] = body.name
            if body.provider_type is not None:
                update_kwargs["provider_type"] = body.provider_type
            if body.base_url is not None:
                update_kwargs["base_url"] = body.base_url
            if body.api_key is not None:
                update_kwargs["api_key"] = body.api_key
            # 曾经这里只手写 base_url/api_key/models：`usage_collection` 加了请求模型字段
            # 却没进来（P1-13 的"API 可达"其实只到了一半），compat 同理。逐键手写就是
            # 会漏键——新加的声明位一律显式转发（守卫判据见
            # tests/unit/llm/test_provider_compat_declaration.py::TestApiReachable）。
            if body.usage_collection is not None:
                update_kwargs["usage_collection"] = body.usage_collection
            if body.compat is not None:
                update_kwargs["compat_dict"] = body.compat
            # D-R2：weight 同样显式转发（None=不改动）
            if body.weight is not None:
                update_kwargs["weight"] = body.weight
            # R11 收尾：embedding_model 显式转发（None=不改动；空串=清除）
            if body.embedding_model is not None:
                update_kwargs["embedding_model"] = body.embedding_model
            # S3 发布位显式转发（None=不改动；写闸门已在入口拒绝跨界写）
            if body.shared_globally is not None:
                update_kwargs["shared_globally"] = body.shared_globally
            if body.shared_models is not None:
                update_kwargs["shared_models"] = body.shared_models

            # 如果有 add_model 指令，先获取当前 models 再合并
            if add_model_id:
                provider = provider_manager.get_provider(provider_id) if hasattr(provider_manager, "get_provider") else None
                if provider:
                    models = list(getattr(provider, "models", []))
                    if add_model_id not in models:
                        models.append(add_model_id)
                        update_kwargs["models"] = models
                        logger.info(f"Added model '{add_model_id}' to provider '{provider_id}'")

            try:
                success = provider_manager.update_provider(**update_kwargs)
            except ValueError as e:
                # 声明写错键名是调用方错误，不是服务端故障：400 + 原文点名可用键，
                # 不许被下面的兜底 except 抹成 500（那样运维只会看到"更新失败"）。
                logger.warning("Provider %s compat 声明被拒绝: %s", provider_id, e)
                raise HTTPException(status_code=400, detail=str(e))

            if success:
                # 配置已落盘；运行态客户端必须跟着换，否则声明要重启进程才生效
                _refreshRuntimeProviderClients(provider_id)
                # 读取更新后的配置（使用公共 API 而非私有属性）
                provider = None
                if hasattr(provider_manager, "get_provider"):
                    provider = provider_manager.get_provider(provider_id)
                if provider:
                    return ProviderInfo(
                        provider_id=getattr(provider, "id", provider_id),
                        name=getattr(provider, "name", "Unknown"),
                        provider_type=getattr(provider, "provider", ""),
                        base_url=getattr(provider, "base_url", ""),
                        is_active=getattr(provider, "enabled", False),
                        status="updated",
                        api_key_configured=bool(getattr(provider, "api_key", None)),
                        api_key=getattr(provider, "api_key", None),
                        api_key_masked=_maskApiKey(getattr(provider, "api_key", None)),
                        weight=_providerWeight(getattr(provider, "weight", 1.0)),
                        embedding_model=_providerEmbeddingModel(getattr(provider, "embedding_model", None)),
                    )
                return ProviderInfo(
                    provider_id=provider_id,
                    name="Unknown",
                    status="updated",
                )
    except HTTPException:
        # 400（声明位拒绝）等已定性的状态码必须原样出去；被下面的兜底 except
        # 抓走会变成 500 + "Failed to update provider"，把调用方的拼写错误
        # 报成服务端故障（同文件 create_provider 已是这个形态）。
        raise
    except Exception as e:
        logger.error(f"Update provider error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to update provider: {str(e)}")

    raise HTTPException(status_code=404, detail=f"Provider '{provider_id}' not found")


@router.delete("/{provider_id}")
async def delete_provider(
    request: Request,
    provider_id: str = Path(...),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """删除服务商"""
    _get_request_id(request)
    _guardSharedWrite(current_user, provider_id)

    provider_manager = _get_provider_manager(current_user)
    if not provider_manager:
        raise HTTPException(status_code=503, detail="Provider manager not available")

    try:
        if hasattr(provider_manager, "remove_provider"):
            success = provider_manager.remove_provider(provider_id)
            if success:
                # 删除也得扫运行态：只删配置行的话，缓存里的 ModelClient 还能被路由
                _refreshRuntimeProviderClients(provider_id)
                return {"code": 0, "message": f"Provider '{provider_id}' deleted"}
    except Exception as e:
        logger.error(f"Delete provider error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to delete provider: {str(e)}")

    raise HTTPException(status_code=404, detail=f"Provider '{provider_id}' not found")


# ── S1 凭据池子资源（同服务商多 API Key；作用域沿 _get_provider_manager）──
def _credentialInfo(cred, provider_id: str = "", *, include_plaintext_key: bool = False) -> CredentialInfo:
    masked = getattr(cred, "maskedApiKey", "") or ""
    blocked_remaining = None
    if provider_id:
        try:
            import time as _time

            from neurova.llm.credentials.blocks import get_shared_block_store

            until = get_shared_block_store().blockedUntilMs(
                provider_id, getattr(cred, "credential_id", ""), "")
            if until is not None:
                remaining = (until - int(_time.time() * 1000)) / 1000.0
                blocked_remaining = remaining if remaining > 0 else None
        except Exception:  # noqa: BLE001 — 读面失败不阻断列表，剩余为未知
            blocked_remaining = None
    return CredentialInfo(
        credential_id=getattr(cred, "credential_id", ""),
        label=getattr(cred, "label", "") or "",
        masked_api_key=masked,
        api_key=getattr(cred, "api_key", None) if include_plaintext_key else None,
        enabled=bool(getattr(cred, "enabled", True)),
        priority=int(getattr(cred, "priority", 0) or 0),
        weight=float(getattr(cred, "weight", 1.0) or 0.0),
        blocked_remaining_seconds=blocked_remaining,
    )


@router.get("/{provider_id}/credentials", response_model=List[CredentialInfo])
async def list_credentials(
    request: Request,
    provider_id: str = Path(...),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """列出服务商凭据池（掩码读面）"""
    _get_request_id(request)
    provider_manager = _get_provider_manager(current_user)
    if not provider_manager:
        raise HTTPException(status_code=503, detail="Provider manager not available")
    provider = provider_manager.get_provider(provider_id)
    if provider is None and _own_scope(current_user) != "admin":
        provider = next((p for p in _merged_providers(current_user) if p.id == provider_id), None)
    if not provider:
        raise HTTPException(status_code=404, detail=f"Provider '{provider_id}' not found")
    _owned = _own_scope(current_user) == "admin" or _providerOwnedBy(provider, _own_scope(current_user))
    return [_credentialInfo(c, provider_id, include_plaintext_key=_owned) for c in (getattr(provider, "credentials", None) or [])]


@router.post("/{provider_id}/credentials", response_model=CredentialInfo)
async def create_credential(
    request: Request,
    body: CreateCredentialRequest,
    provider_id: str = Path(...),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """新增一条凭据"""
    _get_request_id(request)
    provider_manager = _get_provider_manager(current_user)
    if not provider_manager:
        raise HTTPException(status_code=503, detail="Provider manager not available")
    _guardSharedWrite(current_user, provider_id)
    if not hasattr(provider_manager, "add_credential"):
        raise HTTPException(status_code=404, detail=f"Provider '{provider_id}' not found")
    cred = provider_manager.add_credential(
        provider_id, api_key=body.api_key, label=body.label,
        priority=body.priority, weight=body.weight)
    if cred is None:
        raise HTTPException(status_code=404, detail=f"Provider '{provider_id}' not found")
    _refreshRuntimeProviderClients(provider_id)
    return _credentialInfo(cred, provider_id, include_plaintext_key=True)


@router.put("/{provider_id}/credentials/{credential_id}", response_model=CredentialInfo)
async def update_credential(
    request: Request,
    body: UpdateCredentialRequest,
    provider_id: str = Path(...),
    credential_id: str = Path(...),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """更新一条凭据"""
    _get_request_id(request)
    provider_manager = _get_provider_manager(current_user)
    if not provider_manager:
        raise HTTPException(status_code=503, detail="Provider manager not available")
    _guardSharedWrite(current_user, provider_id)
    ok = provider_manager.update_credential(
        provider_id, credential_id, api_key=body.api_key or None,
        label=body.label, enabled=body.enabled,
        priority=body.priority, weight=body.weight)
    if not ok:
        raise HTTPException(status_code=404, detail="Credential not found")
    _refreshRuntimeProviderClients(provider_id)
    provider = provider_manager.get_provider(provider_id)
    cred = next((c for c in (getattr(provider, "credentials", None) or [])
                 if getattr(c, "credential_id", None) == credential_id), None)
    if cred is None:
        raise HTTPException(status_code=404, detail="Credential not found")
    return _credentialInfo(cred, provider_id, include_plaintext_key=True)


@router.delete("/{provider_id}/credentials/{credential_id}")
async def delete_credential(
    request: Request,
    provider_id: str = Path(...),
    credential_id: str = Path(...),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """删除一条凭据（删最后一条启用凭据被拒并点名）"""
    _get_request_id(request)
    provider_manager = _get_provider_manager(current_user)
    if not provider_manager:
        raise HTTPException(status_code=503, detail="Provider manager not available")
    _guardSharedWrite(current_user, provider_id)
    if not provider_manager.remove_credential(provider_id, credential_id):
        raise HTTPException(
            status_code=400,
            detail="Cannot remove: credential not found or it is the last enabled credential")
    _refreshRuntimeProviderClients(provider_id)
    return {"code": 0, "message": "Credential deleted"}


@router.get("/{provider_id}/models/discover")
async def discover_models(
    request: Request,
    provider_id: str = Path(...),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """发现模型"""
    _get_request_id(request)

    provider_manager = _get_provider_manager(current_user)
    if not provider_manager:
        raise HTTPException(status_code=503, detail="Provider manager not available")

    try:
        if hasattr(provider_manager, "discover_provider_models"):
            provider = (
                provider_manager.get_provider(provider_id)
                if hasattr(provider_manager, "get_provider")
                else None
            )
            result = await provider_manager.discover_provider_models(provider_id, merge=False)
            message = result.get("message", "")
            if (
                not message
                and not result.get("models")
                and provider is not None
                and not provider.api_key
                and provider.id not in KEYLESS_PROVIDER_IDS
            ):
                message = "该服务商尚未配置 API Key,请先配置后再发现"
            return {
                "code": 0,
                "data": {
                    "provider_id": provider_id,
                    "models": result.get("models", []),
                    "success": result.get("success", False),
                    "discovered_count": result.get("discovered_count", 0),
                    "last_synced_at": result.get("last_synced_at"),
                    "used_static_fallback": result.get("used_static_fallback", False),
                    "error_kind": result.get("error_kind"),
                    "message": message,
                },
            }
    except Exception as e:
        logger.error(f"Discover models error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to discover models: {str(e)}")

    return {"code": 0, "data": {"provider_id": provider_id, "models": []}}


@router.get("/{provider_id}/models/series")
async def get_provider_series(
    request: Request,
    provider_id: str = Path(...),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """获取 provider 可用的系列/服务商列表(如 OpenRouter 的 ['openai', ...])。"""
    _get_request_id(request)

    provider_manager = _get_provider_manager(current_user)
    if not provider_manager:
        raise HTTPException(status_code=503, detail="Provider manager not available")

    try:
        instance = getattr(provider_manager, "_get_provider_instance", lambda _: None)(
            provider_id,
        )
        if instance is not None and hasattr(instance, "get_available_providers"):
            series = await instance.get_available_providers()
            return {"code": 0, "data": {"provider_id": provider_id, "series": series}}
    except Exception as e:
        logger.error(f"Get series error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to get series: {str(e)}")

    return {"code": 0, "data": {"provider_id": provider_id, "series": []}}


@router.post("/{provider_id}/models/filter")
async def filter_provider_models(
    request: Request,
    provider_id: str = Path(...),
    body: FilterModelsRequest = Body(...),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """按系列/模态/价格/免费四维筛选 provider 发现的模型。"""
    _get_request_id(request)

    provider_manager = _get_provider_manager(current_user)
    if not provider_manager:
        raise HTTPException(status_code=503, detail="Provider manager not available")

    try:
        provider = (
            provider_manager.get_provider(provider_id)
            if hasattr(provider_manager, "get_provider")
            else None
        )
        if provider is None:
            return {"code": 0, "data": {"provider_id": provider_id, "models": [], "total_count": 0}}
        if not provider.api_key and provider.id not in KEYLESS_PROVIDER_IDS:
            # 与 discover 一致:未配置 key 时给可行动提示,而非静默空结果
            # (opencode/kilo-code 等免 key 网关不受此限)
            return {
                "code": 0,
                "data": {
                    "provider_id": provider_id,
                    "models": [],
                    "total_count": 0,
                    "message": "该服务商尚未配置 API Key,请先配置后再筛选",
                },
            }

        if hasattr(provider_manager, "filter_provider_models"):
            models = await provider_manager.filter_provider_models(
                provider_id,
                providers=body.providers or None,
                input_modalities=body.input_modalities or None,
                output_modalities=body.output_modalities or None,
                max_prompt_price=body.max_prompt_price,
                is_free=body.is_free,
            )
            payload = [_model_to_json(m) for m in models]
            return {
                "code": 0,
                "data": {
                    "provider_id": provider_id,
                    "models": payload,
                    "total_count": len(payload),
                },
            }
    except Exception as e:
        logger.error(f"Filter models error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to filter models: {str(e)}")

    return {"code": 0, "data": {"provider_id": provider_id, "models": [], "total_count": 0}}


@router.post("/{provider_id}/models/discover/merge")
async def merge_discovered_models_endpoint(
    request: Request,
    provider_id: str = Path(...),
    body: MergeDiscoveredRequest = Body(...),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """把发现候选并入配置列表(选择式合并;None = 并入全部候选)。"""
    _get_request_id(request)

    provider_manager = _get_provider_manager(current_user)
    if not provider_manager:
        raise HTTPException(status_code=503, detail="Provider manager not available")

    try:
        if hasattr(provider_manager, "merge_discovered_models"):
            merged_count = provider_manager.merge_discovered_models(
                provider_id,
                model_ids=body.model_ids,
            )
            return {
                "code": 0,
                "data": {
                    "provider_id": provider_id,
                    "merged_count": merged_count,
                },
            }
    except Exception as e:
        logger.error(f"Merge discovered models error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to merge: {str(e)}")

    return {"code": 0, "data": {"provider_id": provider_id, "merged_count": 0}}


@router.get("/{provider_id}/models/{model}/schema")
async def get_provider_model_schema(
    request: Request,
    provider_id: str = Path(...),
    model: str = Path(...),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """模型 schema 读面（能力 / 上下文 / 参数规则）。

    事实源是 `llm/model_runtime/schema.py::get_model_schema`：能力取自三层既有
    目录（显式元数据 > 预埋 preset > 名称启发式），限额取自 model_limits，
    参数规则由 ModelSchema 统一给出——端点不另算一份。N-05 的生产消费方。
    """
    from neurova.llm.model_runtime.schema import (
        get_model_schema,
        model_types_for_capabilities,
    )

    _get_request_id(request)
    provider_manager = _get_provider_manager(current_user)
    if not provider_manager:
        raise HTTPException(status_code=503, detail="Provider manager not available")

    provider = (
        provider_manager.get_provider(provider_id)
        if hasattr(provider_manager, "get_provider") else None
    )
    if provider is None:
        raise HTTPException(status_code=404, detail=f"提供商不存在: {provider_id}")
    configured = [str(m) for m in (getattr(provider, "models", []) or [])]
    defaultModel = str(getattr(provider, "default_model", "") or "")
    if model not in configured and model != defaultModel:
        raise HTTPException(
            status_code=404,
            detail=f"模型 {model!r} 未在该提供商模型列表中注册",
        )

    schema = get_model_schema(model)
    return {"code": 0, "data": {
        "provider_id": provider_id,
        **schema.to_dict(),
        "model_types": model_types_for_capabilities(schema.capabilities),
    }}


@router.post("/{provider_id}/check-connection")
async def check_provider_connection(
    request: Request,
    provider_id: str = Path(...),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """检查服务商连接"""
    _get_request_id(request)

    provider_manager = _get_provider_manager(current_user)
    if not provider_manager:
        raise HTTPException(status_code=503, detail="Provider manager not available")

    try:
        if hasattr(provider_manager, "check_provider_connection"):
            result = await provider_manager.check_provider_connection(provider_id)
            return {"code": 0, "data": result}
    except Exception as e:
        logger.error(f"Check connection error: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Connection check failed: {str(e)}")

    return {"code": 0, "data": {"connected": False, "message": "Check not available"}}
