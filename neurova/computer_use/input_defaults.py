# -*- coding: utf-8 -*-
"""输入默认值单源（AS-E7）：逐字符键入间隔与拖拽时长。

- `DEFAULT_TYPE_INTERVAL_SECONDS=0.01`：`computer_type` 像素兜底逐字符间隔
  （原 0.05 → 20 字约 1s；0.01 后约 0.2s；长文本仍引导走 `computer_paste`）；
- `DEFAULT_DRAG_DURATION_SECONDS=0.25`：`computer_drag` 拖拽默认时长
  （原 0.5；下限仍由动作层钳制 min 0.05，防过快丢事件）；
- `DEFAULT_KEY_INTERVAL_SECONDS=0.05`：组合键/重复键间隔（AS-E4 已把单键重复改
  单次 `press(presses=N)`，该值保持不变，仅收口引用避免散落魔法数）。
"""
from __future__ import annotations

__all__ = [
    "DEFAULT_TYPE_INTERVAL_SECONDS",
    "DEFAULT_DRAG_DURATION_SECONDS",
    "DEFAULT_KEY_INTERVAL_SECONDS",
]

DEFAULT_TYPE_INTERVAL_SECONDS = 0.01
DEFAULT_DRAG_DURATION_SECONDS = 0.25
DEFAULT_KEY_INTERVAL_SECONDS = 0.05