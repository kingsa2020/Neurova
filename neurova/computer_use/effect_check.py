# -*- coding: utf-8 -*-
"""动作后效果核验（A5）——把「有变化证据 / 无变化怀疑 / 无法判定」补成闭环。

契约（唯一入口 `checkStepEffect`，不新造第二套收据）：
- 已有语义 confirmed（UIA `value_readback` / `window_change` / remote `delivery_ack`）
  或 refused / outcome_unknown / suspected_noop / partial → 原样保留；
- 像素动作（click/drag/scroll/type/paste/key/click_mark/click_text）原 `unverifiable`
  且有前后帧：
  * 目标区域（坐标点 300×300 或显式 region）差分 True → `partial` +
    evidence `["screenshot_diff"]`（只证明画面变了，不证明语义完成；retry=reobserve）；
  * 差分 False → `suspected_noop`（无 evidence，遵守契约不变式；retry=reobserve，
    附 `NO_CHANGE_HINT` 提示「未见变化/勿重放/先重新观察」）；
  * 差分 None（缺帧/坏帧/尺寸不可比）→ 保持 `unverifiable`，**不把 None 当 False**；
- 自动语义佐证（`semanticProbe` / `probeEditableReadback` / `probeOcrReadback`）命中
  语义证据时按契约组合为 `confirmed`（差分 True 时一并保留 `screenshot_diff`）；
- 非像素动作（element/UIA/remote）保持现有证据，不强行加 diff。
"""
from __future__ import annotations

import os
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from neurova.computer_use import action_result as ar
from neurova.computer_use import evidence_frames, frame_cache

__all__ = [
    "EFFECT_CHECK_ENV",
    "TARGET_REGION_SIZE",
    "PIXEL_ACTIONS",
    "SEMANTIC_EVIDENCE_KINDS",
    "NO_CHANGE_HINT",
    "effectCheckEnabled",
    "routeForTool",
    "targetRegionForStep",
    "checkStepEffect",
    "readFocusedEditableValue",
    "probeEditableReadback",
    "probeOcrReadback",
]

EFFECT_CHECK_ENV = "NEUROVA_CU_EFFECT_CHECK"
TARGET_REGION_SIZE = 300
#: 可能只经全局输入投递、结果多为 unverifiable 的像素/输入动作（需要前后帧核验）。
PIXEL_ACTIONS = frozenset(
    {"click", "click_mark", "click_text", "drag", "scroll", "type", "paste", "key"}
)
SEMANTIC_EVIDENCE_KINDS = ar.SEMANTIC_EVIDENCE_KINDS
#: 无变化时的确定性提示（防止模型凭旧计划重放同一动作）。
NO_CHANGE_HINT = (
    "未见变化，勿重放：先重新观察（computer_screenshot / computer_dom_snapshot）"
    "或做语义核验，再决定下一步"
)


def effectCheckEnabled() -> bool:
    """效果核验开关（env，缺省开；`off/false/0/no` 回退到 A3 原样收据）。"""
    raw = str(os.environ.get(EFFECT_CHECK_ENV, "") or "").strip().lower()
    return raw not in ("0", "false", "no", "off")


def routeForTool(toolName: str) -> Tuple[str, str]:
    """回退收据路线（仅当既有执行体未附 action_result 时用于封闭契约）。"""
    if toolName in ("computer_click_element", "computer_set_value", "computer_wait"):
        return "uia", "background"
    if toolName in (
        "computer_click", "computer_type", "computer_key", "computer_paste",
        "computer_drag", "computer_scroll", "computer_click_mark", "computer_click_text",
    ):
        return "global_input", "foreground"
    return "global_input", "foreground"


def _normalizeRegion(region: Any) -> Optional[Tuple[int, int, int, int]]:
    if isinstance(region, dict):
        try:
            parsed = (
                int(region["x"]), int(region["y"]),
                int(region["width"]), int(region["height"]),
            )
        except (KeyError, TypeError, ValueError):
            return None
    elif isinstance(region, (tuple, list)) and len(region) == 4:
        try:
            parsed = tuple(int(v) for v in region)  # type: ignore[assignment]
        except (TypeError, ValueError):
            return None
    else:
        return None
    if parsed[2] <= 0 or parsed[3] <= 0:
        return None
    return parsed  # type: ignore[return-value]


def _coordPair(params: Dict[str, Any], xKey: str, yKey: str) -> Optional[Tuple[int, int]]:
    if xKey not in params or yKey not in params:
        return None
    try:
        return int(float(params[xKey])), int(float(params[yKey]))
    except (TypeError, ValueError):
        return None


def _regionAroundPoint(point: Tuple[int, int], size: int = TARGET_REGION_SIZE) -> Tuple[int, int, int, int]:
    half = max(1, int(size)) // 2
    return (
        max(0, int(point[0]) - half),
        max(0, int(point[1]) - half),
        int(size),
        int(size),
    )


def targetRegionForStep(step: Any) -> Optional[Tuple[int, int, int, int]]:
    """坐标动作的目标区域（坐标点 300×300，越界一侧按 0 clamp）；无坐标点返回 None。"""
    action = str(getattr(step, "action", "") or "")
    params = getattr(step, "params", None) or {}
    if not isinstance(params, dict):
        return None
    if action == "drag":
        start = _coordPair(params, "start_x", "start_y")
        end = _coordPair(params, "end_x", "end_y")
        points = [pt for pt in (start, end) if pt is not None]
        if not points:
            return None
        if len(points) == 1:
            return _regionAroundPoint(points[0])
        half = TARGET_REGION_SIZE // 2
        left = max(0, min(p[0] for p in points) - half)
        top = max(0, min(p[1] for p in points) - half)
        right = max(p[0] for p in points) + half
        bottom = max(p[1] for p in points) + half
        return left, top, max(1, right - left), max(1, bottom - top)
    point = _coordPair(params, "x", "y")
    if point is not None:
        return _regionAroundPoint(point)
    return None


