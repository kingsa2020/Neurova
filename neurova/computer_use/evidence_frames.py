# -*- coding: utf-8 -*-
"""动作证据帧（T5，reference_af 拆解卡）——前台点动作的前/后帧 + 动作点局部裁剪。

对齐 Agent-S BBoN narrator 的取证读数思路
（gui_agents/s3/bbon/behavior_narrator.py:36-168：动作前帧画标记、动作点局部
放大），本仓把它做成动作结果的**证据面**：开启档下，click/drag 采集动作前后
帧并按动作点裁 300×300 局部图，存入有界证据库（LRU 32）供审批/失败归因/面板
消费。

边界：
- **默认关**：env ``NEUROVA_CU_EVIDENCE_FRAMES`` 灰度（开启后每个点动作多两次
  截图，成本自知）；
- **像素不进 LLM 结果面**：工具结果只挂元数据（evidence_id/point/crop_size），
  与 computer_screenshot "base64 撑爆上下文" 纪律同源；
- **护栏拒绝的动作不产帧**（帧采集在车道持有窗口内进行，拒绝路径无帧）；
- 覆盖面：click/drag（有动作点的点动作）；key/paste 无坐标点，不产帧。
"""

from __future__ import annotations

import base64
import io
import os
import threading
import uuid
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image

from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = [
    "EVIDENCE_FRAMES_ENV",
    "evidenceFramesEnabled",
    "buildEvidenceCrop",
    "buildEvidencePair",
    "frameRgbImage",
    "framesDiffer",
    "framesDifferImages",
    "framesDifferNormalized",
    "normalizeFrameRegion",
    "cropRgbImage",
    "cropFrameRegion",
    "changedBoundingBox",
    "expandFrameRegion",
    "intersectFrameRegions",
    "encodeRgbPng",
    "storeEvidence",
    "getEvidence",
    "attachToResult",
]

#: 证据帧档开关（灰度；缺省关）。
EVIDENCE_FRAMES_ENV = "NEUROVA_CU_EVIDENCE_FRAMES"

#: 局部裁剪窗（正方形边长，像素）。
EVIDENCE_CROP_SIZE = 300

#: 证据库容量（LRU；超限淘汰最旧）。
_EVIDENCE_STORE_MAX = 32

_storeLock = threading.RLock()
_store: Dict[str, Dict[str, Any]] = {}


def evidenceFramesEnabled() -> bool:
    """证据帧档是否开启（env 显式值，缺省关）。"""
    raw = str(os.environ.get(EVIDENCE_FRAMES_ENV, "")).strip().lower()
    return raw in ("1", "true", "yes", "on")


_NUMPY_MODULE: Any = None


def _numpyModule() -> Optional[Any]:
    """惰性取 numpy（AS-E5 快差分加速）；不可用返回 None 由逐像素回落。"""
    global _NUMPY_MODULE
    if _NUMPY_MODULE is None:
        try:
            import numpy

            _NUMPY_MODULE = numpy
        except Exception:  # noqa: BLE001 - 仅性能回落，不阻断差分
            _NUMPY_MODULE = False
    return _NUMPY_MODULE or None


def _decodeRgbFrame(rawBytes: Optional[bytes]) -> Optional[Image.Image]:
    if not rawBytes:
        return None
    try:
        img = Image.open(io.BytesIO(rawBytes))
        return img if img.mode == "RGB" else img.convert("RGB")
    except Exception as exc:  # noqa: BLE001 - 坏帧不阻断动作结果
        logger.debug("帧差分解码失败: %s", exc)
        return None


