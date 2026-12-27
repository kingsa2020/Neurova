# -*- coding: utf-8 -*-
"""console 流式聊天实现（批次 5 Phase 8：`post_console_chat` 路由体迁出）。

迁出 SSE 聊天主链：续跑身份、属主门、重放尾、附件归属、台账/让位闸、
管线事件泵（delta/thinking/tool/usage）、turn task 登记与收尾。
路由与装饰器仍在 `console.py`（薄包装），门面再导出保持直接调用与测试
patch 缝不破；所有门面级状态（`_replay_buffers`/`_TURN_TASKS`/`_EMIT_DONE`
及派生 helper）经 `console` 模块惰性读取。
"""

from __future__ import annotations

import asyncio
import json
import time
import typing
from typing import Any, Dict

from fastapi import HTTPException
from fastapi.responses import StreamingResponse

from neurova.agent.turn_coordinator import resolveTurnModelName
from neurova.core.logger import get_logger

logger = get_logger(__name__)


def _buildChatMetadata(body, current_user, user_id: str, *, eventEmitter=None) -> Dict[str, Any]:
    """流式/非流式共用的回合 metadata 构造单源（F-21）。

    含 user_id/tenant_id/build_session_id/thinking_* 与 file_ids→attachments、
    client_timestamp；仅流式分支附带 event_emitter 与实时事件开关。
    """
    from neurova.api.endpoints import console as consoleModule

    metadata: Dict[str, Any] = {
        "user_id": user_id,
        "build_session_id": getattr(body, "build_session_id", None),
        "tenant_id": str((current_user or {}).get("tenant_id") or "default"),
        "thinking_effort": (getattr(body, "thinking_effort", "") or "").lower(),
        "thinking_enabled": getattr(body, "thinking_enabled", None),
        "thinking_budget": getattr(body, "thinking_budget", None),
    }
    permissionMode = getattr(body, "permission_mode", None)
    if permissionMode:
        metadata["permission_mode"] = str(permissionMode).strip().lower()
    if eventEmitter is not None:
        metadata["event_emitter"] = eventEmitter
        # 开启工具事件实时转发（默认关闭以保持蜂群子 Agent 纯文本流契约）
        metadata["emit_tool_events"] = True
        # 429 重试/切换倒计时事件转发（retry_status → SSE retry）
        metadata["emit_status_events"] = True
        # Web 观察面：流式回合同步广播会话事件（本页 SSE 由前端抑制，不双重渲染）
        metadata["emit_session_sync"] = True
    # R-3 修复: 附件元数据注入（file_ids → attachments，供 pipeline 附件注入）
    attachments = consoleModule.attach_files(getattr(body, "file_ids", None), user_id)
    logger.info("[附件注入] file_ids=%s user_id=%s → attachments=%d",
                getattr(body, "file_ids", None), user_id, len(attachments))
    if attachments:
        metadata["attachments"] = attachments
    if getattr(body, "client_timestamp", None):
        metadata["client_timestamp"] = body.client_timestamp
    return metadata


