from __future__ import annotations

"""
睡眠管理接口 - Sleep Management Endpoint

功能:
1. 获取睡眠状态 (GET /api/v1/sleep/{agent_id}/status)
2. 获取睡眠设置 (GET /api/v1/sleep/{agent_id}/settings)
3. 更新睡眠设置 (PUT /api/v1/sleep/{agent_id}/settings)
4. 获取梦境日志 (GET /api/v1/sleep/{agent_id}/dreams)
5. 获取梦境洞察 (GET /api/v1/sleep/{agent_id}/insights)
6. 获取记忆合并历史 (GET /api/v1/sleep/{agent_id}/merges)
7. 获取冲突解决历史 (GET /api/v1/sleep/{agent_id}/conflicts)
"""

from neurova.core.logger import get_logger
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from pydantic import BaseModel

from neurova.api.auth import get_current_user
from neurova.api.agent_access import requireAgentOwner
from neurova.core.turn_context import get_turn_chat_scope, set_turn_chat_scope
from neurova.cognitive_layers.memory_layer.sleep import DEFAULT_SLEEP_MODE

logger = get_logger(__name__)

# P2-B 根因修复: 此前全部路由无 JWT 鉴权（对比 chat/agent 端点均用
# Depends(get_current_user)），任何人可读取睡眠数据、触发睡眠/唤醒。
# 前端对每个请求附带 Bearer token（NeurUI/src/api/index.ts），严格鉴权安全。
router = APIRouter(dependencies=[Depends(get_current_user)])


class SleepStatusResponse(BaseModel):
    """睡眠状态响应"""

    agent_id: str
    is_sleeping: bool = False
    sleep_phase: str = "awake"
    last_sleep_time: Optional[float] = None
    last_wake_time: Optional[float] = None
    total_sleep_duration: float = 0
    sleep_cycles: int = 0
    # 预计唤醒时刻：手动会话=duration deadline；自动阶段=当前阶段 dwell 到期；
    # 清醒/无上限=None（前端 SleepStatusPage.next_wake 数据源，此前恒空白）
    next_wake: Optional[float] = None


class SleepSettings(BaseModel):
    """睡眠设置"""

    auto_sleep_enabled: bool = True
    sleep_threshold_minutes: int = 30
    sleep_duration_minutes: int = 60
    dream_replay_enabled: bool = True
    memory_consolidation_enabled: bool = True
    conflict_resolution_enabled: bool = True
    # ── 阶段推进参数（链序：浅睡→REM→深睡→休眠；默认=引擎, 行为零漂移）──
    sleep_mode: str = DEFAULT_SLEEP_MODE
    temp_threshold_light_sleep: float = 30.0
    temp_threshold_rem: float = 25.0
    temp_threshold_deep_sleep: float = 20.0
    temp_threshold_hibernate: float = 15.0
    idle_threshold_light_sleep: int = 30  # 分钟
    idle_threshold_rem: int = 60
    idle_threshold_deep_sleep: int = 90
    idle_threshold_hibernate: int = 120
    monitor_interval_seconds: int = 60
    # ── 每阶段最长停留（分钟，dwell 超时沿链向下一阶段推进；休眠超时=整觉完成→醒）──
    phase_max_minutes_light_sleep: int = 120
    phase_max_minutes_rem: int = 60
    phase_max_minutes_deep_sleep: int = 180
    phase_max_minutes_hibernate: int = 120


class SleepSettingsRequest(BaseModel):
    """睡眠设置更新请求"""

    auto_sleep_enabled: Optional[bool] = None
    sleep_threshold_minutes: Optional[int] = None
    sleep_duration_minutes: Optional[int] = None
    dream_replay_enabled: Optional[bool] = None
    memory_consolidation_enabled: Optional[bool] = None
    conflict_resolution_enabled: Optional[bool] = None
    sleep_mode: Optional[str] = None
    temp_threshold_light_sleep: Optional[float] = None
    temp_threshold_deep_sleep: Optional[float] = None
    temp_threshold_rem: Optional[float] = None
    temp_threshold_hibernate: Optional[float] = None
    idle_threshold_light_sleep: Optional[int] = None
    idle_threshold_deep_sleep: Optional[int] = None
    idle_threshold_rem: Optional[int] = None
    idle_threshold_hibernate: Optional[int] = None
    monitor_interval_seconds: Optional[int] = None
    phase_max_minutes_light_sleep: Optional[int] = None
    phase_max_minutes_deep_sleep: Optional[int] = None
    phase_max_minutes_rem: Optional[int] = None
    phase_max_minutes_hibernate: Optional[int] = None


