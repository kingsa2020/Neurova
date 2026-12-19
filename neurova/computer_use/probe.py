# -*- coding: utf-8 -*-
"""B3 执行前只读探针（computer_probe）——聚合既有只读事实，不判不可行。

边界：
- 只读聚合：`capability_state.probeAll()`（7 轴四态）、`computer_list_windows` 子集、
  前台窗口信息、可选目标文本匹配计数（UIA 快照名 + OCR 文本）；
- `blockers` 只在**具名且可核实**的事实上给出（能力轴非 available、窗口枚举失败、
  指定标题在枚举中缺失、目标文本在可用证据中零匹配）；不返回 `infeasible` 结论；
- 不新增 route / refusal 词；本模块无 I/O（I/O 在 `computer_insight_tools` 薄执行体）；
- 回滚开关 `NEUROVA_CU_PROBE=off`：工具面隐藏（`mode_exposure` 过滤）+ 执行拒绝。
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple

__all__ = [
    "PROBE_ENV",
    "PROBE_TOOL_NAME",
    "PROBE_INCLUDE_VALUES",
    "probeEnabled",
    "validateInclude",
    "compactWindows",
    "foregroundFromWindows",
    "deriveBlockers",
]

PROBE_ENV = "NEUROVA_CU_PROBE"
PROBE_TOOL_NAME = "computer_probe"
PROBE_INCLUDE_VALUES = ("capabilities", "windows", "foreground", "matches")


def probeEnabled() -> bool:
    """只读探针开关（缺省开；`off/false/0/no` 关闭工具面与执行）。"""
    import os

    raw = str(os.environ.get(PROBE_ENV, "") or "").strip().lower()
    return raw not in ("0", "false", "no", "off")


def validateInclude(include: Any) -> Tuple[Optional[List[str]], Optional[str]]:
    """校验 include 白名单（closed enum）；返回 (列表, 错误文案)。"""
    if include is None:
        return None, None
    if not isinstance(include, (list, tuple)):
        return None, f"include 必须为字符串数组（允许 {list(PROBE_INCLUDE_VALUES)}）"
    out: List[str] = []
    for item in include:
        value = str(item or "").strip().lower()
        if value not in PROBE_INCLUDE_VALUES:
            return None, f"include 值越界: {item!r}（允许 {list(PROBE_INCLUDE_VALUES)}）"
        if value not in out:
            out.append(value)
    return out, None


def _compactWindow(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        key: row.get(key)
        for key in ("title", "hwnd", "pid", "class_name", "kind", "rect", "focused")
        if key in row
    }


def compactWindows(
    rows: Iterable[Dict[str, Any]],
    *,
    app: str = "",
    windowTitle: str = "",
    limit: int = 50,
) -> List[Dict[str, Any]]:
    """从 list_windows 结果筛出子集并收窄字段（app/title 包含匹配，不区分大小写）。"""
    appNeedle = str(app or "").strip().casefold()
    titleNeedle = str(windowTitle or "").strip().casefold()
    out: List[Dict[str, Any]] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        title = str(row.get("title") or "").casefold()
        klass = str(row.get("class_name") or "").casefold()
        if appNeedle and appNeedle not in title and appNeedle not in klass:
            continue
        if titleNeedle and titleNeedle not in title:
            continue
        out.append(_compactWindow(row))
        if len(out) >= max(1, int(limit)):
            break
    return out


def foregroundFromWindows(
    rows: Iterable[Dict[str, Any]], foregroundTitle: str = ""
) -> Dict[str, Any]:
    """前台窗口事实：优先 focused 行，其次标题精确匹配；无命中如实报空。"""
    title = str(foregroundTitle or "").strip()
    rowsList = [row for row in (rows or []) if isinstance(row, dict)]
    hit = next((row for row in rowsList if row.get("focused") is True), None)
    if hit is None and title:
        hit = next(
            (row for row in rowsList if str(row.get("title") or "") == title), None
        )
    if hit is None and title:
        hit = next(
            (row for row in rowsList if title.casefold() in str(row.get("title") or "").casefold()),
            None,
        )
    compact = _compactWindow(hit) if hit is not None else {}
    return {
        "title": title or str((hit or {}).get("title") or ""),
        "hwnd": compact.get("hwnd"),
        "pid": compact.get("pid"),
        "class_name": compact.get("class_name", ""),
        "focused": bool(compact.get("focused")),
        "matched": hit is not None,
    }


def deriveBlockers(
    capabilities: Dict[str, Any],
    *,
    windowsOk: bool,
    windowsError: str = "",
    windows: Optional[List[Dict[str, Any]]] = None,
    app: str = "",
    windowTitle: str = "",
    targetMatches: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, str]]:
    """由具名事实生成 blockers（不推断任务不可行）。"""
    blockers: List[Dict[str, str]] = []
    for axis, info in (capabilities or {}).items():
        if not isinstance(info, dict):
            continue
        state = str(info.get("state") or "unknown")
        if state == "available":
            continue
        code = f"{axis}_{state}".replace("-", "_")
        blockers.append(
            {
                "code": code,
                "reason": str(info.get("reason") or f"{axis} 能力读数为 {state}"),
                "source": f"capability_state:{axis}",
            }
        )
    if not windowsOk:
        blockers.append(
            {
                "code": "window_enumeration_failed",
                "reason": windowsError or "窗口枚举失败（无可用窗口事实）",
                "source": "window_enumeration",
            }
        )
    else:
        if app and not (windows or []):
            blockers.append(
                {
                    "code": "app_window_not_found",
                    "reason": f"窗口枚举中未找到标题/类名包含 {app!r} 的窗口（证据缺失，不代表任务不可行）",
                    "source": "window_enumeration",
                }
            )
        if windowTitle and not (windows or []):
            blockers.append(
                {
                    "code": "window_not_found",
                    "reason": f"窗口枚举中未找到标题包含 {windowTitle!r} 的窗口（证据缺失，不代表任务不可行）",
                    "source": "window_enumeration",
                }
            )
    if isinstance(targetMatches, dict) and targetMatches.get("text"):
        methods = targetMatches.get("methods") or {}
        succeeded = [
            info for info in methods.values()
            if isinstance(info, dict) and info.get("ok") is True
        ]
        if succeeded and all(int(info.get("count") or 0) == 0 for info in succeeded):
            blockers.append(
                {
                    "code": "target_not_found",
                    "reason": (
                        f"可用证据中未找到目标文本 {targetMatches.get('text')!r} 的匹配"
                        "（证据缺失，不代表任务不可行）"
                    ),
                    "source": "target_match",
                }
            )
    return blockers
