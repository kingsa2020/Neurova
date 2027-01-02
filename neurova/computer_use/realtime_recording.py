# -*- coding: utf-8 -*-
"""R4 显式本地录制（默认关）——连续帧/音频落盘到本地录制目录的唯一实现。

配置单源（env，命名沿用 `NEUROVA_CU_*`）：
- `NEUROVA_CU_REALTIME_RECORD`：开/关（`1/true/yes/on` 开，默认关；非法值按关处理并在
  `recordingConfig()` 如实标 `source=env_invalid` + `invalid` 清单）；
- `NEUROVA_CU_REALTIME_RECORD_DIR`：录制根目录（默认数据根 `realtime_recordings/`）；
- `NEUROVA_CU_REALTIME_RECORD_RETENTION_HOURS`：保留期小时（默认 24；<=0/非法回退默认并点名）；
- `NEUROVA_CU_REALTIME_RECORD_MAX_MB`：单次录制上限 MB（默认 64；超限诚实停止并点名
  `size_limit_exceeded`）。

目录与格式（仅显式开启才创建，默认关零落盘）：
    <record_dir>/<tenant>_<session>_<YYYYMMDD-HHMMSS>_<rand>/
        manifest.json       会话元数据（时间/保留期/上限/计数/停止原因；无密钥无原文）
        frames.jsonl        逐帧索引（seq/ts/宽高/mime/bytes/sha256/file；无像素/base64）
        frames/frame-000001.jpg
        audio.jsonl         逐音频块索引（seq/ts/采样率/声道/格式/bytes/offset/file）
        audio/audio.pcm     追加式音频流

清理策略：启动新录制前与停止时按保留期清理过期录制目录（只动含 `manifest.json` 的
本模块目录，不碰其它目录；清理失败如实进状态读面 `last_cleanup.errors`）。目录名经
`safeRecordName` 归一，保证是录制根目录直接子目录（防路径穿越）。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional

from neurova.core.data_root import dataPath, resolveDataPath
from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = [
    "RECORD_ENV",
    "RECORD_DIR_ENV",
    "RECORD_RETENTION_ENV",
    "RECORD_MAX_ENV",
    "DEFAULT_RETENTION_HOURS",
    "DEFAULT_MAX_BYTES",
    "CLEANUP_POLICY",
    "RECORD_FORMAT",
    "recordingConfig",
    "cleanupExpiredRecordings",
    "safeRecordName",
    "RealtimeMediaRecorder",
]

RECORD_ENV = "NEUROVA_CU_REALTIME_RECORD"
RECORD_DIR_ENV = "NEUROVA_CU_REALTIME_RECORD_DIR"
RECORD_RETENTION_ENV = "NEUROVA_CU_REALTIME_RECORD_RETENTION_HOURS"
RECORD_MAX_ENV = "NEUROVA_CU_REALTIME_RECORD_MAX_MB"
DEFAULT_RETENTION_HOURS = 24.0
DEFAULT_MAX_BYTES = 64 * 1024 * 1024
CLEANUP_POLICY = "purge_expired_on_start_and_stop"
RECORD_FORMAT = {
    "frames": "image file per frame + frames.jsonl index (sha256)",
    "audio": "append-only audio stream + audio.jsonl index",
}

_ON_VALUES = frozenset({"1", "true", "yes", "on"})
_OFF_VALUES = frozenset({"0", "false", "no", "off"})
_MIME_EXT = {
    "image/jpeg": "jpg", "image/jpg": "jpg",
    "image/png": "png", "image/webp": "webp",
}
_AUDIO_EXT = {"pcm16": "pcm", "pcm_f32": "pcm_f32", "opus": "opus"}
_SAFE_CHARS = re.compile(r"[^0-9A-Za-z._-]+")
_MULTI_DOTS = re.compile(r"\.{2,}")
_MAX_RETENTION_HOURS = 24.0 * 365.0 * 10.0


def _parsePositiveFloat(raw: Any) -> Optional[float]:
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return value


def recordingConfig(env: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    """录制配置单源（默认关；只读 env，不触盘）。"""
    envMap = os.environ if env is None else env
    invalid = []

    rawRecord = str(envMap.get(RECORD_ENV, "") or "").strip()
    lowered = rawRecord.lower()
    requestedValue = ""
    if not rawRecord:
        enabled, source, requested = False, "default", False
    elif lowered in _ON_VALUES:
        enabled, source, requested = True, "env", True
    elif lowered in _OFF_VALUES:
        enabled, source, requested = False, "env", False
    else:
        enabled, source, requested = False, "env_invalid", False
        invalid.append("record")
        requestedValue = rawRecord[:40]

    rawDir = str(envMap.get(RECORD_DIR_ENV, "") or "").strip()
    path = str(resolveDataPath(rawDir)) if rawDir else dataPath("realtime_recordings")

    rawRetention = str(envMap.get(RECORD_RETENTION_ENV, "") or "").strip()
    retentionHours = DEFAULT_RETENTION_HOURS
    if rawRetention:
        parsed = _parsePositiveFloat(rawRetention)
        if parsed is None or parsed > _MAX_RETENTION_HOURS:
            invalid.append("retention_hours")
        else:
            retentionHours = parsed

    rawMax = str(envMap.get(RECORD_MAX_ENV, "") or "").strip()
    maxBytes = DEFAULT_MAX_BYTES
    if rawMax:
        parsedMb = _parsePositiveFloat(rawMax)
        if parsedMb is None:
            invalid.append("max_bytes")
        else:
            candidate = int(parsedMb * 1024 * 1024)
            if candidate <= 0:
                invalid.append("max_bytes")
            else:
                maxBytes = candidate

    out: Dict[str, Any] = {
        "enabled": bool(enabled),
        "requested": bool(requested),
        "source": source,
        "path": path,
        "format": dict(RECORD_FORMAT),
        "retention_hours": retentionHours,
        "max_bytes": maxBytes,
        "cleanup": CLEANUP_POLICY,
        "invalid": invalid,
    }
    if requestedValue:
        out["requested_value"] = requestedValue
    return out


def safeRecordName(raw: Any, *, maxLen: int = 40) -> str:
    """录制目录名归一：只留 `[0-9A-Za-z._-]`，压掉连续点，超长/有损时附 8 位哈希。"""
    text = str(raw or "").strip()
    if not text:
        return "x"
    slug = _SAFE_CHARS.sub("-", text)
    slug = _MULTI_DOTS.sub(".", slug).strip(".-")
    slug = slug[:maxLen].strip(".-") or "x"
    if slug != text or len(text) > maxLen:
        digest = hashlib.sha1(text.encode("utf-8", errors="replace")).hexdigest()[:8]
        return f"{slug}-{digest}"
    return slug


def cleanupExpiredRecordings(
    recordDir: Any,
    retentionHours: float,
    *,
    now: Optional[float] = None,
    excludeDir: Any = None,
) -> Dict[str, Any]:
    """按保留期清理录制根目录下过期的会话目录（只动含 manifest.json 的目录）。"""
    result: Dict[str, Any] = {
        "removed": 0, "removed_dirs": [], "checked": 0, "errors": [],
    }
    base = Path(str(recordDir or ""))
    if not str(recordDir or "").strip() or not base.is_dir():
        return result
    current = time.time() if now is None else float(now)
    keepSeconds = max(0.0, float(retentionHours or 0.0)) * 3600.0
    cutoff = current - keepSeconds
    exclude: Optional[Path] = None
    if excludeDir:
        try:
            exclude = Path(str(excludeDir)).resolve()
        except Exception:  # noqa: BLE001 - 排除路径不可解析时不排除（仍受 manifest 约束）
            exclude = None
    try:
        entries = sorted(base.iterdir())
    except Exception as exc:  # noqa: BLE001 - 读取失败如实登记
        result["errors"].append({"dir": "", "error": f"list_failed: {type(exc).__name__}"})
        return result
    for entry in entries:
        try:
            if entry.is_symlink() or not entry.is_dir():
                continue
            manifestPath = entry / "manifest.json"
            if not manifestPath.is_file():
                continue
            result["checked"] += 1
            if exclude is not None:
                try:
                    if entry.resolve() == exclude:
                        continue
                except Exception:  # noqa: BLE001
                    pass
            try:
                manifest = json.loads(manifestPath.read_text(encoding="utf-8"))
                startedAt = float(manifest.get("started_at"))
            except Exception as exc:  # noqa: BLE001 - 坏 manifest 不删，如实登记
                result["errors"].append({
                    "dir": entry.name, "error": f"manifest_invalid: {type(exc).__name__}",
                })
                continue
            if startedAt < cutoff:
                try:
                    shutil.rmtree(entry)
                    result["removed"] += 1
                    result["removed_dirs"].append(entry.name)
                except Exception as exc:  # noqa: BLE001 - 删除失败如实登记
                    result["errors"].append({
                        "dir": entry.name, "error": f"remove_failed: {type(exc).__name__}",
                    })
        except Exception as exc:  # noqa: BLE001 - 单目录异常不拖垮其余清理
            result["errors"].append({"dir": getattr(entry, "name", ""), "error": type(exc).__name__})
    return result


class RealtimeMediaRecorder:
    """显式本地录制器（单会话一份；默认关时 start() 不触盘）。"""

    def __init__(
        self,
        scope: Any,
        *,
        config: Optional[Mapping[str, Any]] = None,
        clock: Optional[Callable[[], float]] = None,
        onEvent: Optional[Callable[[str, Dict[str, Any], Dict[str, Any]], Any]] = None,
    ) -> None:
        self.scope = scope
        self._clock = clock or time.time
        self._onEvent = onEvent
        cfg = dict(config) if isinstance(config, Mapping) else recordingConfig()
        self._config = cfg
        self._enabled = bool(cfg.get("enabled"))
        self._baseDir = str(cfg.get("path") or "")
        try:
            self._retentionHours = float(cfg.get("retention_hours") or DEFAULT_RETENTION_HOURS)
        except (TypeError, ValueError):
            self._retentionHours = DEFAULT_RETENTION_HOURS
        try:
            self._maxBytes = max(1, int(cfg.get("max_bytes") or DEFAULT_MAX_BYTES))
        except (TypeError, ValueError):
            self._maxBytes = DEFAULT_MAX_BYTES
        self._lock = threading.RLock()
        self._active = False
        self._startedAt = 0.0
        self._stoppedAt = 0.0
        self._stopReason = ""
        self._error = ""
        self._limitReached = False
        self._sessionDir = ""
        self._sessionDirName = ""
        self._framesWritten = 0
        self._audioChunksWritten = 0
        self._bytesWritten = 0
        self._frameIndex: Any = None
        self._audioIndex: Any = None
        self._audioFile: Any = None
        self._audioFileName = ""
        self._audioFormat = ""
        self._audioOffset = 0
        self._lastCleanup: Dict[str, Any] = {
            "removed": 0, "removed_dirs": [], "checked": 0, "errors": [],
        }

    # ── 状态快照（无媒体内容/无密钥/无原文）────────────────────────
    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "enabled": bool(self._enabled),
                "active": bool(self._active),
                "mode": "local_recording" if self._enabled else "memory_only",
                "path": self._baseDir,
                "session_dir": self._sessionDir,
                "session_dir_name": self._sessionDirName,
                "format": dict(self._config.get("format") or RECORD_FORMAT),
                "retention_hours": self._retentionHours,
                "max_bytes": self._maxBytes,
                "cleanup": CLEANUP_POLICY,
                "source": str(self._config.get("source") or "default"),
                "requested": bool(self._config.get("requested", self._enabled)),
                "invalid": list(self._config.get("invalid") or []),
                "started_at": round(self._startedAt, 3) if self._startedAt else 0.0,
                "stopped_at": round(self._stoppedAt, 3) if self._stoppedAt else 0.0,
                "stop_reason": self._stopReason,
                "error": self._error,
                "frames_written": self._framesWritten,
                "audio_chunks_written": self._audioChunksWritten,
                "bytes_written": self._bytesWritten,
                "limit_reached": bool(self._limitReached),
                "last_cleanup": dict(self._lastCleanup or {}),
            }

    def _emit(self, action: str, snapshot: Dict[str, Any], extra: Optional[Dict[str, Any]] = None) -> None:
        if not callable(self._onEvent):
            return
        try:
            self._onEvent(str(action), dict(snapshot), dict(extra or {}))
        except Exception:  # noqa: BLE001 - 审计回调失败不阻断录制/会话
            logger.debug("实时录制事件回调失败（不阻断）", exc_info=True)

    def _writeManifestLocked(self) -> None:
        if not self._sessionDir:
            return
        manifest = {
            "contract": "neurova.cu.realtime.recording.v1",
            "tenant_id": str(getattr(self.scope, "tenantId", "") or ""),
            "session_key": str(getattr(self.scope, "sessionKey", "") or ""),
            "started_at": float(self._startedAt),
            "stopped_at": float(self._stoppedAt) if self._stoppedAt else None,
            "format": dict(self._config.get("format") or RECORD_FORMAT),
            "retention_hours": self._retentionHours,
            "max_bytes": self._maxBytes,
            "cleanup": CLEANUP_POLICY,
            "frames_written": self._framesWritten,
            "audio_chunks_written": self._audioChunksWritten,
            "bytes_written": self._bytesWritten,
            "stop_reason": self._stopReason,
            "limit_reached": bool(self._limitReached),
        }
        path = Path(self._sessionDir) / "manifest.json"
        path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    def _closeHandlesLocked(self) -> None:
        for attr in ("_frameIndex", "_audioIndex", "_audioFile"):
            handle = getattr(self, attr)
            if handle is not None:
                try:
                    handle.close()
                except Exception:  # noqa: BLE001 - 关闭失败不抛出
                    pass
                setattr(self, attr, None)

    def _runCleanupLocked(self, excludeDir: str = "") -> None:
        try:
            self._lastCleanup = cleanupExpiredRecordings(
                self._baseDir, self._retentionHours, excludeDir=excludeDir or None,
            )
        except Exception as exc:  # noqa: BLE001 - 清理失败不阻断录制，如实登记
            self._lastCleanup = {
                "removed": 0, "removed_dirs": [], "checked": 0,
                "errors": [{"dir": "", "error": type(exc).__name__}],
            }

    # ── 生命周期 ────────────────────────────────────────────────
    def start(self) -> Dict[str, Any]:
        event: Optional[tuple] = None
        with self._lock:
            if not self._enabled:
                return self.snapshot()
            if self._active:
                return self.snapshot()
            sessionDir: Optional[Path] = None
            frameIndex = audioIndex = None
            try:
                base = Path(self._baseDir)
                base.mkdir(parents=True, exist_ok=True)
                self._runCleanupLocked()
                name = (
                    f"{safeRecordName(getattr(self.scope, 'tenantId', ''))}_"
                    f"{safeRecordName(getattr(self.scope, 'sessionKey', ''))}_"
                    f"{time.strftime('%Y%m%d-%H%M%S', time.localtime())}_"
                    f"{uuid.uuid4().hex[:6]}"
                )
                sessionDir = base / name
                sessionDir.mkdir(parents=False, exist_ok=False)
                if sessionDir.resolve().parent != base.resolve():
                    raise ValueError("record_dir_escape")
                (sessionDir / "frames").mkdir()
                frameIndex = open(sessionDir / "frames.jsonl", "w", encoding="utf-8")
                audioIndex = open(sessionDir / "audio.jsonl", "w", encoding="utf-8")
                self._startedAt = float(self._clock())
                self._stoppedAt = 0.0
                self._stopReason = ""
                self._error = ""
                self._limitReached = False
                self._sessionDir = str(sessionDir)
                self._sessionDirName = name
                self._framesWritten = 0
                self._audioChunksWritten = 0
                self._bytesWritten = 0
                self._frameIndex = frameIndex
                self._audioIndex = audioIndex
                self._audioFile = None
                self._audioFileName = ""
                self._audioFormat = ""
                self._audioOffset = 0
                self._writeManifestLocked()
                self._active = True
                snap = self.snapshot()
                event = ("start", snap, {})
            except Exception as exc:  # noqa: BLE001 - 启动失败如实暴露，不拖垮会话
                for handle in (frameIndex, audioIndex):
                    if handle is not None:
                        try:
                            handle.close()
                        except Exception:  # noqa: BLE001
                            pass
                if sessionDir is not None:
                    try:
                        shutil.rmtree(sessionDir)
                    except Exception:  # noqa: BLE001 - 半成品清理失败不覆盖首因
                        pass
                self._active = False
                self._sessionDir = ""
                self._sessionDirName = ""
                self._error = f"record_start_failed: {type(exc).__name__}"
                self._stopReason = "start_failed"
                snap = self.snapshot()
                event = ("start_failed", snap, {"error": self._error})
        if event is not None:
            self._emit(*event)
        return self.snapshot()

    def _stopLocked(
        self, reason: str, *, limitReached: bool = False,
    ) -> tuple:
        if not self._active:
            return ("", self.snapshot(), {})
        self._active = False
        self._stoppedAt = float(self._clock())
        self._stopReason = str(reason or "stopped")
        if limitReached:
            self._limitReached = True
        self._closeHandlesLocked()
        try:
            self._writeManifestLocked()
        except Exception as exc:  # noqa: BLE001 - manifest 更新失败如实暴露
            self._error = self._error or f"manifest_update_failed: {type(exc).__name__}"
        self._runCleanupLocked(excludeDir=self._sessionDir)
        snap = self.snapshot()
        return ("stop", snap, {"stop_reason": self._stopReason, "limit_reached": self._limitReached})

    def stop(self, reason: str = "stopped") -> Dict[str, Any]:
        event: Optional[tuple] = None
        with self._lock:
            if self._active:
                event = self._stopLocked(str(reason or "stopped"))
        if event is not None:
            self._emit(*event)
        return self.snapshot()

    # ── 写入 ────────────────────────────────────────────────────
    def writeFrame(self, frame: Any) -> bool:
        event: Optional[tuple] = None
        written = False
        with self._lock:
            if not self._active:
                return False
            payload = bytes(getattr(frame, "payload", b"") or b"")
            if self._bytesWritten + len(payload) > self._maxBytes:
                event = self._stopLocked("size_limit_exceeded", limitReached=True)
            else:
                try:
                    seq = int(getattr(frame, "seq", 0) or 0)
                    mime = str(getattr(frame, "mime", "image/jpeg") or "image/jpeg")
                    ext = _MIME_EXT.get(mime.lower(), "bin")
                    fileName = f"frames/frame-{seq:06d}.{ext}"
                    target = Path(self._sessionDir) / fileName
                    target.write_bytes(payload)
                    entry = {
                        "seq": seq,
                        "ts": float(getattr(frame, "ts", 0.0) or 0.0),
                        "width": int(getattr(frame, "width", 0) or 0),
                        "height": int(getattr(frame, "height", 0) or 0),
                        "mime": mime,
                        "bytes": len(payload),
                        "sha256": hashlib.sha256(payload).hexdigest(),
                        "file": fileName,
                    }
                    self._frameIndex.write(json.dumps(entry, ensure_ascii=False) + "\n")
                    self._frameIndex.flush()
                    self._framesWritten += 1
                    self._bytesWritten += len(payload)
                    written = True
                except Exception as exc:  # noqa: BLE001 - 写失败诚实停止并暴露
                    self._error = f"record_write_failed: {type(exc).__name__}"
                    event = self._stopLocked("write_failed")
        if event is not None:
            self._emit(*event)
        return written

    def writeAudio(self, chunk: Any) -> bool:
        event: Optional[tuple] = None
        written = False
        with self._lock:
            if not self._active:
                return False
            payload = bytes(getattr(chunk, "payload", b"") or b"")
            if self._bytesWritten + len(payload) > self._maxBytes:
                event = self._stopLocked("size_limit_exceeded", limitReached=True)
            else:
                try:
                    fmt = str(getattr(chunk, "format", "pcm16") or "pcm16").strip().lower()
                    ext = _AUDIO_EXT.get(fmt, "bin")
                    if self._audioFile is None or self._audioFormat != fmt:
                        if self._audioFile is not None:
                            try:
                                self._audioFile.close()
                            except Exception:  # noqa: BLE001
                                pass
                            self._audioFile = None
                        if not self._audioFileName:
                            self._audioFileName = f"audio/audio.{ext}"
                        else:
                            self._audioFileName = (
                                f"audio/audio-{self._audioChunksWritten}.{ext}"
                            )
                        (Path(self._sessionDir) / "audio").mkdir(exist_ok=True)
                        self._audioFile = open(
                            Path(self._sessionDir) / self._audioFileName, "ab",
                        )
                        self._audioFormat = fmt
                        self._audioOffset = 0
                    offset = self._audioOffset
                    self._audioFile.write(payload)
                    self._audioFile.flush()
                    self._audioOffset += len(payload)
                    try:
                        durationMs = round(float(chunk.duration_ms), 3)
                    except Exception:  # noqa: BLE001 - 非标准块无时长属性按 0
                        durationMs = 0.0
                    entry = {
                        "seq": int(getattr(chunk, "seq", 0) or 0),
                        "ts": float(getattr(chunk, "ts", 0.0) or 0.0),
                        "sample_rate": int(getattr(chunk, "sampleRate", 0) or 0),
                        "channels": int(getattr(chunk, "channels", 0) or 0),
                        "format": fmt,
                        "bytes": len(payload),
                        "duration_ms": durationMs,
                        "offset": offset,
                        "file": self._audioFileName,
                    }
                    self._audioIndex.write(json.dumps(entry, ensure_ascii=False) + "\n")
                    self._audioIndex.flush()
                    self._audioChunksWritten += 1
                    self._bytesWritten += len(payload)
                    written = True
                except Exception as exc:  # noqa: BLE001 - 写失败诚实停止并暴露
                    self._error = f"record_write_failed: {type(exc).__name__}"
                    event = self._stopLocked("write_failed")
        if event is not None:
            self._emit(*event)
        return written