class DreamLogItem(BaseModel):
    """梦境日志条目"""

    dream_id: str
    agent_id: str
    timestamp: float
    dream_type: str = "replay"
    content: str = ""
    memories_involved: List[str] = []
    insights_generated: int = 0
    duration: float = 0


class DreamInsightItem(BaseModel):
    """梦境洞察条目"""

    insight_id: str
    dream_id: str
    agent_id: str
    timestamp: float
    insight_type: str = "pattern"
    content: str = ""
    confidence: float = 0
    related_memories: List[str] = []


class MemoryMergeItem(BaseModel):
    """记忆合并条目"""

    merge_id: str
    agent_id: str
    timestamp: float
    source_memories: List[str] = []
    target_memory: str = ""
    merge_type: str = "consolidation"
    success: bool = True
    conflicts_resolved: int = 0


class MergeConflictItem(BaseModel):
    """冲突解决记录 —— 与前端 MergeConflict 类型 (sleep.ts) 严格对齐。

    前端冲突列表依赖 id/field/local_value/remote_value/resolved/resolution/
    created_at; 此前该端点使用自造的 ConflictResolutionItem 形状,
    Pydantic 把前端所需字段全部剥掉, 列表永远空白。
    """

    id: str
    agent_id: str
    field: str = "content"
    local_value: str = ""
    remote_value: str = ""
    resolved: bool = True
    resolution: Optional[str] = None
    created_at: str = ""


class ResolveConflictRequest(BaseModel):
    """冲突解决请求。resolution 合法集 = 引擎 (keep_longest/keep_newest/merge)。

    apply_to_store=True 时按策略真写回记忆库（软删落选者/重写胜者，
    引擎自带诚实边界：无 manager/无来源时仅更新审计并回 applied_to_store=False）。
    """

    resolution: str = "keep_longest"
    apply_to_store: bool = False


class ResolveMergeReviewRequest(BaseModel):
    """M4 合并复核裁决：accepted/rejected 只改队列状态，不改产物内容。"""

    resolution: str = "accepted"


class InductionLogItem(BaseModel):
    """归纳/碰撞周期记录（T2/T3 睡眠归纳相位的如实计数）"""

    timestamp: float
    enabled: bool = False
    skipped_no_llm: bool = False
    candidates: int = 0
    clusters: int = 0
    schemas: int = 0
    collisions: int = 0
    core_schemas: int = 0
    failed: int = 0
    identity_tagged: int = 0
    intentions: int = 0
    policies: Optional[dict] = None
    token_deferred: int = 0
    scope: Optional[List[str]] = None


from neurova.api.deps import get_request_id as _get_request_id


def _get_agent(agent_id: str = "", user: Optional[dict] = None):
    """获取 Agent 前统一执行属主门（admin 全量，非 admin 仅属主）。"""
    from neurova.api.endpoints import get_agent_instance

    requireAgentOwner(agent_id, user, action="访问睡眠数据")
    return get_agent_instance(agent_id)


def _managerFromAgent(agent):
    return getattr(agent, "sleep_manager", None) or getattr(agent, "sleep_consolidation", None)


def _get_sleep_manager(agent_id: str = "default", user: Optional[dict] = None):
    """获取睡眠管理器"""
    return _managerFromAgent(_get_agent(agent_id, user))


def _requestScope(user: dict) -> tuple:
    identity = user if isinstance(user, dict) else {}
    return (
        str(identity.get("user_id") or "default"),
        str(identity.get("neuser_id") or identity.get("tenant_id") or "default"),
        str(get_turn_chat_scope() or "direct"),
    )


@contextmanager
def _memoryRequestScope(agent, user: dict):
    """把请求身份与 chat_scope 绑定到真实 MemoryManager，退出时完整归还。"""
    manager = getattr(agent, "memory_manager", None)
    userId, neuserId, chatScope = _requestScope(user)
    previousScope = get_turn_chat_scope()
    set_turn_chat_scope(chatScope)
    try:
        if manager is not None and hasattr(manager, "request_scope"):
            with manager.request_scope(neuser_id=neuserId, user_id=userId):
                yield manager
        else:
            yield manager
    finally:
        set_turn_chat_scope(previousScope)


