# -*- coding: utf-8 -*-
"""B5 能力驱动的流式观察 lane（默认不启用；无实时能力自动回退 fast/slow）。

## 能力门（D10）

仅当模型能力事实 `llm.model_facts.ModelCapabilityFacts.realtime` 为真（显式
实时音视频+工具协议标志；`audio`/`video` 理解位不等价）且系统权限可用
（截图/输入真探 available 或调用方注入 permissionGranted=True）且
`NEUROVA_CU_STREAM` 未关时，`resolveStreamLane` 才返回 available；
否则自动返回 fallback="fast_slow"，不启动任何采集、不伪装流式。

## 变更门控帧源（复用既有件，不新造第二份实现）

- `StreamFrameLane` 只接受 `SessionScope(tenantId, sessionKey)`（跨租户隔离）；
- 每次 `emitIfChanged()` 按需抓帧（`frame_cache.captureFrame` 内存 LRU，**不落盘、
  无后台线程、无常驻录屏**），按 `max_fps≤1.0` 节流；
- 差分复用 `frame_cache.frameDiff`（内部 `evidence_frames.framesDiffer`）；首帧
  作为基线，后续仅变化帧（True）下行，未变化（False）/不可比（None）跳过；
- 交付前经唯一预算对象 `turn_context.requestTurnVision(b64, "stream")` 封顶，
  接收后立即 `takeTurnPerceptionImage()` 计数（同一轮预算与 gap/fast_batch 共享）；
- 裁剪/降采样由 `prepareStreamFrame` 完成；返回给调用方的是**元数据**（无 base64），
  像素只经 `onFrame(payload, info)` 回调给实时提供方，不进历史/结果体/日志；
- 停止：`stop()` 或取消令牌（Stop/Esc）/`desktop_pause` 暂停位生效即停，
  停后不再抓帧。
"""
from __future__ import annotations

import io
import os
import threading
import time
from collections import deque
from typing import Any, Callable, Dict, Mapping, Optional, Tuple

from neurova.computer_use import frame_cache, overlay
from neurova.computer_use.scoped_state import SessionScope

__all__ = [
    "STREAM_ENV",
    "VOICE_ENV",
    "STREAM_MAX_FPS",
    "STREAM_PRODUCER_MAX_FPS",
    "streamEnabled",
    "voiceEnabled",
    "resolveStreamLane",
    "prepareStreamFrame",
    "StreamFrameLane",
    "StreamFrameProducer",
]

STREAM_ENV = "NEUROVA_CU_STREAM"
VOICE_ENV = "NEUROVA_CU_VOICE"
STREAM_MAX_FPS = 1.0
STREAM_PRODUCER_MAX_FPS = 30.0


def _envMap(env: Optional[Mapping[str, str]]) -> Mapping[str, str]:
    return os.environ if env is None else env


def streamEnabled(env: Optional[Mapping[str, str]] = None) -> bool:
    raw = str(_envMap(env).get(STREAM_ENV, "") or "").strip().lower()
    return raw not in ("0", "false", "no", "off")


def voiceEnabled(env: Optional[Mapping[str, str]] = None) -> bool:
    raw = str(_envMap(env).get(VOICE_ENV, "") or "").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _systemPermissionAvailable(manager: Any = None) -> Tuple[bool, str]:
    """系统权限真探（复用 capability_state：截图 + 输入 available）。"""
    try:
        from neurova.computer_use import capability_state

        shot = capability_state.reading("screenshot", manager=manager)
        inp = capability_state.reading("input", manager=manager)
        if shot.usable() and inp.usable():
            return True, ""
        reasons = []
        for reading in (shot, inp):
            if not reading.usable():
                reasons.append(reading.refusal())
        return False, "；".join(reasons) or "系统权限不可用"
    except Exception as exc:  # noqa: BLE001 - 探测故障按权限不可用（保守不启用）
        return False, f"系统权限探测失败: {type(exc).__name__}: {exc}"


