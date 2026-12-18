"""
API 依赖注入模块

提供 FastAPI 依赖注入函数，用于统一管理跨端点的公共依赖。
"""

from neurova.core.logger import get_logger
from typing import Any, Dict, Optional

from fastapi import Depends, HTTPException, Request, status

logger = get_logger(__name__)

# 身份推导只有一处实现：`neurova/api/auth.py`。
#
# F-17（审计 2026-12-17）：本模块此前把 `get_current_userWithQueryToken` 以
# 同名 `get_current_user` 再导出，导致 21 个非资源端点也默认接受 `?access_token=`
# （token 进入 URL 日志/历史/Referer）。现收口为：
# - `deps.get_current_user` / `deps.get_optional_user` 与 auth 严格门同对象（仅认头）；
# - 查询参数回退只经显式命名 `get_current_user_allowQuery` /
#   `get_optional_user_allowQuery` 导入，且只允许资源标签端点使用
#   （generation 产物、console 下载、workspace zip——`<img>`/`<audio>`/`<a download>`
#   发不出 Authorization 头）。
from neurova.api.auth import (  # noqa: F401  （严格门再导出：旧路径消费方零改动）
    get_current_user,
    get_optional_user,
)
from neurova.api.auth import (  # noqa: F401  （显式 query-token 别名，仅资源标签端点用）
    get_current_userWithQueryToken as get_current_user_allowQuery,
    get_optional_userWithQueryToken as get_optional_user_allowQuery,
)
# 角色门的取源**单列一份**：`require_admin()/require_role()` 必须用严格门本体，
# 避免每个特权端点默认接受 URL 里的凭证。
# 判据 `tests/unit/api/test_roleGateIdentitySourceIsStrict.py`（§6-54）与
# `tests/unit/security/test_f17_strictIdentityImports.py`。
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
    """
    FastAPI 依赖：获取记忆管理器

    Args:
        agent_id: Agent ID（可选）
        user: 用户信息字典（包含 neuser_id 和 user_id）

    Returns:
        记忆管理器实例

    Raises:
        HTTPException: Agent 或记忆系统不存在
    """
    try:
        app_state = get_app_state()

        if agent_id:
            agents = app_state.get("agents", {}) if app_state else {}
            agent = agents.get(agent_id)
        else:
            agent = app_state.get("default_agent") if app_state else None

        if not agent:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Agent not found: {agent_id or 'default'}",
            )

        if not agent.memory_manager:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Memory system not enabled",
            )

        # 审计修复 (P0-1): 原实现对共享单例的只读 property 赋值 —— 直接抛
        # AttributeError → 500, 且并发请求互相覆盖隔离上下文。现通过
        # ContextVar 请求作用域注入, 不修改单例状态。
        if user:
            neuser = user.get("neuser_id") or "default"
            uid = user.get("user_id") or "default"
        else:
            neuser = "default"
            uid = "default"
        if hasattr(agent.memory_manager, "set_request_scope"):
            from neurova.core.tenant_scope import resolve_tenant

            agent.memory_manager.set_request_scope(
                neuser_id=neuser, user_id=uid, tenantId=resolve_tenant(user))
        # P1-10 残留实装：共享组可见性的读者组解析器接线（组员关系源在
        # auth 域——组员名单是用户名清单，闭包捕获请求身份的 username）
        if hasattr(agent.memory_manager, "set_shared_group_resolver"):
            agent.memory_manager.set_shared_group_resolver(
                _sharedGroupResolverFor((user or {}).get("username") or "")
            )

        return agent.memory_manager

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to get memory manager: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get memory manager",
        ) from e


def get_provider_manager():
    """
    FastAPI 依赖：获取 LLM Provider 管理器

    Returns:
        Provider 管理器实例

    Raises:
        HTTPException: Provider 管理器不存在
    """
    try:
        app_state = get_app_state()
        if app_state:
            provider_manager = app_state.get("provider_manager")
            if provider_manager:
                return provider_manager
    except Exception as e:
        logger.warning("Failed to get provider manager: %s", e)

    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Provider manager not available",
    )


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
        user_role = user.get("role", "user")
        if user_role != required_role and user_role != "admin":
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


class PaginationParams:
    """分页参数"""

    def __init__(
        self,
        page: int = 1,
        page_size: int = 20,
        offset: Optional[int] = None,
        limit: Optional[int] = None,
    ):
        self.page = max(1, page)
        self.page_size = min(max(1, page_size), 100)
        self.offset = offset if offset is not None else (self.page - 1) * self.page_size
        self.limit = limit if limit is not None else self.page_size

    def to_dict(self) -> Dict[str, int]:
        """转换为字典"""
        return {
            "page": self.page,
            "page_size": self.page_size,
            "offset": self.offset,
            "limit": self.limit,
        }


async def get_pagination(
    page: int = 1,
    page_size: int = 20,
    offset: Optional[int] = None,
    limit: Optional[int] = None,
) -> PaginationParams:
    """
    FastAPI 依赖：获取分页参数

    Args:
        page: 页码
        page_size: 每页大小
        offset: 偏移量
        limit: 限制数量

    Returns:
        分页参数对象
    """
    return PaginationParams(
        page=page,
        page_size=page_size,
        offset=offset,
        limit=limit,
    )


# ============================================================
# 请求上下文依赖
# ============================================================


class RequestContext:
    """请求上下文"""

    def __init__(
        self,
        request_id: str,
        user: Optional[Dict[str, Any]] = None,
        agent_id: str = "default",
    ):
        self.request_id = request_id
        self.user = user
        self.agent_id = agent_id

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典"""
        return {
            "request_id": self.request_id,
            "user": self.user,
            "agent_id": self.agent_id,
        }


async def get_request_context(
    request: Request,
    user: Optional[Dict[str, Any]] = Depends(get_optional_user),
    agent_id: str = "default",
) -> RequestContext:
    """
    FastAPI 依赖：获取请求上下文

    Args:
        request: FastAPI 请求对象
        user: 用户信息
        agent_id: Agent ID

    Returns:
        请求上下文对象
    """
    request_id = getattr(request.state, "request_id", None) or str(__import__("uuid").uuid4())
    return RequestContext(
        request_id=request_id,
        user=user,
        agent_id=agent_id,
    )
