# -*- coding: utf-8 -*-
"""Provider 高级配置（P1-3）——认证方式 / 自定义请求头 / 生成参数的唯一事实源。

背景：前端「进阶配置」长期把 ``auth_method``、自定义 ``headers`` 与生成参数
混在 ``PUT /providers/{id}`` 的 ``config`` 字典里下发并在本地回填，但后端从未
接收、存储与消费（假保存）。本模块集中三件会被多处消费的口径，避免
provider_manager / endpoint / 各协议客户端各写一份：

- 认证方式校验与协议默认值（``bearer`` 走 ``Authorization: Bearer``，
  ``api_key`` 走协议原生 API Key 头；未显式配置时 anthropic/gemini 维持
  ``api_key``、其余维持 ``bearer``，与存量行为一致）；
- 自定义请求头校验（键值必须为字符串，空键拒绝）；
- ``UpdateProviderRequest.config`` 混合容器的拆分规则（``add_model*`` 是
  指令，``auth_method``/``headers`` 是正式字段，其余键是生成参数）。

纯标准库、无重依赖，可被端点/管理器/客户端安全导入。
"""
from __future__ import annotations

from typing import Any, Dict, Optional

VALID_AUTH_METHODS = ("bearer", "api_key")

# 协议默认走原生 API Key 头的服务商族（与存量客户端行为一致）
_API_KEY_HEADER_PROTOCOLS = frozenset(
    {"anthropic", "google", "gemini", "google-vertex", "google-cn"}
)

_CONTROL_CONFIG_KEYS = ("add_model", "add_model_name")


def normalizeAuthMethod(value: Any) -> Optional[str]:
    """校验 auth_method；None/空串=未配置（返回 None）。非法值抛出 ValueError。"""
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text:
        return None
    if text not in VALID_AUTH_METHODS:
        raise ValueError(
            f"auth_method 非法: {value!r}; 可用值 = {'/'.join(VALID_AUTH_METHODS)}"
        )
    return text


def resolveAuthMethod(authMethod: Optional[str], providerType: str = "") -> str:
    """解析生效认证方式：显式配置优先，否则按协议默认（非法值容错回退默认）。"""
    explicit: Optional[str] = None
    if isinstance(authMethod, str):
        try:
            explicit = normalizeAuthMethod(authMethod)
        except ValueError:
            explicit = None
    if explicit:
        return explicit
    ptype = str(providerType or "").strip().lower()
    return "api_key" if ptype in _API_KEY_HEADER_PROTOCOLS else "bearer"


def normalizeCustomHeaders(value: Any) -> Dict[str, str]:
    """校验自定义请求头；None=空。非对象/非字符串/空键抛出 ValueError。"""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("headers 必须是对象（请求头名 → 字符串值）")
    headers: Dict[str, str] = {}
    for key, val in value.items():
        if not isinstance(key, str) or not isinstance(val, str):
            raise ValueError("headers 的键和值必须是字符串")
        headerName = key.strip()
        if not headerName:
            raise ValueError("headers 不允许空键名")
        headers[headerName] = val
    return headers


def _hasHeader(headers: Dict[str, str], name: str) -> bool:
    lowered = name.lower()
    return any(str(k).lower() == lowered for k in headers)


def buildAuthHeaders(
    baseHeaders: Optional[Dict[str, str]],
    apiKey: Optional[str],
    authMethod: Optional[str],
    providerType: str = "",
    *,
    apiKeyHeader: str = "x-api-key",
    customHeaders: Optional[Dict[str, str]] = None,
) -> Dict[str, str]:
    """按认证方式构造请求头：鉴权头 → 自定义头（自定义头显式覆盖自动值）。"""
    headers: Dict[str, str] = dict(baseHeaders or {})
    method = resolveAuthMethod(authMethod, providerType)
    if apiKey:
        if method == "api_key":
            headers[apiKeyHeader] = apiKey
        else:
            headers["Authorization"] = f"Bearer {apiKey}"
    if customHeaders:
        headers.update({str(k): str(v) for k, v in customHeaders.items()})
    return headers


