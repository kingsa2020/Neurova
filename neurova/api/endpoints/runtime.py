from __future__ import annotations

"""
运行时管理接口 - Runtime Endpoint

功能:
1. 获取运行时状态 (GET /api/v1/runtime/status)
2. 获取资源使用 (GET /api/v1/runtime/resources)
3. 获取性能指标 (GET /api/v1/runtime/performance)
4. 执行垃圾回收 (POST /api/v1/runtime/gc)
"""

from neurova.core.logger import get_logger
import time
import uuid
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from neurova.api.auth import get_current_user
from pydantic import BaseModel

from neurova.api.endpoints import get_app_state

logger = get_logger(__name__)

router = APIRouter(dependencies=[Depends(get_current_user)],)

# P2-2：上一次 /performance 采样 (monotonic 秒, 累计请求数)——每秒速率的差分基线
_perf_last_sample = None


class RuntimeStatus(BaseModel):
    """运行时状态"""

    status: str = "running"
    uptime: float = 0
    start_time: float = 0
    python_version: str = ""
    platform: str = ""
    agent_count: int = 0


class ResourceUsage(BaseModel):
    """资源使用"""

    cpu_percent: float = 0
    memory_percent: float = 0
    memory_used_mb: float = 0
    memory_total_mb: float = 0
    disk_percent: float = 0
    disk_used_gb: float = 0
    disk_total_gb: float = 0


class PerformanceMetrics(BaseModel):
    """性能指标"""

    requests_per_second: float = 0
    average_response_time: float = 0
    active_connections: int = 0
    error_rate: float = 0
    cache_hit_rate: float = 0


from neurova.api.deps import get_request_id as _get_request_id


def _get_app_state():
    """获取应用状态"""
    return get_app_state()


@router.get("/status", response_model=RuntimeStatus)
async def get_runtime_status(request: Request):
    """获取运行时状态"""
    app_state = _get_app_state()

    import sys

    status = RuntimeStatus(
        status="running",
        uptime=0,
        start_time=time.time(),
        python_version=f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        platform=sys.platform,
        agent_count=0,
    )

    if app_state:
        if hasattr(app_state, "get_uptime"):
            status.uptime = app_state.get_uptime()
        if hasattr(app_state, "start_time"):
            status.start_time = app_state.start_time
        if hasattr(app_state, "agents"):
            status.agent_count = len(app_state.agents)

    return status


@router.get("/resources", response_model=ResourceUsage)
async def get_resource_usage(request: Request):
    """获取资源使用情况"""
    resources = ResourceUsage()

    try:
        import psutil

        # CPU
        resources.cpu_percent = psutil.cpu_percent(interval=0.1)

        # 内存
        memory = psutil.virtual_memory()
        resources.memory_percent = memory.percent
        resources.memory_used_mb = memory.used / (1024 * 1024)
        resources.memory_total_mb = memory.total / (1024 * 1024)

        # 磁盘
        disk = psutil.disk_usage("/")
        resources.disk_percent = disk.percent
        resources.disk_used_gb = disk.used / (1024 * 1024 * 1024)
        resources.disk_total_gb = disk.total / (1024 * 1024 * 1024)
    except ImportError:
        logger.warning("psutil not available")
    except Exception as e:
        logger.warning("Failed to get resource usage: %s", e)

    return resources


