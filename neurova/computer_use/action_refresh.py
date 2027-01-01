# -*- coding: utf-8 -*-
"""AS-E2：慢模动作后补拍的自适应等待与会话级截图基线。

病根：`_emit_action_refreshed_screenshot` 在工具返回路径上固定
`await asyncio.sleep(ACTION_REFRESH_DELAY_SECONDS)`（500ms）后才抓一帧；
画面在 ~80–120ms 已刷新时仍白等剩余 400ms。

边界：
- 只缓存每个会话**最近一张已发截图**（有界 LRU），供下一次动作比较，不存盘；
- 差分复用 `evidence_frames.framesDifferNormalized`（不写第二份差分算法）；
- 无基线 / 零延迟 / 抓帧失败保持存量语义（抓不到帧返回 None，不伪造）；
- 同步等待画面变化（可最早在首探返回），不启后台任务，保持工具事件顺序与
  感知槽写入时序不变。
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import math
import threading
import time
from collections import OrderedDict
from typing import Any, Awaitable, Callable, Optional

from neurova.computer_use.evidence_frames import framesDifferNormalized

__all__ = [
    "ACTION_REFRESH_FIRST_PROBE_SECONDS",
    "ACTION_REFRESH_POLL_SECONDS",
    "MAX_TRACKED_SESSIONS",
    "rememberEmittedShot",
    "lastEmittedShot",
    "resetActionRefreshForTest",
    "waitForActionRefresh",
]

#: 首探等待（秒）：UI 动作后通常 <120ms 出画，先等一个最小渲染窗口。
ACTION_REFRESH_FIRST_PROBE_SECONDS = 0.08
#: 首探未变化时的轮询步长（秒）；总上限取既有 ACTION_REFRESH_DELAY_SECONDS。
ACTION_REFRESH_POLL_SECONDS = 0.1
#: 每会话基线只留最近一张；会话数有界防内存增长。
MAX_TRACKED_SESSIONS = 8

_SHOTS_LOCK = threading.RLock()
_RECENT_SHOTS: "OrderedDict[str, bytes]" = OrderedDict()


def _decodeShotBase64(screenshotBase64: Any) -> Optional[bytes]:
    if not isinstance(screenshotBase64, str):
        return None
    text = screenshotBase64.strip()
    if not text:
        return None
    if text.startswith("data:"):
        comma = text.find(",")
        if comma < 0:
            return None
        text = text[comma + 1:]
    try:
        raw = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        return None
    return raw or None


def rememberEmittedShot(sessionId: Any, screenshotBase64: Any) -> bool:
    """登记会话最近一张已发截图（补拍基线）；非法/空数据不覆盖旧基线。"""
    key = str(sessionId or "").strip()
    if not key:
        return False
    raw = _decodeShotBase64(screenshotBase64)
    if not raw:
        return False
    with _SHOTS_LOCK:
        _RECENT_SHOTS[key] = raw
        _RECENT_SHOTS.move_to_end(key)
        while len(_RECENT_SHOTS) > MAX_TRACKED_SESSIONS:
            _RECENT_SHOTS.popitem(last=False)
    return True


def lastEmittedShot(sessionId: Any) -> Optional[bytes]:
    key = str(sessionId or "").strip()
    if not key:
        return None
    with _SHOTS_LOCK:
        shot = _RECENT_SHOTS.get(key)
        if shot is not None:
            _RECENT_SHOTS.move_to_end(key)
        return shot


def resetActionRefreshForTest() -> None:
    with _SHOTS_LOCK:
        _RECENT_SHOTS.clear()


async def waitForActionRefresh(
    baselineBytes: Optional[bytes],
    captureFn: Callable[[], Optional[bytes]],
    *,
    delaySeconds: float,
    probeSeconds: Optional[float] = None,
    pollSeconds: Optional[float] = None,
    differFn: Optional[Callable[[Optional[bytes], Optional[bytes]], Optional[bool]]] = None,
    sleepFn: Optional[Callable[[float], Awaitable[Any]]] = None,
    toThreadFn: Optional[Callable[[Callable[[], Any]], Awaitable[Any]]] = None,
    nowFn: Optional[Callable[[], float]] = None,
) -> Optional[bytes]:
    """动作后自适应取补拍帧：首探变化即返回，否则轮询到既有延迟上限。

    - 无基线或延迟 <= 0：保持存量语义（<=0 直接抓一帧；无基线固定等延迟再抓）；
    - 有基线：先等最首探窗口并抓帧差分（`framesDifferNormalized`，与
      `framesDiffer` 同向：True=有变化/已变，False=无变化，None=不可判定）；
      True 立即返回；False/None 轮询到 deadline 后返回末帧；
    - 任何一次抓帧返回 None 即刻返回 None（不把缺失当成功）；
    - 注入 sleepFn/toThreadFn/nowFn 供单测确定性复算，且以尝试次数上界防止
      sleep 不推时钟时死循环。
    """
    if not callable(captureFn):
        return None
    delay = max(0.0, float(delaySeconds or 0.0))
    sleep = sleepFn or asyncio.sleep
    toThread = toThreadFn or asyncio.to_thread
    now = nowFn or time.monotonic
    differ = differFn or framesDifferNormalized

    async def _capture() -> Optional[bytes]:
        return await toThread(captureFn)

    if delay <= 0:
        return await _capture()
    if not baselineBytes:
        await sleep(delay)
        return await _capture()

    probe = (
        ACTION_REFRESH_FIRST_PROBE_SECONDS
        if probeSeconds is None
        else max(0.0, float(probeSeconds))
    )
    poll = (
        ACTION_REFRESH_POLL_SECONDS
        if pollSeconds is None
        else max(0.001, float(pollSeconds))
    )
    deadline = now() + delay
    firstWait = min(probe, delay)
    if firstWait > 0:
        await sleep(firstWait)
    first = await _capture()
    if first is None:
        return None
    if differ(baselineBytes, first) is True:
        return first
    last = first
    if now() >= deadline:
        return last

    maxAttempts = max(2, int(math.ceil(delay / poll)) + 2)
    attempts = 1
    while attempts < maxAttempts:
        remaining = deadline - now()
        if remaining <= 0:
            return last
        pause = min(poll, remaining)
        await sleep(pause)
        candidate = await _capture()
        attempts += 1
        if candidate is None:
            return None
        if pause >= remaining - 1e-12 or now() >= deadline:
            return candidate
        if differ(baselineBytes, candidate) is True:
            return candidate
        last = candidate
    return last