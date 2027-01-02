# -*- coding: utf-8 -*-
"""Windows 实时垂直切片运行时（R0+R1-Windows）。

把连续帧生产者（`StreamFrameProducer`）、Windows 连续音频采集
（`WindowsAudioCapture`）与 `RealtimeSession` 装配成可运行对象：
- 动作执行期间连续帧不断流（独立采集线程）；
- 音频块持续流入会话（内存，不落盘）；
- 会话动作派发前过同步安全栈（AS-1..7）；语音停/继续走 `handleVoiceTranscript`；
- 覆盖层经 `OverlayBoard` 发射；状态可读（供 `computer_status.realtime_runtime`）；
- 回退：`NEUROVA_CU_STREAM=off` 时 `capability()` 报不可用，运行时不启动采集；
- 回收：显式 `stop`、以及泵送退出时会话已自行终止（provider 断线/失败）都回收采集，
  不留无人消费的帧/音频流。
"""
from __future__ import annotations

import asyncio
import inspect
import threading
from typing import Any, Callable, Dict, Optional

from neurova.computer_use.realtime_capture import WindowsAudioCapture
from neurova.computer_use.realtime_session import (
    LocalDuplexProvider,
    RealtimeProvider,
    RealtimeSession,
    mediaPolicy,
    negotiateRealtimeCapability,
)
from neurova.computer_use.scoped_state import SessionScope
from neurova.computer_use.stream_lane import StreamFrameProducer
from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = [
    "WindowsRealtimeRuntime",
    "getActiveRuntime",
    "activeRuntimeSummary",
    "resetRuntimesForTest",
]

_LOCK = threading.RLock()
_RUNTIMES: Dict[tuple, "WindowsRealtimeRuntime"] = {}


