"""远程桌面后端

RemoteComputerUseManager 与本地 ComputerUseManager 同方法面（duck-type），但把
动作代理到来宾 neurova-guest-agent（经 GuestAgentClient）。宿主侧统一附加
ActionResult（route=remote / delivery=background）——远程是隔离机，天然不抢用户
真机焦点，"非侵入"在此档自动成立（立项书 §5 要点 1）。

RA-5/RA-6：动作回执携带 ACK（status/ack_seq），`remoteActionOutcome` 按 ACK 映射
ActionResult；`input_available/uia_available` 从 `/capabilities` 真探（旧来宾缺
能力广告时按兼容全开）。
"""

from __future__ import annotations

import asyncio
import base64
from contextlib import contextmanager
from typing import Any, Dict, Iterator, Optional, Tuple

from neurova.core.logger import get_logger
from neurova.computer_use.input_defaults import (
    DEFAULT_DRAG_DURATION_SECONDS,
    DEFAULT_KEY_INTERVAL_SECONDS,
    DEFAULT_TYPE_INTERVAL_SECONDS,
    resolveInputPacing,
)

logger = get_logger(__name__)

_ALL_SCOPES = ("screenshot", "input", "shell", "clipboard")

_ACK_REFUSAL_CODES = {
    "rejected_paused": "desktop_paused",
    "rejected_permission": "permission_required",
    "unsupported": "unsupported_method",
}


