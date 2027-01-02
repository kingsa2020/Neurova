# -*- coding: utf-8 -*-
"""Provider 接入边界与免 Key 策略（单一事实源）。

收口三件被管理面、端点与发现链路共同消费的口径：
- 免 API Key 服务商判定（运行面凭证要求、发现面放行、可建客户端条件）；
- provider base_url 出网边界（委托全仓 url_guard）；
- 模型发现失败的 error_kind 细分。
"""
from __future__ import annotations

import asyncio
from typing import Any

# 免 API Key 的服务商（本地免鉴权服务 + 免 key 免费网关）：发现、可联通标记、
# 运行面客户端构造统一放行。id 覆盖前端本地种子 lm-studio 这一存量形态。
KEYLESS_PROVIDER_IDS: frozenset = frozenset(
    {"opencode", "kilo-code", "lm-studio", "lm_studio", "ollama"}
)
KEYLESS_PROVIDER_TYPES: frozenset = frozenset(
    {"ollama", "lm_studio", "opencode", "kilo"}
)

# 仅模型发现可免 key 的服务商：openrouter 的 /models 是公开端点；
# openai 常指向免 key OpenAI 兼容网关。运行面仍需 key。
PUBLIC_MODELS_DISCOVERY_PROVIDER_IDS: frozenset = frozenset({"openrouter", "openai"})
NO_API_REQUIRED_PROVIDER_IDS: frozenset = (
    KEYLESS_PROVIDER_IDS | PUBLIC_MODELS_DISCOVERY_PROVIDER_IDS
)


def providerRequiresApiKey(provider: Any) -> bool:
    """该服务商运行面/配置面是否要求 API Key（全仓单一事实源）。

    免 key：本地服务（ollama / lm_studio）与免 key 免费网关（opencode / kilo-code）。
    openrouter / openai 仅发现模型可走公开端点，运行面仍需 key。
    """
    providerType = str(getattr(provider, "provider", "") or "").strip().lower()
    if providerType in KEYLESS_PROVIDER_TYPES:
        return False
    providerId = str(getattr(provider, "id", "") or "").strip().lower()
    return providerId not in KEYLESS_PROVIDER_IDS


def providerAllowsKeylessDiscovery(provider: Any) -> bool:
    """发现/连通预检是否允许无 key 触达上游（公开模型端点为例外）。"""
    if not providerRequiresApiKey(provider):
        return True
    providerId = str(getattr(provider, "id", "") or "").strip().lower()
    return providerId in PUBLIC_MODELS_DISCOVERY_PROVIDER_IDS


def providerCanBuildClient(provider: Any) -> bool:
    """服务商是否具备运行面建客户端的凭证条件（与 providerRequiresApiKey 同源）。"""
    return bool(getattr(provider, "api_key", None)) or not providerRequiresApiKey(provider)


def _classify_discovery_error_kind(exc: BaseException) -> str:
    """B1-1：发现失败 error_kind 细分。

    在 normalize_provider_error 五类之上细分：超时独立于网络（timeout）、
    403 独立于 401（authorization）。返回值 ∈ authentication / authorization /
    timeout / network / invalid_response / unsupported / provider_unavailable /
    configuration / rate_limited / provider_not_found。
    """
    from neurova.llm.providers.error_mapping import normalize_provider_error

    normalized = normalize_provider_error(exc)
    kind_map = {
        "auth_failed": "authentication",
        "connection_failed": "network",
        "service_unavailable": "provider_unavailable",
        "rate_limited": "rate_limited",
        "bad_request": "invalid_response",
        "timeout": "timeout",
    }
    kind = kind_map.get(normalized.category.value, "provider_unavailable")
    text = str(exc).lower()
    if kind == "authentication" and ("403" in text or "forbidden" in text):
        return "authorization"
    if kind == "network" and (
        "timeout" in text
        or "timed out" in text
        or isinstance(exc, (TimeoutError, asyncio.TimeoutError))
    ):
        return "timeout"
    return kind


def assertProviderBaseUrlAllowed(baseUrl: str) -> None:
    """A09-01：provider `base_url` 出网边界（与全仓 url_guard 单源）。

    空串放行（沿用实现默认地址）；http/https 公网地址放行；内网/回环/云元数据
    被拒；可信主机经 `NEUROVA_SSRF_ALLOWLIST` 放行。调用面：创建/更新端点与
    每次出站 fetch 前复检（防 DNS 重绑定）。
    """
    url = str(baseUrl or "").strip()
    if not url:
        return
    from neurova.security.url_guard import assert_public_url

    assert_public_url(url)
