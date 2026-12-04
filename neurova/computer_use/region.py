# -*- coding: utf-8 -*-
"""截图/OCR 区域（region）契约——单一事实源（J5）。

坐标空间：**截图像素**（相对虚拟屏左上角），与 `computer_click` 的输入同一
空间；不是屏幕绝对坐标（多屏虚拟原点可为负），也不是裁剪图内坐标。

注意 OCR bbox 的词表是 ``[left, top, width, height]``（screen_ocr 归一化口径），
不是 x1/y1/x2/y2——偏移只能加 left/top，不能加 width/height。

两个纯函数：
- ``parseRegion``：工具入参 dict → (x,y,width,height) 或精确错误文案；
- ``offsetRegionFrame``：把裁剪图上的 OCR 结果回加成截图像素绝对坐标，
  并在结果里回显 region（消费方不必自己记偏移）。

校验边界（宽高 > 0、坐标非负、不超虚拟屏）由调用方拿虚拟屏尺寸二次做；
本模块只保证形状与局部合法。
"""
from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

__all__ = ["REGION_KEYS", "parseRegion", "validateRegionBounds", "offsetRegionFrame"]

REGION_KEYS = ("x", "y", "width", "height")


def parseRegion(value: Any) -> Tuple[Optional[Tuple[int, int, int, int]], str]:
    """解析工具入参 region；返回 ((x,y,w,h), "") 或 (None, 错误文案)。"""
    if value is None:
        return None, ""
    if not isinstance(value, dict):
        return None, "region 须为对象 {x,y,width,height}"
    missing = [key for key in REGION_KEYS if key not in value]
    if missing:
        return None, f"region 缺少字段: {','.join(missing)}"
    try:
        x, y, width, height = (int(value[key]) for key in REGION_KEYS)
    except (TypeError, ValueError):
        return None, "region 的 x/y/width/height 须为整数"
    if width <= 0 or height <= 0:
        return None, "region 的 width/height 必须为正"
    if x < 0 or y < 0:
        return None, "region 的 x/y 须为非负（截图像素空间）"
    return (x, y, width, height), ""


def validateRegionBounds(
    region: Tuple[int, int, int, int],
    virtualSize: Optional[Tuple[int, int]],
) -> str:
    """按虚拟屏尺寸校验区域是否越界；尺寸不可用（None）时跳过（不臆造）。"""
    if not virtualSize:
        return ""
    vw, vh = int(virtualSize[0]), int(virtualSize[1])
    if vw <= 0 or vh <= 0:
        return ""
    x, y, width, height = region
    if x + width > vw or y + height > vh:
        return f"region 超出虚拟屏范围: {region} 不在 {vw}x{vh} 内"
    return ""


def offsetRegionFrame(
    frame: Dict[str, Any], region: Tuple[int, int, int, int]
) -> Dict[str, Any]:
    """裁剪图 OCR 结果 → 截图像素绝对坐标（bbox 加 region 偏移并回显）。"""
    x, y, width, height = region
    out = dict(frame)
    blocks = []
    for block in frame.get("blocks") or []:
        if not isinstance(block, dict):
            continue
        item = dict(block)
        bbox = item.get("bbox")
        if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
            try:
                # [left, top, width, height]：只偏移 left/top
                item["bbox"] = (
                    int(bbox[0]) + x,
                    int(bbox[1]) + y,
                    int(bbox[2]),
                    int(bbox[3]),
                )
            except (TypeError, ValueError):
                pass
        blocks.append(item)
    out["blocks"] = blocks
    out["region"] = {"x": x, "y": y, "width": width, "height": height}
    out["space"] = "screenshot_pixels_absolute"
    return out
