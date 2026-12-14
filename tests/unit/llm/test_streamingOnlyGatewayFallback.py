# -*- coding: utf-8 -*-
"""流式专用网关的非流式兼容：400 streaming_required → 收集流式分片回一条响应。

事故出处（2026-12-14）：openference 的 DeepSeek 模型只接受 stream=true；
非流式 chat 直接 400 "Streaming is required"，而 preflight/review/guardrail
等非流式调用点因此全部失败。网关能力差异应在客户端边界吸收，而不是让每个
调用方各写一份流式聚合。
"""

import pytest
from types import SimpleNamespace

from neurova.llm import multi_model_client as mmc
from neurova.llm.multi_model_client import ModelClient, MultiModelLLMClient
from neurova.llm_client import LLMResponse

STREAMING_400 = (
    "Error code: 400 - {'error': {'message': \"Streaming is required for this "
    "endpoint. Please enable streaming in your request (set 'stream: true').\", "
    "'type': 'invalid_request_error', 'code': 'streaming_required'}}"
)


def _provider():
    return SimpleNamespace(id="openference", name="openference")


def _chunk(content="", usage=None, tool_calls=None, finish=None, model="DeepSeek-V4.1-Flash-1017-Free"):
    return SimpleNamespace(
        content=content,
        reasoning_content=None,
        usage=usage,
        tool_calls=tool_calls,
        finish_reason=finish,
        model=model,
    )


class _StreamingOnlyRaw:
    async def chat(self, messages, **kwargs):
        raise RuntimeError(STREAMING_400)

    async def chat_stream_async(self, messages, **kwargs):
        yield _chunk("收")
        yield _chunk("到", usage={"total_tokens": 3}, finish="stop")


class TestChatOrCollectStream:
    @pytest.mark.asyncio
    async def test_streamingOnlyGatewayFallsBackToCollectedStream(self):
        client = ModelClient(_StreamingOnlyRaw(), _provider(), "DeepSeek-V4.1-Flash-1017-Free")
        response = await client.chatOrCollectStream([{"role": "user", "content": "hi"}])
        assert isinstance(response, LLMResponse)
        assert response.content == "收到"
        assert response.usage.get("total_tokens") == 3
        assert response.finish_reason == "stop"

    @pytest.mark.asyncio
    async def test_normalNonStreamingResponseIsUntouched(self):
        class _ChatOnly:
            def chat(self, messages, **kwargs):
                return LLMResponse(content="ok", model="m")

            async def chat_stream_async(self, messages, **kwargs):
                raise AssertionError("非流式成功时不得进入流式路径")

        client = ModelClient(_ChatOnly(), _provider(), "m")
        response = await client.chatOrCollectStream([{"role": "user", "content": "hi"}])
        assert response.content == "ok"

    @pytest.mark.asyncio
    async def test_unrelatedErrorStillPropagates(self):
        class _Broken:
            async def chat(self, messages, **kwargs):
                raise RuntimeError("401 invalid api key")

        client = ModelClient(_Broken(), _provider(), "m")
        with pytest.raises(RuntimeError, match="401"):
            await client.chatOrCollectStream([{"role": "user", "content": "hi"}])

    @pytest.mark.asyncio
    async def test_streamedToolCallFragmentsAreMerged(self):
        class _ToolStream:
            async def chat(self, messages, **kwargs):
                raise RuntimeError(STREAMING_400)

            async def chat_stream_async(self, messages, **kwargs):
                yield _chunk(
                    tool_calls=[
                        {
                            "id": "call_1",
                            "type": "function",
                            "index": 0,
                            "function": {"name": "get_datetime", "arguments": "{"},
                        }
                    ]
                )
                yield _chunk(
                    tool_calls=[
                        {
                            "id": None,
                            "type": None,
                            "index": 0,
                            "function": {"name": None, "arguments": '"tz":"UTC"}'},
                        }
                    ],
                    finish="tool_calls",
                )

        client = ModelClient(_ToolStream(), _provider(), "m")
        response = await client.chatOrCollectStream([{"role": "user", "content": "hi"}])
        assert response.tool_calls == [
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": "get_datetime", "arguments": '{"tz":"UTC"}'},
            }
        ]


class TestRetryInnerWiring:
    @pytest.mark.asyncio
    async def test_retryInnerUsesChatOrCollectStream(self, monkeypatch):
        calls = []

        class _Client:
            async def chatOrCollectStream(self, messages, **kwargs):
                calls.append((messages, kwargs))
                return LLMResponse(content="wired", model="m")

        monkeypatch.setattr(mmc, "with_retry_and_circuit_breaker", lambda **kw: (lambda fn: fn))
        client = MultiModelLLMClient.__new__(MultiModelLLMClient)
        monkeypatch.setattr(client, "_get_retry_guard", lambda raw: (object(), object()))
        monkeypatch.setattr(client, "_ensureBudgetAllowed", lambda raw: None)

        result = await client._chatWithRetryInner(_Client(), [{"role": "user", "content": "hi"}])
        assert result.content == "wired"
        assert len(calls) == 1
