from __future__ import annotations

"""
Neurova 自动化任务调度器核心模块

提供任务调度、执行、依赖管理等核心功能。
支持 Cron 表达式、间隔触发、条件触发等多种调度方式。
"""

import asyncio
import concurrent.futures
import json
import os
import threading
import time as _time
from neurova.core.logger import get_logger
import uuid
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import Enum
import zoneinfo
from threading import RLock
from typing import Any, Callable, Dict, List, Optional, Set

from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_EXECUTED
from apscheduler.executors.pool import ProcessPoolExecutor, ThreadPoolExecutor
from apscheduler.jobstores.memory import MemoryJobStore
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger
from neurova.core.data_root import callerPath
from neurova.core.lazy_singleton import lazySingleton

logger = get_logger(__name__)

# ============================================================
# 统一调度器：单一台账路径与旧台账收养
# ============================================================
# 旧 AgentScheduler 的 JSON 列表文件；只在首次缺失统一台账时一次性收养，
# 迁移完成后文件即改名为 .migrated，生产侧不再有第二份在役存储。
_SCHEDULER_TIMEZONE = "Asia/Shanghai"
_LEGACY_SCHEDULER_LEDGER_NAME = "scheduler_tasks.json"
_LEGACY_ACTION_TYPES = {
    "send_message": "agent",
    "execute_skill": "skill",
    "run_workflow": "workflow",
    "run_canvas": "canvas",
}
_DEFAULT_TYPE_ACTIONS = {
    "agent": "send_message",
    "skill": "execute_skill",
    "workflow": "run_workflow",
    "canvas": "run_canvas",
    "webhook": "webhook",
}

# ============================================================
# B-7 方案 B：调度域常驻重试事件循环 + 特性开关（2026-09-11 立项 v2 §8）
# ============================================================
# 背景（B7基线度量报告）：legacy 形态下重试链绑死在发起 job 的循环上，
# drain 语义要求 job 线程等整条链（含 2**n 退避 sleep）——10 并发重试链
# 占满 10 worker 达 7 秒（P2，调度停摆的直接来源）。方案 B 仅把重试出循环：
# per-job 循环隔离保留，重试体经 run_coroutine_threadsafe 提交到本域常驻
# 循环，退避期不再占用线程池 worker。
# 同型实现参照 neurova_recall._get_recall_loop（daemon、懒启动、线程存活
# 判据防竞态）——域内自持，不跨模块 import。

_SCHEDULER_EXEC_MODE_ENV = "NEUROVA_SCHEDULER_EXEC_MODE"
_RETRY_LOOP_THREAD_NAME = "neurova-scheduler-retry-loop"

_retry_loop_holder: Dict[str, Any] = {}
_retry_loop_lock = threading.Lock()


def _get_exec_mode() -> str:
    """读调度器执行模式开关；每次决策点调用时读取（测试可 monkeypatch env）。

    - ``legacy``（默认）：重试任务 spawn 在发起 job 的事件循环上（台账 #7 形态）
    - ``shared``：重试任务提交到调度域常驻循环（B-7 方案 B）
    未知值一律归一化为 legacy（kill switch：清掉 env 即回滚）。
    """
    mode = os.environ.get(_SCHEDULER_EXEC_MODE_ENV, "legacy").strip().lower()
    return "shared" if mode == "shared" else "legacy"


def _get_retry_loop() -> "asyncio.AbstractEventLoop":
    """取（或懒启动）调度域常驻重试事件循环；线程存活即视为有效。"""
    with _retry_loop_lock:
        entry = _retry_loop_holder.get("entry")
        if entry is not None:
            loop, thread = entry
            if thread.is_alive():
                return loop
        loop = asyncio.new_event_loop()
        thread = threading.Thread(
            target=loop.run_forever, name=_RETRY_LOOP_THREAD_NAME, daemon=True
        )
        thread.start()
        _retry_loop_holder["entry"] = (loop, thread)
        return loop


def _shutdown_retry_loop(timeout: float = 5.0) -> None:
    """停机收口：先取消循环上残留协程，再停线程、close 循环（stop()/测试用）。

    先 cancel 后 close——防"close 时仍有任务在跑"的窗口竞态（立项 §5）。
    """
    with _retry_loop_lock:
        entry = _retry_loop_holder.pop("entry", None)
    if entry is None:
        return
    loop, thread = entry

    async def _drain():
        current = asyncio.current_task()
        pending = [t for t in asyncio.all_tasks() if t is not current]
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    try:
        asyncio.run_coroutine_threadsafe(_drain(), loop).result(timeout=timeout)
    except Exception:
        logger.exception("Scheduler retry loop drain on shutdown failed")
    loop.call_soon_threadsafe(loop.stop)
    thread.join(timeout=timeout)
    loop.close()

# ============================================================
# 枚举定义
# ============================================================


class TaskType(str, Enum):
    """任务类型"""

    AGENT = "agent"
    WORKFLOW = "workflow"
    SKILL = "skill"
    CANVAS = "canvas"
    SCRIPT = "script"
    WEBHOOK = "webhook"
    CUSTOM = "custom"


class TriggerType(str, Enum):
    """触发类型"""

    CRON = "cron"
    INTERVAL = "interval"
    MANUAL = "manual"
    CONDITION = "condition"
    EVENT = "event"


class TaskStatus(str, Enum):
    """任务状态"""

    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"


class TaskPriority(str, Enum):
    """任务优先级"""

    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    CRITICAL = "critical"


# ============================================================
# 数据模型
# ============================================================


@dataclass
class ScheduleConfig:
    """调度配置"""

    type: TriggerType = TriggerType.CRON
    cron: Optional[str] = None
    interval_seconds: Optional[int] = None
    timezone: str = "Asia/Shanghai"
    start_date: Optional[datetime] = None
    end_date: Optional[datetime] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "type": self.type.value if isinstance(self.type, Enum) else self.type,
            "cron": self.cron,
            "interval_seconds": self.interval_seconds,
            "timezone": self.timezone,
            "start_date": self.start_date.isoformat() if self.start_date else None,
            "end_date": self.end_date.isoformat() if self.end_date else None,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ScheduleConfig":
        return cls(
            type=TriggerType(data.get("type", "cron")),
            cron=data.get("cron"),
            interval_seconds=data.get("interval_seconds"),
            timezone=data.get("timezone", "Asia/Shanghai"),
            start_date=datetime.fromisoformat(data["start_date"]) if data.get("start_date") else None,
            end_date=datetime.fromisoformat(data["end_date"]) if data.get("end_date") else None,
        )


@dataclass
class TaskRequest:
    """任务请求配置"""

    type: TaskType = TaskType.AGENT
    agent_id: Optional[str] = None
    workflow_id: Optional[str] = None
    script: Optional[str] = None
    webhook_url: Optional[str] = None
    input: Dict[str, Any] = field(default_factory=dict)
    timeout: int = 300
    retry_on_failure: bool = False
    max_retries: int = 3

    def to_dict(self) -> Dict[str, Any]:
        return {
            "type": self.type.value if isinstance(self.type, Enum) else self.type,
            "agent_id": self.agent_id,
            "workflow_id": self.workflow_id,
            "script": self.script,
            "webhook_url": self.webhook_url,
            "input": self.input,
            "timeout": self.timeout,
            "retry_on_failure": self.retry_on_failure,
            "max_retries": self.max_retries,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "TaskRequest":
        return cls(
            type=TaskType(data.get("type", "agent")),
            agent_id=data.get("agent_id"),
            workflow_id=data.get("workflow_id"),
            script=data.get("script"),
            webhook_url=data.get("webhook_url"),
            input=data.get("input", {}),
            timeout=data.get("timeout", 300),
            retry_on_failure=data.get("retry_on_failure", False),
            max_retries=data.get("max_retries", 3),
        )


@dataclass
class TaskDependency:
    """任务依赖"""

    task_id: str
    type: str = "blocks"  # blocks, waits_for, runs_after

    def to_dict(self) -> Dict[str, str]:
        return {"task_id": self.task_id, "type": self.type}

    @classmethod
    def from_dict(cls, data: Dict[str, str]) -> "TaskDependency":
        return cls(task_id=data["task_id"], type=data.get("type", "blocks"))


@dataclass
class RetryPolicy:
    """重试策略"""

    enabled: bool = False
    max_attempts: int = 3
    retry_delay_seconds: int = 60
    exponential_backoff: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "RetryPolicy":
        return cls(**data) if data else cls()


@dataclass
class NotificationConfig:
    """通知配置"""

    on_success: bool = False
    on_failure: bool = True
    channels: List[str] = field(default_factory=lambda: ["in_app"])
    webhook_url: Optional[str] = None
    email_recipients: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "NotificationConfig":
        return cls(**data) if data else cls()


def computeNextRun(
    cron_expression: Optional[str] = None,
    interval_seconds: Optional[int] = None,
    after: Optional[float] = None,
) -> Optional[float]:
    """计算下一次触发时间戳（统一调度器与旧 cron 语义共用的唯一算法）。

    - interval_seconds > 0 优先：after + interval_seconds（0/None 不吞掉 cron 分支）；
    - cron 5 段（分 时 日 月 周）：APScheduler 语义（day_of_week 0=周一），时区 Asia/Shanghai；
    - 两者皆无或表达式不可解析 → None（不抛异常，由调用方决定是否拒绝创建）。
    """
    try:
        if interval_seconds is not None and int(interval_seconds) > 0:
            base = after if after is not None else _time.time()
            return base + int(interval_seconds)
        if cron_expression:
            parts = str(cron_expression).split()
            if len(parts) < 5:
                return None
            tz = zoneinfo.ZoneInfo(_SCHEDULER_TIMEZONE)
            base = after if after is not None else _time.time()
            trigger = CronTrigger(
                minute=parts[0], hour=parts[1], day=parts[2],
                month=parts[3], day_of_week=parts[4], timezone=tz,
            )
            nxt = trigger.get_next_fire_time(None, datetime.fromtimestamp(base, tz=tz))
            return nxt.timestamp() if nxt is not None else None
    except Exception as exc:  # noqa: BLE001 - 不可解析表达式按无下次时间处理
        logger.debug("computeNextRun 忽略不可解析的调度表达式: %s", exc)
        return None
    return None


def _epochOrNone(value: Any) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.timestamp()
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        logger.debug("时间戳字段非法（按 None 处理）: %r (%s)", value, exc)
        return None


def _datetimeFromEpoch(epoch: float) -> datetime:
    """epoch 秒 → 调度时区的 aware datetime（单源 `_SCHEDULER_TIMEZONE`）。"""
    return datetime.fromtimestamp(epoch, tz=zoneinfo.ZoneInfo(_SCHEDULER_TIMEZONE))


def _parseDatetime(value: Any, default: Optional[datetime] = None) -> Optional[datetime]:
    if value is None or value == "":
        return default
    if isinstance(value, datetime):
        return value
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value)
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return default


