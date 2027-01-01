# -*- coding: utf-8 -*-
"""等待轮询的自适应退避（AS-E6，单源）。

`wait_element` / `wait_text` 的 `poll_interval_ms` 作为**轮询上限**；前几轮从
短间隔起步（`WAIT_POLL_INITIAL_MS=40ms`）逐次翻倍到上限，命中或超时即停。
这样快速出现的控件/文本不必先白等一个完整 250/300ms 周期，长时间未出现时
又不会退化成高频轮询。
"""
from __future__ import annotations

__all__ = ["WAIT_POLL_INITIAL_MS", "initialPollMs", "nextPollMs"]

WAIT_POLL_INITIAL_MS = 40


def initialPollMs(maxPollMs: int) -> int:
    cap = max(1, int(maxPollMs or 1))
    return min(cap, WAIT_POLL_INITIAL_MS)


def nextPollMs(currentMs: int, maxPollMs: int) -> int:
    cap = max(1, int(maxPollMs or 1))
    return min(cap, max(1, int(currentMs or 0)) * 2)