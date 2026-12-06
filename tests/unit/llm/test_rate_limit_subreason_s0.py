# -*- coding: utf-8 -*-
"""S0（凭据池方案 §3）：限流子原因单源分类 + 路由四态。

契约：429/402/403 按正文细分节流 / 并发上限 / 容量 / 配额耗尽 / 账单墙，
路由表与流内归一读同一分类结论（消除双源漂移）。

- throttle / concurrent_cap → RETRY_SAME（同凭据退避）
- quota_exhausted / billing_cap → ROTATE_CREDENTIAL（封禁换同模型凭据）
- capacity → RETRY_SAME（带抖动退避；S0 阶段先同凭据）
- 其余 4xx → STOP；裸 428 → STOP（D4 默认，不纳入裸码）
"""
from __future__ import annotations

import pytest

from neurova.llm.model_error_policy import classify_model_error
from neurova.llm.providers.error_mapping import ErrorCategory, normalize_provider_error
from neurova.llm.routing.error_policy import RouteDecision, decideRoute


class _HttpLike(Exception):
    def __init__(self, message: str, status_code: int):
        super().__init__(message)
        self.status_code = status_code


def _err(message: str, status: int) -> _HttpLike:
    return _HttpLike(message, status)


DRIFT_CASES = [
    # (label, error, 期望子原因, 期望路由, 期望归一类目)
    ("403 concurrent quota", _err("Online prediction concurrent requests quota exceeded", 403),
     "concurrent_cap", RouteDecision.RETRY_SAME, ErrorCategory.RATE_LIMIT),
    ("429 concurrent", _err("Too many concurrent requests", 429),
     "concurrent_cap", RouteDecision.RETRY_SAME, ErrorCategory.RATE_LIMIT),
    ("429 insufficient_quota", _err("insufficient_quota", 429),
     "billing_cap", RouteDecision.ROTATE_CREDENTIAL, ErrorCategory.INSUFFICIENT_BALANCE),
    ("402 insufficient balance", _err("Insufficient Balance", 402),
     "billing_cap", RouteDecision.ROTATE_CREDENTIAL, ErrorCategory.INSUFFICIENT_BALANCE),
]


class TestSubReasonClassification:
    @pytest.mark.parametrize(("label", "error", "subreason", "decision", "category"), DRIFT_CASES,
                             ids=[c[0] for c in DRIFT_CASES])
    def test_drift_cases_converge(self, label, error, subreason, decision, category):
        d = classify_model_error(error)
        assert d.rate_limit_reason == subreason, label
        assert decideRoute(error) is decision, label
        assert normalize_provider_error(error).category is category, label

    def test_throttle_per_minute(self):
        e = _err("Rate limit exceeded per minute", 429)
        d = classify_model_error(e)
        assert d.rate_limit_reason == "throttle"
        assert d.kind == "rate_limited"
        assert decideRoute(e) is RouteDecision.RETRY_SAME

    def test_throttle_tpm_rolling_window(self):
        e = _err("TPM exceeded", 429)
        d = classify_model_error(e)
        assert d.rate_limit_reason == "throttle"
        assert decideRoute(e) is RouteDecision.RETRY_SAME

    def test_quota_exhausted_account_daily(self):
        e = _err("You have reached your account daily quota", 429)
        d = classify_model_error(e)
        assert d.rate_limit_reason == "quota_exhausted"
        assert decideRoute(e) is RouteDecision.ROTATE_CREDENTIAL

    def test_capacity_overloaded(self):
        e = _err("Service overloaded", 503)
        d = classify_model_error(e)
        assert d.rate_limit_reason == "capacity"
        # capacity 路由语义与 transient 5xx 同族：同凭据退避后可 FALLBACK
        assert decideRoute(e) is RouteDecision.FALLBACK

    def test_billing_cap_429_balance_text(self):
        e = _err("Insufficient Balance", 429)
        d = classify_model_error(e)
        assert d.rate_limit_reason == "billing_cap"
        assert decideRoute(e) is RouteDecision.ROTATE_CREDENTIAL
        assert normalize_provider_error(e).category is ErrorCategory.INSUFFICIENT_BALANCE

    def test_bare_428_stop(self):
        e = _err("428 Precondition Required", 428)
        d = classify_model_error(e)
        assert d.rate_limit_reason is None
        assert decideRoute(e) is RouteDecision.STOP

    def test_428_with_concurrent_text_is_concurrent_cap(self):
        e = _err("Too many concurrent requests", 428)
        d = classify_model_error(e)
        assert d.rate_limit_reason == "concurrent_cap"
        assert decideRoute(e) is RouteDecision.RETRY_SAME

    def test_non_limit_errors_have_no_subreason(self):
        for err in (
            "Error code: 401 - invalid api key",
            "Error code: 400 - invalid parameter temperature",
            "This model's maximum context length is 8192 tokens",
            "Request timed out after 60s",
        ):
            assert classify_model_error(err).rate_limit_reason is None, err

    def test_zero_allowance_header_is_quota_exhausted(self):
        """x-ratelimit-limit-*: 0 → 配额墙（无配额），不得当节流等待。"""
        e = _HttpLike("429 Too Many Requests (x-ratelimit-limit-req-minute: 0)", 429)
        e.headers = {"x-ratelimit-limit-req-minute": "0"}
        d = classify_model_error(e)
        assert d.rate_limit_reason == "quota_exhausted"


class TestExistingKindsPreserved:
    """S0 约束：粗粒度 kind 语义不回退（存量消费方依赖）。"""

    def test_rate_limited_kind_kept_for_429_family(self):
        for msg, status in (
            ("Too many concurrent requests", 429),
            ("You have reached your account daily quota", 429),
            ("Rate limit exceeded per minute", 429),
        ):
            assert classify_model_error(_err(msg, status)).kind == "rate_limited", msg

    def test_auth_401_403_plain_still_fallback(self):
        assert decideRoute("Error code: 401 - invalid api key") is RouteDecision.FALLBACK
        assert decideRoute(_err("Error code: 403 - forbidden", 403)) is RouteDecision.FALLBACK

    def test_context_overflow_still_stop(self):
        assert decideRoute("This model's maximum context length is 8192 tokens") is RouteDecision.STOP

    def test_unknown_still_stop(self):
        assert decideRoute("something weird happened") is RouteDecision.STOP
