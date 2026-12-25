# -*- coding: utf-8 -*-
"""``device_*`` 工具的统一执行入口（ToolExecutor 的十个薄委托都落到这里）。

职责：工具名 → 能力动作归一、参数校验（fail-closed，缺参/越权 scheme 拒绝）、
从身份通道取 user_id（``get_request_user_id``——移动 WS chat 链路在
``_handle_chat_send`` 已写入；不在这里造第二条身份通道），然后交给路由器。
本模块不做风险审批（P1 治理卡接线），也不直接碰 WS。
"""
from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from neurova.core.identity_context import get_request_user_id
from neurova.core.logger import get_logger
from neurova.device_bridge.router import getDeviceBridgeRouter

logger = get_logger(__name__)

__all__ = ["TOOL_ACTIONS", "executeDeviceTool"]

#: 工具名 → 能力词表动作（词表单源在 tunnel/protocol.DEVICE_CAPABILITIES；
#: 这里的每个动作都必须是词表成员——由 tests/unit/device_bridge 钉住）。
TOOL_ACTIONS: Dict[str, str] = {
    "device_open_url": "open_url",
    "device_open_app": "open_app",
    "device_clipboard_read": "clipboard_read",
    "device_clipboard_write": "clipboard_write",
    "device_app_list": "app_list",
    "device_env": "device_env",
    "device_notification_read": "notification_read",
    "device_screen_observe": "screen_observe",
    "device_screen_gesture": "screen_gesture",
    "device_screen_capture": "screen_capture",
}

_SCREEN_GESTURE_OPS = frozenset({
    "tap", "long_click", "swipe", "type", "back", "click_ref", "set_text",
})
def _coordinate(params: Dict[str, Any], key: str) -> Optional[float]:
    value = params.get(key)
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _refused(action: str, refusal_code: str, message: str,
             escalation: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    from neurova.computer_use.action_result import refused as actionRefused
    from neurova.computer_use.action_result import attach

    return attach(
        {"success": False, "action": action,
         "error": {"code": refusal_code, "message": message}},
        actionRefused("device", refusal_code, escalation=escalation))


def _buildPayload(toolName: str, params: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """参数归一与校验。返回 ``(payload, refusalResult)``：合法二选一。"""
    params = params or {}
    if toolName == "device_open_url":
        url = str(params.get("url") or "").strip()
        # P0 只放行 http/https：自定义 scheme（weixin:// 等）涉及应用唤起面，
        # 留给 device_open_app / P1 治理，不放这里开口子。
        if not url.lower().startswith(("http://", "https://")):
            return None, _refused("open_url", "missing_params",
                                  "url 必须是 http/https 地址")
        return {"url": url}, None
    if toolName == "device_clipboard_write":
        text = params.get("text")
        if not isinstance(text, str) or not text:
            return None, _refused("clipboard_write", "missing_params",
                                  "text 必须是非空字符串")
        return {"text": text}, None
    if toolName == "device_notification_read":
        limit = params.get("limit", 10)
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = 10
        return {"limit": max(1, min(limit, 50))}, None
    if toolName == "device_open_app":
        app = str(params.get("app") or "").strip()
        if not app:
            return None, _refused("open_app", "missing_params",
                                  "app 必须是应用名或包名")
        return {"app": app}, None
    if toolName in ("device_screen_observe", "device_screen_capture"):
        return {}, None
    if toolName == "device_screen_gesture":
        op = str(params.get("op") or "").strip()
        if op not in _SCREEN_GESTURE_OPS:
            return None, _refused(
                "screen_gesture", "missing_params",
                f"op 必须为 {sorted(_SCREEN_GESTURE_OPS)} 之一，得到 {op!r}")
        payload: Dict[str, Any] = {"op": op}
        if op in ("tap", "long_click"):
            x, y = _coordinate(params, "x"), _coordinate(params, "y")
            if x is None or y is None:
                return None, _refused("screen_gesture", "missing_params",
                                      f"{op} 缺 x/y 坐标（须为数值）")
            payload.update({"x": x, "y": y})
        elif op == "swipe":
            coords = {key: _coordinate(params, key) for key in ("x1", "y1", "x2", "y2")}
            if any(value is None for value in coords.values()):
                return None, _refused("screen_gesture", "missing_params",
                                      "swipe 缺 x1/y1/x2/y2（须为数值）")
            payload.update(coords)
        elif op == "type":
            text = str(params.get("text") or "")
            if not text:
                return None, _refused("screen_gesture", "missing_params",
                                      "type 缺 text")
            payload["text"] = text
        elif op == "click_ref":
            ref = str(params.get("ref") or "").strip()
            if not ref:
                return None, _refused("screen_gesture", "missing_params",
                                      "click_ref 缺 ref")
            payload["ref"] = ref
        elif op == "set_text":
            ref = str(params.get("ref") or "").strip()
            text = str(params.get("text") or "")
            if not ref or not text:
                return None, _refused("screen_gesture", "missing_params",
                                      "set_text 缺 ref/text")
            payload.update({"ref": ref, "text": text})
        # back 无参数
        return payload, None
    # clipboard_read / app_list / device_env 无参数
    return {}, None


async def executeDeviceTool(toolName: str, params: Dict[str, Any]) -> Dict[str, Any]:
    """ToolExecutor → 设备桥的唯一入口（十个 device_* 工具的薄委托目标）。"""
    action = TOOL_ACTIONS.get(toolName)
    if action is None:
        # 内部契约错误（分派表只放行十个名字）；显式抛错不静默
        raise ValueError(f"未知设备桥工具: {toolName!r}")
    from neurova.computer_use import desktop_pause

    if desktop_pause.currentPaused():
        return _refused(action, "desktop_paused", "用户已暂停 Agent 控制；恢复后再试")
    payload, refusal = _buildPayload(toolName, params)
    if refusal is not None:
        return refusal
    userId = get_request_user_id()
    if not userId:
        return _refused(action, "permission_required",
                        "当前上下文没有请求身份，无法定位属主设备",
                        escalation={"reason": "missing_request_identity"})
    taskId = str(params.get("task_id") or "").strip()
    return await getDeviceBridgeRouter().execute(
        user_id=userId, action=action, payload=payload, task_id=taskId)
