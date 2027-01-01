# -*- coding: utf-8 -*-
"""帧缓存（A4）——按需有界 LRU，只存像素；帧权威仍在 `frame_registry`。

- 只接受 `SessionScope(tenantId, sessionKey)`（裸字符串/tuple 直接 TypeError），
  按会话分桶（每会话至多 3 帧、至多 32 会话），租户隔离天然成立；
- 差分复用 `evidence_frames.framesDiffer`（不写第二份差分算法），支持目标区域
  裁剪后差分；任一侧缺失/坏帧/尺寸不可比 → **None**（调用方不得把 None 当 False）；
- 只在前台动作前后/批次步骤按需抓帧，不启后台连续采集线程、不引入流式接口；
- `captureFrame(issue=True)` 经 `frame_registry.issueFrame` 签发 observation frame_id，
  缓存只存像素；动作后失效仍由既有 `frame_registry.invalidateFrame` 负责；
- `FAST_SETTLE_MS=300` 是可配等待上限（复用既有 `ACTION_REFRESH_DELAY_SECONDS=0.5`
  口径，取较小值，不叠加两次长等待）。
"""
from __future__ import annotations

import base64
import io
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from PIL import Image

from neurova.computer_use import evidence_frames
from neurova.computer_use.scoped_state import SessionScope

__all__ = [
    "MAX_FRAMES_PER_SESSION",
    "MAX_SESSIONS",
    "FAST_SETTLE_MS",
    "FAST_SETTLE_POLL_MS",
    "StoredFrame",
    "putFrame",
    "getFrame",
    "latestFrame",
    "listFrames",
    "clearSession",
    "resetForTest",
    "cropPngBytes",
    "frameDiff",
    "captureFrame",
    "issueFrameFromBytes",
    "waitForStepSettle",
    "waitForFrameStable",
    "settleSeconds",
]

MAX_FRAMES_PER_SESSION = 3
MAX_SESSIONS = 32
FAST_SETTLE_MS = 300
#: AS-E3：自适应 settle 的最小渲染窗口/轮询步长（毫秒）；总上限仍是 FAST_SETTLE_MS。
FAST_SETTLE_POLL_MS = 50

_LOCK = threading.RLock()
_SESSIONS: "OrderedDict[Tuple[str, str], OrderedDict[str, StoredFrame]]" = OrderedDict()


@dataclass(frozen=True)
class StoredFrame:
    frame_id: str
    pngBytes: bytes
    captured_at: float
    screen_metadata: Dict[str, Any] = field(default_factory=dict)
    source: str = ""


def _requireScope(scope: Any) -> SessionScope:
    if not isinstance(scope, SessionScope):
        raise TypeError("frame_cache 只接受 SessionScope(tenantId, sessionKey)")
    return scope


def _sessionKey(scope: SessionScope) -> Tuple[str, str]:
    return (scope.tenantId, scope.sessionKey)


def putFrame(
    scope: SessionScope,
    pngBytes: bytes,
    *,
    frame_id: Optional[str] = None,
    screen_metadata: Optional[Dict[str, Any]] = None,
    source: str = "",
) -> StoredFrame:
    """存入一帧（有界 LRU：每会话 3 帧、全局 32 会话）。"""
    _requireScope(scope)
    if not pngBytes:
        raise ValueError("putFrame 需要非空 pngBytes")
    frame = StoredFrame(
        frame_id=str(frame_id or f"cf-{uuid.uuid4().hex[:12]}"),
        pngBytes=bytes(pngBytes),
        captured_at=time.time(),
        screen_metadata=dict(screen_metadata or {}),
        source=str(source or ""),
    )
    key = _sessionKey(scope)
    with _LOCK:
        bucket = _SESSIONS.get(key)
        if bucket is None:
            bucket = OrderedDict()
            _SESSIONS[key] = bucket
        _SESSIONS.move_to_end(key)
        bucket[frame.frame_id] = frame
        bucket.move_to_end(frame.frame_id)
        while len(bucket) > MAX_FRAMES_PER_SESSION:
            bucket.popitem(last=False)
        while len(_SESSIONS) > MAX_SESSIONS:
            _SESSIONS.popitem(last=False)
    return frame


def getFrame(scope: SessionScope, frameId: str) -> Optional[StoredFrame]:
    _requireScope(scope)
    key = _sessionKey(scope)
    with _LOCK:
        bucket = _SESSIONS.get(key)
        if not bucket:
            return None
        hit = bucket.get(str(frameId or ""))
        if hit is None:
            return None
        bucket.move_to_end(hit.frame_id)
        return hit


def latestFrame(scope: SessionScope) -> Optional[StoredFrame]:
    _requireScope(scope)
    with _LOCK:
        bucket = _SESSIONS.get(_sessionKey(scope))
        if not bucket:
            return None
        return list(bucket.values())[-1]


