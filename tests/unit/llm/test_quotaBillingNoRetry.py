# -*- coding: utf-8 -*-
"""P2-2：402/配额耗尽不得被判为可重试并进入 429 等待循环。

锁定契约：
1. classify_model_error 对 quota_exhausted/billing_cap 保持粗粒度 kind=rate_limited
   （存量消费方依赖），但 retryable=False、is_retryable_same_model=False；
   路由仍为 ROTATE_CREDENTIAL（先换同模型凭据，再回退/失败）。
2. 非流式 chat：配额/余额耗尽换凭据无果后不得进入同模型 20s 等待重试循环，
   立即回退下一候选或诚实失败；即使 envelope 未带 rate_limit_reason，也能从
   错误文本识别配额类并跳过等待。
3. 内层 per-provider 快速重试同样不重试配额/余额耗尽（与 model_error_policy 同源）。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from neurova.llm.model_error_policy import (
    classify_model_error,
    is_retryable_same_model,
)
from neurova.llm.multi_model_client import MultiModelLLMClient
from neurova.llm.routing.error_policy import (
    RouteDecision,
    decideRoute,
    is_fallback_eligible,
)

QUOTA_CASES = [
    ("402 balance", "Error code: 402 - Insufficient Balance", "billing_cap"),
    ("429 insufficient_quota", "Error code: 429 - insufficient_quota", "billing_cap"),
    (
        "429 account daily quota",
        "Error code: 429 - You have reached your account daily quota",
        "quota_exhausted",
    ),
]


class _HttpLike(Exception):
    def __init__(self, message: str, status_code: int, headers=None):
        super().__init__(message)
        self.status_code = status_code
        self.headers = headers or {}


class TestQuotaBillingNotRetryable:
    @pytest.mark.parametrize(("label", "message", "subreason"), QUOTA_CASES)
    def testQuotaBillingDecisionIsNotRetryable(self, label, message, subreason):
        decision = classify_model_error(message)

        assert decision.kind == "rate_limited", label
        assert decision.rate_limit_reason == subreason, label
        assert decision.retryable is False, label
        assert is_retryable_same_model(message) is False, label
        assert decideRoute(message) is RouteDecision.ROTATE_CREDENTIAL, label
        assert is_fallback_eligible(message) is True, label

    def testZeroAllowanceHeaderIsQuotaNotRetryable(self):
        err = _HttpLike(
            "429 Too Many Requests",
            429,
            headers={"x-ratelimit-limit-req-minute": "0"},
        )
        decision = classify_model_error(err)
        assert decision.rate_limit_reason == "quota_exhausted"
        assert decision.retryable is False
        assert decideRoute(err) is RouteDecision.ROTATE_CREDENTIAL

    def testThrottle429StillRetryable(self):
        decision = classify_model_error("Error code: 429 - Too Many Requests")
        assert decision.kind == "rate_limited"
        assert decision.rate_limit_reason == "throttle"
        assert decision.retryable is True


def _fake_client(model: str, provider_id: str) -> SimpleNamespace:
    return SimpleNamespace(
        client=object(),
        model=model,
        provider=SimpleNamespace(id=provider_id, credentials=[]),
        increment_request=MagicMock(),
    )


def _make_chat_mmc(client, failover_chain=None) -> MultiModelLLMClient:
    mmc = MultiModelLLMClient.__new__(MultiModelLLMClient)
    mmc._clients = {"dummy-a": object(), "dummy-b": object()}
    mmc._get_client_for_request = lambda model=None, provider_id=None: client
    chain = list(failover_chain or [])

    def _next(failed_client, excluded=None):
        return chain.pop(0) if chain else None

    mmc._next_failover_client = _next
    mmc._sleeps = []

    async def _fake_sleep(seconds):
        mmc._sleeps.append(seconds)

    mmc._sleep_for_retry = _fake_sleep
    return mmc


class TestChatSkipsQuotaWaitLoop:
    @pytest.mark.parametrize(("label", "error", "reason"), QUOTA_CASES)
    def testPinnedQuotaFailureFailsFastWithoutWaiting(self, label, error, reason):
        calls = []

        async def fakeAttempt(client, messages, **kwargs):
            calls.append(client.model)
            return {
                "success": False,
                "error": error,
                "model": client.model,
                "provider": client.provider.id,
                "rate_limit_reason": reason,
            }

        mmc = _make_chat_mmc(_fake_client("model-a", "p1"))
        mmc._chat_single_attempt = fakeAttempt
        result = asyncio.run(
            mmc.chat([{"role": "user", "content": "hi"}], provider_id="p1"),
        )

        assert result.get("success") is False, label
        assert calls == ["model-a"], label
        assert mmc._sleeps == [], f"{label}: 配额/余额耗尽不得进入 429 等待"

    @pytest.mark.parametrize(("label", "error", "_reason"), QUOTA_CASES)
    def testQuotaDetectedFromErrorTextWhenEnvelopeOmitsReason(self, label, error, _reason):
        calls = []

        async def fakeAttempt(client, messages, **kwargs):
            calls.append(client.model)
            return {"success": False, "error": error, "model": client.model, "provider": "p1"}

        mmc = _make_chat_mmc(_fake_client("model-a", "p1"))
        mmc._chat_single_attempt = fakeAttempt
        result = asyncio.run(
            mmc.chat([{"role": "user", "content": "hi"}], provider_id="p1"),
        )

        assert result.get("success") is False, label
        assert calls == ["model-a"], label
        assert mmc._sleeps == [], f"{label}: 文本可识别的配额耗尽也不得等待"

    def testQuotaFailureImmediatelyFailsOverToNextCandidate(self):
        calls = []

        async def fakeAttempt(client, messages, **kwargs):
            calls.append(client.model)
            if client.model == "model-a":
                return {
                    "success": False,
                    "error": "Error code: 402 - Insufficient Balance",
                    "model": client.model,
                    "provider": client.provider.id,
                    "rate_limit_reason": "billing_cap",
                }
            return {
                "success": True,
                "response": "ok",
                "model": client.model,
                "provider": client.provider.id,
            }

        mmc = _make_chat_mmc(
            _fake_client("model-a", "p1"),
            failover_chain=[_fake_client("model-b", "p2")],
        )
        mmc._chat_single_attempt = fakeAttempt
        result = asyncio.run(mmc.chat([{"role": "user", "content": "hi"}]))

        assert result.get("success") is True
        assert calls == ["model-a", "model-b"]
        assert mmc._sleeps == []


class TestInnerRetrySkipsQuotaBilling:
    def testChatWithRetryDoesNotRetryQuotaError(self):
        from neurova.llm_client import LLMRateLimitError

        calls = []

        class _Inner:
            def chat(self, messages, **kwargs):
                calls.append(1)
                raise LLMRateLimitError(
                    "Error code: 429 - You have reached your account daily quota",
                )

        client = SimpleNamespace(
            client=_Inner(),
            model="quota-model",
            provider=SimpleNamespace(id="p-quota", credentials=[]),
            increment_request=MagicMock(),
        )
        mmc = MultiModelLLMClient.__new__(MultiModelLLMClient)
        mmc._retry_guards_inst = {}

        with pytest.raises(LLMRateLimitError):
            asyncio.run(mmc._chat_with_retry(client, [{"role": "user", "content": "hi"}]))

        assert len(calls) == 1, "配额/余额耗尽不得走内层 3 次快速重试"
