"""
模型 max_tokens 能力注册表

每个模型的实际输出 token 上限。用于自动适配 max_tokens 参数，
避免因超出限制导致 400 错误。

来源（优先级从高到低）：
1. providers.json `model_metadata[model]` 的模型输出能力（外层 max_output_tokens
   探测值 + 服务商原始 metadata.max_output_tokens / max_completion_tokens）；
2. 本表静态目录；
3. 兜底 DEFAULT_MAX_TOKENS。

单次回复预算跟随所选模型能力，**不再设置全局固定上限**（2026-12-19 用户拍板）。
"""

import os
from typing import Any

from neurova.core.logger import get_logger

# 模型 ID → max_tokens (输出 token 上限)
MODEL_MAX_TOKENS: dict[str, int] = {
    # ── 商汤科技 (SenseTime) ──
    "sensenova-6.7-flash-lite": 65536,
    "sensechat-5": 8192,
    "deepseek-v4-flash": 65536,

    # ── OpenAI ──
    "gpt-4o": 16384,
    "gpt-4o-2024-05-13": 16384,
    "gpt-4o-mini": 16384,
    "gpt-4o-mini-2024-07-18": 16384,
    "gpt-4-turbo": 4096,
    "gpt-4-turbo-2024-04-09": 4096,
    "gpt-4": 8192,
    "gpt-4-0613": 8192,
    "gpt-3.5-turbo": 4096,
    "gpt-3.5-turbo-0125": 4096,

    # ── Anthropic ──
    "claude-sonnet-4-20250514": 8192,
    "claude-3-5-sonnet-20241022": 8192,
    "claude-3-5-haiku-20241022": 8192,
    "claude-3-opus-20240229": 4096,
    "claude-3-haiku-20240307": 4096,

    # ── DeepSeek ──
    "deepseek-chat": 8192,
    "deepseek-reasoner": 8192,

    # ── Google Gemini ──
    "gemini-1.5-pro": 8192,
    "gemini-1.5-flash": 8192,
    "gemini-2.0-flash": 8192,

    # ── 通义千问 (Qwen) ──
    "qwen-max": 8192,
    "qwen-plus": 8192,
    "qwen-turbo": 8192,

    # ── 智谱 (GLM) ──
    "glm-4": 4096,
    "glm-4-flash": 4096,
    "glm-3-turbo": 2048,
}

# 未知模型的安全回退值
DEFAULT_MAX_TOKENS = 4096

# 全局最小值保护（任何模型不低于此值）
MIN_MAX_TOKENS = 256

# ── 多模态输入预算（单源）─────────────────────────────────────────────
# 多模态输入侧尺寸/数量上限的唯一出处（多模态追平批二卡 M5）。三个消费点
# 一律从这里取值，禁止再写第二份字面量：
# - 图片归一化闸门：neurova/attachment_parser.py::normalize_image_for_llm
#   （该模块保留兼容名 LLM_IMAGE_MAX_PAYLOAD_BYTES / LLM_IMAGE_MAX_DIMENSION）
# - 历史图片保留窗口：neurova/agent/image_retention.py::apply_image_retention
# - 附件上传限幅：neurova/api/endpoints/files_api.py（_MAX_UPLOAD_BYTES）
# 下列数值是 2026-09-09 413 事故防线与 BUG AUDIT S-15 上传限幅的**原样平移**：
# 本段只收拢口径，不改变任何现有限幅行为；调值必须同步评估三条链路。

#: 单图进入 LLM 请求前的原始字节闸门（base64 膨胀前 3MB；超限走降采样+重编码阶梯）
MULTIMODAL_IMAGE_MAX_PAYLOAD_BYTES = 3 * 1024 * 1024

#: 归一化降采样的长边上限（像素）
MULTIMODAL_IMAGE_MAX_DIMENSION = 2048

#: 每轮请求保留含图消息的窗口（keep_last；更早的图片部件置占位文本）
MULTIMODAL_IMAGE_RETAIN_PER_TURN = 4

