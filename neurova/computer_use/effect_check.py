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
from neurova.computer_use import effect_verifier
from neurova.computer_use import evidence_frames

__all__ = [
    "EFFECT_CHECK_ENV",
    "TARGET_REGION_SIZE",
    "OCR_READBACK_MAX_CHARS",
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
#: OCR 回读兜底只服务短单行文本：长文本/多行粘贴 OCR 既慢又常匹配不上，直接跳过。
OCR_READBACK_MAX_CHARS = 200
OCR_READBACK_REGION_PAD_PX = 8
OCR_READBACK_BLOCK_PAD_PX = 8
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
    return evidence_frames.normalizeFrameRegion(region)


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
    beforeFrame: Any,
    afterFrame: Any,
    region: Any,
) -> Optional[bool]:
    """区域裁剪后差分；支持 bytes 或内存 PIL 图；缺失/裁剪失败/坏帧 → None。"""
    if beforeFrame is None or afterFrame is None:
        return None
    before = beforeFrame
    after = afterFrame
    parsed = _normalizeRegion(region)
    if parsed is not None:
        before = evidence_frames.cropFrameRegion(beforeFrame, parsed)
        after = evidence_frames.cropFrameRegion(afterFrame, parsed)
        if before is None or after is None:
            return None
    return evidence_frames.framesDifferImages(before, after)


