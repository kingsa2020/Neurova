"""
Web Console API - 控制台后端 API
"""

import asyncio
import datetime
import json
from collections import deque
from neurova.core import config
from neurova.core.logger import get_logger
import os
import re
import threading
import time
import typing
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel
from typing import Any, Dict, List, Optional

from neurova.api.deps import get_current_user, require_admin
from neurova.agent.turn_coordinator import yieldWaitPolicy
from neurova.core.agent_run_ledger import (
    ENTRY_CONSOLE,
    ENTRY_CHANNEL,
    ENTRY_V1CHAT,
    ENTRY_V1CHAT_STREAM,
    AgentRunLedger,
    reportAdmissionOutcome,
    requestTurnAdmission,
    resumeTurnIdentity,
)
from neurova.api.endpoints import defaultAgentId, get_agent_instance
from neurova.api.agent_access import agentOwnerById, can_access_agent, requireAgentOwner
from neurova.api.endpoints.console_sse import (  # noqa: F401  再导出：投影实现已迁出（批次 5）
    _build_tool_events,
    _call_key,
    _extract_approval_payload,
    _extract_build_interaction,
    _extract_plan_update,
    _result_key_hash,
    _sse_events_from_emitter_item,
    _strip_heavy_payload,
)

#: 再导出契约：`console_sse.__all__` 的每个成员在这里保持同名可导入——
#: 迁出时漏了两枚（`_extract_plan_update`/`_extract_approval_payload`），
#: mobile_pairing 的惰性导入与两档测试因此在收集期 ImportError。
__all__ = [
    "_build_tool_events",
    "_call_key",
    "_extract_approval_payload",
    "_extract_build_interaction",
    "_extract_plan_update",
    "_result_key_hash",
    "_sse_events_from_emitter_item",
    "_strip_heavy_payload",
]
from neurova.api.endpoints.sse_items import ItemEventMapper
# 反馈回写实现已迁出（批次 5）；再导出保持 `console._apply_feedback_to_*`
# 的历史引用与 monkeypatch 路径不破（契约见 test_console_split_contract）。
from neurova.api.endpoints.console_feedback import (  # noqa: F401
    _apply_feedback_to_channels,
    _apply_feedback_to_crystallizer,
    _apply_feedback_to_ekb,
    _apply_feedback_to_entries,
    _apply_feedback_to_facts,
    _apply_feedback_to_memory,
    _apply_feedback_to_reflections,
    _maybe_crystallize_annotation,
    submitChatFeedback,
)
# 会话读面辅助已迁出（批次 5 Phase 3）；再导出保持 `console._xxx` 的历史
# 引用与 monkeypatch 路径不破（契约见 test_console_split_contract）。
from neurova.api.endpoints.console_session_views import (  # noqa: F401
    _check_session_ownership,
    _find_session_target,
    _session_summary,
    _sync_agent_history_from_session,
)
# 轮次写面实现已迁出（批次 5 Phase 5）；路由签名留门面、实现委托新模块。
from neurova.api.endpoints.console_round_ops import (  # noqa: F401
    deleteRound,
    forkSession,
    setCheckpoint,
)
# 会话生命周期写面实现已迁出（批次 5 Phase 6）；同上，门面只留签名。
from neurova.api.endpoints.console_session_ops import (  # noqa: F401
    archiveSession,
    autoTitleSession,
    createSession,
    deleteSession,
    pinSession,
    renameSession,
    reorderSessions,
    unarchiveSession,
)
# 存量只读面实现已迁出（批次 5 Phase 7）；同上，门面只留签名。
from neurova.api.endpoints.console_reads import (  # noqa: F401
    getFeedbackStats,
    getHistory,
    getTimeline,
    listArchived,
    listRunningTasks,
    listSessions,
)
# 流式聊天实现已迁出（批次 5 Phase 8）；同上，门面只留签名与文档。
from neurova.api.endpoints.console_chat import (  # noqa: F401
    runConsoleChat,
)

from neurova.session_repository import get_session_repository

logger = get_logger(__name__)
router = APIRouter()


# ── Connection Manager ─────────────────────────────────


class ConnectionManager:
    def __init__(self):
        self._connections: typing.Dict[str, WebSocket] = {}
        # RES-P2-13：每用户站内消息有界（旧 list 只增不清，推送频繁时慢漏）
        self._messages: typing.Dict[str, typing.Deque[dict]] = {}

    async def connect(self, websocket: WebSocket, client_id: str):
        await websocket.accept()
        self._connections[client_id] = websocket

    def disconnect(self, client_id: str):
        self._connections.pop(client_id, None)

    async def send_personal_message(self, message: dict, client_id: str):
        ws = self._connections.get(client_id)
        if ws:
            try:
                await ws.send_json(message)
            except Exception:
                self.disconnect(client_id)

    async def broadcast(self, message: dict):
        disconnected = []
        for cid, ws in self._connections.items():
            try:
                await ws.send_json(message)
            except Exception:
                disconnected.append(cid)
        for cid in disconnected:
            self.disconnect(cid)

    # 单用户离线缓冲上限：取走前的积压封顶，超限丢最旧
    MAX_USER_MESSAGES = 100

    def store_message(self, user_id: str, message: dict):
        msgs = self._messages.setdefault(
            user_id, deque(maxlen=self.MAX_USER_MESSAGES)
        )
        message["stored_at"] = time.time()
        msgs.append(message)

    def get_messages(self, user_id: str, since: float = 0) -> list:
        return [m for m in self._messages.get(user_id, []) if m.get("stored_at", 0) > since]


