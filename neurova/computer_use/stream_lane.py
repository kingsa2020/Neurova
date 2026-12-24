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

import os
import time
from typing import Any, Callable, Dict, Mapping, Optional, Tuple

from neurova.computer_use import frame_cache, overlay
from neurova.computer_use.scoped_state import SessionScope

__all__ = [
    "STREAM_ENV",
    "VOICE_ENV",
    "STREAM_MAX_FPS",
    "streamEnabled",
    "voiceEnabled",
    "resolveStreamLane",
    "prepareStreamFrame",
    "StreamFrameLane",
]

STREAM_ENV = "NEUROVA_CU_STREAM"
VOICE_ENV = "NEUROVA_CU_VOICE"
STREAM_MAX_FPS = 1.0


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
        try:
            from neurova.core import cancel_token as _ct

            token = _ct.getTurnCancelToken()
            if token is not None and token.cancelled():
                return "cancelled"
        except Exception:  # noqa: BLE001
            pass
        try:
            from neurova.computer_use import desktop_pause

            if desktop_pause.checkPaused(self.scope.tenantId, self.scope.sessionKey):
                return "paused"
        except Exception:  # noqa: BLE001
            pass
        return ""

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
