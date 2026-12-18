# -*- coding: utf-8 -*-
"""语音记忆记录的读写契约（单源）。

写入方 `neurova.voice_memory_bridge` 落库的形态：
- 行级 `memory_type` ∈ {`MemoryType.ASR_TRANSCRIPTION`, `MemoryType.TTS_USAGE`}；
- `metadata` 为 `ASRMemoryRecord.to_dict()` / `TTSUsageStats.to_dict()` 的平铺字段
  （含 text/confidence/engine/... 与 `memory_type`）；`Memory.to_dict()` 的时间字段
  是 `created_at`。

读取方：`VoiceChannel` 插件通道、`NeurovaRecallEngine._channel_voice`、
`VoiceMemoryBridge.get_voice_memory_stats`、`voice_memory_search` 工具。

历史断点（2026-12-18 对照报告 reference_an 核出）：部分通道按 `metadata["record"]`
嵌套读、旧行 `memory_type` 被降级成 semantic（原声明在 `_declared_memory_type`）、
时间戳读 `timestamp` 而持久化只给 `created_at`。本模块把「记录视图 / 类型判定 /
时间戳 / 置信度×recency 得分」收成一处，读写两侧共用。
"""

from __future__ import annotations

import datetime
import math
from typing import Any, Dict, Mapping, Optional

from .models import MemoryType

ASR_TRANSCRIPTION_TYPE = MemoryType.ASR_TRANSCRIPTION.value
TTS_USAGE_TYPE = MemoryType.TTS_USAGE.value
_VOICE_TYPES = (ASR_TRANSCRIPTION_TYPE, TTS_USAGE_TYPE)


def voiceMemoryRecord(mem: Mapping[str, Any]) -> Dict[str, Any]:
    """一条语音记忆的字段视图：兼容 canonical 平铺 metadata 与旧嵌套 record。"""
    meta = mem.get("metadata") or {}
    if not isinstance(meta, Mapping):
        return {}
    nested = meta.get("record")
    if isinstance(nested, Mapping):
        merged = dict(meta)
        merged.update(nested)
        return merged
    return dict(meta)


def voiceMemoryKind(mem: Mapping[str, Any]) -> str:
    """规范类型判定：asr_transcription / tts_usage / 空串。

    以行级 `memory_type` 为准；兼容历史被降级成 semantic 的旧行（声明保留在
    metadata["_declared_memory_type"] 或平铺 `metadata["memory_type"]`）。
    """
    rowType = mem.get("memory_type")
    if rowType in _VOICE_TYPES:
        return str(rowType)
    meta = mem.get("metadata") or {}
    if not isinstance(meta, Mapping):
        return ""
    nested = meta.get("record")
    record = nested if isinstance(nested, Mapping) else meta
    for source in (record, meta):
        if not isinstance(source, Mapping):
            continue
        for key in ("memory_type", "_declared_memory_type"):
            value = source.get(key)
            if value in _VOICE_TYPES:
                return str(value)
    return ""


def voiceMemoryTimestamp(mem: Mapping[str, Any]) -> str:
    """recency 时间戳：created_at 优先，兼容旧行 timestamp 与记录内 timestamp。"""
    direct = mem.get("created_at") or mem.get("timestamp")
    if direct:
        return str(direct)
    value = voiceMemoryRecord(mem).get("timestamp")
    return str(value) if value else ""


def voiceMemoryRecency(
    timestamp: str, now: Optional[datetime.datetime] = None
) -> float:
    """24h 半衰期指数衰减；无/坏时间戳回退 0.5（中性）。"""
    if not timestamp:
        return 0.5
    try:
        parsed = datetime.datetime.fromisoformat(str(timestamp))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=datetime.timezone.utc)
        current = now or datetime.datetime.now(datetime.timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=datetime.timezone.utc)
        ageHours = max(0.0, (current - parsed).total_seconds() / 3600.0)
        return max(0.0, min(1.0, math.exp(-ageHours / 24.0)))
    except (ValueError, TypeError):
        return 0.5


def voiceMemoryScore(
    mem: Mapping[str, Any], now: Optional[datetime.datetime] = None
) -> tuple:
    """置信度×0.7 + 时间衰减×0.3；返回 (score, 投影 metadata 字段)。"""
    record = voiceMemoryRecord(mem)
    rawConfidence = record.get("confidence")
    try:
        confidence = 0.5 if rawConfidence is None else float(rawConfidence)
    except (TypeError, ValueError):
        confidence = 0.5
    recency = voiceMemoryRecency(voiceMemoryTimestamp(mem), now=now)
    score = confidence * 0.7 + recency * 0.3
    fields = {
        "confidence": confidence,
        "engine": record.get("engine", "unknown"),
        "language": record.get("language", "unknown"),
        "emotion": record.get("emotion_label"),
    }
    return score, fields