async def runConsoleChat(
    body,
    request,
    current_user,
    resume_run_id: str = "",
):
    from neurova.api.endpoints import console as consoleModule

    """流式聊天接口（SSE）

    `resume_run_id` 只由 `/chat/resume` 端点在服务端填入（不是请求体字段，客户端
    无从伪造）：它让续跑复用台账里的原行，并以**原回合属主**的身份执行。
    """
    consoleModule._validatedPermissionMode(getattr(body, "permission_mode", None))
    # R-3: 附件归属用 JWT 用户身份（与 /files/upload 一致）。
    # consoleModule._get_user_id(request, current_user) 读 request.state.user_id——中间件从未注入，
    # 恒为 "anonymous"，导致 consoleModule.attach_files 找不到属主文件。
    user_id = str(current_user.get("user_id", "")) if isinstance(current_user, dict) else consoleModule._get_user_id(request, current_user)
    # 请求级属主（§6-153 扫出的命中点；§6-436 修掉「写在生成器里」那半拉）：
    # 批 9 把管线里那段"每轮按 metadata['user_id'] 补写通道"的双写删掉时，只在
    # `api/endpoints/chat.py` 补了边界写点，**这条 console 面漏了**——于是网页回合里
    # `get_request_user_id()` 为空：usage 入账落到 `"anonymous"`
    # （`multi_model_client:876/1156`）、按日 LLM 配额整条不判（`:1426` 无身份即放行）、
    # 客户端自带全新 session_id 时会话落空属主（`session_manager:1650` 空属主＝对全员可见）。
    #
    # 写点必须在**端点的同步段**、`StreamingResponse(...)` 之前：此前那一次写落在
    # `event_stream` 生成器体内，而生成器体不在端点上下文的拷贝里——它由 starlette 的
    # `iterate_in_threadpool` 在**工作线程池的另一次上下文拷贝**里推进，于是这一写既到不了
    # 生成器自己的后续几行（`metadata` 就在它后面拼的），也不保证到得了回合任务。
    # 那条链上唯一的确定性来自"建任务时复制当前上下文"，所以只有在端点里写下的这一次
    # 才是可证的。`/v1/chat/stream` 的写点长在 `event_generator` 里，症状同源，另批收口。
    from neurova.core.identity_context import set_request_user_id

    set_request_user_id(user_id)
    repo = consoleModule.get_session_repository()
    agent_id = getattr(body, "agent_id", "") or ""

    if resume_run_id:
        runRow = await consoleModule._requireRunRow(resume_run_id)
        # 续跑执行身份＝原回合属主（推导单源在 `core/agent_run_ledger`，四入口共用）
        user_id, agent_id = consoleModule.resumeTurnIdentity(runRow, user_id, agent_id)

    # P1-1：console 聊天面此前绕过 agent 属主执行门——同一 agent 走 /v1/chat 403、
    # 走 console 200。判据与 /v1/chat 同源（agent_access 单源），且必须落在会话
    # 创建等一切副作用之前：拒绝不留下半拉会话。
    consoleModule._gate_agent_instance(agent_id, current_user, action="对话")
    consoleModule._establishRequestOwner(user_id)
    from neurova.core.build_context import setCurrentBuildSessionId

    setCurrentBuildSessionId(getattr(body, "build_session_id", None))

    from neurova.core.agent_workspaces import agent_exists

    if agent_id and not agent_exists(agent_id):
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' 不存在")

    # 会话 ID：客户端传入或新建
    if body.session_id:
        session_id = body.session_id
    else:
        session_id = repo.create_session(agent_id=agent_id, user_id=user_id, title="新对话")

    # F-51 残余：未落盘新会话的属主在请求边界同步入暂存——首个 SSE 帧发出时
    # 台账/任务登记可能尚未落地，`/chat/stop|steer` 据此收口而非 fail-open。
    from neurova.api.endpoints.console_chat_controls import rememberPendingSessionOwner

    rememberPendingSessionOwner(session_id, user_id)

    await consoleModule._gc_replay_buffers()

    # 断线重连分支（补课 8）：带 replay_from 的请求不启动新 run——
    # 快进重放该 session 缓冲中 seq > replay_from 的事件，至 done 为止。
    # 无缓冲（服务重启/超时/全新会话）→ 落回正常新请求（客户端视为失败重发）。
    if body.replay_from is not None:
        replayFrom = int(body.replay_from)
        tailEntries = consoleModule._get_replay_tail_entries(session_id, replayFrom)
        if tailEntries or consoleModule._replay_buffers.get(session_id):

            async def replay_stream():
                lastSeq = replayFrom
                # 已缓冲段立即快进（以实际 seq 推进阈值，避免缓冲裁剪后重复重放）
                for seq, event in tailEntries:
                    lastSeq = max(lastSeq, int(seq))
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                # run 未结束则持续跟踪缓冲尾部
                while True:
                    buf = consoleModule._replay_buffers.get(session_id)
                    if not buf:
                        break
                    events = buf["events"]
                    fresh = [(s, e) for s, e in events if s > lastSeq]
                    if fresh:
                        for seq, event in fresh:
                            lastSeq = max(lastSeq, int(seq))
                            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                    if buf.get("done"):
                        break
                    await asyncio.sleep(0.05)

            return StreamingResponse(replay_stream(), media_type="text/event-stream")
        # 无缓冲：继续走正常新请求（客户端重试语义由前端决定）

    # S1 修复 (Critical #1 双写冲突): console 不再调 repo.save_message.
    # 持久化完全委托给 ChatPipeline._step_save_session → _save_to_session →
    # sm.add_message (成对原子写入 user+assistant).
    # 原代码 console + pipeline 各自独立写 session 文件,单次对话后
    # messages 数组含 4 条 [user, user, assistant, assistant].
    # Bug B-2 修复:不强制传空历史给 agent,让 agent.chat() 自己从 session 恢复历史.

    # Try to get agent for real response
    # 审计 §3.1-17：agent 未装配时原先回 200 + "Echo: <消息>"（流式腿）/
    # 200 + 空 reply（非流式腿）——假成功让前端把没发生过的回合当成功展示。
    # 现显式 503 点名服务不可用，交由客户端按失败处理。
    reply = ""
    reasoning = None
    tool_messages = []
    try:
        agent = consoleModule.get_agent_instance(agent_id=body.agent_id or "")
    except Exception as e:
        logger.warning("Console chat error: %s", e, exc_info=True)
        raise HTTPException(status_code=503, detail=f"Agent 实例装配查询失败：{e}")
    if not agent:
        raise HTTPException(
            status_code=503,
            detail=f"Agent '{agent_id or 'default'}' 未装配，对话服务暂不可用",
        )

    # S1: assistant_metadata 仅用于 SSE event_stream (reasoning/tool_messages 展示),
    # 不再传给 repo.save_message (持久化由 pipeline 负责).

    if body.stream:

        # ── 请求边界：回合在这里就被创建，下面的生成器只是它的订阅者（第 0b 步）──
        queue: asyncio.Queue = asyncio.Queue()

        # 记账侧的共享状态（原先长在生成器的投递段里，随投递一起搬上来：
        # 去重集与 item 映射器都描述"这一轮产生过什么"，不是"谁在收"）
        seen_calls: set = set()
        seen_results: set = set()
        item_mapper = consoleModule.ItemEventMapper(
            thread_id=session_id, turn_id=f"turn-{int(time.time() * 1000)}"
        )

        def _item_events_of(events):
            try:
                return item_mapper.on_legacy_events(events)
            except Exception:  # noqa: BLE001 - item 增强失败不影响旧事件流
                return []

        _delta_buffer: Dict[str, Dict[str, typing.Any]] = {}
        _delta_flush_handle = None
        _last_flush_at = [time.monotonic()]
        _turn_started_at = [time.monotonic()]
        _timeline_append = getattr(consoleModule.get_session_repository(), "append_timeline_event", None)

        def _record(events: typing.List[Dict[str, Any]]) -> None:
            if not events:
                return
            for ev in events:
                try:
                    _timeline_append(agent_id, session_id, ev)
                except Exception:  # noqa: BLE001 - 时间线是增强，不翻案本轮
                    logger.debug("时间线追加失败（不影响本轮）", exc_info=True)
            consoleModule._buffer_replay_events(session_id, events)

        def _markBufferDone() -> None:
            """重放缓冲的收尾标志——由"这一轮结束了"来置，不由"投递者收到"来置。"""
            buf = consoleModule._replay_buffers.get(session_id)
            if buf:
                buf["done"] = True

        def _cancelDeltaFlush() -> None:
            nonlocal _delta_flush_handle
            if _delta_flush_handle is not None:
                _delta_flush_handle.cancel()
                _delta_flush_handle = None

        def _flush_deltas() -> typing.List[Dict[str, Any]]:
            _cancelDeltaFlush()
            merged: typing.List[Dict[str, Any]] = []
            for etype, buf in _delta_buffer.items():
                if buf.get("content"):
                    merged.append({"type": etype, "content": buf["content"]})
            _delta_buffer.clear()
            if merged:
                _last_flush_at[0] = time.monotonic()
                _record(merged + _item_events_of(merged))
            return merged

        _DELTA_FLUSH_INTERVAL = 0.06  # 60ms 最小合并间隔（与历史形态同尺）
        _THINK_FLUSH_INTERVAL = 5.0  # 思考模型可在单个 content 调用里吐完
                                      # 整轮，非 delta 事件不触发冲刷 ⇒ 空闲也得刷
        _MIN_CHUNK_EVENTS = 40       # 长列表逐 token 出 delta ⇒ 按条数兜底冲刷

        def _scheduleDeltaFlush() -> None:
            nonlocal _delta_flush_handle
            if _delta_flush_handle is not None:
                return

            def flushLater() -> None:
                nonlocal _delta_flush_handle
                _delta_flush_handle = None
                pending = _flush_deltas()
                if pending:
                    queue.put_nowait(("events", pending))

            _delta_flush_handle = asyncio.get_running_loop().call_later(
                _DELTA_FLUSH_INTERVAL, flushLater
            )

        def _note(kind, data) -> typing.List[Dict[str, Any]]:
            """管线的一次发射 → 记账后的事件列表（供投递复用）。"""
            now = time.monotonic()
            if kind in ("content", "reasoning"):
                etype = "chunk" if kind == "content" else "reasoning"
                buf = _delta_buffer.setdefault(etype, {"type": etype, "content": ""})
                buf["content"] += str(data or "")
                if (now - _last_flush_at[0] >= _DELTA_FLUSH_INTERVAL
                        or len(buf["content"]) >= _MIN_CHUNK_EVENTS
                        or now - _turn_started_at[0] >= _THINK_FLUSH_INTERVAL):
                    return _flush_deltas()
                _scheduleDeltaFlush()
                return []
            pending = _flush_deltas()
            live = consoleModule._sse_events_from_emitter_item(
                (kind, data), seen_calls, seen_results, agent_id=agent_id, user_id=user_id
            )
            live_items = _item_events_of(live)
            # usage 是累加语义的记账事件，不得进重放缓冲（重放会把它再消费
            # 一遍＝用量双计，原实现在生成器里就地 yield 绕过缓冲）。改由投递
            # 队列的 "unrecorded" 项单独送达，缓冲与时间线都不沾它。
            replayable = [e for e in live + live_items if e.get("type") != "usage"]
            _record(replayable)
            return pending, live + live_items  # type: ignore[return-value]

        def _emitFlush(result: Dict[str, Any]) -> None:
            """收尾 flush 在**生产侧**算完即记账，再把同一份交给投递。

            原实现在生成器的 `finally` 里边算边 `yield`——客户端已经走了，
            于是收尾的工具事件、error/stopped/parked、`done` 与缓冲置位
            一起消失（实测：断连过的那轮 `buf["done"]` 永不为真，带
            `replay_from` 的重连就一直尾随一个不会来的结束标志）。
            """
            events: typing.List[Dict[str, Any]] = []
            for tm in result.get("tool_messages") or []:
                for event in consoleModule._build_tool_events(tm, agent_id=agent_id, user_id=user_id):
                    etype = event.get("type")
                    if etype == "tool_call":
                        # 核验轮修复①：键与流式侧共用 consoleModule._call_key 规范化
                        #（剔 taskName* + 紧凑序列化），否则 taskName 一出现必然两键不同
                        key = consoleModule._call_key(
                            str(event.get("name", "")),
                            json.dumps(tm.get("params", {}), ensure_ascii=False),
                        )
                        if key in seen_calls:
                            continue
                        seen_calls.add(key)
                    elif etype == "tool_result":
                        # key 基于完整原始 result 的 hash；event.result 是归一化+截断
                        # 后的展示形式，不可用作 key
                        key = str(event.get("name", "")) + ":" + consoleModule._result_key_hash(str(tm.get("result", "")))
                        if key in seen_results:
                            continue
                        seen_results.add(key)
                    events.append(event)

            # 2026-09-07 修复：LLM 失败必须作为 error 事件出去（原实现只写日志，
            # 用户看到空白气泡）。错误也要有权威落点——上面 `_record` 已把它写进
            # 时间线与缓冲，刷新后读得到"这一轮以错误收场"，不再挂着空等。
            errMsg = str(result.get("error") or "")
            if errMsg:
                err_event = {"type": "error", "message": errMsg}
                err_event.update(consoleModule._error_event_payload(errMsg))
                events.append(err_event)
                if consoleModule._should_emit_quota_event(errMsg):
                    events.append({
                        "type": "quota_limited",
                        "message": errMsg,
                        "model": str(getattr(body, "model", "") or ""),
                        "session_id": session_id,
                    })

            if result.get("stopped"):
                events.append({"type": "stopped", "session_id": session_id})

            if result.get("parked"):
                _parkDetails = result.get("park_details") or {}
                events.append({
                    "type": "parked",
                    "session_id": session_id,
                    "run_id": ledger.run_id or "",
                    "reason": str(result.get("park_reason", "")),
                    "attempts": int(result.get("park_attempts", 0) or 0),
                    "waited_seconds": float(result.get("park_waited_seconds", 0.0) or 0.0),
                    # 模型漂移的冲突双方：只给 reason 一个词，用户不知道钉住的是谁
                    "pinned_model": str(_parkDetails.get("pinned_model") or ""),
                    "requested_model": str(_parkDetails.get("requested_model") or ""),
                })

            events = _flush_deltas() + events
            done_event = {"type": "done", "session_id": session_id}
            item_events = _item_events_of(events + [done_event])
            _record(events + item_events + [done_event])
            for group in (events, item_events, [done_event]):
                if group:
                    queue.put_nowait(("events", group))
            _markBufferDone()

        def _emit(kind, data):
            # 管线在事件循环线程内同步回调；put_nowait 不阻塞主流程
            try:
                out = _note(kind, data)
                if isinstance(out, tuple):
                    pending, live = out
                    for group in (pending, live):
                        if group:
                            queue.put_nowait(("events", group))
                elif out:
                    queue.put_nowait(("events", out))
            except Exception as exc:  # noqa: BLE001 - 队列异常不拖垮聊天
                logger.debug("console 聊天事件入队失败（不拖垮聊天）: %s", exc)

