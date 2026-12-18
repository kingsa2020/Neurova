# -*- coding: utf-8 -*-
"""console 聊天控制面（批次 5 Phase 9：review/steer/stop/resume 从 console.py 迁出）。

四件聊天控制路由体：

- 评审子会话（受限文本进出，强制 JSON findings）；
- turn 中插话（steer 邮箱）；
- 停止运行中对话（任务跟踪器 + 台账取消意图）；
- 人工续跑 parked 回合（按载荷 entry 回到原入口）。

路由签名与请求模型仍在 `console.py`，本模块只承载实现；门面再导出保持
直接调用与 patch 缝不破。门面级 helper/常量经 `console` 模块惰性读取。
"""

from __future__ import annotations

import asyncio
import json
import threading
import time

from fastapi import HTTPException

from neurova.core.logger import get_logger

logger = get_logger(__name__)

# ── 未落盘新会话的属主暂存（请求边界写入，补台账/任务登记前的窗口） ──
# 新会话首轮流式期间 session 文件尚未落盘；run 台账 intake 与任务登记都发生在
# 请求边界之后的异步段，客户端拿到首个 SSE 帧立刻点停止/插话时可能尚无行可查。
# 这里在聊天入口同步记下首个属主（首个属主优先，防后来者用已知 session_id 抢占），
# 带 TTL 与容量上限；落盘后 `find_session` 命中即不再走本表。
_PENDING_SESSION_OWNERS: dict[str, tuple[str, float]] = {}
_PENDING_OWNERS_LOCK = threading.RLock()
_PENDING_OWNER_TTL_SECONDS = 6 * 3600
_PENDING_OWNERS_MAX = 4096


def rememberPendingSessionOwner(session_id: str, user_id: str) -> None:
    """在请求边界记下未落盘会话的首个属主（同属主刷新时间戳，异属主不覆盖）。"""
    sid = str(session_id or "").strip()
    uid = str(user_id or "").strip()
    if not sid or not uid:
        return
    now = time.time()
    with _PENDING_OWNERS_LOCK:
        current = _PENDING_SESSION_OWNERS.get(sid)
        if current is not None and now - current[1] <= _PENDING_OWNER_TTL_SECONDS:
            if current[0] == uid:
                _PENDING_SESSION_OWNERS[sid] = (uid, now)
            return
        _PENDING_SESSION_OWNERS[sid] = (uid, now)
        if len(_PENDING_SESSION_OWNERS) > _PENDING_OWNERS_MAX:
            for key, (_, ts) in list(_PENDING_SESSION_OWNERS.items()):
                if now - ts > _PENDING_OWNER_TTL_SECONDS:
                    _PENDING_SESSION_OWNERS.pop(key, None)
            while len(_PENDING_SESSION_OWNERS) > _PENDING_OWNERS_MAX:
                oldest = min(_PENDING_SESSION_OWNERS.items(), key=lambda kv: kv[1][1])[0]
                _PENDING_SESSION_OWNERS.pop(oldest, None)


def pendingSessionOwner(session_id: str) -> str | None:
    """读取未落盘会话属主（过期即摘除并返回 None）。"""
    sid = str(session_id or "").strip()
    if not sid:
        return None
    now = time.time()
    with _PENDING_OWNERS_LOCK:
        item = _PENDING_SESSION_OWNERS.get(sid)
        if item is None:
            return None
        if now - item[1] > _PENDING_OWNER_TTL_SECONDS:
            _PENDING_SESSION_OWNERS.pop(sid, None)
            return None
        return item[0]


def resetPendingSessionOwners() -> None:
    """清空未落盘会话属主暂存（测试隔离）。"""
    with _PENDING_OWNERS_LOCK:
        _PENDING_SESSION_OWNERS.clear()


async def reviewChat(body, current_user):
    from neurova.api.endpoints import console as consoleModule

    """代码评审受限子会话。

    禁工具/禁网（纯文本进出）、独立 rubric、强制 JSON findings
    （P0-P3 优先级 + code_location），解析失败如实返回 raw。
    """
    content = (body.content or "").strip()
    if not content:
        raise HTTPException(status_code=400, detail="content 不能为空（提供待评审的 diff 或文本）")
    # P1-1：评审驱动的是该 agent 的 LLM，实例在而身份不可访问先 403（503 语义保持）
    consoleModule._gate_agent_instance(body.agent_id or "", current_user, action="评审")
    agent = consoleModule.get_agent_instance(body.agent_id or "")
    if agent is None or getattr(agent, "llm_client", None) is None:
        raise HTTPException(status_code=503, detail="Agent 未就绪")
    from neurova.agent.review import run_review

    llm = agent.llm_client
    result = await run_review(lambda messages: llm.chat(messages), content, focus=body.focus)
    return {"code": 0, "message": "success", "data": result}


