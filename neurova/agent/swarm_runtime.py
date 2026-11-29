# -*- coding: utf-8 -*-
"""蜂群共享运行设施：上下文、常量与进程级惰性单例。"""
from __future__ import annotations

import json
import logging
import os
import threading
from contextvars import ContextVar
from typing import Any, Callable, Dict

logger = logging.getLogger(__name__)

StreamEmitter = Callable[[str, Any], None]

_subagentDepthVar: ContextVar = ContextVar("neurova_subagent_depth", default=0)

def current_subagent_depth() -> int:
    """当前执行上下文所在的派生深度（顶层 = 0）。"""
    return int(_subagentDepthVar.get() or 0)

def set_subagent_depth(depth: int):
    """绑定当前执行的派生深度，返回 token 供复位。"""
    return _subagentDepthVar.set(int(depth))

def reset_subagent_depth(token) -> None:
    """复位派生深度到绑定前（token 由 set_subagent_depth 返回）。"""
    _subagentDepthVar.reset(token)

_currentSubagentIdVar: ContextVar = ContextVar("neurova_current_subagent_id", default="")

def currentSubagentId() -> str:
    """当前执行上下文对应的 member run id（顶层会话 = 空串）。"""
    return str(_currentSubagentIdVar.get() or "")

def setCurrentSubagentId(subagent_id: str):
    """绑定当前执行的 member run id，返回 token 供复位。"""
    return _currentSubagentIdVar.set(str(subagent_id or ""))

def resetCurrentSubagentId(token) -> None:
    """复位 member run id 到绑定前（token 由 setCurrentSubagentId 返回）。"""
    _currentSubagentIdVar.reset(token)

SUBAGENT_BUDGET_ENV = "NEUROVA_SWARM_SUBAGENT_BUDGET_SEC"

SUBAGENT_CONTEXT_SOFT_TARGET_TOKENS = 20000

AUTO_BACKGROUND_ENV = "NEUROVA_SWARM_AUTO_BACKGROUND_AFTER_S"

STALL_FIRST_REMINDER_ENV = "NEUROVA_SWARM_STALL_FIRST_S"

STALL_REMINDER_CAP_ENV = "NEUROVA_SWARM_STALL_CAP_S"

STALL_FIRST_REMINDER_DEFAULT_S = 900.0

STALL_REMINDER_CAP_DEFAULT_S = 14400.0

MERGE_APPROVAL_LEVEL_ENV = "NEUROVA_SWARM_MERGE_APPROVAL_LEVEL"

TEAM_DUTY_PROMPT_MAX_CHARS = 2000

from neurova.core.agent_run_ledger import (
    SUBAGENT_CAUSE_CANCELLED, SUBAGENT_CAUSE_TIMEOUT,
)

EVENT_TASK_SUMMARY_CHARS = 80

EVENT_ERROR_SUMMARY_CHARS = 160

def mcpBorrowedToolNames() -> frozenset:
    """P3（蜂群对照 #8）：父上下文当前可用的 MCP 工具名快照（借用面）。

    进程级 MCP 客户端单例的已缓存工具即"父能用的 MCP 面"；子代理与父同身份
    执行，执行期仍走 MCP 既有授权/防火墙管线——借用只放行**调用面**，
    MCP 生命周期管理（装/卸/启停插件）本就是内置工具，不在 mcp.* 命名空间。
    fail-open：枚举失败回空集（不借，收窄不失守）。
    """
    try:
        from neurova.tool_layers.mcp_client import get_mcp_client

        client = get_mcp_client()
        if client is None:
            return frozenset()
        names = set()
        for tool in client.list_tools() or []:
            raw = str((tool or {}).get("name") or "").strip()
            server = str((tool or {}).get("server_id") or "").strip()
            if raw:
                names.add(raw)
                if server:
                    names.add(f"mcp.{server}.{raw}")
        return frozenset(names)
    except Exception:  # noqa: BLE001 - MCP 面不可枚举时不借
        return frozenset()

