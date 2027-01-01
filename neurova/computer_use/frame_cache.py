# -*- coding: utf-8 -*-
"""帧缓存（A4）——按需有界 LRU，只存像素；帧权威仍在 `frame_registry`。

- 只接受 `SessionScope(tenantId, sessionKey)`（裸字符串/tuple 直接 TypeError），
  按会话分桶（每会话至多 3 帧、至多 32 会话），租户隔离天然成立；
- 差分复用 `evidence_frames.framesDifferImages`（不写第二份差分算法），支持目标
  区域裁剪后差分；任一侧缺失/坏帧/尺寸不可比 → **None**（调用方不得把 None 当 False）；
- 只在前台动作前后/批次步骤按需抓帧，不启后台连续采集线程、不引入流式接口；
- `captureFrame(issue=True)` 经 `frame_registry.issueFrame` 签发 observation frame_id，
  缓存只存像素；动作后失效仍由既有 `frame_registry.invalidateFrame` 负责；
- AS-E5：`captureFrame(..., cache=False)` 优先走 `manager.captureScreenImage()`
  内存 RGB 图快路径（不编全屏 PNG、不占 LRU）；`StoredFrame.pngBytes` 惰性编码，
  步骤帧载荷贯穿内存图直至批末签发 `issueFrameFromImage` 才编一次 PNG；
- `FAST_SETTLE_MS=300` 是可配等待上限（复用既有 `ACTION_REFRESH_DELAY_SECONDS=0.5`
  口径，取较小值，不叠加两次长等待）。
"""
from __future__ import annotations

import base64
import threading
import time
import uuid
from collections import OrderedDict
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
    "framePayload",
    "issueFrameFromBytes",
    "issueFrameFromImage",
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


class StoredFrame:
    """帧缓存条目；PNG 字节可惰性由内存图编码（AS-E5 步骤帧免抓帧期编码）。"""
    __slots__ = ("frame_id", "captured_at", "screen_metadata", "source", "_image", "_pngBytes")

    def __init__(
        self,
        frame_id: str,
        pngBytes: Optional[bytes] = None,
        captured_at: Optional[float] = None,
        screen_metadata: Optional[Dict[str, Any]] = None,
        source: str = "",
        image: Optional[Image.Image] = None,
    ) -> None:
        self.frame_id = str(frame_id)
        self.captured_at = float(captured_at if captured_at is not None else time.time())
        self.screen_metadata = dict(screen_metadata or {})
        self.source = str(source or "")
        self._image = image if isinstance(image, Image.Image) else None
        self._pngBytes = bytes(pngBytes) if pngBytes else None

    @property
    def image(self) -> Optional[Image.Image]:
        return self._image

    @property
    def pngBytes(self) -> bytes:
        if self._pngBytes is None:
            if self._image is None:
                return b""
            encoded = evidence_frames.encodeRgbPng(self._image)
            if encoded is None:
                return b""
            self._pngBytes = encoded
        return self._pngBytes


def _requireScope(scope: Any) -> SessionScope:
    if not isinstance(scope, SessionScope):
        raise TypeError("frame_cache 只接受 SessionScope(tenantId, sessionKey)")
    return scope


def _sessionKey(scope: SessionScope) -> Tuple[str, str]:
    return (scope.tenantId, scope.sessionKey)


