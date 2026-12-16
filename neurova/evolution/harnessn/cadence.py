# -*- coding: utf-8 -*-
"""P5-2 持续演化节奏件：periodic 兜底 + 维护窗口（默认关闭）。

P5-2 的 event-driven 主路径已由 post-chat 触发；本模块只提供**兜底轮**：
env ``NEUROVA_RSI_PERIODIC_SECONDS`` 设置周期（<60 视为关闭），
``NEUROVA_RSI_MAINTENANCE_WINDOW`` 形如 ``HH:MM-HH:MM``（支持跨午夜）；
窗口外跳过本轮，不产生动作。配置缺失/非法一律不改变默认行为。
"""

from __future__ import annotations

import os
from datetime import datetime, time
from typing import Optional

from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = [
    "MAINTENANCE_WINDOW_ENV",
    "PERIODIC_SECONDS_ENV",
    "inMaintenanceWindow",
    "periodicIntervalSeconds",
]

PERIODIC_SECONDS_ENV = "NEUROVA_RSI_PERIODIC_SECONDS"
MAINTENANCE_WINDOW_ENV = "NEUROVA_RSI_MAINTENANCE_WINDOW"

MIN_PERIODIC_SECONDS = 60


def periodicIntervalSeconds() -> int:
    """periodic 兜底周期（秒）；未配置/非法/<60 返回 0（关闭）。"""
    raw = (os.environ.get(PERIODIC_SECONDS_ENV) or "").strip()
    try:
        value = int(raw) if raw else 0
    except ValueError:
        return 0
    return value if value >= MIN_PERIODIC_SECONDS else 0


def _parseClock(text: str) -> Optional[time]:
    parts = str(text or "").strip().split(":")
    if len(parts) != 2:
        return None
    try:
        hour, minute = int(parts[0]), int(parts[1])
    except ValueError as exc:
        logger.debug("维护窗口时间解析失败，按未配置处理: %r (%s)", text, exc)
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return time(hour=hour, minute=minute)


def inMaintenanceWindow(
    now: Optional[datetime] = None, window: Optional[str] = None
) -> bool:
    """当前时刻是否在维护窗口内；未配置/非法窗口 = 始终允许（fail-open）。"""
    raw = (window if window is not None else os.environ.get(MAINTENANCE_WINDOW_ENV) or "").strip()
    if not raw:
        return True
    if "-" not in raw:
        return True
    startText, endText = raw.split("-", 1)
    start = _parseClock(startText)
    end = _parseClock(endText)
    if start is None or end is None:
        return True
    current = (now or datetime.now()).time()
    if start <= end:
        return start <= current <= end
    # 跨午夜窗口（如 23:00-02:00）
    return current >= start or current <= end