def buildOpenAICompatibleHeaderPlan(
    apiKey: Optional[str],
    authMethod: Optional[str],
    customHeaders: Optional[Dict[str, str]] = None,
) -> tuple[Dict[str, str], bool]:
    """OpenAI 兼容 SDK 的头装配计划。

    返回 ``(default_headers, strip_sdk_bearer)``：

    - ``bearer``：SDK 自行发 ``Authorization: Bearer``，自定义头经
      ``default_headers`` 附加（显式 ``Authorization`` 可覆盖 SDK 默认值）；
    - ``api_key``：把 ``x-api-key`` 放进 ``default_headers``，并标记需要
      去掉 SDK 生成的那条 ``Authorization: Bearer``（否则等于两种认证同时发）。
      自定义头里已显式给出同名头时尊重自定义值。
    """
    headers: Dict[str, str] = {
        str(k): str(v) for k, v in (customHeaders or {}).items()
    }
    method = resolveAuthMethod(authMethod, "openai")
    stripSdkBearer = bool(apiKey and method == "api_key")
    if stripSdkBearer and not _hasHeader(headers, "x-api-key"):
        headers["x-api-key"] = str(apiKey)
    return headers, stripSdkBearer


def splitProviderConfigBag(rawConfig: Any) -> Dict[str, Any]:
    """拆分 ``config`` 混合容器（前端现行载荷 + 正式顶层字段两种形态）。

    返回字典字段：
    - ``commands``: ``add_model`` / ``add_model_name`` 控制指令（不落盘）；
    - ``auth_present`` / ``auth_method``：``auth_method`` 是否随本次下发；
    - ``headers_present`` / ``headers``：``headers`` 是否随本次下发。完整保存
      （带 ``auth_method``）却省略 ``headers`` 视为清空——与前端现状一致；
    - ``gen_params_present`` / ``gen_params``：生成参数是否随本次下发。

    仅带 ``add_model`` 指令的载荷不触碰任何高级配置；空 dict 也视为“无变化”。
    """
    if rawConfig is None:
        return {
            "commands": {},
            "auth_present": False,
            "auth_method": None,
            "headers_present": False,
            "headers": None,
            "gen_params_present": False,
            "gen_params": None,
        }
    if not isinstance(rawConfig, dict):
        raise ValueError("config 必须是对象")

    bag = dict(rawConfig)
    commands: Dict[str, Any] = {}
    for key in _CONTROL_CONFIG_KEYS:
        if key in bag:
            commands[key] = bag.pop(key)

    authPresent = "auth_method" in bag
    authMethod = bag.pop("auth_method", None) if authPresent else None

    headersPresent = "headers" in bag or authPresent
    if "headers" in bag:
        headers = bag.pop("headers")
    elif authPresent:
        headers = {}
    else:
        headers = None

    genParamsPresent = bool(authPresent or headersPresent or bag)
    genParams = bag if genParamsPresent else None
    return {
        "commands": commands,
        "auth_present": authPresent,
        "auth_method": authMethod,
        "headers_present": headersPresent,
        "headers": headers,
        "gen_params_present": genParamsPresent,
        "gen_params": genParams,
    }


def coerceGenerationParams(value: Any) -> Dict[str, Any]:
    """生成参数落库前的类型归一；非对象抛出 ValueError。"""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("config 生成参数必须是对象")
    return dict(value)


# 生成参数展开时不得覆盖的协议关键键（这些键由请求组装逻辑/能力门显式决定）
GENERATION_PARAM_RESERVED_KEYS = frozenset(
    {
        "model",
        "messages",
        "stream",
        "stream_options",
        "tools",
        "tool_choice",
        "temperature",
        "max_tokens",
        "top_p",
        "frequency_penalty",
        "presence_penalty",
    }
)


def expandGenerationParams(
    params: Dict[str, Any],
    generationParams: Optional[Dict[str, Any]],
    *,
    reserved=GENERATION_PARAM_RESERVED_KEYS,
) -> Dict[str, Any]:
    """把 provider 级生成参数展开进请求体：已知键已由上层装配，其余键只补缺。"""
    if not isinstance(generationParams, dict):
        return params
    for key, value in generationParams.items():
        if not isinstance(key, str) or key in reserved or key in params:
            continue
        params[key] = value
    return params


def generationParamNumber(
    generationParams: Optional[Dict[str, Any]], key: str, caster
) -> Optional[Any]:
    """读取数值型生成参数；缺失/非法/布尔值返回 None（由调用方走默认）。"""
    if not isinstance(generationParams, dict) or key not in generationParams:
        return None
    value = generationParams.get(key)
    if isinstance(value, bool):
        return None
    try:
        return caster(value)
    except (TypeError, ValueError):
        return None
