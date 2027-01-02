# -*- coding: utf-8 -*-
"""Windows 连续音频采集（winmm waveIn，ctypes 自研，零新增重型依赖）。

- 16k/mono/PCM16 默认，20ms 一块；每块带单调时间戳与递增序号，交
  `onChunk(AudioChunk)` 回调（内存缓冲，不落盘）；
- 设备不可用/打开失败如实返回 `started=False` 与具名 reason，不伪流式；
- 仅 Windows 支持；非 Windows `start` 返回 `unsupported_platform`；
- 状态只暴露计数/时间戳/设备名，不含音频字节。
"""
from __future__ import annotations

import ctypes
import os
import threading
import time
from collections import deque
from typing import Any, Callable, Dict, List, Optional

from neurova.computer_use.realtime_session import AudioChunk
from neurova.computer_use.scoped_state import SessionScope

__all__ = [
    "WAVE_MAPPER",
    "WindowsAudioCapture",
    "probeAudioInputs",
    "audioInputAvailable",
]

WAVE_MAPPER = 0xFFFFFFFF
WAVE_FORMAT_PCM = 1
WHDR_DONE = 0x00000001
MMSYSERR_NOERROR = 0
_BUFFER_COUNT = 4


if os.name == "nt":
    from ctypes import wintypes

    class _WAVEFORMATEX(ctypes.Structure):
        _fields_ = [
            ("wFormatTag", wintypes.WORD),
            ("nChannels", wintypes.WORD),
            ("nSamplesPerSec", wintypes.DWORD),
            ("nAvgBytesPerSec", wintypes.DWORD),
            ("nBlockAlign", wintypes.WORD),
            ("wBitsPerSample", wintypes.WORD),
            ("cbSize", wintypes.WORD),
        ]

    class _WAVEINCAPSW(ctypes.Structure):
        _fields_ = [
            ("wMid", wintypes.WORD),
            ("wPid", wintypes.WORD),
            ("vDriverVersion", wintypes.UINT),
            ("szPname", wintypes.WCHAR * 32),
            ("dwFormats", wintypes.DWORD),
            ("wChannels", wintypes.WORD),
            ("wReserved1", wintypes.WORD),
        ]

    class _WAVEHDR(ctypes.Structure):
        _fields_ = [
            ("lpData", ctypes.POINTER(ctypes.c_char)),
            ("dwBufferLength", wintypes.DWORD),
            ("dwBytesRecorded", wintypes.DWORD),
            ("dwUser", ctypes.c_void_p),
            ("dwFlags", wintypes.DWORD),
            ("dwLoops", wintypes.DWORD),
            ("lpNext", ctypes.c_void_p),
            ("reserved", ctypes.c_void_p),
        ]

    def _winmm():
        winmm = ctypes.windll.winmm
        winmm.waveInGetNumDevs.argtypes = []
        winmm.waveInGetNumDevs.restype = wintypes.UINT
        winmm.waveInGetDevCapsW.argtypes = [
            wintypes.UINT, ctypes.POINTER(_WAVEINCAPSW), wintypes.UINT,
        ]
        winmm.waveInGetDevCapsW.restype = wintypes.UINT
        winmm.waveInOpen.argtypes = [
            ctypes.POINTER(ctypes.c_void_p), wintypes.UINT,
            ctypes.POINTER(_WAVEFORMATEX), ctypes.c_void_p, ctypes.c_void_p,
            wintypes.DWORD,
        ]
        winmm.waveInOpen.restype = wintypes.UINT
        winmm.waveInPrepareHeader.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(_WAVEHDR), wintypes.UINT,
        ]
        winmm.waveInPrepareHeader.restype = wintypes.UINT
        winmm.waveInUnprepareHeader.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(_WAVEHDR), wintypes.UINT,
        ]
        winmm.waveInUnprepareHeader.restype = wintypes.UINT
        winmm.waveInAddBuffer.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(_WAVEHDR), wintypes.UINT,
        ]
        winmm.waveInAddBuffer.restype = wintypes.UINT
        winmm.waveInStart.argtypes = [ctypes.c_void_p]
        winmm.waveInStart.restype = wintypes.UINT
        winmm.waveInStop.argtypes = [ctypes.c_void_p]
        winmm.waveInStop.restype = wintypes.UINT
        winmm.waveInReset.argtypes = [ctypes.c_void_p]
        winmm.waveInReset.restype = wintypes.UINT
        winmm.waveInClose.argtypes = [ctypes.c_void_p]
        winmm.waveInClose.restype = wintypes.UINT
        return winmm
else:  # pragma: no cover - 非 Windows 仅保留接口
    _WAVEFORMATEX = None
    _WAVEINCAPSW = None
    _WAVEHDR = None

    def _winmm():
        raise OSError("winmm 仅在 Windows 可用")