@dataclass
class AutomationTask:
    """自动化任务"""

    id: str
    name: str
    description: Optional[str] = None
    type: TaskType = TaskType.AGENT
    enabled: bool = True
    priority: TaskPriority = TaskPriority.NORMAL
    schedule: Optional[ScheduleConfig] = None
    request: Optional[TaskRequest] = None
    dependencies: List[TaskDependency] = field(default_factory=list)
    retry_policy: Optional[RetryPolicy] = None
    notifications: Optional[NotificationConfig] = None
    max_execution_time: int = 3600
    tags: List[str] = field(default_factory=list)
    created_by: Optional[str] = None
    created_at: datetime = field(default_factory=datetime.now)
    updated_at: datetime = field(default_factory=datetime.now)
    last_run_at: Optional[datetime] = None
    next_run_at: Optional[datetime] = None
    run_count: int = 0
    success_count: int = 0
    failure_count: int = 0
    # 统一承载 Agent cron 面（Action 名称 / 属主 / 次数上限 / 公开状态 / 结果摘要）
    action: Optional[str] = None
    owner_user_id: Optional[str] = None
    max_runs: Optional[int] = None
    status: str = "pending"
    scheduled_at: Optional[float] = None
    last_result: Optional[Any] = None
    last_error: Optional[str] = None

    def __post_init__(self) -> None:
        """M-09 硬闸：SCRIPT 任务禁止创建（受限 exec 可经类内省逃逸）。

        原 `ScriptTaskExecutor` 的白名单 builtins 仍拦不住
        `().__class__.__bases__[0].__subclasses__()` 类内省逃逸；当前唯一
        AutomationTask 构造点 projects_api 只建 WORKFLOW，属潜伏面。在构造处
        显式拒绝全部 SCRIPT 形态（含 task.type 与 request.type 错配），防未来
        新增入口无意打开；真要启用须先改成子进程沙箱并同批更新本守卫。
        """
        requestType = self.request.type if self.request is not None else None
        if self.type == TaskType.SCRIPT or requestType == TaskType.SCRIPT:
            raise ValueError(
                "SCRIPT 定时任务已被禁用：受限 exec 存在类内省逃逸面，"
                "禁止通过任务体系创建脚本任务（需先改子进程沙箱）"
            )
        typeValue = self.type.value if isinstance(self.type, Enum) else str(self.type)
        if not self.action:
            self.action = _DEFAULT_TYPE_ACTIONS.get(typeValue, typeValue)
        if not self.enabled and self.status == "pending":
            self.status = "paused"

    # ── 统一外部面属性（从 schedule/request 单源派生，不另存第二份） ──
    @property
    def task_id(self) -> str:
        return self.id

    @property
    def agent_id(self) -> str:
        return str(self.request.agent_id or "") if self.request is not None else ""

    @agent_id.setter
    def agent_id(self, value: str) -> None:
        if self.request is None:
            self.request = TaskRequest(type=self.type, agent_id=value)
        else:
            self.request.agent_id = value

    @property
    def cron_expression(self) -> Optional[str]:
        if self.schedule is not None and self.schedule.type == TriggerType.CRON:
            return self.schedule.cron
        return None

    @cron_expression.setter
    def cron_expression(self, value: Optional[str]) -> None:
        if self.schedule is None:
            self.schedule = ScheduleConfig(type=TriggerType.CRON, cron=value)
        else:
            self.schedule.type = TriggerType.CRON
            self.schedule.cron = value
            self.schedule.interval_seconds = None

    @property
    def interval_seconds(self) -> Optional[int]:
        if self.schedule is not None:
            return self.schedule.interval_seconds
        return None

    @interval_seconds.setter
    def interval_seconds(self, value: Optional[int]) -> None:
        if self.schedule is None:
            self.schedule = ScheduleConfig(type=TriggerType.INTERVAL, interval_seconds=value)
        else:
            self.schedule.type = TriggerType.INTERVAL
            self.schedule.interval_seconds = value
            self.schedule.cron = None

    @property
    def parameters(self) -> Dict[str, Any]:
        return dict(self.request.input or {}) if self.request is not None else {}

    @parameters.setter
    def parameters(self, value: Dict[str, Any]) -> None:
        if self.request is None:
            self.request = TaskRequest(type=self.type, input=dict(value or {}))
        else:
            self.request.input = dict(value or {})

    def to_api_dict(self) -> Dict[str, Any]:
        """`/v1/scheduler` 兼容读取面（时间戳以 epoch 秒暴露，非第二份存储）。"""
        return {
            "task_id": self.id,
            "name": self.name,
            "description": self.description or "",
            "scheduled_at": self.scheduled_at,
            "interval_seconds": self.interval_seconds,
            "cron_expression": self.cron_expression,
            "agent_id": self.agent_id,
            "action": self.action or _DEFAULT_TYPE_ACTIONS.get(
                self.type.value if isinstance(self.type, Enum) else str(self.type), ""
            ),
            "parameters": self.parameters,
            "status": self.status,
            "created_at": _epochOrNone(self.created_at) or 0.0,
            "updated_at": _epochOrNone(self.updated_at) or 0.0,
            "last_run_at": _epochOrNone(self.last_run_at),
            "next_run_at": _epochOrNone(self.next_run_at),
            "run_count": self.run_count,
            "max_runs": self.max_runs,
        }

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "type": self.type.value if isinstance(self.type, Enum) else self.type,
            "enabled": self.enabled,
            "priority": self.priority.value if isinstance(self.priority, Enum) else self.priority,
            "schedule": self.schedule.to_dict() if self.schedule else None,
            "request": self.request.to_dict() if self.request else None,
            "dependencies": [d.to_dict() for d in self.dependencies],
            "retry_policy": self.retry_policy.to_dict() if self.retry_policy else None,
            "notifications": self.notifications.to_dict() if self.notifications else None,
            "max_execution_time": self.max_execution_time,
            "tags": self.tags,
            "created_by": self.created_by,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "last_run_at": self.last_run_at.isoformat() if self.last_run_at else None,
            "next_run_at": self.next_run_at.isoformat() if self.next_run_at else None,
            "run_count": self.run_count,
            "success_count": self.success_count,
            "failure_count": self.failure_count,
            "action": self.action,
            "owner_user_id": self.owner_user_id,
            "max_runs": self.max_runs,
            "status": self.status,
            "scheduled_at": self.scheduled_at,
            "last_result": self.last_result,
            "last_error": self.last_error,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "AutomationTask":
        schedule = ScheduleConfig.from_dict(data["schedule"]) if data.get("schedule") else None
        request = TaskRequest.from_dict(data["request"]) if data.get("request") else None
        dependencies = [TaskDependency.from_dict(d) for d in data.get("dependencies", [])]
        retry_policy = RetryPolicy.from_dict(data.get("retry_policy")) if data.get("retry_policy") else None
        notifications = NotificationConfig.from_dict(data.get("notifications")) if data.get("notifications") else None

        return cls(
            id=data["id"],
            name=data["name"],
            description=data.get("description"),
            type=TaskType(data.get("type", "agent")),
            enabled=data.get("enabled", True),
            priority=TaskPriority(data.get("priority", "normal")),
            schedule=schedule,
            request=request,
            dependencies=dependencies,
            retry_policy=retry_policy,
            notifications=notifications,
            max_execution_time=data.get("max_execution_time", 3600),
            tags=data.get("tags", []),
            created_by=data.get("created_by"),
            created_at=_parseDatetime(data.get("created_at"), datetime.now()),
            updated_at=_parseDatetime(data.get("updated_at"), datetime.now()),
            last_run_at=_parseDatetime(data.get("last_run_at")),
            next_run_at=_parseDatetime(data.get("next_run_at")),
            run_count=data.get("run_count", 0),
            success_count=data.get("success_count", 0),
            failure_count=data.get("failure_count", 0),
            action=data.get("action"),
            owner_user_id=data.get("owner_user_id"),
            max_runs=data.get("max_runs"),
            status=data.get("status", "pending"),
            scheduled_at=data.get("scheduled_at"),
            last_result=data.get("last_result"),
            last_error=data.get("last_error"),
        )


@dataclass
class TaskExecution:
    """任务执行记录"""

    id: str
    task_id: str
    task_name: str = ""
    status: TaskStatus = TaskStatus.PENDING
    triggered_by: str = "manual"
    started_at: datetime = field(default_factory=datetime.now)
    ended_at: Optional[datetime] = None
    duration_ms: Optional[int] = None
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    logs: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "task_id": self.task_id,
            "task_name": self.task_name,
            "status": self.status.value if isinstance(self.status, Enum) else self.status,
            "triggered_by": self.triggered_by,
            "started_at": self.started_at.isoformat(),
            "ended_at": self.ended_at.isoformat() if self.ended_at else None,
            "duration_ms": self.duration_ms,
            "result": self.result,
            "error": self.error,
            "logs": self.logs,
            "metadata": self.metadata,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "TaskExecution":
        return cls(
            id=data["id"],
            task_id=data["task_id"],
            task_name=data.get("task_name", ""),
            status=TaskStatus(data.get("status", "pending")),
            triggered_by=data.get("triggered_by", "manual"),
            started_at=datetime.fromisoformat(data["started_at"]) if data.get("started_at") else datetime.now(),
            ended_at=datetime.fromisoformat(data["ended_at"]) if data.get("ended_at") else None,
            duration_ms=data.get("duration_ms"),
            result=data.get("result"),
            error=data.get("error"),
            logs=data.get("logs", []),
            metadata=data.get("metadata", {}),
        )


# ============================================================
# 任务执行器接口
# ============================================================


class TaskExecutor(ABC):
    """任务执行器抽象基类"""

    @abstractmethod
    async def execute(self, task: AutomationTask, execution: TaskExecution) -> Dict[str, Any]:
        """执行任务并返回结果"""

    @abstractmethod
    async def validate(self, task: AutomationTask) -> tuple[bool, Optional[str]]:
        """验证任务配置是否有效"""


def _resolveTaskAgent(task: AutomationTask):
    """从实装的应用状态解析任务目标 Agent（指定 id 优先，缺省回退 default）。

    统一调度器同时承接平台任务与旧 agent cron 面：`neurova.api.app._app_state`
    是运行时装配面，`endpoints.get_app_state()` 是初始化后回写面；两处任一处
    装了就取，不强制要求后者存在（测试与早启动期只装前者）。
    """
    app_state = None
    try:
        from neurova.api.app import get_app_state

        app_state = get_app_state()
    except Exception:  # noqa: BLE001 - 装配面缺席按无 Agent 如实失败
        app_state = None

    agents: Dict[str, Any] = {}
    default_agent = None
    if isinstance(app_state, dict):
        agents = app_state.get("agents") or {}
    elif app_state is not None:
        agents = getattr(app_state, "agents", {}) or {}
        default_agent = getattr(app_state, "default_agent", None)
    requested = str(task.agent_id or "")
    agent = agents.get(requested) if requested else None
    if agent is None:
        try:
            from neurova.api.endpoints import get_app_state as get_endpoint_state

            state = get_endpoint_state() or {}
            if isinstance(state, dict):
                endpoint_agents = state.get("agents") or {}
                if endpoint_agents:
                    agents = agents or endpoint_agents
                    agent = agents.get(requested) if requested else None
                    if agent is None:
                        agent = endpoint_agents.get(requested) if requested else None
                        if agent is None:
                            agent = default_agent or endpoint_agents.get("default")
        except Exception:  # noqa: BLE001 - 回退读取失败不影响结论
            pass
    if agent is None:
        agent = default_agent or agents.get("default")
    return agent, requested