def _resolveUnpersistedSessionOwner(session_id: str):
    """未落盘会话的属主解析（新会话首轮尚未写 session 文件）。

    返回 None＝无任何归属证据（既无 run 台账行，也无带属主的活跃任务登记）；
    返回 ""＝有台账行但属主列全空（交 `_check_session_ownership` 按空属主归主管理员
    口径处理）；其余返回非空属主 user_id。

    取数顺序：请求边界属主暂存（首轮流式开局帧就可能被停止/插话，台账尚未 intake）
    → run 台账（agent_runs）最早一条非空 user_id（首轮发起者即会话属主）
    → task_tracker 活跃任务登记的 user_id（台账关闭/未建行时的进程内真值）。
    """
    owner = pendingSessionOwner(session_id)
    if owner is not None:
        return owner
    try:
        from neurova.core import agent_run_store as _ars

        if _ars.run_gate_enabled():
            rows = _ars.get_agent_run_store().list_runs(session_id, limit=50)
            if rows:
                for row in reversed(rows):
                    owner = str(row.get("user_id") or "").strip()
                    if owner:
                        return owner
                return ""
    except Exception:  # noqa: BLE001 — 台账不可用回退进程内任务登记
        logger.debug("读取未落盘会话台账属主失败（忽略）: session=%s", session_id, exc_info=True)
    try:
        from neurova.core.task_tracker import get_task_tracker

        owner = get_task_tracker().session_owner(session_id)
        return owner or None
    except Exception:  # noqa: BLE001
        logger.debug("读取未落盘会话任务属主失败（忽略）: session=%s", session_id, exc_info=True)
        return None


async def steerChat(body, request, current_user):
    from neurova.api.endpoints import console as consoleModule

    """turn 进行中插话。

    消息进会话级 steer 邮箱，agent loop 在工具轮间隙排空并并入下一轮
    采样（不取消、不重启 turn）。TTL 300s 无消费自动丢弃。
    """
    session_id = str(body.get("session_id", "") or "")
    message = str(body.get("message", "") or "")
    if not session_id or not message.strip():
        raise HTTPException(status_code=400, detail="session_id 与 message 不能为空")
    uid = consoleModule._get_user_id(request, current_user)
    repo = consoleModule.get_session_repository()
    target = repo.find_session(session_id)
    if target is not None:
        consoleModule._check_session_ownership(target, uid)
    else:
        # 新会话首轮未落盘：归属判据取 run 台账 / 活跃任务登记属主；无任何证据时
        # fail-closed（否则任意登录用户可对任意 session_id 堆积插话队列甚至投毒）。
        owner = _resolveUnpersistedSessionOwner(session_id)
        if owner is None:
            raise HTTPException(status_code=404, detail="Session not found")
        consoleModule._check_session_ownership({"user_id": owner}, uid)
    from neurova.core.steer_queue import get_steer_queue

    queue = get_steer_queue()
    queued = queue.push(session_id, message)
    return {
        "code": 0,
        "message": "success",
        "data": {"queued": queued, "pending": queue.pending(session_id)},
    }


async def stopChat(session_id, request, current_user):
    from neurova.api.endpoints import console as consoleModule

    """停止运行中的对话

    P0-2 真取消：cancel per-session 注册的 chat asyncio task，取消沿
    await 点传播中断 LLM/工具执行；SSE 流以 stopped+done 收尾。
    审计 2026-09-11 P0-3：补鉴权 + 会话归属校验（原实现匿名可停任意会话）。
    复核修正：归属校验只拒绝"已落盘且属他人"的会话（403）——新会话
    首轮流式期间 session 文件尚未落盘（add_message 轮末才写），此时
    find_session 返回 None，若照搬 history 的 404 语义会把停止按钮
    打断在最需要取消的场景上；故未落盘会话从 run 台账 / 活跃任务登记
    解析属主后按同一 `_check_session_ownership` 单源校验（F-51 残余修复：
    原实现在 find_session 为 None 时整段跳过归属校验，属 fail-open）。
    无任何归属证据时保留旧语义（取消按 session_id 匹配的运行任务，
    无可取消则 stopped=False）。
    """
    uid = consoleModule._get_user_id(request, current_user)
    repo = consoleModule.get_session_repository()
    target = repo.find_session(session_id)
    if target is not None:
        consoleModule._check_session_ownership(target, uid)
    else:
        owner = _resolveUnpersistedSessionOwner(session_id)
        if owner is not None:
            consoleModule._check_session_ownership({"user_id": owner}, uid)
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


async def resumeChat(run_id, request, current_user):
    from neurova.api.endpoints import console as consoleModule

    """人工续跑一条 parked 回合（拍板权限＝该回合属主 + 管理员）。

    这里**不另起第二条流式实现**：把行翻回 queued 后委托对应入口的处理协程，并带上
    `resume_run_id` 复用原行。台账与闸口的执行体只有一份（`core/agent_run_ledger`），
    续跑按载荷里的 `entry` 回到它原来那条入口——见下方分支。
    """
    from neurova.core import agent_run_store as _ars

    user_id = consoleModule._get_user_id(request, current_user)
    row = await consoleModule._requireRunRow(run_id)
    if not consoleModule._isAdminIdentity(current_user):
        # 身份先判、状态后判：反过来会让陌生账号先拿到 409（等于确认这条 run 存在
        # 且已结束），归属面就漏了一格
        consoleModule._check_session_ownership({"user_id": row.get("user_id") or ""}, user_id)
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
    entry = str(payload.get("entry") or consoleModule.ENTRY_CONSOLE)
    if entry in (consoleModule.ENTRY_V1CHAT, consoleModule.ENTRY_V1CHAT_STREAM):
        from neurova.api.endpoints import chat as chat_mod

        if entry == consoleModule.ENTRY_V1CHAT:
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

    return await consoleModule.post_console_chat(
        body=consoleModule._turnRequestFromPayload(payload),
        request=request,
        current_user=current_user,
        resume_run_id=run_id,
    )