def listFrames(scope: SessionScope) -> List[StoredFrame]:
    _requireScope(scope)
    with _LOCK:
        bucket = _SESSIONS.get(_sessionKey(scope))
        return list(bucket.values()) if bucket else []


def clearSession(scope: SessionScope) -> None:
    _requireScope(scope)
    with _LOCK:
        _SESSIONS.pop(_sessionKey(scope), None)


def resetForTest() -> None:
    with _LOCK:
        _SESSIONS.clear()


def _regionTuple(region: Any) -> Optional[Tuple[int, int, int, int]]:
    if isinstance(region, dict):
        try:
            return (
                int(region["x"]), int(region["y"]),
                int(region["width"]), int(region["height"]),
            )
        except (KeyError, TypeError, ValueError):
            return None
    if isinstance(region, (tuple, list)) and len(region) == 4:
        try:
            return tuple(int(v) for v in region)  # type: ignore[return-value]
        except (TypeError, ValueError):
            return None
    return None


def cropPngBytes(pngBytes: Optional[bytes], region: Any) -> Optional[bytes]:
    """按截图像素区域 (x, y, width, height) 裁剪 PNG 字节（越界 clamp）。"""
    if not pngBytes:
        return None
    parsed = _regionTuple(region)
    if parsed is None:
        return None
    x, y, width, height = parsed
    if width <= 0 or height <= 0:
        return None
    try:
        img = Image.open(io.BytesIO(pngBytes)).convert("RGB")
    except Exception:  # noqa: BLE001 - 坏帧按无法判定
        return None
    imgW, imgH = img.size
    left = max(0, min(x, imgW))
    top = max(0, min(y, imgH))
    right = max(0, min(x + width, imgW))
    bottom = max(0, min(y + height, imgH))
    if right <= left or bottom <= top:
        return None
    crop = img.crop((left, top, right, bottom))
    buf = io.BytesIO()
    crop.save(buf, format="PNG")
    return buf.getvalue()


def frameDiff(
    scope: SessionScope,
    beforeFrameId: str,
    afterFrameId: str,
    region: Any = None,
) -> Optional[bool]:
    """前后帧差分：True/False 为变化/无变化；缺失/坏帧/不可比 → None（不冒充 False）。"""
    _requireScope(scope)
    before = getFrame(scope, beforeFrameId)
    after = getFrame(scope, afterFrameId)
    if before is None or after is None:
        return None
    beforeBytes: Optional[bytes] = before.pngBytes
    afterBytes: Optional[bytes] = after.pngBytes
    if region is not None:
        beforeBytes = cropPngBytes(beforeBytes, region)
        afterBytes = cropPngBytes(afterBytes, region)
        if beforeBytes is None or afterBytes is None:
            return None
    return evidence_frames.framesDiffer(beforeBytes, afterBytes)


def issueFrameFromBytes(
    scope: SessionScope,
    manager: Any,
    pngBytes: Optional[bytes],
    *,
    source: str = "",
    screen_metadata: Optional[Dict[str, Any]] = None,
) -> Optional[StoredFrame]:
    """把已抓到的像素签发为 observation frame_id 并入库（不重新抓屏）。

    AS-E3：批末新鲜帧复用末步后帧时使用；也供 captureFrame(issue=True) 复用。
    空字节返回 None（调用方按无帧/失败处理，不伪造）。
    """
    _requireScope(scope)
    if not pngBytes:
        return None
    meta = screen_metadata
    if meta is None:
        try:
            meta = manager.screen_metadata() if manager is not None else None
        except Exception:  # noqa: BLE001 - 元数据缺失不影响像素缓存
            meta = None
    from neurova.computer_use import frame_registry

    frameId = frame_registry.issueFrame(
        scope.sessionKey, {"screen": meta},
        digest=frame_registry.frameDigest(pngBytes),
    )
    return putFrame(
        scope, pngBytes, frame_id=frameId, screen_metadata=meta, source=source
    )