# run 先落库（queued）再执行，同 session
# 单活 + FIFO 晋升；排队期先行 queued 事件（fail-open 见类注释）
        ledger = consoleModule.AgentRunLedger(
            session_id,
            user_id,
            agent_id,
            body.message or "",
            run_id=resume_run_id or None,
        )
        async def _produceTurn():
            """回合的生产者：排队、起回合、收尾记账——**不依赖有没有人在读**。

            第 0b 步之前 `create_task(run_chat())` 长在响应生成器体内：投递者取一帧就
            不再消费时，这一轮从未被创建（本仓实测踩过，见 §6-421 仍开①）。回合是否存在
            该由请求边界决定，响应只是它的订阅者。
            """
            events = await ledger.acquire()
            _record(events)
            if events:
                # 排队期事件照旧原样送达；这些事件此前是被生成器边收边 yield 的，
                # 现在统一走入队（投递与记账分家）。
                queue.put_nowait(("events", events))
            if ledger.rejected:
                # 台账拒收：queued/stopped/done 都由 acquire 那批事件带过，这里只补收尾
                # 标志与终止信号——不写 done 的话，带 replay_from 的重连会尾随一个永远
                # 不会来的结束信号。
                _markBufferDone()
                queue.put_nowait(consoleModule._EMIT_DONE)
                return
            turnTask = asyncio.create_task(run_chat())
            # P0-2：注册到 per-session asyncio 任务表，/chat/stop 据此真取消
            from neurova.core.task_tracker import get_task_tracker

            get_task_tracker().register_async_task(
                session_id, turnTask, kind="chat", user_id=user_id
            )
            # 台账终态单点收敛：完成回调（投递者早退也不丢终态）
            ledger.attach(turnTask)
            try:
                await turnTask
            except asyncio.CancelledError:
                logger.debug("console 回合任务被取消（终态与落点已由 run_chat 负责）")
            except Exception as exc:  # noqa: BLE001 - 终态与落点已由 run_chat 负责，这里只保引用
                logger.warning("console 回合任务收尾异常（终态已由 run_chat 负责）: %s", exc)

        # ── 生产侧记账（第 0 步）────────────────────────────────
        # 时间线、断线重放缓冲、done 收尾信号、回合租约——四件全都跟着
        # **这一轮**走，不再跟着**这条响应**走。上一批把断连从"掀掉回合"
        # 改成"只停投递"之后，这四件仍长在响应生成器里，于是实测出两条谎报：
        #   · `_timeline/e41ff42c.jsonl` 最后写入 08:21:13 ＝ 断连那一秒，
        #     编号停在 85（要的是 120），末帧是 item_delta 而非 done；
        #   · 断连 164s 后 `GET /console/tasks` 仍是 `chat@164s`（活着），
        #     run 却被周期扫描写成 `failed/process_died`（心跳随生成器一起停了）。
        # 投递与记账就此分家：`_record` 是唯一落地处，渲染只做渲染。
        # 请求级属主已在端点同步段由 `consoleModule._establishRequestOwner(user_id)` 写过一次——
        # 这里不再写第二遍：同一个值两处写就是两条并行口径。
        metadata = _buildChatMetadata(body, current_user, user_id, eventEmitter=_emit)

        # 让位闸/节律统计的模型归因：客户端显式选择优先，否则读 Agent 配置。
        # 只传 body.model 时，前端"用默认模型"的回合会全落进 unknown 桶。
        turnModel = resolveTurnModelName(agent, str(getattr(body, "model", "") or ""))

        async def _gateWaitNotice(*, attempt: int, waitSeconds: float, reason: str) -> None:
            """等待期的一次心跳 + 一次进度播报（闸在睡之前调它）。

            复用既有 `retry` 事件形态而不是新造一种：前端已按倒计时渲染它，
            再开一个"等待中"状态面就是第三份平行口径。`source` 用来区分
            429 退避与让位退避，不改既有字段含义。
            """
            await ledger.heartbeat(force=True)
            _emit(
                "retry",
                {
                    "phase": "yield_wait",
                    "source": "glance_yield",
                    "retry": attempt,
                    "max_retries": consoleModule.yieldWaitPolicy().maxAttempts,
                    "wait_seconds": round(float(waitSeconds), 2),
                    "reason": reason,
                    "model": turnModel,
                    "session_id": session_id,
                },
            )

        async def _runTurn():
            admission = None
            turnSucceeded = False
            try:
                # P2-8：回合入口的让位闸 + 挂起落库都在 `consoleModule.requestTurnAdmission`
                # 那一处实现（四入口共用）。放在本任务内而不是生成器里，是为了让
                # 等待期间消费循环照常心跳与播报（生成器一旦 await 住，整条流就哑了）。
                admission = await consoleModule.requestTurnAdmission(
                    ledger=ledger,
                    agentId=agent_id,
                    modelName=turnModel,
                    sessionId=session_id,
                    userInput=body.message or "",
                    payload=consoleModule._turnResumePayload(body, session_id, agent_id),
                    onWait=_gateWaitNotice,
                )
                if not admission.allowed:
                    if admission.skipped:
                        # SB-4 分诊门 skip：本轮不执行也不挂起，按本面回包形态回空回复
                        logger.debug(
                            "分诊门跳过本轮：agent_id=%s session_id=%s reason=%s run_id=%s",
                            agent_id, session_id, admission.parkReason, admission.runId,
                        )
                        return {
                            "text": "",
                            "reasoning": None,
                            "tool_messages": [],
                            "triage_skipped": True,
                            "skip_reason": admission.parkReason,
                        }
                    if admission.ledgerFailed:
                        # 没落库的"挂起"没人能续，那就是假状态——如实报错
                        return {
                            "text": "",
                            "reasoning": None,
                            "tool_messages": [],
                            "error": (
                                f"让位闸判定挂起（原因 {admission.parkReason}），"
                                "但 run 台账未能落库，本轮已中止且无续跑入口"
                            ),
                        }
                    return {
                        "text": "",
                        "reasoning": None,
                        "tool_messages": [],
                        "parked": True,
                        "park_reason": admission.parkReason,
                        "park_attempts": admission.attempts,
                        "park_waited_seconds": round(admission.waitedSeconds, 2),
                        "park_details": dict(
                            admission.outcome.details if admission.outcome else {}
                        ),
                    }
                response = await agent.chat(
                    body.message,
                    stream=True,
                    session_id=session_id,
                    metadata=metadata,
                    model=getattr(body, "model", None) or None,
                )
                # P2-6（审计 2026-09-11）：usage 事件在 record() 同任务
                # 上下文内发射——任务级 ContextVar 必命中本次调用；原在
                # 生成器 finally 读全局 last_call，并发会话下会被其它
                # 请求的调用覆写（用量串号）。
                try:
                    from neurova.core.usage_accounting import get_usage_accounting

                    _last = get_usage_accounting().last_call()
                    if _last:
                        _emit("usage", {
                            "session_id": session_id,
                            "model": str(_last.get("model", "")),
                            "provider": str(_last.get("provider", "")),
                            "prompt_tokens": int(_last.get("prompt_tokens", 0)),
                            "completion_tokens": int(_last.get("completion_tokens", 0)),
                            "total_tokens": int(_last.get("total_tokens", 0)),
                            "estimated": bool(_last.get("estimated", False)),
                        })
                except Exception as exc:  # noqa: BLE001 — usage 事件失败不影响本轮
                    logger.debug("console usage 事件发射失败（不影响本轮）: %s", exc)
                if isinstance(response, dict):
                    turnSucceeded = True
                    return {
                        "text": response.get("text", str(response)),
                        "reasoning": response.get("reasoning"),
                        "tool_messages": response.get("tool_messages", []) or [],
                    }
                turnSucceeded = True
                return {"text": str(response), "reasoning": None, "tool_messages": []}
            except Exception as e:
                logger.warning("Console chat error: %s", e, exc_info=True)
                # 2026-09-07 修复：携带 error 标志，flush 阶段以 error 事件
                # 发给前端（此前该文本从不入 SSE → 前端气泡空白无提示）
                return {"text": f"Error: {str(e)}", "reasoning": None,
                        "tool_messages": [], "error": str(e)}
            finally:
                if admission is not None and admission.allowed:
                    # 回填 pacing 统计；失败只点名不改写本轮结果（本轮成败已定）
                    try:
                        await consoleModule.reportAdmissionOutcome(admission, turnSucceeded)
                    except Exception:  # noqa: BLE001
                        logger.warning("让位闸回执失败（不影响本轮结果）", exc_info=True)
                # 收尾记账与 `consoleModule._EMIT_DONE` 由外层 `run_chat` 统一负责：
                # 本函数被取消时这里的 await 会立刻再抛取消，把收尾挤掉——
                # 那正是"投递者一走，done 就永不再置"的来源。

        async def _keepLease():
            """回合的租约续期跟着**这一轮**走。

            原先 `ledger.heartbeat()` 长在响应生成器的消费循环里：客户端一断连，
            心跳跟着停，而 `reconcile_stale` 只认 `lease_expires_at`——实测断连
            164s 后任务仍是 `chat@164s`（活着），run 却被扫成 `failed/process_died`。
            台账说"进程死了"而进程好好的，就是说谎的事实源。
            节流沿用 `consoleModule.AgentRunLedger.HEARTBEAT_SECONDS`，与原循环同尺。
            """
            while True:
                await asyncio.sleep(ledger.HEARTBEAT_SECONDS)
                await ledger.heartbeat()

        def _closeTurn(outcome: Dict[str, Any]) -> None:
            try:
                _emitFlush(outcome)
            except Exception:  # noqa: BLE001 - 收尾记账失败不外泄，本轮成败已定
                logger.warning("回合收尾记账失败（不影响台账终态）", exc_info=True)
            finally:
                queue.put_nowait(consoleModule._EMIT_DONE)

        async def run_chat():
            keeper = asyncio.create_task(_keepLease())
            try:
                outcome = await _runTurn()
            except asyncio.CancelledError:
                # 真停止（/chat/stop 经 task_tracker cancel 这条任务）：
                # 以 stopped 事件收尾，done 恒发，前端状态机正常收口
                _closeTurn({"text": "", "reasoning": None,
                            "tool_messages": [], "stopped": True})
                raise
            except BaseException as e:  # noqa: BLE001 - 记账要先做完，异常照常外抛
                _closeTurn({"text": "", "reasoning": None,
                            "tool_messages": [], "error": str(e)})
                raise
            else:
                outcome = outcome if isinstance(outcome, dict) else {
                    "text": str(outcome), "reasoning": None, "tool_messages": []
                }
                _closeTurn(outcome)
                # 原样回传给台账：`ledger.attach(task)` 的完成回调要从**任务结果**
                # 里读 error/stopped/parked 来定终态。外层若把它吞掉，出错轮会被
                # 记成 completed（实测：`test_chat_error_writes_failed_run` 当场红）。
                return outcome
            finally:
                keeper.cancel()

        async def event_stream():
            """投递：只渲染。回合在生产侧已经跑起来了，走与留都不改变落账。"""
            """真流式：agent.chat 后台执行，管线产生的思考/内容/工具事件
            经 event_emitter → 队列 → SSE 即时推送，不再等整轮结束。"""

            # 会话归属当场告知：`session_id` 是这里分配的（客户端没带时），
            # 但旧形态要等到 `done` 帧才回传——首轮流式期间客户端手里是空。
            # 实测后果（2026-10-26 真浏览器）：断线重连以空 session_id 重新 POST，
            # 服务端另行 create_session，落出一个 0 消息空会话与真回合分家；
            # 刷新后的页面也找不回自己那一轮。分配点与告知点必须是同一处。
            # 不进重放缓冲、不进时间线：它是传输层的归属声明，不是会话内容。
            yield f"data: {json.dumps({'type': 'session', 'session_id': session_id})}\n\n"

            # 投递：只渲染，不记账。客户端走与留都不改变"这一轮落了什么"。
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    # 空闲 15s 发 SSE 注释心跳（客户端天然忽略冒号帧）。
                    # 这里**不再**顺手续租：续租的唯一驱动者是回合自己创建的
                    # `_keepLease`——两处都续就是第二个事实源，且投递一走就没人续，
                    # 台账会说谎（活体：任务 chat@164s 仍跑，run 已 failed/process_died）。
                    yield ": ping\n\n"
                    continue
                if item is consoleModule._EMIT_DONE:
                    break
                if isinstance(item, tuple) and item[0] == "events":
                    for event in item[1]:
                        yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

        # 强引用持有：裸 create_task 会被 GC 掉半路夭折；done 回调自行摘除。
        #
        # 位置是语义，不是风格，两条约束同时成立才放得下：
        # ① 在身份写点与 `metadata` 定稿**之后**——`_produceTurn` 里的
        #    `create_task(run_chat())` 继承的是**创建它时**的上下文，早起的任务拿不到
        #    随后写入的 `set_request_user_id()`（`73132b2f` 把创建提到边界时就是这么漏的：
        #    `agent.chat` 里 `get_request_user_id()` 读到 None）。
        # ② 在 `run_chat` / `queue` / `_keepLease` 定义**之后**——`_produceTurn` 是闭包，
        #    名字在它被调用那一刻才求值，但先建后定义的读法让人以为顺序可以随便排。
        _spawned = asyncio.create_task(_produceTurn())
        consoleModule._TURN_TASKS.add(_spawned)
        _spawned.add_done_callback(consoleModule._TURN_TASKS.discard)

        return StreamingResponse(event_stream(), media_type="text/event-stream")

    # 批 F1（specs/2026-10-31-full-repo-defect-sweep-fixplan.md）：非流式腿
    # 此前把 reply="" 一路漏到收尾——agent 在位时 chat 从未被调用，200 假成功。
    # F-21：与流式共用 metadata 构造单源，传 model/attachments；回 reasoning/
    # tool_messages；异常显式 5xx，不把错误文本包装成 code=0 成功。
    if agent:
        metadata = _buildChatMetadata(body, current_user, user_id)
        try:
            result = await agent.chat(
                body.message, stream=False, session_id=session_id,
                metadata=metadata, model=getattr(body, "model", None) or None,
            )
            payload = result if isinstance(result, dict) else {"text": str(result)}
            reply = str(payload.get("text") or "")
            reasoning = payload.get("reasoning")
            tool_messages = payload.get("tool_messages") or []
        except HTTPException:
            raise
        except Exception as e:
            logger.warning("Console chat error: %s", e, exc_info=True)
            raise HTTPException(status_code=500, detail=f"Console chat failed: {str(e)}") from e

    return {"code": 0, "message": "success", "data": {
        "reply": reply,
        "response": reply,  # 前端 sendConsoleMessage 消费键
        "reasoning": reasoning,
        "tool_messages": tool_messages,
        "session_id": session_id,
    }}


