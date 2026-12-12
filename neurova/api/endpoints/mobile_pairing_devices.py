# -*- coding: utf-8 -*-
"""mobile 设备注册/订阅消息处理（批次 5 Phase 4：设备域从 mobile_pairing.py 迁出）。

迁出四个设备域处理件：`_scopeKeyAdmissible`（键控订阅归属）、
`_handle_device_hello`（能力快照/在线登记/离线命令重投）、
`_handle_device_task`（任务窗口 start/renew/end/cancel）、
`_handle_scope_change`（scope 变更登记）。

路由与 WS 主循环仍在 `mobile_pairing.py`，本模块只承载实现；门面再导出同名
符号，历史 `mobile_pairing._xxx` 引用与 monkeypatch 路径不破。

`getDeviceRegistry` 经门面模块惰性读取（`mobile_pairing.getDeviceRegistry()`）：
测试按 `monkeypatch.setattr(mobile_pairing, "getDeviceRegistry", ...)` 注入替身，
从本模块直接绑定会把那条既有缝绕开。其余依赖（设备桥/账本/scope 解析）
保持原实现里的惰性 import。
"""

from __future__ import annotations

import time
from typing import Any, Optional

from neurova.core.logger import get_logger
from neurova.tunnel import protocol

logger = get_logger(__name__)


def _scopeKeyAdmissible(wsLedger, pairing_id: str, scope: Any) -> bool:
    """D3 越权防线：键控订阅范围（session/thread）的 scope_key 必须确实属于
    当前配对设备——判定依据是**本设备账本留存帧**里出现过该归属键
    （session_id / thread_id）。账本本就按 pairing_id 隔离，这里再挡一层
    "拿别处会话/线程键来订阅"的请求：不符即拒（403 形态），且不泄露任何
    他设备/他会话的存在性。global 无键，恒可订阅。

    用显式 scope 元组扫描（不回落已登记订阅，避免旧订阅遮蔽本次判定）；
    已被保留窗口老化出去的键视同不存在——反正其帧已不可重放。
    """
    if scope.isGlobal:
        return True
    return len(wsLedger.replaySince(pairing_id, 0, scope=(scope.scope, scope.scope_key))) > 0


async def _handle_device_hello(pairing_id: str, message: dict, ledgerWs) -> None:
    """``device:hello``：能力快照落库（词表 fail-closed）+ 在线登记刷新 + 回执。

    未知能力**整帧拒绝**（unknown_capabilities），不做静默过滤——静默过滤会让
    端上以为能力已申报、后端目录却缺项，两端各说各话（教义第 2 条：报错要么
    根修要么诚实暴露）。
    """
    from neurova.api.endpoints import mobile_pairing as mobileModule
    from neurova.device_bridge.registry import getDeviceBridgeRegistry

    requested = message.get("capabilities")
    if not isinstance(requested, list):
        requested = []
    unknown = [str(c) for c in requested if str(c) not in protocol.DEVICE_CAPABILITIES]
    if unknown:
        await ledgerWs.send_json({
            "type": "error",
            "code": protocol.DEVICE_ERROR_UNKNOWN_CAPABILITY,
            "message": "device:hello 宣称了未知能力: " + ", ".join(unknown),
            "unknown_capabilities": unknown,
        })
        return
    accepted = [str(c) for c in requested]
    platform = str(message.get("platform") or "")
    try:
        protocolVersion = int(message.get("protocol_version") or 0)
    except (TypeError, ValueError):
        protocolVersion = 0
    appState = str(message.get("app_state") or "")

    updated = mobileModule.getDeviceRegistry().recordHello(
        pairing_id, platform=platform, protocolVersion=protocolVersion,
        capabilities=accepted, appState=appState)
    if updated is None:
        await ledgerWs.send_json({
            "type": "error", "code": "device_deregistered",
            "message": "设备已不在册，hello 被拒绝",
        })
        return
    getDeviceBridgeRegistry().updateHello(
        pairing_id, platform=platform, capabilities=accepted,
        appState=appState, protocolVersion=protocolVersion)
    await ledgerWs.send_json({
        "type": protocol.FRAME_DEVICE_HELLO_OK,
        "accepted_capabilities": accepted,
        "app_state": appState,
        "timestamp": time.time(),
    })
    # B7 离线入队命令的重投递：设备回连（hello）即补发仍在 running 的遥控命令。
    # 账本按 (pairing_id, command_id) 幂等、端上按 command_id 去重——重发只换
    # 新 seq，不会二次执行；已收敛的命令不在 running 集，天然不重发。
    from neurova.api.mobile_ws_ledger import getMobileWsLedger

    ledger = getMobileWsLedger()
    for pendingFrame in ledger.runningCommands(pairing_id):
        taskId = str(pendingFrame.get("task_id") or "")
        if ledger.taskWindow(pairing_id, taskId) is None:
            ledger.settleRunningCommand(str(pendingFrame.get("command_id") or ""), pairing_id, {
                "type": protocol.FRAME_DEVICE_RESULT,
                "command_id": str(pendingFrame.get("command_id") or ""),
                "status": "error",
                "error": {"code": protocol.DEVICE_ERROR_TASK_WINDOW_EXPIRED,
                          "message": "任务窗口已到期，离线命令未执行"},
            })
            continue
        await ledgerWs.send_json(pendingFrame)


