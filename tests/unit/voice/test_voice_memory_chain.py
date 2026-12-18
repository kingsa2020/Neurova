# -*- coding: utf-8 -*-
"""语音转写 → 记忆链路五处断开的接线契约（红灯→绿灯）。

五处断点：
1. `UnifiedVoicePipeline._ensure_initialized` 构造的 VoiceMemoryBridge 没有
   memory_manager/emotion/evolution；真正带依赖的 `agent.voice_memory_bridge`
   从未被转发进 `process_asr/process_tts`；
2. `memory_type="asr_transcription"`/`"tts_usage"` 不在 `MemoryType` 闭集，
   `remember()` 会把它们降级成 `semantic`；
3. 写入侧 metadata 是 `record.to_dict()` 平铺结构，而通道按
   `metadata["record"]` 嵌套结构读；
4. `voice_memory_search` 工具按不存在的 `category="voice_transcription"` 过滤；
5. 语音通道按 `timestamp` 取时间戳，而 `Memory.to_dict()` 给的是 `created_at`。
"""

import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest


def _recentIso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _asr() -> dict:
    return {
        "text": "明天有例会",
        "confidence": 0.92,
        "language": "zh",
        "engine": "funasr",
        "duration_ms": 800,
    }


class _FakeASRManager:
    async def transcribe(self, audio_data, **kwargs):
        return dict(_asr())


class _FakeTTSManager:
    def get_engine_name(self):
        return "edge-tts"

    async def synthesize(self, text, **kwargs):
        return b"audio-bytes"


class _RecorderMemoryManager:
    """按 `Memory.to_dict()` 形态存行的最小记忆管理器替身。"""

    def __init__(self):
        self.rows = []
        self.recallCalls = []

    def remember(self, content, memory_type=None, metadata=None, **kwargs):
        memoryId = f"mem_{len(self.rows) + 1}"
        self.rows.append(
            {
                "id": memoryId,
                "content": content,
                "memory_type": memory_type,
                "metadata": dict(metadata or {}),
                "created_at": _recentIso(),
            }
        )
        return memoryId

    def recall(self, query="", memory_type=None, limit=10, **kwargs):
        self.recallCalls.append(
            {"query": query, "memory_type": memory_type, "limit": limit, **kwargs}
        )
        rows = list(self.rows)
        if memory_type:
            wanted = {token.strip() for token in str(memory_type).split(",") if token.strip()}
            rows = [row for row in rows if row.get("memory_type") in wanted]
        return rows[:limit]


class _AllMemoriesStore:
    def __init__(self, rows):
        self._rows = rows

    def get_all_memories(self, scoped: bool = False):
        return list(self._rows)


def _bridge(manager, **configKwargs):
    from neurova.voice_memory_bridge import VoiceMemoryBridge, VoiceMemoryConfig

    configValues = {
        "min_confidence_threshold": 0.0,
        "enable_emotion_analysis": False,
    }
    configValues.update(configKwargs)
    return VoiceMemoryBridge(
        config=VoiceMemoryConfig(**configValues), memory_manager=manager
    )


def testVoiceMemoryTypesAreCanonicalEnumMembers():
    from neurova.cognitive_layers.memory_layer.models import MemoryType

    assert MemoryType("asr_transcription") is MemoryType.ASR_TRANSCRIPTION
    assert MemoryType("tts_usage") is MemoryType.TTS_USAGE


def testPipelineDoesNotBuildManagerlessBridge():
    from neurova.voice_pipeline import UnifiedVoicePipeline

    pipeline = UnifiedVoicePipeline()
    pipeline._ensure_initialized()
    assert pipeline._voice_memory_bridge is None, (
        "管线不应再自建无 memory_manager 的桥接实例（依赖由 agent 装配点按调用注入）"
    )


@pytest.mark.asyncio
async def testProcessAsrInjectedBridgePersistsCanonicalMemory():
    from neurova.voice_pipeline import UnifiedVoicePipeline

    manager = _RecorderMemoryManager()
    bridge = _bridge(manager)
    pipeline = UnifiedVoicePipeline()
    pipeline._initialized = True
    pipeline._asr_manager = _FakeASRManager()
    pipeline._voice_context_module = None

    result = await pipeline.process_asr(
        b"audio",
        user_id="u1",
        agent_id="a1",
        voice_memory_bridge=bridge,
    )

    assert result.memory_recorded is True
    assert len(manager.rows) == 1
    row = manager.rows[0]
    assert row["memory_type"] == "asr_transcription"
    assert row["metadata"]["confidence"] == 0.92
    assert row["metadata"]["text"] == "明天有例会"


