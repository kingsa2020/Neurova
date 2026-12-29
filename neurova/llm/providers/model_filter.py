# -*- coding: utf-8 -*-
"""Provider 模型发现的统一过滤实现（P2-5 单一事实源）。

通用过滤（无特化 ``filter_models`` 的 OpenAI 兼容实例）与 OpenRouter 特化
``filter_models`` 共用本模块。此前两份过滤代码各写一遍：``providers`` 的无前缀
回退条件恒假（无前缀模型必被剔除），``output_modalities`` 两份都只收参数不认。
"""

from __future__ import annotations

from typing import List, Optional

from neurova.llm.providers.types import ModelInfo, ProviderCapability

# 输入模态 → 输入侧能力（图片/音频/视频在输入侧分别对应视觉/音频/视频理解）
_INPUT_MODALITY_CAPABILITY = {
    "text": ProviderCapability.TEXT.value,
    "image": ProviderCapability.VISION.value,
    "audio": ProviderCapability.AUDIO.value,
    "video": ProviderCapability.VIDEO.value,
}

# 输出模态 → 输出侧能力（与输入侧独立：vision/audio/video 输入能力不代表可输出）
_OUTPUT_MODALITY_CAPABILITY = {
    "text": ProviderCapability.TEXT.value,
    "image": ProviderCapability.IMAGE_GENERATION.value,
    "audio": ProviderCapability.TTS.value,
    "video": ProviderCapability.VIDEO_GENERATION.value,
}

# 输出侧能力值 → 对应输出模态（识别按能力值传入的 output_modalities 并映射回显式模态）
_OUTPUT_CAPABILITY_MODALITY = {
    ProviderCapability.TEXT.value: "text",
    ProviderCapability.IMAGE_GENERATION.value: "image",
    ProviderCapability.TTS.value: "audio",
    ProviderCapability.VIDEO_GENERATION.value: "video",
}

_CAPABILITY_VALUES = {cap.value for cap in ProviderCapability}


def _capabilityValues(model: ModelInfo) -> set:
    values = set()
    for cap in (getattr(model, "capabilities", None) or []):
        value = cap.value if hasattr(cap, "value") else str(cap)
        values.add(str(value).strip().lower())
    return values


def _seriesOf(model: ModelInfo) -> str:
    """系列：model_id 前缀优先（openai/gpt-4o → openai），无前缀回退 provider 字段。"""
    model_id = str(getattr(model, "id", "") or "")
    if "/" in model_id:
        return model_id.split("/", 1)[0].strip().lower()
    return str(getattr(model, "provider", "") or "").strip().lower()


def _explicitOutputModalities(model: ModelInfo) -> Optional[List[str]]:
    """OpenRouter 风格 ``metadata.architecture.output_modalities``；缺失返回 None。"""
    metadata = getattr(model, "metadata", None)
    if not isinstance(metadata, dict):
        return None
    architecture = metadata.get("architecture")
    if not isinstance(architecture, dict):
        return None
    values = architecture.get("output_modalities")
    if not isinstance(values, (list, tuple)) or not values:
        return None
    cleaned = [str(v).strip().lower() for v in values if str(v).strip()]
    return cleaned or None


def _matchesOutputModalities(model: ModelInfo, requested: List[str]) -> bool:
    requested_set = {str(mod).strip().lower() for mod in requested if str(mod).strip()}
    if not requested_set:
        return True
    wanted_caps = set()
    wanted_modalities = set()
    for mod in requested_set:
        cap = _OUTPUT_MODALITY_CAPABILITY.get(mod)
        if cap:
            wanted_caps.add(cap)
            wanted_modalities.add(mod)
        elif mod in _CAPABILITY_VALUES:
            wanted_caps.add(mod)
            mapped_modality = _OUTPUT_CAPABILITY_MODALITY.get(mod)
            if mapped_modality:
                wanted_modalities.add(mapped_modality)
    if not wanted_caps and not wanted_modalities:
        return True  # 全为未识别模态：与输入侧一致，不施加过滤
    explicit = _explicitOutputModalities(model)
    if explicit is not None:
        explicit_set = set(explicit)
        return bool(explicit_set & wanted_modalities) or bool(explicit_set & wanted_caps)
    return bool(_capabilityValues(model) & wanted_caps)


def filterModels(
    models: List[ModelInfo],
    providers: Optional[List[str]] = None,
    input_modalities: Optional[List[str]] = None,
    output_modalities: Optional[List[str]] = None,
    max_prompt_price: Optional[float] = None,
    is_free: Optional[bool] = None,
) -> List[ModelInfo]:
    """统一四维过滤（提供方系列 / 输入模态 / 输出模态 / 价格 / 免费）。

    - providers：系列取自 model_id 前缀，无前缀回退 ``model.provider``；大小写不敏感。
    - input_modalities：映射输入侧 ProviderCapability（image→vision 等），OR 语义。
    - output_modalities：映射输出侧 ProviderCapability（image→image_generation、
      audio→tts、video→video_generation、text→text），与输入侧独立；模型带显式
      ``metadata.architecture.output_modalities`` 时以显式输出模态为准；OR 语义。
    - max_prompt_price：每 1M tokens 的 prompt 价格上限（缺定价不满足）。
    - is_free=True：仅免费模型。
    """
    result = list(models or [])

    if providers:
        wanted_series = {str(p).strip().lower() for p in providers if str(p).strip()}
        if wanted_series:
            result = [m for m in result if _seriesOf(m) in wanted_series]

    if input_modalities:
        wanted = {
            _INPUT_MODALITY_CAPABILITY[mod]
            for mod in input_modalities
            if mod in _INPUT_MODALITY_CAPABILITY
        }
        if wanted:
            result = [m for m in result if _capabilityValues(m) & wanted]

    if output_modalities:
        result = [m for m in result if _matchesOutputModalities(m, list(output_modalities))]

    if max_prompt_price is not None:
        result = [
            m
            for m in result
            if (m.pricing or {}).get("input") is not None
            and (m.pricing or {}).get("input") <= max_prompt_price
        ]

    if is_free is True:
        result = [m for m in result if m.is_free]

    return result