#: 附件上传字节上限（默认 100MB；环境变量 NEUROVA_MAX_UPLOAD_MB 可调，语义与收拢前一致）
MULTIMODAL_ATTACHMENT_MAX_UPLOAD_BYTES = (
    int(os.environ.get("NEUROVA_MAX_UPLOAD_MB", "100")) * 1024 * 1024
)

logger = get_logger(__name__)

# 已告警过 clamp 的模型（按模型去重，避免每次请求刷 warning，L-18）
_clamp_warned_models: set[str] = set()

# ── 持久化输出能力（provider:model）──────────────────────────────────
# 来源是 providers.json 的 model_metadata[model]：探测值 + 服务商原始 metadata 中
# 声明的输出能力。进程内镜像只为了让请求路径不再读盘；启动/发现/探测后由
# provider_manager 同步。键带 provider_id：同名模型在不同服务商的能力不同。
_persisted_output_limits: "dict[tuple[str, str], int]" = {}


def set_persisted_output_limit(provider_id: str, model_id: str, value: "int | None") -> None:
    """登记/清除一个持久化的模型输出上限（供 provider_manager 启动同步与探测写回）。"""
    key = (str(provider_id or ""), str(model_id or ""))
    try:
        parsed = int(value or 0)
    except (TypeError, ValueError):
        parsed = 0
    if parsed > 0:
        _persisted_output_limits[key] = parsed
    else:
        _persisted_output_limits.pop(key, None)


def get_persisted_output_limit(provider_id: str, model_id: str) -> "int | None":
    """取该 (provider, model) 的持久化探测上限；未登记返回 None。

    `provider_id` 为空 = 调用点拿不到服务商（模型 schema 面就是这种）。此时按模型名
    收敛：**只有一个探测值才认**，两个服务商给出不同值即返回 None——不猜，任选一份
    就是第二个事实源。
    """
    if not model_id:
        return None
    if provider_id:
        return _persisted_output_limits.get((str(provider_id), str(model_id)))
    values = {v for (_pid, mid), v in _persisted_output_limits.items() if mid == model_id}
    return values.pop() if len(values) == 1 else None


def clear_persisted_output_limits() -> None:
    """清空进程内镜像（测试用；生产由 provider_manager 逐条覆盖）。"""
    _persisted_output_limits.clear()


# 模型 ID → 上下文窗口（输入+输出总 token 容量）
# 来源: 各服务商官方文档 (2025 Q3)；未知模型返回 None（不设输入预算闸门，fail-open）
MODEL_CONTEXT_WINDOWS: dict[str, int] = {
    # ── OpenAI ──
    "gpt-4o": 128_000,
    "gpt-4o-mini": 128_000,
    "gpt-4-turbo": 128_000,
    "gpt-4": 8_192,
    "gpt-3.5-turbo": 16_385,
    # ── Anthropic ──
    "claude-sonnet-4-20250514": 200_000,
    "claude-3-5-sonnet-20241022": 200_000,
    "claude-3-5-haiku-20241022": 200_000,
    "claude-3-opus-20240229": 200_000,
    "claude-3-haiku-20240307": 200_000,
    # ── DeepSeek ──
    "deepseek-chat": 64_000,
    "deepseek-reasoner": 64_000,
    # ── Google Gemini ──
    "gemini-1.5-pro": 1_000_000,
    "gemini-1.5-flash": 1_000_000,
    "gemini-2.0-flash": 1_000_000,
    # ── 通义千问 (Qwen) / ModelScope ──
    "qwen-max": 32_768,
    "qwen-plus": 131_072,
    "qwen-turbo": 131_072,
    "Qwen/Qwen3-235B-A22B-Thinking-2507": 262_144,
    "Qwen/Qwen3-235B-A22B-Instruct-2507": 262_144,
    # ── 智谱 (GLM) ──
    "glm-4": 128_000,
    "glm-4-flash": 128_000,
    "glm-3-turbo": 128_000,
}