def computeSubagentToolAllowlist(
    subagentType: str, borrowMcp: frozenset = frozenset()
) -> frozenset:
    """按子代理类型计算工具面白名单（P1 蜂群对照；spawn 与测试共用的单一出口）。

    - general：全量内置工具 − 成员剔除集（见 ``MAIN_AGENT_ONLY_TOOLS``）；
      可选借用父上下文的 MCP 调用面（``borrowMcp`` 快照，P3 #8）；
    - explore：只读白名单 − 成员剔除集（检索/侦察型子代理不拿写工具，也不借 MCP）。
    执行咽喉（ToolExecutor._execute_single_tool）据 member 上下文绑定的
    白名单强制拦截面外工具。
    """
    from neurova.builtin_tools import (
        MAIN_AGENT_ONLY_TOOLS,
        get_builtin_tool_capability,
        get_registered_tool_names,
    )

    if str(subagentType or "").strip().lower() == "explore":
        readonlyNames = []
        for toolName in get_registered_tool_names():
            cap = get_builtin_tool_capability(toolName)
            if cap is not None and getattr(cap, "readOnly", False):
                readonlyNames.append(toolName)
        return frozenset(readonlyNames) - MAIN_AGENT_ONLY_TOOLS
    # 前台输入注入族（P2-4 电脑操控对照）：对齐「CUA 仅主代理」——多代理并发抢
    # 真实鼠标/键盘 = 互踩用户桌面；观察面与 shell/ssh 保留。
    from neurova.computer_use import foregroundDesktopTools

    return (frozenset(get_registered_tool_names()) - MAIN_AGENT_ONLY_TOOLS
            - foregroundDesktopTools()) | frozenset(borrowMcp)

def memberChatScope(run: Any) -> str:
    """蜂群 member 轮的记忆作用域标签（S9 要点4 共享黑板）。

    run 关联协作房间时复用 ``room:<room_id>`` 作用域语义（不新造作用域体系）：
    同房间内跨成员共享、群群隔离、读单聊基线，全部继承 room 既有语义。
    返回空串 = 无房间关联，走缺省 direct。
    """
    roomId = str(getattr(run, "room_id", "") or "").strip()
    return f"room:{roomId}" if roomId else ""

def composeTeamDutyTask(task: str, member: Any) -> str:
    """团队成员职责 prompt 拼进任务书角色段（S9/S10 唯一拼装形态）。

    职责来自团队名册（用户资产），进任务书前受 ``TEAM_DUTY_PROMPT_MAX_CHARS``
    约束（"正文不得按字面量砍长度"钉子：上限是具名常量）。无职责时原样返回。
    """
    duty = str((member or {}).get("prompt") or "").strip()
    if not duty:
        return task
    roleLabel = str((member or {}).get("role") or "participant")
    return f"[团队职责 · {roleLabel}] {duty[:TEAM_DUTY_PROMPT_MAX_CHARS]}\n\n{task}"

def _settingsDefaultSubagentDepth() -> int:
    """深度上限的默认值：**取自** `agent_limits_settings.DEFAULTS` 单源。

    本函数只是把单源的值搬进类属性（供设置不可读时的 `_effective_max_depth()`
    回落），不在此手抄第二份数字。单源不可导入是真实故障，交给 import 出声，
    不吞异常改成静默常量。
    """
    from neurova.security.agent_limits_settings import DEFAULTS

    return int(DEFAULTS["max_subagent_depth"])

_RECEIPT_CONN = None

_RECEIPT_CONN_LOCK = threading.RLock()

def _receiptConnection():
    """命令回执库连接（按数据根派生单文件；command_receipt 独立版本域）。

    与 mobile_ws_ledger 同范式：每域一库，user_version 互不干扰。
    """
    global _RECEIPT_CONN
    if _RECEIPT_CONN is not None:
        return _RECEIPT_CONN
    with _RECEIPT_CONN_LOCK:
        if _RECEIPT_CONN is None:
            import sqlite3

            from neurova.core.command_receipt import ensureReceiptStore
            from neurova.core.data_root import get_data_root

            path = get_data_root() / "command_receipt.db"
            path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(path), check_same_thread=False)
            ensureReceiptStore(conn)
            _RECEIPT_CONN = conn
    return _RECEIPT_CONN

def _receiptRejection(exc: Exception) -> Dict[str, Any]:
    """回执类错误 → 蜂群统一拒绝结构（诚实点名原因，不吞不改写）。"""
    from neurova.core.command_receipt import (
        CommandIdConflictError,
        PreviouslyRejectedError,
    )

    reason = "COMMAND_IN_FLIGHT"
    if isinstance(exc, CommandIdConflictError):
        reason = "COMMAND_ID_CONFLICT"
    elif isinstance(exc, PreviouslyRejectedError):
        reason = "COMMAND_PREVIOUSLY_REJECTED"
    return {
        "rejected": True,
        "rejection": reason,
        "success": False,
        "error": f"[{reason}] {exc}",
    }

def _handoffTokenCap() -> int:
    """续跑交接的 token 预算上限（B2）：环境变量可覆盖，缺省取工件模块单源。

    非法值回落缺省；夹取（[1024, 64000]）由 buildHandoff 内的 clampTokenCap 兜住。
    """
    raw = (os.environ.get("NEUROVA_CONTEXT_HANDOFF_TOKEN_CAP") or "").strip()
    if raw:
        try:
            return int(raw)
        except ValueError:
            logger.warning("NEUROVA_CONTEXT_HANDOFF_TOKEN_CAP=%r 不是整数，回落缺省", raw)
    from neurova.agent.context_transfer import DEFAULT_TOKEN_CAP

    return DEFAULT_TOKEN_CAP