def putFrame(
    scope: SessionScope,
    pngBytes: Optional[bytes] = None,
    *,
    frame_id: Optional[str] = None,
    screen_metadata: Optional[Dict[str, Any]] = None,
    source: str = "",
    image: Optional[Image.Image] = None,
) -> StoredFrame:
    """存入一帧（有界 LRU：每会话 3 帧、全局 32 会话；pngBytes 或 image 至少一个）。"""
    _requireScope(scope)
    if not pngBytes and image is None:
        raise ValueError("putFrame 需要非空 pngBytes")
    frame = StoredFrame(
        frame_id=str(frame_id or f"cf-{uuid.uuid4().hex[:12]}"),
        pngBytes=bytes(pngBytes) if pngBytes else None,
        captured_at=time.time(),
        screen_metadata=dict(screen_metadata or {}),
        source=str(source or ""),
        image=image,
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
    return evidence_frames.normalizeFrameRegion(region)


def framePayload(frame: Any) -> Any:
    """StoredFrame → 内部像素载荷：有内存 RGB 图用图（免编解码），否则 PNG 字节。"""
    if isinstance(frame, StoredFrame):
        return frame.image if frame.image is not None else frame.pngBytes
    return frame


def cropPngBytes(pngBytes: Optional[bytes], region: Any) -> Optional[bytes]:
    """按截图像素区域 (x, y, width, height) 裁剪 PNG 字节（越界 clamp）。"""
    if not pngBytes:
        return None
    if _regionTuple(region) is None:
        return None
    crop = evidence_frames.cropFrameRegion(pngBytes, region)
    if crop is None:
        return None
    return evidence_frames.encodeRgbPng(crop)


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
    beforePayload = framePayload(before)
    afterPayload = framePayload(after)
    if region is not None:
        beforePayload = evidence_frames.cropFrameRegion(beforePayload, region)
        afterPayload = evidence_frames.cropFrameRegion(afterPayload, region)
        if beforePayload is None or afterPayload is None:
            return None
    return evidence_frames.framesDifferImages(beforePayload, afterPayload)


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


def issueFrameFromImage(
    scope: SessionScope,
    manager: Any,
    image: Optional[Image.Image],
    *,
    source: str = "",
    screen_metadata: Optional[Dict[str, Any]] = None,
) -> Optional[StoredFrame]:
    """把内存 RGB 图在批末按需编一次 PNG 并签发 observation frame_id（AS-E5）。"""
    _requireScope(scope)
    if image is None or not isinstance(image, Image.Image):
        return None
    pngBytes = evidence_frames.encodeRgbPng(image)
    if not pngBytes:
        return None
    return issueFrameFromBytes(
        scope, manager, pngBytes, source=source, screen_metadata=screen_metadata
    )


def waitForStepSettle(
    beforeBytes: Optional[Any],
    captureFn: Callable[[], Optional[Any]],
    *,
    maxWaitSeconds: Optional[float] = None,
    pollSeconds: Optional[float] = None,
    sleepFn: Optional[Callable[[float], Any]] = None,
    nowFn: Optional[Callable[[], float]] = None,
    differFn: Optional[Callable[[Optional[Any], Optional[Any]], Optional[bool]]] = None,
    diffOut: Optional[Dict[str, Any]] = None,
) -> Optional[Any]:
    """AS-E3/E5：动作后按画面变化自适应抓后帧（替代固定 sleep(settleSeconds)）。

    - 载荷可为 PNG/JPEG bytes 或内存 PIL Image；默认差分 `framesDifferImages`
      两者通吃（内存图免编解码）；
    - 有动作前帧：先等一个最小渲染窗口（pollSeconds，上限 FAST_SETTLE_POLL_MS）
      再抓帧差分；已变化（True）立即返回；未变化（False）/不可判定（None）
      继续轮询，到 settleSeconds 上限返回末帧；
    - 无动作前帧：沿用存量语义——固定等 maxWaitSeconds 后抓一帧；
    - 抓帧返回 None（失败）即刻如实返回 None（不把缺失当无变化）；
    - AS-E9：传入 `diffOut` 时写入 `diffOut["diff"]`（结算末次对 before 的
      差分结果），供 effect_check 无 targetRegion 时复用，避免同两帧重复差分。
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
    differ = differFn or evidence_frames.framesDifferImages
    if not callable(captureFn):
        return None
    if beforeBytes is None:
        if cap > 0:
            sleep(cap)
        return captureFn()
    if cap <= 0:
        return captureFn()
    deadline = now() + cap
    last: Optional[Any] = None
    while True:
        remaining = deadline - now()
        if remaining <= 0:
            return last if last is not None else captureFn()
        sleep(min(poll, remaining))
        last = captureFn()
        if last is None:
            return None
        diffResult = differ(beforeBytes, last)
        if diffOut is not None:
            diffOut["diff"] = diffResult
        if diffResult is True:
            return last
        if deadline - now() <= poll:
            return last


def waitForFrameStable(
    baselineBytes: Optional[Any],
    captureFn: Callable[[], Optional[Any]],
    *,
    maxWaitSeconds: Optional[float] = None,
    pollSeconds: Optional[float] = None,
    sleepFn: Optional[Callable[[float], Any]] = None,
    nowFn: Optional[Callable[[], float]] = None,
    differFn: Optional[Callable[[Optional[Any], Optional[Any]], Optional[bool]]] = None,
) -> Optional[Any]:
    """AS-E3/E5：批末新鲜帧的稳定性等待（替代固定 sleep + 重抓）。

    以末步后帧为基线：立即抓一帧，与基线比较——无变化（False）说明已稳定，
    直接返回（免 300ms 固定睡）；有变化（True）/不可判定则短轮询相邻帧是否
    稳定，到 settleSeconds 上限返回末帧。无基线保持存量固定等待语义。
    载荷可为 bytes 或内存 PIL Image，默认差分 `framesDifferImages`。
    """
    cap = settleSeconds() if maxWaitSeconds is None else max(0.0, float(maxWaitSeconds))
    poll = (
        FAST_SETTLE_POLL_MS / 1000.0
        if pollSeconds is None
        else max(0.001, float(pollSeconds))
    )
    sleep = sleepFn or time.sleep
    now = nowFn or time.monotonic
    differ = differFn or evidence_frames.framesDifferImages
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
    cache: bool = True,
) -> Optional[StoredFrame]:
    """按需抓一帧；`issue=True` 签发 observation frame_id；`cache=False` 走内存图快路径。

    AS-E5：`cache=False`（快批步骤帧）优先调 `manager.captureScreenImage()` 拿
    内存 RGB 图，不编全屏 PNG、不占 LRU；manager 无原始抓取能力时诚实回退
    `manager.screenshot()` bytes（测试替身/远端兼容），仍不写缓存。
    """
    _requireScope(scope)
    if not cache and not issue:
        frameId = f"cf-{uuid.uuid4().hex[:12]}"
        rawCapture = getattr(manager, "captureScreenImage", None)
        if callable(rawCapture):
            try:
                image = rawCapture()
            except Exception:  # noqa: BLE001 - 抓帧失败按无帧（不伪造）
                image = None
            if image is None:
                return None
            if isinstance(image, Image.Image):
                rgb = image if image.mode == "RGB" else image.convert("RGB")
                return StoredFrame(
                    frameId,
                    pngBytes=None,
                    captured_at=time.time(),
                    screen_metadata=screen_metadata or {},
                    source=source,
                    image=rgb,
                )
            if not isinstance(image, (bytes, bytearray)):
                return None
            return StoredFrame(
                frameId,
                pngBytes=bytes(image),
                captured_at=time.time(),
                screen_metadata=screen_metadata or {},
                source=source,
            )
        try:
            png = manager.screenshot()
        except Exception:  # noqa: BLE001 - 截图失败按无帧（不伪造）
            png = None
        if not png:
            return None
        return StoredFrame(
            frameId,
            pngBytes=bytes(png),
            captured_at=time.time(),
            screen_metadata=screen_metadata or {},
            source=source,
        )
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
