# -*- coding: utf-8 -*-
"""屏幕 OCR 定位（P0-1）：截图字节 → 文本框（文本/bbox/置信度）。

引擎选择复用 `knowledge.ocr_engines.selectOcrEngine`（单一事实源，缺省 RapidOCR）；
本模块只把 OCR 结果整理成屏幕坐标可用的形状，不另管引擎选择、不下载模型。
调用方（工具层）在 asyncio.to_thread 中执行；缺引擎/缺 bbox 能力如实抛
ScreenOcrError（code=ocr_unavailable / ocr_blocks_unavailable / ocr_failed），
不静默降级成空文本。
"""

from __future__ import annotations

import io
from typing import Any, Dict, List, Optional

from neurova.core.logger import get_logger
from neurova.knowledge.ocr_engines import selectOcrEngine

logger = get_logger(__name__)

__all__ = ["ScreenOcrError", "recognizeScreen", "findText", "blockCenter"]


class ScreenOcrError(RuntimeError):
    """屏幕 OCR 失败（code 进工具结果，供模型/调用方判读）。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _imageSize(pngBytes: bytes) -> tuple:
    try:
        from PIL import Image

        with Image.open(io.BytesIO(pngBytes)) as img:
            return int(img.size[0]), int(img.size[1])
    except Exception:  # noqa: BLE001 - 尺寸只用于上限裁剪，读不到不阻断
        return 0, 0


def _normalizeBlock(block: Any, width: int, height: int) -> Optional[Dict[str, Any]]:
    if not isinstance(block, dict):
        return None
    text = str(block.get("text") or "").strip()
    bbox = block.get("bbox")
    if not text or not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
        return None
    try:
        left, top, boxWidth, boxHeight = (int(v) for v in bbox)
    except (TypeError, ValueError):
        return None
    left = max(left, 0)
    top = max(top, 0)
    if width > 0:
        boxWidth = min(boxWidth, max(width - left, 0))
    if height > 0:
        boxHeight = min(boxHeight, max(height - top, 0))
    if boxWidth <= 0 or boxHeight <= 0:
        return None
    try:
        confidence = round(float(block.get("confidence") or 0.0), 4)
    except (TypeError, ValueError):
        confidence = 0.0
    return {
        "text": text,
        "bbox": [left, top, boxWidth, boxHeight],
        "confidence": confidence,
    }


def recognizeScreen(pngBytes: Optional[bytes], engine: Any = None) -> Dict[str, Any]:
    """OCR 一帧截图；返回 {success, engine, blocks, text, confidence, width, height}。

    Raises:
        ScreenOcrError: 引擎不可用 / 引擎不提供 bbox / OCR 执行失败。
    """
    if not pngBytes:
        raise ScreenOcrError("screenshot_failed", "截图失败，无法 OCR")
    if engine is None:
        try:
            engine = selectOcrEngine()
        except ValueError as exc:
            raise ScreenOcrError("ocr_unavailable", f"OCR 引擎配置非法: {exc}") from exc
    name = str(getattr(engine, "name", "unknown"))
    try:
        available = bool(engine.available())
    except Exception as exc:  # noqa: BLE001
        raise ScreenOcrError("ocr_unavailable", f"OCR 引擎 {name} 探测失败: {exc}") from exc
    if not available:
        raise ScreenOcrError(
            "ocr_unavailable",
            f"OCR 引擎 {name} 不可用（装 rapidocr-onnxruntime 或设置 NEUROVA_KB_OCR_ENGINE）",
        )
    recognizeBlocks = getattr(engine, "recognize_blocks", None)
    if not callable(recognizeBlocks):
        raise ScreenOcrError(
            "ocr_blocks_unavailable", f"OCR 引擎 {name} 不提供文本框（bbox）能力"
        )
    try:
        rawBlocks = recognizeBlocks(pngBytes)
    except Exception as exc:  # noqa: BLE001
        code = str(getattr(exc, "reason", "") or "ocr_failed")
        if code not in ("ocr_unavailable", "ocr_blocks_unavailable", "ocr_failed"):
            code = "ocr_failed"
        raise ScreenOcrError(code, str(exc)) from exc

    width, height = _imageSize(pngBytes)
    blocks: List[Dict[str, Any]] = []
    for raw in rawBlocks or []:
        block = _normalizeBlock(raw, width, height)
        if block:
            blocks.append(block)
    # 阅读顺序：先上后下、同排先左后右
    blocks.sort(key=lambda block: (block["bbox"][1], block["bbox"][0]))
    text = "\n".join(block["text"] for block in blocks)
    confidence = (
        round(sum(block["confidence"] for block in blocks) / len(blocks), 4)
        if blocks else 0.0
    )
    return {
        "success": True,
        "engine": name,
        "blocks": blocks,
        "text": text,
        "confidence": confidence,
        "width": width,
        "height": height,
    }


def blockCenter(block: Dict[str, Any]) -> Optional[List[int]]:
    bbox = block.get("bbox") if isinstance(block, dict) else None
    if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
        return None
    try:
        x, y, width, height = (int(v) for v in bbox)
    except (TypeError, ValueError):
        return None
    return [x + width // 2, y + height // 2]


def findText(
    blocks: List[Dict[str, Any]],
    text: str,
    *,
    exact: bool = False,
    ignore_case: bool = True,
    limit: int = 10,
) -> List[Dict[str, Any]]:
    """在 OCR 块里找文本；返回带 center 的匹配（按阅读顺序）。"""
    needle = str(text or "").strip()
    if not needle:
        return []
    if ignore_case:
        needle = needle.lower()
    matches: List[Dict[str, Any]] = []
    for block in blocks or []:
        candidate = str(block.get("text") or "")
        haystack = candidate.lower() if ignore_case else candidate
        hit = haystack == needle if exact else needle in haystack
        if not hit:
            continue
        center = blockCenter(block)
        if center is None:
            continue
        matches.append({**block, "center": center})
        if len(matches) >= max(1, int(limit or 1)):
            break
    return matches
