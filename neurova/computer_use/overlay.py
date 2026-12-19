# -*- coding: utf-8 -*-
"""B5 覆盖层标记（overlay）——带坐标的视觉事件复用既有 computer_action 通道。

- 标记形状封闭四类：`point` / `box` / `circle` / `arrow`；坐标数值化、标签截断；
- `overlaySummary` 给出文本坐标退化说明（前端无 overlay 渲染时仍可读）；
- 产出的载荷只含坐标/标签/摘要，**不含像素/base64**；通过既有
  `SessionEvent(EventType.COMPUTER_ACTION)` 的 `payload["overlay"]` 下行
  （`computer_tools._emit_computer_event` 已转发 `result["overlay"]`），
  不新增事件类型、不硬依赖前端实现。
"""
from __future__ import annotations

from typing import Any, Dict, Optional

__all__ = [
    "OVERLAY_SHAPES",
    "normalizeOverlayMark",
    "overlaySummary",
    "buildOverlayPayload",
]

OVERLAY_SHAPES = ("point", "box", "circle", "arrow")


def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def normalizeOverlayMark(shape: str, coords: Optional[Dict[str, Any]] = None, *, label: str = "") -> Optional[Dict[str, Any]]:
    """校验并归一覆盖层标记；形状/坐标越界返回 None（不臆造坐标）。"""
    name = str(shape or "").strip().lower()
    if name not in OVERLAY_SHAPES:
        return None
    src = coords if isinstance(coords, dict) else {}
    mark: Dict[str, Any] = {"shape": name}
    if name == "point":
        x, y = _num(src.get("x")), _num(src.get("y"))
        if x is None or y is None:
            return None
        mark.update({"x": x, "y": y})
    elif name == "box":
        x, y = _num(src.get("x")), _num(src.get("y"))
        width, height = _num(src.get("width")), _num(src.get("height"))
        if None in (x, y, width, height) or width <= 0 or height <= 0:
            return None
        mark.update({"x": x, "y": y, "width": width, "height": height})
    elif name == "circle":
        x, y, radius = _num(src.get("x")), _num(src.get("y")), _num(src.get("radius"))
        if None in (x, y, radius) or radius <= 0:
            return None
        mark.update({"x": x, "y": y, "radius": radius})
    else:  # arrow
        fx, fy = _num(src.get("from_x")), _num(src.get("from_y"))
        tx, ty = _num(src.get("to_x")), _num(src.get("to_y"))
        if None in (fx, fy, tx, ty):
            return None
        mark.update({"from_x": fx, "from_y": fy, "to_x": tx, "to_y": ty})
    cleanLabel = str(label or "").strip()[:120]
    if cleanLabel:
        mark["label"] = cleanLabel
    return mark


def overlaySummary(mark: Dict[str, Any]) -> str:
    """文本/坐标退化说明（前端无 overlay 渲染时可直接展示）。"""
    if not isinstance(mark, dict):
        return ""
    shape = str(mark.get("shape") or "")
    label = str(mark.get("label") or "")
    suffix = f"「{label}」" if label else ""
    try:
        if shape == "point":
            return f"指向点 ({mark.get('x')}, {mark.get('y')}){suffix}"
        if shape == "box":
            return (
                f"框选区域 ({mark.get('x')}, {mark.get('y')}, "
                f"{mark.get('width')}, {mark.get('height')}){suffix}"
            )
        if shape == "circle":
            return f"圈选 ({mark.get('x')}, {mark.get('y')}) r={mark.get('radius')}{suffix}"
        if shape == "arrow":
            return (
                f"箭头 ({mark.get('from_x')}, {mark.get('from_y')}) → "
                f"({mark.get('to_x')}, {mark.get('to_y')}){suffix}"
            )
    except Exception:  # noqa: BLE001 - 畸形标记不抛
        return ""
    return ""


def buildOverlayPayload(mark: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """组装下行载荷 `{"marks": [{...}], "summary": "..."}`（无像素）。"""
    if not isinstance(mark, dict) or mark.get("shape") not in OVERLAY_SHAPES:
        return None
    summary = overlaySummary(mark)
    if not summary:
        return None
    return {"marks": [dict(mark)], "summary": summary}