_manager = ConnectionManager()
def _resolveConsoleUploadDir() -> Path:
    """console 上传落点：显式配置 > 数据根下的 `uploads/console`。

    原兜底 `"uploads/console"` 是 CWD 相对——模块导入期就建目录，
    换个启动目录就把用户上传件散到别处（真后端冒烟实测 CWD 多出 `uploads/`）。
    """
    from neurova.core.data_root import get_data_root

    configured = config.get("NEUROVA_CONSOLE_UPLOADS")
    return Path(configured) if configured else get_data_root() / "uploads" / "console"


_CONSOLE_UPLOAD_DIR = _resolveConsoleUploadDir()
_CONSOLE_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)


def _safe_filename(filename: str) -> str:
    name = re.sub(r"[^\w\.\-]", "_", filename)
    return name[:200] if name else "unnamed"


def _tail_text_file(path: str, lines: int = 100) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return "".join(f.readlines()[-lines:])
    except Exception as e:
        return f"Error reading file: {e}"


def _get_user_id(request, current_user: Optional[Dict[str, Any]] = None) -> str:
    """用户身份解析：JWT current_user 优先，request.state 兜底。

    根因修复 2026-09-07：无中间件注入 request.state.user_id 时旧实现恒返回
    "anonymous"，导致会话端点越权校验形同虚设（anonymous==anonymous 恒过）。
    """
    if isinstance(current_user, dict) and current_user.get("user_id"):
        return str(current_user["user_id"])
    return getattr(request.state, "user_id", "anonymous")


def _establishRequestOwner(user_id: str) -> None:
    """在请求边界建立请求级属主——`/chat` 与 `/ws` 共用这一处取法。

    §6-153 的命中点形状：批 9 把管线里"每轮按 `metadata['user_id']` 补写通道"的双写
    删掉时只在 `chat.py` 补了边界写点，console 面漏了。漏了会怎样不是"少个字段"：
    `get_request_user_id()` 为空 ⇒ usage 入账落 `"anonymous"`
    （`multi_model_client:876/1156`）、按日 LLM 配额整条不判（`:1426` 无身份即放行）、
    客户端自带全新 session_id 时会话落空属主，而 `session_manager:1650` 的口径是
    "空属主不过滤"——那条会话出现在**每个**登录用户的列表里。

    位置是语义不是风格：`set_request_user_id` 必须发生在
    `asyncio.create_task(...)` **之前**，task 创建时复制的是当前上下文；
    也不能写进 `event_stream` 闭包（那要等客户端开始读才执行，而回合在请求边界就成立了）。
    """
    from neurova.core.identity_context import set_request_user_id

    set_request_user_id(user_id)


def _agentAccessible(agent_id: str, user_id: str, role: str) -> bool:
    """agent 访问判定（P1-1）：判据统一走 agent_access 单源。

    `agent_id` 为空按"当前默认 agent"解析（与 `get_agent_instance()` 同一口径），
    WS 腿的默认 agent 门与 HTTP 聊天面共用这一份判定，不再各写各的。
    """
    return can_access_agent(user_id, role, agentOwnerById(agent_id or defaultAgentId()))


def _gate_agent_instance(agent_id: str, current_user: Dict[str, Any], *, action: str) -> None:
    """console 会话面取用 agent 实例前的属主门（P1-1，2026-11-16 审计）。

    与 /v1/chat 执行门同源：admin 全量；非 admin 仅属主；**无主仅 admin**。
    实例未装配（`get_agent_instance` 为 None）时没有可被驱动的他人资源，
    放行交给既有 503/回退语义——门只拦"真在跑的他人 agent"。
    """
    resolved = agent_id or defaultAgentId()
    if get_agent_instance(resolved) is None:
        return
    requireAgentOwner(resolved, current_user, action=action)


# ── Models ─────────────────────────────────────────────


