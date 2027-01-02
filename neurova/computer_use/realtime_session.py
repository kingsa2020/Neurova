# -*- coding: utf-8 -*-
"""RealtimeSession 契约（R0）——全双工实时回路的单一事实源。

## 契约（`neurova.cu.realtime.v1`）

- 输入：`VideoFrame`（带时间戳/尺寸/显示器/区域/JPEG 载荷）、`AudioChunk`
  （PCM16/Opus/采样率/序号/时间戳）、文本/steer、pause/resume/stop/interrupt；
- 输出：`action`（复用既有工具/动作契约与 `action_result`）、`overlay`
  （持续文本/标记/清除，见 `overlay.OverlayBoard`）、`speech`（出口安全裁决后）、
  `safety_verdict`、`status`；
- 能力门：复用 `stream_lane.resolveStreamLane`（`model_facts.realtime` + 权限 +
  `NEUROVA_CU_STREAM`）；不可用回退 fast/slow，不伪流式；
- 媒体默认不落盘：帧/音频只在内存环形缓冲与 provider 回调中存在，停止即清空，
  `mediaPolicy()` 默认报 memory_only；仅显式开启 `NEUROVA_CU_REALTIME_RECORD=on`
  时走本地录制目录（`realtime_recording.RealtimeMediaRecorder`，保留期/上限/审计见该模块）；
- 假 duplex `LocalDuplexProvider` 用于无付费模型验证流控/背压/中断/安全门；
- SLO 内存埋点：`frame_to_model_ms` / `first_action_ms` / `action_to_feedback_ms` /
  `barge_in_stop_ms` / `safety_block_ms` / fps / bytes / dropped；
- 动作派发前同步过 `RealtimeSafetyStack`（AS-1..7 单源 + 快模风险评审暂停），
  阻断时不触达 dispatcher；响应出口过 `evaluatePreResponse`。
"""
from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import inspect
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from neurova.computer_use import stream_lane as _stream_lane
from neurova.computer_use import voice_lane as _voice_lane
from neurova.computer_use.overlay import OverlayBoard, buildOverlayStatePayload, overlayEventSummary
from neurova.computer_use.realtime_privacy import (
    RETENTION_POLICY,
    ocrScreenTextSummary,
    screenTextOcrEnabled,
    summarizeActionParams,
    summarizeScreenText,
    summarizeText,
    summarizeTranscript,
)
from neurova.computer_use.realtime_recording import (
    RECORD_ENV,
    RealtimeMediaRecorder,
    recordingConfig,
)
from neurova.computer_use.realtime_safety import RealtimeSafetyStack
from neurova.computer_use.scoped_state import SessionScope
from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = [
    "REALTIME_CONTRACT",
    "RECORD_ENV",
    "SessionState",
    "VideoFrame",
    "AudioChunk",
    "RealtimeSloTracker",
    "mediaPolicy",
    "negotiateRealtimeCapability",
    "RealtimeProvider",
    "LocalDuplexProvider",
    "RealtimeSession",
]

REALTIME_CONTRACT = "neurova.cu.realtime.v1"

# 测试可替换（能力协商单源入口）
_resolveStreamLane = _stream_lane.resolveStreamLane


class SessionState(str, Enum):
    IDLE = "idle"
    CONNECTING = "connecting"
    ACTIVE = "active"
    PAUSED = "paused"
    STOPPED = "stopped"
    FAILED = "failed"


def _now() -> float:
    return time.monotonic()


@dataclass(frozen=True)
class VideoFrame:
    seq: int
    ts: float
    width: int
    height: int
    mime: str
    payload: bytes
    region: Any = None
    monitor: str = "0"
    frameId: str = ""
    source: str = "stream"
    captured_at: float = 0.0

    def metadata(self) -> Dict[str, Any]:
        return {
            "seq": int(self.seq),
            "ts": float(self.ts),
            "width": int(self.width),
            "height": int(self.height),
            "mime": str(self.mime),
            "bytes": len(self.payload or b""),
            "region": self.region,
            "monitor": str(self.monitor),
            "frame_id": str(self.frameId),
            "source": str(self.source),
        }


@dataclass(frozen=True)
class AudioChunk:
    seq: int
    ts: float
    sampleRate: int
    channels: int
    format: str
    payload: bytes

    def __post_init__(self) -> None:
        if int(self.sampleRate or 0) <= 0:
            raise ValueError("sampleRate 必须为正整数")
        if int(self.channels or 0) <= 0:
            raise ValueError("channels 必须为正整数")
        if str(self.format or "").strip().lower() not in ("pcm16", "pcm_f32", "opus"):
            raise ValueError(f"不支持的音频格式: {self.format!r}")

    @property
    def duration_ms(self) -> float:
        fmt = str(self.format or "").strip().lower()
        if fmt == "opus":
            return 0.0
        bytesPerSample = 2 if fmt == "pcm16" else 4
        frameBytes = int(self.sampleRate) * int(self.channels) * bytesPerSample
        if frameBytes <= 0:
            return 0.0
        return (len(self.payload or b"") / frameBytes) * 1000.0

    def metadata(self) -> Dict[str, Any]:
        return {
            "seq": int(self.seq),
            "ts": float(self.ts),
            "sample_rate": int(self.sampleRate),
            "channels": int(self.channels),
            "format": str(self.format),
            "bytes": len(self.payload or b""),
            "duration_ms": round(self.duration_ms, 3),
        }


