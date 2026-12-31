"""
API 依赖注入模块

提供 FastAPI 依赖注入函数，用于统一管理跨端点的公共依赖。
"""

from neurova.core.logger import get_logger
from typing import Any, Dict, Optional
import uuid

from fastapi import Depends, HTTPException, Request, status

logger = get_logger(__name__)

_REQUEST_ID_UNSET = object()


def get_request_id(request: Optional[Request] = None, default: Any = _REQUEST_ID_UNSET) -> Any:
    """请求 ID 唯一取法（API F-36）：读 request.state.request_id。

    缺失时：显式 default 原样返回；未给 default 生成新 uuid4 串（存量端点语义）。
    """
    if request is None:
        return None if default is _REQUEST_ID_UNSET else default
    state = getattr(request, "state", None)
    if state is not None:
        value = getattr(state, "request_id", None)
        if value:
            return str(value)
    if default is not _REQUEST_ID_UNSET:
        return default
    return str(uuid.uuid4())

# 身份推导只有一处实现：`neurova/api/auth.py`。
#
# F-17（审计 2026-12-17）：本模块此前把 `get_current_userWithQueryToken` 以
# 同名 `get_current_user` 再导出，导致 21 个非资源端点也默认接受 `?access_token=`
# （token 进入 URL 日志/历史/Referer）。F-17 先收口为严格门；C8 根修再退役
# 资源标签的 query token 兼容面（web/Android/Harmony 均已迁移到短时 file ticket）：
# - `deps.get_current_user` / `deps.get_optional_user` 与 auth 严格门同对象（仅认头）；
# - 不再提供任何 `?access_token=` / `?token=` 回退别名；资源标签端点走
#   `get_current_user_fileTicket`（`?ticket=` 或 Authorization 头）。
from neurova.api.auth import (  # noqa: F401  （严格门再导出：旧路径消费方零改动）
    get_current_user,
    get_optional_user,
)
from neurova.api.auth import get_current_user_fileTicket  # noqa: F401  （资源标签短时 ticket 门，NEW-UI-1）
# 角色门的取源**单列一份**：`require_admin()/require_role()` 必须用严格门本体，
# 避免每个特权端点默认接受 URL 里的凭证。
# 判据 `tests/unit/api/test_roleGateIdentitySourceIsStrict.py` 与
# `tests/unit/security/test_c8_queryTokenRetired.py`。
from neurova.api.auth import get_current_user as strictIdentityGate
from neurova.api.endpoints import get_app_state







def get_agent_instance(agent_id: str = ""):
    """
    FastAPI 依赖：获取 Agent 实例

    解析口径**不在这里**——委托 `neurova.api.endpoints.get_agent_instance` 单源
    （含"未指名按当前默认 agent"那条可变规则）。本层只加一件事：取不到就 404。
    历史上这里自带一份 `agents.get(agent_id)` 与写死的 `"default"` 默认参数，
    于是走依赖注入的端点与走解析器的端点对"当前默认是谁"给出两个答案。

    Args:
        agent_id: Agent ID；留空即"当前默认 agent"

    Returns:
        Agent 实例

    Raises:
        HTTPException: Agent 不存在
    """
    from neurova.api.endpoints import defaultAgentId, get_agent_instance as _resolve

    agent = _resolve(agent_id)
    if agent is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Agent not found: {agent_id or defaultAgentId()}",
        )
    return agent


def _sharedGroupResolverFor(username: str):
    """构建"读者组解析器"（P1-10 残留实装：共享组可见性）。

    组员关系源在 auth 域——组员名单是**用户名**清单（users.username UNIQUE），
    闭包捕获请求身份的 username；core 侧管理器按 reader user_id 调用时回
    本请求的组 id 集。组员关系不可达＝无组（fail-closed，共享组行不可见）。
    """

    def _resolve(_uid: str) -> tuple:
        try:
            from neurova.auth.user_group_model import get_user_group_manager

            model = get_user_group_manager()
            return tuple(
                g.group_id for g in model.get_groups_for_user(username)
            )
        except Exception:  # noqa: BLE001 - 组员关系不可达按无组处理
            return ()

    return _resolve