@pytest.mark.asyncio
async def testProcessTtsInjectedBridgePersistsCanonicalMemory():
    from neurova.voice_pipeline import UnifiedVoicePipeline

    manager = _RecorderMemoryManager()
    bridge = _bridge(manager)
    pipeline = UnifiedVoicePipeline()
    pipeline._initialized = True
    pipeline._tts_manager = _FakeTTSManager()
    pipeline._voice_context_module = None

    result = await pipeline.process_tts(
        "你好",
        user_id="u1",
        agent_id="a1",
        voice_memory_bridge=bridge,
    )

    assert result.memory_recorded is True
    assert len(manager.rows) == 1
    assert manager.rows[0]["memory_type"] == "tts_usage"


@pytest.mark.asyncio
async def testAgentProcessMultimodalForwardsItsBridge(monkeypatch):
    from neurova import agent_core
    from neurova.voice_pipeline import VoicePipelineResult

    monkeypatch.setattr(
        "neurova.llm.llm_router.select_model_for_request",
        lambda *args, **kwargs: None,
    )
    bridge = object()
    fakePipeline = MagicMock()
    fakePipeline.process_asr = AsyncMock(
        return_value=VoicePipelineResult(
            text="你好",
            confidence=0.9,
            language="zh",
            engine="funasr",
            duration_ms=10,
        )
    )
    agent = SimpleNamespace(
        config=SimpleNamespace(
            llm_config=SimpleNamespace(model="m1"),
            user_id="u1",
            agent_id="a1",
            owner_user_id=None,
        ),
        voice_pipeline=fakePipeline,
        voice_memory_bridge=bridge,
        asr_manager=None,
        chat=AsyncMock(return_value={"text": "ok"}),
        rebuild_loop=AsyncMock(),
    )

    await agent_core.Agent.process_multimodal(
        agent,
        content="",
        media_type="voice",
        metadata={"audio_bytes": b"audio", "filename": "a.wav", "voice_memory_bridge": "should-not-leak"},
    )

    fakePipeline.process_asr.assert_awaited_once()
    kwargs = fakePipeline.process_asr.await_args.kwargs
    assert kwargs.get("voice_memory_bridge") is bridge


@pytest.mark.asyncio
async def testGenerateTtsForwardsVoiceMemoryBridge(tmp_path):
    from neurova.post_chat_pipeline import PostChatPipeline
    from neurova.voice_pipeline import VoicePipelineResult

    bridge = object()
    agent = MagicMock()
    agent.config.enable_tts = True
    agent.config.user_id = "u1"
    agent.config.agent_id = "a1"
    agent.config.tts_voice = "v1"
    agent.config.attachment_dir = str(tmp_path)
    agent.voice_memory_bridge = bridge
    agent.voice_pipeline = MagicMock()
    agent.voice_pipeline.process_tts = AsyncMock(
        return_value=VoicePipelineResult(
            audio_data=b"audio",
            tts_engine="edge-tts",
            tts_voice="v1",
            tts_duration_ms=10,
        )
    )
    pipeline = PostChatPipeline(agent)

    await pipeline._step_generate_tts("你好", "sess", True)

    agent.voice_pipeline.process_tts.assert_awaited_once()
    kwargs = agent.voice_pipeline.process_tts.await_args.kwargs
    assert kwargs.get("voice_memory_bridge") is bridge


@pytest.mark.asyncio
async def testVoiceChannelReadsBridgeWrittenFlatMetadataAndCreatedAt():
    from neurova.cognitive_layers.memory_layer.channels.builtin.voice import VoiceChannel

    manager = _RecorderMemoryManager()
    bridge = _bridge(manager)
    await bridge.record_asr_result(_asr(), "u1", "a1")
    row = manager.rows[0]

    results = await VoiceChannel().retrieve(
        "例会", limit=5, memory_manager=_AllMemoriesStore([row])
    )

    assert len(results) == 1
    assert results[0].metadata["confidence"] == 0.92
    assert results[0].metadata["engine"] == "funasr"
    assert results[0].score > 0.9


