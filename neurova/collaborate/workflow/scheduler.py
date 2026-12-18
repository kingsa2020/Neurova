# -*- coding: utf-8 -*-
"""
Agent 调度器

提供 Agent 任务调度和执行管理功能。
"""

from neurova.core.logger import get_logger
from concurrent.futures import ThreadPoolExecutor
import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from .models import FlowContext, ScheduledTask, compute_next_run
from neurova.core.data_root import dataPath
from neurova.core.lazy_singleton import lazySingleton

logger = get_logger(__name__)


class AgentScheduler:
    """Agent 调度器

    负责管理和执行计划任务。
    """

    _instance: Optional["AgentScheduler"] = None
    _lock = threading.Lock()

    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self, storage_path: str = None):
        if hasattr(self, "_initialized"):
            return

        self._initialized = True
        self._tasks: Dict[str, ScheduledTask] = {}
        self._task_handlers: Dict[str, Callable] = {}  # action -> handler
        self._running = False
        self._scheduler_thread: Optional[threading.Thread] = None
        # RLock: persist 在持锁路径(add_task/remove_task/_execute_task)内可安全调用
        self._task_lock = threading.RLock()
        self._event_handlers: List[Callable] = []
        # E-09：handler 在线程池执行，调度线程只派发；带并发上限与单任务超时
        self._inFlight: set = set()
        self._executor: Optional[ThreadPoolExecutor] = None
        self._orphanRecoveryDone = False
        try:
            workerEnv = int(os.environ.get("NEUROVA_SCHEDULER_MAX_WORKERS", "") or "4")
        except ValueError:
            workerEnv = 4
        self._maxConcurrentTasks = max(1, min(workerEnv, 16))
        try:
            timeoutEnv = float(os.environ.get("NEUROVA_SCHEDULER_TASK_TIMEOUT", "") or "300")
        except ValueError:
            timeoutEnv = 300.0
        self._taskTimeoutSeconds = max(0.0, timeoutEnv)
        # 任务持久化: 重启不丢(内存态是遗留缺陷)
        self.storage_path = str(
            storage_path or os.environ.get("NEUROVA_SCHEDULER_STORE") or dataPath("scheduler_tasks.json")
        )
        self._load_from_storage()

        logger.info("AgentScheduler initialized (storage=%s)", self.storage_path)

    # ── 任务持久化 ──
    def _load_from_storage(self) -> None:
        """启动加载: 从 JSON 重建任务(内存态 → 持久化修复)"""
        try:
            import json
            from pathlib import Path as _P

            p = _P(self.storage_path)
            if not p.exists():
                return
            with open(p, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if not isinstance(raw, list):
                return
            for item in raw:
                try:
                    task = ScheduledTask(**item)
                    if task.task_id:
                        self._tasks[task.task_id] = task
                except Exception:  # noqa: BLE001 — 单条损坏不阻断整体加载
                    logger.warning("skip corrupted schedule entry: %s", str(item)[:80])
            logger.info("loaded %d scheduled task(s) from storage", len(self._tasks))
        except Exception as e:  # noqa: BLE001
            logger.warning("load scheduler storage failed: %s", e)

    def _persist(self) -> None:
        """快照落盘(RLock 允许多次进入)"""
        try:
            import json
            from dataclasses import asdict
            from pathlib import Path as _P

            with self._task_lock:
                snapshot = [asdict(t) for t in self._tasks.values()]
            p = _P(self.storage_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                json.dump(snapshot, f, ensure_ascii=False, indent=2, default=str)
        except Exception as e:  # noqa: BLE001
            logger.warning("persist scheduler storage failed: %s", e)

    def _ensure_executor(self) -> ThreadPoolExecutor:
        if self._executor is None:
            self._executor = ThreadPoolExecutor(
                max_workers=self._maxConcurrentTasks,
                thread_name_prefix="neurova-sched",
            )
        return self._executor

    def recoverOrphanedRunning(self) -> List[str]:
        """启动激活时恢复上次进程遗留的 running 任务（E-09）。

        构造加载保持纯反序列化（字段往返存储契约不变）；在 start()/get_scheduler()/
        ensure_scheduler_running() 等激活入口一次性把孤儿 running 归一为 failed，
        写 last_error 留痕并落盘，避免永久卡死且不静默失联。
        """
        if self._orphanRecoveryDone:
            return []
        self._orphanRecoveryDone = True
        recovered: List[str] = []
        with self._task_lock:
            for task in self._tasks.values():
                if task.status == "running":
                    task.status = "failed"
                    task.last_error = "interrupted: process restarted while task was running"
                    task.next_run_at = None
                    task.updated_at = time.time()
                    recovered.append(task.task_id)
            if recovered:
                self._persist()
        for taskId in recovered:
            logger.warning("Recovered orphaned running task as failed after restart: %s", taskId)
        return recovered

    def register_handler(self, action: str, handler: Callable) -> None:
        """注册任务处理器

        Args:
            action: 动作名称
            handler: 处理函数，签名: (task: ScheduledTask, context: FlowContext) -> Any
        """
        self._task_handlers[action] = handler
        logger.info("Registered handler for action: %s", action)

    def add_task(self, task: ScheduledTask) -> bool:
        """添加任务

        Args:
            task: 计划任务

        Returns:
            是否添加成功
        """
        with self._task_lock:
            if task.task_id in self._tasks:
                logger.warning("Task already exists: %s", task.task_id)
                return False

            self._tasks[task.task_id] = task
            logger.info("Task added: %s (%s)", task.task_id, task.name)
            self._emit_event("task_added", task)
            self._persist()
            return True

    def remove_task(self, task_id: str) -> bool:
        """移除任务

        Args:
            task_id: 任务ID

        Returns:
            是否移除成功
        """
        with self._task_lock:
            if task_id not in self._tasks:
                return False

            task = self._tasks.pop(task_id)
            logger.info("Task removed: %s (%s)", task_id, task.name)
            self._emit_event("task_removed", task)
            self._persist()
            return True

    def cancel_task(self, task_id: str) -> Optional[ScheduledTask]:
        """取消任务但保留记录（审计与"谁取消了什么"可回溯）。"""
        with self._task_lock:
            task = self._tasks.get(task_id)
            if task is None:
                return None
            task.cancel()
            logger.info("Task cancelled: %s (%s)", task_id, task.name)
            self._emit_event("task_cancelled", task)
            self._persist()
            return task

    def pause_task(self, task_id: str) -> Optional[ScheduledTask]:
        """暂停任务（保留配置与统计；paused 状态 is_due 恒 False，不再触发）。"""
        with self._task_lock:
            task = self._tasks.get(task_id)
            if task is None or task.status not in ("pending", "running"):
                return None
            task.status = "paused"
            task.updated_at = time.time()
            logger.info("Task paused: %s (%s)", task_id, task.name)
            self._emit_event("task_paused", task)
            self._persist()
            return task

    def resume_task(self, task_id: str) -> Optional[ScheduledTask]:
        """恢复暂停的任务（next_run_at 自现在重算，不补跑停摆窗口）。"""
        with self._task_lock:
            task = self._tasks.get(task_id)
            if task is None or task.status != "paused":
                return None
            task.status = "pending"
            task.updated_at = time.time()
            if task.interval_seconds:
                task.next_run_at = compute_next_run(interval_seconds=task.interval_seconds)
            elif task.cron_expression:
                task.next_run_at = compute_next_run(cron_expression=task.cron_expression)
            logger.info("Task resumed: %s (%s)", task_id, task.name)
            self._emit_event("task_resumed", task)
            self._persist()
            return task

    def update_task(self, task_id: str, updates: Dict[str, Any]) -> Optional[ScheduledTask]:
        """更新任务的可编辑字段（名称/描述/最大次数/调度表达式/Agent/计划时间）。

        cron 与 interval 二选一：提供 cron_expression 时清 interval，反之亦然；
        调度变化后 next_run_at 自现在重算。所有校验先于字段写入，非法值抛
        ValueError 时不留下半截修改（工具层/API 层转 4xx）。
        """
        with self._task_lock:
            task = self._tasks.get(task_id)
            if task is None:
                return None

            new_name: Optional[str] = None
            if "name" in updates and str(updates["name"] or "").strip():
                new_name = str(updates["name"]).strip()
            new_description: Optional[str] = None
            if "description" in updates:
                new_description = str(updates["description"] or "")

            new_max_runs = task.max_runs
            if "max_runs" in updates:
                raw_max = updates["max_runs"]
                try:
                    new_max_runs = int(raw_max) if raw_max not in (None, "") else None
                except (TypeError, ValueError):
                    raise ValueError("max_runs 必须是整数")
                if new_max_runs is not None and new_max_runs <= 0:
                    raise ValueError("max_runs 必须大于 0")

            new_cron = task.cron_expression
            new_interval = task.interval_seconds
            new_scheduled_at = task.scheduled_at
            new_agent_id = task.agent_id
            scheduleChanged = False

            if "cron_expression" in updates:
                cron = str(updates["cron_expression"] or "").strip() or None
                if cron and len(cron.split()) != 5:
                    raise ValueError(f"cron 表达式无法解析（需要 5 段：分 时 日 月 周）: {cron!r}")
                if cron is not None and compute_next_run(cron_expression=cron) is None:
                    raise ValueError(f"cron 表达式无法解析（需要 5 段：分 时 日 月 周）: {cron!r}")
                if cron != task.cron_expression:
                    new_cron = cron
                    new_interval = None
                    scheduleChanged = True

            if "interval_seconds" in updates:
                raw_interval = updates["interval_seconds"]
                try:
                    interval = None if raw_interval in (None, "") else int(raw_interval)
                except (TypeError, ValueError):
                    raise ValueError("interval_seconds 必须是整数")
                if interval is not None and interval <= 0:
                    raise ValueError("interval_seconds 必须大于 0")
                if interval != task.interval_seconds:
                    new_interval = interval
                    new_cron = None
                    scheduleChanged = True

            if "scheduled_at" in updates:
                raw_sched = updates["scheduled_at"]
                try:
                    new_scheduled_at = None if raw_sched in (None, "") else float(raw_sched)
                except (TypeError, ValueError):
                    raise ValueError("scheduled_at 必须是时间戳数字")

            if "agent_id" in updates:
                new_agent_id = str(updates["agent_id"] or "")

            if new_name is not None:
                task.name = new_name
            if new_description is not None:
                task.description = new_description
            task.max_runs = new_max_runs
            task.cron_expression = new_cron
            task.interval_seconds = new_interval
            task.scheduled_at = new_scheduled_at
            task.agent_id = new_agent_id
            if scheduleChanged:
                if task.cron_expression:
                    task.next_run_at = compute_next_run(cron_expression=task.cron_expression)
                elif task.interval_seconds:
                    task.next_run_at = compute_next_run(interval_seconds=task.interval_seconds)
            task.updated_at = time.time()
            logger.info("Task updated: %s (%s)", task_id, task.name)
            self._persist()
            return task

    def get_task(self, task_id: str) -> Optional[ScheduledTask]:
        """获取任务"""
        return self._tasks.get(task_id)

    def list_tasks(self, status: str = None) -> List[ScheduledTask]:
        """列出任务

        Args:
            status: 按状态过滤

        Returns:
            任务列表
        """
        tasks = list(self._tasks.values())
        if status:
            tasks = [t for t in tasks if t.status == status]
        return tasks

    def schedule_task(
        self,
        name: str,
        action: str,
        agent_id: str = "",
        scheduled_at: float = None,
        interval_seconds: int = None,
        parameters: Dict[str, Any] = None,
        cron_expression: str = None,
        owner_user_id: str = "",
        max_runs: Optional[int] = None,
    ) -> ScheduledTask:
        """创建并添加任务

        Args:
            name: 任务名称
            action: 执行的动作
            agent_id: 执行的 Agent ID
            scheduled_at: 计划执行时间
            interval_seconds: 重复间隔（秒）
            parameters: 动作参数
            cron_expression: Cron 表达式(5 段 分时日月周)
            owner_user_id: 创建者用户 ID（无主任务仅管理员可管）

        Returns:
            创建的任务
        """
        task = ScheduledTask(
            name=name,
            action=action,
            agent_id=agent_id,
            owner_user_id=owner_user_id,
            scheduled_at=scheduled_at,
            interval_seconds=interval_seconds,
            cron_expression=cron_expression,
            parameters=parameters or {},
            max_runs=max_runs,
        )
        # 初始排程: interval/cron 预置 next_run_at, 否则首轮 is_due 恒 False 永不触发
        from .models import compute_next_run

        if task.cron_expression or interval_seconds:
            task.next_run_at = compute_next_run(
                cron_expression=task.cron_expression,
                interval_seconds=interval_seconds,
            )
        self.add_task(task)
        return task

    def start(self) -> None:
        """启动调度器"""
        if self._running:
            logger.warning("Scheduler is already running")
            return
        self.recoverOrphanedRunning()
        self._running = True
        self._scheduler_thread = threading.Thread(target=self._scheduler_loop, daemon=True)
        self._scheduler_thread.start()
        logger.info("Scheduler started")

    def stop(self) -> None:
        """停止调度器"""
        self._running = False
        if self._scheduler_thread:
            self._scheduler_thread.join(timeout=5)
            self._scheduler_thread = None
        executor = self._executor
        self._executor = None
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=False)
        logger.info("Scheduler stopped")

    def _scheduler_loop(self) -> None:
        """调度器主循环：只做派发，handler 在线程池执行（E-09 不阻塞轮询）"""
        while self._running:
            try:
                self._check_and_execute_tasks(wait=False)
                time.sleep(1)  # 每秒检查一次
            except Exception as e:
                logger.exception("Error in scheduler loop: %s", e)
                time.sleep(5)  # 出错后等待更长时间

    def _check_and_execute_tasks(self, *, wait: bool = True) -> None:
        """检查并派发到期任务。

        E-09：handler 提交线程池执行，受 `_maxConcurrentTasks` 并发上限约束；
        调度循环传 wait=False 只做派发；默认 wait=True 保留旧同步调用语义
        （单测/手工触发等待任务完成）。
        """
        claimed: List[ScheduledTask] = []
        with self._task_lock:
            due_tasks = [task for task in self._tasks.values() if task.is_due()]
            if not due_tasks:
                return
            freeSlots = max(0, self._maxConcurrentTasks - len(self._inFlight))
            for task in due_tasks:
                if freeSlots <= 0:
                    break
                if task.max_runs is not None and task.run_count >= task.max_runs:
                    task.cancel()
                    task.next_run_at = None
                    self._persist()
                    self._emit_event("task_cancelled", task, {"reason": "max_runs_reached"})
                    continue
                task.mark_running()
                self._inFlight.add(task.task_id)
                self._persist()
                claimed.append(task)
                freeSlots -= 1
        if not claimed:
            return
        executor = self._ensure_executor()
        futures = []
        for task in claimed:
            future = executor.submit(self._execute_task, task, True)
            future.add_done_callback(
                lambda _future, tid=task.task_id: self._inFlight.discard(tid)
            )
            futures.append(future)
        if wait:
            for future in futures:
                try:
                    future.result()
                except Exception as e:  # noqa: BLE001 - 单个任务异常不拖垮其余
                    logger.exception("Scheduled task worker failed: %s", e)

    def _invokeHandler(self, handler: Callable, task: ScheduledTask, context: FlowContext) -> Any:
        """在独立守护线程执行 handler 并施加单任务超时（无法强杀时诚实报超时）。"""
        timeout = float(getattr(self, "_taskTimeoutSeconds", 0.0) or 0.0)
        if timeout <= 0:
            return handler(task, context)
        outcome: Dict[str, Any] = {}

        def _run() -> None:
            try:
                outcome["result"] = handler(task, context)
            except BaseException as exc:  # noqa: BLE001 - 原样回传由调用方定状态
                outcome["error"] = exc

        worker = threading.Thread(
            target=_run, daemon=True, name=f"sched-handler-{str(task.task_id)[:8]}",
        )
        worker.start()
        worker.join(timeout)
        if worker.is_alive():
            raise TimeoutError(f"task {task.task_id} timed out after {timeout}s")
        if "error" in outcome:
            raise outcome["error"]
        return outcome.get("result")

    def _execute_task(self, task: ScheduledTask, _alreadyRunning: bool = False) -> None:
        """执行任务（max_runs 守卫 + 超时 + 状态落盘）"""
        with self._task_lock:
            reachedMax = task.max_runs is not None and task.run_count >= task.max_runs
            if reachedMax:
                task.cancel()
                task.next_run_at = None
                self._persist()
        if reachedMax:
            self._emit_event("task_cancelled", task, {"reason": "max_runs_reached"})
            logger.info("Task cancelled (max_runs reached): %s (%s)", task.task_id, task.name)
            return

        handler = self._task_handlers.get(task.action)
        if not handler:
            logger.error("No handler registered for action: %s", task.action)
            with self._task_lock:
                task.mark_failed(f"No handler for action: {task.action}")
                self._persist()
            self._emit_event("task_failed", task, {"error": f"No handler for action: {task.action}"})
            return

        if not _alreadyRunning:
            with self._task_lock:
                task.mark_running()
                self._persist()
        self._emit_event("task_started", task)

        try:
            # 创建执行上下文
            context = FlowContext()
            # 执行处理器（独立线程 + 超时）
            result = self._invokeHandler(handler, task, context)

            with self._task_lock:
                task.mark_completed(result)
                self._persist()
            self._emit_event("task_completed", task)
            logger.info("Task completed: %s (%s)", task.task_id, task.name)

        except Exception as e:
            with self._task_lock:
                task.mark_failed(str(e))
                self._persist()
            self._emit_event("task_failed", task, {"error": str(e)})
            logger.exception("Task failed: %s (%s): %s", task.task_id, task.name, e)

    def add_event_handler(self, handler: Callable) -> None:
        """添加事件处理器"""
        self._event_handlers.append(handler)

    def _emit_event(self, event_type: str, task: ScheduledTask, data: Dict[str, Any] = None) -> None:
        """触发事件"""
        event_data = {
            "event_type": event_type,
            "task_id": task.task_id,
            "task_name": task.name,
            "timestamp": time.time(),
            **(data or {}),
        }

        for handler in self._event_handlers:
            try:
                handler(event_data)
            except Exception as e:
                logger.exception("Error in event handler: %s", e)

    def get_statistics(self) -> Dict[str, Any]:
        """获取统计信息"""
        tasks = list(self._tasks.values())
        return {
            "total_tasks": len(tasks),
            "pending_tasks": len([t for t in tasks if t.status == "pending"]),
            "running_tasks": len([t for t in tasks if t.status == "running"]),
            "completed_tasks": len([t for t in tasks if t.status == "completed"]),
            "failed_tasks": len([t for t in tasks if t.status == "failed"]),
            "cancelled_tasks": len([t for t in tasks if t.status == "cancelled"]),
            "is_running": self._running,
        }


# 全局调度器实例
_global_scheduler: Optional[AgentScheduler] = None


def _on_scheduler_task_event(event_data: Dict[str, Any]) -> None:
    """调度任务完成/失败 → 站内通知镜像（2026-09-12 负一屏残留修复）。

    task_completed 用 type="task_completed"，经 NotificationManager 统一入口
    触发负一屏推送判定；task_failed 为普通站内通知不推送。
    接收人=notify_admins（无注册管理员兜底 default，与门面语义一致）。
    镜像失败只记日志，不阻断调度线程。
    """
    et = event_data.get("event_type")
    if et not in ("task_completed", "task_failed"):
        return
    try:
        from neurova.api.endpoints.notifications import notify_admins

        name = event_data.get("task_name", "")
        if et == "task_completed":
            notify_admins(
                f"定时任务完成: {name}",
                f"任务 {event_data.get('task_id', '')} 已完成",
                "task_completed",
                data=event_data,
            )
        else:
            notify_admins(
                f"定时任务失败: {name}",
                f"任务 {event_data.get('task_id', '')} 失败: {event_data.get('error', '')}",
                "task_failed",
                data=event_data,
            )
    except Exception as e:  # noqa: BLE001
        logger.warning("调度事件通知镜像失败 (%s): %s", et, e)


@lazySingleton("_global_scheduler")
def get_scheduler() -> AgentScheduler:
    """获取全局调度器（创建时注册通知桥；单例创建路径天然幂等，不叠加 handler）"""
    scheduler = AgentScheduler()
    scheduler.recoverOrphanedRunning()
    scheduler.add_event_handler(_on_scheduler_task_event)
    return scheduler


def ensure_scheduler_running(scheduler: Optional[AgentScheduler] = None) -> bool:
    """有持久化待跑任务才起调度线程——空载与测试环境不占 1s 轮询线程。

    - 应用启动：重启后把上个进程留下的 pending 任务接上；
    - 新建任务：REST 与 Agent 工具两条入口都在落库后调用本函数。
    E-09：激活前先把上次进程遗留的 running 孤儿归一为 failed 并留痕。
    """
    target = scheduler or get_scheduler()
    if target.get_statistics().get("is_running"):
        return True
    target.recoverOrphanedRunning()
    if not target.list_tasks("pending"):
        return False
    target.start()
    return True


def register_action_handlers(scheduler: "AgentScheduler", agent_resolver=None) -> None:
    """注册调度动作处理器(断点修复: 此前全仓零注册, 任务触发即失败)。

    handler 签名: (task: ScheduledTask, context: FlowContext) -> Any
    同步执行; agent 交互(chat/execute_skill/run_workflow 均 async)经
    asyncio.run 桥接(调度线程无运行中事件循环)。

    agent_resolver(task) -> agent 对象; 缺省从 app state.agents 按
    task.agent_id(兜底 default)解析。
    """

    def _resolve(task):
        if agent_resolver is not None:
            return agent_resolver(task)
        try:
            from neurova.api.endpoints import get_app_state

            state = get_app_state() or {}
            agents = (state.get("agents") or {}) or {}
        except Exception:
            agents = {}
        return agents.get(task.agent_id or "default") or agents.get("default")

    def _send_message(task, ctx):
        agent = _resolve(task)
        if agent is None:
            raise RuntimeError(f"agent not found: {task.agent_id or 'default'}")
        message = (task.parameters or {}).get("message", "")
        import asyncio

        return asyncio.run(agent.chat(message))

    def _execute_skill(task, ctx):
        """执行技能——一律经执行咽喉，不直调 registry。

        本函数是**同步壳**里起新事件循环（调度器契约），故轮级上下文
        （轮首 `begin_task` 建的票据上下文、技能视图）必须在新循环里可见：
        `asyncio.run` 会拷贝当前 `contextvars.Context`，实测可见，据此不需要
        在该入口手工 `begin_task`（那会在每个新入口重复一遍）。
        """
        agent = _resolve(task)
        skill_id = (task.parameters or {}).get("skill_id", "") or ""
        if not skill_id:
            raise RuntimeError("execute_skill requires parameters.skill_id")
        executor = getattr(agent, "tool_executor", None)
        if executor is None:
            raise RuntimeError("agent tool executor not available")
        import asyncio

        return asyncio.run(
            executor.execute_skill_tool(skill_id, dict(task.parameters or {}))
        )

    def _run_workflow(task, ctx):
        workflow_id = (task.parameters or {}).get("workflow_id", "") or ""
        if not workflow_id:
            raise RuntimeError("run_workflow requires parameters.workflow_id")
        from neurova.api.endpoints.neurflow_api import get_workflow_agent_deps

        deps = get_workflow_agent_deps()
        workflow = deps["load_published_workflow"](workflow_id)
        if workflow is None:
            raise RuntimeError(f"workflow not found or not published: {workflow_id}")
        inputs = (task.parameters or {}).get("inputs") or {}
        import asyncio

        return asyncio.run(deps["run_workflow"](workflow, inputs))

    def _run_canvas(task, ctx):
        """定时执行一张已保存的画布：编译成 neurflow 工作流后走同一执行引擎。

        这是「Agent 自建工作流 → 定时跑」的闭环入口：画布由 canvas_* 工具创建并持久化，
        这里按 id 取快照、编译、执行；每次触发都用当时的画布版本。
        """
        canvas_id = (task.parameters or {}).get("canvas_id", "") or ""
        if not canvas_id:
            raise RuntimeError("run_canvas requires parameters.canvas_id")
        from neurova.collaboration.canvas_bridge import canvas_to_workflow
        from neurova.collaboration.canvas_store import get_canvas_store
        from neurova.collaboration.neurflow.execution_engine import get_workflow_executor

        user_id = (task.parameters or {}).get("user_id") or None
        # 系统派发按任务属主身份执行（与 NeurFlow cron 同口径）：读取不做
        # 交互式属主校验，否则工具建的画布（属主 default）在真实用户下永远读不到。
        record = get_canvas_store().get(canvas_id, requester_id=None)
        if record is None:
            raise RuntimeError(f"canvas not found: {canvas_id}")
        workflow = canvas_to_workflow(record, name=record.get("name") or canvas_id)
        inputs = (task.parameters or {}).get("inputs") or {}
        executor = get_workflow_executor()

        async def _execute():
            instance = executor.create_instance(
                workflow, inputs=inputs, user_id=user_id or "default"
            )
            return await executor.execute(
                workflow,
                inputs=inputs,
                user_id=user_id or "default",
                instance=instance,
            )

        import asyncio

        instance = asyncio.run(_execute())
        status = getattr(instance.status, "value", instance.status)
        return {
            "success": str(status) in ("completed", "succeeded", "success"),
            "status": str(status),
            "outputs": getattr(instance, "outputs", None) or {},
            "error": getattr(instance, "error", None),
        }

    scheduler.register_handler("send_message", _send_message)
    scheduler.register_handler("execute_skill", _execute_skill)
    scheduler.register_handler("run_workflow", _run_workflow)
    scheduler.register_handler("run_canvas", _run_canvas)
    logger.info(
        "registered scheduler action handlers: send_message / execute_skill / run_workflow / run_canvas"
    )
