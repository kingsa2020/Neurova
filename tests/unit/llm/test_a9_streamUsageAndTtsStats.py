# -*- coding: utf-8 -*-
"""A9 剩余：流式 completion token 估值需累积回复文本；TTS 使用统计字段/引擎名修正。

根因（2026-12-17 审计 A9 / E-04 / E-10）：
- chat_stream 仅在网关声明不回传 usage 时才累积 reply_text；网关声明支持但实际
  不回传时 reply_text 恒空 → completion token 估值恒 0（用量/成本系统性低估）；
- voice_pipeline.process_tts 读不存在的 `_active_engine_name`（真实是
  `_engine_name`/`get_engine_name()`），且 tts_dict 缺 `text_length`/`success`
  → 记录成 engine=unknown / success=False / text_length=0。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from neurova.llm.multi_model_client import ModelClient, MultiModelLLMClient


def _chunk(text):
    return SimpleNamespace(content=text, reasoning_content=None, usage=None,
                           tool_calls=None, finish_reason=None)


class _TokenInner:
    """声明回传 usage（compat=True）但实际不回传；带 token 估值器。"""

    _compat_include_stream_usage = staticmethod(lambda: True)

    def __init__(self, script):
        self.script = list(script)

    def count_tokens(self, text):
        return len(text)

    def count_message_tokens(self, messages, tools=None):
        return 7

    async def chat_stream_async(self, messages, **kwargs):
        item = self.script.pop(0)
        for piece in item:
            yield piece


def _wire(inner):
    def fake_create(self, provider, model):
        mc = ModelClient(inner, provider, model)
        self._clients[f"{provider.id}/{model}"] = mc
        return mc

    return patch.object(MultiModelLLMClient, "_create_model_client", fake_create)


def _single_pm(tmp_path):
    from neurova.llm.provider_manager import LLMProviderManager

    pm = LLMProviderManager(config={"config_path": str(tmp_path / "providers.json")})
    pm.add_provider(name="ad-only", provider="openai", base_url="http://127.0.0.1:1/v1",
                    api_key="sk-only", models=["stub-model"], default_model="stub-model",
                    priority=20)
    return pm


async def _collect(agen):
    return [c async for c in agen]


@pytest.mark.asyncio
async def test_streamMissingUsageWithCompatTrueEstimatesCompletionFromText(tmp_path, monkeypatch):
    accountingRecords = []
    historyRecords = []

    class _Acc:
        def record(self, **kwargs):
            accountingRecords.append(kwargs)
            return kwargs

    monkeypatch.setattr(
        "neurova.core.usage_accounting.get_usage_accounting", lambda: _Acc()
    )
    monkeypatch.setattr(
        "neurova.core.usage_history.get_usage_history",
        lambda: SimpleNamespace(record=lambda **kwargs: historyRecords.append(kwargs)),
    )

    inner = _TokenInner([[_chunk("hello world"), _chunk(" again")]])
    pm = _single_pm(tmp_path)
    with _wire(inner):
        mmc = MultiModelLLMClient(provider_manager=pm)
        await _collect(mmc.chat_stream([{"role": "user", "content": "hi"}]))

    assert accountingRecords, "流式成功未走 usage 记账"
    usage = accountingRecords[-1]
    assert usage["completion_tokens"] > 0, (
        f"网关不回传 usage 时 completion token 估值仍为 0：{usage}")
    assert usage["estimated"] is True
    assert usage["prompt_tokens"] == 7, f"prompt 估值应来自 count_message_tokens：{usage}"
    assert historyRecords and historyRecords[-1]["completion_tokens"] > 0
    diag = mmc._lastUsageDiagnostics
    assert diag is not None and diag["reason"] == "stream_usage_missing"


class _FakeTTSManager:
    def __init__(self, name="edge-tts"):
        self._engine_name = name

    def get_engine_name(self):
        return self._engine_name

    async def synthesize(self, text, **kwargs):
        return b"audio-bytes"


class _FakeVoiceMemoryBridge:
    def __init__(self):
        self.ttsResults = []

    async def record_tts_usage(self, tts_result, user_id, agent_id, **kwargs):
        self.ttsResults.append(dict(tts_result))
        return SimpleNamespace(success=True)


@pytest.mark.asyncio
async def testProcessTtsReportsEngineAndSuccessFields():
    from neurova.voice_pipeline import UnifiedVoicePipeline

    pipeline = UnifiedVoicePipeline()
    pipeline._initialized = True
    pipeline._tts_manager = _FakeTTSManager("edge-tts")
    pipeline._voice_memory_bridge = _FakeVoiceMemoryBridge()
    pipeline._voice_context_module = None

    result = await pipeline.process_tts("你好世界", user_id="u1", agent_id="a1")

    assert result.error is None
    assert result.tts_engine == "edge-tts", (
        f"TTS 引擎名读取了不存在的属性：{result.tts_engine}")
    ttsDict = result.metadata["tts_dict"]
    assert ttsDict["engine"] == "edge-tts"
    assert ttsDict["success"] is True, f"TTS 成功却被记为失败：{ttsDict}"
    assert ttsDict["text_length"] == len("你好世界")
    assert ttsDict["audio_size_bytes"] == len(b"audio-bytes")
    recorded = pipeline._voice_memory_bridge.ttsResults
    assert recorded and recorded[0]["engine"] == "edge-tts"
    assert recorded[0]["success"] is True and recorded[0]["text_length"] == 4