def waitForStepSettle(
    beforeBytes: Optional[bytes],
    captureFn: Callable[[], Optional[bytes]],
    *,
    maxWaitSeconds: Optional[float] = None,
    pollSeconds: Optional[float] = None,
    sleepFn: Optional[Callable[[float], Any]] = None,
    nowFn: Optional[Callable[[], float]] = None,
    differFn: Optional[Callable[[Optional[bytes], Optional[bytes]], Optional[bool]]] = None,
) -> Optional[bytes]:
    """AS-E3：动作后按画面变化自适应抓后帧（替代固定 sleep(settleSeconds)）。

    - 有动作前帧：先等一个最小渲染窗口（pollSeconds，上限 FAST_SETTLE_POLL_MS）
      再抓帧差分；已变化（True）立即返回；未变化（False）/不可判定（None）
      继续轮询，到 settleSeconds 上限返回末帧；
    - 无动作前帧：沿用存量语义——固定等 maxWaitSeconds 后抓一帧；
    - 抓帧返回 None（失败）即刻如实返回 None（不把缺失当无变化）。
    注入 sleepFn/nowFn/differFn 使单测可确定性复算。
    """
    cap = settleSeconds() if maxWaitSeconds is None else max(0.0, float(maxWaitSeconds))
    poll = (
        FAST_SETTLE_POLL_MS / 1000.0
        if pollSeconds is None
        else max(0.001, float(pollSeconds))
    )
    sleep = sleepFn or time.sleep
    now = nowFn or time.monotonic
    differ = differFn or evidence_frames.framesDiffer
    if not callable(captureFn):
        return None
    if beforeBytes is None:
        if cap > 0:
            sleep(cap)
        return captureFn()
    if cap <= 0:
        return captureFn()
    deadline = now() + cap
    last: Optional[bytes] = None
    while True:
        remaining = deadline - now()
        if remaining <= 0:
            return last if last is not None else captureFn()
        sleep(min(poll, remaining))
        last = captureFn()
        if last is None:
            return None
        if differ(beforeBytes, last) is True:
            return last
        if deadline - now() <= poll:
            return last


def waitForFrameStable(
    baselineBytes: Optional[bytes],
    captureFn: Callable[[], Optional[bytes]],
    *,
    maxWaitSeconds: Optional[float] = None,
    pollSeconds: Optional[float] = None,
    sleepFn: Optional[Callable[[float], Any]] = None,
    nowFn: Optional[Callable[[], float]] = None,
    differFn: Optional[Callable[[Optional[bytes], Optional[bytes]], Optional[bool]]] = None,
) -> Optional[bytes]:
    """AS-E3：批末新鲜帧的稳定性等待（替代固定 sleep + 重抓）。

    以末步后帧为基线：立即抓一帧，与基线比较——无变化（False）说明已稳定，
    直接返回（免 300ms 固定睡）；有变化（True）/不可判定则短轮询相邻帧是否
    稳定，到 settleSeconds 上限返回末帧。无基线保持存量固定等待语义。
    """
    cap = settleSeconds() if maxWaitSeconds is None else max(0.0, float(maxWaitSeconds))
    poll = (
        FAST_SETTLE_POLL_MS / 1000.0
        if pollSeconds is None
        else max(0.001, float(pollSeconds))
    )
    sleep = sleepFn or time.sleep
    now = nowFn or time.monotonic
    differ = differFn or evidence_frames.framesDiffer
    if not callable(captureFn):
        return None
    if not baselineBytes:
        if cap > 0:
            sleep(cap)
        return captureFn()
    deadline = now() + cap
    current = captureFn()
    if current is None:
        return None
    if differ(baselineBytes, current) is False:
        return current
    while True:
        remaining = deadline - now()
        if remaining <= 0:
            return current
        sleep(min(poll, remaining))
        nxt = captureFn()
        if nxt is None:
            return current
        changed = differ(current, nxt)
        current = nxt
        if changed is False:
            return current
        if deadline - now() <= poll:
            return current


def captureFrame(
    scope: SessionScope,
    manager: Any,
    *,
    source: str = "",
    issue: bool = False,
    screen_metadata: Optional[Dict[str, Any]] = None,
) -> Optional[StoredFrame]:
    """按需抓一帧并缓存；`issue=True` 时经 frame_registry 签发新 observation frame_id。"""
    _requireScope(scope)
    try:
        png = manager.screenshot()
    except Exception:  # noqa: BLE001 - 截图失败按无帧（不伪造）
        png = None
    if not png:
        return None
    meta = screen_metadata
    if meta is None:
        try:
            meta = manager.screen_metadata()
        except Exception:  # noqa: BLE001 - 元数据缺失不影响像素缓存
            meta = None
    if issue:
        return issueFrameFromBytes(
            scope, manager, png, source=source, screen_metadata=meta
        )
    return putFrame(
        scope, png, frame_id=None, screen_metadata=meta, source=source
    )


def settleSeconds() -> float:
    """动作后 settle 等待上限（秒）：FAST_SETTLE_MS 与既有刷新延迟取小，不叠加。"""
    try:
        from neurova.tool_layers.computer_tools import ACTION_REFRESH_DELAY_SECONDS

        refreshDelay = float(ACTION_REFRESH_DELAY_SECONDS)
    except Exception:  # noqa: BLE001 - 不可读时按 FAST_SETTLE_MS 单源
        refreshDelay = FAST_SETTLE_MS / 1000.0
    return max(0.0, min(FAST_SETTLE_MS / 1000.0, refreshDelay))


def encodePngBase64(pngBytes: bytes) -> str:
    return base64.b64encode(pngBytes).decode("ascii")