def get_memory_manager(
    agent_id: Optional[str] = None,
    user: Optional[Dict[str, Any]] = None,
):
    """FastAPI 依赖：获取记忆管理器（兼容别名）。

    唯一实现收口在 `neurova.api.endpoints.memory.base.get_memory_manager`：
    agent 解析（含 `default_agent_id`）、属主门与请求作用域注入全部同源；
    本函数只转调，不再保留第二份解析/权限/作用域逻辑（F-06）。
    """
    from neurova.api.endpoints.memory.base import get_memory_manager as _canonical

    return _canonical(agent_id, user)


def get_provider_manager():
    """
    FastAPI 依赖：获取 LLM Provider 管理器

    委托唯一单例 `llm.provider_manager.get_provider_manager`（admin scope，
    与端点层 `get_provider_manager_for_user` 共享同一实例表），不再读
    app_state 里的第二份镜像快照；装配失败按 503 诚实暴露。
    """
    try:
        from neurova.llm.provider_manager import get_provider_manager as _canonical

        return _canonical()
    except Exception as e:
        logger.error("Failed to get provider manager: %s", e)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Provider manager not available",
        ) from e


def get_channel_manager():
    """
    FastAPI 依赖：获取渠道管理器

    Returns:
        渠道管理器实例

    Raises:
        HTTPException: 渠道管理器不存在
    """
    try:
        from neurova.channels.manager import get_channel_manager as _get

        return _get()
    except Exception as e:
        logger.error("Failed to get channel manager: %s", e)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Channel manager not available",
        ) from e


def get_event_bus():
    """
    FastAPI 依赖：获取事件总线

    Returns:
        事件总线实例

    Raises:
        HTTPException: 事件总线不存在
    """
    try:
        from neurova.core.event_bus import get_event_bus as _get

        return _get()
    except Exception as e:
        logger.error("Failed to get event bus: %s", e)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Event bus not available",
        ) from e


def get_health_checker():
    """
    FastAPI 依赖：获取健康检查器

    Returns:
        健康检查器实例

    Raises:
        HTTPException: 健康检查器不存在
    """
    try:
        from neurova.api.endpoints import get_health_checker as _get

        return _get()
    except Exception as e:
        logger.error("Failed to get health checker: %s", e)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Health checker not available",
        ) from e


def get_startup_manager():
    """
    FastAPI 依赖：获取启动管理器

    Returns:
        启动管理器实例

    Raises:
        HTTPException: 启动管理器不存在
    """
    try:
        from neurova.api.endpoints import get_startup_manager as _get

        return _get()
    except Exception as e:
        logger.error("Failed to get startup manager: %s", e)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Startup manager not available",
        ) from e


# ============================================================
# 权限检查依赖
# ============================================================


def require_role(required_role: str):
    """
    创建角色检查依赖

    Args:
        required_role: 所需角色

    Returns:
        依赖函数
    """

    async def check_role(
        user: Dict[str, Any] = Depends(strictIdentityGate),
    ) -> Dict[str, Any]:
        from neurova.security.access_policy import (
            AccessAction,
            AccessContext,
            RoleResource,
            decideAccess,
        )
        from neurova.security.principal_resolver import principalFromIdentity

        principal = principalFromIdentity(user)
        decision = decideAccess(
            action=AccessAction.CHECK_ROLE,
            principal=principal,
            resource=RoleResource(
                tenantId=principal.tenantId,
                requiredRole=str(required_role),
            ),
            context=AccessContext(),
        )
        if not decision.allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Insufficient permissions. Required role: {required_role}",
            )
        return user

    return check_role


def require_admin():
    """
    要求管理员权限

    Returns:
        依赖函数
    """
    return require_role("admin")


# ============================================================
# 分页依赖
# ============================================================


# ============================================================
# 请求上下文依赖
# ============================================================