def _recordValue(record, key, default=None):
    return record.get(key, default) if isinstance(record, dict) else getattr(record, key, default)


def _recordReadable(manager, record, agentId: str, scope: tuple) -> bool:
    """记录归属必须可证明：有 scope 则精确匹配；否则所有来源 id 均须当前可读。"""
    declared = _recordValue(record, "scope")
    if declared is not None:
        return tuple(declared) == (agentId, scope[1], scope[0], scope[2])
    if agentId != str(_recordValue(record, "agent_id") or ""):
        return False
    references = []
    for key in ("source_memories", "target_memory", "related_memories", "memories_involved"):
        value = _recordValue(record, key)
        if isinstance(value, str) and value:
            references.append(value)
        elif isinstance(value, (list, tuple)):
            references.extend(str(item) for item in value if item)
    if not references or manager is None or not hasattr(manager, "get_memory"):
        return False
    return all(manager.get_memory(memoryId) is not None for memoryId in references)


def _readHistory(agent, user: dict, getter: str, limit: int, offset: int) -> list:
    manager = getattr(agent, "memory_manager", None)
    sleepManager = _managerFromAgent(agent)
    if sleepManager is None or not hasattr(sleepManager, getter):
        return []
    with _memoryRequestScope(agent, user):
        records = getattr(sleepManager, getter)(limit=1000, offset=0)
        visible = [row for row in records if _recordReadable(manager, row, agent_id_of(agent), _requestScope(user))]
        return visible[offset : offset + limit]


def agent_id_of(agent) -> str:
    return str(_recordValue(getattr(agent, "config", None), "agent_id", "default") or "default")


def _findHistory(agent, user: dict, getter: str, idKey: str, recordId: str):
    for record in _readHistory(agent, user, getter, 1000, 0):
        if _recordValue(record, idKey) == recordId:
            return record
    raise HTTPException(status_code=404, detail=f"记录 '{recordId}' 不在当前作用域")










@router.get("/{agent_id}/status", response_model=SleepStatusResponse)
async def get_sleep_status(
    request: Request,
    agent_id: str = Path(..., description="Agent ID"),
    user: dict = Depends(get_current_user),
):
    """获取 Agent 的睡眠状态"""
    _get_request_id(request)

    agent = _get_agent(agent_id, user)
    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

    # 获取睡眠状态
    sleep_manager = _get_sleep_manager(agent_id, user)

    is_sleeping = False
    sleep_phase = "awake"
    last_sleep_time = None
    last_wake_time = None
    total_sleep_duration = 0
    sleep_cycles = 0

    if sleep_manager:
        if hasattr(sleep_manager, "is_sleeping"):
            is_sleeping = sleep_manager.is_sleeping()
        if hasattr(sleep_manager, "get_sleep_phase"):
            sleep_phase = sleep_manager.get_sleep_phase()
        if hasattr(sleep_manager, "get_last_sleep_time"):
            last_sleep_time = sleep_manager.get_last_sleep_time()
        if hasattr(sleep_manager, "get_last_wake_time"):
            last_wake_time = sleep_manager.get_last_wake_time()
        if hasattr(sleep_manager, "get_total_sleep_duration"):
            total_sleep_duration = sleep_manager.get_total_sleep_duration()
        if hasattr(sleep_manager, "get_sleep_cycles"):
            sleep_cycles = sleep_manager.get_sleep_cycles()

    # 阶段状态统一源修复：此前只读 SleepConsolidation._sleep_phase（仅 awake/deep_sleep
    # 两值），IdleTimeTracker 的真实阶段推进（light_sleep/rem/hibernate）从不外露，
    # 状态页进度条永不点亮。手动会话（is_sleeping）优先，否则以 tracker 为准。
    next_wake = None
    if is_sleeping and hasattr(sleep_manager, "get_next_wake"):
        next_wake = sleep_manager.get_next_wake()
    elif not is_sleeping:
        tracker = getattr(agent, "idle_tracker", None)
        if tracker is not None and hasattr(tracker, "get_current_phase"):
            phase = tracker.get_current_phase()
            if phase and phase != "active":
                sleep_phase = phase
                if hasattr(tracker, "get_phase_deadline"):
                    next_wake = tracker.get_phase_deadline()

    return SleepStatusResponse(
        agent_id=agent_id,
        is_sleeping=is_sleeping,
        sleep_phase=sleep_phase,
        last_sleep_time=last_sleep_time,
        last_wake_time=last_wake_time,
        total_sleep_duration=total_sleep_duration,
        sleep_cycles=sleep_cycles,
        next_wake=next_wake,
    )