def get_model_context_window(model_id: str) -> "int | None":
    """
    获取模型的上下文窗口（输入+输出总容量）。

    按优先级查找:
    1. 精确匹配 MODEL_CONTEXT_WINDOWS
    2. 前缀匹配（如 "gpt-4o-2024-11-20" → "gpt-4o"）
    3. 未知模型返回 None —— 调用方不设输入预算闸门（fail-open，避免误杀）

    Args:
        model_id: 模型 ID

    Returns:
        上下文窗口 token 数，未知模型返回 None
    """
    if not model_id:
        return None
    if model_id in MODEL_CONTEXT_WINDOWS:
        return MODEL_CONTEXT_WINDOWS[model_id]
    for known, window in MODEL_CONTEXT_WINDOWS.items():
        if model_id.startswith(known):
            return window
    return None


def get_known_model_max_tokens(model_id: str) -> "int | None":
    """目录收录的模型输出上限；未收录返回 None（诚实未知，不编造 4096）。"""
    if not model_id:
        return None

    if model_id in MODEL_MAX_TOKENS:
        return MODEL_MAX_TOKENS[model_id]

    # 前缀匹配: 尝试去掉日期后缀
    # "gpt-4o-2024-05-13" → 先试 "gpt-4o-2024-05-13" (已试)
    #                       再试 "gpt-4o-2024-05" → "gpt-4o-2024"
    #                       再试 "gpt-4o"
    parts = model_id.rsplit("-", 1)
    while len(parts) > 1:
        candidate = parts[0]
        if candidate in MODEL_MAX_TOKENS:
            return MODEL_MAX_TOKENS[candidate]
        parts = candidate.rsplit("-", 1)

    return None


# ── 模态能力附加额度（单源）───────────────────────────────────────────
# 累计 token 预算按模型能力自适应时的能力附加项；原先这组数字只活在
# ContextPool.get_token_budget_for_capabilities 里（全仓零生产调用）。现收口到
# 本表：ContextPool 该方法与 agent 累计预算自适应共用同一份取值（教义第 6 条）。
CAPABILITY_TOKEN_ALLOWANCES: dict[str, int] = {
    "vision": 16000,
    "audio": 8000,
    "video": 32000,
    "multimodal": 16000,
}


def capabilityTokenAllowance(capabilities: Any) -> int:
    """模型模态能力对应的累计 token 附加额度（大小写/枚举/未知项安全归一）。"""
    total = 0
    for cap in capabilities or ():
        name = str(getattr(cap, "value", cap) or "").strip().lower()
        total += int(CAPABILITY_TOKEN_ALLOWANCES.get(name, 0))
    return total


def get_model_output_limit(model_id: str, provider_id: str = "") -> "int | None":
    """模型声明的输出能力上限（token）；能力未知返回 None（诚实未知，不编造）。"""
    persisted = get_persisted_output_limit(provider_id, model_id)
    if persisted is not None:
        return persisted
    return get_known_model_max_tokens(model_id)


def get_model_max_tokens(model_id: str, provider_id: str = "") -> int:
    """该模型**本次请求应带**的输出预算（思考与正文共享的就是这一个数）。

    优先级与 `clamp_max_tokens` 同一份事实源：持久化模型能力 > 静态目录 > DEFAULT。
    能力值不再被固定上限截断（2026-12-19 用户拍板：每轮输出预算自适应模型能力）。
    """
    limit = get_model_output_limit(model_id, provider_id)
    return limit if limit is not None else DEFAULT_MAX_TOKENS


def resolve_request_max_tokens(
    model_id: str,
    provider_id: str = "",
    requested: "int | None" = None,
) -> int:
    """解析单次回复请求的 max_tokens（单源请求组装入口）。

    - ``requested`` 为 None / <=0（未设置 / 自动跟随哨兵）：取模型能力；
      模型能力未知时回落 DEFAULT_MAX_TOKENS；
    - ``requested`` >0：视为显式请求，模型能力已知时不超过该能力，
      未知时不设置任何全局固定上限。
    """
    try:
        value = int(requested) if requested is not None else 0
    except (TypeError, ValueError):
        value = 0
    limit = get_model_output_limit(model_id, provider_id)
    if value <= 0:
        return limit if limit is not None else DEFAULT_MAX_TOKENS
    if limit is not None:
        value = min(value, limit)
    return max(MIN_MAX_TOKENS, value)