class AgentTaskExecutor(TaskExecutor):
    """Agent 任务执行器"""

    def __init__(self, agent_manager=None):
        self.agent_manager = agent_manager

    async def execute(self, task: AutomationTask, execution: TaskExecution) -> Dict[str, Any]:
        """通过 Agent 执行任务"""
        try:
            agent, requested = _resolveTaskAgent(task)
            if not agent:
                detail = f"Agent {requested} not found" if requested else "Agent not found"
                return {"success": False, "error": detail}

            input_data = task.request.input if task.request else {}
            message = input_data.get("message", "")
            if not message:
                return {"success": False, "error": "No message provided"}

            # 执行 Agent
            # S7 修复 (B-2 #10): 不注入 {"history": []},让 agent.chat() 从 session 恢复历史.
            # P1 修复: agent.chat 是协程，必须 await，否则任务从不真正执行。
            result = await agent.chat(message, stream=False)

            return {
                "success": True,
                "result": result,
                "agent_id": requested or getattr(getattr(agent, "config", None), "agent_id", None),
            }
        except Exception as e:
            logger.exception("Agent task execution failed: %s", e)
            return {"success": False, "error": str(e)}

    async def validate(self, task: AutomationTask) -> tuple[bool, Optional[str]]:
        """验证 Agent 任务（agent_id 留空时执行期回退 default，不在此拒掉）"""
        if not task.request:
            return False, "Task request is required"
        return True, None


class SkillTaskExecutor(TaskExecutor):
    """技能定时执行器（旧 execute_skill 动作并入统一内核）"""

    async def execute(self, task: AutomationTask, execution: TaskExecution) -> Dict[str, Any]:
        agent, requested = _resolveTaskAgent(task)
        if not agent:
            detail = f"Agent {requested} not found" if requested else "Agent not found"
            return {"success": False, "error": detail}
        input_data = task.request.input if task.request else {}
        skill_id = str(input_data.get("skill_id") or "").strip()
        if not skill_id:
            return {"success": False, "error": "execute_skill requires parameters.skill_id"}
        executor = getattr(agent, "tool_executor", None)
        if executor is None:
            return {"success": False, "error": "agent tool executor not available"}
        try:
            result = await executor.execute_skill_tool(skill_id, dict(input_data))
            if not isinstance(result, dict):
                return {"success": True, "result": result}
            if "success" not in result:
                result = dict(result)
                result["success"] = not bool(result.get("error"))
            return result
        except Exception as e:
            logger.exception("Skill task execution failed: %s", e)
            return {"success": False, "error": str(e)}

    async def validate(self, task: AutomationTask) -> tuple[bool, Optional[str]]:
        if not task.request:
            return False, "Task request is required"
        if not str((task.request.input or {}).get("skill_id") or "").strip():
            return False, "Skill ID is required"
        return True, None


class CanvasTaskExecutor(TaskExecutor):
    """画布定时执行器（旧 run_canvas 动作并入统一内核）"""

    async def execute(self, task: AutomationTask, execution: TaskExecution) -> Dict[str, Any]:
        try:
            input_data = dict((task.request.input if task.request else {}) or {})
            canvas_id = str(input_data.get("canvas_id") or "").strip()
            if not canvas_id:
                return {"success": False, "error": "run_canvas requires parameters.canvas_id"}
            from neurova.collaboration.canvas_bridge import canvas_to_workflow
            from neurova.collaboration.canvas_store import get_canvas_store
            from neurova.collaboration.neurflow.execution_engine import get_workflow_executor

            user_id = input_data.get("user_id") or None
            record = get_canvas_store().get(canvas_id, requester_id=None)
            if record is None:
                return {"success": False, "error": f"canvas not found: {canvas_id}"}
            workflow = canvas_to_workflow(record, name=record.get("name") or canvas_id)
            inputs = input_data.get("inputs") or {}
            executor = get_workflow_executor()
            instance = executor.create_instance(
                workflow, inputs=inputs, user_id=user_id or "default"
            )
            instance = await executor.execute(
                workflow=workflow,
                inputs=inputs,
                user_id=user_id or "default",
                instance=instance,
            )
            status = getattr(instance.status, "value", instance.status)
            return {
                "success": str(status) in ("completed", "succeeded", "success"),
                "status": str(status),
                "outputs": getattr(instance, "outputs", None) or {},
                "error": getattr(instance, "error", None),
            }
        except Exception as e:
            logger.exception("Canvas task execution failed: %s", e)
            return {"success": False, "error": str(e)}

    async def validate(self, task: AutomationTask) -> tuple[bool, Optional[str]]:
        if not task.request:
            return False, "Task request is required"
        if not str((task.request.input or {}).get("canvas_id") or "").strip():
            return False, "Canvas ID is required"
        return True, None


class WorkflowTaskExecutor(TaskExecutor):
    """工作流任务执行器（P1 Step 1 双引擎统一）

    纯派发逻辑：加载与执行通过注入完成（loader/runner 由装配方提供，
    见 neurflow_api 注册处）。loader 侧负责 PUBLISHED 校验——
    仅已发布工作流可被调度触发。
    旧 WorkflowRunner 路径仅保留引用供审计，不再默认使用。
    """

    def __init__(
        self,
        workflow_runner=None,
        workflow_loader=None,
        workflow_runner_callable=None,
    ):
        self.workflow_runner = workflow_runner
        self._workflow_loader = workflow_loader
        self._run_callable = workflow_runner_callable

    async def dispatch_neurflow(
        self, target_key: str, inputs: Dict[str, Any]
    ) -> Dict[str, Any]:
        """把工作流标识 + inputs 派发到 Neurflow 引擎执行。

        返回统一信封：{success, execution_id, status, outputs[, error]}。
        """
        if self._workflow_loader is None or self._run_callable is None:
            logger.warning("loader or runner not injected; cannot dispatch")
            return {"success": False, "error": "DISPATCH_NOT_CONFIGURED"}

        try:
            workflow = self._workflow_loader(target_key)
            if not workflow:
                logger.info("dispatch target workflow missing: %s", target_key)
                return {
                    "success": False,
                    "error": "WORKFLOW_NOT_FOUND",
                    "workflow_id": target_key,
                }

            instance = await self._run_callable(workflow, inputs)
            status_value = getattr(instance, "status", None)
            return {
                "success": getattr(status_value, "value", "") == "completed",
                "execution_id": getattr(instance, "id", None),
                "status": getattr(status_value, "value", None),
                "outputs": getattr(instance, "outputs", None),
                "error": getattr(instance, "error", None),
                "workflow_id": target_key,
            }
        except Exception:
            logger.exception("Neurflow dispatch failed")
            return {"success": False, "error": "NEURFLOW_DISPATCH_FAILED"}

    async def execute(self, task: AutomationTask, execution: TaskExecution) -> Dict[str, Any]:
        """执行工作流任务（统一走 Neurflow 引擎）"""
        try:
            request = getattr(task, "request", None)
            ref = getattr(request, "workflow_id", None) if request is not None else None
            if not ref:
                return {"success": False, "error": "Workflow ID is required"}

            input_data = getattr(request, "input", None) or {}
            if isinstance(input_data, dict) and "workflow_id" in input_data and "inputs" in input_data:
                input_data = dict(input_data.get("inputs") or {})
            return await self.dispatch_neurflow(ref, input_data)
        except Exception:
            logger.exception("Workflow task execution failed")
            return {"success": False, "error": "WORKFLOW_TASK_FAILED"}

    async def validate(self, task: AutomationTask) -> tuple[bool, Optional[str]]:
        """验证工作流任务"""
        if not task.request or not task.request.workflow_id:
            return False, "Workflow ID is required"
        return True, None


class WebhookTaskExecutor(TaskExecutor):
    """Webhook 任务执行器"""

    async def execute(self, task: AutomationTask, execution: TaskExecution) -> Dict[str, Any]:
        """执行 Webhook 任务"""
        try:
            from neurova.security import safe_fetch

            webhook_url = task.request.webhook_url if task.request else None
            if not webhook_url:
                return {"success": False, "error": "Webhook URL is required"}

            input_data = task.request.input if task.request else {}
            response = await asyncio.to_thread(
                safe_fetch.safe_fetch,
                webhook_url,
                method="POST",
                headers={"Content-Type": "application/json"},
                data=json.dumps(input_data, ensure_ascii=False).encode("utf-8"),
                timeout=30,
            )
            result = (
                response.json()
                if response.headers.get("content-type", "").startswith("application/json")
                else response.text
            )
            return {
                "success": response.status < 400,
                "status_code": response.status,
                "result": result,
            }
        except safe_fetch.HTTPStatusError as e:
            return {"success": False, "status_code": e.status, "result": None}
        except Exception as e:
            logger.exception("Webhook task execution failed: %s", e)
            return {"success": False, "error": str(e)}

    async def validate(self, task: AutomationTask) -> tuple[bool, Optional[str]]:
        """验证 Webhook 任务"""
        if not task.request or not task.request.webhook_url:
            return False, "Webhook URL is required"
        if not task.request.webhook_url.startswith(("http://", "https://")):
            return False, "Invalid webhook URL"
        return True, None


class ScriptTaskExecutor(TaskExecutor):
    """脚本任务执行器"""

    def __init__(self):
        self._script_globals: Dict[str, Any] = {}
        self._script_locals: Dict[str, Any] = {}

    async def execute(self, task: AutomationTask, execution: TaskExecution) -> Dict[str, Any]:
        """执行脚本任务"""
        try:
            script = task.request.script if task.request else None
            if not script:
                return {"success": False, "error": "Script is required"}

            input_data = task.request.input if task.request else {}

            # P2-12（审计 2026-09-11）：原实现传入完整 builtins 模块却自名
            # "安全执行环境"——脚本可 __import__('os').system 任意执行。
            # 改受限 builtins 白名单（无 __import__/open/eval/exec/compile）。
            # 注意：CPython 下类对象内省逃逸面仍在，真正隔离需子进程沙箱，
            # 当前 SCRIPT 任务无外部 API 入口，属纵深防御收口。
            safe_globals = {
                "__builtins__": {
                    "abs": abs, "all": all, "any": any, "bool": bool, "dict": dict,
                    "enumerate": enumerate, "float": float, "int": int, "len": len,
                    "list": list, "max": max, "min": min, "print": print,
                    "range": range, "round": round, "set": set, "sorted": sorted,
                    "str": str, "sum": sum, "tuple": tuple, "zip": zip,
                },
                "input": input_data,
                "task": task.to_dict(),
                "execution": execution.to_dict(),
            }
            safe_locals: Dict[str, Any] = {"result": None, "error": None}

            # 执行脚本
            exec(script, safe_globals, safe_locals)

            return {
                "success": safe_locals.get("error") is None,
                "result": safe_locals.get("result"),
                "output": safe_locals.get("output"),
                "error": safe_locals.get("error"),
            }
        except Exception as e:
            logger.exception("Script task execution failed: %s", e)
            return {"success": False, "error": str(e)}

    async def validate(self, task: AutomationTask) -> tuple[bool, Optional[str]]:
        """验证脚本任务"""
        if not task.request or not task.request.script:
            return False, "Script is required"
        return True, None