def frameRgbImage(frame: Any) -> Optional[Image.Image]:
    """把帧载荷（PNG/JPEG bytes 或 PIL Image/带 .image 的帧对象）归一到 RGB PIL 图。"""
    if frame is None:
        return None
    if isinstance(frame, Image.Image):
        return frame if frame.mode == "RGB" else frame.convert("RGB")
    if isinstance(frame, (bytes, bytearray, memoryview)):
        return _decodeRgbFrame(bytes(frame))
    image = getattr(frame, "image", None)
    if isinstance(image, Image.Image):
        return image if image.mode == "RGB" else image.convert("RGB")
    png = getattr(frame, "pngBytes", None)
    if isinstance(png, (bytes, bytearray, memoryview)):
        return _decodeRgbFrame(bytes(png))
    return None


def _differRgbImages(imgA: Image.Image, imgB: Image.Image, threshold: float) -> Optional[bool]:
    """同尺寸两帧像素差分（降采样 + 抗噪通道差占比；唯一像素差分实现）。"""
    scale = max(1, imgA.size[0] // 240)
    target = (max(1, imgA.size[0] // scale), max(1, imgA.size[1] // scale))
    smallA = imgA.resize(target)
    smallB = imgB.resize(target)
    numpyModule = _numpyModule()
    if numpyModule is not None:
        try:
            arrA = numpyModule.asarray(smallA, dtype=numpyModule.int16)
            arrB = numpyModule.asarray(smallB, dtype=numpyModule.int16)
            changedGrid = numpyModule.abs(arrA - arrB).sum(axis=2) > 24
            if changedGrid.size == 0:
                return None
            return float(changedGrid.mean()) > threshold
        except Exception:  # noqa: BLE001 - numpy 异常回落逐像素实现
            pass
    pixelsA, pixelsB = smallA.load(), smallB.load()
    total = changed = 0
    for y in range(target[1]):
        for x in range(target[0]):
            pa, pb = pixelsA[x, y], pixelsB[x, y]
            total += 1
            if (abs(pa[0] - pb[0]) + abs(pa[1] - pb[1]) + abs(pa[2] - pb[2])) > 24:
                changed += 1
    if total == 0:
        return None
    return (changed / total) > threshold


def framesDifferImages(
    beforeFrame: Any,
    afterFrame: Any,
    threshold: float = 0.01,
) -> Optional[bool]:
    """接受 PNG/JPEG bytes 或 PIL Image 的帧差原语（内存图免编解码，AS-E5 共用）。"""
    if not beforeFrame or not afterFrame:
        return None
    imgA = frameRgbImage(beforeFrame)
    imgB = frameRgbImage(afterFrame)
    if imgA is None or imgB is None:
        return None
    if imgA.size != imgB.size:
        return True  # 尺寸变化本身就是画面变化（窗口开合/缩放）
    return _differRgbImages(imgA, imgB, threshold)


def framesDiffer(
    beforeBytes: Optional[bytes],
    afterBytes: Optional[bytes],
    threshold: float = 0.01,
) -> Optional[bool]:
    """前后帧像素差分判别画面是否变化（C4 卡顿熔断的判别原语）。

    降采样加速 + 抗噪：按像素通道差（>24/通道和）的占比超阈值判变化。

    Returns:
        True/False＝变化/无变化；任一侧缺失或解码失败＝None（无法判定，
        调用方不得把 None 当 False 用）。
    """
    return framesDifferImages(beforeBytes, afterBytes, threshold)


def normalizeFrameRegion(region: Any) -> Optional[Tuple[int, int, int, int]]:
    """区域 → (x, y, width, height) 整数元组；非法/零面积 → None。"""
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
            parsed = tuple(int(v) for v in region)
        except (TypeError, ValueError):
            return None
    else:
        return None
    if parsed[2] <= 0 or parsed[3] <= 0:
        return None
    return parsed  # type: ignore[return-value]


def cropRgbImage(image: Optional[Image.Image], region: Any) -> Optional[Image.Image]:
    """按 (x, y, width, height) 在内存中裁剪 RGB 图（越界 clamp；不重编码 PNG）。"""
    if image is None or not isinstance(image, Image.Image):
        return None
    parsed = normalizeFrameRegion(region)
    if parsed is None:
        return None
    x, y, width, height = parsed
    imgW, imgH = image.size
    left = max(0, min(x, imgW))
    top = max(0, min(y, imgH))
    right = max(0, min(x + width, imgW))
    bottom = max(0, min(y + height, imgH))
    if right <= left or bottom <= top:
        return None
    return image.crop((left, top, right, bottom))


def cropFrameRegion(frame: Any, region: Any) -> Optional[Image.Image]:
    """bytes/PIL 帧载荷 → 区域裁剪后的 RGB 图；坏帧/非法区域 → None。"""
    return cropRgbImage(frameRgbImage(frame), region)


def expandFrameRegion(
    region: Any,
    imageWidth: int,
    imageHeight: int,
    pad: int = 8,
) -> Optional[Tuple[int, int, int, int]]:
    """区域四周外扩 pad 像素并 clamp 到图像边界。"""
    parsed = normalizeFrameRegion(region)
    if parsed is None:
        return None
    x, y, width, height = parsed
    left = max(0, x - max(0, int(pad)))
    top = max(0, y - max(0, int(pad)))
    right = min(int(imageWidth), x + width + max(0, int(pad)))
    bottom = min(int(imageHeight), y + height + max(0, int(pad)))
    if right <= left or bottom <= top:
        return None
    return left, top, right - left, bottom - top


def intersectFrameRegions(regionA: Any, regionB: Any) -> Optional[Tuple[int, int, int, int]]:
    """两个区域的交集；无交集/非法 → None。"""
    a = normalizeFrameRegion(regionA)
    b = normalizeFrameRegion(regionB)
    if a is None or b is None:
        return None
    left = max(a[0], b[0])
    top = max(a[1], b[1])
    right = min(a[0] + a[2], b[0] + b[2])
    bottom = min(a[1] + a[3], b[1] + b[3])
    if right <= left or bottom <= top:
        return None
    return left, top, right - left, bottom - top


def changedBoundingBox(beforeFrame: Any, afterFrame: Any) -> Optional[Tuple[int, int, int, int]]:
    """两帧像素变化的包围盒 (x,y,w,h)；像素完全一致/坏帧 → None，尺寸不同 → after 全幅。"""
    imgA = frameRgbImage(beforeFrame)
    imgB = frameRgbImage(afterFrame)
    if imgA is None or imgB is None:
        return None
    if imgA.size != imgB.size:
        return 0, 0, imgB.size[0], imgB.size[1]
    try:
        from PIL import ImageChops

        bbox = ImageChops.difference(imgA, imgB).getbbox()
    except Exception:  # noqa: BLE001 - 坏帧按无变化（不伪造）
        return None
    if bbox is None:
        return None
    left, top, right, bottom = bbox
    if right <= left or bottom <= top:
        return None
    return left, top, right - left, bottom - top


def encodeRgbPng(image: Optional[Image.Image]) -> Optional[bytes]:
    """把 RGB 图编码为 PNG 字节（按需编一次；失败→None）。"""
    if image is None or not isinstance(image, Image.Image):
        return None
    try:
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        return buf.getvalue()
    except Exception as exc:  # noqa: BLE001 - 编码失败按无字节
        logger.debug("帧 PNG 编码失败: %s", exc)
        return None


def framesDifferNormalized(
    beforeBytes: Optional[bytes],
    afterBytes: Optional[bytes],
    threshold: float = 0.01,
) -> Optional[bool]:
    """跨尺寸/格式的归一化差分（补拍基线 vs 降档候选帧使用）。

    与 `framesDiffer` 的三值契约同向（True/False/None），差别只在尺寸不同时
    不直接判变化，而是把两帧按各自宽高比归一到同宽 240px 后再走同一像素
    差分；归一后尺寸仍不同（宽高比变了）才判 True。
    """
    if not beforeBytes or not afterBytes:
        return None
    if beforeBytes == afterBytes:
        return False
    imgA = _decodeRgbFrame(beforeBytes)
    imgB = _decodeRgbFrame(afterBytes)
    if imgA is None or imgB is None:
        return None
    if imgA.size == imgB.size:
        return _differRgbImages(imgA, imgB, threshold)

    def _normalized(img: Image.Image) -> Image.Image:
        width, height = img.size
        if width <= 0 or height <= 0:
            return img
        targetWidth = min(240, width)
        targetHeight = max(1, round(height * targetWidth / width))
        if img.size == (targetWidth, targetHeight):
            return img
        return img.resize((targetWidth, targetHeight))

    smallA = _normalized(imgA)
    smallB = _normalized(imgB)
    if smallA.size != smallB.size:
        return True  # 宽高比变化本身即画面变化
    return _differRgbImages(smallA, smallB, threshold)


def buildEvidenceCrop(
    pngBytes: Optional[bytes],
    point: Tuple[float, float],
    cropSize: int = EVIDENCE_CROP_SIZE,
    label: str = "",
) -> Optional[Dict[str, Any]]:
    """按动作点裁局部图（越界 clamp；画面小于裁剪窗按整幅取）。

    Returns:
        {"point": [x, y], "crop_box": [l, t, r, b], "crop_size": n,
         "png_b64": str, "label": str}；输入空/解码失败返回 None。
    """
    if not pngBytes:
        return None
    try:
        img = Image.open(io.BytesIO(pngBytes)).convert("RGB")
    except Exception as exc:  # noqa: BLE001 - 坏帧不阻断动作结果
        logger.debug("证据帧解码失败: %s", exc)
        return None
    screenW, screenH = img.size
    px, py = int(point[0]), int(point[1])
    half = max(1, int(cropSize)) // 2
    left = min(max(px - half, 0), max(0, screenW - int(cropSize)))
    top = min(max(py - half, 0), max(0, screenH - int(cropSize)))
    right = min(left + int(cropSize), screenW)
    bottom = min(top + int(cropSize), screenH)
    crop = img.crop((left, top, right, bottom))
    buf = io.BytesIO()
    crop.save(buf, format="PNG")
    return {
        "point": [px, py],
        "crop_box": [left, top, right, bottom],
        "crop_size": int(cropSize),
        "png_b64": base64.b64encode(buf.getvalue()).decode("ascii"),
        "label": label,
    }


def buildEvidencePair(
    beforeBytes: Optional[bytes],
    afterBytes: Optional[bytes],
    point: Tuple[float, float],
    cropSize: int = EVIDENCE_CROP_SIZE,
) -> Optional[Dict[str, Any]]:
    """动作前/后帧 → 证据对（任一侧裁剪失败仍保留另一侧）。"""
    before = buildEvidenceCrop(beforeBytes, point, cropSize, label="before")
    after = buildEvidenceCrop(afterBytes, point, cropSize, label="after")
    if before is None and after is None:
        return None
    return {
        "evidence_id": f"ev_{uuid.uuid4().hex[:12]}",
        "point": [int(point[0]), int(point[1])],
        "crop_size": int(cropSize),
        "before": before,
        "after": after,
    }


def storeEvidence(pair: Dict[str, Any]) -> str:
    """证据对入有界库（LRU 32），返回 evidence_id。"""
    with _storeLock:
        _store[pair["evidence_id"]] = pair
        while len(_store) > _EVIDENCE_STORE_MAX:
            _store.pop(next(iter(_store)))
    return pair["evidence_id"]


def getEvidence(evidenceId: str) -> Optional[Dict[str, Any]]:
    """按 id 取证据对（审批/失败归因/面板消费面）；不存在返回 None。"""
    with _storeLock:
        return _store.get(str(evidenceId or ""))


def attachToResult(result: Dict[str, Any], pair: Dict[str, Any]) -> None:
    """把证据**元数据**挂到动作结果（像素留证据库，不进 LLM 上下文）。"""
    result["evidence_frames"] = {
        "evidence_id": pair["evidence_id"],
        "point": list(pair["point"]),
        "crop_size": pair["crop_size"],
    }