@router.get("/{agent_id}/settings", response_model=SleepSettings)
async def get_sleep_settings(
    request: Request,
    agent_id: str = Path(..., description="Agent ID"),
    user: dict = Depends(get_current_user),
):
    """获取 Agent 的睡眠设置"""
    agent = _get_agent(agent_id, user)
    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

    sleep_manager = _get_sleep_manager(agent_id, user)

    # 获取设置
    settings = SleepSettings()

    if sleep_manager and hasattr(sleep_manager, "get_settings"):
        try:
            manager_settings = sleep_manager.get_settings()
            if isinstance(manager_settings, dict):
                settings = SleepSettings(**manager_settings)
        except Exception as e:
            logger.warning("Failed to get sleep settings: %s", e)

    return settings


@router.put("/{agent_id}/settings", response_model=SleepSettings)
async def update_sleep_settings(
    request: Request,
    agent_id: str = Path(..., description="Agent ID"),
    user: dict = Depends(get_current_user),
    body: SleepSettingsRequest = SleepSettingsRequest(),
):
    """更新 Agent 的睡眠设置"""
    agent = _get_agent(agent_id, user)
    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

    sleep_manager = _get_sleep_manager(agent_id, user)

    # 更新设置
    if sleep_manager and hasattr(sleep_manager, "update_settings"):
        try:
            update_data = body.dict(exclude_unset=True)
            sleep_manager.update_settings(update_data)
        except Exception as e:
            logger.warning("Failed to update sleep settings: %s", e)

    # 返回更新后的设置
    return await get_sleep_settings(request, agent_id, user)


@router.get("/{agent_id}/dreams", response_model=List[DreamLogItem])
async def get_dream_logs(
    request: Request,
    agent_id: str = Path(..., description="Agent ID"),
    user: dict = Depends(get_current_user),
    limit: int = Query(default=10, ge=1, le=100, description="数量限制"),
    offset: int = Query(default=0, ge=0, description="偏移量"),
):
    """获取梦境日志列表"""
    agent = _get_agent(agent_id, user)
    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

    return _readHistory(agent, user, "get_dream_logs", limit, offset)


@router.get("/{agent_id}/dreams/{dream_id}", response_model=DreamLogItem)
async def get_dream_log(
    request: Request,
    agent_id: str = Path(..., description="Agent ID"),
    user: dict = Depends(get_current_user),
    dream_id: str = Path(..., description="梦境ID"),
):
    """获取单个梦境详情"""
    agent = _get_agent(agent_id, user)
    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

    return _findHistory(agent, user, "get_dream_logs", "dream_id", dream_id)


@router.get("/{agent_id}/insights", response_model=List[DreamInsightItem])
async def get_dream_insights(
    request: Request,
    agent_id: str = Path(..., description="Agent ID"),
    user: dict = Depends(get_current_user),
    limit: int = Query(default=10, ge=1, le=100, description="数量限制"),
    offset: int = Query(default=0, ge=0, description="偏移量"),
):
    """获取梦境洞察列表"""
    agent = _get_agent(agent_id, user)
    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

    return _readHistory(agent, user, "get_dream_insights", limit, offset)


@router.get("/{agent_id}/insights/{insight_id}", response_model=DreamInsightItem)
async def get_dream_insight(
    request: Request,
    agent_id: str = Path(..., description="Agent ID"),
    user: dict = Depends(get_current_user),
    insight_id: str = Path(..., description="洞察ID"),
):
    """获取单个梦境洞察详情"""
    agent = _get_agent(agent_id, user)
    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

    return _findHistory(agent, user, "get_dream_insights", "insight_id", insight_id)


@router.get("/{agent_id}/merges", response_model=List[MemoryMergeItem])
async def get_memory_merges(
    request: Request,
    agent_id: str = Path(..., description="Agent ID"),
    user: dict = Depends(get_current_user),
    limit: int = Query(default=10, ge=1, le=100, description="数量限制"),
    offset: int = Query(default=0, ge=0, description="偏移量"),
):
    """获取记忆合并历史"""
    agent = _get_agent(agent_id, user)
    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

    return _readHistory(agent, user, "get_memory_merges", limit, offset)