class RemoteComputerUseManager:
    """来宾桌面动作代理（控制面 HTTP，与显示协议无关）。"""

    def __init__(self, client: Any, session_id: str = ""):
        self._client = client
        self.session_id = session_id
        # P3-9：来宾屏幕元数据缓存（屏幕几何不会轮次变化，一次真取即可）
        self._screen_metadata_cache: Optional[Dict[str, Any]] = None
        # RA-5：最近一次动作 ACK（宿主据 status/ack_seq 映射 ActionResult）
        self.lastActionAck: Dict[str, Any] = {}
        self.lastActionStatus: str = ""
        self._capabilitiesCache: Optional[Dict[str, Any]] = None

    def _call(self, kind: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        out = self._client.action(kind, params or {})
        outDict = out if isinstance(out, dict) else {}
        self.lastActionAck = dict(outDict)
        self.lastActionStatus = str(outDict.get("status") or "")
        return outDict

    # ── 与本地 manager 同面的动作 ──────────────────────────────

    def screenshot(
        self,
        region: Any = None,
        all_screens: bool = False,
    ) -> Optional[bytes]:
        params: Dict[str, Any] = {}
        if region is not None:
            if isinstance(region, dict):
                params["region"] = [
                    region.get("x"), region.get("y"),
                    region.get("width"), region.get("height"),
                ]
            elif isinstance(region, (list, tuple)):
                params["region"] = [int(v) for v in region]
            else:
                params["region"] = region
        out = self._call("screenshot", params)
        if out.get("png_b64"):
            return base64.b64decode(out["png_b64"])
        return None

    def click_screenshot_point(self, x: Any, y: Any, button: str = "left") -> bool:
        out = self._call("click", {"x": x, "y": y, "button": button})
        return bool(out.get("success"))

    def type_text(self, text: str, interval: float = DEFAULT_TYPE_INTERVAL_SECONDS) -> bool:
        if interval is None:
            interval = resolveInputPacing().type_interval_seconds
        return bool(self._call("type", {"text": text, "interval": interval}).get("success"))

    def scroll(self, x: Any, y: Any, vertical: int, horizontal: int = 0) -> bool:
        out = self._call("scroll", {"x": x, "y": y, "scroll_x": horizontal, "scroll_y": vertical})
        return bool(out.get("success"))

    def snapshot(
        self,
        window_title=None,
        max_nodes=None,
        max_depth=None,
        root_index=None,
        root_runtime_id=None,
        skeleton=False,
        surface_hwnd=None,
    ) -> Dict[str, Any]:
        # 与本地 DesktopUIAManager.snapshot 同签名（wire kind 仍为 dom_snapshot）
        return self._call("dom_snapshot", {
            "window_title": window_title, "max_nodes": max_nodes, "max_depth": max_depth,
            "root_index": root_index, "root_runtime_id": root_runtime_id,
            "skeleton": skeleton, "surface_hwnd": surface_hwnd,
        })

    def click_element(self, index=None, runtime_id=None, window_title=None, button="left",
                      generation=None, surface_hwnd=None) -> Dict[str, Any]:
        return self._call("click_element", {
            "index": index, "runtime_id": runtime_id, "window_title": window_title,
            "button": button, "generation": generation, "surface_hwnd": surface_hwnd,
        })

    def set_value(self, value, index=None, runtime_id=None, window_title=None,
                  generation=None, surface_hwnd=None) -> Dict[str, Any]:
        return self._call("set_value", {
            "value": value, "index": index, "runtime_id": runtime_id,
            "window_title": window_title, "generation": generation,
            "surface_hwnd": surface_hwnd,
        })

    def wait_surface(self, kind, window_title=None, pid=None, timeout_ms=5000) -> Dict[str, Any]:
        """等待来宾桌面 surface（与本地 DesktopUIAManager.wait_surface 同签名）"""
        return self._call("wait_surface", {
            "kind": kind, "window_title": window_title, "pid": pid, "timeout_ms": timeout_ms,
        })

    def list_windows(self, limit: int = 50) -> Dict[str, Any]:
        """枚举来宾桌面顶层窗口（与本地 DesktopUIAManager.list_windows 同签名）"""
        return self._call("list_windows", {"limit": limit})

    def press_key(self, key: str, repeat: int = 1, interval: float = DEFAULT_KEY_INTERVAL_SECONDS) -> bool:
        if interval is None:
            interval = resolveInputPacing().key_interval_seconds
        return bool(self._call(
            "key", {"key": key, "repeat": repeat, "interval": interval}
        ).get("success"))

    def paste_text(self, text: str) -> bool:
        return bool(self._call("paste", {"text": text}).get("success"))

    def drag(self, start_x: Any, start_y: Any, end_x: Any, end_y: Any,
             duration: float = DEFAULT_DRAG_DURATION_SECONDS, button: str = "left") -> bool:
        if duration is None:
            duration = resolveInputPacing().drag_duration_seconds
        return bool(self._call("drag", {
            "start_x": start_x, "start_y": start_y, "end_x": end_x, "end_y": end_y,
            "duration": duration, "button": button,
        }).get("success"))

    def launch_app(self, name: Any = None, executable: Any = None,
                   args: Any = None, cwd: Any = None) -> Dict[str, Any]:
        params: Dict[str, Any] = {"args": list(args or [])}
        if name:
            params["name"] = str(name)
        if executable:
            params["executable"] = str(executable)
        if cwd:
            params["cwd"] = str(cwd)
        return self._call("launch_app", params)

    def window_control(self, action: str, hwnd: int,
                       rect: Optional[Tuple[int, int, int, int]] = None) -> Dict[str, Any]:
        params: Dict[str, Any] = {"action": str(action or ""), "hwnd": int(hwnd)}
        if rect is not None:
            params["rect"] = [int(v) for v in rect]
        return self._call("window_control", params)

    # ── 补全 manager duck-type 面（§3.3-1）：shell / 剪贴板 / 屏幕度量 ──

    async def shell(
        self,
        command: str,
        timeout: int = 30,
        runtime_type: str = "local",
        cwd: Optional[str] = None,
        env: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"command": command, "timeout": int(timeout or 30)}
        if cwd:
            payload["workdir"] = str(cwd)
        out = await asyncio.to_thread(self._call, "shell", payload)
        if not isinstance(out, dict):
            return {"returncode": -1, "stdout": "", "stderr": "", "error": "guest agent 返回格式异常"}
        return out

    def _getClipboardText(self) -> str:
        out = self._call("clipboard_get", {})
        return str(out.get("text") or "") if out.get("success") else ""

    def _setClipboardText(self, text: str) -> bool:
        out = self._call("clipboard_set", {"text": str(text)})
        return bool(out.get("success"))

    def _get_virtual_screen_metrics(self) -> Optional[Tuple[int, int, int, int]]:
        """来宾虚拟屏 (origin_x, origin_y, width, height)（截图坐标空间）。"""
        meta = self.screen_metadata()
        if not isinstance(meta, dict):
            return None
        origin = meta.get("virtual_origin") or (0, 0)
        pixels = meta.get("pixel_size") or meta.get("screen_size") or ()
        try:
            if len(pixels) < 2 or len(origin) < 2:
                return None
            return (int(origin[0]), int(origin[1]), int(pixels[0]), int(pixels[1]))
        except (TypeError, ValueError):
            return None

    # ── 能力声明（RA-6 真探：从被控端能力广告读取，旧来宾兼容全开）─────

    def capabilities(self, force: bool = False) -> Dict[str, Any]:
        if not force and self._capabilitiesCache is not None:
            return dict(self._capabilitiesCache)
        getter = getattr(self._client, "capabilities", None)
        data = None
        if callable(getter):
            try:
                data = getter()
            except Exception:  # noqa: BLE001 - 能力广告失败按旧来宾兼容
                data = None
        if (
            not isinstance(data, dict)
            or data.get("success") is False
            or not isinstance(data.get("scopes"), dict)
        ):
            data = {
                "success": True,
                "legacy": True,
                "scopes": {scope: True for scope in _ALL_SCOPES},
                "missing_permissions_hint": [],
            }
        self._capabilitiesCache = dict(data)
        return dict(data)

    def input_available(self) -> bool:
        scopes = self.capabilities().get("scopes") or {}
        return bool(scopes.get("input", True))

    def uia_available(self) -> bool:
        scopes = self.capabilities().get("scopes") or {}
        return bool(scopes.get("screenshot", True))

    def screen_metadata(self, force_refresh: bool = False) -> Optional[Dict[str, Any]]:
        """来宾屏幕元数据（P3-9）：经 guest agent 真取并缓存，失败诚实回 None。

        此前恒返 None → 远程坐标链退化为恒等（RDP 150% 缩放下 LLM 的截图像素
        坐标直接当屏幕坐标用，点击错位）。元数据由 guest 端同源
        `compute_screen_metadata` 产出，宿主侧不做第二份换算。
        """
        if force_refresh:
            self._screen_metadata_cache = None
        if self._screen_metadata_cache is not None:
            return self._screen_metadata_cache
        out = self._call("screen_metadata", {})
        meta = out.get("metadata") if isinstance(out, dict) and out.get("success") else None
        if isinstance(meta, dict) and meta:
            self._screen_metadata_cache = meta
            return meta
        return None


def remoteActionOutcome(remote: Any) -> Optional[Dict[str, Any]]:
    """按被控端 ACK 映射 ActionResult（RA-5）；老来宾缺 status 返回 None 走存量语义。"""
    from neurova.computer_use import action_result as _ar

    ack = getattr(remote, "lastActionAck", None)
    if not isinstance(ack, dict) or not ack.get("status"):
        return None
    status = str(ack.get("status") or "")
    success = ack.get("success") is True
    if status in _ACK_REFUSAL_CODES:
        return _ar.refused("remote", _ACK_REFUSAL_CODES[status])
    if status == "applied":
        if success:
            return _ar.confirmed("remote", "background", ["delivery_ack"])
        return _ar.suspected_noop("remote", "background")
    if status == "failed":
        if success:
            return _ar.confirmed("remote", "background", ["delivery_ack"])
        return _ar.refused("remote", "backend_error")
    return None


def attach_remote_action_result(result: Dict[str, Any], *, confirmed: bool) -> Dict[str, Any]:
    """宿主侧为远程动作附加 ActionResult：route=remote、delivery=background。

    confirmed→confirmed 档（来宾回执）；否则 suspected_noop（诚实档）。
    """
    from neurova.computer_use import action_result as _ar

    if confirmed:
        _ar.attach(result, _ar.confirmed("remote", "background", ["delivery_ack"]))
    else:
        _ar.attach(result, _ar.suspected_noop("remote", "background"))
    return result


def _tenantForOwner(user_id: str) -> str:
    """属主租户解析（W1a guest 端点登记用）：转交租户单源（A03-01 id→username）。

    解析失败回落 default（与全仓租户缺省同源，不另造第二套口径）；
    user_id 为空（调用链无可信身份）回空串——客户端据此跳过登记，不臆造租户。
    """
    owner = str(user_id or "").strip()
    if not owner:
        return ""
    try:
        from neurova.auth.user_group_model import resolveDepartmentByUserId

        return str((resolveDepartmentByUserId(owner) or {}).get("tenant_id") or "default")
    except Exception:  # noqa: BLE001 - 租户解析失败不阻断桌面领用
        return "default"


@contextmanager
def use_remote_session(pool: Any, user_id: str) -> Iterator[RemoteComputerUseManager]:
    """闭环胶水：从会话池领用一个来宾桌面 → 绑定为当前上下文的活动远程桌面
    （此后 computer_* 动作经 get_computer_use_manager()/_desktop_uia() 自动路由到来宾）
    → 退出时解绑并归还池。

    这是 RS 平面"任务→隔离桌面"的编排入口；生产触发（无人值守/高风险任务何时走
    远程）由上层策略决定，本函数保证组件间可组合、可测、异常必归还。
    """
    from neurova.computer_use import bind_remote_desktop, unbind_remote_desktop
    from neurova.guest_agent.client import GuestAgentClient

    session = pool.claim(user_id)
    try:
        client = GuestAgentClient(session.base_url, token=session.token,
                                  ownerId=user_id, tenantId=_tenantForOwner(user_id))
        manager = RemoteComputerUseManager(client, session_id=session.session_id)
        session.manager = manager
        token = bind_remote_desktop(manager)
        try:
            yield manager
        finally:
            unbind_remote_desktop(token)
            client.close()
    finally:
        pool.release(session.session_id)
