# -*- coding: utf-8 -*-
"""面板补拍预览降档：把已捕获的 settled 帧在内存压缩为 JPEG 预览。"""
from __future__ import annotations

from typing import Any, Optional

from neurova.core.logger import get_logger

logger = get_logger(__name__)

# E1-0/AS-E9：面板补拍预览降档口径（与 manager.screenshot jpeg_quality/max_edge 同源）
REFRESH_PREVIEW_JPEG_QUALITY = 60
REFRESH_PREVIEW_MAX_EDGE = 1600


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
