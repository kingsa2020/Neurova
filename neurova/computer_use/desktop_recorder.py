# -*- coding: utf-8 -*-
"""CUA 操作录制（P2）：把连续的桌面/浏览器动作收进内存缓冲。

设计约束（用户拍板）：
- **不新建录制/回放运行时**：录制只在工具审计咽喉旁路收集参数，停止时把
  步骤写进 neurflow 工作流草稿；回放由既有 `workflow_execute` → `builtin:agent`
  节点重新观察界面后执行，不另造坐标回放引擎。
- 不落 SQLite：缓冲是进程内状态，按（user, session）隔离，重启即失效——
  这是有意为之（录制是短周期动作，不是设备历史；设备历史读既有审计台账）。
- 只在显式 start 后捕获；只收成功且会改桌面/页面状态的动作；只读观察
  （截图/快照/等待/读取）不收——回放时由 agent 重新观察。

隐私：参数会进工作流草稿（属主私有）。敏感键（password/pin/token/secret…）
一律打码；长字符串截断。停止时返回提示：草稿含输入文本，发布前请审阅。
"""

from __future__ import annotations

import re
import threading
import time
from typing import Any, Dict, List, Optional

MAX_ACTIONS = 500
MAX_TEXT = 500

_SENSITIVE_KEY = re.compile(
    r"pass(word)?|passwd|pin|token|secret|api[_-]?key|credential|authorization",
    re.IGNORECASE,
)

#: 浏览器观察面——回放时重新观察即可，不写进录制步骤
_BROWSER_OBSERVATIONS = frozenset({
    "browser_screenshot", "browser_dom_snapshot", "browser_console",
    "browser_wait", "browser_hover", "browser_tab_list", "browser_cookies",
    "browser_storage",
})

_REMOTE_MANAGEMENT = frozenset({
    "computer_remote_open", "computer_remote_list", "computer_remote_select",
    "computer_remote_clear", "computer_remote_close",
})

_lock = threading.RLock()
_recordings: Dict[str, Dict[str, Any]] = {}


def _key(user_id: Optional[str], session_id: Optional[str]) -> str:
    return f"{user_id or 'default'}::{session_id or 'default'}"


def _sanitize(value: Any, depth: int = 0) -> Any:
    """参数脱敏 + 截断；只保留可 JSON 序列化的形状。"""
    if depth > 4:
        return "…"
    if isinstance(value, dict):
        out: Dict[str, Any] = {}
        for key, item in value.items():
            text = str(key)
            if _SENSITIVE_KEY.search(text):
                out[text] = "***"
            else:
                out[text] = _sanitize(item, depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [_sanitize(item, depth + 1) for item in list(value)[:50]]
    if isinstance(value, str):
        return value if len(value) <= MAX_TEXT else value[:MAX_TEXT] + "…"
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:MAX_TEXT]


def _is_recordable(tool_name: str) -> bool:
    if tool_name in _REMOTE_MANAGEMENT or tool_name == "computer_record_workflow":
        return False
    if tool_name.startswith("computer_"):
        try:
            from neurova.computer_use.runtime_policy import desktopReadOnlyTools

            return tool_name not in desktopReadOnlyTools()
        except Exception:  # noqa: BLE001 - 策略面不可用时按变更动作收（fail-open 于录制）
            return True
    if tool_name.startswith("browser_"):
        return tool_name not in _BROWSER_OBSERVATIONS
    return False


def _succeeded(result: Any) -> bool:
    if isinstance(result, dict):
        return result.get("success") is True or result.get("confirmed") is True
    return False


def start(user_id: Optional[str], session_id: Optional[str],
          name: Optional[str] = None, limit: int = MAX_ACTIONS) -> Dict[str, Any]:
    """开始（或重置）一段录制；同名会话再次 start 会清空旧缓冲。"""
    limit = max(1, min(int(limit or MAX_ACTIONS), MAX_ACTIONS))
    key = _key(user_id, session_id)
    with _lock:
        _recordings[key] = {
            "user_id": str(user_id or "default"),
            "session_id": str(session_id or ""),
            "name": str(name or "").strip(),
            "limit": limit,
            "started_at": time.time(),
            "actions": [],
        }
    return status(user_id, session_id)


def capture(tool_name: str, params: Dict[str, Any], result: Any,
            *, user_id: Optional[str] = None,
            session_id: Optional[str] = None) -> None:
    """旁路捕获一条成功动作；未录制/不可录制/已满/失败均静默跳过。"""
    key = _key(user_id, session_id)
    with _lock:
        record = _recordings.get(key)
        if record is None:
            return
        if len(record["actions"]) >= record["limit"]:
            return
        if not _is_recordable(tool_name) or not _succeeded(result):
            return
        record["actions"].append({
            "tool": tool_name,
            "params": _sanitize(params if isinstance(params, dict) else {}),
            "ts": time.time(),
        })


def status(user_id: Optional[str], session_id: Optional[str]) -> Dict[str, Any]:
    key = _key(user_id, session_id)
    with _lock:
        record = _recordings.get(key)
        if record is None:
            return {"active": False, "actions": 0, "name": "", "started_at": None}
        return {
            "active": True,
            "actions": len(record["actions"]),
            "limit": record["limit"],
            "name": record["name"],
            "started_at": record["started_at"],
            "preview": [item["tool"] for item in record["actions"][:10]],
        }


def stop(user_id: Optional[str], session_id: Optional[str]) -> List[Dict[str, Any]]:
    """结束录制并返回动作清单（清空缓冲）；无录制时返回空表。"""
    key = _key(user_id, session_id)
    with _lock:
        record = _recordings.pop(key, None)
    return list(record["actions"]) if record else []


def cancel(user_id: Optional[str], session_id: Optional[str]) -> bool:
    key = _key(user_id, session_id)
    with _lock:
        return _recordings.pop(key, None) is not None


def resetForTest() -> None:
    with _lock:
        _recordings.clear()


def buildTaskText(actions: List[Dict[str, Any]]) -> str:
    """把录制步骤写成 builtin:agent 的任务书（语义回放：每步先重新观察）。"""
    lines = [
        "按下面录制的桌面/浏览器操作顺序在当前环境重放。"
        "每一步执行前重新观察界面：坐标或元素若已失效，按同一目标语义重新定位，"
        "不得跳步、不得合并步骤；某步失败就停下并报告失败步骤与原因。",
        "",
    ]
    for index, action in enumerate(actions, 1):
        params = action.get("params") or {}
        lines.append(f"{index}. {action['tool']}：{_compactJson(params)}")
    lines.append("")
    lines.append("全部完成后报告每一步是否成功，以及最终界面状态。")
    return "\n".join(lines)


def _compactJson(value: Any) -> str:
    import json

    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError):
        return str(value)[:MAX_TEXT]