class ChatRequest(BaseModel):
    message: str
    session_id: typing.Optional[str] = None
    agent_id: typing.Optional[str] = None
    stream: bool = True
    model: typing.Optional[str] = None
    # 思考程度：light(简单) / standard(标准) / deep(深度)；空串=默认
    thinking_effort: typing.Optional[str] = ""
    # B1-3 思考控制两级旋钮：开关 + token 预算，
    # 经 metadata → 管线 → LLMClient 按 compat 门控注入请求体
    thinking_enabled: typing.Optional[bool] = None
    thinking_budget: typing.Optional[int] = None
    # R-3 修复: 附件文件 ID 列表（前端 /files/upload 后携带）。此前 Pydantic
    # 静默丢弃该字段，模型完全感知不到上传文件。
    file_ids: typing.Optional[typing.List[str]] = None
    # 前端发送时刻（ISO）。随 metadata 持久化到该轮两条消息，作为轮次
    # 操作（编辑覆写/删除一轮/反馈）的双路定位键之一 — 服务端 add_message
    # 用自己的 now 落盘，客户端时间戳不落盘会导致实时轮次无法定位。
    client_timestamp: typing.Optional[str] = None
    # 补课 8（断线重连+replay 快进）：从该缓冲序号起重放事件（客户端已
    # 消费的最后序号）；None=全新请求（不重放）。配合会话级事件缓冲使用。
    replay_from: typing.Optional[int] = None
    # 构建会话：本回合由 BuildSession 发起时携带；工具门禁据此做就绪检查
    build_session_id: typing.Optional[str] = None


def attach_files(file_ids: typing.Optional[typing.List[str]], user_id: str) -> typing.List[dict]:
    """解析前端携带的 file_ids 为附件元数据列表（仅属主可见）。

    R-3 修复: 按 id 从 files_api 存储读取元数据；无效/非属主 id 跳过，
    不中断整轮对话。结果可 JSON 序列化（metadata 落盘经 _json_safe）。
    """
    if not file_ids:
        return []
    try:
        from neurova.api.endpoints import files_api
    except Exception:  # noqa: BLE001 - 依赖缺失时降级为空附件列表
        return []
    attachments: typing.List[dict] = []
    for fid in file_ids:
        info = files_api.get_attachment_info(fid, user_id)
        if not info:
            continue
        attachments.append(
            {
                "file_id": info.get("file_id", ""),
                "filename": info.get("filename", ""),
                "file_type": info.get("file_type", "file"),
                "mime_type": info.get("mime_type", ""),
                "size": info.get("size", 0),
                "path": info.get("path", ""),
            }
        )
    return attachments


# 真流式：发射器队列的结束哨兵
_EMIT_DONE = object()

# ── 断线重连事件缓冲（补课 8）──────────────────────────────
# 每 session 保留最近一轮 SSE 事件的有序缓冲：客户端断线后带
# replay_from=<已消费序号> 重连，服务端快进重放尾部（不重放已确认段）。
# 内存有界：每 session 上限 MAX_BUFFERED_EVENTS，session 数上限
# MAX_REPLAY_SESSIONS（LRU 淘汰），空闲 TTL 清理——防长会话内存膨胀。
_REPLAY_BUFFER_TTL_SECONDS = 600.0
MAX_BUFFERED_EVENTS = 500
MAX_REPLAY_SESSIONS = 50
_replay_buffers: Dict[str, Dict[str, Any]] = {}
#: 生产侧回合任务的强引用集。裸 `asyncio.create_task` 的返回值若没人持有，
#: 任务可能在下一次 GC 前就没了——"回合是否存在"绝不能取决于有没有人在读它，
#: 更不能取决于解释器什么时候回收句柄（第 0b 步）。done 回调即时摘除，不越积越多。
_TURN_TASKS: "set[asyncio.Task]" = set()
_replay_buffers_lock = asyncio.Lock()


def _buffer_replay_events(session_id: str, events: typing.List[Dict[str, Any]]) -> None:
    """把一轮事件追加进会话缓冲（有界，超限丢最旧）。"""
    buf = _replay_buffers.get(session_id)
    if buf is None:
        if len(_replay_buffers) >= MAX_REPLAY_SESSIONS:
            # LRU：淘汰最旧 last_active
            oldest = min(_replay_buffers.items(), key=lambda kv: kv[1]["last_active"])
            _replay_buffers.pop(oldest[0], None)
        buf = {"events": [], "next_seq": 0, "last_active": time.time()}
        _replay_buffers[session_id] = buf
    buf["last_active"] = time.time()
    for event in events:
        seq = buf["next_seq"]
        buf["next_seq"] += 1
        buf["events"].append((seq, event))
    if len(buf["events"]) > MAX_BUFFERED_EVENTS:
        buf["events"] = buf["events"][-MAX_BUFFERED_EVENTS:]


def _get_replay_tail(session_id: str, replay_from: int) -> typing.List[Dict[str, Any]]:
    """取 seq > replay_from 的待重放事件；缓冲不存在/过期返回空。

    审计 §3.1-17：原实现先写 `last_active = now` 再拿它判 TTL——
    `now - last_active ≈ 0` 恒小于 TTL，过期判定是死代码。改为先读旧值判定，
    未过期才触碰 last_active。
    """
    buf = _replay_buffers.get(session_id)
    if buf is None:
        return []
    now = time.time()
    if now - float(buf.get("last_active") or 0) > _REPLAY_BUFFER_TTL_SECONDS:
        return []
    buf["last_active"] = now
    return [event for seq, event in buf["events"] if seq > replay_from]


async def _gc_replay_buffers() -> None:
    """TTL 清理过期缓冲（每轮请求顺带触发，无独立任务）。"""
    async with _replay_buffers_lock:
        now = time.time()
        expired = [sid for sid, b in _replay_buffers.items() if now - b["last_active"] > _REPLAY_BUFFER_TTL_SECONDS]
        for sid in expired:
            _replay_buffers.pop(sid, None)