# ============================================================
# 任务调度器核心
# ============================================================


def _taskFromLegacyScheduledRecord(raw: Dict[str, Any]) -> AutomationTask:
    """旧 `scheduler_tasks.json`（list-of-dict）单行 → 统一 AutomationTask。"""
    action = str(raw.get("action") or "")
    parameters = dict(raw.get("parameters") or {})
    agent_id = str(raw.get("agent_id") or "")
    type_value = _LEGACY_ACTION_TYPES.get(action, "custom" if action else "agent")
    task_type = TaskType(type_value)
    workflow_id = None
    input_data = parameters
    if task_type == TaskType.WORKFLOW:
        workflow_id = str(parameters.get("workflow_id") or "") or None
    request = TaskRequest(
        type=task_type,
        agent_id=agent_id or None,
        workflow_id=workflow_id,
        input=input_data,
    )

    cron_expression = raw.get("cron_expression")
    interval_seconds = raw.get("interval_seconds")
    schedule = None
    try:
        interval_value = int(interval_seconds) if interval_seconds is not None else 0
    except (TypeError, ValueError):
        interval_value = 0
    if interval_value > 0:
        schedule = ScheduleConfig(type=TriggerType.INTERVAL, interval_seconds=interval_value)
    elif cron_expression:
        schedule = ScheduleConfig(type=TriggerType.CRON, cron=str(cron_expression))

    status = str(raw.get("status") or "pending")
    enabled = status in ("pending", "running") or (
        status == "completed" and raw.get("next_run_at") is not None
    )
    if status in ("paused", "cancelled", "failed"):
        enabled = False

    return AutomationTask(
        id=str(raw.get("task_id") or raw.get("id") or uuid.uuid4()),
        name=str(raw.get("name") or ""),
        description=raw.get("description"),
        type=task_type,
        enabled=enabled,
        schedule=schedule,
        request=request,
        action=action or None,
        owner_user_id=raw.get("owner_user_id") or None,
        max_runs=raw.get("max_runs"),
        status=status,
        scheduled_at=raw.get("scheduled_at"),
        created_at=_parseDatetime(raw.get("created_at"), datetime.now()),
        updated_at=_parseDatetime(raw.get("updated_at"), datetime.now()),
        last_run_at=_parseDatetime(raw.get("last_run_at")),
        next_run_at=_parseDatetime(raw.get("next_run_at")),
        run_count=int(raw.get("run_count") or 0),
        last_result=raw.get("last_result"),
        last_error=raw.get("last_error"),
    )


class TaskScheduler:
    """
    任务调度器核心类

    负责:
    - 任务的注册、启停
    - 调度器的启动和关闭
    - 任务的执行和监控
    - 执行历史的记录
    """

    _instance: Optional["TaskScheduler"] = None
    _lock = RLock()

    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        if hasattr(self, "_initialized"):
            return

        self._initialized = True
        self._tasks: Dict[str, AutomationTask] = {}
        self._executions: Dict[str, List[TaskExecution]] = {}
        self._running_executions: Dict[str, TaskExecution] = {}
        self._executors: Dict[TaskType, TaskExecutor] = {}
        self._scheduler: Optional[AsyncIOScheduler] = None
        self._apscheduler: Optional[BackgroundScheduler] = None
        # P2-4（审计 2026-09-11）：RLock——add/update/delete 持锁期间同步回调
        # _emit_event，事件处理器若回写调度器（add_task 等）非重入 Lock 同线程自死锁
        self._task_lock = RLock()
        self._event_handlers: List[Callable] = []
        self._dependency_graph: Dict[str, Set[str]] = {}  # task_id -> depends_on
        # 台账 #7（2026-09-11）：独立重试任务引用集（姿势同
        # multi_model_client._pending_tasks——持引用防 GC，done_callback 自清理）
        self._pending_retry_tasks: Set["asyncio.Task"] = set()
        # B-7 方案 B：shared 模式重试 future 引用集（run_coroutine_threadsafe
        # 返回的 concurrent.futures.Future——持引用防 GC，done_callback
        # 收割异常，防悬空 future 静默吞错）
        self._pending_retry_futures: Set["concurrent.futures.Future"] = set()

        # 注册默认执行器
        self._register_default_executors()

