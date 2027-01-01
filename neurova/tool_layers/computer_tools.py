# -*- coding: utf-8 -*-
"""桌面、UIA、SSH 与常驻 shell 工具族。"""
import asyncio
import json
import threading
import time
from collections import OrderedDict
from datetime import datetime
from typing import Any, Dict, Optional, Tuple

from neurova.core.logger import get_logger
from neurova.tool_layers import tool_park
from neurova.tool_layers.tool_process import reapToolProcessTree
from neurova.tool_layers.tool_unsupported import toolUnsupportedResult

logger = get_logger(__name__)

ACTION_REFRESH_NOTE = "操作后的画面已实时回传到操作面板（如需在结果中确认请再调用 computer_screenshot）"

__all__ = ["ComputerToolsMixin"]


# ── 电脑/浏览器操作工具（Computer Use）─────────────────────────
# 执行后向会话广播 computer_action 实时事件，驱动聊天页分屏面板
COMPUTER_USE_TOOLS = frozenset(
    {
        "computer_screenshot",
        "computer_wait",
        "computer_wait_surface",
        "computer_wait_element",
        "computer_read_text",
        "computer_find_element",
        "computer_click_text",
        "computer_wait_text",
        "computer_assert_text_present",
        "computer_verify",
        "computer_retry_alternative",
        "computer_history",
        "computer_failure_memory",
        "computer_action_status",
        "computer_status",
        "computer_probe",
        "computer_launch_app",
        "computer_window_control",
        "computer_clipboard_get",
        "computer_clipboard_set",
        "computer_remote_open",
        "computer_remote_list",
        "computer_remote_select",
        "computer_remote_clear",
        "computer_remote_close",
        "computer_record_workflow",
        "computer_click",
        "computer_type",
        "computer_scroll",
        "computer_shell",
        "computer_dom_snapshot",
        "computer_click_element",
        "computer_set_value",
        "computer_som_snapshot",
        "computer_click_mark",
        "computer_point_at",
        "computer_doc_edit",
        "computer_ssh_exec",
        "computer_list_windows",
        "computer_key",
        "computer_paste",
        "computer_drag",
        "browser_navigate",
        "browser_click",
        "browser_type",
        "browser_screenshot",
        "browser_extract_text",
        "browser_dom_snapshot",
        "browser_dom_read",
        "browser_click_role",
        "browser_fill_role",
        "browser_click_ref",
        "browser_fill_ref",
        "browser_tab_open",
        "browser_tab_list",
        "browser_tab_switch",
        "browser_tab_close",
        "browser_eval",
        "browser_back",
        "browser_forward",
        "browser_reload",
        "browser_wait",
        "browser_scroll",
        "browser_press",
        "browser_hover",
        "browser_select",
        "browser_check",
        "browser_cookies",
        "browser_storage",
        "browser_console",
        "browser_download",
        "browser_pdf",
        "browser_drag",
        "browser_upload",
        "browser_install",
    }
)

# T-09 感知缺口由哪几条工具判定：**空正文对它不可能成立**。
#
# 已渲染文档必有 aria 根，所以这三条一旦失败就是"没拿到事实"，值得为其付一张图；
# `browser_extract_text` / `browser_dom_read` 的空正文**可能**是页面的合法读数
# （空白页、游标到尾），把它们算进缺口就会为合法的"没有"反复付截图成本。
# 同一条划线口径见工单集 §19 与 `test_unavailable_facts_are_triageable`。
_PERCEPTION_SNAPSHOT_TOOLS = frozenset(
    {
        "computer_dom_snapshot",
        "computer_som_snapshot",
        "browser_dom_snapshot",
        "computer_read_text",
        "computer_verify",
    }
)

# R0-3：成功动作后自动补拍刷新截图。
#
# 成员资格从**工具自己的声明**投影（`interactive_desktop`），不在这里持手写名单：
# 本名单纯手工维护过一轮而无人对账——`computer_click_mark` 一直被接在刷新链上
# （执行体里调 `_emit_action_refreshed_screenshot`），名单却没跟着扩，且全仓
# **零消费**（唯一出现处就是定义行）⇒ 漂移没有任何代价，也没人会发现。
# 故成员下沉到各工具 schema 的 `interactive_desktop`，并把本名单接成
# `_emit_action_refreshed_screenshot` 的**唯一入口守卫**：未声明的工具即使误调
# 也进不去，名单从"摆设"变成真闸门。
# 判据：tests/unit/computer_use/test_action_refresh_declaration.py（含
# AST 复算"名单 == 执行体实际调用面"与"摘掉声明即断链"两条反向控制）。
#
# **取数口是函数而不是模块级常量**：常量在 import 时求值一次，此后声明面怎么改
# 它都不动 —— 那又是一个"看着像投影、实为快照"的第二事实源（正是本片要根修的
# 形态）。故成员一律在消费时刻现读。
def computerActionRefreshTools() -> frozenset:
    """补拍面成员：声明了 `interactive_desktop` 的内置工具（现读，不缓存快照）。"""
    from neurova.builtin_tools import listBuiltinToolsWithFlag

    return frozenset(listBuiltinToolsWithFlag("interactive_desktop"))
ACTION_REFRESH_DELAY_SECONDS = 0.5  # 等待 UI 渲染出动作效果后再补拍
# E1-0/AS-E9：面板补拍预览降档口径（与 manager.screenshot jpeg_quality/max_edge 同源）
REFRESH_PREVIEW_JPEG_QUALITY = 60
REFRESH_PREVIEW_MAX_EDGE = 1600
# AS-E6：wait_element 全树快照预算（原 600/40 → 300/24）；首探聚焦子树预算 120/12。
WAIT_ELEMENT_MAX_NODES = 300
WAIT_ELEMENT_MAX_DEPTH = 24
WAIT_ELEMENT_FOCUSED_MAX_NODES = 120
WAIT_ELEMENT_FOCUSED_MAX_DEPTH = 12


def _encodeRefreshPreview(payload: Any) -> Optional[bytes]:
    """AS-E9：把已捕获的 settled 帧（PIL 图/字节）在内存降档为 JPEG 面板预览。"""
    try:
        import io

        from neurova.computer_use import evidence_frames

        image = evidence_frames.frameRgbImage(payload)
        if image is None:
            return None
        edge = REFRESH_PREVIEW_MAX_EDGE
        if max(image.size) > edge:
            ratio = edge / max(image.size)
            image = image.resize(
                (max(1, int(image.size[0] * ratio)), max(1, int(image.size[1] * ratio)))
            )
        buf = io.BytesIO()
        image.convert("RGB").save(
            buf, format="JPEG", quality=REFRESH_PREVIEW_JPEG_QUALITY
        )
        return buf.getvalue()
    except Exception as exc:  # noqa: BLE001 - 预捕获帧不可用则回落自适应等待
        logger.debug("预捕获补拍帧降档失败: %s", exc)
        return None

# ── P2-5 跨会话前台输入租约（CONTROLLER_BUSY）──────────────────
# 鼠标/键盘是全局单例：一个会话正在注入前台输入时，其它会话的前台桌面动作
# 必须被拒：前台输入租约被占用时返回 CONTROLLER_BUSY（retry=never）。观察面与
# shell/ssh 不持租约。owner=会话键（_somSessionKey 同源）。
# C1-0（加固批）：租约状态单源化到 neurova/computer_use/foreground_lease.py
# （REST 手动面与 agent 路径消费同一份状态，双向互斥可判）；本文件只留方法委托。


# ── R1-3 执行前归一化层──────────────────
# computer/browser 工具的 LLM 产出参数在分发前统一归一：button 词表、
# 数值强转、未知键拒绝（HTTP 侧 extra="forbid" 精神推广到 agent 侧）。

_COMPUTER_TOOL_PARAM_KEYS: Dict[str, frozenset] = {
    "computer_screenshot": frozenset({"region"}),
        "computer_wait": frozenset({"condition", "stable_ms", "timeout_ms", "region", "poll_interval_ms"}),
        "computer_wait_surface": frozenset({"kind", "window_title", "pid", "timeout_ms"}),
        "computer_wait_element": frozenset({"role", "name", "exact", "ignore_case", "expect",
                                            "window_title", "timeout_ms", "poll_interval_ms"}),
    "computer_read_text": frozenset({"region"}),
    "computer_find_element": frozenset({"text", "exact", "ignore_case", "limit", "region"}),
    "computer_click_text": frozenset({"text", "exact", "ignore_case", "match_index", "button", "frame_id"}),
    "computer_wait_text": frozenset({"text", "expect", "exact", "ignore_case",
                                     "timeout_ms", "poll_interval_ms", "region"}),
    "computer_assert_text_present": frozenset({"text", "exact", "ignore_case", "region"}),
    "computer_action_status": frozenset({"action_id", "journal_id"}),
    "computer_status": frozenset(),
    "computer_probe": frozenset({"app", "window_title", "target_text", "include"}),
    "computer_launch_app": frozenset({"name", "executable", "args", "cwd"}),
    "computer_window_control": frozenset({"action", "window_title", "hwnd", "rect"}),
    "computer_clipboard_get": frozenset({"max_chars"}),
    "computer_clipboard_set": frozenset({"text"}),
    "computer_verify": frozenset({"conditions", "window_title", "timeout_ms",
                                  "poll_interval_ms", "resolves"}),
    "computer_retry_alternative": frozenset({"attempts", "success_conditions", "verify_timeout_ms"}),
    "computer_history": frozenset({"tool", "agent_id", "session_id", "since_seconds",
                                    "success", "needs_human", "limit"}),
    "computer_failure_memory": frozenset({"agent_id", "session_id", "since_seconds",
                                          "scan_limit", "limit"}),
    "computer_remote_open": frozenset(),
    "computer_remote_list": frozenset(),
    "computer_remote_select": frozenset({"session_id"}),
    "computer_remote_clear": frozenset(),
    "computer_remote_close": frozenset({"session_id"}),
    "computer_record_workflow": frozenset({"action", "name", "limit"}),
    "computer_click": frozenset({"x", "y", "button", "frame_id", "operation_id"}),
    "computer_type": frozenset({"text", "interval", "operation_id", "baseline_frame_id"}),
    "computer_scroll": frozenset({"scroll_x", "scroll_y", "x", "y", "operation_id", "frame_id"}),
    "computer_shell": frozenset({"command", "timeout", "workdir", "operation_id"}),
    "computer_dom_snapshot": frozenset(
        {"window_title", "max_nodes", "max_depth", "root_index", "root_runtime_id", "skeleton", "surface_hwnd"}
    ),
    "computer_click_element": frozenset({"index", "runtime_id", "window_title", "button", "generation", "surface_hwnd"}),
    "computer_set_value": frozenset({"value", "index", "runtime_id", "window_title", "generation", "surface_hwnd"}),
    "computer_som_snapshot": frozenset(),
    "computer_click_mark": frozenset({"index", "button", "frame_id"}),
    "computer_point_at": frozenset({"target_description", "window_title"}),
    "computer_doc_edit": frozenset({"file_path", "cell_values", "sheet_name"}),
    "computer_list_windows": frozenset(),
    "computer_key": frozenset({"key", "repeat", "interval", "operation_id", "baseline_frame_id"}),
    "computer_paste": frozenset({"text", "operation_id", "baseline_frame_id"}),
    "computer_drag": frozenset({"start_x", "start_y", "end_x", "end_y", "duration", "button", "operation_id", "frame_id"}),
    "computer_ssh_exec": frozenset({"host", "command", "user", "port", "timeout", "operation_id"}),
    "browser_navigate": frozenset({"url", "generation"}),
    "browser_click": frozenset({"selector", "text"}),
    "browser_type": frozenset({"selector", "text"}),
    "browser_screenshot": frozenset(),
    "browser_extract_text": frozenset(),
    "browser_dom_snapshot": frozenset({"generation", "max_nodes", "max_depth"}),
    "browser_dom_read": frozenset({"session_id", "offset", "chunk_size"}),
    "browser_click_role": frozenset({"role", "name", "generation"}),
    "browser_fill_role": frozenset({"role", "name", "text", "generation"}),
    "browser_click_ref": frozenset({"ref", "generation"}),
    "browser_fill_ref": frozenset({"ref", "text", "generation"}),
    "browser_tab_open": frozenset({"url"}),
    "browser_tab_list": frozenset(),
    "browser_tab_switch": frozenset({"target_id", "generation"}),
    "browser_tab_close": frozenset({"target_id", "generation"}),
    "browser_eval": frozenset({"script"}),
    "browser_back": frozenset({"generation"}),
    "browser_forward": frozenset({"generation"}),
    "browser_reload": frozenset({"generation"}),
    "browser_wait": frozenset({"ms", "selector", "state", "generation"}),
    "browser_scroll": frozenset({"scroll_x", "scroll_y", "generation"}),
    "browser_press": frozenset({"key", "delay", "generation"}),
    "browser_hover": frozenset({"role", "name", "generation"}),
    "browser_select": frozenset({"role", "name", "values", "generation"}),
    "browser_check": frozenset({"role", "name", "checked", "generation"}),
    "browser_cookies": frozenset({"action", "name", "value", "url", "domain", "path", "generation"}),
    "browser_storage": frozenset({"kind", "action", "key", "value", "generation"}),
    "browser_console": frozenset({"limit"}),
    "browser_download": frozenset({"url", "filename", "generation"}),
    "browser_pdf": frozenset({"generation"}),
    "browser_drag": frozenset({"source_role", "source_name", "target_role", "target_name", "generation"}),
    "browser_upload": frozenset({"role", "name", "paths", "generation"}),
    "browser_install": frozenset({"browser"}),
}

# A2 manifest 投影（单一声明源）：快模工具名/参数白名单从 fast_tool_manifest 派生
from neurova.computer_use.fast_tool_manifest import fastToolNames, fastToolParamKeys
COMPUTER_USE_TOOLS = frozenset(COMPUTER_USE_TOOLS | set(fastToolNames()))
_COMPUTER_TOOL_PARAM_KEYS = {**_COMPUTER_TOOL_PARAM_KEYS, **fastToolParamKeys()}

_BUTTON_ALIASES = {
    "left": "left", "right": "right", "middle": "middle",
    "left_click": "left", "right_click": "right", "middle_click": "middle",
    "primary": "left", "secondary": "right", "middle_button": "middle",
}

_INT_KEYS = frozenset({"scroll_x", "scroll_y", "max_nodes", "max_depth", "generation", "index", "offset", "chunk_size", "ms", "delay", "repeat", "surface_hwnd", "pid", "timeout", "timeout_ms", "poll_interval_ms", "limit", "match_index", "verify_timeout_ms", "since_seconds", "scan_limit"})
_FLOAT_KEYS = frozenset({"x", "y", "interval", "start_x", "start_y", "end_x", "end_y", "duration"})


def normalize_computer_params(tool_name: str, params: Optional[Dict]) -> Dict:
    """computer/browser 工具参数执行前归一。

    非法输入抛 ValueError（调用方转 error 结果），绝不让畸形参数直通底层。
    非 computer/browser 工具原样放行（本层不越权）。
    """
    allowed = _COMPUTER_TOOL_PARAM_KEYS.get(tool_name)
    if allowed is None:
        return params
    if not params:
        return {}
    unknown = set(params) - allowed
    if unknown:
        raise ValueError(f"未知参数 {sorted(unknown)}（{tool_name} 只接受 {sorted(allowed)}）")

    cleaned: Dict[str, Any] = dict(params)
    if "button" in cleaned:
        raw = str(cleaned["button"] or "left").strip().lower().replace("-", "_")
        button = _BUTTON_ALIASES.get(raw)
        if button is None:
            raise ValueError(f"button 词表外: {raw!r}（允许 left/right/middle）")
        cleaned["button"] = button
    for key in _INT_KEYS & cleaned.keys():
        try:
            cleaned[key] = int(cleaned[key]) if cleaned[key] is not None else cleaned[key]
        except (TypeError, ValueError):
            raise ValueError(f"参数 {key} 必须是整数，得到 {cleaned[key]!r}")
    for key in _FLOAT_KEYS & cleaned.keys():
        try:
            cleaned[key] = float(cleaned[key]) if cleaned[key] is not None else cleaned[key]
        except (TypeError, ValueError):
            raise ValueError(f"参数 {key} 必须是数值，得到 {cleaned[key]!r}")
    return cleaned