def _buffer_replay_events(session_id: str, events: typing.List[Dict[str, Any]]) -> None:
    from neurova.api.endpoints import console as consoleModule

    """把一轮事件追加进会话缓冲（有界，超限丢最旧）。"""
    buf = consoleModule._replay_buffers.get(session_id)
    if buf is None:
        if len(consoleModule._replay_buffers) >= consoleModule.MAX_REPLAY_SESSIONS:
            # LRU：淘汰最旧 last_active
            oldest = min(consoleModule._replay_buffers.items(), key=lambda kv: kv[1]["last_active"])
            consoleModule._replay_buffers.pop(oldest[0], None)
        buf = {"events": [], "next_seq": 0, "last_active": time.time()}
        consoleModule._replay_buffers[session_id] = buf
    buf["last_active"] = time.time()
    for event in events:
        seq = buf["next_seq"]
        buf["next_seq"] += 1
        buf["events"].append((seq, event))
    if len(buf["events"]) > consoleModule.MAX_BUFFERED_EVENTS:
        buf["events"] = buf["events"][-consoleModule.MAX_BUFFERED_EVENTS:]


def _get_replay_tail_entries(
    session_id: str, replay_from: int
) -> typing.List[typing.Tuple[int, Dict[str, Any]]]:
    from neurova.api.endpoints import console as consoleModule

    """取 seq > replay_from 的 (seq, event) 条目；缓冲不存在/过期返回空。

    审计 §3.1-17：原实现先写 `last_active = now` 再拿它判 TTL——
    `now - last_active ≈ 0` 恒小于 TTL，过期判定是死代码。改为先读旧值判定，
    未过期才触碰 last_active。
    """
    buf = consoleModule._replay_buffers.get(session_id)
    if buf is None:
        return []
    now = time.time()
    if now - float(buf.get("last_active") or 0) > consoleModule._REPLAY_BUFFER_TTL_SECONDS:
        return []
    buf["last_active"] = now
    return [(seq, event) for seq, event in buf["events"] if seq > replay_from]


def _get_replay_tail(session_id: str, replay_from: int) -> typing.List[Dict[str, Any]]:
    """取 seq > replay_from 的待重放事件（兼容旧调用；seq 版见 _get_replay_tail_entries）。"""
    return [event for _seq, event in _get_replay_tail_entries(session_id, replay_from)]


async def _requireRunRow(run_id: str) -> Dict[str, Any]:
    from neurova.api.endpoints import console as consoleModule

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


def _error_event_payload(message) -> dict:
    from neurova.api.endpoints import console as consoleModule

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
    from neurova.api.endpoints import console as consoleModule

    """配额类错误（rate_limited）发独立 quota_limited 事件（配额横幅引导）。"""
    return _error_event_payload(message).get("error_kind") == "rate_limited"