def _diffFrames(
    beforeBytes: Optional[bytes],
    afterBytes: Optional[bytes],
    region: Any,
) -> Optional[bool]:
    """区域裁剪后差分；任一侧缺失/裁剪失败/坏帧 → None（不冒充 False）。"""
    if not beforeBytes or not afterBytes:
        return None
    before = beforeBytes
    after = afterBytes
    parsed = _normalizeRegion(region)
    if parsed is not None:
        before = frame_cache.cropPngBytes(beforeBytes, parsed)
        after = frame_cache.cropPngBytes(afterBytes, parsed)
        if before is None or after is None:
            return None
    return evidence_frames.framesDiffer(before, after)


def checkStepEffect(
    step: Any,
    beforeBytes: Optional[bytes],
    afterBytes: Optional[bytes],
    baseResult: Dict[str, Any],
    targetRegion: Any = None,
    *,
    semanticProbe: Optional[Callable[[Any, Dict[str, Any]], Sequence[str]]] = None,
) -> Dict[str, Any]:
    """按 A5 契约核验单步效果；返回新的 action_result（不改写入参）。"""
    base = baseResult if isinstance(baseResult, dict) else {}
    if base.get("effect") != "unverifiable":
        return base
    action = str(getattr(step, "action", "") or "")
    if action not in PIXEL_ACTIONS:
        return base

    semantic: List[str] = []
    if callable(semanticProbe):
        try:
            found = semanticProbe(step, base)
        except Exception:  # noqa: BLE001 - 探针失败按无佐证（不阻断结果）
            found = None
        for kind in found or ():
            if (
                isinstance(kind, str)
                and kind in SEMANTIC_EVIDENCE_KINDS
                and kind not in semantic
            ):
                semantic.append(kind)

    diff = _diffFrames(beforeBytes, afterBytes, targetRegion)
    fallbackRoute, fallbackDelivery = routeForTool(str(getattr(step, "tool", "") or ""))
    route = str(base.get("route") or fallbackRoute)
    delivery = str(base.get("delivery") or fallbackDelivery)
    if route not in ar.ROUTES:
        route = fallbackRoute
    if delivery not in ar.DELIVERIES:
        delivery = fallbackDelivery

    if semantic:
        evidence = list(semantic)
        if diff is True and "screenshot_diff" not in evidence:
            evidence.append("screenshot_diff")
        return ar.build(route, "confirmed", delivery=delivery, evidence=evidence)
    if diff is True:
        return ar.build(
            route, "partial", delivery=delivery,
            evidence=["screenshot_diff"], retry="reobserve",
        )
    if diff is False:
        return ar.build(route, "suspected_noop", delivery=delivery, retry="reobserve")
    return base


# ── 自动语义佐证探针（全部 fail-soft，读不到按无证据）────────────────────


def readFocusedEditableValue() -> Optional[str]:
    """读当前焦点可编辑控件值（经既有语义后端的 get_focused_editable）；不可用→None。"""
    try:
        from neurova.computer_use.desktop_uia import get_desktop_uia_manager

        manager = get_desktop_uia_manager()
        backend = getattr(manager, "_backend", None)
        if backend is None:
            return None
        getter = getattr(backend, "get_focused_editable", None)
        if not callable(getter):
            return None
        element = getter()
        if not isinstance(element, dict):
            return None
        value = element.get("value")
        return None if value is None else str(value)
    except Exception:  # noqa: BLE001 - 语义后端不可用/读取失败 → 无佐证
        return None


def probeEditableReadback(step: Any, beforeValue: Optional[str] = None) -> List[str]:
    """焦点可编辑控件读回佐证：type/paste 后控件值出现目标文本（且相对动作前有变化）。"""
    action = str(getattr(step, "action", "") or "")
    if action not in ("type", "paste"):
        return []
    params = getattr(step, "params", None) or {}
    text = str(params.get("text") or "") if isinstance(params, dict) else ""
    afterValue = readFocusedEditableValue()
    if afterValue is None or not text:
        return []
    if beforeValue is not None and afterValue == beforeValue:
        return []
    if text not in afterValue:
        return []
    if beforeValue is not None and text in beforeValue and beforeValue.count(text) >= afterValue.count(text):
        return []
    return ["value_readback"]


def probeOcrReadback(
    step: Any,
    afterBytes: Optional[bytes],
    beforeBytes: Optional[bytes] = None,
) -> List[str]:
    """OCR 文本回读佐证：type/paste 的目标文本动作后出现在画面且动作前不在场。

    引擎不可用/识别失败一律返回 []（不阻断主流程，不伪造证据）。
    """
    action = str(getattr(step, "action", "") or "")
    if action not in ("type", "paste"):
        return []
    params = getattr(step, "params", None) or {}
    text = str(params.get("text") or "").strip() if isinstance(params, dict) else ""
    if len(text) < 2 or not afterBytes:
        return []
    try:
        from neurova.computer_use import screen_ocr

        after = screen_ocr.recognizeScreen(afterBytes)
        afterText = str(after.get("text") or "")
        if text not in afterText:
            return []
        if beforeBytes:
            before = screen_ocr.recognizeScreen(beforeBytes)
            if text in str(before.get("text") or ""):
                return []
        return ["value_readback"]
    except Exception:  # noqa: BLE001 - OCR 不可用按无佐证
        return []