def describe_computer_action(tool_name: str, params: Dict) -> str:
    """生成电脑/浏览器操作的一句话摘要（面板操作日志用）"""
    if not isinstance(params, dict):
        params = {}
    if tool_name == "computer_screenshot":
        return "截取屏幕"
    if tool_name == "computer_click":
        return f"点击屏幕 ({params.get('x', '?')}, {params.get('y', '?')})"
    if tool_name == "computer_type":
        text = str(params.get("text", ""))
        return f"键入文本「{text[:30]}{'…' if len(text) > 30 else ''}」"
    if tool_name == "computer_scroll":
        return "滚动屏幕"
    if tool_name == "computer_shell":
        cmd = str(params.get("command", ""))
        return f"执行命令 {cmd[:60]}{'…' if len(cmd) > 60 else ''}"
    if tool_name == "computer_dom_snapshot":
        target = params.get("surface_hwnd")
        return f"获取桌面控件树快照（surface {target}）" if target else "获取桌面控件树快照"
    if tool_name == "computer_wait_surface":
        return f"等待 {params.get('kind', '?')} surface 出现"
    if tool_name == "computer_wait_element":
        return f"等待控件 {params.get('role', '')}「{str(params.get('name', ''))[:30]}」"
    if tool_name == "computer_read_text":
        return "读取屏幕文本（OCR）"
    if tool_name == "computer_find_element":
        return f"按文本找屏幕元素「{str(params.get('text', ''))[:30]}」"
    if tool_name == "computer_click_text":
        return f"点击屏幕文本「{str(params.get('text', ''))[:30]}」"
    if tool_name == "computer_wait_text":
        return f"等待文本「{str(params.get('text', ''))[:30]}」{params.get('expect', 'present')}"
    if tool_name == "computer_assert_text_present":
        return f"断言文本「{str(params.get('text', ''))[:30]}」在场"
    if tool_name == "computer_verify":
        return "验证屏幕条件"
    if tool_name == "computer_retry_alternative":
        return "备选动作逐个尝试并验证"
    if tool_name == "computer_history":
        return "读取桌面动作历史"
    if tool_name == "computer_failure_memory":
        return "读取 CUA 失败记忆"
    if tool_name == "computer_remote_open":
        return "打开远程桌面会话"
    if tool_name == "computer_remote_list":
        return "列出远程桌面会话"
    if tool_name == "computer_remote_select":
        return f"切换到远程会话 {params.get('session_id', '?')}"
    if tool_name == "computer_remote_clear":
        return "解除远程会话绑定"
    if tool_name == "computer_remote_close":
        return f"关闭远程会话 {params.get('session_id', '?')}"
    if tool_name == "computer_record_workflow":
        return f"桌面工作流录制：{params.get('action', '?')}"
    if tool_name == "computer_click_element":
        target = params.get("runtime_id") or params.get("index", "?")
        return f"点击桌面控件 #{target}"
    if tool_name == "computer_set_value":
        text = str(params.get("value", ""))
        return f"向桌面控件写入「{text[:30]}{'…' if len(text) > 30 else ''}」"
    if tool_name == "computer_som_snapshot":
        return "生成桌面 SOM 编号标注快照"
    if tool_name == "computer_click_mark":
        return f"点击 SOM 编号 #{params.get('index', '?')}"
    if tool_name == "computer_ssh_exec":
        cmd = str(params.get("command", ""))
        return f"SSH {params.get('user', '')}@{params.get('host', '?')}: {cmd[:60]}{'…' if len(cmd) > 60 else ''}"
    if tool_name == "computer_wait":
        condition = params.get("condition")
        if isinstance(condition, dict):
            condition = condition.get("type") or condition.get("kind") or "条件"
        return f"等待 {condition or '条件'}"
    if tool_name == "computer_key":
        return f"按下按键 {params.get('key', '?')}"
    if tool_name == "computer_paste":
        text = str(params.get("text", ""))
        return f"粘贴文本「{text[:30]}{'…' if len(text) > 30 else ''}」"
    if tool_name == "computer_drag":
        return (
            f"拖拽 ({params.get('start_x', '?')}, {params.get('start_y', '?')}) → "
            f"({params.get('end_x', '?')}, {params.get('end_y', '?')})"
        )
    if tool_name == "computer_launch_app":
        return f"打开应用 {params.get('name') or params.get('executable') or '?'}"
    if tool_name == "computer_probe":
        app = str(params.get("app") or "").strip()
        return f"检查 {app} 能力（只读探针）" if app else "检查桌面能力（只读探针）"
    if tool_name == "computer_point_at":
        target = str(params.get("target_description") or "").strip()
        if not target:
            return "定位屏幕目标"
        return f"定位屏幕目标「{target[:30]}{'…' if len(target) > 30 else ''}」"
    if tool_name == "computer_fast":
        from neurova.computer_use.fast_batch import FAST_ACTIONS

        steps = []
        anchor = params.get("anchor")
        if isinstance(anchor, dict):
            steps.append(anchor)
        followups = params.get("followups")
        if isinstance(followups, list):
            steps.extend(item for item in followups[:8] if isinstance(item, dict))
        labels = []
        for step in steps:
            action = str(step.get("action") or "").strip()
            spec = FAST_ACTIONS.get(action)
            if not isinstance(spec, dict):
                continue
            stepParams = {k: v for k, v in step.items() if k != "action"}
            labels.append(describe_computer_action(str(spec.get("tool") or ""), stepParams))
        return "快速执行：" + " → ".join(labels) if labels else "快速执行"
    if tool_name == "browser_navigate":
        return f"打开网页 {params.get('url', '')}"
    if tool_name == "browser_click":
        return f"点击页面元素 {params.get('selector') or params.get('text', '')}"
    if tool_name == "browser_type":
        return f"在 {params.get('selector', '?')} 中输入文本"
    if tool_name == "browser_screenshot":
        return "截取浏览器页面"
    if tool_name == "browser_extract_text":
        return "提取页面文本"
    if tool_name == "browser_dom_snapshot":
        return "获取页面可访问性快照"
    if tool_name == "browser_dom_read":
        return "分片读取页面快照正文"
    if tool_name == "browser_click_role":
        return f"点击 {params.get('role', '?')}「{params.get('name', '')}」"
    if tool_name == "browser_fill_role":
        return f"在 {params.get('role', '?')}「{params.get('name', '')}」中输入"
    if tool_name == "browser_click_ref":
        return f"点击快照编号 {params.get('ref', '?')} 指向的元素"
    if tool_name == "browser_fill_ref":
        return f"在快照编号 {params.get('ref', '?')} 指向的元素中输入"
    if tool_name == "browser_tab_open":
        return f"新开标签页 {params.get('url') or '（空白页）'}"
    if tool_name == "browser_tab_list":
        return "列出浏览器标签页"
    if tool_name == "browser_tab_switch":
        return f"切换到标签页 {params.get('target_id', '?')}"
    if tool_name == "browser_tab_close":
        return f"关闭标签页 {params.get('target_id', '?')}"
    if tool_name == "browser_eval":
        return f"在页面中执行脚本 {str(params.get('script', ''))[:60]}"
    if tool_name == "browser_back":
        return "浏览器后退"
    if tool_name == "browser_forward":
        return "浏览器前进"
    if tool_name == "browser_reload":
        return "刷新当前页面"
    if tool_name == "browser_wait":
        cond = params.get("selector") or params.get("state") or f"{params.get('ms', '?')}ms"
        return f"等待页面条件 {cond}"
    if tool_name == "browser_scroll":
        return f"滚动页面 ({params.get('scroll_x', 0)}, {params.get('scroll_y', 0)})"
    if tool_name == "browser_press":
        return f"按下按键 {params.get('key', '?')}"
    if tool_name == "browser_hover":
        return f"悬停元素 {params.get('role', '?')}「{params.get('name', '')}」"
    if tool_name == "browser_select":
        return f"选择 {params.get('role', '?')}「{params.get('name', '')}」选项 {params.get('values')}"
    if tool_name == "browser_check":
        verb = "勾选" if params.get("checked") else "取消勾选"
        return f"{verb} {params.get('role', '?')}「{params.get('name', '')}」"
    if tool_name == "browser_cookies":
        return f"Cookie {params.get('action', 'get')}"
    if tool_name == "browser_storage":
        return f"页面存储 {params.get('kind', 'local')}.{params.get('action', 'get')}"
    if tool_name == "browser_console":
        return "读取控制台消息"
    if tool_name == "browser_download":
        return f"下载 {params.get('url', '?')}"
    if tool_name == "browser_pdf":
        return "打印页面为 PDF"
    if tool_name == "browser_drag":
        return f"拖拽 {params.get('source_role', '?')}→{params.get('target_role', '?')}"
    if tool_name == "browser_upload":
        paths = params.get("paths") or []
        return f"上传 {len(paths)} 个文件"
    if tool_name == "browser_install":
        return f"安装浏览器内核 {params.get('browser', 'chromium')}"
    return tool_name