# 任务台账从纯内存升级为 JSON 落盘（本文件实测
# "台账内存 dict 重启丢"）。加载只读文件，不触盘写
        self._load_tasks_ledger()

        logger.info("TaskScheduler initialized")

    # ============================================================
    # 台账持久化
    # ============================================================

    def _ledger_path(self):

        return callerPath(os.environ.get("NEUROVA_SCHEDULER_LEDGER"), "agent_scheduler_tasks.json")

    def _legacy_ledger_path(self):
        return callerPath(None, _LEGACY_SCHEDULER_LEDGER_NAME)

    def _load_tasks_ledger(self) -> None:
        path = self._ledger_path()
        if not path.exists():
            # 升级收养：旧 AgentScheduler 的 list-of-dict 台账只在统一台账缺席时
            # 一次性迁入，迁移成功后旧文件改名 .migrated，此后只有统一台账在役。
            legacy = self._legacy_ledger_path()
            if legacy.exists() and legacy.resolve() != path.resolve():
                try:
                    raw_legacy = json.loads(legacy.read_text(encoding="utf-8"))
                except (json.JSONDecodeError, OSError) as e:
                    logger.error("旧调度台账读取失败（保留原文件，统一台账空载）: %s", e)
                    raw_legacy = None
                if isinstance(raw_legacy, list):
                    for item in raw_legacy:
                        if not isinstance(item, dict):
                            continue
                        try:
                            task = _taskFromLegacyScheduledRecord(item)
                            self._tasks[task.id] = task
                        except Exception as e:  # noqa: BLE001 - 单条坏行不拖垮整批迁移
                            logger.error("跳过损坏的旧调度任务行 %s: %s", str(item)[:80], e)
                    if self._tasks:
                        self._save_tasks_ledger()
                        backup = legacy.with_name(f"{legacy.name}.migrated-{int(_time.time())}")
                        try:
                            legacy.replace(backup)
                        except OSError as e:
                            logger.warning("旧调度台账已迁移但改名失败（%s）: %s", legacy, e)
                        logger.info(
                            "旧调度台账已迁入统一台账：%d 任务（源 %s）",
                            len(self._tasks), legacy,
                        )
                elif raw_legacy is not None:
                    logger.warning("旧调度台账格式非列表，未迁移: %s", legacy)
            self.recoverOrphanedRunning()
            return

        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            raw_tasks = data.get("tasks", {}) if isinstance(data, dict) else {}
        except (json.JSONDecodeError, OSError) as e:
            # 损坏台账：备份留证后空载——静默清空是数据销毁，静默崩溃是拒启动
            backup = path.with_name(f"{path.name}.corrupt-{int(_time.time())}")
            try:
                path.replace(backup)
                logger.error("调度台账损坏，已备份 %s 后以空台账启动: %s", backup, e)
            except OSError:
                logger.error("调度台账损坏且备份失败: %s", e)
            return
        for tid, raw in raw_tasks.items():
            try:
                self._tasks[tid] = AutomationTask.from_dict(raw)
            except Exception as e:  # noqa: BLE001 - 单条坏行不拖垮恢复
                logger.error("跳过损坏的调度任务台账行 %s: %s", tid, e)
        if self._tasks:
            logger.info("调度台账恢复完成: %d 任务", len(self._tasks))
        self.recoverOrphanedRunning()

    def recoverOrphanedRunning(self) -> List[str]:
        """启动恢复：上次进程遗留的 running 任务归一为 failed 并留痕。"""
        recovered: List[str] = []
        for task in self._tasks.values():
            if task.status != "running":
                continue
            task.status = "failed"
            task.last_error = "interrupted: process restarted while task was running"
            task.next_run_at = None
            task.updated_at = datetime.now()
            recovered.append(task.id)
        if recovered:
            self._save_tasks_ledger()
        for task_id in recovered:
            logger.warning("Recovered orphaned running task as failed after restart: %s", task_id)
        return recovered

    def _save_tasks_ledger(self) -> None:
        """原子落盘（temp+os.replace）。自持 _task_lock（RLock，与写路径重入安全）。"""
        try:
            path = self._ledger_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            with self._task_lock:
                payload = {
                    "version": 1,
                    "tasks": {tid: t.to_dict() for tid, t in self._tasks.items()},
                }
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2, default=str),
                encoding="utf-8",
            )
            os.replace(tmp, path)
        except Exception as e:  # noqa: BLE001 - 台账写失败不炸调度器本体
            logger.error("调度台账落盘失败: %s", e)

    def _register_default_executors(self):
        """注册默认任务执行器（agent cron 与平台自动化共用同一套执行器）"""
        self._executors[TaskType.AGENT] = AgentTaskExecutor()
        self._executors[TaskType.WORKFLOW] = self._buildDefaultWorkflowExecutor()
        self._executors[TaskType.SKILL] = SkillTaskExecutor()
        self._executors[TaskType.CANVAS] = CanvasTaskExecutor()
        self._executors[TaskType.WEBHOOK] = WebhookTaskExecutor()
        self._executors[TaskType.SCRIPT] = ScriptTaskExecutor()

    @staticmethod
    def _buildDefaultWorkflowExecutor() -> WorkflowTaskExecutor:
        """默认工作流执行器：惰性绑定 Neurflow 全局依赖，避免装配期循环导入。"""
        def workflow_loader(ref: str):
            from neurova.api.endpoints.neurflow_api import get_workflow_agent_deps

            return get_workflow_agent_deps()["load_published_workflow"](ref)

        async def workflow_runner(workflow, inputs):
            from neurova.api.endpoints.neurflow_api import get_workflow_agent_deps

            return await get_workflow_agent_deps()["run_workflow"](workflow, inputs)

        return WorkflowTaskExecutor(
            workflow_loader=workflow_loader,
            workflow_runner_callable=workflow_runner,
        )

    def register_executor(self, task_type: TaskType, executor: TaskExecutor):
        """注册自定义执行器"""
        self._executors[task_type] = executor
        logger.info("Registered executor for task type: %s", task_type.value)

    # ============================================================
    # 任务管理
    # ============================================================

    def addSystemJob(self, func, jobId: str, seconds: int) -> None:
        """系统级周期 job 注册口（W3 知识源 interval 同步等内部维护面）。

        任务体系的 TaskType/executor 是 Agent 任务语义；基础设施级周期调用
        （外部系统拉取等）不塞进那套语义，直接挂本调度器的 APScheduler——
        不新造第二台调度器（specs/2026-11-12 §5 通则）。APScheduler「未
        start 缓冲 job」的前提是实例已创建；本调度器是惰性单例、启动链若
        不显式 start 则 `_apscheduler` 恒为 None，add_job 会直接炸——所以
        system job 的前置（调度器在跑）在本公开面内自保证：未跑先 start。
        """
        from apscheduler.triggers.interval import IntervalTrigger

        with self._task_lock:
            if self._apscheduler is None or not self._apscheduler.running:
                self.start()
            self._apscheduler.add_job(
                func=func,
                trigger=IntervalTrigger(seconds=max(1, int(seconds))),
                id=str(jobId),
                replace_existing=True,
                misfire_grace_time=60,
            )

    def removeSystemJob(self, jobId: str) -> None:
        """摘除系统级周期 job（D2 运行时跟随的摘除半边）；不存在时幂等静默。"""
        with self._task_lock:
            try:
                self._apscheduler.remove_job(str(jobId))
            except Exception:
                pass  # job 本就不在 = 已摘除，幂等返回

    def _removeScheduledJob(self, task_id: str) -> None:
        if not self._apscheduler:
            return
        try:
            job = self._apscheduler.get_job(task_id)
        except Exception as e:  # noqa: BLE001 - 查询失败按无 job 处理但留痕
            logger.warning("查询调度 job 失败 %s: %s", task_id, e)
            return
        if job is None:
            return
        try:
            self._apscheduler.remove_job(task_id)
        except Exception as e:  # noqa: BLE001 - 已摘除/并发摘除按幂等
            logger.warning("移除调度 job 失败 %s: %s", task_id, e)

    def _computeTaskNextRun(self, task: AutomationTask) -> Optional[datetime]:
        if task.cron_expression:
            epoch = computeNextRun(cron_expression=task.cron_expression)
        elif task.interval_seconds:
            epoch = computeNextRun(interval_seconds=task.interval_seconds)
        else:
            epoch = None
        if epoch is not None:
            return _datetimeFromEpoch(epoch)
        if task.scheduled_at is not None:
            return _datetimeFromEpoch(task.scheduled_at)
        return None

    def _isRecurringTask(self, task: AutomationTask) -> bool:
        return bool(task.cron_expression or task.interval_seconds)

    def _maxRunsReached(self, task: AutomationTask) -> bool:
        return task.max_runs is not None and task.run_count >= task.max_runs

    def add_task(self, task: AutomationTask) -> bool:
        """添加任务"""
        with self._task_lock:
            try:
                if not self._validate_task(task):
                    return False
                if not task.status:
                    task.status = "pending" if task.enabled else "paused"

                self._tasks[task.id] = task
                self._executions[task.id] = []
                self._dependency_graph[task.id] = set()

                for dep in task.dependencies:
                    if dep.task_id in self._dependency_graph:
                        self._dependency_graph[dep.task_id].add(task.id)

                if task.enabled and self._apscheduler and (task.schedule or task.scheduled_at):
                    self._add_to_scheduler(task)

                logger.info("Task added: %s (%s)", task.id, task.name)
                self._save_tasks_ledger()
                self._emit_event("task_added", task)
                return True
            except Exception as e:
                logger.exception("Failed to add task: %s", e)
                return False

    def update_task(self, task_id: str, updates: Dict[str, Any]) -> Optional[AutomationTask]:
        """更新任务（平台字段与旧 agent cron 字段共用同一写入路径）。

        所有校验先于字段写入；非法 cron/interval/max_runs 抛 ValueError（API/工具
        层转 4xx/错误信封），不留下半截修改。
        """
        with self._task_lock:
            task = self._tasks.get(task_id)
            if task is None:
                return None

            try:
                pending_updates = dict(updates or {})
                new_name = task.name
                if "name" in pending_updates and pending_updates["name"] is not None:
                    candidate = str(pending_updates["name"]).strip()
                    if candidate:
                        new_name = candidate

                new_description = task.description
                if "description" in pending_updates:
                    new_description = str(pending_updates["description"] or "")

                new_max_runs = task.max_runs
                if "max_runs" in pending_updates:
                    raw_max = pending_updates["max_runs"]
                    if raw_max in (None, ""):
                        new_max_runs = None
                    else:
                        try:
                            new_max_runs = int(raw_max)
                        except (TypeError, ValueError):
                            raise ValueError("max_runs 必须是整数") from None
                        if new_max_runs <= 0:
                            raise ValueError("max_runs 必须大于 0")

                new_cron = task.cron_expression
                new_interval = task.interval_seconds
                schedule_changed = False
                if "cron_expression" in pending_updates:
                    raw_cron = pending_updates["cron_expression"]
                    cron = str(raw_cron or "").strip() or None
                    if cron:
                        if len(cron.split()) != 5 or computeNextRun(cron_expression=cron) is None:
                            raise ValueError(
                                f"cron 表达式无法解析（需要 5 段：分 时 日 月 周）: {cron!r}"
                            )
                    if cron != task.cron_expression:
                        new_cron = cron
                        new_interval = None
                        schedule_changed = True

                if "interval_seconds" in pending_updates:
                    raw_interval = pending_updates["interval_seconds"]
                    if raw_interval in (None, ""):
                        interval = None
                    else:
                        try:
                            interval = int(raw_interval)
                        except (TypeError, ValueError):
                            raise ValueError("interval_seconds 必须是整数") from None
                        if interval <= 0:
                            raise ValueError("interval_seconds 必须大于 0")
                    if interval != task.interval_seconds:
                        new_interval = interval
                        new_cron = None
                        schedule_changed = True

                new_scheduled_at = task.scheduled_at
                scheduled_changed = False
                if "scheduled_at" in pending_updates:
                    raw_scheduled = pending_updates["scheduled_at"]
                    try:
                        new_scheduled_at = (
                            None if raw_scheduled in (None, "") else float(raw_scheduled)
                        )
                    except (TypeError, ValueError):
                        raise ValueError("scheduled_at 必须是时间戳数字") from None
                    scheduled_changed = new_scheduled_at != task.scheduled_at

                new_agent_id = task.agent_id
                agent_changed = False
                if "agent_id" in pending_updates:
                    new_agent_id = str(pending_updates["agent_id"] or "")
                    agent_changed = new_agent_id != task.agent_id

                new_parameters = task.parameters
                params_changed = False
                if "parameters" in pending_updates:
                    if not isinstance(pending_updates["parameters"], dict):
                        raise ValueError("parameters 必须是对象")
                    new_parameters = dict(pending_updates["parameters"])
                    params_changed = new_parameters != task.parameters

                new_action = task.action
                if "action" in pending_updates:
                    candidate_action = str(pending_updates["action"] or "").strip()
                    if candidate_action:
                        new_action = candidate_action

                # 全量校验通过后写入
                task.name = new_name
                task.description = new_description
                task.max_runs = new_max_runs
                if schedule_changed:
                    old_schedule = task.schedule
                    tz = old_schedule.timezone if old_schedule else _SCHEDULER_TIMEZONE
                    start_date = old_schedule.start_date if old_schedule else None
                    end_date = old_schedule.end_date if old_schedule else None
                    if new_cron:
                        task.schedule = ScheduleConfig(
                            type=TriggerType.CRON, cron=new_cron, timezone=tz,
                            start_date=start_date, end_date=end_date,
                        )
                    elif new_interval:
                        task.schedule = ScheduleConfig(
                            type=TriggerType.INTERVAL, interval_seconds=new_interval,
                            timezone=tz, start_date=start_date, end_date=end_date,
                        )
                    else:
                        task.schedule = None
                task.scheduled_at = new_scheduled_at
                if agent_changed or params_changed:
                    if task.request is None:
                        task.request = TaskRequest(
                            type=task.type, agent_id=new_agent_id or None,
                            input=dict(new_parameters),
                        )
                    else:
                        if agent_changed:
                            task.request.agent_id = new_agent_id or None
                        if params_changed:
                            task.request.input = dict(new_parameters)
                if "action" in pending_updates and new_action:
                    task.action = new_action
                if "enabled" in pending_updates:
                    task.enabled = bool(pending_updates["enabled"])
                    if not task.enabled:
                        task.status = "paused"
                    elif task.status == "paused":
                        task.status = "pending"
                task.updated_at = datetime.now()

                if schedule_changed or (scheduled_changed and task.schedule is None):
                    task.next_run_at = self._computeTaskNextRun(task)
                elif scheduled_changed and task.scheduled_at is not None and task.schedule is None:
                    task.next_run_at = datetime.fromtimestamp(task.scheduled_at)

                self._removeScheduledJob(task_id)
                if task.enabled and (task.schedule or task.scheduled_at) and self._apscheduler:
                    self._add_to_scheduler(task)

                logger.info("Task updated: %s", task_id)
                self._save_tasks_ledger()
                self._emit_event("task_updated", task)
                return task
            except ValueError:
                raise
            except Exception as e:
                logger.exception("Failed to update task: %s", e)
                return None

    def delete_task(self, task_id: str) -> bool:
        """删除任务"""
        with self._task_lock:
            if task_id not in self._tasks:
                return False

            try:
                self._removeScheduledJob(task_id)

                for other_id in self._dependency_graph:
                    self._dependency_graph[other_id].discard(task_id)

                self._dependency_graph.pop(task_id, None)
                del self._tasks[task_id]
                self._executions.pop(task_id, None)

                logger.info("Task deleted: %s", task_id)
                self._save_tasks_ledger()
                self._emit_event("task_deleted", {"task_id": task_id})
                return True
            except Exception as e:
                logger.exception("Failed to delete task: %s", e)
                return False

    def remove_task(self, task_id: str) -> bool:
        """旧 API 名：删除任务（与 delete_task 同一实现）。"""
        return self.delete_task(task_id)

    def cancel_task(self, task_id: str) -> Optional[AutomationTask]:
        """取消任务但保留记录（审计与状态可回溯）。"""
        with self._task_lock:
            task = self._tasks.get(task_id)
            if task is None:
                return None
            self._removeScheduledJob(task_id)
            task.status = "cancelled"
            task.enabled = False
            task.next_run_at = None
            task.updated_at = datetime.now()
            self._save_tasks_ledger()
            self._emit_event("task_cancelled", task)
            return task

    def pause_task(self, task_id: str) -> Optional[AutomationTask]:
        """暂停任务（仅 pending/running 允许；重复暂停返回 None→409）。"""
        with self._task_lock:
            task = self._tasks.get(task_id)
            if task is None or task.status not in ("pending", "running"):
                return None
            self._removeScheduledJob(task_id)
            task.status = "paused"
            task.enabled = False
            task.updated_at = datetime.now()
            self._save_tasks_ledger()
            self._emit_event("task_paused", task)
            return task

    def resume_task(self, task_id: str) -> Optional[AutomationTask]:
        """恢复暂停任务（next_run_at 自现在重算，不补跑停摆窗口）。"""
        with self._task_lock:
            task = self._tasks.get(task_id)
            if task is None or task.status != "paused":
                return None
            task.status = "pending"
            task.enabled = True
            task.updated_at = datetime.now()
            task.next_run_at = self._computeTaskNextRun(task)
            if self._apscheduler and (task.schedule or task.scheduled_at):
                self._add_to_scheduler(task)
            self._save_tasks_ledger()
            self._emit_event("task_resumed", task)
            return task

    def schedule_task(
        self,
        name: str,
        action: str,
        agent_id: str = "",
        scheduled_at: Optional[float] = None,
        interval_seconds: Optional[int] = None,
        parameters: Optional[Dict[str, Any]] = None,
        cron_expression: Optional[str] = None,
        owner_user_id: str = "",
        max_runs: Optional[int] = None,
        description: str = "",
    ) -> AutomationTask:
        """创建 Agent cron 风格任务（统一落 AutomationTask，供 REST/工具/打包用）。"""
        action_value = str(action or "").strip()
        if not action_value:
            raise ValueError("action 不能为空")
        params = dict(parameters or {})
        if cron_expression:
            cron_value = str(cron_expression).strip()
            if len(cron_value.split()) != 5 or computeNextRun(cron_expression=cron_value) is None:
                raise ValueError(
                    f"cron 表达式无法解析（需要 5 段：分 时 日 月 周）: {cron_value!r}"
                )
        else:
            cron_value = None
        interval_value = None
        if interval_seconds is not None:
            try:
                interval_value = int(interval_seconds)
            except (TypeError, ValueError):
                raise ValueError("interval_seconds 必须是整数") from None
            if interval_value <= 0:
                raise ValueError("interval_seconds 必须大于 0")
        scheduled_value = None
        if scheduled_at is not None:
            try:
                scheduled_value = float(scheduled_at)
            except (TypeError, ValueError):
                raise ValueError("scheduled_at 必须是时间戳数字") from None
        if max_runs is not None:
            try:
                max_runs = int(max_runs)
            except (TypeError, ValueError):
                raise ValueError("max_runs 必须是整数") from None
            if max_runs <= 0:
                raise ValueError("max_runs 必须大于 0")

        type_value = _LEGACY_ACTION_TYPES.get(action_value, "custom")
        task_type = TaskType(type_value)
        workflow_id = None
        input_data = params
        if task_type == TaskType.WORKFLOW:
            workflow_id = str(params.get("workflow_id") or "") or None
        request = TaskRequest(
            type=task_type,
            agent_id=str(agent_id or ""),
            workflow_id=workflow_id,
            input=input_data,
        )
        schedule = None
        if interval_value:
            schedule = ScheduleConfig(type=TriggerType.INTERVAL, interval_seconds=interval_value)
        elif cron_value:
            schedule = ScheduleConfig(type=TriggerType.CRON, cron=cron_value)

        task = AutomationTask(
            id=str(uuid.uuid4()),
            name=str(name or "").strip() or "定时任务",
            description=description or None,
            type=task_type,
            enabled=True,
            schedule=schedule,
            request=request,
            action=action_value,
            owner_user_id=str(owner_user_id or "") or None,
            max_runs=max_runs,
            status="pending",
            scheduled_at=scheduled_value,
        )
        task.next_run_at = self._computeTaskNextRun(task)
        if not self.add_task(task):
            raise ValueError("任务添加失败")
        return task

    def get_task(self, task_id: str) -> Optional[AutomationTask]:
        """获取任务"""
        return self._tasks.get(task_id)

    def list_tasks(
        self, filters: Optional[Dict[str, Any]] = None, status: Optional[str] = None
    ) -> List[AutomationTask]:
        """列出任务（兼容旧 status 关键字与平台 filters 字典）"""
        if isinstance(filters, str):
            status = filters
            filters = None
        tasks = list(self._tasks.values())
        if status:
            tasks = [t for t in tasks if t.status == status]

        if filters:
            if "enabled" in filters:
                tasks = [t for t in tasks if t.enabled == filters["enabled"]]
            if "type" in filters:
                tasks = [t for t in tasks if t.type.value == filters["type"] or t.type == filters["type"]]
            if "status" in filters:
                tasks = [t for t in tasks if t.status == filters["status"]]
            if "search" in filters:
                search = filters["search"].lower()
                tasks = [t for t in tasks if search in t.name.lower() or search in (t.description or "").lower()]
            if "tags" in filters:
                tasks = [t for t in tasks if any(tag in t.tags for tag in filters["tags"])]

        return tasks

    def enable_task(self, task_id: str) -> Optional[AutomationTask]:
        """启用任务"""
        return self.update_task(task_id, {"enabled": True})

    def disable_task(self, task_id: str) -> Optional[AutomationTask]:
        """禁用任务"""
        with self._task_lock:
            if task_id not in self._tasks:
                return None

            self._removeScheduledJob(task_id)
            task = self._tasks[task_id]
            task.enabled = False
            task.status = "paused"
            task.updated_at = datetime.now()

            self._save_tasks_ledger()
            self._emit_event("task_disabled", task)
            return task

    # ============================================================
    # 调度器控制
    # ============================================================

    def start(self):
        """启动调度器"""
        if self._apscheduler and self._apscheduler.running:
            logger.warning("Scheduler already running")
            return

        try:
            jobstores = {"default": MemoryJobStore()}
            executors = {"default": ThreadPoolExecutor(10), "processpool": ProcessPoolExecutor(5)}
            job_defaults = {"coalesce": True, "max_instances": 3, "misfire_grace_time": 60}

            self._apscheduler = BackgroundScheduler(
                jobstores=jobstores, executors=executors, job_defaults=job_defaults, timezone="Asia/Shanghai"
            )

            # 添加事件监听器
            self._apscheduler.add_listener(self._on_job_executed, EVENT_JOB_EXECUTED)
            self._apscheduler.add_listener(self._on_job_error, EVENT_JOB_ERROR)

            # 添加所有启用的任务（cron/interval 与一次性 scheduled_at 都挂）
            for task in self._tasks.values():
                if (
                    task.enabled
                    and task.status not in ("paused", "cancelled")
                    and (task.schedule or task.scheduled_at)
                ):
                    self._add_to_scheduler(task)

            self._apscheduler.start()
            # next_run_at 在挂载时刷新，落盘留证
            self._save_tasks_ledger()
            logger.info("TaskScheduler started")

        except Exception as e:
            logger.exception("Failed to start scheduler: %s", e)
            raise

    def stop(self):
        """停止调度器"""
        if self._apscheduler and self._apscheduler.running:
            self._apscheduler.shutdown(wait=True)
        # 台账 #7c：取消未决重试任务——关停后不得仍在休眠/执行
        cancelled = self._cancel_pending_retries()
        if cancelled:
            logger.info("Cancelled %d pending retry task(s) on shutdown", cancelled)
        # B-7 方案 B：shared 模式还需收割未决重试 future，并收口常驻循环
        # （先 cancel 后 close，见 _shutdown_retry_loop）
        cancelled_futures = self._cancel_pending_retry_futures()
        if cancelled_futures:
            logger.info("Cancelled %d pending retry future(s) on shutdown", cancelled_futures)
        if _get_exec_mode() == "shared":
            _shutdown_retry_loop()
        logger.info("TaskScheduler stopped")

    def _add_to_scheduler(self, task: AutomationTask):
        """添加任务到 APScheduler（cron / interval / 一次性 DateTrigger）"""
        if not self._apscheduler or not task.enabled:
            return
        if task.status in ("paused", "cancelled"):
            return
        if not task.schedule and task.scheduled_at is None:
            return

        try:
            trigger = None
            if task.schedule:
                schedule = task.schedule
                if schedule.type == TriggerType.CRON and schedule.cron:
                    parts = schedule.cron.split()
                    if len(parts) >= 5:
                        trigger = CronTrigger(
                            minute=parts[0],
                            hour=parts[1],
                            day=parts[2],
                            month=parts[3],
                            day_of_week=parts[4],
                            timezone=schedule.timezone,
                            start_date=schedule.start_date,
                            end_date=schedule.end_date,
                        )
                    else:
                        logger.warning("Invalid cron expression: %s", schedule.cron)
                        return
                elif schedule.type == TriggerType.INTERVAL and schedule.interval_seconds:
                    trigger = IntervalTrigger(
                        seconds=schedule.interval_seconds,
                        start_date=schedule.start_date,
                        end_date=schedule.end_date,
                    )
                else:
                    logger.warning("Unsupported schedule type: %s", schedule.type)
                    return
            elif task.scheduled_at is not None:
                trigger = DateTrigger(run_date=_datetimeFromEpoch(task.scheduled_at))

            if trigger is None:
                return

            self._apscheduler.add_job(
                func=self._execute_task_wrapper,
                trigger=trigger,
                id=task.id,
                args=[task.id],
                replace_existing=True,
                misfire_grace_time=60,
            )

            job = self._apscheduler.get_job(task.id)
            next_run_time = getattr(job, "next_run_time", None) if job is not None else None
            if next_run_time:
                task.next_run_at = next_run_time

            logger.info("Task %s added to scheduler, next run: %s", task.id, task.next_run_at)

        except Exception as e:
            logger.exception("Failed to add task to scheduler: %s", e)

    # ============================================================
    # 任务执行
    # ============================================================

    async def execute_task(
        self,
        task_id: str,
        input_override: Optional[Dict[str, Any]] = None,
        triggered_by: str = "manual",
        _retry_count: int = 0,
    ) -> Optional[TaskExecution]:
        """执行任务

        `_retry_count` 为重试链级计数（RES-P1-1）：沿重试调用透传，
        外部触发方无需感知（默认 0）。
        """
        task = self._tasks.get(task_id)
        if not task:
            logger.error("Task not found: %s", task_id)
            return None

        if self._maxRunsReached(task):
            with self._task_lock:
                task.status = "completed"
                task.enabled = False
                task.next_run_at = None
                task.updated_at = datetime.now()
                self._removeScheduledJob(task_id)
                self._save_tasks_ledger()
            logger.info("Task %s reached max_runs=%s, skip execution", task_id, task.max_runs)
            return None

        # 检查依赖
        if not self._check_dependencies(task_id):
            logger.warning("Task %s dependencies not satisfied", task_id)
            return None

        # 创建执行记录
        execution = TaskExecution(
            id=str(uuid.uuid4()),
            task_id=task_id,
            task_name=task.name,
            status=TaskStatus.PENDING,
            triggered_by=triggered_by,
        )

        self._running_executions[execution.id] = execution
        task.run_count += 1
        task.last_run_at = datetime.now()
        task.status = "running"
        task.updated_at = datetime.now()
        # 台账持久化：执行计数/最近运行时刻落盘（P2 #11）
        self._save_tasks_ledger()

        self._emit_event("execution_started", execution)

        try:
            # 获取执行器
            executor = self._executors.get(task.type)
            if not executor:
                raise ValueError(f"No executor for task type: {task.type}")

            # 验证任务
            valid, error = await executor.validate(task)
            if not valid:
                raise ValueError(f"Task validation failed: {error}")

            # 合并输入（P2-4：override 只作用于本次执行——原实现直接
            # task.request.input.update(input_override) 污染任务定义，
            # 手动执行的临时入参成为后续所有定时执行的默认输入）
            # P2 §3.2-10：读改写与还原均持 _task_lock——手动执行与定时触发
            # 并发跑同一任务时，裸读改写会互相踩踏（torn read / 还原覆盖）。
            if input_override and task.request:
                with self._task_lock:
                    original_input = dict(task.request.input)
                    task.request.input.update(input_override)
            else:
                original_input = None

            timeout = None
            if task.request is not None:
                try:
                    timeout = float(task.request.timeout) if task.request.timeout else None
                except (TypeError, ValueError):
                    timeout = None
            if not timeout or timeout <= 0:
                try:
                    timeout = float(task.max_execution_time) if task.max_execution_time else None
                except (TypeError, ValueError):
                    timeout = None

            try:
                # 执行任务（单任务超时沿用旧 agent cron 语义，防长任务卡死槽位）
                execution.status = TaskStatus.RUNNING
                if timeout and timeout > 0:
                    result = await asyncio.wait_for(
                        executor.execute(task, execution), timeout=timeout
                    )
                else:
                    result = await executor.execute(task, execution)
            finally:
                if original_input is not None:
                    with self._task_lock:
                        task.request.input = original_input

            # 处理结果
            if result.get("success"):
                execution.status = TaskStatus.SUCCESS
                execution.result = result
                task.success_count += 1
                task.status = "pending" if self._isRecurringTask(task) else "completed"
                task.last_result = result
                task.last_error = None
            else:
                execution.status = TaskStatus.FAILED
                execution.error = result.get("error", "Unknown error")
                task.failure_count += 1
                task.status = "failed"
                task.last_result = result
                task.last_error = execution.error

                # 重试逻辑
                if task.retry_policy and task.retry_policy.enabled:
                    await self._handle_retry(task, execution, _retry_count)

            if self._maxRunsReached(task):
                task.enabled = False
                task.next_run_at = None
                self._removeScheduledJob(task_id)
                if execution.status == TaskStatus.SUCCESS:
                    task.status = "completed"

        except asyncio.TimeoutError:
            execution.status = TaskStatus.TIMEOUT
            execution.error = "Task execution timed out"
            task.failure_count += 1
            task.status = "failed"
            task.last_error = execution.error
            if self._maxRunsReached(task):
                task.enabled = False
                task.next_run_at = None
                self._removeScheduledJob(task_id)
        except Exception as e:
            execution.status = TaskStatus.FAILED
            execution.error = str(e)
            task.failure_count += 1
            task.status = "failed"
            task.last_error = execution.error
            if self._maxRunsReached(task):
                task.enabled = False
                task.next_run_at = None
                self._removeScheduledJob(task_id)
            logger.exception("Task execution failed: %s", e)

        finally:
            execution.ended_at = datetime.now()
            execution.duration_ms = int((execution.ended_at - execution.started_at).total_seconds() * 1000)

            # 记录执行历史
            # P2 顺手根修：限量判定此前在成员判定之外——手动执行未经 add_task
            # 注册的任务（_executions 无键）一进 finally 就 KeyError。限量只在
            # 历史列表存在时有意义，收进成员判定内。
            if task_id in self._executions:
                self._executions[task_id].append(execution)
                if len(self._executions[task_id]) > 100:
                    self._executions[task_id] = self._executions[task_id][-100:]

            # 清理运行中的执行
            if execution.id in self._running_executions:
                del self._running_executions[execution.id]

            task.updated_at = datetime.now()
            self._save_tasks_ledger()
            self._emit_event("execution_completed", execution)

        return execution

    def _execute_task_wrapper(self, task_id: str):
        """任务执行包装器 (用于 APScheduler)"""
        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(self.execute_task(task_id, triggered_by="scheduler"))
                # 台账 #7：重试链已改为独立任务，execute_task 返回时未决
                # 重试可能仍在本循环上——循环关闭前 drain，否则重试任务随
                # loop.close() 被销毁（旧 await 链实现天然覆盖此段）。
                # B-7 方案 B：shared 模式重试已提交到常驻循环，job 循环上
                # 无未决任务——立即返回（重试退避期不占线程池 worker，P2）。
                if _get_exec_mode() == "legacy":
                    loop.run_until_complete(self.drain_pending_retries())
            finally:
                loop.close()
        except Exception as e:
            logger.exception("Task execution wrapper failed: %s", e)

    async def _handle_retry(self, task: AutomationTask, execution: TaskExecution, retry_count: int = 0):
        """处理任务重试——只计算 delay 并 spawn 独立重试任务（台账 #7）。

        旧实现在本帧内 `await sleep + await execute_task` 整条重试链：
        - 内层 execution 的 finally 先入历史 → history append 顺序与执行
          顺序相反；
        - 外层 execution 的 ended_at/duration_ms 与 _running_executions
          注册跨越整条链。

        现重试体移入 `_run_retry` 独立任务：
        - max_attempts 封顶与退避序列语义不变（`_retry_count` 沿调用透传）；
        - 初始 execute_task 的 finally 只覆盖自己那次执行；
        - 未决重试由 drain_pending_retries()/stop() 收口。

        RES-P1-1：retry_count 沿重试链透传，不再存于每次新建的
        execution.metadata（计数归零导致 max_attempts 永不生效）。
        """
        if not task.retry_policy or not task.retry_policy.enabled:
            return

        max_attempts = task.retry_policy.max_attempts
        next_count = retry_count + 1
        if next_count >= max_attempts:
            logger.error(
                "Task %s reached max_attempts=%d, giving up permanently: %s",
                task.id, max_attempts, execution.error,
            )
            return

        delay = task.retry_policy.retry_delay_seconds
        if task.retry_policy.exponential_backoff:
            delay *= 2 ** retry_count

        logger.info(
            "Scheduling retry for task %s in %s seconds (attempt %d/%d)",
            task.id, delay, next_count + 1, max_attempts,
        )

        # B-7 方案 B（特性开关）：shared 模式把重试体提交到调度域常驻循环——
        # job 循环立即返回，退避 sleep 期不占线程池 worker（P2 消除）。
        # 返回的 concurrent.futures.Future 入引用集 + done_callback
        # （自清引用 + 异常收割）。
        if _get_exec_mode() == "shared":
            retry_future = asyncio.run_coroutine_threadsafe(
                self._run_retry(task.id, delay, next_count), _get_retry_loop()
            )
            self._pending_retry_futures.add(retry_future)
            retry_future.add_done_callback(self._on_retry_future_done)
            return

        # legacy：spawn 在发起 job 的循环上，由 drain_pending_retries()/stop() 收口。
        retry_task = asyncio.create_task(self._run_retry(task.id, delay, next_count))
        self._pending_retry_tasks.add(retry_task)
        retry_task.add_done_callback(self._pending_retry_tasks.discard)

    async def _run_retry(self, task_id: str, delay: float, retry_count: int) -> None:
        """重试执行体（独立任务）：等待退避 delay 后重新 execute_task。"""
        try:
            await asyncio.sleep(delay)
            await self.execute_task(task_id, triggered_by="retry", _retry_count=retry_count)
        except asyncio.CancelledError:
            # 关停取消：不吞 CancelledError，交给事件循环收尾
            raise
        except Exception:
            logger.exception("Retry task for task %s failed", task_id)

    async def drain_pending_retries(self) -> None:
        """等待全部未决重试任务结束。

        legacy：等本循环任务集 `_pending_retry_tasks`（台账 #7 形态）。
        shared（B-7 方案 B）：重试跑在常驻循环上，等 `_pending_retry_futures`
        ——经 asyncio.wrap_future 桥到当前循环 gather。重试链的下一跳在
        上一跳协程内提交、先于其 future 完成即已入集，故"快照-重查"循环
        不会中途漏等；future 集只含未完成任务，不会永久等待。

        循环 gather 直到没有未完成任务：每个重试任务完成前可能又 spawn
        下一跳（max_attempts 封顶保证有限跳）。关停/测试收口用。
        注意：本方法不调用 asyncio.sleep（重试 sleep 属重试任务自身），
        返回时保证无非 done 任务；引用集清空由 done_callback 在下一轮
        循环调度中完成。
        """
        shared = _get_exec_mode() == "shared"
        while True:
            if shared:
                pending = [f for f in list(self._pending_retry_futures) if not f.done()]
                if not pending:
                    return
                running_loop = asyncio.get_running_loop()
                await asyncio.gather(
                    *(asyncio.wrap_future(f, loop=running_loop) for f in pending),
                    return_exceptions=True,
                )
            else:
                # 只等本循环的重试任务：`_pending_retry_tasks` 是全实例共享
                # 注册表，并发 job 在各自工作线程的 per-job 循环上 spawn 重试
                # ——跨循环 gather 会抛 "future belongs to a different loop"
                # 并使本方 job 循环提前 close、整链被截断（B-7 占用回放测试
                # 首次暴露的预存并发缺陷）。他方循环的任务由他方 wrapper 的
                # drain 收口；本循环 close 前只需等会随 close 一起被销毁的
                # 本循环任务。
                current_loop = asyncio.get_running_loop()
                pending = [
                    t for t in self._pending_retry_tasks
                    if not t.done() and t.get_loop() is current_loop
                ]
                if not pending:
                    return
                await asyncio.gather(*pending, return_exceptions=True)

    def _on_retry_future_done(self, retry_future: "concurrent.futures.Future") -> None:
        """shared 重试 future 的 done_callback：自清引用 + 异常收割。

        concurrent.futures.Future 的异常无人读取不会告警（与 asyncio.Future
        不同），必须在此显式收割，否则重试失败被静默吞掉（立项 §5
        "重试任务逃逸"缓解）。
        """
        self._pending_retry_futures.discard(retry_future)
        if retry_future.cancelled():
            return
        exc = retry_future.exception()
        if exc is not None:
            logger.error("Retry future failed: %s", exc, exc_info=exc)

    def _cancel_pending_retry_futures(self) -> int:
        """取消全部未决重试 future（shared 模式同步关停路径用），返回取消数量。

        注：对已在常驻循环上运行的协程，cf.cancel() 不直接生效——真正的
        协程级取消由 _shutdown_retry_loop 的先 cancel 后 close 收口兜底。
        """
        pending = [f for f in list(self._pending_retry_futures) if not f.done()]
        for retry_future in pending:
            retry_future.cancel()
        return len(pending)

    def _cancel_pending_retries(self) -> int:
        """取消全部未决重试任务（同步关停路径用），返回取消数量。"""
        pending = [t for t in self._pending_retry_tasks if not t.done()]
        for retry_task in pending:
            retry_task.cancel()
        return len(pending)

    def _check_dependencies(self, task_id: str) -> bool:
        """检查任务依赖是否满足

        P1 修复: 原实现遍历 _dependency_graph[task_id]（存的是下游 dependents，
        不是上游依赖），且用 execution id 键去匹配 task id，门控永远放行。
        现改为遍历任务自身声明的上游依赖（task.dependencies）。
        """
        task = self._tasks.get(task_id)
        if not task:
            return True

        for dep in task.dependencies:
            dep_id = dep.task_id
            dep_task = self._tasks.get(dep_id)
            if not dep_task:
                continue

            # 上游依赖任务正在运行（_running_executions 以 execution id 为键）
            if any(e.task_id == dep_id for e in self._running_executions.values()):
                return False

            # 上游依赖任务的最后执行状态为失败
            executions = self._executions.get(dep_id, [])
            if executions:
                last_execution = executions[-1]
                if last_execution.status == TaskStatus.FAILED:
                    return False

        return True

    # ============================================================
    # 执行历史
    # ============================================================

    def get_execution_history(self, task_id: str, limit: int = 50) -> List[TaskExecution]:
        """获取执行历史"""
        return self._executions.get(task_id, [])[-limit:]

    def get_execution(self, execution_id: str) -> Optional[TaskExecution]:
        """获取执行记录"""
        for executions in self._executions.values():
            for exec in executions:
                if exec.id == execution_id:
                    return exec
        return self._running_executions.get(execution_id)

    def get_all_executions(self, limit: int = 100) -> List[TaskExecution]:
        """获取所有执行记录"""
        all_executions = []
        for executions in self._executions.values():
            all_executions.extend(executions)

        all_executions.sort(key=lambda x: x.started_at, reverse=True)
        return all_executions[:limit]

    # ============================================================
    # 事件处理
    # ============================================================

    def add_event_handler(self, handler: Callable):
        """添加事件处理器"""
        self._event_handlers.append(handler)

    def remove_event_handler(self, handler: Callable):
        """移除事件处理器"""
        if handler in self._event_handlers:
            self._event_handlers.remove(handler)

    def _emit_event(self, event_type: str, data: Any):
        """触发事件"""
        for handler in self._event_handlers:
            try:
                handler(event_type, data)
            except Exception as e:
                logger.exception("Event handler error: %s", e)

    def _on_job_executed(self, event):
        """任务执行完成回调"""
        if event.exception:
            logger.error("Job %s executed with exception: %s", event.job_id, event.exception)

    def _on_job_error(self, event):
        """任务执行错误回调"""
        logger.error("Job %s error: %s", event.job_id, event.exception)

    # ============================================================
    # 验证
    # ============================================================

    def _validate_task(self, task: AutomationTask) -> bool:
        """验证任务配置"""
        if not task.name:
            logger.error("Task name is required")
            return False

        if task.schedule and task.schedule.type not in [TriggerType.MANUAL, TriggerType.CONDITION, TriggerType.EVENT]:
            if task.schedule.type == TriggerType.CRON:
                if not task.schedule.cron:
                    logger.error("Cron expression is required for CRON trigger")
                    return False
                if computeNextRun(cron_expression=task.schedule.cron) is None:
                    logger.error("Invalid cron expression: %s", task.schedule.cron)
                    return False
            if task.schedule.type == TriggerType.INTERVAL:
                if not task.schedule.interval_seconds or task.schedule.interval_seconds <= 0:
                    logger.error("Interval seconds is required for INTERVAL trigger")
                    return False
        if task.max_runs is not None and task.max_runs <= 0:
            logger.error("max_runs must be positive")
            return False
        return True

    # ============================================================
    # 依赖图
    # ============================================================

    def get_dependency_graph(self) -> Dict[str, List[str]]:
        """获取依赖图"""
        return {k: list(v) for k, v in self._dependency_graph.items()}

    def get_dependent_tasks(self, task_id: str) -> List[str]:
        """获取依赖指定任务的所有任务"""
        return list(self._dependency_graph.get(task_id, set()))

    def get_task_dependencies(self, task_id: str) -> List[TaskDependency]:
        """获取任务的依赖列表"""
        task = self._tasks.get(task_id)
        return task.dependencies if task else []

    # ============================================================
    # 统计
    # ============================================================

    def get_task_stats(self, task_id: str) -> Dict[str, Any]:
        """获取任务统计"""
        task = self._tasks.get(task_id)
        if not task:
            return {}

        executions = self._executions.get(task_id, [])
        today = datetime.now().date()

        today_executions = [e for e in executions if e.started_at.date() == today]
        today_success = sum(1 for e in today_executions if e.status == TaskStatus.SUCCESS)
        today_total = len(today_executions)

        return {
            "task_id": task_id,
            "total_runs": task.run_count,
            "success_count": task.success_count,
            "failure_count": task.failure_count,
            "success_rate": task.success_count / task.run_count if task.run_count > 0 else 0,
            "avg_duration_ms": sum(e.duration_ms or 0 for e in executions) / len(executions) if executions else 0,
            "last_run_at": task.last_run_at.isoformat() if task.last_run_at else None,
            "next_run_at": task.next_run_at.isoformat() if task.next_run_at else None,
            "today_runs": today_total,
            "today_success": today_success,
            "today_success_rate": today_success / today_total if today_total > 0 else 0,
        }

    def get_statistics(self) -> Dict[str, Any]:
        """调度器状态读数（`/v1/scheduler/status` 与守护消费方共用同一口径）。"""
        with self._task_lock:
            tasks = list(self._tasks.values())
            running = len(self._running_executions)
            is_running = bool(self._apscheduler and getattr(self._apscheduler, "running", False))
        return {
            "total_tasks": len(tasks),
            "pending_tasks": sum(1 for t in tasks if t.status == "pending"),
            "running_tasks": running,
            "completed_tasks": sum(1 for t in tasks if t.status == "completed"),
            "failed_tasks": sum(1 for t in tasks if t.status == "failed"),
            "cancelled_tasks": sum(1 for t in tasks if t.status == "cancelled"),
            "is_running": is_running,
        }

    def get_overview_stats(self) -> Dict[str, Any]:
        """获取概览统计"""
        total_tasks = len(self._tasks)
        active_tasks = sum(1 for t in self._tasks.values() if t.enabled)

        today = datetime.now().date()
        today_total = 0
        today_success = 0
        running = len(self._running_executions)

        for executions in self._executions.values():
            for e in executions:
                if e.started_at.date() == today:
                    today_total += 1
                    if e.status == TaskStatus.SUCCESS:
                        today_success += 1

        return {
            "total_tasks": total_tasks,
            "active_tasks": active_tasks,
            "total_executions_today": today_total,
            "success_rate_today": today_success / today_total if today_total > 0 else 0,
            "running_tasks": running,
        }