# ── AgentRun 台账接线───────────────────────
# 台账执行体与闸口准入住在 `core/agent_run_ledger`（四入口共用一份实现，§6-46）；
# 这里只留网页入口自己的载荷表与响应装配。


# ── 挂起回合的载荷与续跑取行 ─────────────────────────────────────
# 写侧（parkTurn 的 payload）与读侧（resume 端点重建请求）共用同一份字段表——
# 两边各抄一遍字段名，就是"续跑时丢了思考预算/附件"这类错的第一来源。
_TURN_PAYLOAD_FIELDS = (
    "message",
    "agent_id",
    "model",
    "thinking_effort",
    "thinking_enabled",
    "thinking_budget",
    "file_ids",
    "client_timestamp",
)


def _turnResumePayload(body: ChatRequest, session_id: str, agent_id: str) -> Dict[str, Any]:
    payload: Dict[str, Any] = {name: getattr(body, name, None) for name in _TURN_PAYLOAD_FIELDS}
    payload["session_id"] = session_id
    payload["agent_id"] = agent_id or payload.get("agent_id")
    payload["stream"] = True
    # entry 决定续跑回到哪条入口重建请求（`/v1/chat` 的 temperature/max_tokens 与
    # 这里的 thinking_*/file_ids 语义不同，一律按网页请求重建就是静默丢参数）
    payload["entry"] = ENTRY_CONSOLE
    return payload


def _turnRequestFromPayload(payload: Dict[str, Any]) -> ChatRequest:
    data: Dict[str, Any] = {name: payload.get(name) for name in _TURN_PAYLOAD_FIELDS}
    data["session_id"] = payload.get("session_id")
    data["stream"] = True
    return ChatRequest(**data)


async def _requireRunRow(run_id: str) -> Dict[str, Any]:
    """按 run_id 取行；台账关着或行不存在都如实失败（不返回 None 让上层猜）。"""
    from neurova.core import agent_run_store as _ars

    if not _ars.run_gate_enabled():
        raise HTTPException(
            status_code=503,
            detail="run 台账已关闭（NEUROVA_RUN_GATE=off），挂起/续跑能力随之不可用",
        )
    row = await asyncio.to_thread(_ars.get_agent_run_store().get, run_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"未找到 run {run_id!r}")
    return row


def _isAdminIdentity(current_user: Any) -> bool:
    return isinstance(current_user, dict) and current_user.get("role") == "admin"






class CommandRequest(BaseModel):
    command: str
    args: typing.Optional[typing.List[str]] = None


# ── Chat endpoints ─────────────────────────────────────


def _error_event_payload(message) -> dict:
    """P1-3：错误事件结构化分型。

    可重试白名单 = rate_limited / transient；认证/参数/上下文溢出等不可重试。
    分类失败 fail-open 返回空 dict，不影响 error 事件本体。
    """
    text = str(message or "")
    if not text.strip():
        return {}
    try:
        from neurova.llm.model_error_policy import classify_model_error

        decision = classify_model_error(text)
        return {"error_kind": decision.kind, "retryable": decision.retryable}
    except Exception:  # noqa: BLE001
        return {}


def _should_emit_quota_event(message) -> bool:
    """配额类错误（rate_limited）发独立 quota_limited 事件（配额横幅引导）。"""
    return _error_event_payload(message).get("error_kind") == "rate_limited"














@router.post("/chat")
async def post_console_chat(
    body: ChatRequest,
    request: Request,
    current_user: typing.Dict[str, typing.Any] = Depends(get_current_user),
    resume_run_id: str = "",
):
    """流式聊天接口（SSE），实现已迁 console_chat.runConsoleChat。

    `resume_run_id` 只由 `/chat/resume` 端点在服务端填入（不是请求体字段，客户端
    无从伪造）：它让续跑复用台账里的原行，并以**原回合属主**的身份执行。
    """
    return await runConsoleChat(body, request, current_user, resume_run_id)


class ReviewRequest(BaseModel):
    content: str = ""
    focus: str = ""
    agent_id: str = ""