class ComputerToolsMixin:
    # SOM 编号→坐标映射的会话隔离（缺陷修正见 _rememberSomMarks docstring）
    _SOM_MARK_SESSIONS_KEPT = 64      # 有界留存，防长期运行下无界增长

    async def _execute_computer_screenshot(self, params: Dict) -> Dict:
        """执行屏幕截图

        LLM 面向结果只含元信息（base64 会撑爆上下文与会话存储），
        完整截图通过 computer_action 事件实时推给前端分屏面板。
        """
        try:
            from neurova.computer_use import get_computer_use_manager
            from neurova.computer_use.region import parseRegion, validateRegionBounds

            region, regionError = parseRegion(params.get("region"))
            if regionError:
                result = {"success": False, "error": regionError, "code": "missing_params"}
                await self._emit_computer_event("computer_screenshot", params, result)
                return result

            manager = get_computer_use_manager()
            if region is not None:
                try:
                    metrics = manager._get_virtual_screen_metrics()
                except Exception:  # noqa: BLE001 - 尺寸不可用则跳过越界校验
                    metrics = None
                if metrics:
                    boundsError = validateRegionBounds(region, (metrics[2], metrics[3]))
                    if boundsError:
                        result = {"success": False, "error": boundsError,
                                  "code": "missing_params"}
                        await self._emit_computer_event("computer_screenshot", params, result)
                        return result
            # ImageGrab 是阻塞调用，放线程池避免卡事件循环；无 region 时保持
            # 旧调用签名（不向历史 manager 替身传新 kwarg）。
            if region is None:
                screenshot_data = await asyncio.to_thread(manager.screenshot)
            else:
                screenshot_data = await asyncio.to_thread(
                    manager.screenshot, region=region, all_screens=True
                )
            if screenshot_data:
                import base64

                b64_str = base64.b64encode(screenshot_data).decode("utf-8")
                result = {"success": True, "format": "png", "size_bytes": len(screenshot_data)}
                if region is not None:
                    result["region"] = {
                        "x": region[0], "y": region[1],
                        "width": region[2], "height": region[3],
                    }
                # 盲截图循环根治：随结果回带 DPI/多屏元数据（150% 缩放等环境
                # agent 无需再跑 reg query），并把 UI 元素事实引向 dom_snapshot。
                # 元数据失败不影响截图主结果（截图本身已成功）。
                try:
                    meta = manager.screen_metadata()
                    if meta and len(meta.get("pixel_size") or ()) == 2:
                        px_w, px_h = meta["pixel_size"]
                        origin = meta.get("virtual_origin") or (0, 0)
                        result["screen"] = {
                            "width": int(px_w),
                            "height": int(px_h),
                            "scale": meta.get("scale", 1.0),
                            "virtual_origin": [origin[0], origin[1]],
                        }
                        result["note"] = (
                            "坐标请用截图像素坐标（DPI 换算已内置）；UI 元素事实"
                            "用 computer_dom_snapshot 获取，避免盲截图循环。"
                        )
                except Exception:
                    logger.debug("截图元数据附带回带失败（不影响截图结果）", exc_info=True)
                # C4 卡顿熔断：截图取帧点记账——连续多次操作后画面无变化时
                # 随结果注入换策略提醒（M3 教训：动作未生效时空转到步数耗尽）。
                try:
                    stallSignal = manager.stallObserve(screenshot_data)
                    if stallSignal:
                        result["stall"] = stallSignal
                except Exception:
                    logger.debug("卡顿记账失败（不影响截图结果）", exc_info=True)
                # P1-1 帧权威：观测成功即签发新帧（旧帧自动失效），模型可携带
                # frame_id 让后续坐标动作受"陈旧帧拒点"保护。
                try:
                    from neurova.computer_use import frame_registry

                    result["frame_id"] = frame_registry.issueFrame(
                        self._somSessionKey(), {"screen": result.get("screen")},
                        digest=frame_registry.frameDigest(screenshot_data),
                    )
                except Exception:
                    logger.debug("观测帧签发失败（不影响截图结果）", exc_info=True)
                await self._emit_computer_event("computer_screenshot", params, result, screenshot_base64=b64_str)
                return result
            else:
                result = {"error": "截图失败：无可用后端"}
                await self._emit_computer_event("computer_screenshot", params, result)
                return result
        except Exception as e:
            logger.error("截图执行失败: %s", e)
            return {"error": f"截图执行失败: {str(e)}"}

    async def _execute_computer_wait(self, params: Dict) -> Dict:
        """桌面像素条件等待（A3，加固批）——等画面变化/稳定再行动。

        观察类动作：不持前台租约、不持 desktop 车道（与 computer_screenshot
        同纪律）；等待期间不喂 stallObserve（wait 是显式"等变化"语义，不构成
        "动作未生效"证据）。matched 与超时都签发新帧——wait 终帧即新观测帧，
        模型可立刻对它下坐标（frame_id 回带）。视觉匹配不是动作生效的因果
        确认，结果面提示模型用 dom_snapshot 复核控件事实。
        """
        try:
            from neurova.computer_use import frame_registry, get_computer_use_manager, screen_wait

            region = params.get("region")
            regionTuple = None
            if isinstance(region, dict) and {"x", "y", "width", "height"} <= set(region):
                try:
                    regionTuple = (
                        int(region["x"]), int(region["y"]),
                        int(region["width"]), int(region["height"]),
                    )
                except (TypeError, ValueError):
                    regionTuple = None
            elif isinstance(region, (list, tuple)) and len(region) == 4:
                try:
                    regionTuple = tuple(int(v) for v in region)
                except (TypeError, ValueError):
                    regionTuple = None

            manager = get_computer_use_manager()

            def _waitForScreen() -> Dict:
                return screen_wait.waitOnScreen(
                    screenshotFn=manager.screenshot,
                    condition=str(params.get("condition") or ""),
                    stableMs=int(params.get("stable_ms") or 500),
                    timeoutMs=int(params.get("timeout_ms") or 5000),
                    pollIntervalMs=int(params.get("poll_interval_ms") or 250),
                    region=regionTuple,
                )

            result = dict(await asyncio.to_thread(_waitForScreen))
            finalPng = result.pop("final_png", None)
            if result.get("waited_ms") is not None:
                result["waited_ms"] = int(result["waited_ms"])
            if finalPng:
                # 终帧即新观测帧：签发帧权威（旧帧自动失效），坐标可直接引用
                try:
                    import base64

                    meta = manager.screen_metadata()
                    if meta and len(meta.get("pixel_size") or ()) == 2:
                        pxW, pxH = meta["pixel_size"]
                        origin = meta.get("virtual_origin") or (0, 0)
                        result["screen"] = {
                            "width": int(pxW),
                            "height": int(pxH),
                            "scale": meta.get("scale", 1.0),
                            "virtual_origin": [origin[0], origin[1]],
                        }
                except Exception:
                    logger.debug("wait 终帧元数据附带回带失败（不影响结果）", exc_info=True)
                try:
                    result["frame_id"] = frame_registry.issueFrame(
                        self._somSessionKey(), {"screen": result.get("screen")},
                        digest=frame_registry.frameDigest(finalPng))
                except Exception:
                    logger.debug("wait 终帧签发失败（不影响结果）", exc_info=True)
                result["note"] = (
                    "等待终帧已作为新观测帧签发（可按 frame_id 对它下坐标）；"
                    "视觉匹配不是动作生效的因果确认，控件事实请用 computer_dom_snapshot 复核。"
                )
                await self._emit_computer_event(
                    "computer_wait", params, result,
                    screenshot_base64=base64.b64encode(finalPng).decode("utf-8"),
                )
                return result
            # 全程无有效帧（解码失败等）：诚实返回，不签帧不配图
            result["note"] = "等待期间未能获取有效画面帧（unverified_intervals 见计数）"
            await self._emit_computer_event("computer_wait", params, result)
            return result
        except ValueError as e:
            # 条件越界等参数错误：结构化拒绝（非"失败"，是参数非法）
            result = {"error": f"等待参数非法: {str(e)}"}
            await self._emit_computer_event("computer_wait", params, result)
            return result
        except Exception as e:
            logger.error("画面等待执行失败: %s", e)
            return {"error": f"画面等待执行失败: {str(e)}"}

    async def _execute_computer_wait_element(self, params: Dict) -> Dict:
        """轮询语义控件树等待元素出现/消失（UIA/AX/AT-SPI 同一快照面）。"""
        role = str(params.get("role") or "").strip().lower()
        name = str(params.get("name") or "").strip()
        if not role and not name:
            return {"success": False, "error": "role 与 name 至少提供一个",
                    "code": "missing_params"}
        expect = str(params.get("expect") or "present").strip().lower()
        if expect not in ("present", "absent"):
            return {"success": False, "error": f"expect 越界: {expect!r}（present/absent）",
                    "code": "missing_params"}
        exact = bool(params.get("exact"))
        ignore_case = bool(params.get("ignore_case"))
        timeout_ms = min(max(
            int(params["timeout_ms"]) if params.get("timeout_ms") is not None else 5000,
            0,
        ), 25_000)
        poll_ms = max(
            int(params["poll_interval_ms"]) if params.get("poll_interval_ms") is not None else 250,
            100,
        )
        startedAt = time.monotonic()
        lastError = ""
        lastElement = None
        needle = name.lower() if ignore_case else name
        from neurova.computer_use.wait_backoff import initialPollMs, nextPollMs

        nextSleepMs = initialPollMs(poll_ms)
        firstAttempt = True
        windowTitle = params.get("window_title")

        def _matchElement(snapshot: Dict) -> Optional[Dict]:
            for element in snapshot.get("elements") or []:
                elementRole = str(element.get("role") or "").lower()
                if role and elementRole != role:
                    continue
                elementName = str(element.get("name") or "")
                haystack = elementName.lower() if ignore_case else elementName
                if name and (haystack != needle if exact else needle not in haystack):
                    continue
                return element
            return None

        while True:
            desktop = self._desktop_uia()
            snapshot = None
            if firstAttempt and not windowTitle:
                focusedFn = getattr(desktop, "snapshotFocused", None)
                if callable(focusedFn):
                    try:
                        focusedSnap = await asyncio.to_thread(
                            focusedFn,
                            WAIT_ELEMENT_FOCUSED_MAX_NODES,
                            WAIT_ELEMENT_FOCUSED_MAX_DEPTH,
                        )
                    except Exception:  # noqa: BLE001 - 轻探失败回落全树快照
                        focusedSnap = None
                    if isinstance(focusedSnap, dict) and focusedSnap.get("success"):
                        snapshot = focusedSnap
                        lastError = ""
                        lastElement = _matchElement(snapshot)
                        if lastElement is None:
                            snapshot = None  # 聚焦子树未命中 → 同一轮回落全树快照
            firstAttempt = False
            if snapshot is None:
                try:
                    snapshot = await asyncio.to_thread(
                        desktop.snapshot,
                        windowTitle,
                        WAIT_ELEMENT_MAX_NODES,
                        WAIT_ELEMENT_MAX_DEPTH,
                        None,
                        None,
                        False,
                        None,
                    )
                except Exception as exc:  # noqa: BLE001
                    return {"success": False, "error": f"控件树快照失败: {exc}",
                            "code": "backend_error"}
                if not snapshot.get("success"):
                    lastError = str(snapshot.get("error") or "snapshot failed")
                else:
                    lastError = ""
                    lastElement = _matchElement(snapshot)
            present = lastElement is not None
            if (expect == "present" and present) or (expect == "absent" and not present):
                result = {
                    "success": True,
                    "matched": True,
                    "expect": expect,
                    "present": present,
                    "element": lastElement,
                    "waited_ms": int((time.monotonic() - startedAt) * 1000),
                }
                await self._emit_computer_event("computer_wait_element", params, result)
                return result
            elapsedMs = (time.monotonic() - startedAt) * 1000.0
            if elapsedMs >= timeout_ms:
                result = {
                    "success": True,
                    "matched": False,
                    "wait_timed_out": True,
                    "expect": expect,
                    "present": present,
                    "element": lastElement,
                    "last_error": lastError,
                    "waited_ms": int(elapsedMs),
                }
                await self._emit_computer_event("computer_wait_element", params, result)
                return result
            remainingMs = max(0.0, timeout_ms - elapsedMs)
            delayMs = min(float(nextSleepMs), remainingMs)
            if delayMs > 0:
                await asyncio.sleep(delayMs / 1000.0)
            nextSleepMs = nextPollMs(nextSleepMs, poll_ms)

    async def _execute_computer_wait_surface(self, params: Dict) -> Dict:
        """UIA 轮询等待 surface（菜单/popover/对话框）出现。

        观察类：不持前台租约/桌面车道（与 computer_wait 同纪律）；不是像素差分——
        后台应用的菜单打开不一定改变画面。
        """
        try:
            manager = self._desktop_uia()
            result = await asyncio.to_thread(
                manager.wait_surface,
                params.get("kind"),
                params.get("window_title"),
                int(params["pid"]) if params.get("pid") is not None else None,
                int(params.get("timeout_ms") or 5000),
            )
            await self._emit_computer_event("computer_wait_surface", params, result)
            return result
        except Exception as e:
            logger.error("surface 等待失败: %s", e)
            return {"error": f"surface 等待失败: {str(e)}"}

    async def _execute_computer_click(self, params: Dict) -> Dict:
        """执行鼠标点击（实现体在 computer_use.actions，宿主/来宾共用）"""
        try:
            from neurova.computer_use import actions, get_computer_use_manager

            # P1-1 帧权威：携带 frame_id 时先校验新鲜度（陈旧帧 fail-closed）
            frame_refusal = await self._checkDesktopFrame("computer_click", params.get("frame_id"))
            if frame_refusal is not None:
                await self._emit_computer_event("computer_click", params, frame_refusal)
                return frame_refusal

            # 坐标链（R0-2）：LLM 给的是截图像素坐标，经 DPI/多屏元数据换算成
            # 屏幕坐标点再落 pyautogui（单屏 100% 时恒等，行为不变）
            result = await asyncio.to_thread(
                actions.click_screenshot_point,
                get_computer_use_manager(),
                params.get("x"),
                params.get("y"),
                params.get("button", "left"),
            )
            success = result.get("success") is True
            if not success:
                self._attachRemoteFailure(result)
            if success:
                result["refreshed_screenshot"] = True
                result["note"] = ACTION_REFRESH_NOTE
                # R1-2 诚实档：pyautogui 无投递回执，明确 unverifiable + foreground
                from neurova.computer_use import action_result as _ar

                _ar.attach(result, self._pixel_action_result())
                self._invalidateDesktopFrame()
            await self._emit_computer_event("computer_click", params, result)
            if success:
                await self._emit_action_refreshed_screenshot("computer_click", params, result)
            return result
        except Exception as e:
            logger.error("点击执行失败: %s", e)
            return {"error": f"点击执行失败: {str(e)}"}

    async def _execute_computer_type(self, params: Dict) -> Dict:
        """执行键盘输入（R2-1：focused 可编辑控件语义写入优先，pyautogui 兜底）"""
        try:
            from neurova.computer_use import actions, get_computer_use_manager

            frame_refusal = await self._checkDesktopFrame(
                "computer_type", params.get("baseline_frame_id"))
            if frame_refusal is not None:
                await self._emit_computer_event("computer_type", params, frame_refusal)
                return frame_refusal

            text = params.get("text", "")
            # 语义路径：UIA ValuePattern 直接追加（仅本地桌面；远程来宾走 guest 动作）
            try:
                from neurova.computer_use import get_active_remote_desktop

                if get_active_remote_desktop() is not None:
                    semantic = None
                else:
                    from neurova.computer_use.desktop_uia import get_desktop_uia_manager

                    semantic = await asyncio.to_thread(
                        get_desktop_uia_manager().type_text_semantic, text
                    )
            except Exception as e:
                logger.debug("语义输入探测失败（走兜底）: %s", e)
                semantic = None

            if semantic is not None:
                result = {
                    "success": True,
                    "text": text,
                    "length": len(text),
                    "action_result": semantic["action_result"],
                }
            else:
                from neurova.computer_use.input_defaults import DEFAULT_TYPE_INTERVAL_SECONDS

                result = await asyncio.to_thread(
                    actions.type_text,
                    get_computer_use_manager(),
                    text,
                    float(params.get("interval", DEFAULT_TYPE_INTERVAL_SECONDS)),
                )
                if result.get("success") is True:
                    from neurova.computer_use import action_result as _ar

                    _ar.attach(result, self._pixel_action_result())

            success = result.get("success") is True
            if not success:
                self._attachRemoteFailure(result)
            if success:
                result["refreshed_screenshot"] = True
                result["note"] = ACTION_REFRESH_NOTE
                self._invalidateDesktopFrame()
            await self._emit_computer_event("computer_type", params, result)
            if success:
                await self._emit_action_refreshed_screenshot("computer_type", params, result)
            return result
        except Exception as e:
            logger.error("输入执行失败: %s", e)
            return {"error": f"输入执行失败: {str(e)}"}

    async def _execute_computer_scroll(self, params: Dict) -> Dict:
        """执行屏幕滚动（实现体在 computer_use.actions；方向语义经单源，符号保留）"""
        try:
            from neurova.computer_use import actions, get_computer_use_manager

            frame_refusal = await self._checkDesktopFrame(
                "computer_scroll", params.get("frame_id"))
            if frame_refusal is not None:
                await self._emit_computer_event("computer_scroll", params, frame_refusal)
                return frame_refusal

            # 不指定坐标时在当前指针位置滚动（避免把鼠标强制移到屏幕中心/角落）
            result = await asyncio.to_thread(
                actions.scroll,
                get_computer_use_manager(),
                params.get("scroll_x", 0),
                params.get("scroll_y", 0),
                params.get("x"),
                params.get("y"),
            )
            success = result.get("success") is True
            if not success:
                self._attachRemoteFailure(result)
            if success:
                result["refreshed_screenshot"] = True
                result["note"] = ACTION_REFRESH_NOTE
                from neurova.computer_use import action_result as _ar

                _ar.attach(result, self._pixel_action_result())
                self._invalidateDesktopFrame()
            await self._emit_computer_event("computer_scroll", params, result)
            if success:
                await self._emit_action_refreshed_screenshot("computer_scroll", params, result)
            return result
        except Exception as e:
            logger.error("滚动执行失败: %s", e)
            return {"error": f"滚动执行失败: {str(e)}"}

    async def _execute_computer_key(self, params: Dict) -> Dict:
        """按键/组合键（P2-7；键盘是全局单例，成功后失效帧）"""
        try:
            from neurova.computer_use import actions, get_computer_use_manager

            frame_refusal = await self._checkDesktopFrame(
                "computer_key", params.get("baseline_frame_id"))
            if frame_refusal is not None:
                await self._emit_computer_event("computer_key", params, frame_refusal)
                return frame_refusal

            from neurova.computer_use.input_defaults import DEFAULT_KEY_INTERVAL_SECONDS

            result = await asyncio.to_thread(
                actions.press_key,
                get_computer_use_manager(),
                params.get("key"),
                params.get("repeat", 1),
                params.get("interval", DEFAULT_KEY_INTERVAL_SECONDS),
            )
            success = result.get("success") is True
            if not success:
                self._attachRemoteFailure(result)
            if success:
                result["refreshed_screenshot"] = True
                result["note"] = ACTION_REFRESH_NOTE
                from neurova.computer_use import action_result as _ar

                _ar.attach(result, self._pixel_action_result())
                self._invalidateDesktopFrame()
            await self._emit_computer_event("computer_key", params, result)
            if success:
                await self._emit_action_refreshed_screenshot("computer_key", params, result)
            return result
        except Exception as e:
            logger.error("按键执行失败: %s", e)
            return {"error": f"按键执行失败: {str(e)}"}

    async def _execute_computer_paste(self, params: Dict) -> Dict:
        """剪贴板粘贴（P2-7；写剪贴板+ctrl+v，成功后失效帧）"""
        try:
            from neurova.computer_use import actions, get_computer_use_manager

            frame_refusal = await self._checkDesktopFrame(
                "computer_paste", params.get("baseline_frame_id"))
            if frame_refusal is not None:
                await self._emit_computer_event("computer_paste", params, frame_refusal)
                return frame_refusal

            result = await asyncio.to_thread(
                actions.paste_text, get_computer_use_manager(), params.get("text")
            )
            success = result.get("success") is True
            if not success:
                self._attachRemoteFailure(result)
            if success:
                result["refreshed_screenshot"] = True
                result["note"] = ACTION_REFRESH_NOTE
                from neurova.computer_use import action_result as _ar

                _ar.attach(result, self._pixel_action_result())
                self._invalidateDesktopFrame()
            await self._emit_computer_event("computer_paste", params, result)
            if success:
                await self._emit_action_refreshed_screenshot("computer_paste", params, result)
            return result
        except Exception as e:
            logger.error("粘贴执行失败: %s", e)
            return {"error": f"粘贴执行失败: {str(e)}"}

    async def _execute_computer_drag(self, params: Dict) -> Dict:
        """拖拽（P2-7；截图像素坐标经坐标链换算，成功后失效帧）"""
        try:
            from neurova.computer_use import actions, get_computer_use_manager

            frame_refusal = await self._checkDesktopFrame(
                "computer_drag", params.get("frame_id"))
            if frame_refusal is not None:
                await self._emit_computer_event("computer_drag", params, frame_refusal)
                return frame_refusal

            from neurova.computer_use.input_defaults import DEFAULT_DRAG_DURATION_SECONDS

            result = await asyncio.to_thread(
                actions.drag,
                get_computer_use_manager(),
                params.get("start_x"),
                params.get("start_y"),
                params.get("end_x"),
                params.get("end_y"),
                params.get("duration", DEFAULT_DRAG_DURATION_SECONDS),
                params.get("button", "left"),
            )
            success = result.get("success") is True
            if not success:
                self._attachRemoteFailure(result)
            if success:
                result["refreshed_screenshot"] = True
                result["note"] = ACTION_REFRESH_NOTE
                from neurova.computer_use import action_result as _ar

                _ar.attach(result, self._pixel_action_result())
                self._invalidateDesktopFrame()
            await self._emit_computer_event("computer_drag", params, result)
            if success:
                await self._emit_action_refreshed_screenshot("computer_drag", params, result)
            return result
        except Exception as e:
            logger.error("拖拽执行失败: %s", e)
            return {"error": f"拖拽执行失败: {str(e)}"}

    async def _execute_computer_shell(self, params: Dict) -> Dict:
        """执行 shell 命令。"""
        try:
            command = str(params.get("command", "") or "")
            if not command:
                return {"error": "缺少命令参数"}

            requestedTimeout = params.get("timeout")
            if requestedTimeout is not None:
                try:
                    requestedTimeout = int(requestedTimeout)
                except (TypeError, ValueError):
                    return {"error": f"timeout 必须是整数秒，得到 {params.get('timeout')!r}"}
                if requestedTimeout < 1 or requestedTimeout > 600:
                    return {
                        "error": f"timeout 必须在 1..600 秒之间，得到 {requestedTimeout}"
                    }

            from neurova.computer_use import get_computer_use_manager
            from neurova.computer_use.local_launcher import (
                openLocalTarget,
                parseLocalLaunchCommand,
            )
            from neurova.execution_engine.shell_environment import (
                resolveShellWorkdir,
                shellEnvWithProjectVenv,
            )

            # explorer/start 打开本地文件：系统 API 的成败才可信（explorer 成功也
            # 返回 1）；单条、目标真实存在才拦截，其余形态原样交给 shell。
            launchTarget = parseLocalLaunchCommand(command)
            if launchTarget:
                outcome = await asyncio.to_thread(openLocalTarget, launchTarget)
                launcherResult = {
                    "success": bool(outcome.get("success")),
                    "command": command,
                    "stdout": "",
                    "stderr": "",
                    "opened": launchTarget,
                    "launcher": "open_local_target",
                }
                if not launcherResult["success"]:
                    launcherResult["error"] = str(
                        outcome.get("error") or "打开本地目标失败"
                    )
                await self._emit_computer_event(
                    "computer_shell", params, launcherResult
                )
                return launcherResult

            workspace = str(getattr(self._agent, "workspace_path", "") or "")
            workdir = resolveShellWorkdir(workspace, params.get("workdir"))
            shellEnv = shellEnvWithProjectVenv()

            manager = get_computer_use_manager()
            if requestedTimeout is None:
                raw = await manager.shell(
                    command, cwd=workdir, env=shellEnv
                )
            else:
                raw = await manager.shell(
                    command, timeout=requestedTimeout, cwd=workdir, env=shellEnv
                )

            returncode = raw.get("returncode", -1)
            result = {
                "success": returncode == 0,
                "returncode": returncode,
                "stdout": raw.get("stdout", ""),
                "stderr": raw.get("stderr", ""),
                "command": command,
                "timeout": raw.get("timeout"),
            }
            # 失败原因（尤其是超时）随结果走：模型与面板都靠它判读；旧实现只回
            # returncode/stdout/stderr，超时被压成一句"工具执行失败"。
            if raw.get("timed_out"):
                result["timed_out"] = True
            error = raw.get("error")
            if error:
                result["error"] = str(error)
            await self._emit_computer_event(
                "computer_shell",
                params,
                result,
                # 终端载荷：面板以 command/stdout/stderr/exit 渲染，日志行不再只剩红叉。
                terminal={
                    "command": command,
                    "stdout": result["stdout"],
                    "stderr": result["stderr"],
                    "exit": returncode,
                },
            )
            return result
        except Exception as e:
            logger.error("Shell 命令执行失败: %s", e)
            return {"error": f"Shell 命令执行失败: {str(e)}"}

    async def _execute_exec_command(self, params: Dict) -> Dict:
        """会话式命令执行。

        启动常驻进程并等待 yield_time_ms：结束→completed+exit_code；
        未结束→running+session_id，后续经 write_stdin 交互/轮询。
        相对 workdir 锚定 agent 工作区（同 file_operation 沙箱根语义）。
        """
        try:
            command = str(params.get("command", "") or "").strip()
            if not command:
                return {"error": "缺少 command 参数"}

            # U5：isolation=strong → 命令进一次性强隔离容器执行（fail-closed，
            # docker 不可用结构化拒绝，不回退本机明文）；default 走原会话路径。
            isolation = str(params.get("isolation") or "default").strip().lower()
            if isolation not in ("default", "strong"):
                return toolUnsupportedResult(
                    f"isolation 仅支持 default/strong，得到 {isolation!r}",
                    supported=["default", "strong"])
            if isolation == "strong":
                return await asyncio.to_thread(
                    self._execCommandStrongIsolation, command, params.get("timeout"))

            from neurova.execution_engine.shell_environment import (
                resolveShellWorkdir,
                shellEnvWithProjectVenv,
            )
            from neurova.execution_engine.shell_sessions import get_shell_session_manager

            # 缺省 workdir=agent 工作区（与 schema 声明一致；相对值锚定工作区）；
            # PATH 前置项目 .venv，python/pip 与 run_code 同环境。
            workspace = str(getattr(self._agent, "workspace_path", "") or "")
            workdir = resolveShellWorkdir(workspace, params.get("workdir"))
            user_id, agent_id = self._agent_identity()
            if not str(user_id or "").strip() or not str(agent_id or "").strip():
                return {"error": "exec_command 缺少可绑定的用户与 Agent 身份"}
            result = await get_shell_session_manager().start_session(
                command,
                workdir=workdir,
                yield_time_ms=params.get("yield_time_ms"),
                max_output_tokens=params.get("max_output_tokens") or 10000,
                owner_user_id=user_id,
                owner_agent_id=agent_id,
                env=shellEnvWithProjectVenv(),
            )
            # U10：会话进程的超时/用户停止清算走 kill_tree（含 shell 之下
            # 孵化的孙进程），失败降级逐 pid terminate。挂在本轮取消令牌上，
            # 与会话自身的 terminate 回调互补（按树复查清算，重复触发无害）。
            if isinstance(result, dict) and result.get("status") == "running":
                self._registerSessionTreeReaper(result.get("session_id"))
            return result
        except Exception as e:
            logger.error("exec_command 执行失败: %s", e)
            return {"error": f"exec_command 执行失败: {str(e)}"}

    async def _execute_write_stdin(self, params: Dict) -> Dict:
        """向 exec_command 会话写输入并轮询输出（P0-3）。"""
        try:
            session_id = params.get("session_id")
            if session_id in (None, ""):
                return {"error": "缺少 session_id 参数"}

            from neurova.execution_engine.shell_sessions import get_shell_session_manager

            user_id, agent_id = self._agent_identity()
            return await get_shell_session_manager().poll_session(
                int(session_id),
                chars=str(params.get("chars", "") or ""),
                yield_time_ms=params.get("yield_time_ms"),
                max_output_tokens=params.get("max_output_tokens") or 10000,
                owner_user_id=user_id,
                owner_agent_id=agent_id or "",
            )
        except (TypeError, ValueError):
            return {"error": "session_id 必须是整数"}
        except Exception as e:
            logger.error("write_stdin 执行失败: %s", e)
            return {"error": f"write_stdin 执行失败: {str(e)}"}

    async def _execute_update_plan(self, params: Dict) -> Dict:
        """update_plan：维护任务步骤清单。

        状态机约束：plan 非空、status ∈ {pending,in_progress,completed}、
        至多一个 in_progress——违规返回明确错误让模型自纠。
        """
        plan = params.get("plan")
        if not isinstance(plan, list) or not plan:
            return {"success": False, "error": "plan 必须是非空步骤数组"}
        _ALLOWED = ("pending", "in_progress", "completed")
        normalized = []
        in_progress_count = 0
        for i, item in enumerate(plan):
            if not isinstance(item, dict):
                return {"success": False, "error": f"plan[{i}] 必须是对象"}
            step = str(item.get("step", "") or "").strip()
            status = str(item.get("status", "") or "").strip().lower()
            if not step:
                return {"success": False, "error": f"plan[{i}].step 不能为空"}
            if status not in _ALLOWED:
                return {
                    "success": False,
                    "error": f"plan[{i}].status 必须是 {'/'.join(_ALLOWED)}，得到 {status!r}",
                }
            if status == "in_progress":
                in_progress_count += 1
            normalized.append({"step": step, "status": status})
        if in_progress_count > 1:
            return {
                "success": False,
                "error": f"至多允许一个 in_progress，当前 {in_progress_count} 个——请把其余步骤标为 pending",
            }
        logger.info(
            "[UPDATE_PLAN] %d 步（in_progress=%d）%s",
            len(normalized),
            in_progress_count,
            str(params.get("explanation") or "")[:80],
        )
        # 中断续接锚点：最新计划随本轮锚点走，取消/失败时由失败落点带进历史。
        try:
            from neurova.core.turn_context import setTurnPlanState

            setTurnPlanState(normalized, str(params.get("explanation") or ""))
        except Exception:  # noqa: BLE001 - 锚点是增强面，故障不影响计划结果
            logger.debug("登记本轮计划锚点失败（忽略）", exc_info=True)
        return {"success": True, "plan": normalized, "explanation": str(params.get("explanation") or "")}

    async def _execute_computer_point_at(self, params: Dict) -> Dict:
        """T2 语义指向：自然语言目标 → 屏幕坐标（UIA 树优先，VLM 档灰度）。

        只产出坐标读数，不执行点击——点击仍走 computer_click 既有链（护栏/
        审计/补拍照旧）。UIA 档=前台（或指定标题）窗口控件树按名称包含匹配；
        VLM 档=既有 LLM 视觉通道（默认关，NEUROVA_CU_VLM_POINTING 开）。
        """
        from neurova.computer_use import get_computer_use_manager
        from neurova.computer_use import vlm_pointing

        target = str(params.get("target_description") or "").strip()
        if not target:
            return {"error": "缺少 target_description"}
        window_title = str(params.get("window_title") or "").strip() or None

        def _uiaLookup(description: str) -> Optional[Tuple[int, int]]:
            # UIA 档：控件树按名称包含匹配（快照序=树序，取首个命中确定性）；
            # 器械故障上抛由 resolveTargetPoint 按未命中降级。
            manager = self._desktop_uia()
            snap = manager.snapshot(window_title, None, None, None, None, False)
            needle = description.strip().lower()
            for el in snap.get("elements") or []:
                name = str(el.get("name") or "").strip().lower()
                if not name or needle not in name:
                    continue
                rect = el.get("rect") or {}
                rx, ry, rw, rh = rect.get("x"), rect.get("y"), rect.get("w"), rect.get("h")
                if None in (rx, ry, rw, rh):
                    continue
                return (int(rx) + int(rw) // 2, int(ry) + int(rh) // 2)
            return None

        llm_client = getattr(self._agent, "llm_client", None)

        def _vlmFn(prompt: str, image: bytes) -> str:
            # 生产 VLM 通道：agent 既有 llm_client（视觉输入走多模态消息）。
            import base64

            from neurova.mem_core import run_async_safely

            b64 = base64.b64encode(image).decode("utf-8")
            resp = run_async_safely(
                llm_client.chat([{
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url",
                         "image_url": {"url": f"data:image/png;base64,{b64}",
                                       "detail": "high"}},
                    ],
                }])
            )
            return str(getattr(resp, "content", "") or "")

        manager = get_computer_use_manager()
        screenshot_data = await asyncio.to_thread(manager.screenshot)
        if not screenshot_data:
            return {"error": "截图不可用（无桌面后端）"}

        res = vlm_pointing.resolveTargetPoint(
            screenshot_data,
            target,
            uiaLookup=_uiaLookup,
            vlmFn=_vlmFn if llm_client is not None else None,
        )
        # B5：带坐标的覆盖层标记（复用既有 computer_action 通道；无前端渲染时
        # 用 summary 文本/坐标退化）
        if res.get("state") == "measured":
            try:
                from neurova.computer_use import overlay as _overlay

                mark = _overlay.normalizeOverlayMark(
                    "point", {"x": res.get("x"), "y": res.get("y")}, label=target
                )
                overlayPayload = _overlay.buildOverlayPayload(mark)
                if overlayPayload:
                    res["overlay"] = overlayPayload
            except Exception:  # noqa: BLE001 - 覆盖层增强失败不影响定位结果
                logger.debug("overlay 构建失败（忽略）", exc_info=True)
        try:
            await self._emit_computer_event("computer_point_at", params, res)
        except Exception:  # noqa: BLE001 - 事件广播失败不影响结果
            logger.debug("computer_point_at 事件广播失败", exc_info=True)
        if res.get("state") == "measured":
            return {"success": True, **res, "note": "拿到坐标后用 computer_click 点击"}
        return {"success": False, **res}

    async def _execute_computer_doc_edit(self, params: Dict) -> Dict:
        """T4 结构化直写：工作区内 xlsx/xlsm/csv 按单元格引用批量直写+回读校验。

        - 路径经 _resolve_agent_path 工作区白名单（拒绝工作区外）；
        - 执行期持 desktop 车道（与 GUI 动作互斥，防边直写边被 GUI 改）；
        - 阻塞写放线程池；写后逐格回读比对，不一致如实报 mismatch。
        """
        from neurova.computer_use import structured_edit
        from neurova.computer_use.lane_mutex import (
            DESKTOP_LANE,
            LaneRefusal,
            currentLaneScope,
            get_lane_mutex,
        )

        file_path, err = self._resolve_agent_path(params.get("file_path", ""))
        if err:
            return {"error": err}
        # T4 工作区白名单：结构化直写仅限 agent 工作区（绝对路径也不放行——
        # _resolve_agent_path 对绝对路径是直通语义，这里按卡面收口）。
        from pathlib import Path as _Path

        workspace = getattr(self._agent, "workspace_path", None)
        if workspace:
            base = _Path(str(workspace)).resolve()
            resolved = _Path(str(file_path)).resolve()
            if resolved != base and base not in resolved.parents:
                return {
                    "error": (
                        f"路径越界: '{params.get('file_path')}' 不在 agent 工作区 "
                        f"{base} 内（结构化直写仅限工作区文件）"
                    )
                }
        cell_values = params.get("cell_values")
        if not isinstance(cell_values, dict) or not cell_values:
            return {"error": 'cell_values 必须是非空对象（如 {"A1": "值"}）'}
        sheet_name = params.get("sheet_name")

        try:
            with get_lane_mutex().hold(
                DESKTOP_LANE, scope=currentLaneScope(), owner="computer_doc_edit"
            ):
                result = await asyncio.to_thread(
                    structured_edit.editWorkbookCells,
                    file_path,
                    cell_values,
                    sheet_name,
                )
        except LaneRefusal as refusal:
            # 与 GUI 动作同一拒绝契约（面板/模型同形可判读）
            return {
                "success": False,
                "error": refusal.message,
                "guardrail": {"code": refusal.code, "lane": refusal.lane},
            }
        except Exception as e:  # noqa: BLE001 - 结构化直写失败如实回
            logger.error("computer_doc_edit 直写失败: %s", e)
            return {"error": str(e)}
        if not result.get("success"):
            logger.warning(
                "computer_doc_edit 回读不一致/被拒: %s", str(result)[:200]
            )
        return result

    async def _execute_computer_ssh_exec(self, params: Dict) -> Dict:
        """SSH 远程命令执行（Linux/macOS 远程 = SSH，无 GUI）。

        凭据（user/key/password）从当前用户的凭据分桶 platform=ssh 解析；host/command
        由调用方给。结果经 terminal 事件推面板渲染成 SSH 终端窗口。
        U1：首连主机公钥未经确认时弹主机确认卡（needs_host_confirmation），确认后重连；
        指纹变化 fail-closed 报 HOST_KEY_MISMATCH。
        U3：RemoteNotExecutedError 映射为结构化错误载荷（error_code/phase/retryable/executed）。
        """
        try:
            host = params.get("host")
            command = params.get("command", "")
            if not host:
                return {"error": "缺少 host 参数"}
            if not command:
                return {"error": "缺少 command 参数"}

            from neurova.computer_use.ssh_runner import (
                HostKeyConfirmationNeeded,
                HostKeyMismatchError,
                RemoteNotExecutedError,
                resolve_ssh_credentials,
                run_ssh_command,
            )

            # 凭据桶键必须与凭据 API（current_user["user_id"]）同源：优先请求级
            # identity_context（chat 流由 JWT user_id 注入），回退 agent 身份。
            # 否则按需卡存到真实用户桶、工具却读 default 桶 → 白存死循环。
            from neurova.core.identity_context import get_request_user_id

            user_id = get_request_user_id() or self._agent_identity()[0]
            _user_id, agent_id = self._agent_identity()

            def _has_cred(c: Dict) -> bool:
                return bool(c.get("user") or c.get("key_text") or c.get("password") or params.get("user"))

            creds = resolve_ssh_credentials(user_id, host)
            if not _has_cred(creds):
                # 弹按需凭据卡（WS computer_action 通道），随后有限轮询等待用户填写：
                # 凭据到位即在同一轮内继续执行（当场续跑），超时才以 needs_credential 终止。
                await self._emit_computer_event("computer_ssh_exec", params, {
                    "success": False, "needs_credential": True, "host": host,
                    "error": f"未配置主机 {host} 的 SSH 凭据，请在弹出的凭据卡中填写",
                })
                creds = await self._await_ssh_credential(user_id, host)
                if not _has_cred(creds):
                    return {
                        "success": False, "needs_credential": True, "host": host,
                        "error": f"等待主机 {host} 凭据超时，命令未执行",
                    }
            ssh_kwargs: Dict[str, Any] = {
                "user": params.get("user") or creds.get("user"),
                "port": int(params.get("port") or creds.get("port") or 22),
                "key_text": creds.get("key_text"),
                "password": creds.get("password"),
                # U8：park 开启时缺省执行预算放宽到 park 上限——长命令不再被
                # 缺省 60s 掐死，而是 park 到上限；显式 timeout 仍被尊重（钳到上限内）。
                "timeout": self._sshExecutionBudget(params),
                "agent_id": agent_id or "",
            }
            # W1b 注册制增量接入：已登记端点经统一分派漏斗；未登记走既有直连
            # （下方直连代码路径与接入前逐字节一致，漏斗只在命中登记时启用）。
            registered = self._findSshRemoteEndpoint(host, ssh_kwargs["port"])
            if registered is not None:
                return await self._sshExecViaFunnel(
                    registered, host, command, params, ssh_kwargs, user_id, agent_id)
            try:
                result = await asyncio.to_thread(run_ssh_command, host, command, **ssh_kwargs)
            except HostKeyConfirmationNeeded as hk:
                # U1：主机公钥未经用户确认（fail-closed）——弹主机确认卡征求用户，
                # 确认记录落库后原地重连一次。
                return await self._handleSshHostConfirmation(
                    host, command, hk, agent_id or "", params, run_ssh_command,
                    ssh_kwargs, user_id=user_id)
            except HostKeyMismatchError as hkm:
                # U1：指纹变化 fail-closed（审计 HIGH 已在 ssh_runner 策略内落）。
                return {
                    "success": False, "error_code": "HOST_KEY_MISMATCH",
                    "host": host, "port": hkm.port,
                    "fingerprint": hkm.fingerprint,
                    "stored_fingerprint": hkm.stored_fingerprint,
                    "error": str(hkm),
                }
            except RemoteNotExecutedError as rne:
                return self._sshNotExecutedPayload(rne, host, command)
            compact = self._sshCompactResult(result, host, command)
            await self._emitSshTerminalEvent(params, compact)
            # W1a：首次成功即登记进统一端点注册表（fail-soft；此后同端点走漏斗）。
            self._registerSshRemoteEndpoint(host, ssh_kwargs["port"], user_id, agent_id)
            return compact
        except Exception as e:
            logger.error("SSH 命令执行失败: %s", e)
            return {"error": f"SSH 命令执行失败: {str(e)}"}

    async def _execute_computer_dom_snapshot(self, params: Dict) -> Dict:
        """桌面控件树快照（观察优先：先快照拿 index，再按元素交互）"""
        try:
            manager = self._desktop_uia()
            result = await asyncio.to_thread(
                manager.snapshot,
                params.get("window_title"),
                int(params["max_nodes"]) if params.get("max_nodes") else None,
                int(params["max_depth"]) if params.get("max_depth") else None,
                int(params["root_index"]) if params.get("root_index") is not None else None,
                params.get("root_runtime_id"),
                bool(params.get("skeleton")),
                int(params["surface_hwnd"]) if params.get("surface_hwnd") is not None else None,
            )
            await self._emit_computer_event("computer_dom_snapshot", params, result)
            return result
        except Exception as e:
            logger.error("桌面快照失败: %s", e)
            return {"error": f"桌面快照失败: {str(e)}"}

    async def _execute_computer_list_windows(self, params: Dict) -> Dict:
        """枚举桌面顶层窗口（P2-6；观察面：定位目标窗口/确认应用在跑）"""
        try:
            manager = self._desktop_uia()
            result = await asyncio.to_thread(manager.list_windows)
            await self._emit_computer_event("computer_list_windows", params, result)
            return result
        except Exception as e:
            logger.error("窗口枚举失败: %s", e)
            return {"error": f"窗口枚举失败: {str(e)}"}

    async def _execute_computer_launch_app(self, params: Dict) -> Dict:
        """启动应用（J4）：name=Start Menu 本地化名 / executable=严格路径+argv。"""
        from neurova.computer_use import action_result as _ar, window_ops

        name = str(params.get("name") or "").strip()
        executable = str(params.get("executable") or "").strip()
        if bool(name) == bool(executable):
            result = {"success": False, "error": "name 与 executable 必须二选一",
                      "code": "missing_params"}
            _ar.attach(result, _ar.refused("win32", "missing_params"))
            await self._emit_computer_event("computer_launch_app", params, result)
            return result
        args = params.get("args")
        if args is not None and (
            not isinstance(args, list) or any(not isinstance(arg, str) for arg in args)
        ):
            result = {"success": False, "error": "args 必须是字符串数组",
                      "code": "missing_params"}
            _ar.attach(result, _ar.refused("win32", "missing_params"))
            await self._emit_computer_event("computer_launch_app", params, result)
            return result
        # §3.3-1：远程绑定下必须启动来宾应用，绝不落宿主 window_ops
        from neurova.computer_use import get_active_remote_desktop

        remoteManager = get_active_remote_desktop()
        if remoteManager is not None:
            try:
                remoteOutcome = await asyncio.to_thread(
                    remoteManager.launch_app, name or None, executable or None,
                    args or [], params.get("cwd"),
                )
            except Exception as exc:  # noqa: BLE001
                remoteOutcome = {"success": False, "error": f"远程启动失败: {exc}",
                                 "code": "backend_error"}
            if not isinstance(remoteOutcome, dict):
                remoteOutcome = {"success": False, "error": "远程启动返回格式异常",
                                 "code": "backend_error"}
            if remoteOutcome.get("success") is True:
                result = {
                    "success": True,
                    "target": str(remoteOutcome.get("target") or ""),
                    "pid": int(remoteOutcome.get("pid") or 0),
                    "note": "已在远程来宾启动；窗口是否出现请用 computer_list_windows / computer_verify 复核",
                }
                _ar.attach(result, _ar.build(
                    "remote", "unverifiable", delivery="background",
                    evidence=["delivery_ack"], retry="reobserve"))
            else:
                code = str(remoteOutcome.get("code") or "backend_error")
                if code not in _ar.REFUSAL_CODES:
                    code = "backend_error"
                result = {"success": False,
                          "error": str(remoteOutcome.get("error") or "远程启动失败"),
                          "code": code}
                _ar.attach(result, _ar.refused("remote", code))
            await self._emit_computer_event("computer_launch_app", params, result)
            if result.get("success"):
                await self._emit_action_refreshed_screenshot("computer_launch_app", params, result)
            return result
        try:
            if executable:
                outcome = await asyncio.to_thread(
                    window_ops.launchExecutable,
                    executable,
                    args or [],
                    params.get("cwd"),
                )
                target = outcome.get("executable") or executable
            else:
                shortcut, candidates = await asyncio.to_thread(
                    window_ops.resolveStartMenuApp, name
                )
                if shortcut is None:
                    if candidates:
                        result = {
                            "success": False,
                            "error": f"应用名匹配到多个候选，拒绝猜测: {name}",
                            "code": "ambiguous_ref",
                            "candidates": [p.stem for p in candidates[:10]],
                        }
                        _ar.attach(result, _ar.refused("win32", "ambiguous_ref"))
                    else:
                        result = {
                            "success": False,
                            "error": f"Start Menu 未找到应用: {name}",
                            "code": "ref_not_found",
                        }
                        _ar.attach(result, _ar.refused("win32", "ref_not_found"))
                    await self._emit_computer_event("computer_launch_app", params, result)
                    return result
                outcome = await asyncio.to_thread(window_ops.launchShortcut, shortcut)
                target = str(shortcut)
        except Exception as exc:  # noqa: BLE001 - 启动失败按后端错误
            result = {"success": False, "error": f"启动失败: {exc}",
                      "code": "backend_error"}
            _ar.attach(result, _ar.refused("win32", "backend_error"))
            await self._emit_computer_event("computer_launch_app", params, result)
            return result
        if not outcome.get("ok"):
            code = str(outcome.get("code") or "backend_error")
            if code not in _ar.REFUSAL_CODES:
                code = "backend_error"
            result = {"success": False, "error": str(outcome.get("error") or "启动失败"),
                      "code": code}
            _ar.attach(result, _ar.refused("win32", code))
            await self._emit_computer_event("computer_launch_app", params, result)
            return result
        result = {
            "success": True,
            "target": target,
            "pid": int(outcome.get("pid") or 0),
            "note": "启动已提交；窗口是否出现请用 computer_list_windows / computer_verify 复核",
        }
        _ar.attach(
            result,
            _ar.build("win32", "unverifiable", delivery="not_applicable",
                      evidence=["delivery_ack"], retry="reobserve"),
        )
        await self._emit_computer_event("computer_launch_app", params, result)
        await self._emit_action_refreshed_screenshot("computer_launch_app", params, result)
        return result

    async def _execute_computer_window_control(self, params: Dict) -> Dict:
        """窗口置前/改尺寸（J4）：先按 hwnd/title 唯一解析，再 Win32 操作并读回。"""
        from neurova.computer_use import action_result as _ar, window_ops

        action = str(params.get("action") or "").strip().lower()
        if action not in ("activate", "resize"):
            result = {"success": False, "error": "action 须为 activate|resize",
                      "code": "missing_params"}
            _ar.attach(result, _ar.refused("win32", "missing_params"))
            await self._emit_computer_event("computer_window_control", params, result)
            return result
        try:
            manager = self._desktop_uia()
            windows = await asyncio.to_thread(manager.list_windows, 200)
        except Exception as exc:  # noqa: BLE001
            result = {"success": False, "error": f"窗口枚举失败: {exc}",
                      "code": "backend_error"}
            _ar.attach(result, _ar.refused("win32", "backend_error"))
            await self._emit_computer_event("computer_window_control", params, result)
            return result
        if not windows.get("success", True):
            code = str(windows.get("action_result", {}).get("refusal_code") or "backend_error")
            result = {"success": False, "error": str(windows.get("error") or "窗口枚举失败"),
                      "code": code}
            _ar.attach(result, _ar.refused("win32", code))
            await self._emit_computer_event("computer_window_control", params, result)
            return result
        rows = [row for row in (windows.get("windows") or []) if isinstance(row, dict)]
        hwndParam = params.get("hwnd")
        matched = []
        if hwndParam is not None:
            try:
                targetHwnd = int(hwndParam)
            except (TypeError, ValueError):
                targetHwnd = 0
            if targetHwnd <= 0:
                result = {"success": False, "error": "hwnd 须为正整数",
                          "code": "missing_params"}
                _ar.attach(result, _ar.refused("win32", "missing_params"))
                await self._emit_computer_event("computer_window_control", params, result)
                return result
            matched = [row for row in rows
                       if int(row.get("hwnd") or 0) == targetHwnd]
        else:
            title = str(params.get("window_title") or "").strip().casefold()
            if not title:
                result = {"success": False,
                          "error": "缺少 window_title（或显式 hwnd）",
                          "code": "missing_params"}
                _ar.attach(result, _ar.refused("win32", "missing_params"))
                await self._emit_computer_event("computer_window_control", params, result)
                return result
            matched = [row for row in rows
                       if title in str(row.get("title") or "").casefold()]
        if not matched:
            result = {"success": False, "error": "未找到目标窗口",
                      "code": "ref_not_found"}
            _ar.attach(result, _ar.refused("win32", "ref_not_found"))
            await self._emit_computer_event("computer_window_control", params, result)
            return result
        if len(matched) > 1:
            result = {
                "success": False,
                "error": "窗口匹配不唯一，拒绝猜测（请用 hwnd 或更精确标题）",
                "code": "ambiguous_ref",
                "candidates": [
                    {"hwnd": row.get("hwnd"), "title": row.get("title"),
                     "pid": row.get("pid")}
                    for row in matched[:10]
                ],
            }
            _ar.attach(result, _ar.refused("win32", "ambiguous_ref"))
            await self._emit_computer_event("computer_window_control", params, result)
            return result
        target = matched[0]
        targetHwnd = int(target.get("hwnd") or 0)
        # §3.3-1：远程绑定下窗口操作走来宾 window_ops，绝不落宿主
        from neurova.computer_use import get_active_remote_desktop

        remoteManager = get_active_remote_desktop()
        try:
            if action == "activate":
                if remoteManager is not None:
                    outcome = await asyncio.to_thread(
                        remoteManager.window_control, "activate", targetHwnd)
                else:
                    outcome = await asyncio.to_thread(window_ops.activateWindow, targetHwnd)
            else:
                rect = params.get("rect")
                if not isinstance(rect, dict):
                    result = {"success": False,
                              "error": "resize 需要 rect {x,y,width,height}",
                              "code": "missing_params"}
                    _ar.attach(result, _ar.refused("win32", "missing_params"))
                    await self._emit_computer_event(
                        "computer_window_control", params, result
                    )
                    return result
                try:
                    rectTuple = (
                        int(rect["x"]), int(rect["y"]),
                        int(rect["width"]), int(rect["height"]),
                    )
                except (KeyError, TypeError, ValueError):
                    result = {"success": False,
                              "error": "rect 的 x/y/width/height 须为整数",
                              "code": "missing_params"}
                    _ar.attach(result, _ar.refused("win32", "missing_params"))
                    await self._emit_computer_event(
                        "computer_window_control", params, result
                    )
                    return result
                if remoteManager is not None:
                    outcome = await asyncio.to_thread(
                        remoteManager.window_control, "resize", targetHwnd, rectTuple)
                else:
                    outcome = await asyncio.to_thread(
                        window_ops.resizeWindow, targetHwnd, rectTuple
                    )
        except Exception as exc:  # noqa: BLE001
            result = {"success": False, "error": f"窗口操作失败: {exc}",
                      "code": "backend_error"}
            _ar.attach(result, _ar.refused("win32", "backend_error"))
            await self._emit_computer_event("computer_window_control", params, result)
            return result
        effect = str(outcome.get("effect") or "unverifiable")
        if effect == "refused":
            code = str(outcome.get("code") or "backend_error")
            if code not in _ar.REFUSAL_CODES:
                code = "backend_error"
            result = {"success": False, "error": str(outcome.get("reason") or "窗口操作被拒"),
                      "code": code}
            _ar.attach(result, _ar.refused("win32", code))
        elif effect == "confirmed":
            result = {"success": True, "hwnd": targetHwnd,
                      "title": target.get("title"), "rect": outcome.get("rect")}
            _ar.attach(result, _ar.confirmed("win32", "not_applicable", ["window_change"]))
        elif effect == "partial":
            result = {"success": True, "hwnd": targetHwnd,
                      "title": target.get("title"), "rect": outcome.get("rect"),
                      "warning": outcome.get("reason")}
            _ar.attach(result, _ar.build("win32", "partial", delivery="not_applicable",
                                         evidence=["window_change"]))
        elif effect == "suspected_noop":
            result = {"success": True, "hwnd": targetHwnd,
                      "title": target.get("title"),
                      "warning": outcome.get("reason")}
            _ar.attach(result, _ar.suspected_noop("win32", "not_applicable"))
        else:
            result = {"success": True, "hwnd": targetHwnd,
                      "title": target.get("title"),
                      "warning": outcome.get("reason")}
            _ar.attach(result, _ar.unverifiable("win32", "not_applicable"))
        await self._emit_computer_event("computer_window_control", params, result)
        await self._emit_action_refreshed_screenshot(
            "computer_window_control", params, result
        )
        return result

    async def _execute_computer_clipboard_get(self, params: Dict) -> Dict:
        """读取剪贴板文本（J10；CF_UNICODETEXT；截断如实标记）。"""
        from neurova.computer_use import get_computer_use_manager

        try:
            maxChars = max(1, min(int(params.get("max_chars") or 4096), 65536))
        except (TypeError, ValueError):
            result = {"success": False, "error": "max_chars 须为整数", "code": "missing_params"}
            await self._emit_computer_event("computer_clipboard_get", params, result)
            return result
        manager = get_computer_use_manager()
        text = await asyncio.to_thread(manager._getClipboardText)
        truncated = len(text) > maxChars
        if truncated:
            text = text[:maxChars]
        result = {
            "success": True,
            "text": text,
            "length": len(text),
            "truncated": truncated,
            "note": "剪贴板可能含敏感内容；仅用于当前任务，勿回显隐私",
        }
        await self._emit_computer_event("computer_clipboard_get", params, result)
        return result

    async def _execute_computer_clipboard_set(self, params: Dict) -> Dict:
        """写剪贴板文本（J10）：写后读回校验，confirmed/suspected_noop 如实分档。"""
        from neurova.computer_use import action_result as _ar, get_computer_use_manager

        text = params.get("text")
        if not isinstance(text, str):
            result = {"success": False, "error": "缺少 text（须为字符串）",
                      "code": "missing_params"}
            _ar.attach(result, _ar.refused("win32", "missing_params"))
            await self._emit_computer_event("computer_clipboard_set", params, result)
            return result
        manager = get_computer_use_manager()
        wrote = await asyncio.to_thread(manager._setClipboardText, text)
        if not wrote:
            result = {"success": False,
                      "error": "剪贴板写入失败（被占用/GlobalAlloc 失败）",
                      "code": "backend_error"}
            _ar.attach(result, _ar.refused("win32", "backend_error"))
            await self._emit_computer_event("computer_clipboard_set", params, result)
            return result
        readback = await asyncio.to_thread(manager._getClipboardText)
        result = {"success": True, "length": len(text)}
        if readback == text:
            _ar.attach(result, _ar.confirmed("win32", "not_applicable", ["value_readback"]))
        else:
            result["warning"] = "写后读回不一致（内容可能被其他进程覆盖）"
            _ar.attach(result, _ar.suspected_noop("win32", "not_applicable"))
        await self._emit_computer_event("computer_clipboard_set", params, result)
        return result

    async def _execute_computer_click_element(self, params: Dict) -> Dict:
        """按快照元素点击桌面控件（五级递降链，默认不抢焦点）"""
        try:
            manager = self._desktop_uia()
            result = await asyncio.to_thread(
                manager.click_element,
                params.get("index"),
                params.get("runtime_id"),
                params.get("window_title"),
                params.get("button", "left"),
                int(params["generation"]) if params.get("generation") is not None else None,
                int(params["surface_hwnd"]) if params.get("surface_hwnd") is not None else None,
            )
            success = result.get("success") is True
            if success:
                result["refreshed_screenshot"] = True
                result["note"] = ACTION_REFRESH_NOTE
                self._invalidateDesktopFrame()
            await self._emit_computer_event("computer_click_element", params, result)
            if success:
                await self._emit_action_refreshed_screenshot("computer_click_element", params, result)
            return result
        except Exception as e:
            logger.error("桌面元素点击失败: %s", e)
            return {"error": f"桌面元素点击失败: {str(e)}"}

    async def _execute_computer_set_value(self, params: Dict) -> Dict:
        """按快照元素向桌面控件写入文本（ValuePattern 优先）"""
        try:
            manager = self._desktop_uia()
            result = await asyncio.to_thread(
                manager.set_value,
                params.get("value"),
                params.get("index"),
                params.get("runtime_id"),
                params.get("window_title"),
                int(params["generation"]) if params.get("generation") is not None else None,
                int(params["surface_hwnd"]) if params.get("surface_hwnd") is not None else None,
            )
            success = result.get("success") is True
            if success:
                result["refreshed_screenshot"] = True
                result["note"] = ACTION_REFRESH_NOTE
                self._invalidateDesktopFrame()
            await self._emit_computer_event("computer_set_value", params, result)
            if success:
                await self._emit_action_refreshed_screenshot("computer_set_value", params, result)
            return result
        except Exception as e:
            logger.error("桌面控件赋值失败: %s", e)
            return {"error": f"桌面控件赋值失败: {str(e)}"}

    async def _execute_computer_som_snapshot(self, params: Dict) -> Dict:
        """截图 → SOM 编号标注：返回 marks（id/label/center）+ id2xy，标注图推面板。

        LLM 面向结果只含编号摘要（base64 撑爆上下文），标注图走 computer_action
        事件到分屏面板供人看；agent 据 marks 用 computer_click_mark 按编号点击。
        """
        try:
            from neurova.computer_use import get_computer_use_manager
            from neurova.computer_use.som import mark_screenshot

            manager = get_computer_use_manager()
            png = await asyncio.to_thread(manager.screenshot)
            if not png:
                return {"error": "SOM 快照失败：无可用截图后端"}
            marked = await asyncio.to_thread(mark_screenshot, png)
            marks = marked.get("marks") or []
            # 编号→坐标映射暂存：按会话隔离（原因见 _rememberSomMarks）
            self._rememberSomMarks(marked.get("id2xy") or {})
            result = {
                "success": True,
                "count": len(marks),
                "marks": [
                    {"id": m["id"], "center": m["center"], "label": m.get("label", "")}
                    for m in marks
                ],
                "note": (
                    "已生成编号标注图（见操作面板）。用 computer_click_mark(index=编号) "
                    "点击目标；有 UIA 树时优先 computer_dom_snapshot。"
                ),
            }
            # P1-1 帧权威：SOM 快照同样是观测，签发新帧供 click_mark 新鲜度校验
            try:
                from neurova.computer_use import frame_registry

                result["frame_id"] = frame_registry.issueFrame(
                    self._somSessionKey(), digest=frame_registry.frameDigest(png))
            except Exception:
                logger.debug("SOM 观测帧签发失败（不影响快照结果）", exc_info=True)
            await self._emit_computer_event(
                "computer_som_snapshot", params, result,
                screenshot_base64=marked.get("annotated_png_b64"),
            )
            return result
        except Exception as e:
            logger.error("SOM 快照失败: %s", e)
            return {"error": f"SOM 快照失败: {str(e)}"}

    async def _execute_computer_click_mark(self, params: Dict) -> Dict:
        """按 SOM 编号点击：id2xy 解算中心坐标 → 复用像素点击链（含 DPI 换算）。"""
        try:
            from neurova.computer_use import actions, get_computer_use_manager
            from neurova.computer_use import action_result as _ar

            # P1-1 帧权威：携带 frame_id 时先校验新鲜度（陈旧帧 fail-closed）
            frame_refusal = await self._checkDesktopFrame("computer_click_mark", params.get("frame_id"))
            if frame_refusal is not None:
                await self._emit_computer_event("computer_click_mark", params, frame_refusal)
                return frame_refusal

            id2xy = self._recallSomMarks()
            mid = str(params.get("index"))
            if mid not in id2xy:
                return {
                    "success": False,
                    "error": f"SOM 编号 {mid} 不在最近快照中（已过期或未快照），请重新 computer_som_snapshot",
                    "refusal_code": "stale_generation",
                }
            cx, cy = id2xy[mid]
            result = await asyncio.to_thread(
                actions.click_screenshot_point,
                get_computer_use_manager(),
                cx,
                cy,
                params.get("button", "left"),
            )
            if result.get("success") is True:
                result["refreshed_screenshot"] = True
                result["note"] = ACTION_REFRESH_NOTE
                _ar.attach(result, self._pixel_action_result())
                self._invalidateDesktopFrame()
            else:
                self._attachRemoteFailure(result)
            await self._emit_computer_event("computer_click_mark", params, result)
            if result.get("success"):
                await self._emit_action_refreshed_screenshot("computer_click_mark", params, result)
            return result
        except Exception as e:
            logger.error("SOM 编号点击失败: %s", e)
            return {"error": f"SOM 编号点击失败: {str(e)}"}

    def _record_desktop_audit(
        self, tool_name: str, params: Dict, result: Any, duration_ms: float
    ) -> None:
        """写一条桌面动作审计（元数据白名单，见 neurova/security/desktop_audit）。
        身份尽力解析，任何失败静默——审计永不阻断工具流。"""
        try:
            from neurova.security.desktop_audit import get_desktop_audit_store

            user_id, agent_id = self._agent_identity()
            session_id = getattr(self._agent, "current_session_id", None)
            get_desktop_audit_store().record_computer_action(
                tool_name,
                params,
                result,
                duration_ms,
                user_id=user_id,
                agent_id=agent_id,
                session_id=session_id,
            )
            # P2 录制旁路：显式 start 后收集成功变更动作的参数（不落 SQLite）
            from neurova.computer_use import desktop_recorder

            desktop_recorder.capture(
                tool_name, params, result,
                user_id=user_id, session_id=session_id,
            )
        except Exception:  # noqa: BLE001
            logger.debug("桌面动作审计记录失败（不阻断）", exc_info=True)

    def _desktop_uia(self):
        """桌面语义层 manager 解析（RS-1 远程路由对语义动作同样生效）。

        绑定远程会话时返回 RemoteComputerUseManager（snapshot/click_element/
        set_value 同签名，代理到来宾），否则本地 desktop_uia 单例。否则远程模式下
        截图/点击走来宾而控件树走本机 = 看错屏幕。"""
        from neurova.computer_use import get_active_remote_desktop

        remote = get_active_remote_desktop()
        if remote is not None:
            return remote
        from neurova.computer_use.desktop_uia import get_desktop_uia_manager

        return get_desktop_uia_manager()

    @staticmethod
    def _pixel_action_result() -> Dict:
        """像素动作（click/type/scroll/click_mark）的 ActionResult 档：远程会话绑定
        →route=remote/delivery=background（按被控端 ACK 映射，RA-5）；无 ACK 的旧
        来宾按存量 confirmed(delivery_ack)；本地→global_input/foreground 诚实档
        （pyautogui 无投递回执，建议=重新观察）。"""
        from neurova.computer_use import action_result as _ar, get_active_remote_desktop

        remote = get_active_remote_desktop()
        if remote is not None:
            from neurova.computer_use.remote_backend import remoteActionOutcome

            outcome = remoteActionOutcome(remote)
            if outcome is not None and outcome.get("effect") == "confirmed":
                return outcome
            return _ar.confirmed("remote", "background", ["delivery_ack"])
        return _ar.build("global_input", "unverifiable", delivery="foreground", retry="reobserve")

    @staticmethod
    def _ledgerTarget(tool_name: str, params: Dict) -> str:
        """§3.3-8：未核实动作台账 target 不回显键入/写入/命令文本。"""
        safeTargets = {
            "computer_type": "键入文本",
            "computer_set_value": "向桌面控件写入",
            "computer_paste": "粘贴文本",
            "computer_click_text": "按文本点击",
            "computer_shell": "执行 shell 命令",
            "computer_ssh_exec": "远程命令",
            "computer_doc_edit": "编辑文档",
        }
        return safeTargets.get(tool_name) or describe_computer_action(tool_name, params)

    @staticmethod
    def _attachRemoteFailure(result: Dict) -> Dict:
        """RA-5：远程动作失败时按被控端 ACK 附加结构化 refusal（权限/暂停/不支持）。"""
        try:
            from neurova.computer_use import action_result as _ar, get_active_remote_desktop

            remote = get_active_remote_desktop()
            if remote is None or not isinstance(result, dict):
                return result
            from neurova.computer_use.remote_backend import remoteActionOutcome

            outcome = remoteActionOutcome(remote)
            if outcome is not None and outcome.get("effect") == "refused":
                _ar.attach(result, outcome)
        except Exception:  # noqa: BLE001 - ACK 映射失败不改变失败事实
            logger.debug("远程失败 ACK 映射失败", exc_info=True)
        return result

    def _controlModeGate(self, tool_name: str) -> Optional[Dict]:
        """RA-3：会话级控制模式三态闸（view/background/operate + 滑动租约）。

        默认档等价现状（operate，零能力损失）；按会话/渠道显式授权或灰度。
        观察类（readOnly）任何档放行；其余按工具声明投影判定。
        """
        try:
            from neurova.computer_use import control_mode

            sessionKey = self._somSessionKey()
            if control_mode.fastPathAllows(sessionKey, tool_name):
                return None
            from neurova.auth.user_group_model import currentUserTenantId

            verdict = control_mode.gateTool(
                str(currentUserTenantId() or ""), sessionKey, tool_name
            )
        except Exception:  # noqa: BLE001 - 模式闸异常不阻断（默认档等价现状）
            return None
        if verdict is None:
            return None
        return self._gate_refusal(
            tool_name,
            verdict["code"],
            verdict.get("message") or verdict["code"],
            control_mode={
                "mode": verdict.get("mode"),
                "required": verdict.get("required"),
                "fallback": verdict.get("fallback"),
                "lease_remaining_seconds": verdict.get("lease_remaining_seconds", 0.0),
            },
        )

    def _desktopPauseGate(self, tool_name: str) -> Optional[Dict]:
        """RA-4：暂停位统一咽喉——覆盖全部 Agent 变更类控制工具（观察类照常）。

        素材：computer_* / device_* 中 readOnly 声明的工具不受暂停影响；其余
        （含 shell/SSH/远程会话/设备桥写入）在暂停期间拒绝**新调用**（在途不杀）。
        """
        try:
            from neurova.computer_use import desktop_pause

            if not desktop_pause.currentPaused():
                return None
            if tool_name.startswith(("computer_", "device_")):
                from neurova.builtin_tools import get_builtin_tool_capability

                capability = get_builtin_tool_capability(tool_name)
                if capability is not None and capability.readOnly:
                    return None
            owner = desktop_pause.currentPausedOwner()
            cause = (
                desktop_pause.currentPausedCause()
                if hasattr(desktop_pause, "currentPausedCause")
                else None
            )
            if cause == "physical_takeover":
                return self._gate_refusal(
                    tool_name,
                    "physical_takeover",
                    "本地用户已物理接管输入：Agent 已暂停并释放按住输入；需用户在本地恢复后再继续",
                )
            message = (
                "用户已暂停 Agent 控制" + (f"（{owner}）" if owner else "")
                + "：观察类照常；变更类工具（含 shell/SSH/设备桥）暂停期间拒绝新调用，恢复后再试"
            )
            return self._gate_refusal(tool_name, "desktop_paused", message)
        except Exception:  # noqa: BLE001 - 门禁异常不阻断（其余闸仍有暂停位）
            return None

    async def _checkDesktopFrame(self, tool_name: str, frame_id: Any) -> Optional[Dict]:
        """携带 frame_id 的坐标/基线动作先过帧新鲜度；过期/未知帧 fail-closed。

        RA-1 生命周期：快速窗直接放行；弹性窗抓一帧算指纹后由
        frame_registry.validateFrame 判定未变续期/变化拒绝；过期/代次/变化拒绝
        路径回带 new_frame_id（同一张新观测，供模型直接换用）。
        返回 None=放行（未携带=既有行为）；dict=结构化拒绝。
        """
        if not frame_id:
            return None
        from neurova.computer_use import frame_registry, get_computer_use_manager

        sessionKey = self._somSessionKey()
        fid = str(frame_id)
        manager = None
        png = None
        currentDigest = None
        screenSig = ""
        if frame_registry.needsLiveCheck(sessionKey, fid):
            try:
                manager = get_computer_use_manager()
                png = await asyncio.to_thread(manager.screenshot)
                currentDigest = frame_registry.frameDigest(png)
                meta = await self._readScreenMetadata(manager, forceRefresh=True)
                if meta:
                    screenSig = frame_registry.screenSignature(meta)
            except Exception:  # noqa: BLE001 - 核验抓帧失败按无法验证（fail-closed）
                logger.debug("弹性窗帧核验抓帧失败", exc_info=True)
        verdict = frame_registry.validateFrame(
            sessionKey, fid, currentDigest=currentDigest, screenSignature=screenSig
        )
        if verdict.ok:
            return None
        newFrameId = ""
        if verdict.reason in ("frame_expired", "frame_epoch_changed", "frame_changed"):
            # 拒绝路径顺手签发新观测帧（同一刷新取帧，不额外多抓一张）
            try:
                if manager is None:
                    manager = get_computer_use_manager()
                if png is None:
                    png = await asyncio.to_thread(manager.screenshot)
                if png:
                    meta2 = await self._readScreenMetadata(manager)
                    newFrameId = frame_registry.issueFrame(
                        sessionKey, {"screen": meta2},
                        digest=frame_registry.frameDigest(png),
                    )
            except Exception:  # noqa: BLE001 - 新帧签发失败不影响拒绝结果
                logger.debug("拒绝路径新帧签发失败", exc_info=True)
        messages = {
            "stale_frame": (
                "观测帧已过期或未知（画面可能已变化）——请先重新 "
                "computer_screenshot / computer_som_snapshot 获取新 frame_id，再携带它行动作"
            ),
            "frame_expired": "观测帧已超过有效期——请基于最新观测重新行动作",
            "frame_epoch_changed": (
                "桌面控制状态已变化（暂停/接管/远程切换/屏幕元数据变更），"
                "旧观测帧代次失效——请重新观察"
            ),
            "frame_changed": "画面在观测帧签发后已变化——请重新观察后再行动作",
        }
        message = messages.get(verdict.reason, messages["stale_frame"])
        if newFrameId:
            message += "（已签发新帧 new_frame_id，可直接携带它重试）"
        refusal = self._gate_refusal(
            tool_name, verdict.reason or "stale_frame", message
        )
        if newFrameId:
            refusal["new_frame_id"] = newFrameId
        return refusal

    @staticmethod
    async def _readScreenMetadata(manager: Any, forceRefresh: bool = False) -> Optional[Dict]:
        """读屏幕元数据（force_refresh 仅在弹性核验路径用，兼容旧替身签名）。"""
        try:
            if forceRefresh:
                try:
                    return await asyncio.to_thread(manager.screen_metadata, True)
                except TypeError:
                    pass
            return await asyncio.to_thread(manager.screen_metadata)
        except Exception:  # noqa: BLE001 - 元数据缺失按无签名
            return None

    def _invalidateDesktopFrame(self) -> None:
        """变更动作成功后失效本会话当前帧（画面已变，旧坐标不可信）。"""
        try:
            from neurova.computer_use import frame_registry

            frame_registry.invalidateFrame(self._somSessionKey())
        except Exception:  # noqa: BLE001 — 帧失效失败不影响动作结果
            logger.debug("桌面帧失效失败（不影响动作结果）", exc_info=True)

    def _acquireForegroundLease(self) -> Optional[str]:
        """P2-5：领取前台输入租约（跨会话互斥）。

        空闲→持有并返回本会话键；本会话已持有→重入放行；它 session 持有→None
        （调用方转 controller_busy 拒绝，retry=never）。
        C1-0：状态与锁单源在 foreground_lease 模块（REST 手动面同源消费）。
        """
        from neurova.computer_use.foreground_lease import acquireForegroundLease

        return acquireForegroundLease(self._somSessionKey())

    def _releaseForegroundLease(self, token: Optional[str]) -> None:
        """释放前台输入租约（仅本人持有才清，防误释放他人的）。

        C1-0：单源在 foreground_lease 模块（REST 手动面同源消费）。
        """
        from neurova.computer_use.foreground_lease import releaseForegroundLease

        releaseForegroundLease(token)

    def _ensureSomMarkStore(self) -> None:
        """懒建 SOM 映射存储（__new__ 绕过 __init__ 的测试构造兼容）。

        与 `_ensure_gate_runner` 同一条理由：本仓有用例不经 __init__ 造执行器，
        纯靠 __init__ 建属性会让读写路径抛 AttributeError，而处理器外层的
        `except Exception` 会把它折成 {"error": ...} —— 于是失败表现是
        "结果里没有 success"，看着像功能坏了一个键。
        """
        if getattr(self, "_somMarksLock", None) is None:
            self._somMarksLock = threading.RLock()
        if getattr(self, "_somMarksBySession", None) is None:
            self._somMarksBySession = OrderedDict()

    def _somSessionKey(self) -> str:
        """当前会话的 SOM 映射键；无会话上下文时落独立兜底槽，不与他人在共享槽撞。"""
        from neurova.core.turn_context import get_turn_session_id

        return get_turn_session_id() or "__no_session__"

    # ── A2/RA-2 操作幂等缓存（A2 加固批 + RA-2 四态/在途 claim）──
    # 高危工具携带可选 operation_id 时：claim 原子占位（同 ID 同参在途 → 拒
    # operation_in_flight；不确定+dirty → 拒 operation_indeterminate；同 ID 异参 →
    # operation_conflict；acked/delivered → 回放缓存 cached=true；not_delivered →
    # 允许同 ID 重做）。编排留在 execute 主管道（preflight 先于 U11 retryGate——
    # 幂等重入不是重试），helper 落本文件（tool_executor_impl 尺寸只减不增）。
    def _operationKeyParts(self, tool_name: str, params: Dict, operation_id: str):
        from neurova.auth.user_group_model import currentUserTenantId
        from neurova.computer_use import operation_cache as opcache

        return (
            str(currentUserTenantId()), self._somSessionKey(), tool_name,
            str(operation_id or "").strip(),
            opcache.paramsHash(tool_name, params),
        )

    def _operationPreflight(self, tool_name: str, params: Dict) -> Optional[Dict]:
        """幂等重入判定：命中缓存/冲突/在途/不确定直接返回短路结果，否则占位返回 None。

        缓存键租户段在此现取（currentUserTenantId 单源），模型参数不携带租户。
        """
        from neurova.computer_use.operation_cache import OPERATION_CACHED_TOOLS

        if tool_name not in OPERATION_CACHED_TOOLS:
            return None
        operation_id = str(params.get("operation_id") or "").strip()
        if not operation_id:
            return None
        from neurova.computer_use import operation_cache as opcache

        tenant, session, _, opId, pHash = self._operationKeyParts(
            tool_name, params, operation_id)
        try:
            claim = opcache.claimOperation(tenant, session, tool_name, opId, pHash)
        except opcache.OperationCacheError:
            logger.debug("operation_id 形状越界（%r），跳过幂等判定", operation_id, exc_info=True)
            return None
        if claim["action"] == "replay":
            cached = dict(claim["result"])
            cached["cached"] = True
            cached["delivery_state"] = claim["phase"]
            cached["dirty"] = False
            return cached
        if claim["action"] == "refuse":
            return claim["result"]
        return None

    def _operationCommit(self, tool_name: str, params: Dict, result: Dict) -> None:
        """真执行结果落终态（成功/ refused / unknown 按标记分类）；回带状态键。"""
        from neurova.computer_use.operation_cache import OPERATION_CACHED_TOOLS

        if tool_name not in OPERATION_CACHED_TOOLS:
            return
        operation_id = str(params.get("operation_id") or "").strip()
        if not operation_id:
            return
        from neurova.computer_use import operation_cache as opcache

        tenant, session, _, opId, pHash = self._operationKeyParts(
            tool_name, params, operation_id)
        try:
            outcome = opcache.completeOperation(
                tenant, session, tool_name, opId, pHash, result)
        except opcache.OperationCacheError:
            logger.debug("operation_id 形状越界（%r），跳过缓存", operation_id, exc_info=True)
            return
        if outcome and isinstance(result, dict):
            result.setdefault("delivery_state", outcome["phase"])
            result.setdefault("dirty", outcome["dirty"])

    def _operationAbort(
        self, tool_name: str, params: Dict, *,
        phase: str = "indeterminate", dirty: bool = True,
    ) -> None:
        """预检已占位但执行未发生/被中断：释放占位为指定终态（防卡死在途）。"""
        from neurova.computer_use.operation_cache import OPERATION_CACHED_TOOLS

        if tool_name not in OPERATION_CACHED_TOOLS:
            return
        operation_id = str(params.get("operation_id") or "").strip()
        if not operation_id:
            return
        from neurova.computer_use import operation_cache as opcache

        tenant, session, _, opId, pHash = self._operationKeyParts(
            tool_name, params, operation_id)
        try:
            opcache.completeOperation(
                tenant, session, tool_name, opId, pHash,
                {"success": False, "error": "调用未完成（未执行或被中断）"},
                phase=phase, dirty=dirty,
            )
        except opcache.OperationCacheError:
            logger.debug("operation_id 形状越界（%r），跳过占位释放", operation_id, exc_info=True)

    def _rememberSomMarks(self, id2xy: Dict[str, Any]) -> None:
        """按**会话**暂存编号→坐标映射。

        原实现是 `self._last_som_id2xy` 一个裸实例属性：无锁、无会话键，
        而 ToolExecutor 随 agent 长期存活 ⇒ 两个并发会话各自 som_snapshot 后，
        后者覆盖前者，于是前一个会话的 computer_click_mark 会按**别人那张图的坐标**
        点击。SOM 编号本身是按"量化中心+label"散列的确定值，两个会话完全可能
        拿到同一个 id 却指向不同元素 —— 这不是"点了没反应"，是"点错了还报成功"。
        与 G1 修掉的"轮次态挂 per-agent 单例"是同一病形。
        """
        key = self._somSessionKey()
        self._ensureSomMarkStore()
        with self._somMarksLock:
            self._somMarksBySession[key] = dict(id2xy or {})
            self._somMarksBySession.move_to_end(key)
            while len(self._somMarksBySession) > self._SOM_MARK_SESSIONS_KEPT:
                self._somMarksBySession.popitem(last=False)

    def _recallSomMarks(self) -> Dict[str, Any]:
        """取回本会话最近一次 SOM 快照的映射（别的会话存的看不到）。"""
        self._ensureSomMarkStore()
        with self._somMarksLock:
            return dict(self._somMarksBySession.get(self._somSessionKey()) or {})

    @staticmethod
    def _normalize_browser_result(result: Any) -> Dict:
        """BrowserResult(dataclass)/dict/None → LLM 面向的紧凑 dict（不含截图大对象）

        R1-2：后端自报 route 的结果自动附加 action_result 封闭契约
        （成功→confirmed，失败→精确拒绝码）；无 route 的历史路径不附加（不编造）。

        三种输入形态必须走**互斥**分支：原实现是 `if dict` 后接 `if None / else`，
        dict 没有 `to_dict()`，于是前面那一段的处理被 else 整段覆盖成
        "浏览器返回格式未知"——产出侧的具名原因被吞、成功读数被翻成失败。
        """
        if isinstance(result, dict):
            normalized = dict(result)
            # 摘大对象、留痕迹：图本身走请求级旁路（绝不入历史），但感知门要能判断
            # "这一次到底有没有图"，所以摘掉时要留下 has_image。
            if normalized.pop("image_base64", None):
                normalized["has_image"] = True
            if normalized.get("error"):
                normalized["success"] = False
        elif result is None:
            normalized = {"success": False, "error": "浏览器管理器不可用"}
        else:
            to_dict = getattr(result, "to_dict", None)
            if not callable(to_dict):
                normalized = {"success": False, "error": "浏览器返回格式未知"}
            else:
                normalized = dict(to_dict())
                if normalized.pop("has_screenshot", None):
                    normalized["has_image"] = True
                if not normalized.get("success") and not normalized.get("error"):
                    normalized["error"] = "浏览器操作失败"
        try:
            from neurova.computer_use.action_result import derive_from_browser_result

            action_result = derive_from_browser_result(normalized)
            if action_result:
                normalized["action_result"] = action_result
        except Exception:  # noqa: BLE001 - 契约推导失败不影响主结果
            pass
        return normalized

    async def _emit_computer_event(
        self,
        tool_name: str,
        params: Dict,
        result: Dict,
        screenshot_base64: Optional[str] = None,
        terminal: Optional[Dict[str, Any]] = None,
    ) -> None:
        """电脑/浏览器操作实时事件广播（computer_action）

        通过 SessionSyncManager 推送到会话 WS，驱动聊天页分屏面板；
        广播失败静默处理，绝不影响工具执行主流程。
        terminal={command,stdout,stderr} 时前端渲染终端视图（SSH/shell 窗口）。

        本函数同时是 **T-09 的生产者接缝**：截图进本轮的感知槽、快照类工具的
        具名失败标成感知缺口。这两笔账必须打在 WS 前置守卫**之前**——
        模型侧要不要图与前端在不在完全无关，早退就会把图丢掉。
        """
        from neurova.core.turn_context import (
            markTurnPerceptionGap,
            offerTurnPerceptionImage,
        )

        if screenshot_base64:
            offerTurnPerceptionImage(screenshot_base64, tool_name)
        if isinstance(result, dict) and tool_name in _PERCEPTION_SNAPSHOT_TOOLS \
                and not result.get("success"):
            markTurnPerceptionGap(tool_name)
        session_id = getattr(self._agent, "current_session_id", None)
        if session_id and screenshot_base64:
            from neurova.computer_use import action_refresh

            action_refresh.rememberEmittedShot(session_id, screenshot_base64)

        if tool_name not in COMPUTER_USE_TOOLS:
            return
        # B2：轮级只看不做连击（只读观察 +1 / 动作清零；补拍事件不重复计）
        try:
            if not (isinstance(result, dict) and result.get("refreshed")):
                from neurova.computer_use import task_state

                task_state.noteComputerTool(tool_name)
        except Exception:  # noqa: BLE001 - 状态记账失败忽略
            logger.debug("轮级电脑状态记账失败（忽略）", exc_info=True)
        if not session_id:
            return
        # J7：未核实动作索引——只记账不评判；完成前由 computer_status /
        # computer_verify(resolves=...) 消费。effect 白名单在 ledger 内。
        if isinstance(result, dict):
            actionResult = result.get("action_result")
            if isinstance(actionResult, dict):
                from neurova.computer_use.fast_batch import inFastBatch

                # 快批内步骤不逐条记账：由 step_executor 按每步最终档写一条
                # （带稳定 action_id），避免旧 unverifiable 提前入账/重复条目。
                if not inFastBatch():
                    try:
                        from neurova.auth.user_group_model import currentUserTenantId
                        from neurova.computer_use import verification_ledger

                        verification_ledger.record(
                            str(currentUserTenantId() or ""),
                            str(session_id),
                            tool=tool_name,
                            actionResult=actionResult,
                            actionId=str(result.get("action_id") or ""),
                            target=self._ledgerTarget(tool_name, params),
                        )
                    except Exception:  # noqa: BLE001 - 索引失败不改变工具结果
                        logger.debug("未核实动作索引写入失败（忽略）", exc_info=True)
        try:
            from neurova.sync.session_sync_manager import (
                EventType,
                SessionEvent,
                SYSTEM_ACTOR_AGENT,
                get_session_sync_manager,
            )

            # B1-a（加固批）：出口打码——params 敏感键值与 summary 内联凭据形态
            # （sshpass -p / --password=）替换为 ***；打码只在 WS/日志出口做，
            # 不碰执行路径（模型原文参数照常执行）。maskSensitiveParams 返回
            # 拷贝，后续按需键不因打码丢失（打码不删键）。
            from neurova.security.emit_masking import maskSensitiveParams, maskSensitiveText

            overlayPayload = result.get("overlay") if isinstance(result, dict) else None
            summaryText = describe_computer_action(tool_name, params)
            if isinstance(overlayPayload, dict) and overlayPayload.get("summary"):
                summaryText = str(overlayPayload["summary"])
            payload: Dict[str, Any] = {
                "tool": tool_name,
                "params": maskSensitiveParams(params),
                "success": bool(result.get("success")) if isinstance(result, dict) else False,
                "summary": maskSensitiveText(summaryText),
                "timestamp": datetime.now().isoformat(),
            }
            error = result.get("error") if isinstance(result, dict) else None
            if error:
                payload["error"] = str(error)
            url = result.get("url") if isinstance(result, dict) else None
            if url:
                payload["url"] = url
            if screenshot_base64:
                payload["screenshot"] = screenshot_base64
            if terminal:
                # §3.3-8：terminal 载荷同样走出口打码（内联凭据形态）
                payload["terminal"] = maskSensitiveParams(terminal)
            # 按需凭据卡触发：computer_ssh_exec 缺凭据 → 经 WS computer_action 通道透传
            if isinstance(result, dict) and result.get("needs_credential"):
                payload["needs_credential"] = True
                payload["host"] = result.get("host")
            # U1 主机确认卡：首连公钥未确认 → 指纹/端口/密钥类型随卡透传
            #（前端渲染确认对话框，确认动作经 SshHostStore.mark_confirmed 落库）；
            # agent_id 随卡透传——前端确认时回带（known_hosts 按 agent 分桶）
            if isinstance(result, dict) and result.get("needs_host_confirmation"):
                payload["needs_host_confirmation"] = True
                payload["host"] = result.get("host")
                payload["port"] = result.get("port")
                payload["fingerprint"] = result.get("fingerprint")
                payload["key_type"] = result.get("key_type")
                payload["agent_id"] = result.get("agent_id")
            # R0-3 刷新标记 + R1-2 动作结果契约（新增字段，旧前端不受影响）
            if isinstance(result, dict) and result.get("refreshed"):
                payload["refreshed"] = True
            action_result = result.get("action_result") if isinstance(result, dict) else None
            if isinstance(action_result, dict):
                payload["action_result"] = action_result
            # B5：覆盖层带坐标标记（point/box/circle/arrow，无像素；无前端 overlay 时
            # payload.overlay.summary 即文本/坐标退化说明，同时已作为 summary 下行）
            if isinstance(overlayPayload, dict):
                payload["overlay"] = overlayPayload
            # 增强③：窗口清单进载荷（computer_list_windows 的前端表格数据源）；
            # 按需出现——其它工具的广播不带 windows 键。
            windows = result.get("windows") if isinstance(result, dict) else None
            if isinstance(windows, list) and windows:
                payload["windows"] = windows
            # AD 批增强：dom_snapshot 快照质量元信息随行（确有截断/骨架/下钻才出现，
            # 完整树不带——与结果侧"未超限就静"同纪律），供分屏面板展示快照可信度。
            if tool_name == "computer_dom_snapshot" and isinstance(result, dict):
                snap_meta: Dict[str, Any] = {
                    "truncated": bool(result.get("truncated")),
                    "depth_truncated": bool(result.get("depth_truncated")),
                    "skeleton": bool(result.get("skeleton")),
                    "subtree_truncated_count": sum(
                        1
                        for el in (result.get("elements") or [])
                        if isinstance(el, dict) and el.get("subtree_truncated")
                    ),
                }
                if result.get("depth_truncated"):
                    snap_meta["observed_max_depth"] = result.get("observed_max_depth")
                if result.get("omitted_count") is not None:
                    snap_meta["omitted_count"] = result.get("omitted_count")
                if result.get("drilled_from") is not None:
                    snap_meta["drilled_from"] = result.get("drilled_from")
                # 卡 B：surface 上下文随快照质量一并下行（确在看/可等 surface 才出现）
                if isinstance(result.get("surfaces"), list) and result["surfaces"]:
                    snap_meta["surfaces_count"] = len(result["surfaces"])
                if isinstance(result.get("surface"), dict):
                    snap_meta["surface_kind"] = result["surface"].get("kind")
                    snap_meta["surface_hwnd"] = result["surface"].get("hwnd")
                if (
                    snap_meta["truncated"]
                    or snap_meta["depth_truncated"]
                    or snap_meta["skeleton"]
                    or "drilled_from" in snap_meta
                    or "surfaces_count" in snap_meta
                    or "surface_kind" in snap_meta
                ):
                    payload["snapshot_meta"] = snap_meta

            mgr = get_session_sync_manager()
            mgr.register_or_create_session(session_id=session_id, user_id=SYSTEM_ACTOR_AGENT)
            event = SessionEvent(
                event_type=EventType.COMPUTER_ACTION,
                session_id=session_id,
                source_channel="tool",
                payload=payload,
            )
            await mgr.broadcast_event(session_id, event)
        except Exception as e:  # noqa: BLE001 - 广播失败不影响主流程
            logger.debug("computer_action 事件广播失败 (%s): %s", tool_name, e)

    async def _emit_action_refreshed_screenshot(
        self,
        tool_name: str,
        params: Dict,
        result: Dict,
        *,
        preCapturedPayload: Any = None,
    ) -> None:
        """R0-3：成功动作后自动补拍一张并推给面板（观察闭环）。

        截图只走 computer_action WS 旁路（双通道契约不变，base64 不进 LLM 结果）；
        事件带 refreshed=True，前端据此更新最近一条动作的画面而非新开日志行。
        任何失败静默——刷新是增强，绝不影响动作主流程。

        AS-E9：`preCapturedPayload` 提供已 settle 的批末帧（PIL 图/字节）时，直接
        在内存降档为预览 JPEG 并推送，免再抓一次 screenshot / 再等首探；不可用
        或编码失败则回退既有 `waitForActionRefresh` 自适应等待路径。

        **本函数是补拍面的唯一入口守卫**：未声明 `interactive_desktop` 的工具直接
        短路。否则名单只是文档，误调一处就多发一张截图而无人可读。
        """
        if tool_name not in computerActionRefreshTools():
            return
        try:
            from neurova.computer_use.fast_batch import inFastBatch

            if inFastBatch():
                return  # 快批步骤不各自补拍，由 computer_fast 批末统一刷新一次
        except Exception:  # noqa: BLE001 - 标记不可读按原行为刷新
            pass
        try:
            data = None
            if preCapturedPayload is not None:
                data = await asyncio.to_thread(
                    _encodeRefreshPreview, preCapturedPayload
                )
            if not data:
                from neurova.computer_use import action_refresh, get_computer_use_manager

                manager = get_computer_use_manager()
                agent = getattr(self, "_agent", None)
                sessionId = getattr(agent, "current_session_id", None) if agent is not None else None
                baselineBytes = action_refresh.lastEmittedShot(sessionId) if sessionId else None
                # E1-0（加固批）：补拍是面板预览（"看变化不看细节"），降档 JPEG+长边
                # 1600——base64 体积约降一个量级；帧权威路径（computer_screenshot/
                # computer_wait）不传降档参数，坐标语义不变
                # AS-E2：画面在首探窗口已变化即返回面板帧；未变化保留既有 500ms 上限
                data = await action_refresh.waitForActionRefresh(
                    baselineBytes,
                    lambda: manager.screenshot(
                        None,
                        jpeg_quality=REFRESH_PREVIEW_JPEG_QUALITY,
                        max_edge=REFRESH_PREVIEW_MAX_EDGE,
                    ),
                    delaySeconds=float(ACTION_REFRESH_DELAY_SECONDS),
                )
            if not data:
                return
            import base64

            refreshed_result = dict(result)
            refreshed_result["refreshed"] = True
            await self._emit_computer_event(
                tool_name,
                params,
                refreshed_result,
                screenshot_base64=base64.b64encode(data).decode("utf-8"),
            )
        except Exception as e:  # noqa: BLE001
            logger.debug("动作刷新截图回传失败 (%s): %s", tool_name, e)

    def _sessionProcess(self, session_id) -> Any:
        """只读本执行器所属会话的进程句柄，供取消树清算；不接受调用方身份参数。"""
        from neurova.execution_engine.shell_sessions import get_shell_session_manager

        user_id, agent_id = self._agent_identity()
        manager = get_shell_session_manager()
        session = next(
            (item for item in manager._sessions.values()
             if item.session_id == int(session_id)
             and item.owner_user_id == str(user_id)
             and item.owner_agent_id == str(agent_id or "")),
            None,
        )
        return getattr(session, "proc", None)

    def _registerSessionTreeReaper(self, session_id) -> None:
        """U10：把 exec_command 会话进程树的清算挂到本轮取消令牌（kill_tree 单源）。

        会话 pid 取自 ShellSessionManager 在册会话（会话进程句柄归其所有，
        此处只读 pid 不接管句柄）；令牌置位（工具超时 KILL / 用户停止）时
        经 reapToolProcessTree 按树清算，失败自动降级逐 pid terminate。
        """
        try:
            if session_id in (None, ""):
                return
            from neurova.core.cancel_token import (
                currentCancelEpoch,
                registerKillAction,
            )
            proc = self._sessionProcess(session_id)
            pid = getattr(proc, "pid", None)
            if not pid:
                return
            registerKillAction(lambda: reapToolProcessTree(int(pid)), currentCancelEpoch())
        except Exception as e:  # noqa: BLE001 - 注册失败只影响树清算覆盖面，不阻断会话
            logger.debug("exec 会话树清算注册失败: %s", e)

    @staticmethod
    def _sshExecutionBudget(params: Dict) -> float:
        """U8：ssh 执行预算解析。

        park 开启（缺省）：未显式给 timeout → 放宽到 park 上限（800s），
        长命令由 park 面接管而非被缺省 60s 掐死；显式 timeout 被尊重但钳到
        上限内。park 关闭：维持原缺省 60s（既有行为零变化）。
        """
        raw = params.get("timeout")
        try:
            explicit = float(raw) if raw is not None else None
        except (TypeError, ValueError):
            explicit = None
        if not tool_park.toolParkEnabled():
            return explicit if explicit is not None else 60.0
        cap = tool_park.parkMaxSeconds()
        if explicit is None:
            return cap
        return min(explicit, cap)

    @staticmethod
    def _sshCompactResult(result: Dict, host: str, command: str) -> Dict:
        """SSH 执行结果 → 面板/模型共用的紧凑形态。"""
        return {
            "success": result.get("returncode") == 0,
            "returncode": result.get("returncode", -1),
            "stdout": result.get("stdout", ""),
            "stderr": result.get("stderr", ""),
            "command": command,
            "host": host,
        }

    async def _emitSshTerminalEvent(self, params: Dict, compact: Dict) -> None:
        """SSH 结果推终端窗口（terminal 视图渲染进分屏面板）。"""
        await self._emit_computer_event(
            "computer_ssh_exec", params, compact,
            terminal={
                "command": compact.get("command", ""),
                "stdout": compact.get("stdout", ""),
                "stderr": compact.get("stderr", ""),
                "host": compact.get("host", ""),
                "exit": compact.get("returncode", -1),
            },
        )

    @classmethod
    def _sshNotExecutedPayload(cls, rne, host: str, command: str) -> Dict:
        """U3：RemoteNotExecutedError → 结构化错误载荷（模型/前端据此判断可否重试）。

        executed=False=确认未执行可重试；executed="unknown"=已获部分输出后中断，
        retryable=False，不可盲目重试。
        """
        return cls._sshNotExecutedEnvelope(
            phase=rne.phase, retryable=rne.retryable, executed=rne.executed,
            error=str(rne), host=host, command=command)

    @staticmethod
    def _sshNotExecutedEnvelope(*, phase: str, retryable: bool, executed: Any,
                                error: str, host: str, command: str,
                                holdAttempts: int = 0, holdElapsedMs: int = 0) -> Dict:
        """U3 结构化载荷单源构造（直连异常与漏斗信封共用同一对外形状）。

        holdAttempts/holdElapsedMs 仅漏斗路径携带（离线 hold 实测重试次数与累计
        等待毫秒）；直连异常路径不带这两个键，存量载荷逐字节不变。
        """
        payload: Dict[str, Any] = {
            "success": False,
            "error_code": "REMOTE_NOT_EXECUTED",
            "phase": phase,
            "retryable": retryable,
            "executed": executed,
            "error": error,
            "command": command,
            "host": host,
        }
        # A1（加固批）：unknown 档把"副作用可能已发生"从 error 文本升为结构化
        # 字段——模型/前端直接读 side_effect_possible 与 retry=never，不再解析
        # 叙述文本；False 档（确认未执行）显式 False，词表不缺位。
        if executed == "unknown":
            payload["side_effect_possible"] = True
            payload["retry"] = "never"
        else:
            payload["side_effect_possible"] = False
        if holdAttempts or holdElapsedMs:
            payload["holdAttempts"] = holdAttempts
            payload["holdElapsedMs"] = holdElapsedMs
        return payload

    # ── W1a/W1b：SSH 端点统一注册表登记 + 统一分派漏斗接线 ──

    @staticmethod
    def _findSshRemoteEndpoint(host: str, port: int):
        """查已登记 SSH 端点（租户段内按自然键 kind+name 匹配）。

        注册制增量接入：未登记或查询故障 → None，调用方走既有直连路径
        （存量行为零变化）；登记后的同端点自动改经统一分派漏斗。
        """
        try:
            from neurova.auth.user_group_model import currentUserTenantId
            from neurova.remote_exec.registry import KIND_SSH, getRemoteEndpointRegistry

            matches = getRemoteEndpointRegistry().findEndpoints(
                tenantId=currentUserTenantId(), kind=KIND_SSH, name=f"ssh:{host}:{port}")
            return matches[0] if matches else None
        except Exception:
            logger.warning("SSH 端点查询失败（按未登记走直连）: %s:%s", host, port,
                           exc_info=True)
            return None

    @staticmethod
    def _registerSshRemoteEndpoint(host: str, port: int, user_id: str, agent_id) -> None:
        """W1a：SSH 端点登记进统一注册表（首次成功即登记；fail-soft 不阻断工具）。

        不存明文凭据：connectionRef 只记凭据桶引用名（ssh-bucket:<uid>:<host>）；
        健康度由分派漏斗的 markEndpointSeen 维护（直连首登为 unknown，漏斗成功
        即回写 online）。
        """
        try:
            from neurova.auth.user_group_model import currentUserTenantId
            from neurova.remote_exec.registry import (
                KIND_SSH,
                RemoteEndpoint,
                getRemoteEndpointRegistry,
            )

            getRemoteEndpointRegistry().registerEndpoint(RemoteEndpoint(
                endpointId="",
                kind=KIND_SSH,
                name=f"ssh:{host}:{port}",
                ownerId=str(agent_id or ""),
                tenantId=currentUserTenantId(),
                capabilities={"exec": True},
                connectionRef=f"ssh-bucket:{user_id}:{host}",
            ))
        except Exception:
            logger.warning("SSH 端点登记失败（不阻断工具）: %s:%s", host, port,
                           exc_info=True)

    async def _sshExecViaFunnel(
        self, endpoint, host: str, command: str, params: Dict,
        ssh_kwargs: Dict[str, Any], user_id: str, agent_id,
    ) -> Dict:
        """W1b：已登记端点经统一分派漏斗执行（准入/统一信封/离线 hold/审计事件）。

        执行体与直连路径同源（run_ssh_command）；U1 主机确认卡与指纹冲突经
        transparentExceptions 原样上抛，沿用既有弹卡/fail-closed 分支。
        dispatch 同步阻塞（含 hold 睡眠），整体 asyncio.to_thread 包装。
        """
        from neurova.computer_use.ssh_runner import (
            HostKeyConfirmationNeeded,
            HostKeyMismatchError,
            run_ssh_command,
        )
        from neurova.remote_exec.dispatch import RemoteDispatchError, dispatchRemoteCall

        def _executor(_params: Dict) -> Dict:
            return run_ssh_command(host, command, **ssh_kwargs)

        def _onEvent(name: str, payload: Dict[str, Any]) -> None:
            # 漏斗生命周期事件走结构化日志通道（轻量审计；不含凭据与输出全文）。
            # 不推 WS：前端无该事件渲染面，日志即可审计与 live-verify 取证。
            try:
                logger.info("[REMOTE_DISPATCH] %s %s", name,
                            json.dumps(payload, ensure_ascii=False,
                                       sort_keys=True, default=str))
            except Exception:  # noqa: BLE001 - 审计日志失败不阻断执行
                pass

        try:
            result = await asyncio.to_thread(
                dispatchRemoteCall,
                toolName="computer_ssh_exec",
                params={"command": command},
                endpoint=endpoint,
                executor=_executor,
                requiredCapability="exec",
                onEvent=_onEvent,
                transparentExceptions=(HostKeyConfirmationNeeded, HostKeyMismatchError),
            )
        except HostKeyConfirmationNeeded as hk:
            # U1：公钥未经确认——弹主机确认卡，确认后原地重连一次。
            return await self._handleSshHostConfirmation(
                host, command, hk, str(agent_id or ""), params,
                run_ssh_command, ssh_kwargs, user_id=user_id)
        except HostKeyMismatchError as hkm:
            # U1：指纹变化 fail-closed（审计 HIGH 已在 ssh_runner 策略内落）。
            return {
                "success": False, "error_code": "HOST_KEY_MISMATCH",
                "host": host, "port": hkm.port,
                "fingerprint": hkm.fingerprint,
                "stored_fingerprint": hkm.stored_fingerprint,
                "error": str(hkm),
            }
        except RemoteDispatchError as rde:
            # 准入拒绝（capability_missing 等）：结构化拒绝，不崩不吞（U12 风格）。
            payload = toolUnsupportedResult(
                f"远程端点拒绝执行: {rde}",
                supported=sorted((endpoint.capabilities or {}).keys()),
            )
            payload.update({
                "remote_dispatch_reason": rde.reason,
                "retryable": rde.retryable,
                "details": rde.details,
                "host": host,
                "command": command,
            })
            return payload
        if result.ok:
            compact = self._sshCompactResult(result.output, host, command)
            await self._emitSshTerminalEvent(params, compact)
            return compact
        # ok=False：executed=False（如 hold 耗尽）→ retryable 透传；
        # executed="unknown"（已获部分输出）→ 恒不可盲目重试。
        return self._sshNotExecutedEnvelope(
            phase=result.phase,
            retryable=bool(result.retryable) if result.executed is False else False,
            executed=result.executed,
            error=result.error or "",
            host=host,
            command=command,
            holdAttempts=result.holdAttempts,
            holdElapsedMs=result.holdElapsedMs,
        )

    async def _handleSshHostConfirmation(
        self, host: str, command: str, hk, agent_id: str, params: Dict,
        run_ssh_command, ssh_kwargs: Dict[str, Any], user_id: str = "",
    ) -> Dict:
        """U1 主机确认卡：与按需凭据卡同通道同形态（WS computer_action 弹卡 + 有限轮询）。

        首连公钥未确认 → 弹卡展示指纹，轮询等待确认记录进 SshHostStore
        （用户在前端确认卡上确认后，确认动作经 mark_confirmed 落库）；
        确认到位 → 原地重连一次；超时 → 以 needs_host_confirmation 终止，命令未执行。
        """
        from neurova.computer_use.ssh_runner import RemoteNotExecutedError
        from neurova.security.ssh_host_store import get_ssh_host_store

        store = get_ssh_host_store()
        await self._emit_computer_event("computer_ssh_exec", params, {
            "success": False, "needs_host_confirmation": True,
            "host": host, "port": hk.port,
            "fingerprint": hk.fingerprint, "key_type": hk.key_type,
            "agent_id": agent_id,
            "error": (f"主机 {host}:{hk.port} 首次连接，公钥指纹 {hk.fingerprint}，"
                      f"请在确认卡中核对后确认"),
        })
        if not await self._awaitSshHostConfirmation(
                store, agent_id, host, hk.port, hk.fingerprint):
            return {
                "success": False, "needs_host_confirmation": True,
                "host": host, "port": hk.port, "fingerprint": hk.fingerprint,
                "error": f"等待主机 {host} 公钥确认超时，命令未执行",
            }
        try:
            result = await asyncio.to_thread(run_ssh_command, host, command, **ssh_kwargs)
        except RemoteNotExecutedError as rne:
            return self._sshNotExecutedPayload(rne, host, command)
        compact = self._sshCompactResult(result, host, command)
        await self._emitSshTerminalEvent(params, compact)
        # W1a：确认后重连成功也是首次成功——同样登记进统一注册表（fail-soft）。
        self._registerSshRemoteEndpoint(
            host, int(ssh_kwargs.get("port") or 22), user_id, agent_id)
        return compact

    async def _awaitSshHostConfirmation(
        self, store, agent_id: str, host: str, port: int, fingerprint: str,
        timeout: float = 90.0, interval: float = 1.5,
    ) -> bool:
        """主机确认卡弹出后有限轮询确认记录（与 _await_ssh_credential 同形态）。

        确认记录（指纹一致）出现即 True；超时 False。本方法只读——写入方是
        前端确认动作（经确认接口调 SshHostStore.mark_confirmed）。
        """

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            await asyncio.sleep(interval)
            entry = store.lookup(agent_id, host, port)
            if entry and entry.get("key_fingerprint") == fingerprint:
                return True
        return False

    async def _await_ssh_credential(
        self, user_id: str, host: str, timeout: float = 90.0, interval: float = 1.5
    ) -> Dict:
        """按需凭据卡弹出后有限轮询等待用户填写该主机凭据（当场续跑）。

        凭据到位返回 creds dict；超时返回 {}（调用方据此以 needs_credential 终止）。
        轮询读的是与凭据 API 同一用户桶（identity_context user_id），故卡存即被读到。
        """

        from neurova.computer_use.ssh_runner import resolve_ssh_credentials

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            await asyncio.sleep(interval)
            creds = resolve_ssh_credentials(user_id, host)
            if creds.get("user") or creds.get("key_text") or creds.get("password"):
                return creds
        return {}
