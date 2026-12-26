# -*- coding: utf-8 -*-
"""非流式网关强制流式降级：请求参数携带的 stream 不得与显式 stream=True 冲突。

事故：非流式 `/api/v1/chat` 把 openai_loop 的 request_params（含 stream=False）
一路传进 `ModelClient.chatOrCollectStream`；网关回 400 streaming_required 后降级
调用 `LLMClient.chat_stream_async(messages, **kwargs)`，kwargs 里残留的
stream=False 与 `_build_request_params(messages, stream=True, **kwargs)` 的显式
stream=True 撞成 `got multiple values for keyword argument 'stream'`。
`chat()` 已剥离该键（见 test_channel_message_path_fixes.py），两个流式入口对称补齐。
"""

from types import SimpleNamespace

import pytest

from neurova.llm.multi_model_client import ModelClient
from neurova.llm_client import LLMClient, LLMConfig

STREAMING_400 = (
    "Error code: 400 - {'error': {'message': \"Streaming is required for this "
    "endpoint. Please enable streaming in your request (set 'stream: true').\", "
    "'type': 'invalid_request_error', 'code': 'streaming_required'}}"
)


def _chunk(content="", finish=None):
    return SimpleNamespace(
        id="c1",
        model="m",
        choices=[
            SimpleNamespace(
                index=0,
                delta=SimpleNamespace(content=content, reasoning_content=None, tool_calls=None),
                finish_reason=finish,
            )
        ],
        usage=None,
    )


class _AsyncStream:
    def __init__(self, chunks):
        self.chunks = list(chunks)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.chunks:
            raise StopAsyncIteration
        return self.chunks.pop(0)

    async def close(self):
        pass


class _SyncStream:
    def __init__(self, chunks):
        self.chunks = list(chunks)

    def __iter__(self):
        return self

    def __next__(self):
        if not self.chunks:
            raise StopIteration
        return self.chunks.pop(0)

    def close(self):
        pass


class TestStreamingMethodsTolerateCallerStreamKwarg:
    """与 chat() 同契约：显式语义由方法决定，调用方 kwargs 里的 stream 先剥离。"""

    def _llm(self, seen):
        llm = LLMClient(LLMConfig(api_key="sk", base_url="http://127.0.0.1:1/v1", model="m"))

        def sync_create(**params):
            seen["sync"] = params
            if not params.get("stream"):
                raise RuntimeError(STREAMING_400)
            return _SyncStream([_chunk("收"), _chunk("到", finish="stop")])

        async def async_create(**params):
            seen["async"] = params
            return _AsyncStream([_chunk("收"), _chunk("到", finish="stop")])

        llm.client = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=sync_create))
        )
        llm.async_client = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=async_create))
        )
        return llm

    def test_chat_stream_ignores_caller_stream_kwarg(self):
        seen = {}
        llm = self._llm(seen)
        got = [
            c.content
            for c in llm.chat_stream([{"role": "user", "content": "hi"}], stream=False)
        ]
        assert got == ["收", "到"]
        assert seen["sync"]["stream"] is True

    @pytest.mark.asyncio
    async def test_chat_stream_async_ignores_caller_stream_kwarg(self):
        seen = {}
        llm = self._llm(seen)
        got = [
            c.content
            async for c in llm.chat_stream_async(
                [{"role": "user", "content": "hi"}], stream=False
            )
        ]
        assert got == ["收", "到"]
        assert seen["async"]["stream"] is True


class TestChatOrCollectStreamFallbackWithRealClient:
    """真 LLMClient 走完整降级链：非流式 400 → 收集流式分片 → 回一条响应。"""

    @pytest.mark.asyncio
    async def test_nonstream_call_with_stream_false_succeeds(self):
        seen = {}

        def sync_create(**params):
            seen["sync"] = params
            if not params.get("stream"):
                raise RuntimeError(STREAMING_400)
            return _SyncStream([_chunk("收"), _chunk("到", finish="stop")])

        async def async_create(**params):
            seen["async"] = params
            return _AsyncStream([_chunk("收"), _chunk("到", finish="stop")])

        llm = LLMClient(LLMConfig(api_key="sk", base_url="http://127.0.0.1:1/v1", model="m"))
        llm.client = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=sync_create))
        )
        llm.async_client = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=async_create))
        )
        model_client = ModelClient(
            llm, SimpleNamespace(id="openference", name="openference"),
            "DeepSeek-V4.1-Flash-1214-Free",
        )
        response = await model_client.chatOrCollectStream(
            [{"role": "user", "content": "hi"}], stream=False
        )
        assert response.content == "收到"
        assert seen["async"]["stream"] is True
