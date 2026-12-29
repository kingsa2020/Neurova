# -*- coding: utf-8 -*-
"""模型配置管理域逻辑（编辑落库 + 一键综合探测）。

从 `provider_manager.py` 拆出以守 3000 行硬上限：本模块只接收 manager 实例并
调用其既有原子能力（`probe_model_multimodal`/`probe_model_output_limit`/
`_save_config`/`_sync_persisted_output_limits`），不持有独立状态。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from neurova.core.logger import get_logger

logger = get_logger(__name__)


def updateModelMetadata(
    manager: Any,
    provider_id: str,
    model_id: str,
    patch: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """更新模型配置元数据（模型编辑弹窗落点，单源规范在 model_metadata）。"""
    from neurova.llm.model_metadata import (
        capabilitiesFromInputTypes,
        metadataView,
        normalizeInputTypes,
        normalizeMetadataPatch,
        normalizeReasoningLevels,
        normalizeReasoningParamMap,
    )

    provider = manager.get_provider(provider_id)
    if provider is None:
        return None
    exists = (
        model_id in (provider.models or [])
        or model_id == getattr(provider, "default_model", None)
        or model_id in (provider.model_metadata or {})
    )
    if not exists:
        return None

    with manager._config_lock:
        metadata = dict(provider.model_metadata or {})
        entry = dict(metadata.get(model_id) or {})
        entry.setdefault("id", model_id)
        try:
            currentLevels = normalizeReasoningLevels(entry.get("reasoning_levels") or [])
        except Exception:  # noqa: BLE001 - 历史脏值按空等级表
            currentLevels = []
        norm = normalizeMetadataPatch(patch or {}, currentLevels=currentLevels)

        if "context_window" in norm:
            entry["context_window"] = norm["context_window"]
            entry["context_window_source"] = "user_config"
        if "max_output_tokens" in norm:
            value = norm["max_output_tokens"]
            entry["max_output_tokens"] = value
            entry["max_tokens"] = value
            entry["max_output_tokens_source"] = "user_config"
            entry["max_output_tokens_probed_at"] = datetime.now(timezone.utc).isoformat()
        if "input_types" in norm:
            types = norm["input_types"]
            entry["input_types"] = types
            entry["input_modalities"] = list(types)
            entry["capabilities"] = capabilitiesFromInputTypes(
                entry.get("capabilities") or [], types
            )
            entry["capabilities_source"] = "user_config"
        if "reasoning_levels" in norm:
            levels = norm["reasoning_levels"]
            entry["reasoning_levels"] = levels
            if "reasoning_param_map" not in norm:
                existingMap = entry.get("reasoning_param_map")
                if isinstance(existingMap, dict) and existingMap:
                    entry["reasoning_param_map"] = normalizeReasoningParamMap(
                        {k: v for k, v in existingMap.items() if str(k).lower() in set(levels)},
                        levels=levels,
                    )
                else:
                    entry["reasoning_param_map"] = {}
        if "reasoning_param_map" in norm:
            entry["reasoning_param_map"] = norm["reasoning_param_map"]
        for flag in ("structured_output", "native_web_search", "system_messages", "smart_config"):
            if flag in norm:
                entry[flag] = norm[flag]

        smart = bool(entry.get("smart_config", True))
        if smart:
            try:
                from neurova.llm.capability_detector import (
                    apply_preset_defaults,
                    detect_model_capabilities,
                )

                if not (entry.get("capabilities") or []):
                    entry["capabilities"] = detect_model_capabilities(
                        model_id, display_name=str(entry.get("name") or "")
                    )
                entry = apply_preset_defaults(model_id, entry)
                if entry.get("context_window") in (None, 0, 4096):
                    from neurova.llm.model_limits import get_model_context_window

                    window = get_model_context_window(model_id)
                    if window:
                        entry["context_window"] = int(window)
                        entry["context_window_source"] = entry.get("context_window_source") or "catalog"
                if not entry.get("input_types"):
                    derived = normalizeInputTypes(
                        None,
                        capabilities=entry.get("capabilities") or [],
                        inputModalities=entry.get("input_modalities") or [],
                    )
                    entry["input_types"] = derived
                    entry["input_modalities"] = list(derived)
            except Exception as exc:  # noqa: BLE001 - 智能补齐失败不影响显式字段落库
                logger.debug("smart_config 自动补齐失败（忽略）: %s", exc)

        metadata[model_id] = entry
        provider.model_metadata = metadata
        manager._save_config()

    manager._sync_persisted_output_limits()
    manager._notifyRouterConfigChanged()
    view = metadataView(entry)
    return {
        "provider_id": provider_id,
        "model_id": model_id,
        "name": entry.get("name") or model_id,
        "context_window": entry.get("context_window"),
        "max_tokens": entry.get("max_tokens"),
        "max_output_tokens": entry.get("max_output_tokens"),
        "capabilities": list(entry.get("capabilities") or []),
        "metadata": view,
    }


async def probeModelCapabilities(
    manager: Any,
    provider_id: str,
    model_id: str,
    force: bool = True,
) -> Dict[str, Any]:
    """一键综合探测：上下文窗口 / 最大输出 token / 多模态（图片·视频·PDF）。"""
    from neurova.llm.capability_detector import (
        detect_model_capabilities,
        lookup_model_preset,
    )
    from neurova.llm.model_metadata import (
        capabilitiesFromInputTypes,
        metadataView,
        normalizeInputTypes,
    )
    from neurova.llm.providers.types import capability_names

    provider = manager.get_provider(provider_id)
    if provider is None:
        return {
            "supported": False,
            "provider_id": provider_id,
            "model_id": model_id,
            "detail": f"Provider {provider_id!r} not found",
        }
    exists = (
        model_id in (provider.models or [])
        or model_id == getattr(provider, "default_model", None)
        or model_id in (provider.model_metadata or {})
    )
    if not exists:
        return {
            "supported": False,
            "provider_id": provider_id,
            "model_id": model_id,
            "detail": f"Model {model_id!r} not found in provider {provider_id!r}",
        }

    meta = dict((provider.model_metadata or {}).get(model_id) or {})
    displayName = str(meta.get("name") or "")

    # 1) 图片：真探测（失败归一返回，不炸链）
    imageProbed: Optional[bool] = None
    imageSource = "unknown"
    imageDetail = ""
    try:
        probeResult = await manager.probe_model_multimodal(
            model_id, provider_id=provider_id, force=force,
        )
        probeMeta = probeResult.metadata if isinstance(probeResult.metadata, dict) else {}
        if probeMeta.get("probe_source") == "probed":
            imageProbed = bool(probeResult.supported)
            imageSource = "probed"
            imageDetail = str(probeMeta.get("probe_detail") or "")
    except Exception as exc:  # noqa: BLE001 - 探测失败不阻断其他项
        imageDetail = str(exc)[:300]
        logger.debug("图片多模态探测失败 %s/%s: %s", provider_id, model_id, exc)

    # 2) 最大输出 token：最小请求探测（既有方法内部已持久化）
    maxOutput: Optional[int] = None
    maxOutputSource = "unknown"
    outputDetail = ""
    try:
        outResult = await manager.probe_model_output_limit(provider_id, model_id)
        outputDetail = str(outResult.get("detail") or "")
        rawLimit = outResult.get("limit") or (
            outResult.get("candidate") if outResult.get("accepted") else None
        )
        if rawLimit:
            maxOutput = int(rawLimit)
            maxOutputSource = str(outResult.get("source") or "probed")
    except Exception as exc:  # noqa: BLE001
        outputDetail = str(exc)[:300]
        logger.debug("输出上限探测失败 %s/%s: %s", provider_id, model_id, exc)

    # 重读探测写回后的元数据
    provider = manager.get_provider(provider_id) or provider
    meta = dict((provider.model_metadata or {}).get(model_id) or {})

    # 3) capabilities 合并（既有 + 名称推断 + 真图结果）
    caps = set(capability_names(meta.get("capabilities") or []))
    caps.update(detect_model_capabilities(model_id, display_name=displayName))
    if imageProbed is True:
        caps.add("vision")
    elif imageProbed is False:
        caps.discard("vision")

    # 4) 上下文窗口：显式元数据 → 原始 metadata → 预埋 → 目录
    def _positiveWindow(value: Any) -> Optional[int]:
        if isinstance(value, bool) or value is None:
            return None
        if isinstance(value, (int, float)):
            parsed = int(value)
        elif isinstance(value, str):
            text = value.strip()
            if not text or not text.lstrip("+").isdigit():
                return None
            parsed = int(text)
        else:
            return None
        return parsed if parsed > 0 and parsed != 4096 else None

    contextWindow = _positiveWindow(meta.get("context_window"))
    contextSource = str(meta.get("context_window_source") or "metadata") if contextWindow else "unknown"
    rawMeta = meta.get("metadata") if isinstance(meta.get("metadata"), dict) else {}
    if contextWindow is None:
        for key in ("context_window", "context_length", "context_len", "max_context_tokens"):
            found = _positiveWindow(rawMeta.get(key))
            if found:
                contextWindow, contextSource = found, "provider_metadata"
                break
    if contextWindow is None:
        preset = lookup_model_preset(model_id)
        if preset is not None and preset.context_window:
            contextWindow, contextSource = int(preset.context_window), "preset"
    if contextWindow is None:
        from neurova.llm.model_limits import get_model_context_window

        found = get_model_context_window(model_id)
        if found:
            contextWindow, contextSource = int(found), "catalog"

    # 5) 视频 / PDF：能力词 + input_modalities + 原始元数据声明
    rawModalities: List[str] = []
    for source in (
        meta.get("input_modalities"),
        rawMeta.get("input_modalities"),
        (rawMeta.get("architecture") or {}).get("input_modalities")
        if isinstance(rawMeta.get("architecture"), dict) else None,
        rawMeta.get("modalities"),
    ):
        if isinstance(source, list):
            rawModalities.extend(str(item).strip().lower() for item in source)
    presetCaps = set(lookup_model_preset(model_id).capabilities) if lookup_model_preset(model_id) else set()

    if "video" in caps or "video" in rawModalities:
        hasVideo, videoSource = True, "metadata"
    elif "video" in presetCaps:
        hasVideo, videoSource = True, "preset"
    else:
        hasVideo, videoSource = False, "unknown"

    pdfMarkers = {"pdf", "file", "document"}
    if "pdf" in caps or (set(rawModalities) & pdfMarkers) or rawMeta.get("supports_pdf") is True:
        hasPdf, pdfSource = True, "metadata"
    else:
        hasPdf, pdfSource = False, "unknown"

    # 6) 图片定性：probed 结果优先，否则回退元数据/预埋声明
    existingTypes = metadataView(meta)["input_types"]
    if imageProbed is not None:
        hasImage, imageSource = bool(imageProbed), "probed"
    elif "vision" in capability_names(meta.get("capabilities") or []) or "image" in rawModalities:
        hasImage, imageSource = True, "metadata"
    elif "vision" in presetCaps:
        hasImage, imageSource = True, "preset"
    else:
        hasImage, imageSource = ("image" in existingTypes), "metadata"

    # 7) 落库：capabilities / input_types / context_window / reasoning 默认档
    typesSet = {"text"}
    if hasImage:
        typesSet.add("image")
    if hasVideo:
        typesSet.add("video")
    if hasPdf:
        typesSet.add("pdf")
    # 视频/PDF 无正面证据时保留用户既有设置（不清空人工声明）
    for preserved in ("video", "pdf"):
        if preserved in existingTypes:
            typesSet.add(preserved)
    inputTypes = normalizeInputTypes(typesSet)

    with manager._config_lock:
        metadata = dict(provider.model_metadata or {})
        entry = dict(metadata.get(model_id) or {})
        entry["capabilities"] = capabilitiesFromInputTypes(caps, inputTypes)
        entry["input_types"] = inputTypes
        entry["input_modalities"] = list(inputTypes)
        if contextWindow:
            entry["context_window"] = int(contextWindow)
            entry["context_window_source"] = str(contextSource)
        if maxOutput is None:
            declared = manager._modelOutputCapabilityFromMetadata(entry)
            if declared:
                maxOutput = int(declared)
                maxOutputSource = str(entry.get("max_output_tokens_source") or "declared")
        if ("reasoning" in set(entry["capabilities"])
                and not entry.get("reasoning_levels")):
            entry["reasoning_levels"] = ["low", "high", "max"]
            entry.setdefault("reasoning_param_map", {})
        metadata[model_id] = entry
        provider.model_metadata = metadata
        manager._save_config()

    manager._sync_persisted_output_limits()
    manager._notifyRouterConfigChanged()
    view = metadataView(entry)
    return {
        "supported": True,
        "provider_id": provider_id,
        "model_id": model_id,
        "context_window": contextWindow,
        "context_window_source": contextSource,
        "max_output_tokens": maxOutput,
        "max_output_tokens_source": maxOutputSource,
        "max_output_tokens_detail": outputDetail,
        "input_types": inputTypes,
        "capabilities": list(entry.get("capabilities") or []),
        "multimodal": {
            "image": {"supported": bool(hasImage), "source": imageSource, "detail": imageDetail},
            "video": {"supported": bool(hasVideo), "source": videoSource},
            "pdf": {"supported": bool(hasPdf), "source": pdfSource},
        },
        "metadata": view,
    }