def resolveStreamLane(
    *,
    agent: Any = None,
    modelRef: Any = None,
    facts: Any = None,
    permissionGranted: Any = None,
    env: Optional[Mapping[str, str]] = None,
    manager: Any = None,
) -> Dict[str, Any]:
    """能力门判定：显式 realtime 协议 + 系统权限 + 开关；否则自动回退 fast/slow。"""
    envMap = _envMap(env)
    result: Dict[str, Any] = {
        "available": False,
        "mode": "fallback",
        "reason": "",
        "fallback": "fast_slow",
        "model": "",
        "realtime": False,
        "stream_enabled": streamEnabled(envMap),
        "voice_available": voiceEnabled(envMap),
        "max_fps": STREAM_MAX_FPS,
        "max_frame_edge": 1280,
    }
    if facts is None:
        try:
            from neurova.llm import model_facts

            ref = modelRef if modelRef is not None else model_facts.resolveActiveModel(agent)
            if ref is not None:
                result["model"] = str(getattr(ref, "model", "") or "")
                facts = model_facts.modelCapabilityFacts(ref)
        except Exception:  # noqa: BLE001 - 事实不可读按无能力（保守回退）
            facts = None
    else:
        result["model"] = str(getattr(facts, "model", "") or "")
    realtime = bool(getattr(facts, "realtime", False)) if facts is not None else False
    result["realtime"] = realtime
    if not streamEnabled(envMap):
        result["reason"] = "stream_disabled"
        return result
    if not realtime:
        result["reason"] = "no_realtime_capability"
        return result
    if callable(permissionGranted):
        try:
            allowed = bool(permissionGranted())
        except Exception as exc:  # noqa: BLE001
            result["reason"] = f"permission_probe_error: {type(exc).__name__}"
            return result
        reason = ""
    elif permissionGranted is not None:
        allowed = bool(permissionGranted)
        reason = ""
    else:
        allowed, reason = _systemPermissionAvailable(manager=manager)
    if not allowed:
        result["reason"] = "permission_denied" if not reason else "system_permission_missing"
        result["detail"] = reason
        return result
    result.update(
        available=True,
        mode="realtime_stream",
        reason="realtime_protocol_ready",
        fallback="",
    )
    return result


def prepareStreamFrame(
    pngBytes: Optional[bytes],
    *,
    region: Any = None,
    max_edge: Optional[int] = None,
) -> Optional[bytes]:
    """流式帧预处理：按需区域裁剪 + 长边降采样（纯内存，不落盘）。"""
    if not pngBytes:
        return None
    data = pngBytes
    if region is not None:
        data = frame_cache.cropPngBytes(data, region)
        if data is None:
            return None
    if max_edge is not None:
        try:
            edge = int(max_edge)
        except (TypeError, ValueError):
            edge = 0
        if edge > 0:
            import io

            from PIL import Image

            try:
                img = Image.open(io.BytesIO(data)).convert("RGB")
            except Exception:  # noqa: BLE001 - 坏帧按不可用
                return None
            if max(img.size) > edge:
                img.thumbnail((edge, edge))
                buf = io.BytesIO()
                img.save(buf, format="PNG")
                data = buf.getvalue()
    return data


def _imageSize(pngBytes: bytes) -> Tuple[int, int]:
    try:
        import io

        from PIL import Image

        with Image.open(io.BytesIO(pngBytes)) as img:
            return int(img.size[0]), int(img.size[1])
    except Exception:  # noqa: BLE001
        return 0, 0


def _sessionStopReason(scope: SessionScope) -> str:
    """共享停止判据：取消令牌（Stop/Esc）与暂停位/物理接管。"""
    try:
        from neurova.core import cancel_token as _ct

        token = _ct.getTurnCancelToken()
        if token is not None and token.cancelled():
            return "cancelled"
    except Exception:  # noqa: BLE001
        pass
    try:
        from neurova.computer_use import desktop_pause

        if desktop_pause.checkPaused(scope.tenantId, scope.sessionKey):
            return "paused"
    except Exception:  # noqa: BLE001
        pass
    return ""


