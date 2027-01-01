"""桌面 UIA 语义层

给桌面端补齐与浏览器侧对等的"观察后行动"契约：
- snapshot：枚举前台（或指定标题）窗口的 UIA 控件树，带 index/runtime_id/generation
  与观察预算（max_nodes/max_depth）
- click_element：五级递降链，语义动作优先、全局输入必须 env 门控——
    Invoke → Toggle → ExpandCollapse → LegacyIAccessible.DoDefaultAction
    → PostMessage 直投（app_post，不抢焦点）
    → 全局输入投递（pyautogui；仅 NEUROVA_ALLOW_GLOBAL_INPUT=1，会动真实光标、抢前台）
- set_value：UIA ValuePattern 优先（可读回 → value_readback 证据）→ 门控键入兜底

所有动作结果携带 ActionResult 封闭契约（action_result.py）；拒绝码词表与浏览器侧共用。
三平台：本模块的 manager 按 `platform.currentBackendAvailability()` 选后端
（Windows UiautomationBackend / macOS MacAccessibilityBackend / Linux AtspiBackend），
route 词也随平台取 uia / accessibility / atspi。
"""

import os
import threading
import time
import typing
from typing import Any, Dict, Optional, Tuple

from neurova.core.logger import get_logger
from neurova.computer_use import action_result as ar
from neurova.computer_use import platform as cu_platform
from neurova.computer_use.accessibility_base import (
    PASSWORD_REDACTED,
    maskPasswordElement,
)
from neurova.computer_use.input_pacing import loadPyAutoGUI

logger = get_logger(__name__)

GLOBAL_INPUT_ENV = "NEUROVA_ALLOW_GLOBAL_INPUT"

# ── J9：UIA 可靠性旋钮 ────────────────────────────────
UIA_SEARCH_TIMEOUT_ENV = "NEUROVA_CU_UIA_SEARCH_TIMEOUT"
EXCLUDE_PROCESSES_ENV = "NEUROVA_CU_EXCLUDE_PROCESSES"
UIA_SEARCH_TIMEOUT_DEFAULT_S = 2.0
BACKEND_FAIL_REBUILD_THRESHOLD = 5

#: COM 公寓按线程生效：comtypes 只在首次 import 的线程里 CoInitializeEx。
_comApartmentState = threading.local()


def ensureComApartment() -> None:
    """确保当前线程已初始化 COM 公寓（每个线程一次）。

    UIA 客户端（uiautomation 经 comtypes 建的 UIAutomationCore 对象）要求调用线程
    已 CoInitializeEx。comtypes 只在**它首次 import 的线程**里做这件事：后端启动期
    主线程先加载过 comtypes 时，asyncio.to_thread 的工作线程直接调 UIA 会抛
    `[WinError -2147221008] 尚未调用 CoInitialize`（真机 computer_list_windows
    实测）。这里按线程补一次；失败不吞后续调用的如实报错。
    """
    if getattr(_comApartmentState, "ready", False):
        return
    if os.name == "nt":
        try:
            import comtypes

            comtypes.CoInitializeEx()
        except Exception as e:  # noqa: BLE001 - 初始化失败交给后续 UIA 调用如实报错
            logger.debug("COM 公寓初始化失败: %s", e)
    _comApartmentState.ready = True


def excludedProcesses() -> set:
    """进程排除名单（basename，大小写不敏感；空/未设 = 不排除任何进程）。"""
    raw = os.environ.get(EXCLUDE_PROCESSES_ENV, "")
    return {part.strip().casefold() for part in raw.split(",") if part.strip()}


def _processNameByPid(pid: Any) -> Optional[str]:
    """pid → 进程 basename（QueryFullProcessImageNameW；失败/非 Windows → None）。

    只用 Win32 + os，不进目标进程的 accessibility provider（排除判定必须先于
    任何 UIA 调用，否则一个卡死的 provider 会先把快照拖死）。
    """
    if os.name != "nt" or not pid:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return None
        try:
            size = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(1024)
            if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return None
            return os.path.basename(buf.value)
        finally:
            kernel32.CloseHandle(handle)
    except Exception:  # noqa: BLE001 - 进程名不可得按"不排除"处置
        return None


def pidExcluded(pid: Any, nameFn: Any = None) -> bool:
    """pid 是否在排除名单；进程名查不到 → 不排除（不臆造）。"""
    if not pid:
        return False
    excluded = excludedProcesses()
    if not excluded:
        return False
    try:
        name = (nameFn or _processNameByPid)(int(pid))
    except Exception:  # noqa: BLE001
        name = None
    return bool(name) and str(name).strip().casefold() in excluded


def _applyUiaSearchTimeout() -> None:
    """uiautomation 全局搜索超时（默认 2s；env 秒数，非法/非正回默认）。"""
    try:
        import uiautomation as auto

        raw = os.environ.get(UIA_SEARCH_TIMEOUT_ENV, "").strip()
        try:
            seconds = float(raw) if raw else UIA_SEARCH_TIMEOUT_DEFAULT_S
        except ValueError:
            seconds = UIA_SEARCH_TIMEOUT_DEFAULT_S
        if seconds <= 0:
            seconds = UIA_SEARCH_TIMEOUT_DEFAULT_S
        auto.SetGlobalSearchTimeout(seconds)
    except Exception:  # noqa: BLE001 - 库缺失/非 Windows 静默跳过
        logger.debug("UIA search timeout 设置失败（忽略）", exc_info=True)

DEFAULT_MAX_NODES = 400
DEFAULT_MAX_DEPTH = 32

# ── 卡 A：点击效果见证 ────────────────────────────────
# 投递回执（InvokePattern.Invoke 返回）只证明"已发出"，不证明应用做了什么。
# 动作前后各读一次状态，命中任一见证才报 confirmed；读不到就诚实 unverifiable。
# AS-E6：见证等待收窄（旧 0.4/0.1 最坏白等 400ms；现 200ms 内以 40ms 步长复读，
# 动作后仍先立即读一次，命中即零等待返回）。
EFFECT_WITNESS_TIMEOUT_S = 0.2
EFFECT_WITNESS_POLL_S = 0.04

# 聚焦子树轻探预算（wait_element 首探先走 focused subtree，未命中再落全树快照）
FOCUSED_SNAPSHOT_MAX_NODES = 120
FOCUSED_SNAPSHOT_MAX_DEPTH = 12

# ── J6：树元数据 / 词元合并 / 零面积过滤 ─────────────────────
MERGE_WORD_NODES_ENV = "NEUROVA_CU_MERGE_WORD_NODES"
TREE_AREA_FILTER_ENV = "NEUROVA_CU_TREE_AREA_FILTER"

_TOGGLE_STATES = {0: "off", 1: "on", 2: "indeterminate"}
_EXPAND_STATES = {0: "collapsed", 1: "expanded", 2: "partially_expanded"}


