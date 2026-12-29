# -*- coding: utf-8 -*-
"""模型错误分类单源。

retry / 健康检查 / 跨模型回退共用一套分类。回退资格（fallback_eligible）
的语义表单源在 neurova.llm.routing.error_policy（R1，2026-11-22 契约变更：
authentication 由「不回退」改「可回退」——多服务商各持独立 key 时换家能
真解决 key 失效；旧理由"换模型同样 401"只在单 provider 内成立）：
rate_limited（先原地重试）/ transient（含 408/409/423/425 网关态）/
model_not_found / authentication 可回退；bad_request / context_overflow /
content_safety / unknown 就此打住。

输入兼容 Exception 与字符串（multi_model_client 两种形态都有）。
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Optional, Union

#: 值得"再试一次"的 HTTP 状态（跨模型回退与同模型重试共用的底集）。
#: 2026-11-22（R1，对齐参照系 ad 语义）：纳入 408（请求超时）与
#: 409/423/425（冲突/锁定/太早——换一个服务商/渠道即可活的网关态）；
#: 旧集只认 429/5xx，这四类被误归 bad_request 就此打住。
RETRYABLE_STATUS_CODES = frozenset({429, 408, 409, 423, 425, 500, 502, 503, 504, 529})

ModelErrorKind = str

_AUTHENTICATION_MARKERS = (
    "invalid api key",
    "invalid_api_key",
    "unauthorized",
    "authentication",
    "api key not valid",
    "incorrect api key",
)
_NOT_FOUND_MARKERS = (
    "model not found",
    "model_not_found",
    "does not exist",
    "not exist",
    "decommissioned",
    "unsupported model",
    "不支持的模型",
    "模型不存在",
)
#: 网关把「模型在自家目录不存在」报成 400 + `Requested model X not supported`
#: （AMD 2026-12-17 实测）。这是模型级事实，不是请求参数错误：按 bad_request
#: 就此打住会让 auto failover 停在陈旧模型上，后续候选永远试不到。只匹配
#: "model ... not supported" 形态；`tools is not supported` 一类能力不匹配
#: 仍落 bad_request（不得放宽成可回退）。
_UNSUPPORTED_MODEL_RE = re.compile(
    r"(?:requested\s+)?model\s+[^\n]{0,200}?\s+(?:is\s+)?not\s+supported\b"
    r"|模型[^\n]{0,40}?(?:不支持|不存在|未开通|未开放)",
    re.IGNORECASE,
)
_RATE_LIMIT_MARKERS = ("rate limit", "too many requests", "rate_limit")
_TIMEOUT_MARKERS = ("timeout", "timed out")
_CONNECTION_MARKERS = ("connection error", "connection refused", "connection reset",
                       "peer closed", "network error", "getaddrinfo", "ssl:")
_CONTEXT_MARKERS = ("context length", "context_length", "maximum context",
                    "too many tokens", "context window")
_SAFETY_MARKERS = ("content policy", "content_policy", "content safety",
                   "safety_filter", "moderation")

_BILLING_CAP_MARKERS = (
    "insufficient balance", "insufficient_balance", "insufficient quota",
    "insufficient_quota", "insufficient credit", "insufficient credits",
    "insufficient funds", "balance is insufficient", "balance exhausted",
    "out of credit", "out of credits", "out of balance", "out of quota",
    "payment required", "billing_error", "billing error", "credits_required",
    "credits exhausted", "credits depleted", "run out of credits",
    "run out of credit", "please top up", "top-up required",
    "余额不足", "余额耗尽", "积分不足", "欠费", "请充值", "额度不足", "额度耗尽",
)
_CONCURRENT_MARKERS = (
    "too many concurrent", "concurrent requests quota", "concurrent request limit",
    "concurrency limit", "concurrent limit", "concurrent quota",
    "并发已达上限", "并发请求数已达上限", "并发上限",
)
_QUOTA_EXHAUSTED_MARKERS = (
    "account daily quota", "account quota", "account rate limit",
    "daily quota", "usage limit reached", "usage_limit_reached",
    "quota exhausted", "quota exceeded", "exceeded your current quota",
    "insufficient_quota", "spending limit", "spending-limit", "spend limit",
    "monthly spend limit", "monthly spending cap", "budget exceeded",
    "budget has been exceeded", "budget_exceeded",
    "free limit reached", "free-models-per-day", "free models per day",
    "tokens per day", "requests per day", "reached today's",
    "usage quota has been exhausted", "resource_exhausted",
    "使用上限", "用量上限", "额度已用完", "额度已耗尽", "配额已耗尽", "配额已用完",
    "限额将在", "已达到 5 小时", "已达到5小时",
)
_CN_TRANSIENT_CAP_MARKERS = ("每分钟", "并发", "速率", "频率")
_CAPACITY_MARKERS = (
    "overloaded", "service overloaded", "model capacity", "capacity exhausted",
    "capacity exceeded", "no capacity", "high demand", "peak load",
    " overloaded", "服务器过载", "模型容量不足",
)
_THROTTLE_MARKERS = (
    "per minute", "per second", "tpm", "rpm", "tokens per minute",
    "requests per minute", "rate limit exceeded", "too many tokens",
    "endpointtpm", "endpointrpm", "throttling",
    "速率", "频率过高", "过于频繁", "稍后重试", "稍后再试",
)
_ZERO_ALLOWANCE_RE = re.compile(r"x-ratelimit-limit-[a-z0-9-]+:\s*0(?![\d.])", re.I)


def errorHeaders(error) -> Optional[dict]:
    """提取异常上的 HTTP 响应头（小写键 dict，单一事实源）。

    读取顺序：异常自身归一后的 ``headers``（LLMError 包装保留）→ 异常
    ``response.headers``（openai SDK / httpx / aiohttp 形态）。接受 dict 或
    任意带 ``.items()`` 的映射（httpx.Headers 等），键统一小写；无可用头
    返回 None。
    """
    if error is None:
        return None
    for obj in (error, getattr(error, "response", None)):
        if obj is None:
            continue
        headers = getattr(obj, "headers", None)
        if headers is None:
            continue
        items = getattr(headers, "items", None)
        if callable(items):
            try:
                return {str(key).lower(): value for key, value in items()}
            except Exception:  # noqa: BLE001 — 异常头对象形态不确定，读不到按无头
                return None
        get = getattr(headers, "get", None)
        if callable(get):
            try:
                return {
                    k: get(k)
                    for k in (
                        "x-ratelimit-limit-req-minute",
                        "x-ratelimit-limit-requests",
                        "x-ratelimit-limit-tokens",
                    )
                }
            except Exception:  # noqa: BLE001
                return None
    return None


def _has_zero_allowance(error, message: str) -> bool:
    headers = errorHeaders(error)
    if headers:
        for key, value in headers.items():
            if str(key).lower().startswith("x-ratelimit-limit-") and str(value).strip() == "0":
                return True
    return _ZERO_ALLOWANCE_RE.search(message) is not None


def classify_rate_limit_reason(error, status: Optional[int], message: str) -> Optional[str]:
    """S0 限流子原因单源：quota/billing/concurrent/capacity/throttle。"""
    if _has_zero_allowance(error, message):
        return "quota_exhausted"
    if any(m in message for m in _BILLING_CAP_MARKERS):
        return "billing_cap"
    if status == 402:
        return "billing_cap"
    if any(m in message for m in _CONCURRENT_MARKERS):
        return "concurrent_cap"
    if any(m in message for m in _QUOTA_EXHAUSTED_MARKERS):
        if any(m in message for m in _CN_TRANSIENT_CAP_MARKERS) and "上限" in message and ("使用" in message or "用量" in message) and not any(m in message for m in ("额度已", "配额已", "余额不足", "限额将在")):
            return "concurrent_cap" if "并发" in message else "throttle"
        return "quota_exhausted"
    if any(m in message for m in _CAPACITY_MARKERS):
        return "capacity"
    if any(m in message for m in _THROTTLE_MARKERS):
        return "throttle"
    if status == 429:
        return "throttle"
    if status in (503, 529):
        return "capacity"
    return None





@dataclass(frozen=True)
class ModelErrorDecision:
    """稳定的模型错误策略结果。"""

    kind: ModelErrorKind
    status_code: Optional[int]
    retryable: bool
    fallback_eligible: bool
    rate_limit_reason: Optional[str] = None


def _extract_status_code(error: Union[BaseException, str]) -> Optional[int]:
    status = getattr(error, "status", None) or getattr(error, "status_code", None)
    if status is None:
        resp = getattr(error, "response", None)
        status = getattr(resp, "status_code", None)
    if status is None:
        text = str(error)
        # "Error code: 429" / "HTTP 503" / "status 400" / "429 -" 形态
        m = re.search(r"(?:error code[:\s]*|http[:\s]*|status[:\s]*)(\d{3})", text.lower())
        if m:
            return int(m.group(1))
        m = re.search(r"\b(\d{3})\s*-\s", text)
        if m:
            return int(m.group(1))
    try:
        return int(status)
    except (TypeError, ValueError):
        return None


def errorMetadata(error) -> dict:
    """提取 provider 异常可保留的归一化元数据（LLMError 包装单源）。

    ``status_code`` 沿用 ``_extract_status_code`` 口径（属性优先、缺省从错误
    文本识别）；``headers`` 为小写键响应头；``response`` 为原响应对象。
    """
    if error is None:
        return {"status_code": None, "headers": None, "response": None}
    return {
        "status_code": _extract_status_code(error),
        "headers": errorHeaders(error),
        "response": getattr(error, "response", None),
    }


def _mentions_code(message: str, code: int) -> bool:
    """裸状态码词匹配（保持旧 _classify_error 的 "429" in text 覆盖面，
    词边界防 14293 之类误命中）。"""
    return re.search(rf"\b{code}\b", message) is not None


def classify_model_error(error: Union[BaseException, str]) -> ModelErrorDecision:
    """分类错误并判定可否重试 / 跨模型回退。"""
    status = _extract_status_code(error)
    message = str(error).lower()
    rate_limit_reason = classify_rate_limit_reason(error, status, message)

    if rate_limit_reason == "concurrent_cap":
        kind = "rate_limited"
    elif rate_limit_reason in ("quota_exhausted", "billing_cap") and (status == 429 or status == 402 or _mentions_code(message, 429) or _mentions_code(message, 402)):
        kind = "rate_limited"
    elif (
        status in {401, 403}
        or _mentions_code(message, 401)
        or _mentions_code(message, 403)
        or any(m in message for m in _AUTHENTICATION_MARKERS)
    ):
        kind = "authentication"
    elif (
        status == 404
        or _mentions_code(message, 404)
        or any(m in message for m in _NOT_FOUND_MARKERS)
        or _UNSUPPORTED_MODEL_RE.search(message)
    ):
        kind = "model_not_found"
    elif status == 429 or _mentions_code(message, 429) or any(m in message for m in _RATE_LIMIT_MARKERS):
        kind = "rate_limited"
    elif (
        status in RETRYABLE_STATUS_CODES
        or isinstance(error, (ConnectionError, TimeoutError, asyncio.TimeoutError))
        or any(_mentions_code(message, c) for c in (500, 502, 503, 504, 529))
        or any(m in message for m in _TIMEOUT_MARKERS)
        or any(m in message for m in _CONNECTION_MARKERS)
    ):
        kind = "transient"
    elif any(m in message for m in _CONTEXT_MARKERS):
        kind = "context_overflow"
    elif any(m in message for m in _SAFETY_MARKERS):
        kind = "content_safety"
    elif status is not None and 400 <= status < 500:
        kind = "bad_request"
    else:
        kind = "unknown"

    retryable = kind in {"rate_limited", "transient"}
    if rate_limit_reason in ("quota_exhausted", "billing_cap"):
        # 配额墙/余额耗尽不会靠等待恢复：保留 rate_limited 粗粒度 kind 供存量
        # 消费方（控制台配额横幅等），但不得进入同模型等待重试循环；路由层由
        # ROTATE_CREDENTIAL 处理「先换凭据，再回退/失败」。
        retryable = False
    elif rate_limit_reason in ("throttle", "concurrent_cap", "capacity"):
        retryable = True
    # 回退资格语义表单源在 neurova.llm.routing.error_policy（R1）；此处延迟
    # 导入（打破包初始化环），保证两条消费路径读到同一张表（教义第 6 条）。
    from neurova.llm.routing.error_policy import FALLBACK_ELIGIBLE_KINDS

    fallback_eligible = kind in FALLBACK_ELIGIBLE_KINDS
    return ModelErrorDecision(
        kind=kind,
        status_code=status,
        retryable=retryable,
        fallback_eligible=fallback_eligible,
        rate_limit_reason=rate_limit_reason,
    )


#: 配对非法的 provider 400 特征串（工具轮进视图的**唯一硬失败信号**，工单 §11.5）。
#: 网关措辞不一，故按"同时点出 tool_calls 与响应关系"判定，不匹配单个词。
_PAIRING_REJECT_MARKERS = (
    "must be followed by tool messages",
    "tool_call_id",
    "tool_calls",
)


def toolPairingRejectReason(error: Union[BaseException, str]) -> Optional[str]:
    """判定一个 provider 错误是否为**工具轮配对非法**导致的 400；是则返回点名串。

    为什么单独一个判定：灰度期"provider 400 必须归零"是本能力的唯一硬判据，
    而 400 的成因很多（未知字段、参数越界、内容策略……）。把全部 400 计进去，
    判据会被无关错误顶红；只判"400 且两处特征同时在场"，才叫咬合。
    非 400 一律返回 `None`（429/5xx 与配对无关）。
    """
    decision = classify_model_error(error)
    if decision.status_code != 400 and decision.kind != "bad_request":
        return None
    message = str(error).lower()
    hits = [m for m in _PAIRING_REJECT_MARKERS if m in message]
    if len(hits) < 2:
        return None
    return "ToolPairingReject"


def is_retryable_same_model(error: Union[BaseException, str]) -> bool:
    """同一模型是否值得重试。"""
    return classify_model_error(error).retryable


def is_fallback_eligible(error: Union[BaseException, str]) -> bool:
    """是否允许尝试下一个配置模型。"""
    return classify_model_error(error).fallback_eligible