class StreamFrameLane:
    """变更门控的按需帧源（无后台线程；调用方驱动 `emitIfChanged()`）。"""

    def __init__(
        self,
        scope: SessionScope,
        manager: Any,
        *,
        max_fps: float = STREAM_MAX_FPS,
        region: Any = None,
        max_edge: Optional[int] = 1280,
        onFrame: Optional[Callable[[Dict[str, Any], Dict[str, Any]], Any]] = None,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        if not isinstance(scope, SessionScope):
            raise TypeError("StreamFrameLane 只接受 SessionScope(tenantId, sessionKey)")
        try:
            fps = float(max_fps or STREAM_MAX_FPS)
        except (TypeError, ValueError):
            fps = STREAM_MAX_FPS
        if fps <= 0:
            fps = STREAM_MAX_FPS
        self.scope = scope
        self.manager = manager
        self.max_fps = min(fps, STREAM_MAX_FPS)
        self.min_interval = 1.0 / self.max_fps
        self.region = region
        self.max_edge = max_edge
        self._onFrame = onFrame
        self._clock = clock or time.monotonic
        self._lastAttemptAt: Optional[float] = None
        self._lastFrameId: Optional[str] = None
        self._stoppedReason = ""
        self.stats: Dict[str, Any] = {
            "captured": 0, "sent": 0, "skipped": 0, "by_reason": {},
        }

    def stop(self, reason: str = "stopped") -> None:
        if not self._stoppedReason:
            self._stoppedReason = str(reason or "stopped")

    def stopped(self) -> bool:
        return bool(self._stoppedReason)

    def _stopReason(self) -> str:
        if self._stoppedReason:
            return self._stoppedReason
        return _sessionStopReason(self.scope)

    def _skip(self, reason: str, frameId: str = "", **extra: Any) -> Dict[str, Any]:
        self.stats["skipped"] += 1
        counts = self.stats.setdefault("by_reason", {})
        counts[reason] = int(counts.get(reason, 0)) + 1
        out = {"sent": False, "reason": reason, "frame_id": frameId,
               "bytes": 0, "width": 0, "height": 0}
        out.update(extra)
        return out

    def emitIfChanged(self) -> Dict[str, Any]:
        """按需抓一帧：节流 ≤1fps → 首帧或变化帧 → 预算封顶 → 回调下行（元数据返回）。"""
        stop = self._stopReason()
        if stop:
            return self._skip(stop)
        now = self._clock()
        if self._lastAttemptAt is not None and (now - self._lastAttemptAt) < self.min_interval:
            return self._skip("throttled")
        frame = frame_cache.captureFrame(
            self.scope, self.manager, source="stream", issue=False
        )
        self._lastAttemptAt = now
        if frame is None:
            return self._skip("capture_failed")
        self.stats["captured"] += 1
        if self._lastFrameId is not None:
            diff = frame_cache.frameDiff(
                self.scope, self._lastFrameId, frame.frame_id, region=self.region
            )
            if diff is False:
                return self._skip("unchanged", frame.frame_id)
            if diff is None:
                return self._skip("unverifiable", frame.frame_id)
        prepared = prepareStreamFrame(
            frame.pngBytes, region=self.region, max_edge=self.max_edge
        )
        if not prepared:
            return self._skip("prepare_failed", frame.frame_id)
        import base64

        b64 = base64.b64encode(prepared).decode("ascii")
        from neurova.core import turn_context as _tc

        if not _tc.requestTurnVision(
            b64, "stream", toolName="stream_lane", mime="image/png",
            frameId=frame.frame_id,
        ):
            return self._skip("budget_exhausted", frame.frame_id)
        payload = _tc.takeTurnPerceptionImage()
        if payload is None:
            return self._skip("budget_exhausted", frame.frame_id)
        width, height = _imageSize(prepared)
        info: Dict[str, Any] = {
            "sent": True,
            "reason": "changed",
            "frame_id": frame.frame_id,
            "bytes": len(prepared),
            "width": width,
            "height": height,
            "mime": "image/png",
        }
        if callable(self._onFrame):
            try:
                self._onFrame(payload, info)
            except Exception as exc:  # noqa: BLE001 - 消费方失败不抛出流循环
                self.stats["callback_failed"] = type(exc).__name__
        self._lastFrameId = frame.frame_id
        self.stats["sent"] += 1
        return info


def producerFrameWait(interval: float, captureSeconds: float) -> float:
    """连续帧节拍：按目标周期扣掉本帧抓取耗时，避免「抓取 + 整周期 sleep」掉帧。"""
    return max(0.0, float(interval) - max(0.0, float(captureSeconds)))


class StreamFrameProducer:
    """Windows 连续帧生产者（内存环形缓冲；动作执行期间持续采帧）。

    - 复用 `frame_cache.captureFrame(cache=False)` 内存图快路径（不编全屏 PNG）；
    - 帧带单调时间戳/序号/显示器/尺寸/字节数，编码为 JPEG（降采样到 `max_edge`）；
    - 环形缓冲仅保存最近 N 帧（内存，**不落盘**），慢消费时丢最旧帧并计数；
    - 后台守护线程按 `fps` 节拍采帧；`stop()`/取消令牌/暂停位/物理接管即停；
    - 状态快照只暴露元数据，不含像素/base64。
    """

    def __init__(
        self,
        scope: SessionScope,
        manager: Any = None,
        *,
        fps: float = 10.0,
        max_edge: Optional[int] = 960,
        quality: int = 70,
        jpeg_quality: Optional[int] = None,
        ringCapacity: int = 8,
        onFrame: Optional[Callable[[Any], Any]] = None,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        if not isinstance(scope, SessionScope):
            raise TypeError("StreamFrameProducer 只接受 SessionScope(tenantId, sessionKey)")
        try:
            rate = float(fps or 10.0)
        except (TypeError, ValueError):
            rate = 10.0
        self.fps = max(1.0, min(rate, STREAM_PRODUCER_MAX_FPS))
        self.scope = scope
        self.manager = manager
        self.max_edge = max_edge
        chosenQuality = quality if jpeg_quality is None else jpeg_quality
        self.quality = max(10, min(int(chosenQuality or 70), 95))
        self.ringCapacity = max(1, int(ringCapacity or 8))
        self._onFrame = onFrame
        self._clock = clock or time.monotonic
        self._lock = threading.RLock()
        self._stopEvent = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._stopReason = ""
        self._seq = 0
        self._ring: deque = deque(maxlen=self.ringCapacity)
        self._frameTimes: deque = deque(maxlen=64)
        self._lastFrameTs: Optional[float] = None
        self._maxGapMs = 0.0
        self._captureMsTotal = 0.0
        self.stats: Dict[str, Any] = {
            "frames_captured": 0,
            "frames_delivered": 0,
            "frames_dropped": 0,
            "capture_failed": 0,
            "callback_failed": 0,
            "bytes_captured": 0,
        }

    def _manager(self) -> Any:
        if self.manager is None:
            from neurova.computer_use import get_computer_use_manager

            self.manager = get_computer_use_manager()
        return self.manager

    def _encode(self, image: Any) -> Optional[Tuple[bytes, int, int]]:
        from PIL import Image

        try:
            if not isinstance(image, Image.Image):
                if isinstance(image, (bytes, bytearray)):
                    image = Image.open(io.BytesIO(bytes(image)))
                else:
                    return None
            rgb = image.convert("RGB") if image.mode != "RGB" else image
            edge = self.max_edge
            if edge:
                try:
                    limit = int(edge)
                except (TypeError, ValueError):
                    limit = 0
                if limit > 0 and max(rgb.size) > limit:
                    ratio = limit / max(rgb.size)
                    rgb = rgb.resize(
                        (max(1, int(rgb.size[0] * ratio)), max(1, int(rgb.size[1] * ratio)))
                    )
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=self.quality)
            return buf.getvalue(), int(rgb.size[0]), int(rgb.size[1])
        except Exception:  # noqa: BLE001 - 单帧编码失败按失败计数
            return None

    def _captureOne(self) -> bool:
        started = time.perf_counter()
        try:
            stored = frame_cache.captureFrame(
                self.scope, self._manager(), source="stream", cache=False, issue=False
            )
        except Exception:  # noqa: BLE001 - 抓帧失败按失败计数（不伪造）
            stored = None
        if stored is None:
            with self._lock:
                self.stats["capture_failed"] += 1
            return False
        payloadSource = frame_cache.framePayload(stored)
        encoded = self._encode(payloadSource)
        captureMs = (time.perf_counter() - started) * 1000.0
        if encoded is None:
            with self._lock:
                self.stats["capture_failed"] += 1
            return False
        payload, width, height = encoded
        from neurova.computer_use.realtime_session import VideoFrame

        with self._lock:
            self._seq += 1
            seq = self._seq
            ts = float(self._clock())
            if self._lastFrameTs is not None:
                gapMs = max(0.0, (ts - self._lastFrameTs) * 1000.0)
                self._maxGapMs = max(self._maxGapMs, gapMs)
            self._lastFrameTs = ts
            self._frameTimes.append(ts)
            frame = VideoFrame(
                seq=seq,
                ts=ts,
                width=width,
                height=height,
                mime="image/jpeg",
                payload=payload,
                region=None,
                monitor="0",
                frameId=stored.frame_id,
                source="stream",
            )
            if len(self._ring) == self._ring.maxlen:
                self.stats["frames_dropped"] += 1
            self._ring.append(frame)
            self.stats["frames_captured"] += 1
            self.stats["bytes_captured"] += len(payload)
            self._captureMsTotal += captureMs
        if callable(self._onFrame):
            try:
                self._onFrame(frame)
            except Exception:  # noqa: BLE001 - 消费方失败不中断采集
                with self._lock:
                    self.stats["callback_failed"] += 1
                return False
        with self._lock:
            self.stats["frames_delivered"] += 1
        return True

    def _run(self) -> None:
        interval = 1.0 / self.fps
        while not self._stopEvent.is_set():
            if self._stopReason:
                break
            stop = _sessionStopReason(self.scope)
            if stop:
                with self._lock:
                    self._stopReason = "paused" if stop == "paused" else stop
                break
            captureStarted = time.monotonic()
            self._captureOne()
            captureSeconds = time.monotonic() - captureStarted
            waitSeconds = producerFrameWait(interval, captureSeconds)
            if waitSeconds > 0 and self._stopEvent.wait(waitSeconds):
                break
        with self._lock:
            self._running = False

    def start(self) -> Dict[str, Any]:
        with self._lock:
            if self._running:
                return {"started": False, "reason": "already_running"}
            self._stopEvent.clear()
            self._stopReason = ""
            self._running = True
            self._thread = threading.Thread(
                target=self._run, name="neurova-stream-frame-producer", daemon=True
            )
            self._thread.start()
            return {"started": True, "fps": self.fps}

    def stop(self, reason: str = "stopped") -> Dict[str, Any]:
        with self._lock:
            if not self._stopReason:
                self._stopReason = str(reason or "stopped")
            self._stopEvent.set()
            thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        with self._lock:
            self._running = False
            self._thread = None
        return {"stopped": True, "reason": self._stopReason}

    def latest(self) -> Any:
        with self._lock:
            return self._ring[-1] if self._ring else None

    def statsSnapshot(self) -> Dict[str, Any]:
        with self._lock:
            times = list(self._frameTimes)
            observedFps = 0.0
            if len(times) >= 2 and times[-1] > times[0]:
                observedFps = (len(times) - 1) / (times[-1] - times[0])
            last = self._ring[-1] if self._ring else None
            lastMeta = None
            if last is not None:
                lastMeta = {
                    "seq": last.seq,
                    "ts": round(float(last.ts), 4),
                    "width": last.width,
                    "height": last.height,
                    "mime": last.mime,
                    "bytes": len(last.payload),
                    "frame_id": getattr(last, "frameId", ""),
                    "monitor": last.monitor,
                }
            captured = int(self.stats["frames_captured"])
            return {
                "running": bool(self._running),
                "stop_reason": self._stopReason,
                "fps_target": self.fps,
                "fps_observed": round(observedFps, 2),
                "ring_capacity": self.ringCapacity,
                "ring_size": len(self._ring),
                "max_gap_ms": round(self._maxGapMs, 2),
                "avg_capture_ms": round(
                    (self._captureMsTotal / captured) if captured else 0.0, 2
                ),
                "codec": "image/jpeg",
                "frames_captured": captured,
                "frames_delivered": int(self.stats["frames_delivered"]),
                "frames_dropped": int(self.stats["frames_dropped"]),
                "capture_failed": int(self.stats["capture_failed"]),
                "callback_failed": int(self.stats["callback_failed"]),
                "bytes_captured": int(self.stats["bytes_captured"]),
                "last_frame": lastMeta,
            }