@router.get("/{agent_id}/merges/{merge_id}", response_model=MemoryMergeItem)
async def get_memory_merge(
    request: Request,
    agent_id: str = Path(..., description="Agent ID"),
    user: dict = Depends(get_current_user),
    merge_id: str = Path(..., description="合并ID"),
):
    """获取单个记忆合并详情"""
    agent = _get_agent(agent_id, user)
    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

    return _findHistory(agent, user, "get_memory_merges", "merge_id", merge_id)


def _mergeReviewScope(agent_id: str, user: dict, chat_scope: str) -> tuple:
    from neurova.collaboration.memory_scope import isExplicitScope

    if not isExplicitScope(chat_scope):
        raise HTTPException(status_code=422, detail=f"非法 chat_scope: {chat_scope}")
    neuser_id = str(user.get("neuser_id") or user.get("tenant_id") or user.get("sub") or "default")
    user_id = str(user.get("user_id") or user.get("sub") or "default")
    return (str(agent_id or "default"), neuser_id, user_id, str(chat_scope or "direct"))


@router.get("/{agent_id}/merge-reviews")
async def get_merge_reviews(
    request: Request,
    agent_id: str = Path(..., description="Agent ID"),
    user: dict = Depends(get_current_user),
    status: str = Query(default="pending", description="pending/resolved/空"),
    chat_scope: str = Query(default="direct", description="聊天作用域（direct / room:<id>）"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> List[Dict[str, Any]]:
    """M4/HS-13 高方差合并复核队列（作用域持久化 DB 读面；未决产物不自动归档）。"""
    scope = _mergeReviewScope(agent_id, user, chat_scope)
    manager = _get_sleep_manager(agent_id, user)
    reader = getattr(manager, "getMergeReviewQueue", None)
    if not callable(reader):
        return []
    return reader(
        limit=limit, offset=offset,
        status=status if status in ("pending", "resolved") else None,
        scope=scope,
    )


@router.post("/{agent_id}/merge-reviews/{review_id}/resolve")
async def resolve_merge_review(
    request: Request,
    agent_id: str = Path(..., description="Agent ID"),
    review_id: str = Path(..., description="复核ID"),
    user: dict = Depends(get_current_user),
    chat_scope: str = Query(default="direct", description="聊天作用域（direct / room:<id>）"),
    body: Optional[ResolveMergeReviewRequest] = None,
) -> Dict[str, Any]:
    """M4/HS-13 人工复核裁决（作用域门+幂等；resolved 后产物才回常规归档/巩固判据）。"""
    scope = _mergeReviewScope(agent_id, user, chat_scope)
    manager = _get_sleep_manager(agent_id, user)
    resolver = getattr(manager, "resolveMergeReview", None)
    if not callable(resolver):
        raise HTTPException(status_code=404, detail="合并复核队列不可用")
    decided_by = str(user.get("user_id") or user.get("username") or user.get("sub") or "")
    try:
        entry = resolver(
            review_id,
            resolution=str((body or ResolveMergeReviewRequest()).resolution),
            decided_by=decided_by,
            scope=scope,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if entry is None:
        raise HTTPException(status_code=404, detail="复核项不存在")
    return entry


@router.get("/{agent_id}/conflicts", response_model=List[MergeConflictItem])
async def get_conflict_resolutions(
    request: Request,
    agent_id: str = Path(..., description="Agent ID"),
    user: dict = Depends(get_current_user),
    limit: int = Query(default=10, ge=1, le=100, description="数量限制"),
    offset: int = Query(default=0, ge=0, description="偏移量"),
):
    """获取冲突解决记录（形状与前端 MergeConflict 对齐）"""
    agent = _get_agent(agent_id, user)
    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

    return _readHistory(agent, user, "get_conflict_resolutions", limit, offset)


@router.get("/{agent_id}/conflicts/{resolution_id}", response_model=MergeConflictItem)
async def get_conflict_resolution(
    request: Request,
    agent_id: str = Path(..., description="Agent ID"),
    user: dict = Depends(get_current_user),
    resolution_id: str = Path(..., description="冲突记录ID"),
):
    """获取单个冲突解决详情"""
    agent = _get_agent(agent_id, user)
    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

    return _findHistory(agent, user, "get_conflict_resolutions", "id", resolution_id)


@router.post("/{agent_id}/conflicts/{resolution_id}/resolve")
async def resolve_conflict(
    request: Request,
    agent_id: str = Path(..., description="Agent ID"),
    user: dict = Depends(get_current_user),
    resolution_id: str = Path(..., description="冲突记录ID"),
    body: ResolveConflictRequest = ResolveConflictRequest(),
):
    """更新冲突解决方式（前端冲突列表的 保留/自定义解决 按钮）"""
    request_id = _get_request_id(request)

    agent = _get_agent(agent_id, user)
    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

    sleep_manager = _get_sleep_manager(agent_id, user)
    if not sleep_manager or not hasattr(sleep_manager, "resolve_conflict"):
        raise HTTPException(status_code=503, detail="Sleep manager not available")

    with _memoryRequestScope(agent, user):
        _findHistory(agent, user, "get_conflict_resolutions", "id", resolution_id)
        updated = sleep_manager.resolve_conflict(resolution_id, body.resolution, body.apply_to_store)
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Conflict resolution '{resolution_id}' not found")

    return {
        "code": 0,
        "message": "Conflict resolved",
        "data": updated,
        "request_id": request_id,
    }


@router.get("/{agent_id}/inductions", response_model=List[InductionLogItem])
async def get_induction_logs(
    request: Request,
    agent_id: str = Path(..., description="Agent ID"),
    user: dict = Depends(get_current_user),
    limit: int = Query(default=10, ge=1, le=100, description="数量限制"),
    offset: int = Query(default=0, ge=0, description="偏移量"),
):
    """获取归纳/碰撞周期记录（T2/T3 睡眠归纳相位，最新在前）"""
    _get_request_id(request)

    agent = _get_agent(agent_id, user)
    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

    return _readHistory(agent, user, "get_induction_logs", limit, offset)


@router.post("/{agent_id}/wake")
async def wake_agent(
    request: Request,
    agent_id: str = Path(..., description="Agent ID"),
    user: dict = Depends(get_current_user),
):
    """唤醒 Agent"""
    request_id = _get_request_id(request)

    agent = _get_agent(agent_id, user)
    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

    sleep_manager = _get_sleep_manager(agent_id, user)

    # 唤醒 Agent
    if sleep_manager and hasattr(sleep_manager, "wake"):
        try:
            sleep_manager.wake()
        except Exception as e:
            logger.warning("Failed to wake agent: %s", e)

    # 闭环修复：状态页按派生 isInSleep（tracker 阶段也算睡眠）显示唤醒按钮；
    # 此前 /wake 只结束手动会话，自动阶段推进链不受影响 → 按钮点了阶段不回落，
    # 15s 轮询后页面原样。唤醒语义 = 回到活动：tracker 复位活动时钟并回落阶段
    tracker = getattr(agent, "idle_tracker", None)
    if tracker is not None and hasattr(tracker, "record_activity"):
        try:
            tracker.record_activity()
        except Exception as e:
            logger.warning("Failed to reset idle tracker on wake: %s", e)

    return {
        "code": 0,
        "message": f"Agent '{agent_id}' woken up",
        "data": {"agent_id": agent_id, "status": "awake"},
        "request_id": request_id,
    }


@router.post("/{agent_id}/sleep")
async def start_sleep(
    request: Request,
    agent_id: str = Path(..., description="Agent ID"),
    user: dict = Depends(get_current_user),
    duration_minutes: Optional[int] = Query(default=None, ge=1, le=1440, description="睡眠时长(分钟)，缺省用设置值"),
):
    """启动 Agent 睡眠"""
    request_id = _get_request_id(request)

    agent = _get_agent(agent_id, user)
    if not agent:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

    sleep_manager = _get_sleep_manager(agent_id, user)
    effective_duration = duration_minutes

    # 启动睡眠
    with _memoryRequestScope(agent, user):
        if sleep_manager and hasattr(sleep_manager, "start_sleep"):
            try:
                result = sleep_manager.start_sleep(duration_minutes=duration_minutes)
                if isinstance(result, dict) and result.get("duration_minutes") is not None:
                    effective_duration = result.get("duration_minutes")
            except Exception as e:
                logger.warning("Failed to start sleep: %s", e)

    return {
        "code": 0,
        "message": f"Agent '{agent_id}' started sleeping",
        "data": {
            "agent_id": agent_id,
            "status": "sleeping",
            "duration_minutes": effective_duration,
        },
        "request_id": request_id,
    }
