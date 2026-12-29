# -*- coding: utf-8 -*-
"""P2-3：LLM 错误包装保留原异常状态码与响应头，下游能拿到服务端 Retry-After。

锁定契约：
1. ``LLMClient._wrap_llm_error`` 把 provider 原异常包装为五类标准 LLMError 时，
   必须保留 ``status_code`` / ``headers``（小写键）/ ``response`` / ``cause``——
   包装后下游仍能读到真实状态码与响应头（含 Retry-After、x-ratelimit-limit-*）。
2. 下游 Retry-After 读取收口到单源 ``retryAfterFromError``：流式 429 等待用
   服务端值、非流式 429 暂停用服务端值、配额凭据封禁的 timed/截止时间按服务端值。
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest

from neurova.llm_client import (
    LLMClient,
    LLMConnectionError,
    LLMRateLimitError,
    LLMResponse,
    LLMServiceUnavailableError,
)
from neurova.llm.model_error_policy import classify_model_error
from neurova.llm.model_rate_limiter import (
    get_shared_limiter,
    reset_shared_limiter,
)
from neurova.llm.multi_model_client import MultiModelLLMClient

pytest.importorskip("openai")


def _sdk_error(cls, status: int, headers=None, message: str | None = None):
    """构造带真实 httpx.Response 的 openai SDK 异常。"""
    request = httpx.Request("POST", "https://api.example.com/v1/chat/completions")
    response = httpx.Response(
        status,
        headers=headers or {},
        request=request,
    )
    return cls(message or f"Error code: {status} - Too Many Requests", response=response, body=None)


class _RawHttpError(Exception):
    """非 SDK 自定义异常：仅带 status_code/headers 属性（httpx/litellm 风格）。"""

    def __init__(self, message: str, status_code: int, headers=None):
        super().__init__(message)
        self.status_code = status_code
        self.headers = headers or {}


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    reset_shared_limiter()
    inst = MultiModelLLMClient._instance
    if inst is not None and hasattr(inst, "_retry_guards_inst"):
        inst._retry_guards_inst = {}
    for key in (
        "NEUROVA_LLM_429_MAX_RETRIES",
        "NEUROVA_LLM_429_RETRY_INTERVAL",
        "NEUROVA_LLM_429_WAIT_CAP",
        "NEUROVA_LLM_MAX_SWITCHES",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr("neurova.core.metrics.get_metrics", lambda: MagicMock())
    monkeypatch.setattr("neurova.core.identity_context.get_request_user_id", lambda: None)
    yield
    reset_shared_limiter()


class TestWrapPreservesHttpMetadata:
    def testRateLimitResponseHeadersRetained(self):
        from openai import RateLimitError

        raw = _sdk_error(RateLimitError, 429, headers={"retry-after": "7"})
        wrapped = LLMClient._wrap_llm_error(raw)

        assert isinstance(wrapped, LLMRateLimitError)
        assert wrapped.status_code == 429
        assert wrapped.headers.get("retry-after") == "7"
        assert wrapped.response is raw.response
        assert wrapped.cause is raw
        assert classify_model_error(wrapped).status_code == 429

    def testAuthErrorStatusPreserved(self):
        from openai import AuthenticationError

        raw = _sdk_error(AuthenticationError, 401, message="Error code: 401 - Invalid API key")
        wrapped = LLMClient._wrap_llm_error(raw)

        assert wrapped.status_code == 401
        assert classify_model_error(wrapped).kind == "authentication"

    def testCaseInsensitiveHeadersNormalized(self):
        from neurova.llm.model_rate_limiter import retryAfterFromError

        raw = _RawHttpError(
            "429 Too Many Requests",
            429,
            headers={"Retry-After": "12", "X-RateLimit-Limit-Tokens": "0"},
        )
        wrapped = LLMClient._wrap_llm_error(raw)

        assert isinstance(wrapped, LLMRateLimitError)
        assert wrapped.status_code == 429
        assert wrapped.headers["retry-after"] == "12"
        assert wrapped.headers["x-ratelimit-limit-tokens"] == "0"
        assert retryAfterFromError(wrapped) == 12.0

    def testZeroAllowanceHeaderSurvivesWrapping(self):
        from openai import RateLimitError

        raw = _sdk_error(
            RateLimitError,
            429,
            headers={
                "retry-after": "30",
                "x-ratelimit-limit-tokens": "0",
            },
        )
        wrapped = LLMClient._wrap_llm_error(raw)
        decision = classify_model_error(wrapped)

        assert decision.rate_limit_reason == "quota_exhausted"
        assert decision.retryable is False

    def testConnectionErrorStillWrapsWithoutHttpMetadata(self):
        raw = ConnectionResetError("connection reset by peer")
        wrapped = LLMClient._wrap_llm_error(raw)

        assert isinstance(wrapped, LLMConnectionError)
        assert wrapped.status_code is None
        assert wrapped.headers is None

    def testServiceUnavailableResponsePreserved(self):
        from openai import APIStatusError

        raw = _sdk_error(APIStatusError, 503, headers={"retry-after": "20"})
        wrapped = LLMClient._wrap_llm_error(raw)

        assert isinstance(wrapped, LLMServiceUnavailableError)
        assert wrapped.status_code == 503
        assert wrapped.headers.get("retry-after") == "20"


class TestRetryAfterFromErrorSingleSource:
    def testReadsRawResponseHeaders(self):
        from neurova.llm.model_rate_limiter import retryAfterFromError

        raw = SimpleNamespace(response=SimpleNamespace(headers={"Retry-After": "9"}))
        assert retryAfterFromError(raw) == 9.0

    def testReadsWrappedMetadataHeaders(self):
        from openai import RateLimitError
        from neurova.llm.model_rate_limiter import retryAfterFromError

        wrapped = _wrapped_rate_limit({"retry-after": "7"})
        assert retryAfterFromError(wrapped) == 7.0

    def testMissingHeaderReturnsNone(self):
        from neurova.llm.model_rate_limiter import retryAfterFromError

        assert retryAfterFromError(RuntimeError("boom")) is None


def _wrapped_rate_limit(headers: dict):
    from openai import RateLimitError

    raw = _sdk_error(RateLimitError, 429, headers=headers)
    return LLMClient._wrap_llm_error(raw)


def _chunk(text: str):
    return SimpleNamespace(
        content=text,
        reasoning_content=None,
        usage=None,
        tool_calls=None,
        finish_reason=None,
    )


class _ScriptedStream:
    """按脚本出牌的内层异步流（chat_stream_async）。"""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    async def chat_stream_async(self, messages, **kwargs):
        self.calls.append(1)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        for piece in item:
            yield piece


def _stream_client(inner, model, provider="p1"):
    return SimpleNamespace(
        client=inner,
        model=model,
        provider=SimpleNamespace(id=provider),
        increment_request=MagicMock(),
    )


async def _collect(agen):
    return [c async for c in agen]


def _make_stream_mmc(client):
    mmc = MultiModelLLMClient.__new__(MultiModelLLMClient)
    mmc._get_client_for_request = lambda model=None, provider_id=None: client
    mmc._next_failover_client = lambda failed_model, excluded=None: None
    mmc._sleeps = []

    async def _fake_sleep(seconds):
        mmc._sleeps.append(seconds)

    mmc._sleep_for_retry = _fake_sleep
    return mmc


class TestDownstreamUsesWrappedRetryAfter:
    @pytest.mark.asyncio
    async def testStreamWaitHonorsWrappedRetryAfter(self):
        wrapped = _wrapped_rate_limit({"retry-after": "7"})
        inner = _ScriptedStream([wrapped, [_chunk("ok")]])
        mmc = _make_stream_mmc(_stream_client(inner, "model-a"))

        items = await _collect(mmc.chat_stream([{"role": "user", "content": "hi"}]))

        chunks = [c for c in items if not isinstance(c, dict)]
        assert [c.content for c in chunks] == ["ok"]
        assert mmc._sleeps == [7.0], "流式 429 等待必须采用包装异常保留的 Retry-After"

    @pytest.mark.asyncio
    async def testNonStreamPauseHonorsWrappedRetryAfter(self, monkeypatch):
        wrapped = _wrapped_rate_limit({"retry-after": "7"})
        mmc = MultiModelLLMClient.__new__(MultiModelLLMClient)

        async def _raise(*args, **kwargs):
            raise wrapped

        mmc._chat_with_retry = _raise
        mmc._mark_provider_health = lambda *a, **k: None
        mmc._notePairingReject = lambda e: None
        mmc._archiveRequestAttempt = lambda **kw: None
        client = SimpleNamespace(
            client=object(),
            model="model-x",
            provider=SimpleNamespace(id="px"),
            credential_id="",
            increment_request=MagicMock(),
        )
        monkeypatch.setattr("neurova.llm.model_rate_limiter.random.uniform", lambda a, b: 0.0)

        result = await mmc._chat_single_attempt(client, [{"role": "user", "content": "hi"}])

        assert result["success"] is False
        remaining = get_shared_limiter().pause_remaining("model-x")
        assert 6.0 <= remaining <= 8.0, (
            f"非流式 429 暂停必须采用包装异常保留的 Retry-After=7s，实际 {remaining:.1f}s"
        )

    def testQuotaBlockUsesWrappedHeadersAndRetryAfter(self, monkeypatch):
        wrapped = _wrapped_rate_limit(
            {"x-ratelimit-limit-tokens": "0", "retry-after": "45"},
        )
        captured = {}
        fake_store = SimpleNamespace(
            markBlocked=lambda *a, **kw: captured.update({"args": a, "kwargs": kw})
        )
        monkeypatch.setattr(
            "neurova.llm.credentials.blocks.get_shared_block_store",
            lambda: fake_store,
        )
        client = SimpleNamespace(
            provider=SimpleNamespace(id="p1"),
            model="model-q",
            credential_id="cred-1",
        )
        mmc = MultiModelLLMClient.__new__(MultiModelLLMClient)

        reason = mmc._block_credential_for_quota(client, wrapped)

        assert reason == "quota_exhausted"
        assert captured["args"] == ("p1", "cred-1", "")
        assert captured["kwargs"]["timed"] is True
        until_ms = captured["kwargs"]["blocked_until_ms"]
        delta_ms = until_ms - int(time.time() * 1000)
        assert 40000 <= delta_ms <= 48000, (
            f"凭据封禁截止必须按服务端 Retry-After=45s，实际余量 {delta_ms}ms"
        )
