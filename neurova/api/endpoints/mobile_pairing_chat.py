# -*- coding: utf-8 -*-
"""mobile WS 回合收发（批次 5 Phase 8：`_handle_chat_send` 从 mobile_pairing.py 迁出）。

迁出移动端 `chat:send` 的整条回合装配：四控制字段校验、代理查找与属主门、
台账排队/让位闸、管线事件泵（chunk/reasoning/tool/派生事件/usage）、
收尾 done/cancelled。路由与 WS 主循环仍在 `mobile_pairing.py`；门面再导出
保持 `mp._handle_chat_send` 历史调用与测试 patch 缝不破。

门面级状态（取消标记 / 时间线落库 / 工具派生事件）一律经 `mobile_pairing`
模块惰性读取，`monkeypatch.setattr(mp, "_cancelled_sessions", ...)` 等既有
替换面继续生效。
"""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import List

from fastapi import HTTPException

from neurova.core.logger import get_logger

logger = get_logger(__name__)


async def _handle_chat_send(ws, data: dict, user_id: str, register=None):
    """处理 chat:send -- 流式聊天核心（运行态与 PC /v1/chat/stream 同源）。

    P9+（会话进度步骤条/排队卡）：此前移动端直呼 `agent.chat_stream`（句切假
    流式），绕过台账与让位闸——排队位/挂起/思考流在手机上全部不可见。现纳入
    同一套事实源：AgentRunLedger（排队位→chat:queued）、requestTurnAdmission
    （让位闸 onWait→chat:queued、挂起→chat:queued+done）、管线 event_emitter
    （content→chat:chunk、reasoning→chat:reasoning、retry→chat:retry）。
    闸/台账故障对移动端 fail-open（同 ledger.acquire 的既有口径）：日志点名、
    本轮照答，不让一次闸故障挂死整个移动端对话面。
    `register`：回合 task 与事件泵 task 的登记口（B-6 连接级收尸用；直接调用
    本函数的测试可不传）。
    """
    from neurova.api.endpoints import mobile_pairing as mobileModule

    content = (data.get("content") or "").strip()
    requestedSessionId = str(data.get("session_id") or "").strip()
    if not content:
        await ws.send_json({"type": "error", "code": "empty_content",
                            "session_id": requestedSessionId, "message": "内容不能为空"})
        return

    # 移动端对齐 PC 对话页（console.py ChatRequest 同族）：回合控制四字段。
    # 非法值在回合装配前诚实拒绝（对齐 console 面 Pydantic 422 的形态），
    # 不静默丢弃——静默丢弃就是「UI 有控件但不生效」的那个坑。
    turnModel = str(data.get("model") or "").strip()
    thinkingEffort = str(data.get("thinking_effort") or "").strip().lower()
    permissionMode = str(data.get("permission_mode") or "").strip().lower()
    taskProfile = str(data.get("task_profile") or "").strip().lower()
    if thinkingEffort and not mobileModule.isValidThinkingEffort(thinkingEffort):
        await ws.send_json({
            "type": "error", "code": "invalid_thinking_effort",
            "session_id": requestedSessionId,
            "message": f"thinking_effort 取值非法：{thinkingEffort}（须为 1–32 位小写等级标识，如 light/standard/deep 或模型自定义 low/high/max）",
        })
        return
    if permissionMode:
        from neurova.security.permission_mode import VALID_MODE_VALUES

        if permissionMode not in VALID_MODE_VALUES:
            await ws.send_json({
                "type": "error", "code": "invalid_permission_mode",
                "session_id": requestedSessionId,
                "message": f"permission_mode 取值非法：{permissionMode}"
                           f"（合法域 {sorted(VALID_MODE_VALUES)}）",
            })
            return
    if taskProfile:
        from neurova.agent.turn_profile import VALID_PROFILES

        if taskProfile not in VALID_PROFILES:
            await ws.send_json({
                "type": "error", "code": "invalid_task_profile",
                "session_id": requestedSessionId,
                "message": f"task_profile 取值非法：{taskProfile}（合法域 {list(VALID_PROFILES)}）",
            })
            return

    agent_id = data.get("agent_id", "default")
    session_id = (data.get("session_id") or "").strip()

    # 建目录门（2026-11-24 审计 RISK 4）：未知 agent 先报错，不在 data/ 顶层
    # 为客户端随手给的 id 长目录（旧序是先落库后校验 agent 是否存在）。
    from neurova.core.agent_workspaces import agent_exists

    if agent_id and not agent_exists(agent_id):
        await ws.send_json({"type": "error", "code": "agent_not_found",
                             "session_id": requestedSessionId,
                             "message": f"Agent '{agent_id}' 不存在"})
        return

    # 先取 Agent 实例（保留原 agent_not_found / agent_lookup_failed 语义），
    # 再对它做 C6/F-02 属主门（在会话/时间线任何副作用之前）。
    agent = None
    agentLookupFailed = False
    try:
        from neurova.api.endpoints import get_agent_instance

        agent = get_agent_instance(agent_id)
    except Exception:
        # 把故障读成"不存在"是 §6-126 那一族的又一形：装配/导入坏掉时客户端同样只收到
        # 一句 `agent_not_found`，服务端一行日志都没有——真因永远看不见。
        logger.exception("mobile 取 Agent 失败 agent=%s", agent_id)
        agentLookupFailed = True

    if agent is None:
        await ws.send_json({
            "type": "error",
            "code": "agent_lookup_failed" if agentLookupFailed else "agent_not_found",
            "session_id": requestedSessionId,
            "message": (f"Agent '{agent_id}' 查询失败（详见服务端日志）" if agentLookupFailed
                        else f"Agent '{agent_id}' 不存在"),
        })
        return

    from neurova.api.agent_access import identityForUserId, requireAgentOwner

    wsIdentity = identityForUserId(user_id)
    try:
        requireAgentOwner(agent_id, wsIdentity, action="操作移动端会话")
    except HTTPException as denied:
        await ws.send_json({"type": "error", "code": "agent_forbidden",
                            "session_id": requestedSessionId,
                            "message": str(denied.detail)})
        return

    # 会话记录落库走仓内单点 create_session（与 console SSE 面 chat.py 同一入口）：
    # 移动端此前自铸 `session-<ts>` id 且本路径从不见仓——控制台会话列表
    # （GET /console/chat/sessions）对移动端聊天恒空，「会话历史与 PC 同源」
    # 在移动侧断链。客户端 id 仓里没有（或没带）就当场铸真记录；权威 id 随
    # chunk/done 事件回传，端上采纳后同一会话续聊。
    from neurova.session_repository import get_session_repository

    repo = get_session_repository()
    existingSession = None
    placeholderSession = False
    if session_id:
        rawSession = repo.get_session(agent_id, session_id)
        if isinstance(rawSession, dict):
            existingSession = rawSession
        elif rawSession is None:
            existingSession = None
        else:
            # SessionManager.get_session 对缺失会话返回空占位 SessionRecord
            # （title/user_id 空）：不是真记录，按"沿用客户端 id"的原语义处理，
            # 不拿空属主去做归属比对（那是伪 403）。
            target = rawSession.to_dict() if hasattr(rawSession, "to_dict") else {}
            finder = getattr(repo, "find_session", None)
            found = None
            if callable(finder):
                try:
                    found = finder(session_id)
                except Exception:  # noqa: BLE001
                    found = None
            if isinstance(found, dict):
                existingSession = found
            elif target.get("title") or target.get("user_id"):
                existingSession = target
            else:
                placeholderSession = True
    if existingSession is None and not placeholderSession:
        session_id = repo.create_session(agent_id=agent_id, user_id=user_id, title="新对话")
    elif existingSession is not None:
        # C6/F-02：复用已有 session_id 必须校验会话属主（防注入他人会话历史）
        from neurova.api.endpoints.console_session_views import _check_session_ownership

        try:
            _check_session_ownership(existingSession, user_id)
        except HTTPException:
            await ws.send_json({"type": "error", "code": "session_forbidden",
                                "session_id": session_id,
                                "message": "会话不存在或无权访问"})
            return

    # 孤儿取消标记只对在流会话生效：新流开始即消费残留标记
    mobileModule._cancelled_sessions.pop(session_id, None)
    # 用户消息落时间线：与后续 chunk/reasoning/tool*/artifact 一起构成可重放
    # 的完整回合（历史恢复 + 端上增量同步的基准）
    mobileModule._appendTurnTimeline(agent_id, session_id, {"type": "user_message", "content": content})

    from neurova.core.agent_run_ledger import AgentRunLedger, requestTurnAdmission

    ledger = AgentRunLedger(session_id, user_id, agent_id, content)
    # 排队位先行事件（queued 只在同会话争用时出现；台账故障 fail-open 时为空列表）
    for event in await ledger.acquire():
        etype = event.get("type")
        if etype == "queued":
            await ws.send_json({"type": "chat:queued", "session_id": session_id,
                                "position": event.get("position")})
        elif etype == "stopped":
            await ws.send_json({"type": "chat:cancelled", "session_id": session_id})
            return
        elif etype == "error":
            await ws.send_json({"type": "error", "code": "queue_timeout",
                                "session_id": session_id,
                                "message": event.get("message")})
            return
        elif etype == "done":
            return

    stream_queue: asyncio.Queue = asyncio.Queue()

    def _emit(kind, data):
        # 管线在事件循环线程内同步回调；put_nowait 不阻塞主流程
        try:
            stream_queue.put_nowait((kind, data))
        except Exception as exc:  # noqa: BLE001 - 队列异常不拖垮聊天
            logger.debug("mobile chat 事件入队失败（不拖垮聊天）: %s", exc)

    async def _admissionWait(attempt: int, waitSeconds: float, reason: str) -> None:
        await ledger.heartbeat(force=True)
        await ws.send_json({"type": "chat:queued", "session_id": session_id,
                            "attempt": attempt,
                            "wait_seconds": round(float(waitSeconds), 2),
                            "reason": reason})

    try:
        # 请求级属主（§6-154 合修的第二半）：这条面从 JWT/配对码里就拿到了人，
        # 但从不交给请求通道——`mem_core.save_to_session` 与 usage 入账读的就是这条通道，
        # 空读数的后果是 usage 记 `anonymous`、按日 LLM 配额整条不判、会话落空属主（对全员可见）。
        # 写在 `_handle_chat_send` 内：这条函数本身就跑在 `chat:send` 那条 task 上
        # （`mobile_websocket` 里 `create_task(_run_chat_stream(...))`），不存在"写在外层 task 而内层看不见"。
        from neurova.core.identity_context import set_request_user_id

        set_request_user_id(user_id)

        async def _admissionGate():
            return await requestTurnAdmission(
                ledger=ledger,
                agentId=agent_id,
                modelName=str(getattr(agent, "llm_model", "") or ""),
                sessionId=session_id,
                userInput=content,
                payload={"entry": "mobile_ws", "session_id": session_id},
                onWait=_admissionWait,
            )

        admission = None
        try:
            admission = await asyncio.wait_for(_admissionGate(), timeout=150.0)
        except Exception:  # noqa: BLE001 - 闸故障 fail-open：日志点名，本轮照答
            logger.exception("mobile 让位闸 fail-open，本轮直接执行 agent=%s session=%s", agent_id, session_id)
            admission = None
        if admission is not None and not admission.allowed:
            if admission.skipped:
                # SB-4 分诊门 skip：不发 queued 卡，仅照常发 chat:done 收尾。
                # 人类自身消息恒 R0 放行，此分支正常不会触发，但语义必须对。
                logger.debug(
                    "分诊门跳过本轮（移动端）：agent_id=%s session_id=%s reason=%s run_id=%s",
                    agent_id, session_id, admission.parkReason, admission.runId,
                )
                await ws.send_json({"type": "chat:done", "session_id": session_id})
                return
            # 挂起（Agent 忙/闸判）：如实给排队卡收尾，不假装本轮已回答
            await ws.send_json({"type": "chat:queued", "session_id": session_id,
                                "parked": True, "reason": admission.parkReason,
                                "run_id": admission.runId})
            await ws.send_json({"type": "chat:done", "session_id": session_id})
            return

        turnMetadata = {"user_id": user_id, "role": wsIdentity.get("role", "user"),
                        "tenant_id": wsIdentity.get("tenant_id") or "default",
                        "event_emitter": _emit, "emit_status_events": True,
                        # 移动端对齐 PC：工具调用/结果事件透传到会话页卡片
                        "emit_tool_events": True}
        # 回合控制字段并入 metadata——管线消费点全部现成：
        # permission_mode → chat_pipeline.setRequestPermissionMode（946）
        # task_profile → _resolve_task_profile（显式值优先级最高，2650）
        # thinking_effort → _effort_of/_apply_thinking_effort（2697）
        if thinkingEffort:
            turnMetadata["thinking_effort"] = thinkingEffort
        if permissionMode:
            turnMetadata["permission_mode"] = permissionMode
        if taskProfile:
            turnMetadata["task_profile"] = taskProfile

        async def _runTurn():
            try:
                return await agent.chat(user_input=content, stream=True,
                                        session_id=session_id, metadata=turnMetadata,
                                        # 对齐 console 面 model 热切换（console.py:1134
                                        # agent.chat(model=...) 同一通道）
                                        model=turnModel or None)
            finally:
                # 收尾哨兵：泵循环据此退出（对齐 chat.py 的 _EMIT_DONE 姿势）
                stream_queue.put_nowait(None)

        turnTask = asyncio.create_task(_runTurn())
        ledger.attach(turnTask)

        async def _pump():
            """事件泵：管线事件 → 移动 WS 事件；回合结束后做收尾发送。"""
            index = 0
            seenContent = False
            try:
                while True:
                    if mobileModule._cancelled_sessions.get(session_id):
                        turnTask.cancel()
                        await ws.send_json({"type": "chat:cancelled", "session_id": session_id})
                        return
                    await ledger.heartbeat()
                    try:
                        item = await asyncio.wait_for(stream_queue.get(), timeout=15.0)
                    except asyncio.TimeoutError:
                        continue  # 空闲节拍：每轮已推台账心跳
                    if item is None:
                        break
                    kind, payloadData = item
                    if kind == "content":
                        seenContent = True
                        await ws.send_json({"type": "chat:chunk", "content": str(payloadData or ""),
                                            "session_id": session_id, "index": index})
                        index += 1
                        mobileModule._appendTurnTimeline(agent_id, session_id,
                                            {"type": "chunk", "content": str(payloadData or "")})
                    elif kind == "reasoning":
                        await ws.send_json({"type": "chat:reasoning", "content": str(payloadData or ""),
                                            "session_id": session_id})
                        mobileModule._appendTurnTimeline(agent_id, session_id,
                                            {"type": "reasoning", "content": str(payloadData or "")})
                    elif kind in ("tool_call", "tool_result"):
                        # 移动端对齐 PC：工具调用/结果透传（emit_tool_events 门控在管线侧）
                        await ws.send_json({"type": f"chat:{kind}", "session_id": session_id,
                                            "data": payloadData if isinstance(payloadData, dict) else {"text": str(payloadData or "")}})
                        if isinstance(payloadData, dict):
                            if kind == "tool_call":
                                callFn = payloadData.get("function") or {}
                                mobileModule._appendTurnTimeline(agent_id, session_id, {
                                    "type": "tool_call",
                                    "name": str(callFn.get("name") or ""),
                                    "arguments": str(callFn.get("arguments", "{}")),
                                })
                            else:
                                resultContent = payloadData.get("content")
                                resultText = resultContent if isinstance(resultContent, str) else (
                                    json.dumps(resultContent, ensure_ascii=False, default=str)
                                    if resultContent is not None else "")
                                mobileModule._appendTurnTimeline(agent_id, session_id, {
                                    "type": "tool_result",
                                    "name": str(payloadData.get("name") or ""),
                                    "content": resultText,
                                })
                        # console 对话面同款增强派生：plan_update / approval_required /
                        # artifact（产出物列表数据源）
                        if kind == "tool_result" and isinstance(payloadData, dict):
                            await mobileModule._sendToolResultDerivedEvents(ws, payloadData, session_id,
                                                               agent_id, user_id)
                    elif kind == "retry":
                        retryData = payloadData if isinstance(payloadData, dict) else {}
                        if retryData:
                            await ws.send_json({"type": "chat:retry", "session_id": session_id, **retryData})
                    elif kind == "upstream_status":
                        statusData = payloadData if isinstance(payloadData, dict) else {}
                        if statusData:
                            await ws.send_json({"type": "chat:retry", "session_id": session_id, **statusData})
            finally:
                if not turnTask.done():
                    turnTask.cancel()
            # 回合已结束：收尾（parked / 兜底 chunk / done）
            response = turnTask.result()
            replyText = ""
            if isinstance(response, dict) and response.get("parked"):
                await ws.send_json({"type": "chat:queued", "session_id": session_id,
                                    "parked": True, "reason": response.get("park_reason"),
                                    "run_id": response.get("run_id")})
                await ws.send_json({"type": "chat:done", "session_id": session_id})
                mobileModule._appendTurnTimeline(agent_id, session_id, {"type": "done"})
                return
            if isinstance(response, dict):
                replyText = response.get("text", "") or ""
            else:
                replyText = str(response or "")
            # 兜底：管线未产生 content 事件（命令回复/纯文本降级）时补一条，避免前端空白
            if not seenContent and replyText:
                await ws.send_json({"type": "chat:chunk", "content": replyText,
                                    "session_id": session_id, "index": index})
            # 用量事件（PC 对话页环图数据源同源：usage_accounting.last_call）
            try:
                from neurova.core.usage_accounting import get_usage_accounting

                lastUsage = get_usage_accounting().last_call()
                if lastUsage:
                    await ws.send_json({"type": "chat:usage", "session_id": session_id,
                                        "data": {"model": str(lastUsage.get("model", "")),
                                                 "provider": str(lastUsage.get("provider", "")),
                                                 "prompt_tokens": int(lastUsage.get("prompt_tokens", 0)),
                                                 "completion_tokens": int(lastUsage.get("completion_tokens", 0)),
                                                 "total_tokens": int(lastUsage.get("total_tokens", 0)),
                                                 "estimated": bool(lastUsage.get("estimated", False))}})
            except Exception as exc:  # noqa: BLE001 — 用量事件失败不影响本轮（console 同口径）
                logger.debug("mobile usage 事件发射失败（不影响本轮）: %s", exc)
            await ws.send_json({"type": "chat:done", "session_id": session_id,
                                "message_id": f"msg-{uuid.uuid4().hex[:8]}"})
            mobileModule._appendTurnTimeline(agent_id, session_id, {"type": "done"})

        pumpTask = asyncio.create_task(_pump())
        if register is not None:
            register(turnTask)
            register(pumpTask)
        await asyncio.gather(turnTask, pumpTask)
    except Exception as e:
        # 原先这里只把异常文本发给客户端、服务端一行都不记——一次 `TypeError`（调用点参数名
        # 与 `Agent.chat_stream` 的真签名对不上）就这样把整个移动端对话面挂了四个月而无人可见。
        # 客户端事件契约保持不变（`chat_failed`），但根因必须留在日志里。
        logger.exception("mobile chat:send 回合失败 agent=%s session=%s", agent_id, session_id)
        await ws.send_json({"type": "error", "code": "chat_failed",
                            "session_id": session_id, "message": str(e)})
    finally:
        # 资源修复 #3: 取消标记随流终态（done/cancelled/error）回收
        mobileModule._cancelled_sessions.pop(session_id, None)


