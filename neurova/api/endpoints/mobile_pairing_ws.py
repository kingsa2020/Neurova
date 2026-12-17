# -*- coding: utf-8 -*-
"""mobile WS 主循环（批次 5 Phase 10：`mobile_websocket` 路由体迁出）。

迁出 `/ws` 的三通道鉴权（ticket / legacy token / 配对码）、在册判定、连接
登记、帧账本/设备桥注册、receive 循环（chat:send/cancel、设备域、代理/会话
分发、scope 订阅、sync_resume）与 finally 收尸。路由装饰器仍在
`mobile_pairing.py`（薄包装），门面再导出保持直接调用；所有门面级状态
（`_ws_connections`/`_chat_tasks`/`getDeviceRegistry` 等）经 `mobile_pairing`
模块惰性读取，既有 monkeypatch 缝不变。
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Optional

from fastapi import WebSocket, WebSocketDisconnect

from neurova.core.logger import get_logger
from neurova.tunnel import protocol

logger = get_logger(__name__)


async def runMobileWs(websocket: WebSocket):
    from neurova.api.endpoints import mobile_pairing as mobileModule

    """移动设备 WebSocket 连接

    三条通道，按可信度排序：一次性接入凭证（header／子协议）→ 旧 `?token=`（兼容一版）
    → 配对码（仅首次接入，过期/已用/撤销均拒绝，成功后立即消费）。
    """
    code = websocket.query_params.get("code")
    legacyToken = websocket.query_params.get("token")
    ticket = mobileModule._ticketFromHandshake(websocket)

    user_id = None
    pairing_id = None
    epoch = None

    if ticket:
        info = mobileModule._consumeConnectTicket(ticket)
        if not info:
            # "签名对但已用过"与"签名错"回同一个 4001：不给枚举者区分"这张票存在过"的机会
            await websocket.close(code=4001, reason="Invalid, expired or already-used ticket")
            return
        user_id = info["user_id"]
        pairing_id = info["pairing_id"]
        epoch = info["token_epoch"]
    elif legacyToken:
        info = mobileModule._verify_ws_token(legacyToken)
        if not info:
            await websocket.close(code=4001, reason="Invalid or expired token")
            return
        user_id = info["user_id"]
        pairing_id = info["pairing_id"]
        epoch = info["token_epoch"]
    elif code:
        info = mobileModule._consumePairingCode(code)
        if not info:
            await websocket.close(code=4001, reason="Invalid, expired or already-used pairing code")
            return
        user_id = info["user_id"]
        pairing_id = info["pairing_id"]

    if user_id is None:
        await websocket.close(code=4001, reason="Missing authentication")
        return

    # **在册判定**加在凭证通道上，因为"重连"就发生在这两条通道里：签名自洽只回答
    # "这枚凭证是不是我签的"，不回答"这台设备还要不要"。缺这一格时 `revoke` 写下的
    # 标记没有任何读者——解除后设备重连照样放行（§4.8）。
    # 按码通道不再查一次：`revoke` 同时把那条码写成 revoked，上面的状态判定已经在 gate
    # 它——两处 gate 同一件事就是第二个事实源（教义第 6 条）。
    if epoch is not None and not mobileModule.getDeviceRegistry().isAdmissible(pairing_id, epoch):
        await websocket.close(code=4001, reason="device_deregistered")
        return

    # 建立连接
    connection_id = f"ws-{uuid.uuid4().hex[:12]}"
    manager = mobileModule.MobileConnectionManager.get_instance()

    if not await manager.connect(websocket, user_id, connection_id):
        await websocket.close(code=4008, reason="Too many connections for this user")
        return

    mobileModule._ws_connections[pairing_id] = websocket

    # 远程驾驶可靠性（实施计划项 1）：连接 epoch 发号 + 出站帧账本化——
    # 先落账再发送（帧内注入 seq/epoch），断线重连按游标 sync_resume 补发。
    from neurova.api import mobile_ws_ledger as wsledger_module

    wsLedger = wsledger_module.getMobileWsLedger()
    connEpoch = wsLedger.nextEpoch(pairing_id)
    ledgerWs = wsledger_module.LedgerWs(websocket, wsLedger, pairing_id, connEpoch)

    # 设备桥（2026-11-23 计划 B2）：在线连接登记——设备命令派发的唯一在线判定处。
    # 断线在 finally 注销；同 pairing 重连即 newest-wins 顶替。
    from neurova.device_bridge.registry import getDeviceBridgeRegistry

    getDeviceBridgeRegistry().register(pairing_id, user_id, ledgerWs)

    # 在线读数由 `mobileModule._ws_connections` 叠出来（唯一的活连接源），这里只写活动时间。
    # 原实现把 `is_online` 写进一份内存 dict 又从那份 dict 读——那份 dict 现已退役。
    mobileModule.getDeviceRegistry().recordActivity(pairing_id)
    lastActivityFlush = time.time()

    # B-6: 在流 task 跟踪（spawn 时赋值；断开收尸/中途取消用）
    current_chat_task: Optional[asyncio.Task] = None
    current_chat_sid = ""
    try:
        # 消息循环
        while True:
            data = await websocket.receive_text()
            message = json.loads(data)

            # 处理心跳
            if message.get("type") == "ping":
                # D-5 服务端先行：连接契约随心跳 pong 下发（G4 describeForClients
                # 的消费接线——此前零调用点，三端只能手抄数值）。客户端首次
                # ping/pong 即取到心跳/退避/重放窗口取值，不再各自硬编码。
                from neurova.api.connection_runtime import describeForClients

                await ledgerWs.send_json({
                    "type": "pong", "timestamp": time.time(),
                    "connection_runtime": describeForClients(),
                })
                continue

            # scope 变更不等重连：即时通知服务端并登记；重连时客户端会重发。
            if message.get("type") == "sync_scope":
                await mobileModule._handle_scope_change(pairing_id, message, wsLedger, websocket)
                continue

            if message.get("type") == protocol.FRAME_DEVICE_TASK:
                await mobileModule._handle_device_task(pairing_id, message, ledgerWs, connEpoch)
                continue

            # 远程驾驶（项 1）：断线重连后按游标补发缺失帧（带 replay 标记）。
            # D3：续传模式经 subscription_resume 单源决策——游标过旧（区间内帧
            # 已被老化）或非法/预算耗尽时，诚实下发 sync_snapshot_required 要求
            # 全量重同步，不做会漏帧的部分重放（与全局事件库降级语义同构）。
            if message.get("type") == "sync_resume":
                try:
                    resumeCursor = int(message.get("last_seq") or 0)
                except (TypeError, ValueError):
                    resumeCursor = 0
                # D3 scope 接线（端点→账本最后一段）：请求可带可选订阅范围
                # scope [+ scope_key]。缺省不传 → replayScope=None，replaySince
                # 不做范围过滤（未登记订阅时与改前逐字一致，既有客户端零影响）；
                # 传入时经 connection_runtime 单源解析校验（非法诚实拒绝），
                # 再登记订阅并按该范围补发（G4：范围外帧 fail-closed 扣下）。
                replayScope = None
                if message.get("scope") is not None:
                    from neurova.api.connection_runtime import parseSubscriptionScope

                    try:
                        replayScope = parseSubscriptionScope(
                            message.get("scope"), str(message.get("scope_key") or ""))
                    except ValueError as scopeError:
                        # 400 形态：请求级错误不落账（error 帧无 session_id，
                        # 进账本反而会被范围过滤扣下，等于对后续重放静默消失），
                        # 只对本连接当下这次请求应答。
                        await websocket.send_json({
                            "type": "error", "code": "invalid_scope", "status": 400,
                            "message": str(scopeError),
                        })
                        continue
                    if not mobileModule._scopeKeyAdmissible(wsLedger, pairing_id, replayScope):
                        # 403 形态：scope_key 与本设备账本归属不符——诚实拒绝，
                        # 不登记、不下发、不泄露他会话/线程存在性。
                        await websocket.send_json({
                            "type": "error", "code": "scope_forbidden", "status": 403,
                            "message": "订阅范围与当前设备归属不符，已拒绝",
                        })
                        continue
                    wsLedger.subscribe(pairing_id, replayScope.scope, replayScope.scope_key)
                resumeDecision = wsLedger.resolveResume(pairing_id, resumeCursor)
                if resumeDecision.mode != "replay":
                    await ledgerWs.send_json({
                        "type": "sync_snapshot_required",
                        "reason": resumeDecision.reason,
                        "note": resumeDecision.note,
                        "head_seq": wsLedger.lastSeq(pairing_id),
                    })
                    continue
                for row in wsLedger.replaySince(pairing_id, resumeCursor, scope=replayScope):
                    replayFrame = dict(row["frame"])
                    if replayFrame.get("type") == protocol.FRAME_DEVICE_EXECUTE:
                        taskId = str(replayFrame.get("task_id") or "")
                        if wsLedger.taskWindow(pairing_id, taskId) is None:
                            wsLedger.settleRunningCommand(
                                str(replayFrame.get("command_id") or ""), pairing_id, {
                                    "type": protocol.FRAME_DEVICE_RESULT,
                                    "command_id": str(replayFrame.get("command_id") or ""),
                                    "status": "error",
                                    "error": {"code": protocol.DEVICE_ERROR_TASK_WINDOW_EXPIRED,
                                              "message": "任务窗口已到期，重放命令未执行"},
                                })
                            continue
                    replayFrame["seq"] = row["seq"]
                    replayFrame["replay"] = True
                    await websocket.send_json(replayFrame)
                continue

            # 最近活动时间：按**节流**落库，不逐条消息写盘（WAL 下也只是少写，但聊天
            # 场景每条都写没有意义）；终态时在 finally 里补最后一次，读数不滞后。
            if time.time() - lastActivityFlush >= protocol.DEVICE_ACTIVITY_FLUSH_SECONDS:
                mobileModule.getDeviceRegistry().recordActivity(pairing_id)
                lastActivityFlush = time.time()

            msg_type = message.get("type", "")

            # B-6 (台账 2026-09-11): chat:send spawn 独立 task，receive 循环
            # 继续读消息——chat:cancel 不再要等流结束才被处理。
            if msg_type == "chat:send":
                if current_chat_task is not None and not current_chat_task.done():
                    # 同一连接同时只允许一条在流回复：流式中新 send 拒绝
                    await ledgerWs.send_json({
                        "type": "error",
                        "code": "chat_busy",
                        "session_id": str(message.get("session_id") or ""),
                        "message": "当前连接已有回复进行中，请等待完成或先取消",
                    })
                    continue
                # 远程驾驶（项 1）：指令先记账——同 command_id 的重复发送
                # 回放原终态（replayed=true），不再产生第二次真实执行。
                command_id = str(message.get("command_id") or "") or uuid.uuid4().hex
                priorFrame = ledgerWs.commandPriorFrame(command_id, "chat:send", message)
                if priorFrame is not None:
                    await websocket.send_json(priorFrame)
                    continue
                ledgerWs.markCommandStart()
                current_chat_task = asyncio.create_task(
                    mobileModule._run_chat_stream(ledgerWs, message, user_id)
                )
                current_chat_sid = message.get("session_id", "")
                mobileModule._chat_tasks.add(current_chat_task)

                def _settleCommandFromTask(_task, _proxy=ledgerWs, _cid=command_id):
                    outcome = _proxy.commandOutcomeFrame()
                    if outcome is not None:
                        _proxy.settleCommand(_cid, outcome)

                current_chat_task.add_done_callback(_settleCommandFromTask)
                current_chat_task.add_done_callback(mobileModule._chat_tasks.discard)
                continue

            # B-6: 中途取消 = 复用 #3 取消标记 + 立即 cancel 在流 task
            if msg_type == "chat:cancel":
                sid = message.get("session_id", "")
                if (
                    sid
                    and current_chat_task is not None
                    and not current_chat_task.done()
                    and sid == current_chat_sid
                ):
                    current_chat_task.cancel()
                await mobileModule._handle_chat_cancel(ledgerWs, message)
                continue

            # 移动端对齐 PC 对话页：模型列表/上下文面板/产出物内容经 WS 代理
            # （/v1/models、/v1/context/*、/v1/artifacts/* 是 JWT 面，WS 凭证不可直调）
            if msg_type == "model:list":
                await mobileModule._handle_model_list(ledgerWs, user_id)
                continue
            if msg_type == "context:composition":
                await mobileModule._handle_context_composition(ledgerWs, message, user_id)
                continue
            if msg_type == "artifact:get":
                await mobileModule._handle_artifact_content(ledgerWs, message, user_id)
                continue

            # 设备桥帧族（2026-11-23 计划 B1/B2）：手机 → 后端
            if msg_type == protocol.FRAME_DEVICE_HELLO:
                await mobileModule._handle_device_hello(pairing_id, message, ledgerWs)
                continue
            if msg_type == protocol.FRAME_DEVICE_RESULT:
                # 回执唤醒等待中的工具协程；无在等命令（迟到回执）由路由器
                # 诚实返回 False，这里不再回帧（避免与超时终态双重收敛）。
                from neurova.device_bridge.router import getDeviceBridgeRouter

                getDeviceBridgeRouter().onResult(pairing_id, message)
                continue
            if msg_type == protocol.FRAME_DEVICE_EVENT:
                # 通知/事件上报（A5 推送路径）：按设备落 JSONL 账本（旁路数据面，
                # 失败只告警不影响 WS 主循环）；记忆沉淀（D6）另案。
                from neurova.device_bridge import notification_ingest

                notification_ingest.recordDeviceEvents(
                    pairing_id, user_id, message.get("items"))
                continue

            # 分发消息到处理函数
            await mobileModule._handle_ws_message(ledgerWs, message, user_id, pairing_id)

    except WebSocketDisconnect:
        logger.info("WebSocket disconnected: %s", connection_id)
    except Exception as e:
        # exc_info：此前只记 %s 消息，KeyError 这类无消息内容的异常（如
        # "No item with that key"）事后完全无法定位——诚实报错要带栈。
        logger.error("WebSocket error: %s", e, exc_info=True)
    finally:
        # B-6: 连接断开 → 收尸在流 task（wrapper 补发 chat:cancelled）
        # B7 例外：设备桥审批等待中的任务**不取消**——审批通过后命令经离线
        # 入队 → 回连重投递照常执行，取消会让审批单成孤儿。
        from neurova.device_bridge.governance import hasInFlightApproval

        if (current_chat_task is not None and not current_chat_task.done()
                and not hasInFlightApproval(user_id)):
            current_chat_task.cancel()
        # 清理连接：`mobileModule._ws_connections` 弹出即"不再在线"——在线读数是叠出来的，
        # 没有第二处 `is_online` 需要回写（原实现两处写同一件事，正是漂移的温床）。
        manager.disconnect(connection_id, user_id)
        if mobileModule._ws_connections.get(pairing_id) is websocket:
            mobileModule._ws_connections.pop(pairing_id, None)
        mobileModule.getDeviceRegistry().recordActivity(pairing_id)
        # D3：订阅是连接级内存态（账本单源语义"断线重连由客户端重新订阅"）——
        # 连接关闭即注销；未登记过的设备此处是空操作，行为不变。
        if wsLedger.currentEpoch(pairing_id) == connEpoch:
            wsLedger.unsubscribe(pairing_id)
            # 显式任务窗口随连接解除，重连必须由用户动作重新开始，绝不自动续权。
            currentWindow = wsLedger.taskWindow(pairing_id, epoch=connEpoch)
            if currentWindow is not None:
                wsLedger.endTaskWindow(
                    pairing_id, str(currentWindow["task_id"]), epoch=connEpoch)
        # 设备桥：在线登记同步注销（registry 是 online 的唯一判定处）
        from neurova.device_bridge.registry import getDeviceBridgeRegistry

        getDeviceBridgeRegistry().unregister(pairing_id, expected=ledgerWs)
        # seq 单写者收口：普通连接立即清空；审批跨断点的在流任务仍要发送，
        # 必须等它真正收敛后再关写者，否则会把既有离线入队链路提前掐断。
        if current_chat_task is not None and not current_chat_task.done():
            async def _closeWriterAfterChat():
                try:
                    await current_chat_task
                except asyncio.CancelledError:
                    logger.debug("移动 WS 流任务收尾已取消，继续关闭写者")
                except Exception as exc:  # 任务自身已负责错误帧，这里只收尾
                    logger.debug("移动 WS 在流任务收尾异常: %s", exc)
                await ledgerWs.close()

            closeTask = asyncio.create_task(
                _closeWriterAfterChat(), name=f"mobile-ws-close-{connection_id}"
            )
            mobileModule._chat_tasks.add(closeTask)
            closeTask.add_done_callback(mobileModule._chat_tasks.discard)
        else:
            await ledgerWs.close()
