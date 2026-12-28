# -*- coding: utf-8 -*-
"""时间戳单源（P2-27）。

全仓 ISO 时间戳只允许从这里取：``nowIso()`` = 当前 UTC 时间的
``datetime.isoformat()``。各模块此前自抄的 ``_now``/``_now_iso`` 两行实现，
凡与本项目标逐字相同者一律改为 ``from neurova.core.time_utils import nowIso as _now``
委托；格式或语义有差异者（``timespec="seconds"``、``time.monotonic()``、
``time.time()`` 浮点 epoch 等）保留原地，不强行归一。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


def formatSrtTimestamp(seconds: float) -> str:
    """秒数 → SRT 时间戳（`00:00:00,000`，毫秒四舍五入）。SRT 导出唯一实现。"""
    millis = int(round(float(seconds) * 1000))
    h, rem = divmod(millis, 3600000)
    m, rem = divmod(rem, 60000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def nowIso(moment: Any = None, *, timespec: str = "auto") -> str:
    """UTC ISO-8601 时间戳唯一实现（与历史 ``_now``/``_now_iso`` 同语义）。

    - 无参或非 datetime 入参：取当前 UTC 时间（保留 ``isoformat()`` 默认行为）；
    - datetime 入参：naive 视为 UTC、aware 转 UTC 后输出；
    - ``timespec="seconds"`` 供只到秒级的账本调用。
    """
    if isinstance(moment, datetime):
        value = moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat(timespec=timespec)
    return datetime.now(timezone.utc).isoformat(timespec=timespec)