async def _run_chat_stream(ws, data: dict, user_id: str):
    from neurova.api.endpoints import mobile_pairing as mobileModule

    """B-6: 独立 task 执行 chat:send 流式回复。

    任务被 cancel（chat:cancel 中途取消 / 连接断开收尸）时 CancelledError
    不经 mobileModule._handle_chat_send 的 except Exception（BaseException 不被捕获）：
    先级联取消回合与事件泵两个子 task 并等它们收尾（防孤儿回合继续烧
    token），再补发 chat:cancelled 保持客户端取消事件契约，最后原样上抛。
    """
    sid = data.get("session_id", "")
    workers: List[asyncio.Task] = []
    try:
        await mobileModule._handle_chat_send(ws, data, user_id, workers.append)
        if workers:
            await asyncio.gather(*workers)
    except asyncio.CancelledError:
        for task in workers:
            if not task.done():
                task.cancel()
        try:
            await ws.send_json({"type": "chat:cancelled", "session_id": sid})
        except Exception as exc:
            logger.debug("mobile 通知取消失败（连接已断，不影响收尸）: %s", exc)
        for task in workers:
            try:
                await task
            except asyncio.CancelledError:
                logger.debug("mobile 收尸子任务已取消")
            except Exception as exc:  # noqa: BLE001 - 收尸不外泄（不影响主取消传播）
                logger.debug("mobile 收尸子任务异常（不收尸外泄）: %s", exc)
        raise