@router.get("/performance", response_model=PerformanceMetrics)
async def get_performance_metrics(request: Request):
    """获取性能指标（真数：core/metrics 注册表聚合）。

    P2-2（全库断点审计 2026-11-12）：原实现 TODO 恒全零假指标。现从
    HTTP 计数/时长直方图与缓存/连接池 gauge 聚合：
    - requests_per_second：距上次采样的每秒请求速率（首样无差分，诚实 0）
    - average_response_time：http_request_seconds 直方图 sum/count（秒）
    - error_rate：5xx 占比
    - cache_hit_rate：各进程内缓存 gauge 均值
    - active_connections：连接池 active gauge 合计
    """
    from neurova.core.metrics import get_metrics

    metrics = get_metrics()
    metrics.observe_caches()
    metrics.observe_pools()

    total_requests = 0
    error_requests = 0
    for family in metrics.http_requests_total.collect():
        for sample in family.samples:
            # 只认 counter 本体的 `_total` 样本：prometheus_client 会附送
            # `_created` 派生样本（值为创建时刻的 Unix 时间戳），混入求和会把
            # total 抬成 ~1e9 量级、error_rate 拉成 ~0.5 的死数（新建 label
            # 组时还会让 RPS 差分爆表）。按暴露的样本名逐字匹配，与
            # analytics._counterSamples 同一教训、同一口径。
            if sample.name != "neurova_http_requests_total":
                continue
            total_requests += int(sample.value)
            if str(sample.labels.get("status", "")).startswith("5"):
                error_requests += int(sample.value)

    duration_sum = 0.0
    duration_count = 0
    for family in metrics.http_request_seconds.collect():
        for sample in family.samples:
            if sample.name.endswith("_sum"):
                duration_sum += float(sample.value)
            elif sample.name.endswith("_count"):
                duration_count += int(sample.value)

    now = time.monotonic()
    global _perf_last_sample
    previous = _perf_last_sample
    _perf_last_sample = (now, total_requests)
    rps = 0.0
    if previous and now > previous[0]:
        rps = max(0, total_requests - previous[1]) / (now - previous[0])

    cache_values: list = []
    for family in metrics.cache_hit_rate.collect():
        for sample in family.samples:
            cache_values.append(float(sample.value))

    active_connections = 0
    for family in metrics.db_pool_connections.collect():
        for sample in family.samples:
            if sample.labels.get("state") == "active":
                active_connections += int(sample.value)

    return PerformanceMetrics(
        requests_per_second=round(rps, 3),
        average_response_time=round(duration_sum / duration_count, 6) if duration_count else 0,
        active_connections=active_connections,
        error_rate=round(error_requests / total_requests, 4) if total_requests else 0,
        cache_hit_rate=round(sum(cache_values) / len(cache_values), 4) if cache_values else 0,
    )


@router.post("/gc")
async def trigger_garbage_collection(request: Request):
    """执行垃圾回收"""
    request_id = _get_request_id(request)

    import gc

    collected = gc.collect()

    return {
        "code": 0,
        "message": "Garbage collection completed",
        "data": {
            "objects_collected": collected,
        },
        "request_id": request_id,
    }


def _evolutionQueueScope(
    agent_id: Optional[str],
    chat_scope: Optional[str],
    user: Dict[str, Any],
) -> Optional[tuple]:
    """HS-18：提供 agent_id 时按当前身份 + chat_scope 构造四元作用域（缺省全局统计）。"""
    if not agent_id:
        return None
    from neurova.collaboration.memory_scope import isExplicitScope

    scopeTag = str(chat_scope or "direct")
    if not isExplicitScope(scopeTag):
        from fastapi import HTTPException

        raise HTTPException(status_code=422, detail=f"非法 chat_scope: {scopeTag}")
    identity = user if isinstance(user, dict) else {}
    return (
        str(agent_id),
        str(identity.get("neuser_id") or identity.get("user_id") or "default"),
        str(identity.get("user_id") or identity.get("neuser_id") or "default"),
        scopeTag,
    )


@router.get("/evolution-queue/stats", summary="Q1 进化/记忆作业队列运行态指标（HS-18）")
async def get_evolution_queue_stats(
    agent_id: Optional[str] = Query(default=None, description="可选：按作用域过滤"),
    chat_scope: Optional[str] = Query(default="direct", description="聊天作用域"),
    user: Dict[str, Any] = Depends(get_current_user),
):
    """返回队列深度、重试数、DLQ 数与按 kind 分桶统计。"""
    from fastapi import HTTPException

    from neurova.evolution.job_queue import get_evolution_job_queue

    try:
        scope = _evolutionQueueScope(agent_id, chat_scope, user)
        return get_evolution_job_queue().stats(scope=scope)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001 - 诚实暴露 503
        logger.warning("读取进化队列统计失败: %s", e)
        raise HTTPException(status_code=503, detail=f"读取进化队列统计失败: {e}")


@router.get("/evolution-queue/dlq", summary="Q1 进化/记忆作业队列 DLQ 明细（HS-18）")
async def list_evolution_queue_dlq(
    agent_id: Optional[str] = Query(default=None, description="可选：按作用域过滤"),
    chat_scope: Optional[str] = Query(default="direct", description="聊天作用域"),
    kind: Optional[str] = Query(default=None, description="可选：按 kind 过滤"),
    limit: int = Query(default=50, ge=1, le=500, description="返回条数上限"),
    user: Dict[str, Any] = Depends(get_current_user),
):
    """返回 poison 进 DLQ 的作业列表（含原因/尝试次数/时间）。"""
    from fastapi import HTTPException

    from neurova.evolution.job_queue import get_evolution_job_queue

    try:
        scope = _evolutionQueueScope(agent_id, chat_scope, user)
        items = get_evolution_job_queue().list_dlq(scope=scope, kind=kind, limit=limit)
        return {"count": len(items), "items": items}
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001 - 诚实暴露 503
        logger.warning("读取进化队列 DLQ 失败: %s", e)
        raise HTTPException(status_code=503, detail=f"读取进化队列 DLQ 失败: {e}")
