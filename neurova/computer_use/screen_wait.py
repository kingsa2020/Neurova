# -*- coding: utf-8 -*-
"""桌面像素条件等待（A3，reference_ag 加固批）——computer_wait 的判别引擎。

动机：桌面域模型等"弹窗出现/页面加载完"只能盲截图循环（M3 教训：空转到步数
耗尽）或靠 stall_guard 事后提醒；浏览器域有 browser_wait（DOM 条件），桌面域
缺一个"等画面变化/稳定再行动"的一等原语。本模块把 framesDiffer（三值差分）
与"等待"组合成纯函数，帧权威（issueFrame）由工具层在终帧上签发——分层不越界。

诚实性纪律（与 framesDiffer 同源）：
- 差分 None（解码失败/缺帧）**不得当 False 用**：changed 语义下不判 matched；
  stable 语义下中断当前稳定段，并在结果中如实计数 unverified_intervals；
- 视觉匹配**不是动作生效的因果确认**——matched 只说明画面变了/稳了；
- 超时不重放、不自动重试：返回 matched=False + 终帧交给调用方自行判断。

线程模型：waitOnScreen 是同步阻塞纯函数（screenshotFn/sleepFn/nowFn 全注入，
可测）；工具层把它整体丢进 asyncio.to_thread，不卡事件循环。观察类动作——
不持前台租约、不持 desktop 车道（与 computer_screenshot 同纪律）。
"""

from __future__ import annotations

import io as _io
import time
from typing import Any, Callable, Dict, Optional, Tuple

from PIL import Image

from neurova.computer_use.evidence_frames import framesDiffer
from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = ["WAIT_CONDITIONS", "TIMEOUT_MAX_MS", "POLL_INTERVAL_MAX_MS", "waitOnScreen"]

#: 条件封闭集（schema enum 同源）
WAIT_CONDITIONS = ("changed", "stable")

#: 超时上限（毫秒）
TIMEOUT_MAX_MS = 25_000

#: 采样间隔上限/下限（毫秒；下限防 busy-loop）
POLL_INTERVAL_MAX_MS = 1_000
POLL_INTERVAL_MIN_MS = 50


def _cropRegion(pngBytes: Optional[bytes], region: Optional[Tuple[int, int, int, int]]) -> Optional[bytes]:
    """按 region（截图像素坐标 x,y,w,h）裁剪；越界 clamp；失败返回 None。"""
    if not pngBytes or not region:
        return pngBytes
    try:
        img = Image.open(_io.BytesIO(pngBytes)).convert("RGB")
        x, y, w, h = (int(v) for v in region)
        w = max(1, w)
        h = max(1, h)
        left = min(max(x, 0), max(0, img.size[0] - 1))
        top = min(max(y, 0), max(0, img.size[1] - 1))
        right = min(left + w, img.size[0])
        bottom = min(top + h, img.size[1])
        if right - left < 1 or bottom - top < 1:
            return None
        buf = _io.BytesIO()
        img.crop((left, top, right, bottom)).save(buf, format="PNG")
        return buf.getvalue()
    except Exception as exc:  # noqa: BLE001 - 坏帧不阻断等待（按 None 诚实处理）
        logger.debug("region 裁剪失败（按不可判定处理）: %s", exc)
        return None


def waitOnScreen(
    *,
    screenshotFn: Callable[[], Optional[bytes]],
    condition: str,
    stableMs: int = 500,
    timeoutMs: int = 5000,
    pollIntervalMs: int = 250,
    region: Optional[Tuple[int, int, int, int]] = None,
    sleepFn: Optional[Callable[[float], None]] = None,
    nowFn: Optional[Callable[[], float]] = None,
) -> Dict[str, Any]:
    """等待画面满足条件（changed=出现变化 / stable=连续无变化）。

    Returns:
        {matched: bool, condition, waited_ms, unverified_intervals,
         wait_timed_out: bool（仅超时档）, final_png: bytes|None（终帧字节，
         供工具层推送面板与签发观测帧——不进 LLM 文本结果面）}。
    """
    if condition not in WAIT_CONDITIONS:
        raise ValueError(f"condition 越界: {condition!r}（允许 {WAIT_CONDITIONS}）")
    sleep = sleepFn or time.sleep
    now = nowFn or time.monotonic
    timeoutMs = min(max(int(timeoutMs or 5000), 0), TIMEOUT_MAX_MS)
    pollMs = min(max(int(pollIntervalMs or 250), POLL_INTERVAL_MIN_MS), POLL_INTERVAL_MAX_MS)
    stableMs = max(int(stableMs or 0), 0)

    startedAt = now()
    unverified = 0
    quietMs = 0.0
    prev = _cropRegion(screenshotFn(), region)
    # 超时判断在循环体开头；首轮即超时（负值/亚毫秒 timeout 归一为 0）时
    # cur 尚未赋值。基帧就是此刻画面，先钉住它——超时分支的"终帧"不外借
    # 未初始化变量（审计 2026-12-03 P1-01）。
    cur = prev

    while True:
        elapsedMs = (now() - startedAt) * 1000.0
        if elapsedMs >= timeoutMs:
            return {
                "matched": False,
                "wait_timed_out": True,
                "condition": condition,
                "waited_ms": int(elapsedMs),
                "unverified_intervals": unverified,
                "final_png": cur if cur is not None else None,
            }
        sleep(pollMs / 1000.0)
        cur = _cropRegion(screenshotFn(), region)
        if prev is None or cur is None:
            # 缺帧/解码失败：诚实计数，不判 matched；stable 段清零
            unverified += 1
            quietMs = 0.0
            if cur is not None:
                prev = cur
            continue
        differ = framesDiffer(prev, cur)
        if condition == "changed":
            if differ is True:
                return {
                    "matched": True,
                    "condition": condition,
                    "waited_ms": int((now() - startedAt) * 1000.0),
                    "unverified_intervals": unverified,
                    "final_png": cur,
                }
        else:  # stable
            if differ is False:
                quietMs += pollMs
                if quietMs >= stableMs:
                    return {
                        "matched": True,
                        "condition": condition,
                        "waited_ms": int((now() - startedAt) * 1000.0),
                        "unverified_intervals": unverified,
                        "final_png": cur,
                    }
            else:
                # True（变化）或 None（不可判定）都断稳定段
                quietMs = 0.0
                if differ is None:
                    unverified += 1
        prev = cur