def _errorName(code: Any) -> str:
    try:
        value = int(code)
    except (TypeError, ValueError):
        return str(code)
    names = {
        0: "noerror",
        11: "bad_device_id",
        32: "bad_format",
        33: "bad_handle",
        4: "bad_device_id",
        2: "bad_parameter",
        6: "not_supported",
        7: "bad_size",
    }
    return f"{names.get(value, 'mm_error')}({value})"


def probeAudioInputs() -> List[Dict[str, Any]]:
    """枚举 Windows 音频输入设备（不打开设备）。"""
    if os.name != "nt":
        return []
    try:
        winmm = _winmm()
        count = int(winmm.waveInGetNumDevs() or 0)
    except Exception:  # noqa: BLE001 - 探测失败按无设备
        return []
    devices: List[Dict[str, Any]] = []
    for index in range(count):
        caps = _WAVEINCAPSW()
        try:
            result = winmm.waveInGetDevCapsW(index, ctypes.byref(caps), ctypes.sizeof(caps))
        except Exception:  # noqa: BLE001
            continue
        if int(result) != MMSYSERR_NOERROR:
            continue
        devices.append({
            "index": index,
            "name": str(caps.szPname),
            "channels": int(caps.wChannels),
            "formats": int(caps.dwFormats),
        })
    return devices


def audioInputAvailable() -> bool:
    return bool(probeAudioInputs())