# ============================================================
# 全局实例
# ============================================================

_scheduler_instance: Optional[TaskScheduler] = None


def _on_task_scheduler_event(event_type: str, data: Any) -> None:
    """TaskScheduler 事件 → 站内通知镜像（2026-11-14 审计 F-4 接线）。

    此前六类任务事件发射进恒空的 handler 列表——事件只进调度器内部，
    无任何监控/通知消费方。本桥按 collaborate 侧调度通知桥同款口径，
    挑对运维有意义的镜像：执行开始/完成（含失败/超时）与任务停用；
    增删改三类 CRUD 不打扰。接收人=notify_admins；镜像失败只记日志，
    不阻断调度线程。
    """
    try:
        from neurova.api.endpoints.notifications import notify_admins

        if event_type == "execution_started":
            notify_admins(
                f"任务开始执行: {getattr(data, 'task_name', '') or ''}",
                f"执行 {getattr(data, 'id', '')} 已开始（触发方式 {getattr(data, 'triggered_by', '')}）",
                "task_started",
                data={"task_id": getattr(data, "task_id", ""), "execution_id": getattr(data, "id", "")},
            )
        elif event_type == "execution_completed":
            status = getattr(getattr(data, "status", None), "value", "") or str(getattr(data, "status", ""))
            error = getattr(data, "error", None)
            if status in ("failed", "timeout"):
                notify_admins(
                    f"任务执行失败: {getattr(data, 'task_name', '') or ''}",
                    f"执行 {getattr(data, 'id', '')} 状态 {status}：{error or '无错误详情'}",
                    "task_failed",
                    data={"task_id": getattr(data, "task_id", ""), "status": status, "error": error},
                )
            else:
                notify_admins(
                    f"任务执行完成: {getattr(data, 'task_name', '') or ''}",
                    f"执行 {getattr(data, 'id', '')} 状态 {status}，耗时 {getattr(data, 'duration_ms', '?')}ms",
                    "task_completed",
                    data={"task_id": getattr(data, "task_id", ""), "status": status},
                )
        elif event_type == "task_disabled":
            notify_admins(
                f"任务已停用: {getattr(data, 'name', '') or ''}",
                f"任务 {getattr(data, 'id', '')} 被停用",
                "task_disabled",
                data={"task_id": getattr(data, "id", "")},
            )
    except Exception as e:  # noqa: BLE001 - 通知镜像失败不阻断调度线程
        logger.warning("TaskScheduler 事件通知镜像失败 (%s): %s", event_type, e)


@lazySingleton("_scheduler_instance")
def get_scheduler() -> TaskScheduler:
    """获取任务调度器单例（创建时注册通知桥；单例创建路径天然幂等，不叠加 handler）"""
    scheduler = TaskScheduler()
    scheduler.add_event_handler(_on_task_scheduler_event)
    return scheduler


def init_scheduler() -> TaskScheduler:
    """初始化任务调度器"""
    scheduler = get_scheduler()
    scheduler.start()
    return scheduler


def ensure_scheduler_running(scheduler: Optional[TaskScheduler] = None) -> bool:
    """有可跑任务才启动调度器（空载与测试环境不占 APScheduler 线程）。"""
    target = scheduler or get_scheduler()
    stats = target.get_statistics()
    if stats.get("is_running"):
        return True
    pending = [
        task for task in target.list_tasks()
        if task.enabled and task.status == "pending" and (task.schedule or task.scheduled_at)
    ]
    if not pending:
        return False
    target.start()
    return True