def checkStepEffect(
    step: Any,
    beforeBytes: Optional[bytes],
    afterBytes: Optional[bytes],
    baseResult: Dict[str, Any],
    targetRegion: Any = None,
    *,
    semanticProbe: Optional[Callable[[Any, Dict[str, Any]], Sequence[str]]] = None,
    precomputedDiff: Any = None,
    verifier: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """按 A5 契约核验单步效果；返回新的 action_result（不改写入参）。

    AS-E9：`precomputedDiff` 非 None 时直接复用调用方（step_executor settle）已算
    好的全帧差分结果（仅无 targetRegion 步允许由调用方传入），避免同两帧差分两遍。
    """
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

    diff = (
        _diffFrames(beforeBytes, afterBytes, targetRegion)
        if precomputedDiff is None
        else precomputedDiff
    )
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
    try:
        verdict = effect_verifier.verifyStepEffect(
            step, beforeBytes, afterBytes, verifier=verifier
        )
    except Exception:  # noqa: BLE001 - 验证器异常回退确定性路径
        verdict = None
    if (
        isinstance(verdict, dict)
        and float(verdict.get("confidence") or 0.0) >= effect_verifier.VERIFIER_MIN_CONFIDENCE
    ):
        kind = str(verdict.get("verdict") or "")
        if kind == "effect":
            evidence = ["verifier_ack"]
            if diff is True:
                evidence.append("screenshot_diff")
            return ar.build(route, "confirmed", delivery=delivery, evidence=evidence)
        if kind == "noop":
            return ar.build(route, "suspected_noop", delivery=delivery, retry="reobserve")
        if kind == "stop":
            return ar.build(route, "outcome_unknown", delivery=delivery, retry="reobserve")
    if diff is True:
        return ar.build(
            route, "partial", delivery=delivery,
            evidence=["screenshot_diff"], retry="reobserve",
        )
    if diff is False:
        return ar.build(route, "suspected_noop", delivery=delivery, retry="reobserve")
    return base


# ── 自动语义佐证探针（全部 fail-soft，读不到按无证据）────────────────────


def _normalizeReadbackText(value: Optional[str]) -> str:
    """读回文本换行归一：UIA RichEdit/ValuePattern 常以 CR 分行，目标文本为 LF。"""
    return str(value or "").replace(chr(13) + chr(10), chr(10)).replace(chr(13), chr(10))


def readFocusedEditableValue() -> Optional[str]:
    """读当前焦点控件值：ValuePattern 可编辑值优先，缺失时 TextPattern/焦点文本兜底。

    两者都不可用/读取失败 → None（无佐证，交给 OCR 兜底）。口令控件不读文本。
    """
    try:
        from neurova.computer_use.desktop_uia import get_desktop_uia_manager

        manager = get_desktop_uia_manager()
        backend = getattr(manager, "_backend", None)
        if backend is None:
            return None
        getter = getattr(backend, "get_focused_editable", None)
        if callable(getter):
            element = getter()
            if isinstance(element, dict):
                value = element.get("value")
                if value is not None:
                    return str(value)
        fallback = getattr(backend, "getFocusedText", None)
        if callable(fallback):
            text = fallback()
            if text is not None:
                return str(text)
        return None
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
    normalizedAfter = _normalizeReadbackText(afterValue)
    normalizedText = _normalizeReadbackText(text)
    if beforeValue is not None and normalizedAfter == _normalizeReadbackText(beforeValue):
        return []
    if normalizedText not in normalizedAfter:
        return []
    if beforeValue is not None:
        normalizedBefore = _normalizeReadbackText(beforeValue)
        if (
            normalizedText in normalizedBefore
            and normalizedBefore.count(normalizedText) >= normalizedAfter.count(normalizedText)
        ):
            return []
    return ["value_readback"]


def _unionOcrMatchRegions(
    blocks: Sequence[Any],
    text: str,
    offsetX: int,
    offsetY: int,
) -> Optional[Tuple[int, int, int, int]]:
    """把 OCR 命中目标文本的块 bbox 平移到整幅坐标并求并集。"""
    rects: List[Tuple[int, int, int, int]] = []
    for block in blocks or ():
        if not isinstance(block, dict):
            continue
        blockText = str(block.get("text") or "")
        if text not in blockText:
            continue
        bbox = block.get("bbox")
        if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
            continue
        try:
            bx, by, bw, bh = (int(v) for v in bbox)
        except (TypeError, ValueError):
            continue
        if bw <= 0 or bh <= 0:
            continue
        rects.append((offsetX + bx, offsetY + by, bw, bh))
    if not rects:
        return None
    left = min(item[0] for item in rects)
    top = min(item[1] for item in rects)
    right = max(item[0] + item[2] for item in rects)
    bottom = max(item[1] + item[3] for item in rects)
    return left, top, right - left, bottom - top


def probeOcrReadback(
    step: Any,
    afterBytes: Any,
    beforeBytes: Any = None,
    *,
    region: Any = None,
) -> List[str]:
    """OCR 文本回读佐证：type/paste 的目标文本动作后出现在画面且动作前不在场。

    根修（AS-E5/性能）：
    - 只服务短单行文本（>OCR_READBACK_MAX_CHARS 或含换行直接跳过，不跑全屏 OCR）；
    - 帧像素完全一致/changed bbox 为空 → 零 OCR 直接 [];
    - 仅在**变化区域**（与显式 region 的交集）裁剪 after 帧 OCR 一次；
    - after 命中后用命中文本块的小区域裁剪 before 帧再 OCR 一次复核，
      不再对整张 before 帧做全屏 OCR；
    - 任一侧缺失/坏帧/引擎失败一律返回 []（不阻断主流程，不伪造证据）。
    """
    action = str(getattr(step, "action", "") or "")
    if action not in ("type", "paste"):
        return []
    params = getattr(step, "params", None) or {}
    text = str(params.get("text") or "").strip() if isinstance(params, dict) else ""
    if len(text) < 2 or len(text) > OCR_READBACK_MAX_CHARS:
        return []
    if "\n" in text or "\r" in text:
        return []
    if afterBytes is None:
        return []
    try:
        from neurova.computer_use import screen_ocr

        afterImage = evidence_frames.frameRgbImage(afterBytes)
        if afterImage is None:
            return []
        explicit = evidence_frames.normalizeFrameRegion(region) if region is not None else None
        beforeImage = (
            evidence_frames.frameRgbImage(beforeBytes) if beforeBytes is not None else None
        )
        if beforeBytes is not None and beforeImage is None:
            return []  # before 帧给了但坏帧：无法验证动作前不在场，不伪造证据
        if beforeImage is not None:
            changed = evidence_frames.changedBoundingBox(beforeImage, afterImage)
            if changed is None:
                return []
            targetRegion = (
                evidence_frames.intersectFrameRegions(explicit, changed)
                if explicit is not None
                else changed
            )
            if targetRegion is None:
                return []
        else:
            targetRegion = (
                explicit if explicit is not None else (0, 0, afterImage.size[0], afterImage.size[1])
            )
        ocrRegion = evidence_frames.expandFrameRegion(
            targetRegion,
            afterImage.size[0],
            afterImage.size[1],
            pad=OCR_READBACK_REGION_PAD_PX,
        )
        if ocrRegion is None:
            return []
        afterCrop = evidence_frames.cropRgbImage(afterImage, ocrRegion)
        afterPng = evidence_frames.encodeRgbPng(afterCrop)
        if not afterPng:
            return []
        after = screen_ocr.recognizeScreen(afterPng)
        afterText = str(after.get("text") or "")
        if text not in afterText:
            return []
        if beforeImage is None:
            return ["value_readback"]
        matchRegion = _unionOcrMatchRegions(
            after.get("blocks") or (), text, ocrRegion[0], ocrRegion[1]
        )
        verifyRegion = matchRegion if matchRegion is not None else ocrRegion
        verifyRegion = evidence_frames.expandFrameRegion(
            verifyRegion,
            beforeImage.size[0],
            beforeImage.size[1],
            pad=OCR_READBACK_BLOCK_PAD_PX,
        )
        if verifyRegion is None:
            return []
        beforeCrop = evidence_frames.cropRgbImage(beforeImage, verifyRegion)
        beforePng = evidence_frames.encodeRgbPng(beforeCrop)
        if not beforePng:
            return []
        before = screen_ocr.recognizeScreen(beforePng)
        if text in str(before.get("text") or ""):
            return []
        return ["value_readback"]
    except Exception:  # noqa: BLE001 - OCR 不可用按无佐证
        return []
