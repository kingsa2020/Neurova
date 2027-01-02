# -*- coding: utf-8 -*-
"""B5/R3 覆盖层（overlay）——带坐标的视觉事件复用既有 computer_action 通道。

- 标记形状封闭四类：`point` / `box` / `circle` / `arrow`；坐标数值化、标签截断；
- 持续层 `OverlayBoard` 支持 `mark/note/clear/clear_all` + TTL + revision；
- `overlaySummary` 给出文本坐标退化说明（前端无 overlay 渲染时仍可读）；
- **R3 下行契约（单一事实源）**：`buildOverlayStatePayload` 产出的
  `{marks, notes, summary, revision, coordinate_space}` 放进既有
  `computer_action.payload["overlay"]`。实时覆盖层广播帧（`tool=realtime,
  kind=overlay`）的 `payload.overlay` 恒为该五键状态；`clear/clear_all` 后
  `marks=[]/notes=[]/summary=""` 且 `revision` 递增，前端据此清空渲染。
  旧四形状 `payload.overlay = {marks, summary}`（`computer_point_at`）保持兼容；
- 产出的载荷只含坐标/标签/摘要，**不含像素/base64**；不新增事件类型、不硬依赖前端实现；
- 事件摘要 `overlayEventSummary` 只含计数/版本，不含 note 原文（审计/日志只记摘要，
  note 文本仅在内存事件与 WS 展示帧内流转，不落盘）。
"""
from __future__ import annotations

import re
import threading
import time
from typing import Any, Dict, List, Optional

__all__ = [
    "OVERLAY_SHAPES",
    "OVERLAY_COMMANDS",
    "normalizeOverlayMark",
    "normalizeOverlayNote",
    "normalizeOverlayCommand",
    "overlaySummary",
    "overlayEventSummary",
    "buildOverlayPayload",
    "buildOverlayStatePayload",
    "OverlayBoard",
]

OVERLAY_SHAPES = ("point", "box", "circle", "arrow")
OVERLAY_COMMANDS = ("mark", "note", "clear", "clear_all")
_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{3}(?:[0-9a-fA-F]{3}(?:[0-9a-fA-F]{2})?)?$")
_MAX_NOTE_CHARS = 280
_MAX_NOTES = 32
_MAX_MARKS = 32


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


def normalizeOverlayNote(note: Any) -> Optional[Dict[str, Any]]:
    """校验并归一持续文本/笔记覆盖层条目（无像素，颜色只收十六进制色值）。"""
    if not isinstance(note, dict):
        return None
    text = str(note.get("text") or "").strip()
    if not text:
        return None
    clean: Dict[str, Any] = {"text": text[:_MAX_NOTE_CHARS]}
    for axis in ("x", "y"):
        value = _num(note.get(axis))
        if value is not None:
            clean[axis] = value
    color = str(note.get("color") or "").strip()
    if color and _COLOR_RE.match(color):
        clean["color"] = color
    ttl = note.get("ttlMs")
    if isinstance(ttl, (int, float)) and not isinstance(ttl, bool) and ttl >= 0:
        clean["ttlMs"] = int(ttl)
    note_id = str(note.get("id") or "").strip()
    if note_id:
        clean["id"] = note_id[:64]
    return clean


def normalizeOverlayCommand(raw: Any) -> Optional[Dict[str, Any]]:
    """归一实时模型驱动的覆盖层指令（mark/note/clear/clear_all 封闭词表）。"""
    if not isinstance(raw, dict):
        return None
    action = str(raw.get("action") or "").strip().lower()
    if action not in OVERLAY_COMMANDS:
        return None
    if action == "mark":
        shape = raw.get("shape")
        coords = raw.get("coords") if isinstance(raw.get("coords"), dict) else raw
        mark = normalizeOverlayMark(str(shape or ""), coords, label=str(raw.get("label") or ""))
        if mark is None:
            return None
        return {"action": "mark", "mark": mark}
    if action == "note":
        note = normalizeOverlayNote(raw.get("note") if isinstance(raw.get("note"), dict) else raw)
        if note is None:
            return None
        return {"action": "note", "note": note}
    if action == "clear":
        scope = str(raw.get("scope") or "all").strip().lower()
        if scope not in ("all", "marks", "notes"):
            scope = "all"
        out: Dict[str, Any] = {"action": "clear", "scope": scope}
        clear_id = str(raw.get("id") or "").strip()
        if clear_id:
            out["id"] = clear_id[:64]
        return out
    return {"action": "clear_all"}


def _stateSummary(marks: List[Dict[str, Any]], notes: List[Dict[str, Any]]) -> str:
    parts: List[str] = []
    for mark in marks:
        text = overlaySummary(mark)
        if text:
            parts.append(text)
    for note in notes:
        text = str(note.get("text") or "").strip()
        if text:
            parts.append(f"注记「{text}」")
    return "；".join(parts)[:400]