_EVENT_STORE = None

_EVENT_STORE_LOCK = threading.RLock()

def _eventStore():
    """全局事件库连接（惰性单例；库文件落 swarm_runs 目录下专用文件）。

    双写纪律：JSONL 账本仍是 H-4 一手事实源，本库是全局序镜像（重放/快照
    协议用）；镜像 fail-open，绝不阻断蜂群主流程。
    """
    global _EVENT_STORE
    if _EVENT_STORE is not None:
        return _EVENT_STORE
    with _EVENT_STORE_LOCK:
        if _EVENT_STORE is None:
            from pathlib import Path

            from neurova.agent.swarm_event_store import SwarmEventStore
            from neurova.core.data_root import dataPath

            store = SwarmEventStore(str(Path(dataPath("swarm_runs")) / "event_store.db"))
            _EVENT_STORE = store
    return _EVENT_STORE

def getSwarmEventStore():
    """全局事件库单例的公开访问器（M5：console 读面/清理任务消费）。"""
    return _eventStore()

def pruneSwarmEventStoreOnce() -> int:
    """清理全局事件库超窗事件（M5）：仅镜像库（重放用途，保留窗默认 1 天
    env 可调），JSONL 一手账本不动——超窗事件的事实源仍在。先发布
    pruned-through 边界再删（A2 语义：游标过旧的客户端诚实降级快照）。"""
    from neurova.agent.swarm_event_store import envKeepWindowSeconds

    removed = _eventStore().pruneCovered(keep_window_s=envKeepWindowSeconds())
    if removed:
        logger.info("Swarm: 全局事件库清理 %s 条超窗事件（保留窗 %ss）",
                    removed, envKeepWindowSeconds())
    return removed

def registerSwarmEventPruneJob(scheduler: Any) -> bool:
    """把镜像库清理挂成小时级系统 job（M5；同 jobId replace_existing 幂等）。

    挂 app lifespan（同企业源巡检范式）而非 SwarmManager 构造器——不拉起
    调度器，单测零污染。"""
    if scheduler is None or not hasattr(scheduler, "addSystemJob"):
        return False
    scheduler.addSystemJob(pruneSwarmEventStoreOnce, "swarm_event_store_prune", 3600)
    return True

def _deliveryLedger():
    """子代理完成投递账本（B1）：投递单 pending→claimed→acknowledged|disposed
    的状态机与父闲补投，接在 pushParentMail 唯一写点与邮箱消费侧 ack 镜像。
    单例单源在 delegated_delivery.getDeliveryLedger，此处委托（历史调用点不变）。"""
    from neurova.agent.delegated_delivery import getDeliveryLedger

    return getDeliveryLedger()

def _mailOutbox():
    """effect outbox（A3）：崩溃安全的投递**意图层**（SQLite 持久）。

    与 _deliveryLedger 同范式委托：单例单源在 mail_outbox.getMailOutbox。
    分工——账本记投递的活体状态（进程内），outbox 记投递意图（跨崩溃），
    邮箱 messageId 幂等是重投去重的安全网。
    """
    from neurova.agent.mail_outbox import getMailOutbox

    return getMailOutbox()

def redeliverOutboxIntent(intent: Dict[str, Any]) -> bool:
    """outbox 启动对账的投递函数（swarm.py 是邮箱投递唯一写点，重投也落此）。

    正文/优先级/messageId 均取自登记时的 payload——messageId 不变，邮箱按
    messageId 幂等去重，崩溃前已入箱的消息重投只补销账、不重复生效
    （宁重不丢）。
    """
    from neurova.agent.mailbox import get_agent_mailbox

    payload = intent.get("payload") or {}
    envelope = payload.get("envelope")
    if envelope is None:
        envelope = {}
    return get_agent_mailbox().push(
        str(payload.get("session_id") or ""),
        f"[{payload.get('tag') or '子Agent结果'}] "
        + json.dumps(envelope, ensure_ascii=False),
        priority=str(payload.get("priority") or "normal"),
        message_id=str(payload.get("message_id") or intent.get("intent_id") or ""),
    )

_RUN_QUEUE = None

_RUN_QUEUE_LOCK = threading.RLock()

def _runQueue():
    """排队 run 管理面（B4，惰性单例）：队列位次/优先级/取消/任务书修订。"""
    global _RUN_QUEUE
    if _RUN_QUEUE is not None:
        return _RUN_QUEUE
    with _RUN_QUEUE_LOCK:
        if _RUN_QUEUE is None:
            from neurova.agent.run_queue import RunQueue

            _RUN_QUEUE = RunQueue()
    return _RUN_QUEUE