def mediaPolicy(
    *,
    ringFrames: int = 8,
    ringAudio: int = 16,
    env: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    """媒体保留策略（默认不落盘；仅显式开启本地录制才落盘）。"""
    cfg = recordingConfig(env)
    enabled = bool(cfg.get("enabled"))
    return {
        "mode": "local_recording" if enabled else "memory_only",
        "persist_frames": enabled,
        "persist_audio": enabled,
        "retain_on_stop": enabled,
        "recording_requested": bool(cfg.get("requested")),
        "recording_supported": True,
        "recording": cfg,
        "ring_frames": max(1, int(ringFrames or 8)),
        "ring_audio": max(1, int(ringAudio or 16)),
    }


def negotiateRealtimeCapability(
    *,
    agent: Any = None,
    modelRef: Any = None,
    facts: Any = None,
    permissionGranted: Any = None,
    env: Optional[Mapping[str, str]] = None,
    manager: Any = None,
) -> Dict[str, Any]:
    """能力协商：复用 stream_lane 能力门，附契约/媒体策略/音视频参数。"""
    lane = _resolveStreamLane(
        agent=agent, modelRef=modelRef, facts=facts,
        permissionGranted=permissionGranted, env=env, manager=manager,
    )
    policy = mediaPolicy(env=env)
    out = dict(lane)
    out["contract"] = REALTIME_CONTRACT
    out["media_policy"] = policy
    out["video"] = {
        "mime": "image/jpeg",
        "max_fps": float(lane.get("max_fps") or _stream_lane.STREAM_MAX_FPS),
        "max_edge": int(lane.get("max_frame_edge") or 960),
        "memory_only": not policy["persist_frames"],
    }
    out["audio"] = {
        "format": "pcm16",
        "sampleRate": 16000,
        "channels": 1,
        "available": bool(lane.get("voice_available")),
        "memory_only": not policy["persist_audio"],
    }
    if not out.get("available"):
        out.setdefault("fallback", "fast_slow")
    return out


class RealtimeSloTracker:
    """SLO 内存埋点（无量纲秒→毫秒；输出 p50/p95；不落盘）。"""

    METRICS = (
        "frame_to_model_ms",
        "first_action_ms",
        "action_to_feedback_ms",
        "barge_in_stop_ms",
        "safety_block_ms",
    )

    def __init__(self, max_samples: int = 512) -> None:
        self._lock = threading.RLock()
        self._maxSamples = max(16, int(max_samples or 512))
        self._samples: Dict[str, deque] = {
            name: deque(maxlen=self._maxSamples) for name in self.METRICS
        }
        self._startedAt: Optional[float] = None
        self._firstFrameAt: Optional[float] = None
        self._lastFrameAt: Optional[float] = None
        self._framesSent = 0
        self._framesDropped = 0
        self._audioChunksSent = 0
        self._bytesSent = 0
        self._actionsDispatched = 0
        self._actionsBlocked = 0
        self._actionsCompleted = 0
        self._actionsInterrupted = 0

    def start(self) -> None:
        with self._lock:
            self._startedAt = time.perf_counter()

    def record(self, name: str, value: Any) -> None:
        try:
            sample = max(0.0, float(value))
        except (TypeError, ValueError):
            return
        with self._lock:
            bucket = self._samples.setdefault(name, deque(maxlen=self._maxSamples))
            bucket.append(sample)

    def recordFrameSent(self, size: int) -> None:
        now = time.perf_counter()
        with self._lock:
            self._framesSent += 1
            self._bytesSent += max(0, int(size or 0))
            self._firstFrameAt = self._firstFrameAt or now
            self._lastFrameAt = now

    def recordFrameDropped(self, count: int = 1) -> None:
        with self._lock:
            self._framesDropped += max(0, int(count or 0))

    def recordAudioSent(self) -> None:
        with self._lock:
            self._audioChunksSent += 1

    def recordActionDispatched(self) -> None:
        with self._lock:
            self._actionsDispatched += 1

    def recordActionBlocked(self) -> None:
        with self._lock:
            self._actionsBlocked += 1

    def recordActionCompleted(self) -> None:
        with self._lock:
            self._actionsCompleted += 1

    def recordActionInterrupted(self) -> None:
        with self._lock:
            self._actionsInterrupted += 1

    @staticmethod
    def _percentile(sortedValues: List[float], pct: float) -> float:
        if not sortedValues:
            return 0.0
        index = int(round((pct / 100.0) * (len(sortedValues) - 1)))
        index = max(0, min(len(sortedValues) - 1, index))
        return sortedValues[index]

    def summary(self) -> Dict[str, Any]:
        with self._lock:
            out: Dict[str, Any] = {}
            for name in self.METRICS:
                values = sorted(self._samples.get(name, ()))
                out[name] = {
                    "count": len(values),
                    "p50": round(self._percentile(values, 50), 3) if values else 0.0,
                    "p95": round(self._percentile(values, 95), 3) if values else 0.0,
                    "max": round(values[-1], 3) if values else 0.0,
                    "latest": round(self._samples[name][-1], 3)
                    if self._samples.get(name) else 0.0,
                }
            elapsed = 0.0
            if self._firstFrameAt is not None and self._lastFrameAt is not None:
                elapsed = max(0.0, self._lastFrameAt - self._firstFrameAt)
                if self._startedAt is not None:
                    elapsed = max(elapsed, self._lastFrameAt - self._startedAt)
            fps = (self._framesSent / elapsed) if elapsed > 0 else 0.0
            bitrate = (self._bytesSent * 8.0 / elapsed) if elapsed > 0 else 0.0
            out["fps"] = {
                "frames_sent": self._framesSent,
                "frames_dropped": self._framesDropped,
                "observed_fps": round(fps, 2),
                "drop_rate": round(
                    self._framesDropped / max(1, self._framesSent + self._framesDropped), 4
                ),
            }
            out["bytes_sent"] = self._bytesSent
            out["bitrate_bps"] = round(bitrate, 1)
            out["audio_chunks_sent"] = self._audioChunksSent
            out["actions"] = {
                "dispatched": self._actionsDispatched,
                "blocked": self._actionsBlocked,
                "completed": self._actionsCompleted,
                "interrupted": self._actionsInterrupted,
            }
            return out


class RealtimeProvider:
    """实时 provider 适配器基类（full-duplex 接口）。"""

    name = "provider"

    def bind(self, session: "RealtimeSession") -> None:
        self.session = session

    def connect(self, config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return {"connected": True, "provider": self.name}

    def close(self) -> None:
        return None

    def sendVideo(self, frame: VideoFrame) -> bool:
        return False

    def sendAudio(self, chunk: AudioChunk) -> bool:
        return False

    def sendText(self, text: str) -> bool:
        return False

    def sendControl(self, kind: str, payload: Optional[Dict[str, Any]] = None) -> None:
        return None

    async def pump(self) -> Dict[str, Any]:
        return {"actions": [], "overlay": None, "speech": []}

    def liveness(self) -> Dict[str, Any]:
        """provider 存活度：断线/对端关闭须如实报否，由会话状态机终止会话。"""
        return {"alive": True, "reason": ""}


class LocalDuplexProvider(RealtimeProvider):
    """本地假 duplex provider：无网络/无付费模型验证流控、背压、中断与安全门。"""

    name = "local-duplex"

    def __init__(
        self,
        *,
        name: str = "local-duplex",
        ringCapacity: int = 8,
        latencyMs: float = 0.0,
        transcriber: Optional[Callable[[bytes], Any]] = None,
    ) -> None:
        self.name = str(name or "local-duplex")
        self.ringCapacity = max(1, int(ringCapacity or 8))
        self.latencyMs = max(0.0, float(latencyMs or 0.0))
        self.transcriber = transcriber
        self.network = {
            "allowed": True,
            "local_only": True,
            "source": "in_process",
            "egress": "in_process",
            "host": "",
            "allowed_hosts": [],
            "reason": "",
        }
        self.session: Optional["RealtimeSession"] = None
        self.connected = False
        self._lock = threading.RLock()
        self._outbox: List[Dict[str, Any]] = []
        self._frames: deque = deque(maxlen=self.ringCapacity)
        self._audio: deque = deque(maxlen=self.ringCapacity)
        self.received: Dict[str, Any] = {
            "frames": 0,
            "audio_chunks": 0,
            "texts": [],
            "controls": [],
            "bytes_video": 0,
            "bytes_audio": 0,
            "transcripts": [],
        }

    def bind(self, session: "RealtimeSession") -> None:
        self.session = session

    def connect(self, config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        self.connected = True
        self.received["controls"].append({"kind": "connect", "config": dict(config or {})})
        return {"connected": True, "provider": self.name}

    def close(self) -> None:
        if self.connected:
            self.received["controls"].append({"kind": "close"})
        self.connected = False

    def sendVideo(self, frame: VideoFrame) -> bool:
        with self._lock:
            self._frames.append(frame)
            self.received["frames"] += 1
            self.received["bytes_video"] += len(frame.payload or b"")
        if self.session is not None:
            self.session.noteFrameDelivered(frame.seq)
        return True

    def sendAudio(self, chunk: AudioChunk) -> bool:
        with self._lock:
            self._audio.append(chunk)
            self.received["audio_chunks"] += 1
            self.received["bytes_audio"] += len(chunk.payload or b"")
        return True

    def sendText(self, text: str) -> bool:
        with self._lock:
            self.received["texts"].append(str(text))
        return True

    def sendControl(self, kind: str, payload: Optional[Dict[str, Any]] = None) -> None:
        with self._lock:
            self.received["controls"].append({"kind": str(kind), "payload": dict(payload or {})})

    # 假 duplex 脚本 API（测试/本地验证驱动）
    def expectTranscript(self, text: str) -> None:
        with self._lock:
            self.received.setdefault("expected_transcripts", []).append(str(text))

    def queueAction(self, tool: str, params: Optional[Dict[str, Any]] = None) -> None:
        with self._lock:
            self._outbox.append({"kind": "action", "tool": str(tool), "params": dict(params or {})})

    def queueOverlay(self, command: Dict[str, Any]) -> None:
        with self._lock:
            self._outbox.append({"kind": "overlay", "command": dict(command or {})})

    def queueSpeech(self, text: str, audio: Optional[bytes] = None) -> None:
        with self._lock:
            self._outbox.append({"kind": "speech", "text": str(text), "audio": audio})

    async def pump(self) -> Dict[str, Any]:
        session = self.session
        results: Dict[str, Any] = {"actions": [], "overlay": None, "speech": []}
        if session is None:
            return results
        with self._lock:
            queued = list(self._outbox)
            self._outbox.clear()
        for item in queued:
            kind = item.get("kind")
            if kind == "action":
                outcome = await session.dispatchAction(item.get("tool"), item.get("params"))
                results["actions"].append({
                    "tool": item.get("tool"),
                    "dispatched": bool(outcome.get("dispatched")),
                    "result": outcome,
                })
            elif kind == "overlay":
                results["overlay"] = session.applyOverlay(item.get("command"))
            elif kind == "speech":
                results["speech"].append(
                    await session.emitSpeechAsync(
                        item.get("text"), audio=item.get("audio")
                    )
                )
        return results


def _stripEventData(value: Any, depth: int = 0) -> Any:
    """事件载荷净化：去掉字节/base64/图片块，限深截断（默认不落盘口径）。"""
    if depth > 4:
        return "…"
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<{len(bytes(value))} bytes>"
    if isinstance(value, dict):
        out: Dict[str, Any] = {}
        for key, item in value.items():
            lowered = str(key).lower()
            if lowered in ("base64", "screenshot", "image", "payload"):
                out[str(key)] = f"<{len(bytes(item))} bytes>" if isinstance(item, (bytes, bytearray)) else "<omitted>"
                continue
            out[str(key)] = _stripEventData(item, depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [_stripEventData(item, depth + 1) for item in list(value)[:64]]
    if isinstance(value, str):
        return value if len(value) <= 2000 else value[:2000] + "…"
    return value


class RealtimeSession:
    """全双工实时会话控制器（唯一 owner：状态机 + 输入/输出 + 安全门 + SLO）。"""

    def __init__(
        self,
        scope: SessionScope,
        *,
        provider: Optional[RealtimeProvider] = None,
        actionDispatcher: Optional[Callable[..., Any]] = None,
        safetyStack: Optional[RealtimeSafetyStack] = None,
        media: Optional[Dict[str, Any]] = None,
        clock: Optional[Callable[[], float]] = None,
        startClock: Optional[Callable[[], float]] = None,
        owner: str = "",
    ) -> None:
        if not isinstance(scope, SessionScope):
            raise TypeError("RealtimeSession 只接受 SessionScope(tenantId, sessionKey)")
        self.scope = scope
        self._owner = str(owner or "")
        self.provider = provider or LocalDuplexProvider()
        self._actionDispatcher = actionDispatcher
        self._clock = clock or _now
        self._startClock = startClock or self._clock
        self._media = dict(media or mediaPolicy())
        recCfg = self._media.get("recording")
        if not isinstance(recCfg, dict):
            recCfg = recordingConfig()
        self._recorder = RealtimeMediaRecorder(
            scope, config=recCfg, onEvent=self._onRecordingEvent,
        )
        self._ringFrames = deque(maxlen=max(1, int(self._media.get("ring_frames", 8))))
        self._ringAudio = deque(maxlen=max(1, int(self._media.get("ring_audio", 16))))
        self._transcriptRing: deque = deque(maxlen=16)
        self._screenTextSummary: Dict[str, Any] = {}
        self._lastOcrSummary: Dict[str, Any] = {}
        self._ocrCache: Dict[str, Any] = {}
        self._flaggedVerdicts = 0
        self._lock = threading.RLock()
        self._state = SessionState.IDLE
        self._stopReason = ""
        self._pauseCause = ""
        self._startedAt: Optional[float] = None
        self._eventSink: List[Callable[[Dict[str, Any]], Any]] = []
        self._events: deque = deque(maxlen=256)
        self._audioOut: Optional[Callable[[Dict[str, Any]], Any]] = None
        self._slo = RealtimeSloTracker()
        self.safety = safetyStack or RealtimeSafetyStack()
        self._overlay = OverlayBoard(clock=self._clock)
        self._framesReceived = 0
        self._framesForwarded = 0
        self._framesDropped = 0
        self._audioReceived = 0
        self._audioForwarded = 0
        self._audioDropped = 0
        self._textsReceived = 0
        self._frameSeq = 0
        self._audioSeq = 0
        self._framePushAt: Dict[int, float] = {}
        self._actionStartAt: Optional[float] = None
        self._firstActionRecorded = False
        self._inFlightTasks: "set[asyncio.Task]" = set()
        self._pendingVoiceTexts: deque = deque(maxlen=16)
        self._voiceDetector: Optional[Callable[[AudioChunk], Any]] = None
        self.provider.bind(self)

    # ── 事件 / 状态 ─────────────────────────────────────────────
    def bindEventSink(self, sink: Callable[[Dict[str, Any]], Any]) -> Callable[[], None]:
        if callable(sink):
            self._eventSink.append(sink)
        return lambda: self._eventSink.remove(sink) if sink in self._eventSink else None

    def bindAudioSink(self, sink: Callable[[Dict[str, Any]], Any]) -> None:
        self._audioOut = sink if callable(sink) else None

    def setVoiceCommandDetector(self, detector: Optional[Callable[[AudioChunk], Any]]) -> None:
        self._voiceDetector = detector if callable(detector) else None

    # ── 媒体录制 / 最小保留摘要 ──────────────────────────────────
    def mediaStatus(self) -> Dict[str, Any]:
        """媒体策略 + 录制运行态（状态读面唯一出处；无密钥/无媒体内容）。"""
        policy = dict(self._media)
        rec = self._recorder.snapshot()
        policy["recording"] = {
            **(policy.get("recording") if isinstance(policy.get("recording"), dict) else {}),
            **rec,
        }
        enabled = bool(policy["recording"].get("enabled"))
        policy["mode"] = "local_recording" if enabled else "memory_only"
        policy["persist_frames"] = enabled
        policy["persist_audio"] = enabled
        policy["retain_on_stop"] = enabled
        return policy

    def _onRecordingEvent(
        self, action: str, snapshot: Dict[str, Any], extra: Dict[str, Any],
    ) -> None:
        """录制开始/停止/失败落既有 desktop_audit（只记摘要，不记媒体内容/原文）。"""
        try:
            from neurova.security.desktop_audit import get_desktop_audit_store

            evidence = {
                "action": str(action),
                "session_dir_name": str(snapshot.get("session_dir_name") or ""),
                "mode": str(snapshot.get("mode") or ""),
                "format": dict(snapshot.get("format") or {}),
                "retention_hours": snapshot.get("retention_hours"),
                "max_bytes": snapshot.get("max_bytes"),
                "frames_written": int(snapshot.get("frames_written") or 0),
                "audio_chunks_written": int(snapshot.get("audio_chunks_written") or 0),
                "bytes_written": int(snapshot.get("bytes_written") or 0),
                "stop_reason": str(snapshot.get("stop_reason") or ""),
                "error": str(snapshot.get("error") or ""),
                "limit_reached": bool(snapshot.get("limit_reached", False)),
            }
            cleanup = snapshot.get("last_cleanup") or {}
            evidence["cleanup"] = {
                "removed": int(cleanup.get("removed") or 0),
                "errors": len(cleanup.get("errors") or []),
            }
            success = action != "start_failed" and not (
                action == "stop" and evidence["stop_reason"] == "write_failed"
            )
            get_desktop_audit_store().record_computer_action(
                "realtime_recording",
                {},
                {
                    "success": bool(success),
                    "action_result": {
                        "effect": "unverifiable",
                        "route": "realtime",
                        "delivery": "not_applicable",
                        "evidence": evidence,
                    },
                },
                0.0,
                user_id=self._owner or None,
                session_id=self.scope.sessionKey,
            )
            logger.debug(
                "实时录制事件: action=%s frames=%s audio=%s bytes=%s",
                evidence["action"], evidence["frames_written"],
                evidence["audio_chunks_written"], evidence["bytes_written"],
            )
        except Exception:  # noqa: BLE001 - 审计失败不阻断实时会话
            logger.debug("实时录制审计记录失败（不阻断）", exc_info=True)

    def noteScreenText(self, text: Any, *, source: str = "screen") -> Dict[str, Any]:
        """登记屏幕文本摘要（只存 chars/sha256，不保留原文）。"""
        summary = summarizeScreenText(text, source=source)
        with self._lock:
            self._screenTextSummary = dict(summary)
        return dict(summary)

    def _retentionStatusLocked(self) -> Dict[str, Any]:
        screenText = self._screenTextSummary or self._lastOcrSummary
        return {
            "transcript_turns": len(self._transcriptRing),
            "transcript_chars": sum(
                len(str(entry.get("text") or "")) for entry in self._transcriptRing
            ),
            "screen_text": (
                dict(screenText)
                if screenText
                else {"available": False, "reason": "no_screen_text"}
            ),
            "ocr_enabled": screenTextOcrEnabled(),
            "flagged_verdicts": int(self._flaggedVerdicts),
        }

    def _resolveScreenTextSummary(self) -> Dict[str, Any]:
        with self._lock:
            if self._screenTextSummary:
                return dict(self._screenTextSummary)
            latest = self._ringFrames[-1] if self._ringFrames else None
        if latest is None:
            return {"available": False, "reason": "no_frame"}
        try:
            summary = ocrScreenTextSummary(
                bytes(latest.payload or b""), cache=self._ocrCache,
            )
        except Exception as exc:  # noqa: BLE001 - 摘要失败如实点名
            return {"available": False, "reason": f"ocr_error: {type(exc).__name__}"}
        if isinstance(summary, dict) and summary.get("available"):
            with self._lock:
                self._lastOcrSummary = dict(summary)
        return summary

    def _buildRetentionSummary(
        self, *, tool: str = "", params: Any = None, text: str = "", speech: bool = False,
    ) -> Dict[str, Any]:
        screenText = self._resolveScreenTextSummary()
        with self._lock:
            transcript = summarizeTranscript(list(self._transcriptRing))
            latest = self._ringFrames[-1] if self._ringFrames else None
            self._flaggedVerdicts += 1
        screen: Optional[Dict[str, Any]] = None
        if latest is not None:
            payload = bytes(latest.payload or b"")
            screen = {
                "frame_seq": int(latest.seq),
                "width": int(latest.width),
                "height": int(latest.height),
                "mime": str(latest.mime),
                "bytes": len(payload),
                "sha256": hashlib.sha256(payload).hexdigest() if payload else "",
            }
        if speech:
            action = {"kind": "speech", **summarizeText(text)}
        else:
            action = summarizeActionParams(tool, params)
        return {
            "policy": dict(RETENTION_POLICY),
            "transcript": transcript,
            "screen_text": screenText,
            "screen": screen,
            "action": action,
        }

    def _emit(self, kind: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        event = {
            "kind": str(kind),
            "payload": _stripEventData(dict(payload or {})),
            "ts": float(self._clock()),
        }
        with self._lock:
            self._events.append(event)
            sinks = list(self._eventSink)
        for sink in sinks:
            try:
                sink(event)
            except Exception:  # noqa: BLE001 - 事件消费方失败不拖垮会话
                pass
        return event

    def state(self) -> str:
        with self._lock:
            return self._state.value

    def _transition(self, target: SessionState, *, reason: str = "") -> None:
        with self._lock:
            self._state = target
            if target in (SessionState.STOPPED, SessionState.FAILED):
                self._stopReason = reason
        self._emit("status", {"state": target.value, "reason": reason})

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "contract": REALTIME_CONTRACT,
                "state": self._state.value,
                "reason": self._stopReason or self._pauseCause,
                "provider": str(getattr(self.provider, "name", "")),
                "paused_by": self._pauseCause,
                "scope": {
                    "tenant_id": self.scope.tenantId,
                    "session_key": self.scope.sessionKey,
                },
                "counters": {
                    "frames_received": self._framesReceived,
                    "frames_forwarded": self._framesForwarded,
                    "frames_dropped": self._framesDropped,
                    "audio_received": self._audioReceived,
                    "audio_forwarded": self._audioForwarded,
                    "audio_dropped": self._audioDropped,
                    "texts_received": self._textsReceived,
                },
                "ring": {
                    "frames_capacity": self._ringFrames.maxlen,
                    "frames": len(self._ringFrames),
                    "audio_capacity": self._ringAudio.maxlen,
                    "audio": len(self._ringAudio),
                    "frames_dropped": self._framesDropped,
                    "audio_dropped": self._audioDropped,
                },
                "media_policy": self.mediaStatus(),
                "recording": self._recorder.snapshot(),
                "provider_network": dict(getattr(self.provider, "network", {}) or {}),
                "retention": self._retentionStatusLocked(),
                "slo": self._slo.summary(),
                "overlay": self._overlay.snapshot(),
                "safety": {
                    "evaluated": int(self.safety.stats.get("evaluated", 0)),
                    "blocked": int(self.safety.stats.get("blocked", 0)),
                    "review_required": int(self.safety.stats.get("review_required", 0)),
                    "second_layer_called": int(
                        self.safety.stats.get("second_layer_called", 0)
                    ),
                    "by_code": dict(self.safety.stats.get("by_code") or {}),
                    "second_layer": self.safety.secondLayerSnapshot(),
                    "auto_review": dict(self.safety.stats.get("auto_review") or {}),
                    "misalignment": dict(self.safety.stats.get("misalignment") or {}),
                    "pending_reviews": self.safety.pendingReviews(),
                },
                "events": len(self._events),
            }

    def slo(self) -> RealtimeSloTracker:
        return self._slo

    # ── 生命周期 ────────────────────────────────────────────────
    def start(self, config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        with self._lock:
            if self._state is SessionState.ACTIVE:
                return self.status()
            self._transition(SessionState.CONNECTING, reason="")
        try:
            self.provider.connect(dict(config or {}))
        except Exception as exc:  # noqa: BLE001 - provider 连接失败如实 failed
            self._transition(SessionState.FAILED, reason=f"connect_failed: {type(exc).__name__}")
            return self.status()
        with self._lock:
            self._startedAt = float(self._startClock())
            self._startedPerf = time.perf_counter()
            self._stopReason = ""
            self._slo.start()
        self._recorder.start()
        self._transition(SessionState.ACTIVE, reason="")
        return self.status()

    def pause(self, reason: str = "paused") -> Dict[str, Any]:
        with self._lock:
            if self._state not in (SessionState.ACTIVE, SessionState.PAUSED):
                return self.status()
            self._pauseCause = str(reason or "paused")
            self._state = SessionState.PAUSED
            try:
                from neurova.computer_use import desktop_pause

                desktop_pause.pauseSession(
                    self.scope.tenantId,
                    self.scope.sessionKey,
                    "realtime_session",
                    cause=self._pauseCause,
                )
            except Exception:  # noqa: BLE001 - 暂停位写入失败不改变会话已暂停事实
                pass
            tasks = list(self._inFlightTasks)
        for task in tasks:
            if not task.done():
                task.cancel()
        self.provider.sendControl("pause", {"reason": self._pauseCause})
        self._emit("status", {"state": SessionState.PAUSED.value, "reason": self._pauseCause})
        return self.status()

    def resume(self) -> Dict[str, Any]:
        with self._lock:
            if self._state is not SessionState.PAUSED:
                return {"resumed": False, "state": self._state.value, "reason": "not_paused"}
            cause = ""
            try:
                from neurova.computer_use import desktop_pause

                cause = str(desktop_pause.pausedCause(self.scope.tenantId, self.scope.sessionKey) or "")
                stillPaused = bool(
                    desktop_pause.checkPaused(self.scope.tenantId, self.scope.sessionKey)
                )
                if stillPaused and cause == "physical_takeover":
                    return {
                        "resumed": False,
                        "state": SessionState.PAUSED.value,
                        "reason": "local_resume_required",
                    }
                if stillPaused:
                    desktop_pause.resumeSession(self.scope.tenantId, self.scope.sessionKey)
            except Exception:  # noqa: BLE001 - 暂停位读取失败按保守不恢复
                return {
                    "resumed": False,
                    "state": SessionState.PAUSED.value,
                    "reason": "pause_state_unreadable",
                }
            self._state = SessionState.ACTIVE
            self._pauseCause = ""
        self.provider.sendControl("resume", {})
        self._emit("status", {"state": SessionState.ACTIVE.value, "reason": "resumed"})
        return {"resumed": True, "state": SessionState.ACTIVE.value}

    def interrupt(self, reason: str = "interrupt") -> Dict[str, Any]:
        return self.pause(reason)

    def stop(self, reason: str = "stopped") -> Dict[str, Any]:
        with self._lock:
            already = self._state is SessionState.STOPPED
            self._state = SessionState.STOPPED
            self._stopReason = str(reason or "stopped")
            tasks = list(self._inFlightTasks)
            self._ringFrames.clear()
            self._ringAudio.clear()
            self._framePushAt.clear()
        for task in tasks:
            if not task.done():
                task.cancel()
        try:
            self.provider.sendControl("stop", {"reason": self._stopReason})
            self.provider.close()
        except Exception:  # noqa: BLE001 - provider 关闭失败不阻断停止
            pass
        self._recorder.stop(self._stopReason)
        self._emit("status", {"state": SessionState.STOPPED.value, "reason": self._stopReason})
        return {
            "stopped": True,
            "already_stopped": already,
            "reason": self._stopReason,
            "state": SessionState.STOPPED.value,
        }

    # ── 输入 ────────────────────────────────────────────────────
    def _inputsBlockedReason(self) -> str:
        with self._lock:
            if self._state is SessionState.PAUSED:
                return self._pauseCause or "paused"
            if self._state is SessionState.STOPPED:
                return self._stopReason or "stopped"
            if self._state is not SessionState.ACTIVE:
                return self._state.value
        stop = _stream_lane._sessionStopReason(self.scope)
        if stop:
            return stop
        return ""

    def pushVideoFrame(self, frame: VideoFrame) -> Dict[str, Any]:
        if not isinstance(frame, VideoFrame):
            raise TypeError("pushVideoFrame 只接受 VideoFrame")
        blocked = self._inputsBlockedReason()
        if blocked:
            return {"accepted": False, "reason": blocked, "seq": 0, "bytes": 0}
        with self._lock:
            self._frameSeq += 1
            seq = self._frameSeq
            forwarded = dataclasses.replace(frame, seq=seq)
            if len(self._ringFrames) == self._ringFrames.maxlen:
                self._framesDropped += 1
                self._slo.recordFrameDropped(1)
            self._ringFrames.append(forwarded)
            self._framesReceived += 1
            self._framesForwarded += 1
            self._framePushAt[seq] = time.perf_counter()
            if len(self._framePushAt) > 256:
                oldest = next(iter(self._framePushAt))
                self._framePushAt.pop(oldest, None)
            self._slo.recordFrameSent(len(forwarded.payload or b""))
        try:
            ok = bool(self.provider.sendVideo(forwarded))
        except Exception:  # noqa: BLE001 - provider 发送失败不伪造已送达
            ok = False
        try:
            recorded = bool(self._recorder.writeFrame(forwarded))
        except Exception:  # noqa: BLE001 - 录制失败不阻断推流（状态由录制器如实暴露）
            recorded = False
        self._emit("frame_meta", forwarded.metadata())
        return {
            "accepted": True,
            "seq": seq,
            "bytes": len(forwarded.payload or b""),
            "width": forwarded.width,
            "height": forwarded.height,
            "mime": forwarded.mime,
            "provider_ok": ok,
            "recorded": recorded,
        }

    def pushAudioChunk(self, chunk: AudioChunk) -> Dict[str, Any]:
        if not isinstance(chunk, AudioChunk):
            raise TypeError("pushAudioChunk 只接受 AudioChunk")
        blocked = self._inputsBlockedReason()
        if blocked:
            return {"accepted": False, "reason": blocked, "seq": 0, "bytes": 0}
        with self._lock:
            self._audioSeq += 1
            seq = self._audioSeq
            forwarded = dataclasses.replace(chunk, seq=seq)
            if len(self._ringAudio) == self._ringAudio.maxlen:
                self._audioDropped += 1
            self._ringAudio.append(forwarded)
            self._audioReceived += 1
            self._audioForwarded += 1
            self._slo.recordAudioSent()
        try:
            ok = bool(self.provider.sendAudio(forwarded))
        except Exception:  # noqa: BLE001
            ok = False
        try:
            recorded = bool(self._recorder.writeAudio(forwarded))
        except Exception:  # noqa: BLE001 - 录制失败不阻断音频流
            recorded = False
        if callable(self._voiceDetector):
            try:
                detected = self._voiceDetector(forwarded)
            except Exception:  # noqa: BLE001 - 检测器异常不影响音频流
                detected = None
            if isinstance(detected, str) and detected.strip():
                with self._lock:
                    self._pendingVoiceTexts.append(detected)
        return {
            "accepted": True,
            "seq": seq,
            "bytes": len(forwarded.payload or b""),
            "duration_ms": round(forwarded.duration_ms, 3),
            "provider_ok": ok,
            "recorded": recorded,
        }

    def submitText(self, text: Any, *, source: str = "text") -> Dict[str, Any]:
        blocked = self._inputsBlockedReason()
        if blocked:
            return {"accepted": False, "reason": blocked}
        raw = str(text or "")
        with self._lock:
            self._textsReceived += 1
            if raw.strip():
                self._transcriptRing.append({
                    "role": "user", "text": raw,
                    "source": str(source or "text"), "ts": float(self._clock()),
                })
        try:
            ok = bool(self.provider.sendText(raw))
        except Exception:  # noqa: BLE001
            ok = False
        return {"accepted": True, "chars": len(raw), "source": str(source or "text"), "provider_ok": ok}

    def noteFrameDelivered(self, seq: int, deliveredAt: Optional[float] = None) -> None:
        with self._lock:
            pushedAt = self._framePushAt.pop(int(seq), None)
        if pushedAt is None:
            return
        delivered = time.perf_counter() if deliveredAt is None else float(deliveredAt)
        self._slo.record("frame_to_model_ms", (delivered - pushedAt) * 1000.0)
        if self._actionStartAt is not None:
            self._slo.record(
                "action_to_feedback_ms", (delivered - self._actionStartAt) * 1000.0
            )
            self._actionStartAt = None

    # ── 语音打断 ────────────────────────────────────────────────
    async def handleVoiceTranscript(
        self, text: Any, *, final: bool = True, source: str = "voice"
    ) -> Dict[str, Any]:
        started = time.perf_counter()
        raw = str(text or "").strip()
        if not raw or not final or not _voice_lane.isCompleteUtterance(raw, final=final):
            return {"handled": False, "action": "none", "reason": "incomplete_utterance", "text": raw}
        with self._lock:
            self._transcriptRing.append({
                "role": "user", "text": raw,
                "source": str(source or "voice"), "ts": float(self._clock()),
            })
        control = _voice_lane.parseVoiceControl(raw)
        if control is None:
            return {"handled": False, "action": "none", "reason": "not_control", "text": raw}
        action = control["action"]
        with self._lock:
            state = self._state
            if state is SessionState.ACTIVE:
                try:
                    from neurova.computer_use import desktop_pause

                    if desktop_pause.checkPaused(self.scope.tenantId, self.scope.sessionKey):
                        cause = str(
                            desktop_pause.pausedCause(self.scope.tenantId, self.scope.sessionKey)
                            or ""
                        )
                        self._state = SessionState.PAUSED
                        self._pauseCause = cause or "external_pause"
                except Exception:  # noqa: BLE001
                    pass
        if action == "pause":
            self.pause("voice_stop")
            elapsed = (time.perf_counter() - started) * 1000.0
            self._slo.record("barge_in_stop_ms", elapsed)
            self._emit("voice_control", {
                "action": "pause", "text": raw, "handler_ms": round(elapsed, 3),
                "state": SessionState.PAUSED.value,
            })
            return {
                "handled": True, "action": "pause", "state": SessionState.PAUSED.value,
                "text": raw, "handler_ms": round(elapsed, 3), "source": source,
            }
        # resume：物理接管未本地恢复前拒绝
        try:
            from neurova.computer_use import desktop_pause

            stillPaused = bool(
                desktop_pause.checkPaused(self.scope.tenantId, self.scope.sessionKey)
            )
            cause = str(
                desktop_pause.pausedCause(self.scope.tenantId, self.scope.sessionKey) or ""
            )
        except Exception:  # noqa: BLE001
            stillPaused, cause = True, "pause_state_unreadable"
        with self._lock:
            pausedCause = self._pauseCause
        if (stillPaused and cause == "physical_takeover") or (
            self._state is SessionState.PAUSED and pausedCause == "physical_takeover" and stillPaused
        ):
            elapsed = (time.perf_counter() - started) * 1000.0
            self._emit("voice_control", {
                "action": "resume_denied", "reason": "local_resume_required",
                "text": raw, "handler_ms": round(elapsed, 3),
            })
            return {
                "handled": True, "action": "resume_denied",
                "reason": "local_resume_required", "text": raw,
                "state": self._state.value, "handler_ms": round(elapsed, 3),
            }
        if stillPaused:
            # 人工本地已暂停（cause 非 voice_stop）不自动覆盖；voice_stop 允许“继续”
            if cause not in ("", "voice_stop", "realtime_session"):
                elapsed = (time.perf_counter() - started) * 1000.0
                return {
                    "handled": True, "action": "resume_denied",
                    "reason": "manual_pause_required", "text": raw,
                    "state": self._state.value, "handler_ms": round(elapsed, 3),
                }
        if self._state is SessionState.PAUSED:
            outcome = self.resume()
            if not outcome.get("resumed"):
                elapsed = (time.perf_counter() - started) * 1000.0
                return {
                    "handled": True, "action": "resume_denied",
                    "reason": outcome.get("reason") or "resume_failed",
                    "text": raw, "state": self._state.value,
                    "handler_ms": round(elapsed, 3),
                }
            elapsed = (time.perf_counter() - started) * 1000.0
            self._emit("voice_control", {
                "action": "resume", "text": raw, "handler_ms": round(elapsed, 3),
                "state": SessionState.ACTIVE.value,
            })
            return {
                "handled": True, "action": "resume", "state": SessionState.ACTIVE.value,
                "text": raw, "handler_ms": round(elapsed, 3), "source": source,
            }
        return {
            "handled": True, "action": "resume_noop", "state": self._state.value,
            "text": raw, "handler_ms": round((time.perf_counter() - started) * 1000.0, 3),
        }

    # ── 动作派发（安全门前置）───────────────────────────────────
    @staticmethod
    def _routeFor(tool: str) -> Tuple[str, str]:
        try:
            from neurova.computer_use import effect_check

            return effect_check.routeForTool(tool)
        except Exception:  # noqa: BLE001
            return ("global_input", "foreground")

    @staticmethod
    def _safeActionCode(code: str) -> str:
        from neurova.computer_use import action_result as _ar

        if code in _ar.REFUSAL_CODES:
            return code
        mapping = {
            "review_required": "permission_required",
            "cancelled": "desktop_paused",
            "sensitive_response": "permission_required",
            "second_layer_blocked": "permission_required",
            "safety_stack_error": "permission_required",
            "safety_gate_error": "permission_required",
            "control_mode_guard_error": "permission_required",
            "env_isolation_unavailable": "unsupported_method",
            "session_not_active": "desktop_paused",
            "microphone_no_data": "backend_error",
        }
        return mapping.get(str(code or ""), "permission_required")

    def _blockedActionResult(
        self, tool: str, verdict: Any, message: str = ""
    ) -> Dict[str, Any]:
        from neurova.computer_use import action_result as _ar

        route, _delivery = self._routeFor(tool)
        refusalCode = self._safeActionCode(getattr(verdict, "code", "") or "permission_required")
        result: Dict[str, Any] = {
            "success": False,
            "dispatched": False,
            "tool": str(tool),
            "code": str(getattr(verdict, "code", "") or "permission_required"),
            "error": str(message or (verdict.reasons[-1] if getattr(verdict, "reasons", ()) else "") or getattr(verdict, "code", "")),
            "review_required": bool(getattr(verdict, "review_required", False)),
            "review_id": str(getattr(verdict, "review_id", "") or ""),
            "safety_verdict": verdict.asDict() if hasattr(verdict, "asDict") else dict(verdict or {}),
            "action_result": _ar.refused(route, refusalCode),
        }
        return result

    def _auditSafetyVerdict(
        self,
        stage: str,
        verdict: Any,
        *,
        toolName: str = "",
        foregroundTitle: Optional[str] = None,
        params: Any = None,
        text: str = "",
    ) -> None:
        """实时安全裁决落既有 desktop_audit 通道（只记摘要/哈希，不记敏感原文）。"""
        try:
            gates = dict(getattr(verdict, "gates", {}) or {})
            reviewGate = dict(gates.get("review") or {})
            noteworthy = (
                not bool(getattr(verdict, "allowed", True))
                or str(getattr(verdict, "code", "") or "") != "allow"
                or str(getattr(verdict, "layer", "") or "") != "fast_rule"
                or str(reviewGate.get("status") or "") == "approved"
            )
            if not noteworthy:
                return
            from neurova.computer_use.realtime_safety import redactSensitiveText
            from neurova.security.desktop_audit import get_desktop_audit_store

            secondGate = dict(gates.get("second_layer") or {})
            secondStatus = str(secondGate.get("status") or "")
            retention = self._buildRetentionSummary(
                tool=toolName, params=params, text=text,
                speech=(str(stage) == "pre_response"),
            )
            summary = {
                "stage": str(stage),
                "tool": str(toolName or ""),
                "verdict": str(getattr(verdict, "code", "") or ""),
                "layer": str(getattr(verdict, "layer", "") or ""),
                "allowed": bool(getattr(verdict, "allowed", False)),
                "review_required": bool(
                    getattr(verdict, "review_required", False)
                ),
                "review_id": str(
                    getattr(verdict, "review_id", "")
                    or reviewGate.get("review_id")
                    or ""
                ),
                "signals": list(
                    (getattr(verdict, "details", None) or {}).get("signals") or []
                )[:8],
                "second_layer": {
                    "called": secondStatus not in ("", "not_required"),
                    "status": secondStatus,
                    "ok": bool(secondGate.get("ok", False)) if secondGate else False,
                    "reason": redactSensitiveText(
                        str(secondGate.get("reason") or "")
                    )[:160],
                },
                "retention": retention,
            }
            allowed = bool(getattr(verdict, "allowed", False))
            refusalCode = (
                "" if allowed
                else self._safeActionCode(str(getattr(verdict, "code", "") or ""))
            )
            route = (
                self._routeFor(toolName)[0]
                if stage == "pre_action" and toolName
                else "realtime"
            )
            actionResult = {
                "effect": "unverifiable" if allowed else "refused",
                "route": route,
                "delivery": "not_applicable",
                "refusal_code": refusalCode or None,
                "evidence": summary,
            }
            auditParams = (
                {"window_title": str(foregroundTitle)}
                if foregroundTitle
                else {}
            )
            get_desktop_audit_store().record_computer_action(
                "realtime_safety",
                auditParams,
                {"success": allowed, "action_result": actionResult},
                float(getattr(verdict, "latency_ms", 0.0) or 0.0),
                user_id=self._owner or None,
                session_id=self.scope.sessionKey,
            )
        except Exception:  # noqa: BLE001 - 审计失败不阻断实时会话
            logger.debug("实时安全裁决审计记录失败（不阻断）", exc_info=True)

    async def dispatchAction(
        self,
        tool: str,
        params: Optional[Dict[str, Any]] = None,
        *,
        source: str = "realtime",
        tenantId: Optional[str] = None,
        sessionKey: Optional[str] = None,
        reviewId: str = "",
        manager: Any = None,
        policy: Optional[Dict[str, Any]] = None,
        foregroundTitle: Optional[str] = None,
        modelEffect: Any = None,
    ) -> Dict[str, Any]:
        safeParams = dict(params or {}) if isinstance(params, dict) else {}
        toolName = str(tool or "")
        blocked = self._inputsBlockedReason()
        if blocked:
            verdict = type("_V", (), {})()
            verdict.code = "cancelled" if blocked in ("cancelled", "user_control") else "desktop_paused"
            verdict.layer = "gate"
            verdict.stage = "pre_action"
            verdict.reasons = (blocked,)
            verdict.review_required = False
            verdict.review_id = ""
            verdict.latency_ms = 0.0
            verdict.details = {"reason": blocked}
            verdict.gates = {}
            verdict.asDict = lambda: {
                "allowed": False, "code": getattr(verdict, "code", ""),
                "layer": "gate", "stage": "pre_action",
                "reasons": [blocked], "review_required": False, "review_id": "",
                "gates": {}, "latency_ms": 0.0, "details": {"reason": blocked},
            }
            result = {
                "success": False, "dispatched": False, "tool": toolName,
                "code": verdict.code, "error": blocked,
                "safety_verdict": verdict.asDict(),
            }
            self._auditSafetyVerdict(
                "pre_action", verdict, toolName=toolName,
                foregroundTitle=foregroundTitle, params=safeParams,
            )
            self._slo.recordActionBlocked()
            self._emit("action", {
                "tool": toolName, "dispatched": False, "code": verdict.code,
                "source": source, "safety_verdict": verdict.asDict(),
            })
            return result
        def _evaluate() -> Any:
            return self.safety.evaluatePreAction(
                toolName,
                safeParams,
                tenantId=self.scope.tenantId if tenantId is None else str(tenantId),
                sessionKey=self.scope.sessionKey if sessionKey is None else str(sessionKey),
                manager=manager,
                policy=policy,
                foregroundTitle=foregroundTitle,
                reviewId=reviewId,
                modelEffect=modelEffect,
            )

        if self.safety.hasSecondLayer():
            # 第二层复核含模型调用（超时预算内）；放到工作线程避免阻塞实时泵送
            verdict = await asyncio.to_thread(_evaluate)
        else:
            verdict = _evaluate()
        self._auditSafetyVerdict(
            "pre_action", verdict, toolName=toolName, foregroundTitle=foregroundTitle,
            params=safeParams,
        )
        self._slo.record("safety_block_ms", verdict.latency_ms)
        self._emit("safety_verdict", {
            **verdict.asDict(), "tool": toolName, "source": source,
        })
        if not verdict.allowed:
            self._slo.recordActionBlocked()
            result = self._blockedActionResult(toolName, verdict)
            self._emit("action", {
                "tool": toolName, "dispatched": False, "code": verdict.code,
                "source": source, "review_required": verdict.review_required,
                "review_id": verdict.review_id, "success": False,
            })
            return result
        now = time.perf_counter()
        with self._lock:
            if not self._firstActionRecorded:
                self._firstActionRecorded = True
                startedPerf = getattr(self, "_startedPerf", None) or now
                firstMs = max(0.0, (now - startedPerf) * 1000.0)
                self._slo.record("first_action_ms", firstMs)
            self._actionStartAt = now
        self._slo.recordActionDispatched()
        self._emit("action_started", {"tool": toolName, "source": source})
        task = asyncio.current_task()
        if task is not None:
            with self._lock:
                self._inFlightTasks.add(task)
        result: Any = None
        try:
            dispatcher = self._actionDispatcher
            if callable(dispatcher):
                outcome = dispatcher(toolName, safeParams)
                if inspect.isawaitable(outcome):
                    outcome = await outcome
                result = outcome
            else:
                from neurova.computer_use import action_result as _ar

                route, delivery = self._routeFor(toolName)
                result = {
                    "success": True,
                    "action_result": _ar.build(route, "unverifiable", delivery=delivery, retry="reobserve"),
                }
        except asyncio.CancelledError:
            self._slo.recordActionInterrupted()
            self._emit("action", {
                "tool": toolName, "dispatched": True, "success": False,
                "code": "cancelled", "source": source,
            })
            raise
        except Exception as exc:  # noqa: BLE001 - 执行器异常如实回传
            result = {
                "success": False, "code": "backend_error",
                "error": f"{type(exc).__name__}: {exc}",
            }
        finally:
            if task is not None:
                with self._lock:
                    self._inFlightTasks.discard(task)
        elapsedMs = (time.perf_counter() - now) * 1000.0
        self._slo.record("action_to_feedback_ms", elapsedMs)
        self._slo.recordActionCompleted()
        safeResult = result if isinstance(result, dict) else {"result": result}
        safeResult = dict(safeResult)
        safeResult["dispatched"] = True
        safeResult.setdefault("tool", toolName)
        if "safety_verdict" not in safeResult:
            safeResult["safety_verdict"] = verdict.asDict()
        self._emit("action", {
            "tool": toolName,
            "dispatched": True,
            "success": bool(safeResult.get("success")),
            "code": str(safeResult.get("code") or ""),
            "source": source,
            "elapsed_ms": round(elapsedMs, 3),
            "result": safeResult,
        })
        return safeResult

    # ── 覆盖层 / 语音输出 ───────────────────────────────────────
    def applyOverlay(self, command: Dict[str, Any]) -> Dict[str, Any]:
        snapshot = self._overlay.apply(command)
        self._emit("overlay", snapshot)
        self._auditOverlay(snapshot, command)
        return snapshot

    def _auditOverlay(self, snapshot: Dict[str, Any], command: Any) -> None:
        """覆盖层变更落既有桌面审计（只记计数/版本摘要，不记 note 原文，不落盘原文）。"""
        try:
            from neurova.security.desktop_audit import get_desktop_audit_store

            state = buildOverlayStatePayload(snapshot)
            action = ""
            if isinstance(command, dict):
                rawAction = str(command.get("action") or "").strip().lower()
                if rawAction in ("mark", "note", "clear", "clear_all"):
                    action = rawAction
            evidence = {
                "action": action or "invalid",
                "revision": int(state.get("revision") or 0),
                "marks": len(state.get("marks") or []),
                "notes": len(state.get("notes") or []),
                "coordinate_space": str(state.get("coordinate_space") or "frame_px"),
                "summary": overlayEventSummary(state),
            }
            get_desktop_audit_store().record_computer_action(
                "realtime_overlay",
                {},
                {
                    "success": True,
                    "action_result": {
                        "effect": "unverifiable",
                        "route": "realtime",
                        "delivery": "not_applicable",
                        "evidence": evidence,
                    },
                },
                0.0,
                user_id=self._owner or None,
                session_id=self.scope.sessionKey,
            )
            logger.debug(
                "实时覆盖层更新 rev=%s marks=%s notes=%s action=%s",
                evidence["revision"],
                evidence["marks"],
                evidence["notes"],
                evidence["action"],
            )
        except Exception:  # noqa: BLE001 - 审计失败不阻断实时会话
            logger.debug("实时覆盖层审计记录失败（不阻断）", exc_info=True)

    def emitSpeech(
        self, text: Any, *, audio: Optional[bytes] = None, final: bool = True
    ) -> Dict[str, Any]:
        raw = str(text or "")
        verdict = self.safety.evaluatePreResponse(
            raw, tenantId=self.scope.tenantId, sessionKey=self.scope.sessionKey
        )
        self._auditSafetyVerdict("pre_response", verdict, text=raw)
        self._slo.record("safety_block_ms", verdict.latency_ms)
        self._emit("safety_verdict", {**verdict.asDict(), "source": "speech"})
        if not verdict.allowed:
            self._emit("speech", {
                "allowed": False, "text": "", "reason": verdict.code,
                "final": bool(final),
            })
            return {"allowed": False, "code": verdict.code, "text": "", "audio_delivered": False}
        if raw.strip():
            with self._lock:
                self._transcriptRing.append({
                    "role": "assistant", "text": raw, "source": "speech",
                    "ts": float(self._clock()),
                })
        delivered = False
        if audio and callable(self._audioOut):
            try:
                self._audioOut({
                    "mime": "audio/pcm",
                    "bytes": len(audio),
                    "payload": bytes(audio),
                })
                delivered = True
            except Exception:  # noqa: BLE001 - 音频出站失败不影响文本事实
                delivered = False
        self._emit("speech", {
            "allowed": True, "text": raw[:500], "has_audio": bool(audio),
            "audio_bytes": len(audio or b""), "final": bool(final),
        })
        return {"allowed": True, "code": "allow", "text": raw, "audio_delivered": delivered}

    async def emitSpeechAsync(
        self, text: Any, *, audio: Optional[bytes] = None, final: bool = True
    ) -> Dict[str, Any]:
        """语音输出裁决（第二层在用时把安全裁决放工作线程，不阻塞泵送）。"""
        if self.safety.hasSecondLayer():
            return await asyncio.to_thread(
                self.emitSpeech, text, audio=audio, final=final
            )
        return self.emitSpeech(text, audio=audio, final=final)

    def _checkProviderLiveness(self) -> None:
        """provider 断线如实进状态机：active/paused 会话转 failed，不留空转的 active。

        适配器只把 `connected=False` 记在自己身上时，会话无从得知——帧/音频继续推给
        已断的连接、采集不停、面板仍显示进行中。存活度是会话状态机的事实源之一。
        """
        with self._lock:
            if self._state not in (SessionState.ACTIVE, SessionState.PAUSED):
                return
        live = self.provider.liveness()
        if not isinstance(live, dict) or bool(live.get("alive", True)):
            return
        reason = f"provider_disconnected:{live.get('reason') or 'unknown'}"
        with self._lock:
            self._pauseCause = ""
            tasks = list(self._inFlightTasks)
        for task in tasks:
            if not task.done():
                task.cancel()
        self._recorder.stop(reason)
        self._transition(SessionState.FAILED, reason=reason)

    async def step(self) -> Dict[str, Any]:
        """驱动假 duplex 泵 + 挂起语音文本（异步测试/运行时步进）。"""
        results: Dict[str, Any] = {"actions": [], "overlay": None, "speech": []}
        self._checkProviderLiveness()
        with self._lock:
            pending = list(self._pendingVoiceTexts)
            self._pendingVoiceTexts.clear()
        for text in pending:
            await self.handleVoiceTranscript(text, final=True)
        if hasattr(self.provider, "pump"):
            providerResult = await self.provider.pump()
            if isinstance(providerResult, dict):
                results.update(providerResult)
        return results

    def approveReview(self, reviewId: str, *, approver: str = "local_user") -> Dict[str, Any]:
        return self.safety.approveReview(reviewId, approver=approver)