def buildOverlayStatePayload(state: Dict[str, Any]) -> Dict[str, Any]:
    """持续覆盖层状态载荷（marks+notes+summary+revision+coordinate_space，无像素）。

    单一事实源：实时 overlay 广播帧的 `payload.overlay` 与状态读面共用本函数；
    非法标记/注记在此归一或丢弃，上限与 `OverlayBoard` 一致（32/32），
    空态（clear/clear_all 后）summary 为空串、revision 如实保留。
    """
    src = state if isinstance(state, dict) else {}
    marks: List[Dict[str, Any]] = []
    for item in src.get("marks") or []:
        if not isinstance(item, dict):
            continue
        mark = normalizeOverlayMark(
            str(item.get("shape") or ""), item, label=str(item.get("label") or "")
        )
        if mark is not None:
            marks.append(mark)
    notes: List[Dict[str, Any]] = []
    for item in src.get("notes") or []:
        note = normalizeOverlayNote(item)
        if note is not None:
            notes.append(note)
    marks = marks[-_MAX_MARKS:]
    notes = notes[-_MAX_NOTES:]
    try:
        revision = max(0, int(src.get("revision") or 0))
    except (TypeError, ValueError):
        revision = 0
    coordinateSpace = str(src.get("coordinate_space") or "frame_px").strip()[:32] or "frame_px"
    return {
        "marks": marks,
        "notes": notes,
        "summary": _stateSummary(marks, notes),
        "revision": revision,
        "coordinate_space": coordinateSpace,
    }


def overlayEventSummary(state: Dict[str, Any]) -> str:
    """覆盖层事件摘要（只含计数/版本，不含 note 原文——供事件 summary/审计/日志）。"""
    payload = buildOverlayStatePayload(state if isinstance(state, dict) else {})
    marks = len(payload["marks"])
    notes = len(payload["notes"])
    revision = payload["revision"]
    if not marks and not notes:
        return f"实时覆盖层已清除（rev {revision}）"
    parts: List[str] = []
    if marks:
        parts.append(f"{marks} 个标记")
    if notes:
        parts.append(f"{notes} 条注记")
    return f"实时覆盖层更新：{'，'.join(parts)}（rev {revision}）"


class OverlayBoard:
    """内存持续覆盖层（文本/笔记/标记生命周期 + 清除；只存坐标与文本，无像素）。"""

    def __init__(
        self,
        *,
        maxMarks: int = _MAX_MARKS,
        maxNotes: int = _MAX_NOTES,
        clock: Any = None,
    ) -> None:
        self._lock = threading.RLock()
        self._marks: List[Dict[str, Any]] = []
        self._notes: List[Dict[str, Any]] = []
        self._maxMarks = max(1, int(maxMarks or _MAX_MARKS))
        self._maxNotes = max(1, int(maxNotes or _MAX_NOTES))
        self._clock = clock or time.monotonic
        self._revision = 0

    def _purgeLocked(self) -> None:
        now = float(self._clock())
        living: List[Dict[str, Any]] = []
        for note in self._notes:
            expiresAt = note.get("_expiresAt")
            if expiresAt is not None and now >= float(expiresAt):
                continue
            living.append(note)
        self._notes = living

    def _snapshotLocked(self) -> Dict[str, Any]:
        publicMarks = [dict(m) for m in self._marks]
        publicNotes = [
            {k: v for k, v in n.items() if not k.startswith("_")}
            for n in self._notes
        ]
        state = {
            "marks": publicMarks,
            "notes": publicNotes,
            "revision": self._revision,
            "coordinate_space": "frame_px",
        }
        state["summary"] = _stateSummary(publicMarks, publicNotes)
        return state

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            self._purgeLocked()
            return self._snapshotLocked()

    def apply(self, raw: Any) -> Dict[str, Any]:
        """应用覆盖层指令并返回最新状态快照；非法指令如实 rejected。"""
        with self._lock:
            self._purgeLocked()
            action = str(raw.get("action") or "").strip().lower() if isinstance(raw, dict) else ""
            command = normalizeOverlayCommand(raw)
            if command is None:
                state = self._snapshotLocked()
                state["rejected"] = action or "invalid"
                return state
            kind = command["action"]
            if kind == "mark":
                self._marks.append(command["mark"])
                if len(self._marks) > self._maxMarks:
                    self._marks = self._marks[-self._maxMarks:]
            elif kind == "note":
                note = dict(command["note"])
                ttl = note.get("ttlMs")
                if isinstance(ttl, (int, float)) and ttl > 0:
                    note["_expiresAt"] = float(self._clock()) + float(ttl) / 1000.0
                self._notes.append(note)
                if len(self._notes) > self._maxNotes:
                    self._notes = self._notes[-self._maxNotes:]
            elif kind == "clear":
                scope = command.get("scope") or "all"
                clearId = command.get("id") or ""
                if scope in ("all", "marks"):
                    if clearId:
                        self._marks = [m for m in self._marks if m.get("label") != clearId and m.get("id") != clearId]
                    else:
                        self._marks = []
                if scope in ("all", "notes"):
                    if clearId:
                        self._notes = [n for n in self._notes if n.get("id") != clearId and n.get("text") != clearId]
                    else:
                        self._notes = []
            else:  # clear_all
                self._marks = []
                self._notes = []
            if kind in ("clear", "clear_all"):
                snapshot = self._snapshotLocked()
                if not snapshot["summary"]:
                    snapshot["summary"] = "已清除覆盖层标注"
            else:
                snapshot = self._snapshotLocked()
            self._revision += 1
            snapshot["revision"] = self._revision
            return snapshot

    def clear(self) -> Dict[str, Any]:
        return self.apply({"action": "clear_all"})