async def _handle_device_task(pairing_id: str, message: dict, ledgerWs,
                              epoch: Optional[int] = None) -> None:
    """显式任务窗口：start/renew/end/cancel 均以 task_id 为归属，单任务互斥。"""
    from neurova.api.mobile_ws_ledger import getMobileWsLedger

    action = str(message.get("action") or "")
    taskId = str(message.get("task_id") or "")
    ledger = getMobileWsLedger()
    try:
        if action == "start":
            window = ledger.startTaskWindow(
                pairing_id, taskId, app_state=str(message.get("app_state") or "foreground"),
                epoch=epoch or 0)
        elif action == "renew":
            window = ledger.renewTaskWindow(
                pairing_id, taskId, app_state=str(message.get("app_state") or "foreground"),
                epoch=epoch)
        elif action in ("end", "cancel"):
            if not ledger.endTaskWindow(pairing_id, taskId, epoch=epoch):
                raise ValueError("task_window_mismatch")
            window = {"task_id": taskId, "expires_at": 0.0}
        else:
            raise ValueError("invalid_task_action")
    except ValueError as exc:
        await ledgerWs.send_json({
            "type": protocol.FRAME_DEVICE_TASK,
            "action": action, "task_id": taskId, "status": "error",
            "code": str(exc), "message": str(exc),
        })
        return
    await ledgerWs.send_json({
        "type": protocol.FRAME_DEVICE_TASK,
        "action": action, "task_id": taskId,
        "status": "ended" if action in ("end", "cancel") else "active",
        "expires_at": window["expires_at"],
    })


async def _handle_scope_change(pairing_id: str, message: dict, wsLedger, websocket) -> bool:
    """scope 变更即时登记；返回 False 表示已发出诚实拒绝，调用方应继续收帧。"""
    from neurova.api.connection_runtime import parseSubscriptionScope

    try:
        scope = parseSubscriptionScope(message.get("scope"), str(message.get("scope_key") or ""))
    except ValueError as exc:
        await websocket.send_json({
            "type": "error", "code": "invalid_scope", "status": 400,
            "session_id": str(message.get("session_id") or ""), "message": str(exc),
        })
        return False
    if not _scopeKeyAdmissible(wsLedger, pairing_id, scope):
        await websocket.send_json({
            "type": "error", "code": "scope_forbidden", "status": 403,
            "session_id": str(message.get("session_id") or ""),
            "message": "订阅范围与当前设备归属不符，已拒绝",
        })
        return False
    wsLedger.subscribe(pairing_id, scope.scope, scope.scope_key)
    return True