@router.post("/chat/review")
async def post_console_chat_review(
    body: ReviewRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """代码评审受限子会话。

    禁工具/禁网（纯文本进出）、独立 rubric、强制 JSON findings
    （P0-P3 优先级 + code_location），解析失败如实返回 raw。
    """
    content = (body.content or "").strip()
    if not content:
        raise HTTPException(status_code=400, detail="content 不能为空（提供待评审的 diff 或文本）")
    # P1-1：评审驱动的是该 agent 的 LLM，实例在而身份不可访问先 403（503 语义保持）
    _gate_agent_instance(body.agent_id or "", current_user, action="评审")
    agent = get_agent_instance(body.agent_id or "")
    if agent is None or getattr(agent, "llm_client", None) is None:
        raise HTTPException(status_code=503, detail="Agent 未就绪")
    from neurova.agent.review import run_review

    llm = agent.llm_client
    result = await run_review(lambda messages: llm.chat(messages), content, focus=body.focus)
    return {"code": 0, "message": "success", "data": result}


@router.post("/chat/steer")
async def post_console_chat_steer(
    body: Dict[str, Any],
    request: Request,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """turn 进行中插话。

    消息进会话级 steer 邮箱，agent loop 在工具轮间隙排空并并入下一轮
    采样（不取消、不重启 turn）。TTL 300s 无消费自动丢弃。
    """
    session_id = str(body.get("session_id", "") or "")
    message = str(body.get("message", "") or "")
    if not session_id or not message.strip():
        raise HTTPException(status_code=400, detail="session_id 与 message 不能为空")
    repo = get_session_repository()
    target = repo.find_session(session_id)
    if target is not None:
        _check_session_ownership(target, _get_user_id(request, current_user))
    from neurova.core.steer_queue import get_steer_queue

    queue = get_steer_queue()
    queued = queue.push(session_id, message)
    return {
        "code": 0,
        "message": "success",
        "data": {"queued": queued, "pending": queue.pending(session_id)},
    }


@router.post("/chat/stop")
async def post_console_chat_stop(
    session_id: str,
    request: Request,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """停止运行中的对话

    P0-2 真取消：cancel per-session 注册的 chat asyncio task，取消沿
    await 点传播中断 LLM/工具执行；SSE 流以 stopped+done 收尾。
    审计 2026-09-11 P0-3：补鉴权 + 会话归属校验（原实现匿名可停任意会话）。
    复核修正：归属校验只拒绝"已落盘且属他人"的会话（403）——新会话
    首轮流式期间 session 文件尚未落盘（add_message 轮末才写），此时
    find_session 返回 None，若照搬 history 的 404 语义会把停止按钮
    打断在最需要取消的场景上；会话不存在时放行旧语义（取消按 session_id
    匹配运行任务，无可取消则 stopped=False）。
    """
    repo = get_session_repository()
    target = repo.find_session(session_id)
    if target is not None:
        # 与 history/delete 端点同规（空 user_id 视为共享会话放行）
        _check_session_ownership(target, _get_user_id(request, current_user))
    from neurova.core.task_tracker import get_task_tracker

    stopped = get_task_tracker().request_session_stop(session_id)
# 取消意图落库（台账里的活跃 run 标 cancel_requested，
# 供执行侧/审计/重启对账可见；fail-open 不影响停止结果）
    try:
        from neurova.core import agent_run_store as _ars

        if _ars.run_gate_enabled():
            await asyncio.to_thread(_ars.get_agent_run_store().request_cancel, session_id)
    except Exception:  # noqa: BLE001
        logger.debug("AgentRun 取消意图落库失败（忽略）", exc_info=True)
    return {
        "code": 0,
        "message": "Chat stopped" if stopped else "No running task",
        "data": {"session_id": session_id, "stopped": stopped > 0},
    }


@router.post("/chat/resume")
async def post_console_chat_resume(
    run_id: str,
    request: Request,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """人工续跑一条 parked 回合（拍板权限＝该回合属主 + 管理员）。

    这里**不另起第二条流式实现**：把行翻回 queued 后委托对应入口的处理协程，并带上
    `resume_run_id` 复用原行。台账与闸口的执行体只有一份（`core/agent_run_ledger`），
    续跑按载荷里的 `entry` 回到它原来那条入口——见下方分支。
    """
    from neurova.core import agent_run_store as _ars

    user_id = _get_user_id(request, current_user)
    row = await _requireRunRow(run_id)
    if not _isAdminIdentity(current_user):
        # 身份先判、状态后判：反过来会让陌生账号先拿到 409（等于确认这条 run 存在
        # 且已结束），归属面就漏了一格
        _check_session_ownership({"user_id": row.get("user_id") or ""}, user_id)
    if row.get("status") != _ars.PARKED_STATUS:
        raise HTTPException(
            status_code=409,
            detail=f"run {run_id!r} 当前是 {row.get('status')}，不是 parked，无可续跑的挂起回合",
        )

    rawPayload = row.get("resume_payload") or ""
    try:
        payload = json.loads(rawPayload) if rawPayload else None
    except json.JSONDecodeError:
        payload = None
    if not isinstance(payload, dict) or not str(payload.get("message", "")).strip():
        raise HTTPException(
            status_code=409,
            detail=(
                f"run {run_id!r} 处于 parked 但没有可用载荷（旧行或台账缺口），"
                "无法续跑——请让用户重发这一条"
            ),
        )

    flipped = await asyncio.to_thread(_ars.get_agent_run_store().takeForResume, run_id)
    if flipped is None:
        # 并发点续跑：另一发已经把它取走了。这里必须拒，不能把同一回合跑两遍
        raise HTTPException(status_code=409, detail=f"run {run_id!r} 已被取走或不再处于 parked")

    # 回到**它原来那条入口**重跑：`/v1/chat*` 的 temperature/max_tokens/metadata 在
    # 网页请求体里没有对应字段，一律按 ChatRequest 重建就是静默丢参数——那不是"近似
    # 重跑"，是另一轮对话。渠道挂起的这一轮走网页入口（会话本就落在属主的控制台里）。
    entry = str(payload.get("entry") or ENTRY_CONSOLE)
    if entry in (ENTRY_V1CHAT, ENTRY_V1CHAT_STREAM):
        from neurova.api.endpoints import chat as chat_mod

        if entry == ENTRY_V1CHAT:
            return await chat_mod.chat(
                request=request,
                body=chat_mod.turnRequestFromPayload(payload),
                current_user=current_user,
                resume_run_id=run_id,
            )
        return await chat_mod.chat_stream(
            request=request,
            body=chat_mod.turnRequestFromPayload(payload),
            current_user=current_user,
            resume_run_id=run_id,
        )

    return await post_console_chat(
        body=_turnRequestFromPayload(payload),
        request=request,
        current_user=current_user,
        resume_run_id=run_id,
    )


from neurova.api.endpoints.console_runs import (
    router as _consoleRunsRouter,
    get_console_chat_runs,
    get_console_tool_result,
    get_console_subagent_events,
    get_console_swarm_lineage_audit,
    get_console_run_candidates,
    get_console_run_graph,
)
router.include_router(_consoleRunsRouter)
# 运行/图谱投影辅助已迁出（批次 5）；再导出保持 console_api._graph* 与
# _parkDetailsForRow 的历史访问及 monkeypatch 路径不破。
from neurova.api.endpoints.console_run_views import (  # noqa: F401
    _graphApprovalRecords,
    _graphMemberProfiles,
    _graphTaskUnits,
    _parkDetailsForRow,
)










@router.get("/chat/history")
async def get_chat_history(
    session_id: str,
    request: Request,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """获取聊天历史（实现已迁 console_reads）。"""
    return await getHistory(session_id, request, current_user)


@router.get("/chat/sessions/{session_id}/timeline")
async def get_console_session_timeline(
    session_id: str,
    request: Request,
    limit: int = Query(default=0, ge=0, le=5000),
    offset: int = Query(default=0, ge=0),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """会话时间线（实现已迁 console_reads）。

    SSE 事件的 append-only JSONL 只读重放面：断线重连/审计回放按行取回，
    limit>0 取最近 N 条。归属校验与 history 端点同规。
    offset：跳过前 N 条（移动端按已缓存条数增量拉取；total 恒为全量条数）。
    """
    return await getTimeline(session_id, request, limit, offset, current_user)


@router.post("/chat/new")
async def post_console_chat_new(
    request: Request,
    current_user: Dict[str, Any] = Depends(get_current_user),):
    """创建新会话（实现已迁 console_session_ops）。"""
    return await createSession(request, current_user)
@router.get("/chat/sessions")
async def get_chat_sessions(
    request: Request,
    agent_id: str = Query(default=""),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """列出所有会话（按 agent_id 过滤；实现已迁 console_reads）。"""
    return await listSessions(agent_id, request, current_user)


class ReorderSessionsRequest(BaseModel):
    agent_id: str = ""
    ordered_ids: typing.List[str]


@router.post("/chat/sessions/reorder")
async def reorder_chat_sessions(
    body: ReorderSessionsRequest,
    request: Request,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """按用户拖拽顺序持久化会话排序（实现已迁 console_session_ops）。"""
    return await reorderSessions(body, request, current_user)
@router.delete("/chat/sessions/{session_id}")
async def delete_chat_session(session_id: str, request: Request,
    current_user: Dict[str, Any] = Depends(get_current_user),):
    """删除指定会话（实现已迁 console_session_ops）。"""
    return await deleteSession(session_id, request, current_user)
@router.post("/chat/sessions/{session_id}/auto-title")
async def auto_title_chat_session(session_id: str, request: Request,
    current_user: Dict[str, Any] = Depends(get_current_user),):
    """会话语义标题自动填充（实现已迁 console_session_ops）。

    LLM 概括首轮对话，失败回退首条用户消息截断；失败不返回 500。
    """
    return await autoTitleSession(session_id, request, current_user)
# ── 会话存档（删除 → 存档：历史列表隐藏，可随时恢复） ──────────────────
# 归属判据/摘要投影/定位/历史同步的实现已迁入 console_session_views.py，
# 顶部再导出（Phase 3 拆分；路由与 patch 缝不变）。


@router.get("/chat/sessions/archived")
async def get_archived_chat_sessions(
    request: Request,
    agent_id: str = Query(default=""),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """列出存档会话（实现已迁 console_reads）。"""
    return await listArchived(agent_id, request, current_user)


class PinSessionRequest(BaseModel):
    pinned: bool


@router.post("/chat/sessions/{session_id}/pin")
async def pin_chat_session(
    session_id: str,
    body: PinSessionRequest,
    request: Request,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """置顶/取消置顶会话（补课 2.3；实现已迁 console_session_ops）。"""
    return await pinSession(session_id, body, request, current_user)
@router.post("/chat/sessions/{session_id}/archive")
async def archive_chat_session(session_id: str, request: Request,
    current_user: Dict[str, Any] = Depends(get_current_user),):
    """存档会话（历史列表隐藏，数据保留，可恢复；实现已迁 console_session_ops）。"""
    return await archiveSession(session_id, request, current_user)
@router.post("/chat/sessions/{session_id}/unarchive")
async def unarchive_chat_session(session_id: str, request: Request,
    current_user: Dict[str, Any] = Depends(get_current_user),):
    """恢复存档会话为正常会话（实现已迁 console_session_ops）。"""
    return await unarchiveSession(session_id, request, current_user)
class RenameSessionRequest(BaseModel):
    title: str


@router.put("/chat/sessions/{session_id}")
async def rename_chat_session(session_id: str, body: RenameSessionRequest, request: Request,
    current_user: Dict[str, Any] = Depends(get_current_user),):
    """重命名指定会话（实现已迁 console_session_ops）。"""
    return await renameSession(session_id, body, request, current_user)


# ── Round operations（chat 页：编辑最后一条用户消息 / 删除一轮 / 点赞点踩） ──
# 会话定位与历史同步实现已迁入 console_session_views.py（顶部再导出）。


@router.delete("/chat/rounds")
async def delete_chat_round(session_id: str, timestamp: str, request: Request,
    current_user: Dict[str, Any] = Depends(get_current_user),):
    """删除一轮对话（user 消息 + 相邻 assistant 回复），实现已迁 console_round_ops。

    同时清除该轮对应的记忆并同步存活 agent 的内存会话历史，
    否则 agent 仍会"记得"已删除的轮次。前端"编辑最后一条用户消息"
    也复用本端点（删旧轮 → 走原发送链路重发 → 管线写入新轮记录与记忆）。
    """
    return await deleteRound(session_id, timestamp, request, current_user)


class FeedbackRequest(BaseModel):
    session_id: str
    timestamp: str
    # None 表示取消已有反馈（清除点赞/点踩）
    feedback: typing.Optional[typing.Literal["like", "dislike"]] = None
    # P2 标注闭环：点赞 + 人工修正答案 → 固化为"精准回复"命中表
    corrected_answer: typing.Optional[str] = None


@router.post("/chat/feedback")
async def post_chat_feedback(
    body: FeedbackRequest,
    request: Request,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """点赞/点踩 agent 回复（实现已迁 console_feedback.submitChatFeedback）。

    持久化到该轮 assistant 消息 metadata（随 session 留存，供质量分析），
    并作用于该轮记忆温度形成质量闭环：like 强化（+10，更易召回）、
    dislike 抑制（-15，加速遗忘）。feedback=None 表示取消已有反馈。
    timestamp 为所在轮次的定位键（与删除轮次同一套双路定位规则）。
    """
    return await submitChatFeedback(body, request, current_user)


class ForkSessionRequest(BaseModel):
    # 截取定位键：复制该时间戳（含）之前的全部历史到新会话；缺省=整个会话
    until_timestamp: typing.Optional[str] = None
    title: typing.Optional[str] = None


@router.post("/chat/sessions/{session_id}/fork")
async def fork_chat_session(
    session_id: str,
    body: ForkSessionRequest,
    request: Request,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """会话分叉：按 until_timestamp 截取历史复制为新会话（实现已迁 console_round_ops）。

    双路定位（timestamp / metadata.client_timestamp）与删除轮次同一套规则；
    分叉出的新会话独立演进，原会话不动。agent 内存历史不注入（由新会话
    首轮对话按正常链路加载 session 历史）。
    """
    return await forkSession(session_id, body, request, current_user)


class CheckpointRequest(BaseModel):
    session_id: str
    timestamp: str
    # True=设钩子；False=移除
    active: bool


@router.post("/chat/checkpoint")
async def set_chat_checkpoint(
    body: CheckpointRequest,
    request: Request,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """消息钩子/检查点：写消息 metadata.checkpoint（实现已迁 console_round_ops）。

    前端在消息操作条设/撤钩子；加载历史时读取 metadata 渲染锚点标记。
    复用 feedback 的双路定位契约。
    """
    return await setCheckpoint(body, request, current_user)


@router.get("/chat/feedback/stats")
async def get_feedback_stats(
    request: Request,
    current_user: Dict[str, Any] = Depends(get_current_user),
    agent_id: str = Query(default=""),
    limit: int = Query(default=50, ge=1, le=200),
):
    """点赞/点踩统计（按 agent 聚合，供回复质量分析看板；实现已迁 console_reads）。"""
    return await getFeedbackStats(request, current_user, agent_id, limit)


# ── File endpoints ─────────────────────────────────────


from .console_files import (  # noqa: E402
    router as _files_router,
    post_console_upload, list_console_uploads, get_console_upload, delete_console_upload,
)

router.include_router(_files_router)


# ── Debug endpoints ────────────────────────────────────


from .console_system import (  # noqa: E402
    router as _debug_router, bind_command_endpoint as _bind_command_endpoint,
    get_backend_debug_logs, get_system_status,
)

post_debug_run_command = _bind_command_endpoint(CommandRequest)
router.include_router(_debug_router)


@router.websocket("/ws/{client_id}")
async def websocket_console(websocket: WebSocket, client_id: str, token: str = Query(default="")):
    """WebSocket 连接，支持推送消息和双向通信。

    根因修复 2026-09-07：原实现直接 accept 无鉴权，未认证者可驱动 agent.chat。
    现要求 query ?token=<JWT>（或 Authorization: Bearer 头），校验失败关闭 4401。

    BUG AUDIT S-17 残余:
    - 连接键由服务端派生 f"{user}:{uuid4().hex[:8]}" —— 路径参数仅保留路由
      形状（前端兼容），不作为身份；否则客户端可指定他人 client_id 冒用条目。
    - try/finally 收口清理 —— 原仅 except WebSocketDisconnect，其他异常
      （如 receive_json 解析失败）时条目永久滞留 _manager。
    """
    from neurova.api.auth import verify_access_token

    payload = verify_access_token(token) if token else None
    if not payload:
        await websocket.close(code=4401)
        return
    # 同一条请求边界口径（§6-153 扫出的第二个命中点）：这条面也跑回合，身份却只停在
    # `conn_id` 的字符串里——不建立请求级属主，usage 就记 `"anonymous"`、按日配额不判、
    # `agent.chat` 之后落盘的会话也是空属主（对全员可见）。取数走 `_user_identity`
    # 那份单点，不在这里另推一遍 `sub` 的口径。
    from neurova.api.auth import _user_identity

    wsIdentity = _user_identity(payload)
    user_id = str(wsIdentity.get("user_id") or "")
    wsRole = str(wsIdentity.get("role") or "user")
    _establishRequestOwner(user_id)
    conn_id = f"{payload.get('sub', 'unknown')}:{uuid.uuid4().hex[:8]}"
    await _manager.connect(websocket, conn_id)
    try:
        while True:
            data = await websocket.receive_json()
            msg_type = data.get("type", "message")

            if msg_type == "ping":
                await websocket.send_json({"type": "pong", "timestamp": time.time()})
            elif msg_type == "chat":
                message = data.get("message", "")
                ws_session_id = data.get("session_id") or str(uuid.uuid4())
                try:
                    agent = get_agent_instance()
                    # P1-1：WS 腿固定吃"当前默认 agent"，而默认位可被 /agent/{id}/switch
                    # 改到他人私有 agent（P1-2 越权链）。无主/他人 agent 对非 admin 一律
                    # 拒——判据与 HTTP 聊天面同源，不再把无主默认 agent 供任意用户对话。
                    if agent is not None and not _agentAccessible(defaultAgentId(), user_id, wsRole):
                        await websocket.send_json(
                            {"type": "error", "message": "无权使用该智能体（仅属主或管理员）"}
                        )
                        continue
                    # Bug V2-4 修复:不强制传 metadata={"history": []}。
                    # 原代码强制空历史,LLM 缺对话上下文,工具参数指代不清。
                    # 现在不传 metadata,让 agent.chat() 自行从 session 恢复历史。
                    reply = await agent.chat(
                        message,
                        session_id=ws_session_id,
                    ) if agent else f"Echo: {message}"
                except Exception as e:
                    # 批 F2：agent 故障必须以 error 帧出去——吞成 Echo 与
                    # HTTP 面 2026-09-07 根治的是同一个病（WS 腿漏网）
                    await websocket.send_json(
                        {"type": "error", "message": f"chat failed: {e}"}
                    )
                    continue
                await websocket.send_json({"type": "chat_reply", "content": reply})
            else:
                await websocket.send_json({"type": "ack", "data": data})
    except WebSocketDisconnect:
        pass
    finally:
        _manager.disconnect(conn_id)


# ── Push message endpoints ─────────────────────────────


@router.get("/push/messages")
async def get_push_messages(
    request: Request,
    since: float = 0,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """获取推送消息（轮询方式）"""
    user_id = _get_user_id(request, current_user)
    messages = _manager.get_messages(user_id, since)
    return {"code": 0, "message": "success", "data": {"messages": messages, "total": len(messages)}}


@router.post("/push/message")
async def post_push_message(
    body: dict,
    request: Request,
    current_user: Dict[str, Any] = Depends(require_admin()),
):
    """发送推送消息（广播给所有WebSocket连接）。

    BUG AUDIT S-18: 原仅要求登录, 任意用户可向全体连接广播（消息注入）;
    参照本文件 /debug/* 端点收口为仅管理员。
    """
    message = {
        "type": "push",
        "content": body.get("content", ""),
        "sender": _get_user_id(request, current_user),
        "timestamp": time.time(),
    }
    await _manager.broadcast(message)
    _manager.store_message(_get_user_id(request, current_user), message)
    return {"code": 0, "message": "Push sent"}


@router.get("/tasks")
async def list_console_running_tasks(
    request: Request,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """运行中任务快照（实现已迁 console_reads；含持久台账四档计数）。"""
    return await listRunningTasks(request, current_user)