class WindowsRealtimeRuntime:
    """装配连续帧/音频 + RealtimeSession 的 Windows 运行时（单会话一份）。"""

    def __init__(
        self,
        scope: SessionScope,
        *,
        manager: Any = None,
        provider: Optional[RealtimeProvider] = None,
        actionDispatcher: Optional[Callable[..., Any]] = None,
        safetyStack: Any = None,
        fps: float = 10.0,
        max_edge: int = 960,
        quality: int = 70,
        ringCapacity: int = 8,
        enableFrames: bool = True,
        enableAudio: bool = True,
        audioDeviceIndex: Optional[int] = None,
        audioChunkMs: int = 20,
        eventSink: Optional[Callable[[Dict[str, Any]], Any]] = None,
        owner: str = "",
    ) -> None:
        if not isinstance(scope, SessionScope):
            raise TypeError("WindowsRealtimeRuntime 只接受 SessionScope(tenantId, sessionKey)")
        self.scope = scope
        self.manager = manager
        self.session = RealtimeSession(
            scope,
            provider=provider or LocalDuplexProvider(),
            actionDispatcher=actionDispatcher,
            safetyStack=safetyStack,
            media=mediaPolicy(),
            owner=owner,
        )
        if callable(eventSink):
            self.session.bindEventSink(eventSink)
        self._lock = threading.RLock()
        self._started = False
        self._finalized = False
        self._frameUpdates = 0
        self._frameRejected = 0
        self._audioChunks = 0
        self._audioRejected = 0
        self.producer: Optional[StreamFrameProducer] = None
        if enableFrames:
            self.producer = StreamFrameProducer(
                scope,
                manager,
                fps=fps,
                max_edge=max_edge,
                quality=quality,
                ringCapacity=ringCapacity,
                onFrame=self._onFrame,
            )
        self.audio: Optional[WindowsAudioCapture] = None
        if enableAudio:
            self.audio = WindowsAudioCapture(
                scope,
                onChunk=self._onAudio,
                deviceIndex=audioDeviceIndex,
                chunkMs=audioChunkMs,
            )

    def _onFrame(self, frame: Any) -> None:
        outcome = self.session.pushVideoFrame(frame)
        with self._lock:
            if outcome.get("accepted"):
                self._frameUpdates += 1
            else:
                self._frameRejected += 1

    def _onAudio(self, chunk: Any) -> None:
        outcome = self.session.pushAudioChunk(chunk)
        with self._lock:
            if outcome.get("accepted"):
                self._audioChunks += 1
            else:
                self._audioRejected += 1

    def capability(self) -> Dict[str, Any]:
        return negotiateRealtimeCapability(manager=self.manager)

    def start(self, config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        status = self.session.start(config)
        if status.get("state") != "active":
            # provider 连接失败：会话已如实 failed，不起采集、不登记
            return self.status()
        with self._lock:
            self._started = True
            self._finalized = False
        if self.audio is not None:
            self.audio.start()
        if self.producer is not None:
            self.producer.start()
        with _LOCK:
            _RUNTIMES[(self.scope.tenantId, self.scope.sessionKey)] = self
        return self.status()

    def pause(self, reason: str = "paused") -> Dict[str, Any]:
        self.session.pause(reason)
        return self.status()

    def resume(self) -> Dict[str, Any]:
        outcome = self.session.resume()
        if outcome.get("resumed") and self.producer is not None:
            with self._lock:
                running = bool(
                    self.producer.statsSnapshot().get("running")
                )
            if not running:
                # 暂停期间生产者线程已因暂停位退出：先收尾再重启连续采帧
                self.producer.stop("resume_restart")
                self.producer.start()
        return {"resumed": outcome.get("resumed", False), "status": self.status()}

    def _reclaimCapture(self, reason: str) -> None:
        """回收连续帧/音频采集并注销登记（幂等；不动会话状态）。"""
        with self._lock:
            if self._finalized:
                return
            self._finalized = True
            self._started = False
        if self.producer is not None:
            self.producer.stop(reason)
        if self.audio is not None:
            self.audio.stop(reason)
        key = (self.scope.tenantId, self.scope.sessionKey)
        with _LOCK:
            if _RUNTIMES.get(key) is self:
                _RUNTIMES.pop(key, None)

    def _reclaimIfSessionEnded(self) -> None:
        """泵送退出时会话已不在 active/paused（provider 断线/失败/对端结束）→ 回收采集。

        显式 `stop` 已回收过则跳过；会话原因原样保留（failed/stopped 不被改写）。
        """
        if self.session.state() in ("active", "paused"):
            return
        self._reclaimCapture(self.session.status().get("reason") or "session_ended")

    def stop(self, reason: str = "stopped") -> Dict[str, Any]:
        self._reclaimCapture(reason)
        self.session.stop(reason)
        return self.status()

    def _ensureProducerForActive(self) -> None:
        if self.producer is None:
            return
        if self.session.status().get("state") != "active":
            return
        if not self.producer.statsSnapshot().get("running"):
            self.producer.stop("resume_restart")
            self.producer.start()

    async def submitVoiceAudio(
        self,
        audioBytes: bytes,
        *,
        transcriber: Callable[[bytes], Any],
        final: bool = True,
    ) -> Dict[str, Any]:
        """语音音频 → 注入转写器（真实 ASR/流式 ASR）→ 语音控制/打断。"""
        if not callable(transcriber):
            return {"ok": False, "reason": "missing_transcriber"}
        outcome = transcriber(bytes(audioBytes or b""))
        if inspect.isawaitable(outcome):
            outcome = await outcome
        if isinstance(outcome, dict):
            text = str(outcome.get("text") or "")
        else:
            text = str(outcome or "")
        voice = await self.session.handleVoiceTranscript(text, final=final)
        self._ensureProducerForActive()
        return {"ok": True, "text": text, "outcome": voice}

    async def handleVoiceTranscript(self, text: Any, *, final: bool = True) -> Dict[str, Any]:
        outcome = await self.session.handleVoiceTranscript(text, final=final)
        self._ensureProducerForActive()
        return outcome

    async def pumpOnce(self) -> Dict[str, Any]:
        """驱动一次 provider 下行泵送（真实时 WS 适配器需循环调用）。"""
        return await self.session.step()

    async def pumpLoop(self, *, intervalSeconds: float = 0.01) -> None:
        """持续泵送 provider 下行事件直到会话停止（可被 CancelledError 停止）。

        退出时（含异常/取消）会话若已自行终止，回收采集——泵送是唯一消费下行事件的
        循环，它退出后采集到的帧/音频只会推给一个不再被驱动的会话。
        """
        interval = max(0.001, float(intervalSeconds or 0.01))
        try:
            while self.session.state() in ("active", "paused"):
                try:
                    await self.session.step()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.warning("实时会话泵送单步失败", exc_info=True)
                await asyncio.sleep(interval)
        finally:
            self._reclaimIfSessionEnded()

    def status(self) -> Dict[str, Any]:
        with self._lock:
            counters = {
                "started": bool(self._started),
                "frame_updates": self._frameUpdates,
                "frame_rejected": self._frameRejected,
                "audio_chunks": self._audioChunks,
                "audio_rejected": self._audioRejected,
            }
        return {
            "scope": {
                "tenant_id": self.scope.tenantId,
                "session_key": self.scope.sessionKey,
            },
            "runtime": counters,
            "session": self.session.status(),
            "frames": self.producer.statsSnapshot() if self.producer is not None else None,
            "audio": self.audio.statsSnapshot() if self.audio is not None else None,
            "media_policy": self.session.mediaStatus(),
        }


def getActiveRuntime(tenantId: str, sessionKey: str) -> Optional[WindowsRealtimeRuntime]:
    with _LOCK:
        return _RUNTIMES.get((str(tenantId or ""), str(sessionKey or "")))


def activeRuntimeSummary(tenantId: str, sessionKey: str) -> Optional[Dict[str, Any]]:
    runtime = getActiveRuntime(tenantId, sessionKey)
    if runtime is None:
        return None
    status = runtime.status()
    session = status.get("session") or {}
    return {
        "contract": session.get("contract"),
        "state": session.get("state"),
        "frames": status.get("frames"),
        "audio": status.get("audio"),
        "runtime": status.get("runtime"),
        "slo": session.get("slo"),
        "safety": session.get("safety"),
        "media_policy": status.get("media_policy"),
    }


def resetRuntimesForTest() -> None:
    with _LOCK:
        _RUNTIMES.clear()