class WindowsAudioCapture:
    """Windows waveIn 连续音频采集（后台线程；内存环形缓冲；不落盘）。"""

    def __init__(
        self,
        scope: SessionScope,
        *,
        onChunk: Optional[Callable[[AudioChunk], Any]] = None,
        sampleRate: int = 16000,
        channels: int = 1,
        chunkMs: int = 20,
        deviceIndex: Optional[int] = None,
        ringCapacity: int = 64,
    ) -> None:
        if not isinstance(scope, SessionScope):
            raise TypeError("WindowsAudioCapture 只接受 SessionScope(tenantId, sessionKey)")
        self.scope = scope
        self._onChunk = onChunk
        self.sampleRate = max(8000, min(int(sampleRate or 16000), 48000))
        self.channels = max(1, min(int(channels or 1), 2))
        self.chunkMs = max(10, min(int(chunkMs or 20), 200))
        self.deviceIndex = deviceIndex
        self._ring = deque(maxlen=max(1, int(ringCapacity or 64)))
        self._lock = threading.RLock()
        self._stopEvent = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._reason = ""
        self._seq = 0
        self._lastTs: Optional[float] = None
        self._maxGapMs = 0.0
        self._bytes = 0
        self._chunks = 0
        self._dropped = 0
        self._deviceName = ""
        self._error = ""

    def _startFailed(self, reason: str) -> Dict[str, Any]:
        with self._lock:
            self._reason = reason
            self._running = False
        return {"started": False, "reason": reason}

    def _run(self) -> None:
        if os.name != "nt":
            return
        winmm = _winmm()
        bytesPerSample = 2
        bufBytes = int(self.sampleRate * self.chunkMs / 1000.0) * self.channels * bytesPerSample
        bufBytes = max(bufBytes, self.sampleRate * self.channels * bytesPerSample // 50)
        wfx = _WAVEFORMATEX(
            WAVE_FORMAT_PCM,
            self.channels,
            self.sampleRate,
            self.sampleRate * self.channels * bytesPerSample,
            self.channels * bytesPerSample,
            bytesPerSample * 8,
            0,
        )
        handle = ctypes.c_void_p()
        device = WAVE_MAPPER if self.deviceIndex is None else int(self.deviceIndex)
        opened = winmm.waveInOpen(ctypes.byref(handle), device, ctypes.byref(wfx), None, None, 0)
        if int(opened) != MMSYSERR_NOERROR:
            self._startFailed(f"waveInOpen_failed:{_errorName(opened)}")
            return
        buffers = [(ctypes.c_char * bufBytes)() for _ in range(_BUFFER_COUNT)]
        headers = []
        try:
            for buf in buffers:
                hdr = _WAVEHDR()
                hdr.lpData = ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))
                hdr.dwBufferLength = bufBytes
                hdr.dwBytesRecorded = 0
                hdr.dwFlags = 0
                prep = winmm.waveInPrepareHeader(handle, ctypes.byref(hdr), ctypes.sizeof(hdr))
                if int(prep) != MMSYSERR_NOERROR:
                    self._startFailed(f"waveInPrepareHeader_failed:{_errorName(prep)}")
                    return
                headers.append(hdr)
                added = winmm.waveInAddBuffer(handle, ctypes.byref(hdr), ctypes.sizeof(hdr))
                if int(added) != MMSYSERR_NOERROR:
                    self._startFailed(f"waveInAddBuffer_failed:{_errorName(added)}")
                    return
            started = winmm.waveInStart(handle)
            if int(started) != MMSYSERR_NOERROR:
                self._startFailed(f"waveInStart_failed:{_errorName(started)}")
                return
            with self._lock:
                self._running = True
            while not self._stopEvent.is_set():
                processed = False
                for hdr in headers:
                    if not (int(hdr.dwFlags) & WHDR_DONE):
                        continue
                    processed = True
                    size = int(hdr.dwBytesRecorded or hdr.dwBufferLength or 0)
                    raw = ctypes.string_at(hdr.lpData, size) if size > 0 else b""
                    # 保留 WHDR_PREPARED 位（2），只清 WHDR_DONE（1）；清成 0 会让
                    # 后续 waveInAddBuffer 静默失败只剩首轮 4 块。
                    hdr.dwFlags = int(hdr.dwFlags) & ~WHDR_DONE
                    hdr.dwBytesRecorded = 0
                    requeued = winmm.waveInAddBuffer(handle, ctypes.byref(hdr), ctypes.sizeof(hdr))
                    if int(requeued) != MMSYSERR_NOERROR:
                        with self._lock:
                            self._error = f"waveInAddBuffer_failed:{_errorName(requeued)}"
                    if not raw:
                        continue
                    ts = time.monotonic()
                    with self._lock:
                        self._seq += 1
                        seq = self._seq
                        if self._lastTs is not None:
                            gap = max(0.0, (ts - self._lastTs) * 1000.0)
                            self._maxGapMs = max(self._maxGapMs, gap)
                        self._lastTs = ts
                        chunk = AudioChunk(
                            seq=seq, ts=ts, sampleRate=self.sampleRate,
                            channels=self.channels, format="pcm16", payload=raw,
                        )
                        if len(self._ring) == self._ring.maxlen:
                            self._dropped += 1
                        self._ring.append(chunk)
                        self._chunks += 1
                        self._bytes += len(raw)
                    if callable(self._onChunk):
                        try:
                            self._onChunk(chunk)
                        except Exception:  # noqa: BLE001 - 消费方失败不中断采集
                            pass
                if not processed:
                    time.sleep(0.003)
        finally:
            try:
                winmm.waveInStop(handle)
                winmm.waveInReset(handle)
                for hdr in headers:
                    winmm.waveInUnprepareHeader(handle, ctypes.byref(hdr), ctypes.sizeof(hdr))
                winmm.waveInClose(handle)
            except Exception:  # noqa: BLE001 - 清理失败不影响停止事实
                pass
            with self._lock:
                self._running = False

    def start(self) -> Dict[str, Any]:
        if os.name != "nt":
            return self._startFailed("unsupported_platform")
        if self.deviceIndex is None:
            devices = probeAudioInputs()
            if not devices:
                return self._startFailed("no_audio_input_device")
            self.deviceIndex = int(devices[0]["index"])
            self._deviceName = str(devices[0].get("name") or "")
        with self._lock:
            if self._running:
                return {"started": False, "reason": "already_running"}
            self._stopEvent.clear()
            self._reason = ""
            self._error = ""
            self._thread = threading.Thread(
                target=self._run, name="neurova-audio-capture", daemon=True
            )
            self._thread.start()
        # 等采集线程完成设备打开/首块
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            with self._lock:
                if self._running:
                    return {
                        "started": True,
                        "device": self.deviceIndex,
                        "device_name": self._deviceName,
                        "sample_rate": self.sampleRate,
                        "channels": self.channels,
                        "chunk_ms": self.chunkMs,
                    }
                if self._reason:
                    return {"started": False, "reason": self._reason}
            time.sleep(0.005)
        return self._startFailed("start_timeout")

    def stop(self, reason: str = "stopped") -> Dict[str, Any]:
        self._stopEvent.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.5)
        with self._lock:
            self._running = False
            if not self._reason:
                self._reason = str(reason or "stopped")
        return {"stopped": True, "reason": self._reason}

    def statsSnapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "running": bool(self._running),
                "reason": self._reason,
                "device": self.deviceIndex,
                "device_name": self._deviceName,
                "sample_rate": self.sampleRate,
                "channels": self.channels,
                "chunk_ms": self.chunkMs,
                "chunks": self._chunks,
                "bytes": self._bytes,
                "dropped": self._dropped,
                "ring_capacity": self._ring.maxlen,
                "ring_size": len(self._ring),
                "max_gap_ms": round(self._maxGapMs, 2),
                "last_ts": round(float(self._lastTs), 4) if self._lastTs else 0.0,
            }