def resolve_config_output_budget(
    llm_config: Any, provider_id: str = ""
) -> int:
    """从 LLMConfig 解析本次请求输出预算（兼容全局兜底标记与自动哨兵）。

    `_global_output_budget_applied` 的全局值只是能力未知模型的兜底：请求期若
    模型能力已可查（例如 provider manager 晚于 agent 初始化装载），改用模型能力。
    """
    model_id = str(getattr(llm_config, "model", "") or "")
    raw = getattr(llm_config, "max_tokens", None)
    if (
        getattr(llm_config, "_global_output_budget_applied", False)
        and get_model_output_limit(model_id, provider_id) is not None
    ):
        raw = 0
    return resolve_request_max_tokens(model_id, provider_id, raw)


def clamp_max_tokens(
    max_tokens: "int | None", model_id: str = "", provider_id: str = ""
) -> int:
    """
    将 max_tokens 限制在模型真实能力内（不再有全局固定上限）。

    max_tokens 为 None（未配置）时回落 DEFAULT_MAX_TOKENS，不抛 TypeError
    （L-18：调用方 llm_client 直接透传 config.max_tokens）。

    优先级：持久化模型能力 > 目录收录上限。模型能力未知时不施加上限（只保
    MIN_MAX_TOKENS 下限）；已知时显式值不超过该能力。
    """
    persisted = get_persisted_output_limit(provider_id, model_id)
    if max_tokens is None:
        # 未配置 → 保守默认（不是该模型的上限）；模型能力只当上限用
        max_tokens = DEFAULT_MAX_TOKENS
    try:
        requested = int(max_tokens)
    except (TypeError, ValueError):
        requested = DEFAULT_MAX_TOKENS
    known_limit = get_known_model_max_tokens(model_id)
    limit = persisted if persisted is not None else known_limit
    if limit is not None:
        clamped = max(MIN_MAX_TOKENS, min(requested, limit))
    else:
        clamped = max(MIN_MAX_TOKENS, requested)
    if clamped != requested and model_id not in _clamp_warned_models:
        # 截断发生时告警（按模型去重，不刷屏）：静默上限会让长输出配置悄悄失效
        logger.warning(
            "max_tokens %s clamped to %s for model %r (limit %s)",
            requested,
            clamped,
            model_id,
            limit,
        )
        _clamp_warned_models.add(model_id)
    return clamped

# ── B1-6（#7337）：模型输出能力上限（catalog 口径） vs 单次请求限制 ──────────
# get_model_output_capability / resolve_max_output_length 是"模型最多能输出
# 多少"的口径；clamp_max_tokens 是"本次请求允许带多少"的口径。用户显式
# 配置的输出上限（user_override）永远优先，发现/目录值不得覆盖用户配置。


def get_model_output_capability(model_id: str) -> "int | None":
    """模型输出能力上限（token）；目录未收录返回 None（诚实未知，不编造）。"""
    if not model_id:
        return None
    if model_id in MODEL_MAX_TOKENS:
        return MODEL_MAX_TOKENS[model_id]
    parts = model_id.rsplit("-", 1)
    while len(parts) > 1:
        candidate = parts[0]
        if candidate in MODEL_MAX_TOKENS:
            return MODEL_MAX_TOKENS[candidate]
        parts = candidate.rsplit("-", 1)
    return None


def resolve_max_output_length(
    model_id: str, user_override: "int | None" = None
) -> "tuple[int | None, str]":
    """解析生效的输出上限与来源。

    Returns:
        (value, source)：source ∈ user_override / catalog / unknown。
        用户覆盖优先——发现流程写回 metadata 时必须保留用户显式值。
    """
    if user_override is not None and int(user_override) > 0:
        return int(user_override), "user_override"
    cap = get_model_output_capability(model_id)
    if cap is not None:
        return cap, "catalog"
    return None, "unknown"