def _envOn(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def _actionHint(role: str, patterns: Dict[str, Any]) -> str:
    """role+pattern → 模型最可能的动作（唯一提示，不改变可投性）。"""
    if patterns.get("settable"):
        return "fill"
    if role in ("slider", "spinner"):
        return "slide"
    if patterns.get("togglable"):
        return "toggle"
    if role in ("combobox", "listitem", "tabitem", "radio", "radiobutton"):
        return "select"
    if patterns.get("invokable") or patterns.get("legacy_default"):
        return "click"
    return ""


def _mergeWordNodes(elements: typing.List[Dict[str, Any]]) -> typing.List[Dict[str, Any]]:
    """同线相邻 text 词元合并（CJK 无空格、Latin 加空格；rect 取并集）。

    Electron/Chromium 常把 CJK 每字报成一个 Word 节点；合并后一个文本段
    一个可点节点，降低快照体积。默认由 env opt-in。
    """
    import unicodedata

    def wide(char: str) -> bool:
        return bool(char) and unicodedata.east_asian_width(char) in ("W", "F")

    def rectOf(el: Dict[str, Any]):
        rect = el.get("rect")
        if isinstance(rect, (list, tuple)) and len(rect) == 4:
            return tuple(int(v) for v in rect)
        return None

    merged: typing.List[Dict[str, Any]] = []
    for element in elements:
        if element.get("role") != "text":
            merged.append(element)
            continue
        rect = rectOf(element)
        name = str(element.get("name") or "")
        if rect is None or not name:
            merged.append(element)
            continue
        if merged:
            prev = merged[-1]
            prevRect = rectOf(prev)
            prevName = str(prev.get("name") or "")
            if prev.get("role") == "text" and prevRect is not None and prevName:
                overlap = min(prevRect[1] + prevRect[3], rect[1] + rect[3]) - max(
                    prevRect[1], rect[1]
                )
                height = min(prevRect[3], rect[3])
                gap = rect[0] - (prevRect[0] + prevRect[2])
                sameLine = height > 0 and overlap * 2 >= height
                adjacent = rect[0] >= prevRect[0] and gap <= max(2, max(prevRect[3], rect[3]))
                if sameLine and adjacent:
                    joiner = "" if wide(prevName[-1]) or wide(name[0]) else " "
                    merged[-1] = dict(prev)
                    merged[-1]["name"] = prevName + joiner + name
                    merged[-1]["rect"] = (
                        min(prevRect[0], rect[0]),
                        min(prevRect[1], rect[1]),
                        max(prevRect[0] + prevRect[2], rect[0] + rect[2])
                        - min(prevRect[0], rect[0]),
                        max(prevRect[1] + prevRect[3], rect[1] + rect[3])
                        - min(prevRect[1], rect[1]),
                    )
                    merged[-1]["merged_words"] = int(prev.get("merged_words") or 1) + 1
                    continue
        merged.append(element)
    return merged


def _keepTreeNode(element: Dict[str, Any]) -> bool:
    """零面积且非交互/无名的容器默认剔除；env 可关（J6，默认 on）。"""
    if not _envOn(TREE_AREA_FILTER_ENV, True):
        return True
    rect = element.get("rect")
    if not isinstance(rect, (list, tuple)) or len(rect) != 4:
        return True
    if int(rect[2]) > 0 and int(rect[3]) > 0:
        return True
    if element.get("name"):
        return True
    return any(
        bool(element.get(key))
        for key in ("invokable", "settable", "togglable", "expandable", "legacy_default")
    )

# ── 卡 B：surface（菜单/popover/对话框）────────────────
# 这些是独立顶层窗口，不属于目标窗口的控件树；按 hwnd 寻址才能观察/操作。
SURFACE_KINDS = ("menu", "popover", "dialog", "any")
SURFACE_WAIT_POLL_S = 0.1
SURFACE_WAIT_TIMEOUT_MAX_MS = 25_000

# CLI 跨进程恢复（AD-5 断链修复）：持久化快照不含 COM 句柄，动作前按
# runtime_id 在实时树重解析。预算取高于默认快照的值，覆盖大窗口的深层元素。
RESUME_MAX_NODES = 4000
RESUME_MAX_DEPTH = 64
CLI_SESSION_SCHEMA = 1


def _semanticRoute() -> str:
    """语义动作的 ActionResult route：按当前平台取，不一律报 uia。"""
    platform = cu_platform.desktopPlatform()
    if platform == "macos":
        return "accessibility"
    if platform == "linux":
        return "atspi"
    return "uia"


def _effectWitness(before: Optional[Dict[str, Any]], after: Optional[Dict[str, Any]]) -> Optional[str]:
    """比较动作前后状态，返回见证名；无见证/读数缺失返回 None。

    见证优先级：目标消失 > 值/开关变化 > 焦点移入 > surface 打开 > 窗口关闭。
    """
    if not before or not after:
        return None
    if before.get("alive") is True and after.get("alive") is False:
        return "target_gone"
    beforeValue, afterValue = before.get("value"), after.get("value")
    if beforeValue is not None and afterValue is not None and afterValue != beforeValue:
        return "value_changed"
    beforeToggle, afterToggle = before.get("toggled"), after.get("toggled")
    if beforeToggle is not None and afterToggle is not None and afterToggle != beforeToggle:
        return "toggle_changed"
    if before.get("focused") is False and after.get("focused") is True:
        return "focus_moved"
    beforeWindows, afterWindows = before.get("windows"), after.get("windows")
    if beforeWindows is not None and afterWindows is not None:
        if set(afterWindows) - set(beforeWindows):
            return "surface_opened"
        if set(beforeWindows) - set(afterWindows):
            return "window_closed"
    return None


_WITNESS_EVIDENCE = {
    "value_changed": "value_readback",
    "toggle_changed": "value_readback",
}


def _global_input_enabled() -> bool:
    raw = os.environ.get(GLOBAL_INPUT_ENV, "").strip().lower()
    return raw in ("1", "true", "yes", "on")


def _foregroundPolicyDecision() -> Optional[str]:
    """前台输入裁决（J3）：返回拒绝码；放行/策略未启用/模块异常返回 None。"""
    try:
        from neurova.auth.user_group_model import currentUserTenantId
        from neurova.computer_use.delivery_policy import checkForeground
        from neurova.core.turn_context import get_turn_session_id

        decision = checkForeground(
            str(currentUserTenantId() or ""), get_turn_session_id() or ""
        )
        if decision.get("allowed"):
            return None
        return str(decision.get("code") or "permission_required")
    except Exception:  # noqa: BLE001 - 策略面故障保持存量行为（不开新阻断）
        return None


def _positionCursor(x: int, y: int) -> Tuple[bool, str]:
    """把真实光标移到 (x, y) 并校验 Win32 返回值（J2）。

    UAC 安全桌面/不同输入桌面/前台提权窗口下 SetCursorPos 会被拒绝；若不校验，
    pyautogui 可能在错误位置点击并报成功。失败返回 (False, 原因)，调用方转
    `cursor_unavailable` 拒绝码。
    """
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
        user32.SetCursorPos.restype = wintypes.BOOL
        kernel32.SetLastError(0)
        if not user32.SetCursorPos(int(x), int(y)):
            error = ctypes.GetLastError()
            suffix = f"（WinError={error}）" if error else "（Windows 未提供错误码）"
            return False, (
                f"SetCursorPos({int(x)}, {int(y)}) 被拒绝{suffix}；"
                "检查输入桌面与前台应用是否提权"
            )
        return True, ""
    except Exception as exc:  # noqa: BLE001 - 原生层异常同样按光标不可用
        return False, f"SetCursorPos 异常: {exc}"


def availabilityDetail() -> dict:
    """UIA 可用性（Windows 语义后端）——从 platform 单源派生（AD-6）。

    三平台各自的三态见 `platform.desktopBackendAvailability()`（macOS AX / Linux
    AT-SPI 为预留骨架）；本函数只取 Windows 位。布尔仍由本点派生（T-07）。
    """
    return cu_platform.desktopBackendAvailability()["windows"]


def is_available() -> bool:
    """平台 + 库可用性探测（/status、/doctor 消费；任何环境不抛异常）"""
    return bool(availabilityDetail()["available"])


# 骨架「可交互」判定键。注意不含 legacy_default：真机实测（2026-11-19 Notepad 活体）
# LegacyIAccessible pattern 对几乎一切 UIA 元素可取用（19/19 空名元素全带该位），
# 拿它当交互信号会让骨架折叠率归零；它只留在 _deliver_click 的递降链里当点击路径。
_SKELETON_INTERACTIVE_KEYS = ("invokable", "togglable", "expandable", "settable")

# 卡 C：表格坐标只对暴露对应 pattern 的控件类型探测（uiautomation 按 ControlType
# 生成子类，基类 Control 上没有 GetGridItemPattern/GetGridPattern）。角色取
# `_element_info` 归一化后的 role（ControlTypeName 去 Control 后缀再小写）。
_GRID_ITEM_ROLES = frozenset({"dataitem", "listitem", "text", "table"})
_GRID_CONTAINER_ROLES = frozenset({"table", "datagrid", "list"})


def _skeleton_keep(el: Dict[str, Any]) -> bool:
    """骨架保留判定（AD-4）：结构根 / 有名元素 / 可交互元素留下，其余折叠。"""
    if str(el.get("role")) == "window":
        return True
    if el.get("name"):
        return True
    return any(el.get(k) for k in _SKELETON_INTERACTIVE_KEYS)


class DesktopUIAManager:
    """桌面 UIA 语义会话管理器（按窗口键缓存快照事实 + generation）"""

    _UNSET = object()  # 区分"未传参（自动解析真实后端）"与"显式 None（禁用）"

    def __init__(self, backend: Any = _UNSET):
        if backend is self._UNSET:
            backend = self._create_real_backend()
        self._backend = backend
        self._backendFailStreak = 0
        self._sessions: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.RLock()

    def _noteBackendSuccess(self) -> None:
        """后端调用成功：陈旧计数清零（J9）。"""
        self._backendFailStreak = 0

    def _noteBackendFailure(self) -> None:
        """后端调用异常：连续计数达阈值即重建单例（当前调用仍如实报错）。"""
        self._backendFailStreak += 1
        if self._backendFailStreak < BACKEND_FAIL_REBUILD_THRESHOLD:
            return
        self._backendFailStreak = 0
        try:
            reset_desktop_uia_manager()
            logger.warning("UIA 后端连续 %d 次异常，已触发单例重建（下次调用换新实例）",
                           BACKEND_FAIL_REBUILD_THRESHOLD)
        except Exception:  # noqa: BLE001 - 重建失败不掩盖原始错误
            logger.debug("UIA 后端单例重建失败（忽略）", exc_info=True)

    @staticmethod
    def _create_real_backend() -> Optional[Any]:
        """按平台选后端（Windows UIA / macOS AX / Linux AT-SPI）；不可用返 None。"""
        detail = cu_platform.currentBackendAvailability()
        if not detail.get("available"):
            return None
        platform = cu_platform.desktopPlatform()
        backend = None
        try:
            if platform == "windows":
                from neurova.computer_use.desktop_uia import UiautomationBackend

                backend = UiautomationBackend()
            elif platform == "macos":
                from neurova.computer_use.backends_macos import MacAccessibilityBackend

                backend = MacAccessibilityBackend()
            elif platform == "linux":
                from neurova.computer_use.backends_linux import AtspiBackend

                backend = AtspiBackend()
        except Exception as e:  # noqa: BLE001 - 依赖缺失/权限失败按后端不可用
            logger.warning("桌面语义后端初始化失败（%s）：%s", platform, e)
            return None
        check = getattr(backend, "is_available", None) or getattr(backend, "available", None)
        if backend is not None and callable(check) and check():
            return backend
        return None

    # ── 快照 ──────────────────────────────────────────

    def snapshot(
        self,
        window_title: Optional[str] = None,
        max_nodes: int = DEFAULT_MAX_NODES,
        max_depth: int = DEFAULT_MAX_DEPTH,
        root_index: Optional[int] = None,
        root_runtime_id: Optional[str] = None,
        skeleton: bool = False,
        surface_hwnd: Optional[int] = None,
    ) -> Dict[str, Any]:
        """枚举窗口控件树（观察，无投递语义 → 不带 action_result）。

        root_index/root_runtime_id（AD-3 drill-down）：从已有快照的某元素下钻其子树，
        避免密集树反复全量重枚举。root 必须来自当前会话已有快照（ref 归属 snapshot）；
        下钻结果 index 续接并入缓存（不动既有 index），观察刷新不递增 generation。
        skeleton（AD-4 骨架概览）：折叠无名且不可交互的容器（omitted_count 计数），
        密集树先看骨架再下钻。
        """
        if self._backend is None:
            detail = cu_platform.currentBackendAvailability()
            return self._refused(
                f"桌面语义后端不可用（当前平台={cu_platform.desktopPlatform()}）：{detail['reason']}",
                "unsupported_method",
            )
        max_nodes = max(int(max_nodes or DEFAULT_MAX_NODES), 1)
        max_depth = max(int(max_depth or DEFAULT_MAX_DEPTH), 1)
        with self._lock:
            try:
                if surface_hwnd is None:
                    window = self._backend.get_window(window_title)
                else:
                    window = self._backend.get_window(window_title, surface_hwnd=int(surface_hwnd))
            except Exception as e:  # noqa: BLE001 - 原生后端运行时失效按 backend_error
                return self._refused(f"目标窗口解析失败: {e}", "backend_error")
            if not window:
                target = (
                    f"surface_hwnd={surface_hwnd}" if surface_hwnd is not None
                    else f"window_title={window_title!r}"
                )
                return self._refused(f"未找到目标窗口（{target}，缺省为前台窗口）", "ref_not_found")

            session_key = self.sessionKey(window_title, surface_hwnd=surface_hwnd)
            root_element: Optional[Dict[str, Any]] = None
            if root_index is not None or root_runtime_id is not None:
                session = self._sessions.get(session_key)
                if session is None and not window_title:
                    session = self._sessions.get("__foreground__")
                if session is None:
                    return self._refused(
                        "下钻前须先全量 computer_dom_snapshot（root 元素必须来自已有快照）",
                        "ref_not_found",
                    )
                root_element, err = self._lookup_element(session, root_index, root_runtime_id)
                if err is not None:
                    return err
                window = dict(window)
                window["_control"] = root_element.get("_control")

            try:
                stored_elements, walk_stats = self._backend.walk(window, max_nodes, max_depth)
                self._noteBackendSuccess()
            except Exception as e:
                self._noteBackendFailure()
                return self._refused(f"控件树枚举失败: {e}", "backend_error")
            # J6：零面积装饰容器默认剔除；CJK/Latin 词元合并默认 off（opt-in）。
            stored_elements = [el for el in stored_elements if _keepTreeNode(el)]
            if _envOn(MERGE_WORD_NODES_ENV, False):
                stored_elements = _mergeWordNodes(stored_elements)

            depth_truncated = bool(walk_stats.get("depth_truncated"))
            observed_max_depth = int(walk_stats.get("observed_max_depth", 0))

            if root_element is None:
                public_elements = []
                for i, el in enumerate(stored_elements):
                    el["index"] = i
                    public_elements.append(
                        {k: v for k, v in el.items() if not k.startswith("_")}
                    )
                self._sessions[session_key] = {
                    "generation": self._sessions.get(session_key, {}).get("generation", 1),
                    "window": {k: v for k, v in window.items() if not k.startswith("_")},
                    "elements": stored_elements,
                }
                result = {
                    "success": True,
                    "generation": self._sessions[session_key]["generation"],
                    "window": self._sessions[session_key]["window"],
                    "elements": public_elements,
                    # truncated 升义（AD-2）：节点数或深度任一不完整都算截断
                    "truncated": len(stored_elements) >= max_nodes or depth_truncated,
                    "max_nodes": max_nodes,
                    "max_depth": max_depth,
                }
            else:
                # drill-down：并入缓存（index 续接、runtime_id 去重），返回子树清单
                session = self._sessions[session_key]
                root_element.pop("subtree_truncated", None)  # 子树补齐后解除被切标记
                cached = session["elements"]
                existing_rids = {str(el.get("runtime_id")) for el in cached}
                public_elements = []
                for el in stored_elements:
                    rid = str(el.get("runtime_id"))
                    if rid in existing_rids:
                        for old in cached:
                            if str(old.get("runtime_id")) == rid:
                                public_elements.append(
                                    {k: v for k, v in old.items() if not k.startswith("_")}
                                )
                                break
                        continue
                    el["index"] = len(cached)
                    cached.append(el)
                    existing_rids.add(rid)
                    public_elements.append(
                        {k: v for k, v in el.items() if not k.startswith("_")}
                    )
                result = {
                    "success": True,
                    "generation": session["generation"],
                    "window": {k: v for k, v in window.items() if not k.startswith("_")},
                    "elements": public_elements,
                    "drilled_from": {
                        "index": root_element.get("index"),
                        "runtime_id": root_element.get("runtime_id"),
                    },
                    "truncated": len(stored_elements) >= max_nodes or depth_truncated,
                    "max_nodes": max_nodes,
                    "max_depth": max_depth,
                }
            if depth_truncated:
                result["depth_truncated"] = True
                result["observed_max_depth"] = observed_max_depth
            if surface_hwnd is not None:
                result["surface"] = {
                    "hwnd": int(window.get("hwnd") or 0),
                    "kind": window.get("kind") or "window",
                    "title": str(window.get("title") or ""),
                }
            siblings = self._listSiblingSurfaces(window, exclude_hwnd=window.get("hwnd"))
            if siblings:
                result["surfaces"] = siblings
            if skeleton:
                kept = [e for e in result["elements"] if _skeleton_keep(e)]
                result["omitted_count"] = len(result["elements"]) - len(kept)
                result["elements"] = kept
                result["skeleton"] = True
            return result

    def snapshotFocused(
        self,
        max_nodes: int = FOCUSED_SNAPSHOT_MAX_NODES,
        max_depth: int = FOCUSED_SNAPSHOT_MAX_DEPTH,
    ) -> Optional[Dict[str, Any]]:
        """聚焦子树轻探（AS-E6）：只枚举当前焦点控件子树，不写会话缓存。

        后端不支持（非 Windows/无 walk_focused）或读取失败 → None，调用方回落
        既有全树 `snapshot`；成功返回 {success, elements[index], truncated}。
        """
        if self._backend is None:
            return None
        walkFocused = getattr(self._backend, "walk_focused", None)
        if not callable(walkFocused):
            return None
        max_nodes = max(int(max_nodes or FOCUSED_SNAPSHOT_MAX_NODES), 1)
        max_depth = max(int(max_depth or FOCUSED_SNAPSHOT_MAX_DEPTH), 1)
        try:
            elements, stats = walkFocused(max_nodes, max_depth)
        except Exception as e:  # noqa: BLE001 - 轻探失败回落全树快照
            logger.debug("聚焦子树轻探失败（回落全树）: %s", e)
            return None
        stored = [el for el in (elements or []) if isinstance(el, dict) and _keepTreeNode(el)]
        public_elements: typing.List[Dict[str, Any]] = []
        for i, el in enumerate(stored):
            el["index"] = i
            public_elements.append({k: v for k, v in el.items() if not k.startswith("_")})
        return {
            "success": True,
            "elements": public_elements,
            "truncated": len(stored) >= max_nodes or bool((stats or {}).get("depth_truncated")),
            "max_nodes": max_nodes,
            "max_depth": max_depth,
        }

    def _listSiblingSurfaces(
        self, window: Dict[str, Any], exclude_hwnd: Optional[int] = None
    ) -> typing.List[Dict[str, Any]]:
        """同进程的 surface 清单（菜单/popover/对话框；不含普通窗口与目标自身）。"""
        listFn = getattr(self._backend, "list_surfaces", None)
        if not callable(listFn):
            return []
        try:
            pid = int(window.get("pid") or 0)
        except (TypeError, ValueError):
            pid = 0
        if not pid:
            return []
        try:
            rows = listFn(pid=pid) or []
        except Exception as e:  # noqa: BLE001 - surface 清单是增强面，失败不毁快照
            logger.debug("surface 清单读取失败（按空处置）: %s", e)
            return []
        out: typing.List[Dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            try:
                hwnd = int(row.get("hwnd") or 0)
            except (TypeError, ValueError):
                hwnd = 0
            if exclude_hwnd is not None and hwnd == int(exclude_hwnd):
                continue
            if str(row.get("kind") or "window") == "window":
                continue
            out.append({k: v for k, v in row.items() if not str(k).startswith("_")})
        return out

    # ── 窗口枚举（P2-6）────────────────────────────────

    def list_windows(self, limit: int = 50) -> Dict[str, Any]:
        """枚举桌面顶层窗口（观察，无投递语义 → 不带 action_result）。"""
        if self._backend is None:
            return self._refused(
                "桌面 UIA 层不可用（非 Windows 或缺少 uiautomation）", "unsupported_method"
            )
        try:
            rows = self._backend.list_windows(max(1, int(limit or 50)))
            self._noteBackendSuccess()
        except Exception as e:
            self._noteBackendFailure()
            return self._refused(f"窗口枚举失败: {e}", "backend_error")
        return {"success": True, "count": len(rows), "windows": rows}

    # ── surface 等待（卡片 B）────────────────────────────

    def wait_surface(
        self,
        kind: str,
        window_title: Optional[str] = None,
        pid: Optional[int] = None,
        timeout_ms: int = 5000,
    ) -> Dict[str, Any]:
        """等待目标应用出现指定 surface（menu/popover/dialog/any）。

        UIA 轮询，不做像素差分：菜单打开不一定改变画面（后台应用），像素等待会误判。
        any = 任意非普通窗口的 surface。观察类结果不携带 action_result（除拒绝）。
        """
        if self._backend is None:
            return self._refused("桌面语义后端不可用", "unsupported_method")
        kindText = str(kind or "").strip().lower()
        if kindText not in SURFACE_KINDS:
            return self._refused(
                f"surface kind 词表外: {kindText!r}（允许 {list(SURFACE_KINDS)}）",
                "missing_params",
            )
        listFn = getattr(self._backend, "list_surfaces", None)
        if not callable(listFn):
            return self._refused("当前后端不支持 surface 枚举", "unsupported_method")

        targetPid = pid
        if targetPid is None:
            try:
                window = self._backend.get_window(window_title)
            except Exception:  # noqa: BLE001 - 目标解析失败按未找到处置
                window = None
            if not window:
                return self._refused(
                    f"未找到目标窗口（window_title={window_title!r}）", "ref_not_found"
                )
            targetPid = window.get("pid")
        try:
            targetPid = int(targetPid)
        except (TypeError, ValueError):
            targetPid = 0
        if not targetPid:
            return self._refused("目标进程 pid 不可用，无法等待 surface", "ref_not_found")

        try:
            timeout = int(timeout_ms if timeout_ms is not None else 5000)
        except (TypeError, ValueError):
            timeout = 5000
        timeout = min(max(timeout, 0), SURFACE_WAIT_TIMEOUT_MAX_MS)

        startedAt = time.monotonic()
        lastRows: typing.List[Dict[str, Any]] = []
        while True:
            try:
                rows = listFn(pid=targetPid, kind=kindText) or []
            except Exception as e:  # noqa: BLE001 - 单轮读失败不终止等待，按空轮处置
                logger.debug("wait_surface 轮询失败: %s", e)
                rows = []
            lastRows = [dict(row) for row in rows if isinstance(row, dict)]
            if kindText == "any":
                lastRows = [
                    row for row in lastRows if str(row.get("kind") or "window") != "window"
                ]
            if lastRows:
                return {
                    "success": True,
                    "matched": True,
                    "kind": kindText,
                    "pid": targetPid,
                    "surface": lastRows[0],
                    "waited_ms": int((time.monotonic() - startedAt) * 1000),
                }
            elapsedMs = (time.monotonic() - startedAt) * 1000.0
            if elapsedMs >= timeout:
                return {
                    "success": True,
                    "matched": False,
                    "wait_timed_out": True,
                    "kind": kindText,
                    "pid": targetPid,
                    "surfaces": lastRows,
                    "waited_ms": int(elapsedMs),
                }
            time.sleep(SURFACE_WAIT_POLL_S)

    # ── 点击（五级递降链）──────────────────────────────

    def click_element(
        self,
        index: Optional[int] = None,
        runtime_id: Optional[str] = None,
        window_title: Optional[str] = None,
        button: str = "left",
        generation: Optional[int] = None,
        surface_hwnd: Optional[int] = None,
    ) -> Dict[str, Any]:
        if self._backend is None:
            return self._refused("桌面 UIA 层不可用", "unsupported_method")
        with self._lock:
            session, err = self._lookup_session(window_title, generation, surface_hwnd)
            if err is not None:
                return err
            element, err = self._lookup_element(session, index, runtime_id)
            if err is not None:
                return err
            element, err = self._ensureLiveControl(element, session)
            if err is not None:
                return err

            try:
                action_result = self._deliver_click(element, button)
                self._noteBackendSuccess()
            except Exception as e:  # noqa: BLE001 - 原生后端运行时失效按 backend_error
                self._noteBackendFailure()
                return self._refused(f"点击执行失败: {e}", "backend_error")
            result: Dict[str, Any]
            if action_result["effect"] == "refused":
                result = {"success": False, "error": f"点击未能投递：{action_result['refusal_code']}"}
            else:
                result = {
                    "success": True,
                    "index": element.get("index"),
                    "runtime_id": element.get("runtime_id"),
                    "role": element.get("role"),
                    "name": element.get("name"),
                }
                session["generation"] += 1
                result["generation"] = session["generation"]
            result["action_result"] = action_result
            return result

    def _deliver_click(self, element: Dict[str, Any], button: str) -> Dict[str, Any]:
        """五级递降链：语义动作 → 消息直投 → 门控全局输入。

        卡 A：投递成功后再读一次效果见证；读到才 confirmed，读不到诚实
        unverifiable（delivery_ack 仍在，retry=reobserve）。见证只影响成功档，
        拒绝路径仍是精确拒绝码。
        """
        backend = self._backend
        before = self._readEffectState(element)
        semanticRoute = _semanticRoute()
        route = delivery = None
        if element.get("invokable") and backend.invoke(element):
            route, delivery = semanticRoute, "background"
        elif element.get("togglable") and backend.toggle(element):
            route, delivery = semanticRoute, "background"
        elif element.get("expandable") and backend.expand(element):
            route, delivery = semanticRoute, "background"
        elif element.get("legacy_default") and backend.legacy_default(element):
            route, delivery = semanticRoute, "background"
        else:
            rect = element.get("rect")
            if not rect:
                return ar.refused(semanticRoute, "background_unavailable")
            if backend.post_click(element, button):
                route, delivery = "app_post", "background"
            elif not _global_input_enabled():
                return ar.refused(
                    semanticRoute,
                    "background_unavailable",
                    escalation={"target": "pixel", "reason": "route_unavailable"},
                )
            else:
                refusal = _foregroundPolicyDecision()
                if refusal:
                    return ar.refused("global_input", refusal)
                if backend.global_click(element, button):
                    route, delivery = "global_input", "foreground"
                elif getattr(backend, "last_input_error", "") == "cursor_unavailable":
                    return ar.refused("global_input", "cursor_unavailable")
                else:
                    return ar.refused(
                        semanticRoute,
                        "background_unavailable",
                        escalation={"target": "pixel", "reason": "route_unavailable"},
                    )

        witness = self._observeEffectWitness(element, before)
        if witness:
            evidence = _WITNESS_EVIDENCE.get(witness, "window_change")
            return ar.confirmed(route, delivery, [evidence])
        return ar.build(
            route,
            "unverifiable",
            delivery=delivery,
            evidence=["delivery_ack"],
            retry="reobserve",
        )

    def _readEffectState(self, element: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """读元素的效果见证状态；后端不支持/读数异常 → None（不臆造见证）。"""
        readFn = getattr(self._backend, "read_effect_state", None)
        if not callable(readFn):
            return None
        try:
            return readFn(element)
        except Exception as e:  # noqa: BLE001 - 见证读取失败按无见证处置
            logger.debug("效果见证读取失败（按不可判定处置）: %s", e)
            return None

    def _observeEffectWitness(
        self, element: Dict[str, Any], before: Optional[Dict[str, Any]]
    ) -> Optional[str]:
        """动作后短轮询读见证（上限 EFFECT_WITNESS_TIMEOUT_S，不阻断投递）。"""
        if before is None:
            return None
        startedAt = time.monotonic()
        while True:
            witness = _effectWitness(before, self._readEffectState(element))
            if witness:
                return witness
            elapsed = time.monotonic() - startedAt
            if elapsed >= EFFECT_WITNESS_TIMEOUT_S:
                return None
            time.sleep(min(EFFECT_WITNESS_POLL_S, EFFECT_WITNESS_TIMEOUT_S - elapsed))

    # ── 赋值（ValuePattern 优先）──────────────────────

    def set_value(
        self,
        value: Any,
        index: Optional[int] = None,
        runtime_id: Optional[str] = None,
        window_title: Optional[str] = None,
        generation: Optional[int] = None,
        surface_hwnd: Optional[int] = None,
    ) -> Dict[str, Any]:
        if self._backend is None:
            return self._refused("桌面 UIA 层不可用", "unsupported_method")
        if value is None:
            return self._refused("缺少 value 参数", "missing_params")
        with self._lock:
            session, err = self._lookup_session(window_title, generation, surface_hwnd)
            if err is not None:
                return err
            element, err = self._lookup_element(session, index, runtime_id)
            if err is not None:
                return err
            element, err = self._ensureLiveControl(element, session)
            if err is not None:
                return err

            if element.get("settable"):
                try:
                    readback = self._backend.set_value(element, str(value))
                except Exception as e:  # noqa: BLE001 - 原生后端运行时失效按不可写处置
                    logger.debug("控件赋值失败（按不可写处置）: %s", e)
                    readback = None
                if readback is not None:
                    session["generation"] += 1
                    if element.get("is_password"):
                        readback = PASSWORD_REDACTED
                    return {
                        "success": True,
                        "index": element.get("index"),
                        "value_readback": readback,
                        "generation": session["generation"],
                        "action_result": ar.confirmed(_semanticRoute(), "background", ["value_readback"]),
                    }

            if _global_input_enabled():
                refusal = _foregroundPolicyDecision()
                if refusal:
                    return ar.attach(
                        {"success": False, "error": f"全局键入被拒：{refusal}"},
                        ar.refused("global_input", refusal),
                    )
                self._backend.focus(element)
                if not self._backend.global_type(str(value)):
                    code = (
                        "cursor_unavailable"
                        if getattr(self._backend, "last_input_error", "") == "cursor_unavailable"
                        else "background_unavailable"
                    )
                    return ar.attach(
                        {"success": False, "error": f"全局键入未能投递：{code}"},
                        ar.refused("global_input", code),
                    )
                return {
                    "success": True,
                    "index": element.get("index"),
                    "action_result": ar.build(
                        "global_input", "unverifiable", delivery="foreground", retry="reobserve"
                    ),
                }
            return self._refused(
                "元素不可通过 ValuePattern 赋值，且全局输入未开启"
                f"（{GLOBAL_INPUT_ENV}=1 可放开键入兜底）",
                "background_unavailable",
            )

    # ── 语义文本输入────────

    def type_text_semantic(self, text: str) -> Optional[Dict[str, Any]]:
        """对 focused 可编辑控件直接追加写入（ValuePattern）。

        返回语义结果 dict；无可写目标 / ValuePattern 写失败 → None
        （交由执行方裁决是否回退全局键入——绝不静默假成功）。
        """
        if self._backend is None or not text:
            return None
        try:
            element = self._backend.get_focused_editable()
        except Exception:
            element = None
        if not element or not element.get("settable"):
            return None
        # RA-7：口令控件公开 value 已打码，追加写入必须用原始值（内部 _raw_value）
        current = element.get("_raw_value")
        if current is None:
            current = element.get("value") or ""
        readback = self._backend.set_value(element, f"{current}{text}")
        if readback is None:
            return None
        if element.get("is_password"):
            readback = PASSWORD_REDACTED
        return {
            "success": True,
            "runtime_id": element.get("runtime_id"),
            "value_readback": readback,
            "action_result": ar.confirmed(_semanticRoute(), "background", ["value_readback"]),
        }

    # ── 会话/元素查找 ─────────────────────────────────

    @staticmethod
    def sessionKey(
        window_title: Optional[str] = None,
        surface_hwnd: Optional[int] = None,
    ) -> str:
        """快照会话键（唯一事实源）：surface > 标题 > 前台。

        CLI 持久化与 manager 内存会话共用这一份取键逻辑；调用方不要另拼字符串。
        """
        if surface_hwnd is not None:
            return f"surface:{int(surface_hwnd)}"
        if window_title:
            return f"win:{window_title.strip().lower()}"
        return "__foreground__"

    def exportSession(
        self,
        window_title: Optional[str] = None,
        surface_hwnd: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        """导出可持久化的快照会话（剥掉 _control 等 COM 句柄，JSON 可序列化）。

        供 CLI 跨进程恢复；返回 None 表示当前进程没有该键的会话。
        """
        with self._lock:
            key = self.sessionKey(window_title, surface_hwnd=surface_hwnd)
            session = self._sessions.get(key)
            if session is None:
                return None
            return {
                "schema": CLI_SESSION_SCHEMA,
                "session_key": key,
                "generation": int(session.get("generation") or 1),
                "window": {
                    k: v for k, v in (session.get("window") or {}).items()
                    if not str(k).startswith("_")
                },
                "elements": [
                    {k: v for k, v in el.items() if not str(k).startswith("_")}
                    for el in (session.get("elements") or [])
                    if isinstance(el, dict)
                ],
            }

    def importSession(self, payload: Any) -> bool:
        """导入持久化会话（元素无 _control）；动作前由 _ensureLiveControl 重解析。

        只接受本模块导出形态：schema/键名/类型不符一律拒绝（不猜、不修补）。
        """
        if not isinstance(payload, dict):
            return False
        if int(payload.get("schema") or 0) != CLI_SESSION_SCHEMA:
            return False
        key = str(payload.get("session_key") or "")
        if not key:
            return False
        try:
            generation = int(payload.get("generation") or 1)
        except (TypeError, ValueError):
            return False
        window = payload.get("window")
        elements = payload.get("elements")
        if not isinstance(window, dict) or not isinstance(elements, list):
            return False
        normalized = [
            {k: v for k, v in el.items() if not str(k).startswith("_")}
            for el in elements
            if isinstance(el, dict)
        ]
        if not normalized:
            return False
        with self._lock:
            self._sessions[key] = {
                "generation": max(generation, 1),
                "window": dict(window),
                "elements": normalized,
                "restored": True,  # 来自磁盘：元素无 COM 句柄，动作前必须重解析
            }
        return True

    def _lookup_session(
        self,
        window_title: Optional[str],
        generation: Optional[int],
        surface_hwnd: Optional[int] = None,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        if surface_hwnd is not None:
            session = self._sessions.get(self.sessionKey(surface_hwnd=surface_hwnd))
        elif window_title:
            for key in (self.sessionKey(window_title), "__foreground__"):
                if key in self._sessions:
                    session = self._sessions[key]
                    break
            else:
                session = None
        else:
            session = self._sessions.get("__foreground__")
        if session is None:
            return None, self._refused(
                "尚无桌面快照或快照已失效——请先调用 computer_dom_snapshot 获取元素事实",
                "stale_generation",
            )
        if generation is not None and int(generation) != session["generation"]:
            return None, self._refused(
                f"generation 过期（当前 {session['generation']}，传入 {generation}）——"
                "窗口快照事实已失效，请重新 computer_dom_snapshot",
                "stale_generation",
            )
        return session, None

    @staticmethod
    def _lookup_element(
        session: Dict[str, Any],
        index: Optional[int],
        runtime_id: Optional[str],
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        elements = session["elements"]
        if index is None and runtime_id is None:
            return None, ar.attach(
                {"success": False, "error": "缺少 index 或 runtime_id（来自快照事实）"},
                ar.refused(_semanticRoute(), "missing_params"),
            )
        for el in elements:
            if runtime_id is not None and str(el.get("runtime_id")) == str(runtime_id):
                return el, None
        if index is not None:
            try:
                idx = int(index)
            except (TypeError, ValueError):
                idx = -1
            if 0 <= idx < len(elements):
                return elements[idx], None
        return None, ar.attach(
            {"success": False, "error": f"快照中不存在该元素（index={index}, runtime_id={runtime_id}）"},
            ar.refused(_semanticRoute(), "ref_not_found"),
        )

    @staticmethod
    def _rectTuple(rect: Any) -> Optional[Tuple[int, int, int, int]]:
        if not isinstance(rect, (list, tuple)) or len(rect) != 4:
            return None
        try:
            return tuple(int(v) for v in rect)  # type: ignore[return-value]
        except (TypeError, ValueError):
            return None

    def _ensureLiveControl(
        self,
        element: Dict[str, Any],
        session: Dict[str, Any],
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """持久化会话元素（无 _control）→ 实时树重解析出可投递控件。

        唯一性纪律：runtime_id 命中唯一才用；否则按 role+name+rect 兜底，
        多候选拒绝（ambiguous_ref），零候选拒绝（ref_not_found）。绝不猜。
        """
        if not session.get("restored") or element.get("_control") is not None:
            return element, None
        backend = self._backend
        window = session.get("window") or {}
        try:
            hwnd = int(window.get("hwnd") or 0)
        except (TypeError, ValueError):
            hwnd = 0

        liveWindow = None
        try:
            title = str(window.get("title") or "")
            if hwnd:
                try:
                    # 有 hwnd 就按 hwnd 钉死身份：找不到即窗口已关，不回退按标题
                    # 匹配（同标题的新窗口不能继承旧快照事实）。
                    liveWindow = backend.get_window(None, surface_hwnd=hwnd)
                except TypeError:
                    # 旧式后端只有 get_window(window_title)；按标题兜底
                    liveWindow = backend.get_window(title) if title else None
            elif title:
                liveWindow = backend.get_window(title)
        except Exception as e:  # noqa: BLE001 - 窗口已关/不可达按过期处置
            logger.debug("快照恢复：目标窗口解析失败（%s）", e)
            liveWindow = None
        if not liveWindow:
            return None, self._refused(
                "快照对应的窗口/surface 已关闭——请重新 computer_dom_snapshot", "stale_generation"
            )

        try:
            liveElements, _stats = backend.walk(liveWindow, RESUME_MAX_NODES, RESUME_MAX_DEPTH)
        except Exception as e:  # noqa: BLE001
            return None, self._refused(f"快照恢复时控件树枚举失败: {e}", "backend_error")

        runtime_id = element.get("runtime_id")
        liveElement = None
        if runtime_id is not None:
            matches = [
                el for el in liveElements
                if str(el.get("runtime_id")) == str(runtime_id)
            ]
            if len(matches) == 1:
                liveElement = matches[0]
            elif len(matches) > 1:
                return None, self._refused(
                    "快照元素在实时树中不唯一（runtime_id 重复）——请重新快照", "ambiguous_ref"
                )

        if liveElement is None:
            targetRole = str(element.get("role") or "")
            targetName = str(element.get("name") or "")
            targetRect = self._rectTuple(element.get("rect"))
            candidates = [
                el for el in liveElements
                if str(el.get("role") or "") == targetRole
                and str(el.get("name") or "") == targetName
                and self._rectTuple(el.get("rect")) == targetRect
            ]
            if len(candidates) == 1:
                liveElement = candidates[0]
            elif len(candidates) > 1:
                return None, self._refused(
                    "快照元素在实时树中匹配到多个候选——请重新快照", "ambiguous_ref"
                )
            else:
                return None, self._refused(
                    "快照元素已不存在（界面已变化）——请重新 computer_dom_snapshot",
                    "ref_not_found",
                )

        liveElement = dict(liveElement)
        liveElement["index"] = element.get("index")
        return liveElement, None

    @staticmethod
    def _refused(message: str, refusal_code: str) -> Dict[str, Any]:
        return ar.attach({"success": False, "error": message}, ar.refused(_semanticRoute(), refusal_code))


class UiautomationBackend:
    """真实后端：uiautomation 库（Windows）。所有 API 调用逐级守卫，
    任何异常都退化为 False/None → 由 Manager 转成精确拒绝码。"""

    # pattern 可用性一律以**真取用**得出。该库的 Control 上不存在 IsXxxPatternAvailable
    # 一族（2026-10-02 活体实测 `dir(auto.Control)` 里 Available 为空、真按钮上
    # `GetInvokePattern()` 返回 InvokePattern），旧写法 `getattr(ctrl, "Is…", None)`
    # 恒得 None → 五轴恒 False → 语义级投递永不被选中，点击全落到 app_post、
    # set_value 恒 refused。
    def __init__(self) -> None:
        #: 最近一次全局输入失败原因（`cursor_unavailable` / `backend_error`）。
        #: Manager 在兜底链失败后读它，决定精确拒绝码而不是一律 background_unavailable。
        self.last_input_error = ""
        # J9：搜索超时（卡死 provider 的第一道闸；env 可配）
        _applyUiaSearchTimeout()

    _PATTERN_GETTERS = {
        "settable": "GetValuePattern",
        "invokable": "GetInvokePattern",
        "togglable": "GetTogglePattern",
        "expandable": "GetExpandCollapsePattern",
        "legacy_default": "GetLegacyIAccessiblePattern",
    }

    _MOUSE_FLAGS = {"left": 0x0001, "right": 0x0002, "middle": 0x0010}
    _MOUSE_MSGS = {
        "left": (0x0201, 0x0202),    # WM_LBUTTONDOWN / UP
        "right": (0x0204, 0x0205),   # WM_RBUTTONDOWN / UP
        "middle": (0x0207, 0x0208),  # WM_MBUTTONDOWN / UP
    }

    def available(self) -> bool:
        return is_available()

    def is_available(self) -> bool:
        """跨平台 backend 统一口（与 macOS/Linux 后端同面；manager 选后端读本口）。"""
        return self.available()

    def getFocusedEntry(self) -> Optional[Dict[str, Any]]:
        """当前焦点控件原生口令证据（受保护输入门 AS-2 单源）。"""
        try:
            ensureComApartment()
            import uiautomation as auto

            ctrl = auto.GetFocusedControl()
            if ctrl is None:
                return None
            return {
                "protected": bool(self._isPasswordControl(ctrl)),
                "role": str(getattr(ctrl, "ControlTypeName", "") or ""),
                "name": str(getattr(ctrl, "Name", "") or ""),
            }
        except Exception as e:  # noqa: BLE001 - 原生读取失败按未知证据
            logger.debug("focused entry 探测失败: %s", e)
            return None

    def getFocusedText(self) -> Optional[str]:
        """焦点控件文本兜底读取：ValuePattern 优先，其次 TextPattern.DocumentRange。

        口令控件直接返回 None（不读秘密）；两路都失败如实返回 None。
        """
        try:
            ensureComApartment()
            import uiautomation as auto

            ctrl = auto.GetFocusedControl()
            if ctrl is None:
                return None
            if self._isPasswordControl(ctrl):
                return None
            try:
                value = ctrl.GetValuePattern().Value
                if value is not None:
                    return str(value)
            except Exception:  # noqa: BLE001 - 无 ValuePattern 时走 TextPattern
                pass
            try:
                pattern = ctrl.GetTextPattern()
                text = pattern.DocumentRange.GetText(-1)
                if text is not None:
                    return str(text)
            except Exception:  # noqa: BLE001 - 无 TextPattern 按不可读
                pass
        except Exception as e:  # noqa: BLE001 - 焦点读取失败按无可佐证
            logger.debug("focused text 探测失败: %s", e)
        return None

    def get_focused_editable(self) -> Optional[Dict[str, Any]]:
        """当前焦点控件（仅当其为 ValuePattern 可写元素时返回元素事实）"""
        try:
            ensureComApartment()
            import uiautomation as auto

            ctrl = auto.GetFocusedControl()
            if ctrl is None:
                return None
            el = self._element_info(ctrl)
            if el and el.get("settable"):
                return el
        except Exception as e:
            logger.debug("focused editable 探测失败: %s", e)
        return None

    def get_window(
        self,
        window_title: Optional[str] = None,
        surface_hwnd: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        try:
            ensureComApartment()
            import uiautomation as auto

            if surface_hwnd is not None:
                want = int(surface_hwnd)
                for child in auto.GetRootControl().GetChildren():
                    info = self._window_info(child)
                    if info and int(info.get("hwnd") or 0) == want:
                        if pidExcluded(info.get("pid")):
                            return None
                        return info
                return None
            if window_title:
                needle = window_title.strip().lower()
                for child in auto.GetRootControl().GetChildren():
                    if child.Name and needle in str(child.Name).lower():
                        info = self._window_info(child)
                        if info and pidExcluded(info.get("pid")):
                            return None
                        return info
                return None
            focused = auto.GetFocusedControl()
            top = focused.GetTopLevelControl() if focused else None
            info = self._window_info(top) if top else None
            if info and pidExcluded(info.get("pid")):
                return None
            return info
        except Exception as e:
            logger.debug("UIA get_window 失败: %s", e)
            return None

    def walk(self, window: Dict[str, Any], max_nodes: int, max_depth: int) -> tuple:
        """枚举控件树，返回 (elements, stats)。

        stats（AD-2 诚实上报）：depth_truncated=存在因 depth>max_depth 被剪的子树；
        observed_max_depth=实际走到的最大深度。被剪元素（depth==max_depth 且仍有
        子代）自标 subtree_truncated=True，模型可从根走到截断边界。
        """
        root = window.get("_control")
        if root is None:
            raise RuntimeError("window info 缺少 _control")
        elements: list = []
        stats = {"depth_truncated": False, "observed_max_depth": 0}

        def visit(ctrl: Any, depth: int) -> None:
            if len(elements) >= max_nodes:
                return
            if depth > max_depth:
                stats["depth_truncated"] = True
                return
            el = self._element_info(ctrl)
            if el is not None:
                el["depth"] = depth
                elements.append(el)
                stats["observed_max_depth"] = max(stats["observed_max_depth"], depth)
            try:
                children = ctrl.GetChildren()
            except Exception:
                children = []
            if children and el is not None and depth == max_depth:
                el["subtree_truncated"] = True
            for child in children:
                visit(child, depth + 1)

        visit(root, 0)
        return elements, stats

    def walk_focused(
        self,
        max_nodes: int = FOCUSED_SNAPSHOT_MAX_NODES,
        max_depth: int = FOCUSED_SNAPSHOT_MAX_DEPTH,
    ) -> tuple:
        """AS-E6：只枚举当前焦点控件子树（wait_element 首探用；失败由调用方回落全树）。"""
        ensureComApartment()
        import uiautomation as auto

        focused = auto.GetFocusedControl()
        if focused is None:
            return [], {"depth_truncated": False, "observed_max_depth": 0}
        if pidExcluded(self._pidOf(focused)):
            return [], {"depth_truncated": False, "observed_max_depth": 0}
        return self.walk({"_control": focused}, int(max_nodes), int(max_depth))

    @staticmethod
    def _pidOf(ctrl: Any) -> int:
        try:
            return int(ctrl.ProcessId or 0)
        except Exception:  # noqa: BLE001 - 进程号取不到按不排除
            return 0

    def list_windows(self, limit: int = 50) -> list:
        """枚举桌面顶层窗口（P2-6）：title/class/pid/hwnd/rect/focused。

        与 snapshot 的窗口解析同源（GetRootControl 子树 + _window_info），
        focused 以前台窗口 hwnd 比对判定。
        """
        ensureComApartment()
        import uiautomation as auto

        focused_hwnd = 0
        try:
            focused = auto.GetFocusedControl()
            focused_hwnd = int(focused.NativeWindowHandle or 0) if focused else 0
        except Exception:  # noqa: BLE001 — 前台解析失败不挡枚举
            focused_hwnd = 0
        rows: list = []
        for child in auto.GetRootControl().GetChildren():
            if len(rows) >= limit:
                break
            info = self._window_info(child)
            if not info:
                continue
            if pidExcluded(info.get("pid")):
                continue
            try:
                class_name = str(child.ClassName or "")
            except Exception:  # noqa: BLE001
                class_name = ""
            rect = info.get("rect") or (0, 0, 0, 0)
            hwnd = int(info.get("hwnd") or 0)
            rows.append({
                "title": str(info.get("title") or ""),
                "class_name": class_name,
                "kind": info.get("kind") or "window",
                "owned_by": int(info.get("owned_by") or 0),
                "pid": int(info.get("pid") or 0),
                "hwnd": hwnd,
                "rect": {"x": rect[0], "y": rect[1], "w": rect[2], "h": rect[3]},
                "focused": bool(hwnd and hwnd == focused_hwnd),
            })
        return rows

    def list_surfaces(self, pid: Optional[int] = None, kind: Optional[str] = None) -> list:
        """枚举顶层 surface（菜单/popover/对话框/窗口），可按进程与种类收窄。

        与 list_windows 同源（GetRootControl 子树 + _window_info）：kind 由
        Win32 窗口类与扩展样式判定，不另做 UIA 类型推断。
        """
        ensureComApartment()
        import uiautomation as auto

        rows: list = []
        for child in auto.GetRootControl().GetChildren():
            info = self._window_info(child)
            if not info:
                continue
            rowPid = int(info.get("pid") or 0)
            if pid is not None and rowPid != int(pid):
                continue
            rowKind = str(info.get("kind") or "window")
            if kind and kind != "any" and rowKind != kind:
                continue
            if kind == "any" and rowKind == "window":
                continue
            rows.append({k: v for k, v in info.items() if not str(k).startswith("_")})
        return rows

    def read_effect_state(self, element: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """动作效果见证读数：存活/值/开关/焦点/同进程顶层窗口集。

        任何单轴读取失败按 None 处置（不可判定），绝不用默认值伪造见证。
        """
        ensureComApartment()
        ctrl = element.get("_control")
        if ctrl is None:
            return None
        state: Dict[str, Any] = {
            "alive": None,
            "value": None,
            "toggled": None,
            "focused": False,
            "pid": 0,
            "windows": None,
        }
        try:
            state["pid"] = int(ctrl.ProcessId or 0)
        except Exception:  # noqa: BLE001 - 进程号读不到不影响其它轴
            state["pid"] = 0
        try:
            state["alive"] = bool(ctrl.Exists(0, 0))
        except Exception:  # noqa: BLE001 - 存活不可判定（None）≠ 已消失
            state["alive"] = None
        if element.get("settable") and not element.get("is_password"):
            try:
                state["value"] = ctrl.GetValuePattern().Value
            except Exception:  # noqa: BLE001
                pass
        if element.get("togglable"):
            try:
                state["toggled"] = int(ctrl.GetTogglePattern().ToggleState)
            except Exception:  # noqa: BLE001
                pass
        try:
            state["focused"] = bool(ctrl.HasKeyboardFocus)
        except Exception:  # noqa: BLE001
            state["focused"] = False
        if state["pid"]:
            state["windows"] = self._toplevelHwndsForPid(state["pid"])
        return state

    @staticmethod
    def _toplevelHwndsForPid(pid: int) -> Optional[tuple]:
        """同进程可见顶层窗口 hwnd 集（EnumWindows，轻量；失败返回 None）。"""
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            found: list = []

            @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
            def visit(hwnd: int, _lparam: int) -> bool:
                procId = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(procId))
                if procId.value == int(pid) and user32.IsWindowVisible(hwnd):
                    found.append(int(hwnd))
                return True

            user32.EnumWindows(visit, 0)
            return tuple(sorted(set(found)))
        except Exception as e:  # noqa: BLE001 - 见证窗口轴失败按不可判定处置
            logger.debug("顶层窗口集读取失败（按不可判定处置）: %s", e)
            return None

    # ── 语义动作（元素 dict 携带 _control）──────────

    def invoke(self, element: Dict[str, Any]) -> bool:
        ensureComApartment()
        ctrl = element.get("_control")
        if ctrl is None or not element.get("invokable"):
            return False
        try:
            ctrl.GetInvokePattern().Invoke()
            return True
        except Exception:
            return False

    def toggle(self, element: Dict[str, Any]) -> bool:
        ensureComApartment()
        ctrl = element.get("_control")
        if ctrl is None or not element.get("togglable"):
            return False
        try:
            ctrl.GetTogglePattern().Toggle()
            return True
        except Exception:
            return False

    def expand(self, element: Dict[str, Any]) -> bool:
        ensureComApartment()
        ctrl = element.get("_control")
        if ctrl is None or not element.get("expandable"):
            return False
        try:
            ctrl.GetExpandCollapsePattern().Expand()
            return True
        except Exception:
            return False

    def legacy_default(self, element: Dict[str, Any]) -> bool:
        ensureComApartment()
        ctrl = element.get("_control")
        if ctrl is None or not element.get("legacy_default"):
            return False
        try:
            ctrl.GetLegacyIAccessiblePattern().DoDefaultAction()
            return True
        except Exception:
            return False

    def post_click(self, element: Dict[str, Any], button: str) -> bool:
        """PostMessage 直投目标窗口客户区中心（不移动真实光标、不抢焦点）"""
        rect = element.get("rect")
        hwnd = element.get("hwnd")
        msgs = self._MOUSE_MSGS.get(button)
        if not rect or not hwnd or not msgs:
            return False
        try:
            import ctypes
            import ctypes.wintypes as wintypes

            center_x = int(rect[0] + rect[2] / 2)
            center_y = int(rect[1] + rect[3] / 2)
            point = wintypes.POINT(center_x, center_y)
            if not ctypes.windll.user32.ScreenToClient(hwnd, ctypes.byref(point)):
                return False
            lparam = ((point.y & 0xFFFF) << 16) | (point.x & 0xFFFF)
            down_msg, up_msg = msgs
            ctypes.windll.user32.PostMessageW(hwnd, down_msg, self._MOUSE_FLAGS.get(button, 1), lparam)
            time.sleep(0.02)
            ctypes.windll.user32.PostMessageW(hwnd, up_msg, 0, lparam)
            return True
        except Exception as e:
            logger.debug("PostMessage 直投失败: %s", e)
            return False

    def global_click(self, element: Dict[str, Any], button: str) -> bool:
        self.last_input_error = ""
        rect = element.get("rect")
        if not rect:
            self.last_input_error = "background_unavailable"
            return False
        center_x = int(rect[0] + rect[2] / 2)
        center_y = int(rect[1] + rect[3] / 2)
        ok, reason = _positionCursor(center_x, center_y)
        if not ok:
            self.last_input_error = "cursor_unavailable"
            logger.warning("光标定位失败，拒绝点击: %s", reason)
            return False
        try:
            pyautogui = loadPyAutoGUI()

            pyautogui.click(center_x, center_y, button=button)
            return True
        except Exception as exc:  # noqa: BLE001 - 投递异常按后端错误
            self.last_input_error = "backend_error"
            logger.debug("全局点击失败: %s", exc)
            return False

    def set_value(self, element: Dict[str, Any], value: str) -> Optional[str]:
        ensureComApartment()
        ctrl = element.get("_control")
        if ctrl is None:
            return None
        try:
            pattern = ctrl.GetValuePattern()
            pattern.SetValue(value)
            return str(pattern.Value)
        except Exception:
            return None

    def focus(self, element: Dict[str, Any]) -> bool:
        ensureComApartment()
        ctrl = element.get("_control")
        try:
            if ctrl is not None:
                ctrl.SetFocus()
                return True
        except Exception:
            pass
        return False

    def global_type(self, value: str) -> bool:
        self.last_input_error = ""
        try:
            pyautogui = loadPyAutoGUI()

            pyautogui.write(value)
            return True
        except Exception as exc:  # noqa: BLE001 - 投递异常按后端错误
            self.last_input_error = "backend_error"
            logger.debug("全局键入失败: %s", exc)
            return False

    # ── 枚举辅助 ──────────────────────────────────────

    def _window_info(self, ctrl: Any) -> Optional[Dict[str, Any]]:
        try:
            rect = ctrl.BoundingRectangle
            hwnd = int(ctrl.NativeWindowHandle or 0)
            try:
                class_name = str(ctrl.ClassName or "")
            except Exception:  # noqa: BLE001 - 类名读不到不影响窗口事实
                class_name = ""
            info = {
                "title": str(ctrl.Name or ""),
                "rect": (int(rect.left), int(rect.top), int(rect.right - rect.left), int(rect.bottom - rect.top)),
                "pid": int(ctrl.ProcessId or 0),
                "hwnd": hwnd,
                "class_name": class_name,
                "kind": self._windowKind(class_name, hwnd),
                "owned_by": self._ownerHwnd(hwnd),
                "_control": ctrl,
            }
            return info
        except Exception as e:
            logger.debug("UIA 窗口信息读取失败: %s", e)
            return None

    @staticmethod
    def _windowKind(class_name: str, hwnd: int) -> str:
        """Win32 层 surface 分类：菜单/对话框/工具窗口(popover)/普通窗口。

        菜单与对话框按窗口类名（#32768/#32770）判定；popover 取 WS_EX_TOOLWINDOW
        或存在 owner 的顶层窗口。UIA 控件类型不参与——同一类名跨应用稳定。
        """
        if class_name == "#32768":
            return "menu"
        if class_name == "#32770":
            return "dialog"
        if not hwnd:
            return "window"
        try:
            import ctypes

            user32 = ctypes.windll.user32
            GWL_EXSTYLE = -20
            WS_EX_TOOLWINDOW = 0x80
            GW_OWNER = 4
            exStyle = int(user32.GetWindowLongW(int(hwnd), GWL_EXSTYLE) or 0)
            if exStyle & WS_EX_TOOLWINDOW:
                return "popover"
            if int(user32.GetWindow(int(hwnd), GW_OWNER) or 0):
                return "popover"
        except Exception as e:  # noqa: BLE001 - 分类失败按普通窗口处置
            logger.debug("surface 分类失败（按 window 处置）: %s", e)
        return "window"

    @staticmethod
    def _ownerHwnd(hwnd: int) -> int:
        if not hwnd:
            return 0
        try:
            import ctypes

            return int(ctypes.windll.user32.GetWindow(int(hwnd), 4) or 0)
        except Exception:  # noqa: BLE001
            return 0

    @staticmethod
    def _actionHint(role: str, patterns: Dict[str, Any]) -> str:
        return _actionHint(role, patterns)

    @staticmethod
    def _readRangeValuePattern(ctrl: Any) -> Optional[Dict[str, int]]:
        try:
            pattern = ctrl.GetRangeValuePattern()
            if pattern is None:
                return None
            return {
                "min": int(pattern.Minimum),
                "max": int(pattern.Maximum),
                "value": int(pattern.Value),
            }
        except Exception:  # noqa: BLE001 - pattern 不可用/读值失败不加键
            return None

    @staticmethod
    def _readToggleState(ctrl: Any) -> Optional[str]:
        try:
            pattern = ctrl.GetTogglePattern()
            if pattern is None:
                return None
            return _TOGGLE_STATES.get(int(pattern.ToggleState))
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _readExpandState(ctrl: Any) -> Optional[str]:
        try:
            pattern = ctrl.GetExpandCollapsePattern()
            if pattern is None:
                return None
            return _EXPAND_STATES.get(int(pattern.ExpandCollapseState))
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _readSelected(ctrl: Any) -> Optional[bool]:
        try:
            pattern = ctrl.GetSelectionItemPattern()
            if pattern is None:
                return None
            return bool(pattern.IsSelected)
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _readShortcut(ctrl: Any) -> Optional[str]:
        for getter in ("AcceleratorKey", "GetAcceleratorKey"):
            try:
                value = getattr(ctrl, getter, None)
                if callable(value):
                    value = value()
                if value:
                    return str(value)
            except Exception:  # noqa: BLE001 - 属性/方法读不到就试下一个
                continue
        return None

    @staticmethod
    def _isPasswordControl(ctrl: Any) -> bool:
        """UIA 口令控件判定（IsPassword 属性优先，兼容 GetPropertyValue(30019)）。"""
        try:
            raw = getattr(ctrl, "IsPassword", None)
            if callable(raw):
                raw = raw()
            if raw is not None:
                return bool(raw)
        except Exception:  # noqa: BLE001
            pass
        try:
            getter = getattr(ctrl, "GetPropertyValue", None)
            if callable(getter):
                return bool(getter(30019))  # UIA_IsPasswordPropertyId
        except Exception:  # noqa: BLE001
            pass
        return False

    def _element_info(self, ctrl: Any) -> Optional[Dict[str, Any]]:
        try:
            role = str(getattr(ctrl, "ControlTypeName", "") or "")
            if role.endswith("Control"):
                role = role[: -len("Control")]
            role = role.lower() or "custom"

            rect = None
            try:
                br = ctrl.BoundingRectangle
                rect = (int(br.left), int(br.top), int(br.right - br.left), int(br.bottom - br.top))
            except Exception:
                rect = None

            patterns = {
                field: self._probePattern(ctrl, getter)
                for field, getter in self._PATTERN_GETTERS.items()
            }
            value = None
            if patterns["settable"]:
                try:
                    value = ctrl.GetValuePattern().Value
                except Exception as e:  # noqa: BLE001 - 取到 pattern 不等于读得到值
                    logger.warning(
                        "UIA ValuePattern 读值失败 (%s): %s", getattr(ctrl, "Name", "?"), e
                    )

            runtime_id = None
            try:
                runtime_id = ".".join(str(x) for x in ctrl.GetRuntimeId())
            except Exception:
                runtime_id = None

            element = {
                "role": role,
                "name": str(ctrl.Name or ""),
                "rect": rect,
                "enabled": bool(getattr(ctrl, "IsEnabled", True)),
                "value": value,
                "focused": bool(getattr(ctrl, "HasKeyboardFocus", False)),
                **patterns,
                "runtime_id": runtime_id,
                "hwnd": self._safe_hwnd(ctrl),
                "_control": ctrl,
            }
            if self._isPasswordControl(ctrl):
                element["is_password"] = True
                maskPasswordElement(element)
            # 卡 C：表格坐标（只对可能暴露 pattern 的角色探测；取不到就不加键）
            if role in _GRID_ITEM_ROLES:
                grid = self._readGridItemPattern(ctrl)
                if grid:
                    element["grid"] = grid
            if role in _GRID_CONTAINER_ROLES:
                table = self._readGridPattern(ctrl)
                if table:
                    element["table"] = table
            # J6：状态元数据（取不到就不加键，不臆造默认值）
            rangeInfo = self._readRangeValuePattern(ctrl)
            if rangeInfo:
                element["range"] = rangeInfo
            toggle = self._readToggleState(ctrl)
            if toggle:
                element["toggle"] = toggle
            expand = self._readExpandState(ctrl)
            if expand:
                element["expand"] = expand
            selected = self._readSelected(ctrl)
            if selected is not None:
                element["selected"] = selected
            shortcut = self._readShortcut(ctrl)
            if shortcut:
                element["shortcut"] = shortcut
            hint = self._actionHint(role, patterns)
            if hint:
                element["action"] = hint
            return element
        except Exception:
            return None

    @staticmethod
    def _readGridItemPattern(ctrl: Any) -> Optional[Dict[str, int]]:
        """GridItem 坐标（行/列从 0 起；span 缺省按 1 记）；不可用返回 None。"""
        getter = getattr(ctrl, "GetGridItemPattern", None)
        if getter is None:
            return None
        try:
            pattern = getter()
            if pattern is None:
                return None
            return {
                "row": int(pattern.Row),
                "column": int(pattern.Column),
                "row_span": int(pattern.RowSpan),
                "column_span": int(pattern.ColumnSpan),
            }
        except Exception as e:  # noqa: BLE001 - 坐标是增强面，失败不加键、不毁快照
            logger.debug("GridItem 坐标读取失败: %s", e)
            return None

    @staticmethod
    def _readGridPattern(ctrl: Any) -> Optional[Dict[str, int]]:
        """表格尺寸（行数/列数）；只有 GridPattern 暴露计数，TablePattern 不含。"""
        getter = getattr(ctrl, "GetGridPattern", None)
        if getter is None:
            return None
        try:
            pattern = getter()
            if pattern is None:
                return None
            return {
                "row_count": int(pattern.RowCount),
                "column_count": int(pattern.ColumnCount),
            }
        except Exception as e:  # noqa: BLE001
            logger.debug("Grid 表格尺寸读取失败: %s", e)
            return None

    @staticmethod
    def _probePattern(ctrl: Any, getter_name: str) -> bool:
        """pattern 可用性 = 真取用的结果，三种情形分开记账。"""
        getter = getattr(ctrl, getter_name, None)
        if getter is None:
            # 该控件类型压根不暴露这个口（活体：WindowControl 上没有 GetInvokePattern）
            return False
        try:
            return getter() is not None
        except NotImplementedError:
            return False  # 控件明确声明不支持
        except Exception as e:  # noqa: BLE001
            logger.warning(
                "UIA pattern 探测失败 %s：%s —— 记为不可投，但这不等于控件不支持",
                getter_name, e,
            )
            return False

    @staticmethod
    def _safe_hwnd(ctrl: Any) -> int:
        try:
            return int(ctrl.NativeWindowHandle or 0)
        except Exception:
            return 0


# 工厂
_uia_manager: Optional[DesktopUIAManager] = None
_uia_manager_lock = threading.Lock()


def get_desktop_uia_manager() -> DesktopUIAManager:
    global _uia_manager
    with _uia_manager_lock:
        if _uia_manager is None:
            _uia_manager = DesktopUIAManager()
        return _uia_manager


def reset_desktop_uia_manager() -> None:
    global _uia_manager
    with _uia_manager_lock:
        _uia_manager = None