async def _sendToolResultDerivedEvents(ws, payload: dict, session_id: str,
                                       agent_id: str, user_id: str) -> None:
    from neurova.api.endpoints import mobile_pairing as mobileModule

    """console 对话面从 tool_result 派生的三类增强事件 → 移动 WS（对齐 PC）。

    plan_update / approval_required / artifact 三个提取函数单一事实源在
    console.py 与 artifacts_api.py（移动端不复制解析逻辑）；派生失败只丢
    增强能力、不影响 tool_result 本体（与 console.py:477 的 fail-soft 同口径）。
    """
    name = str(payload.get("name") or "")
    content = payload.get("content")
    contentText = content if isinstance(content, str) else (
        json.dumps(content, ensure_ascii=False, default=str) if content is not None else "")
    if not contentText:
        return
    try:
        from neurova.api.endpoints.console import _extract_approval_payload, _extract_plan_update

        planEvent = _extract_plan_update(content if isinstance(content, (dict, str)) else contentText)
        if planEvent:
            planPayload = {"plan": planEvent.get("plan", []),
                           "explanation": planEvent.get("explanation", "")}
            await ws.send_json({"type": "chat:plan_update", "session_id": session_id,
                                "data": planPayload})
            mobileModule._appendTurnTimeline(agent_id, session_id, {"type": "plan_update", "data": planPayload})
    except Exception as exc:  # noqa: BLE001 — 派生增强失败不影响本体
        logger.debug("mobile plan_update 派生事件失败（不影响本体）: %s", exc)
    try:
        # 与上一块共用同一惰性导入：console 不可用时两块一起降级，不复制第二次导入
        approvalPayload = _extract_approval_payload(contentText, {"tool_name": name})
        if approvalPayload:
            await ws.send_json({"type": "chat:approval_required", "session_id": session_id,
                                "data": approvalPayload})
            mobileModule._appendTurnTimeline(agent_id, session_id,
                                {"type": "approval_required", "data": approvalPayload})
    except Exception as exc:  # noqa: BLE001
        logger.debug("mobile approval_required 派生事件失败（不影响本体）: %s", exc)
    try:
        from neurova.api.endpoints.artifacts_api import extract_tool_artifacts

        for artifactEvent in extract_tool_artifacts(name, contentText,
                                                    agent_id=agent_id, user_id=user_id):
            artifactPayload = {key: artifactEvent.get(key)
                               for key in ("artifact_id", "kind", "name", "size", "path")}
            await ws.send_json({"type": "chat:artifact", "session_id": session_id,
                                "data": artifactPayload})
            mobileModule._appendTurnTimeline(agent_id, session_id,
                                {"type": "artifact", "data": artifactPayload})
    except Exception as exc:  # noqa: BLE001
        logger.debug("mobile artifact 派生事件失败（不影响本体）: %s", exc)


async def _handle_chat_cancel(ws, data: dict):
    from neurova.api.endpoints import mobile_pairing as mobileModule

    """处理 chat:cancel -- 取消进行中的聊天"""
    session_id = data.get("session_id", "")
    if session_id:
        mobileModule._cancelled_sessions[session_id] = True
        # 资源修复 #3: 封顶兜底——孤儿标记（无在流会话弹出）超限逐出最旧
        while len(mobileModule._cancelled_sessions) > mobileModule._CANCELLED_SESSIONS_MAX:
            mobileModule._cancelled_sessions.pop(next(iter(mobileModule._cancelled_sessions)))