@pytest.mark.asyncio
async def testVoiceChannelRecognizesLegacyDowngradedRow():
    from neurova.cognitive_layers.memory_layer.channels.builtin.voice import VoiceChannel

    legacyRow = {
        "id": "old_voice",
        "content": "[语音转写] 旧行",
        "memory_type": "semantic",
        "created_at": _recentIso(),
        "metadata": {
            "memory_type": "asr_transcription",
            "_declared_memory_type": "asr_transcription",
            "confidence": 0.9,
            "engine": "whisper",
        },
    }
    results = await VoiceChannel().retrieve(
        "旧行", limit=5, memory_manager=_AllMemoriesStore([legacyRow])
    )
    assert [item.memory_id for item in results] == ["old_voice"]


def testInlineVoiceChannelUsesCreatedAtAndFlatRecord():
    from neurova.cognitive_layers.memory_layer.neurova_recall import NeurovaRecallEngine

    row = {
        "id": "m1",
        "content": "[语音转写] 明天有例会",
        "memory_type": "asr_transcription",
        "created_at": _recentIso(),
        "metadata": {
            "memory_type": "asr_transcription",
            "confidence": 0.92,
            "engine": "funasr",
            "language": "zh",
        },
    }
    engine = NeurovaRecallEngine(
        use_plugins=False, memory_manager=_AllMemoriesStore([row])
    )

    results = engine._channel_voice("例会", 5)

    assert len(results) == 1
    assert results[0].metadata["confidence"] == 0.92
    assert results[0].score > 0.9


@pytest.mark.asyncio
async def testVoiceMemorySearchUsesCanonicalTypeFilter():
    from neurova.tool_layers.voice_tools import VoiceToolsMixin

    calls = {}

    class _MM:
        def recall(self, **kwargs):
            calls.update(kwargs)
            return [
                {
                    "id": "m1",
                    "content": "[语音转写] 明天有例会",
                    "category": "general",
                    "memory_type": "asr_transcription",
                    "metadata": {
                        "text": "明天有例会",
                        "confidence": 0.9,
                        "engine": "funasr",
                    },
                    "created_at": _recentIso(),
                }
            ]

    class _Agent:
        memory_manager = _MM()

    class _Tools(VoiceToolsMixin):
        _agent = _Agent()

    result = await _Tools()._execute_voice_memory_search({"query": "例会", "limit": 5})

    assert calls.get("memory_type") == "asr_transcription"
    assert "category" not in calls
    assert result["results"][0]["transcription"] == "明天有例会"


@pytest.mark.asyncio
async def testVoiceMemoryStatsQueriesByCanonicalType():
    manager = _RecorderMemoryManager()
    bridge = _bridge(manager)
    await bridge.record_asr_result(_asr(), "u1", "a1")
    await bridge.record_tts_usage(
        {
            "text_length": 2,
            "engine": "edge-tts",
            "voice": "v1",
            "duration_ms": 10,
            "success": True,
            "audio_size_bytes": 5,
        },
        "u1",
        "a1",
    )

    stats = await bridge.get_voice_memory_stats("u1", "a1")

    assert stats["asr_count"] == 1
    assert stats["tts_count"] == 1
    assert stats["avg_confidence"] == 0.92
    assert any(
        call.get("memory_type") == "asr_transcription" for call in manager.recallCalls
    )
    assert any(
        call.get("memory_type") == "tts_usage" for call in manager.recallCalls
    )


class _EngineShapeASRManager:
    """与真实 ASR 引擎（ASRBase.transcribe 契约）同形：无 confidence/engine/duration_ms。"""

    engine_name = "funasr"

    async def transcribe(self, audio_data, **kwargs):
        return {"text": "真实引擎形状的转写", "language": "zh", "duration_sec": 1.25}


@pytest.mark.asyncio
async def testProcessAsrAcceptsRealEngineShapeAndPersistsUnmeasuredConfidence():
    from neurova.voice_pipeline import UnifiedVoicePipeline

    manager = _RecorderMemoryManager()
    bridge = _bridge(manager, min_confidence_threshold=0.5)
    pipeline = UnifiedVoicePipeline()
    pipeline._initialized = True
    pipeline._asr_manager = _EngineShapeASRManager()
    pipeline._voice_context_module = None

    result = await pipeline.process_asr(
        b"audio",
        user_id="u1",
        agent_id="a1",
        voice_memory_bridge=bridge,
    )

    assert result.memory_recorded is True
    assert len(manager.rows) == 1
    metadata = manager.rows[0]["metadata"]
    assert metadata.get("confidence") is None
    assert metadata["engine"] == "funasr"
    assert metadata["duration_ms"] == 1250
