# -*- coding: utf-8 -*-
"""模型配置元数据单源（模型编辑 / 一键探测 / 运行期消费共读一份契约）。

模型管理处可编辑的字段统一落在 `providers.json` 的 `model_metadata[model_id]`：
- `context_window` / `max_output_tokens`（限额）
- `input_types`：`text` / `image` / `video` / `pdf`（输入类型；text 恒含）
- `structured_output` / `native_web_search` / `system_messages`（模型能力）
- `reasoning_levels` / `reasoning_param_map`（推理等级与请求参数映射）
- `smart_config`（智能配置：保存时自动补齐缺省能力/限额）

本模块负责规范化、持久化视图与运行期读取（单一事实源）：
- 写侧（`provider_manager.update_model_metadata` / 探测持久化）调用 `normalize*`；
- 读侧（`/models` 响应、`model_facts`、`llm_client` / 原生 anthropic·gemini
  请求组装）调用 `metadataView` / `resolveReasoningRequestParams` / `modelFlag`，
  不再各自解释原始 dict。
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple

INPUT_TYPE_ORDER: Tuple[str, ...] = ("text", "image", "video", "pdf")
_BOOLEAN_FLAGS = ("structured_output", "native_web_search", "system_messages", "smart_config")
_MAX_REASONING_LEVELS = 16
_MAX_LEVEL_LEN = 32


def _cleanList(raw: Any) -> List[str]:
    if raw is None:
        return []
    if isinstance(raw, (str, bytes)) or not isinstance(raw, Iterable):
        return []
    out: List[str] = []
    for item in raw:
        text = str(item or "").strip().lower()
        if text:
            out.append(text)
    return out


def normalizeInputTypes(
    raw: Any = None,
    *,
    capabilities: Any = None,
    inputModalities: Any = None,
) -> List[str]:
    """归一输入类型（text 恒含；顺序固定 text/image/video/pdf）。

    `raw` 缺省时从模型能力/输入模态推导（image↔vision、video、pdf↔file/pdf）。
    """
    allowed = set(INPUT_TYPE_ORDER)
    types = [t for t in _cleanList(raw) if t in allowed]
    if raw is None or not isinstance(raw, Iterable) or isinstance(raw, (str, bytes)):
        caps = set(_cleanList(capabilities))
        mods = set(_cleanList(inputModalities))
        if "vision" in caps or "image" in mods:
            types.append("image")
        if "video" in caps or "video" in mods:
            types.append("video")
        if caps & {"pdf"} or mods & {"pdf", "file", "document"}:
            types.append("pdf")
    if "text" not in types:
        types.insert(0, "text")
    return [t for t in INPUT_TYPE_ORDER if t in set(types)]


def normalizeReasoningLevels(raw: Any) -> List[str]:
    """推理等级（低→高）：去空白/小写/去重/限长限数；非列表显式拒绝。"""
    if raw is None:
        return []
    if isinstance(raw, (str, bytes)) or not isinstance(raw, Iterable):
        raise ValueError("reasoning_levels 必须是字符串列表")
    out: List[str] = []
    seen = set()
    for item in raw:
        if not isinstance(item, (str, int, float)) or isinstance(item, bool):
            raise ValueError("reasoning_levels 元素必须是字符串")
        text = str(item).strip().lower()
        if not text:
            continue
        if len(text) > _MAX_LEVEL_LEN:
            raise ValueError(f"reasoning_levels 等级名过长（最多 {_MAX_LEVEL_LEN} 字符）")
        if text in seen:
            continue
        seen.add(text)
        out.append(text)
    if len(out) > _MAX_REASONING_LEVELS:
        raise ValueError(f"reasoning_levels 最多 {_MAX_REASONING_LEVELS} 个")
    return out


def normalizeReasoningParamMap(
    raw: Any,
    *,
    levels: Optional[List[str]] = None,
) -> Dict[str, Dict[str, Any]]:
    """推理参数映射：`{level: {请求参数...}}`（值必须为 JSON 对象）。"""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("reasoning_param_map 必须是 JSON 对象（{等级: {参数}}）")
    allowed = set(levels or []) if levels is not None else None
    out: Dict[str, Dict[str, Any]] = {}
    unknown: List[str] = []
    for key, value in raw.items():
        level = str(key or "").strip().lower()
        if not level:
            continue
        if allowed is not None and level not in allowed:
            unknown.append(level)
            continue
        if not isinstance(value, dict):
            raise ValueError(f"推理参数映射 {level} 必须是 JSON 对象")
        out[level] = value
    if unknown:
        raise ValueError(f"推理参数映射含未登记等级：{unknown}")
    return out


def normalizeMetadataPatch(
    patch: Dict[str, Any], *, currentLevels: Optional[List[str]] = None
) -> Dict[str, Any]:
    """规范化编辑请求中的模型元数据字段（只保留出现过的键）。"""
    out: Dict[str, Any] = {}
    if "context_window" in patch and patch.get("context_window") is not None:
        try:
            value = int(patch["context_window"])
        except (TypeError, ValueError):
            raise ValueError("context_window 必须是正整数")
        if value <= 0:
            raise ValueError("context_window 必须是正整数")
        out["context_window"] = value
    if "max_output_tokens" in patch and patch.get("max_output_tokens") is not None:
        try:
            value = int(patch["max_output_tokens"])
        except (TypeError, ValueError):
            raise ValueError("max_output_tokens 必须是正整数")
        if value <= 0:
            raise ValueError("max_output_tokens 必须是正整数")
        out["max_output_tokens"] = value
    if "input_types" in patch and patch.get("input_types") is not None:
        raw = patch["input_types"]
        if isinstance(raw, (str, bytes)) or not isinstance(raw, Iterable):
            raise ValueError("input_types 必须是字符串列表")
        invalid = [str(t) for t in raw if str(t or "").strip().lower() not in set(INPUT_TYPE_ORDER)]
        if invalid:
            raise ValueError(f"input_types 含不支持的取值：{invalid}")
        out["input_types"] = normalizeInputTypes(raw)
    levels = currentLevels
    if "reasoning_levels" in patch and patch.get("reasoning_levels") is not None:
        levels = normalizeReasoningLevels(patch["reasoning_levels"])
        out["reasoning_levels"] = levels
    if "reasoning_param_map" in patch and patch.get("reasoning_param_map") is not None:
        out["reasoning_param_map"] = normalizeReasoningParamMap(
            patch["reasoning_param_map"], levels=levels or []
        )
    for flag in _BOOLEAN_FLAGS:
        if flag in patch and patch.get(flag) is not None:
            out[flag] = bool(patch[flag])
    return out


#: 用户显式配置来源（发现批处理不得覆盖这些来源的字段）。
METADATA_EXPLICIT_SOURCES = frozenset({"user_config", "user_override", "manual"})


def isExplicitMetadataSource(source: Any) -> bool:
    """来源是否为用户显式配置或本机探测结论（发现值不得覆盖）。"""
    text = str(source or "").strip().lower()
    return text in METADATA_EXPLICIT_SOURCES or text.startswith("probed")


def _positiveLimit(value: Any) -> Optional[int]:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        parsed = int(value)
    elif isinstance(value, str):
        text = value.strip().lstrip("+")
        if not text.isdigit():
            return None
        parsed = int(text)
    else:
        return None
    return parsed if parsed > 0 else None


def metadataContextWindow(meta: Dict[str, Any]) -> Optional[int]:
    """发现模型时 4096 是默认占位值，用户明确配置或探测确认的 4096 仍是有效窗口。"""
    window = _positiveLimit(meta.get("context_window"))
    if window == 4096 and not isExplicitMetadataSource(meta.get("context_window_source")):
        return None
    return window


def mergeDiscoveredMetadata(
    existing: Optional[Dict[str, Any]],
    discovered: Dict[str, Any],
) -> Dict[str, Any]:
    """把发现条目合并进既有模型元数据：上游字段刷新，显式配置保留。

    以既有元数据为底（保留 probe_source/availability/推理配置/输入类型等
    发现链路不产出的键），仅按字段规则刷新上游发现值：
    - 上游身份/价格/原始 metadata 非空时刷新；
    - name/context_window/max_output_tokens/max_tokens/capabilities：既有
      来源为 ``user_config``/``user_override``/``manual``/``probed*``，或存在
      显式 ``input_types``/``probe_source=probed`` 时保留既有值；
    - 占位值（None/0/4096）不覆盖既有非占位值；
    - 既有缺失或未被显式覆盖时才采用发现值。
    """
    oldMeta = dict(existing) if isinstance(existing, dict) else {}
    newMeta = dict(discovered) if isinstance(discovered, dict) else {}
    merged = dict(oldMeta)

    for key in ("id", "provider", "provider_type", "owned_by"):
        value = newMeta.get(key)
        if value not in (None, ""):
            merged[key] = value
    if isinstance(newMeta.get("is_free"), bool):
        merged["is_free"] = newMeta["is_free"]
    if isinstance(newMeta.get("pricing"), dict) and newMeta["pricing"]:
        merged["pricing"] = dict(newMeta["pricing"])
    if isinstance(newMeta.get("metadata"), dict) and newMeta["metadata"]:
        merged["metadata"] = newMeta["metadata"]

    oldNameSource = str(oldMeta.get("name_source") or "").strip().lower()
    if oldNameSource not in METADATA_EXPLICIT_SOURCES:
        newName = newMeta.get("name")
        if newName:
            merged["name"] = newName
        elif "name" not in merged:
            merged["name"] = newName or ""

    oldContext = _positiveLimit(oldMeta.get("context_window"))
    newContext = _positiveLimit(newMeta.get("context_window"))
    oldContextLocked = oldContext is not None and isExplicitMetadataSource(
        oldMeta.get("context_window_source")
    )
    if not oldContextLocked:
        if newContext is not None and newContext != 4096:
            merged["context_window"] = newContext
            if not isExplicitMetadataSource(oldMeta.get("context_window_source")):
                merged.pop("context_window_source", None)
        elif oldContext is not None and oldContext != 4096:
            merged["context_window"] = oldContext
        elif newContext is not None:
            merged["context_window"] = newContext

    oldOutSource = str(oldMeta.get("max_output_tokens_source") or "").strip().lower()
    oldOut = _positiveLimit(oldMeta.get("max_output_tokens"))
    newOut = _positiveLimit(newMeta.get("max_output_tokens"))
    oldMaxTokens = _positiveLimit(oldMeta.get("max_tokens"))
    newMaxTokens = _positiveLimit(newMeta.get("max_tokens"))
    oldOutLocked = oldOut is not None and isExplicitMetadataSource(oldOutSource)
    if oldOutLocked:
        merged["max_output_tokens"] = oldMeta.get("max_output_tokens")
        merged["max_output_tokens_source"] = oldMeta.get("max_output_tokens_source")
        if oldOutSource in METADATA_EXPLICIT_SOURCES:
            if oldMaxTokens is not None:
                merged["max_tokens"] = oldMeta.get("max_tokens")
        elif newMaxTokens is not None and newMaxTokens != 4096:
            merged["max_tokens"] = newMaxTokens
        elif oldMaxTokens is not None and oldMaxTokens != 4096:
            merged["max_tokens"] = oldMeta.get("max_tokens")
    else:
        if newOut is not None:
            merged["max_output_tokens"] = newOut
            if newMeta.get("max_output_tokens_source"):
                merged["max_output_tokens_source"] = newMeta.get("max_output_tokens_source")
        if newMaxTokens is not None and newMaxTokens != 4096:
            merged["max_tokens"] = newMaxTokens
        elif oldMaxTokens is not None and oldMaxTokens != 4096:
            merged["max_tokens"] = oldMeta.get("max_tokens")
        elif newMaxTokens is not None:
            merged["max_tokens"] = newMaxTokens

    oldCaps = oldMeta.get("capabilities")
    oldCapsList = list(oldCaps) if isinstance(oldCaps, (list, tuple)) and oldCaps else []
    newCaps = newMeta.get("capabilities")
    newCapsList = list(newCaps) if isinstance(newCaps, (list, tuple)) and newCaps else []
    oldCapsLocked = bool(oldCapsList) and (
        isExplicitMetadataSource(oldMeta.get("capabilities_source"))
        or str(oldMeta.get("probe_source") or "").strip().lower() == "probed"
        or bool(oldMeta.get("input_types"))
        or bool(oldMeta.get("input_modalities"))
    )
    if oldCapsLocked:
        merged["capabilities"] = oldCapsList
    elif newCapsList:
        merged["capabilities"] = newCapsList
    elif oldCapsList:
        merged["capabilities"] = oldCapsList

    oldTypes = oldMeta.get("input_types")
    if isinstance(oldTypes, (list, tuple)) and oldTypes:
        merged["input_types"] = list(oldTypes)
    else:
        newTypes = newMeta.get("input_types")
        if isinstance(newTypes, (list, tuple)) and newTypes:
            merged["input_types"] = list(newTypes)
    if not merged.get("input_modalities"):
        newModalities = newMeta.get("input_modalities")
        if isinstance(newModalities, (list, tuple)) and newModalities:
            merged["input_modalities"] = list(newModalities)

    for key in ("reasoning_levels", "reasoning_param_map"):
        if not oldMeta.get(key) and newMeta.get(key):
            merged[key] = newMeta.get(key)
    for flag in ("structured_output", "native_web_search", "system_messages", "smart_config"):
        if not isinstance(oldMeta.get(flag), bool) and isinstance(newMeta.get(flag), bool):
            merged[flag] = newMeta[flag]

    return merged


def metadataView(meta: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """模型元数据 → 读面视图（容错，不因历史脏值抛错）。"""
    data = meta if isinstance(meta, dict) else {}
    caps = data.get("capabilities") or []
    modalities = data.get("input_modalities") or []
    try:
        inputTypes = normalizeInputTypes(
            data.get("input_types"), capabilities=caps, inputModalities=modalities
        )
    except Exception:  # noqa: BLE001 - 历史脏数据按推导
        inputTypes = normalizeInputTypes(None, capabilities=caps, inputModalities=modalities)
    try:
        levels = normalizeReasoningLevels(data.get("reasoning_levels") or [])
    except Exception:  # noqa: BLE001
        levels = []
    try:
        paramMap = normalizeReasoningParamMap(data.get("reasoning_param_map") or {}, levels=levels)
    except Exception:  # noqa: BLE001 - 坏映射不阻断模型列表
        paramMap = {}
    return {
        "input_types": inputTypes,
        "structured_output": bool(data.get("structured_output", False)),
        "native_web_search": bool(data.get("native_web_search", False)),
        "system_messages": bool(data.get("system_messages", True)),
        "reasoning_levels": levels,
        "reasoning_param_map": paramMap,
        "smart_config": bool(data.get("smart_config", True)),
    }


def capabilitiesFromInputTypes(capabilities: Any, inputTypes: Any) -> List[str]:
    """把 input_types 映射回既有 capabilities 词表（供路由/看板兼容消费）。

    image → vision；video → video；其它输入类型不新增能力词（pdf 仅存
    `input_types`/`input_modalities`）。保留原有其它能力；text 恒含。
    """
    from neurova.llm.capability_detector import sort_capabilities

    names = set(_cleanList(capabilities))
    types = set(normalizeInputTypes(inputTypes))
    names.discard("vision")
    names.discard("video")
    if "image" in types:
        names.add("vision")
    if "video" in types:
        names.add("video")
    if not (names & {"image_generation", "video_generation"}):
        names.add("text")
    return sort_capabilities(names)


def _providerMetadata(provider_id: str, model_id: str) -> Dict[str, Any]:
    try:
        from neurova.llm.provider_manager import get_provider_manager

        pm = get_provider_manager()
        provider = pm.get_provider(str(provider_id or "")) if provider_id else None
        if provider is None:
            return {}
        return ((getattr(provider, "model_metadata", None) or {}).get(str(model_id or "")) or {})
    except Exception:  # noqa: BLE001 - 目录不可用按无配置
        return {}


def resolveReasoningRequestParams(
    provider_id: str, model_id: str, level: Any
) -> Dict[str, Any]:
    """当前模型对指定推理等级的请求参数映射（未配置返回空 dict）。"""
    lvl = str(level or "").strip().lower()
    if not lvl:
        return {}
    meta = _providerMetadata(provider_id, model_id)
    mapping = meta.get("reasoning_param_map")
    if not isinstance(mapping, dict):
        return {}
    params = mapping.get(lvl)
    return dict(params) if isinstance(params, dict) else {}


def modelFlag(provider_id: str, model_id: str, flag: str, default: bool = False) -> bool:
    """读取模型布尔能力标志（未写时取 default）。"""
    meta = _providerMetadata(provider_id, model_id)
    if flag in meta and isinstance(meta[flag], bool):
        return bool(meta[flag])
    return bool(default)


#: 推理参数映射中不允许覆盖的协议骨架键（防止映射误伤请求）
_RESERVED_REQUEST_KEYS = frozenset({
    "model", "messages", "contents", "stream", "tools", "tool_choice",
})


def mergeRequestParams(target: Dict[str, Any], extra: Dict[str, Any]) -> Dict[str, Any]:
    """把映射参数合并进请求体（嵌套 dict 递归合并，骨架键跳过）。"""
    for key, value in (extra or {}).items():
        if str(key) in _RESERVED_REQUEST_KEYS:
            continue
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            mergeRequestParams(target[key], value)
        else:
            target[key] = value
    return target


def applyReasoningParamsToRequest(
    body: Dict[str, Any],
    provider_id: str,
    model_id: str,
    level: Any,
) -> bool:
    """按模型 `reasoning_param_map[level]` 合并请求参数；无映射返回 False。"""
    mapped = resolveReasoningRequestParams(provider_id, model_id, level)
    if not mapped:
        return False
    mergeRequestParams(body, mapped)
    return True


def normalizeSystemMessagesForModel(
    messages: Any,
    provider_id: str,
    model_id: str,
) -> Any:
    """模型不支持 system 角色时（system_messages=false）把系统消息并入首条用户消息。

    默认 true/未配置：原样返回（不改变既有行为）。
    """
    if not isinstance(messages, list):
        return messages
    if modelFlag(provider_id, model_id, "system_messages", default=True):
        return messages
    system_parts: List[str] = []
    rest: List[Any] = []
    for msg in messages:
        if isinstance(msg, dict) and str(msg.get("role") or "") == "system":
            content = msg.get("content")
            if isinstance(content, str) and content.strip():
                system_parts.append(content)
            elif content:
                system_parts.append(str(content))
            continue
        rest.append(msg)
    if not system_parts:
        return rest
    prefix = "\n\n".join(system_parts)
    merged = False
    out: List[Any] = []
    for msg in rest:
        if not merged and isinstance(msg, dict) and msg.get("role") == "user":
            content = msg.get("content")
            if isinstance(content, str):
                out.append({**msg, "content": f"{prefix}\n\n{content}"})
            elif isinstance(content, list):
                out.append({**msg, "content": [{"type": "text", "text": prefix}, *content]})
            else:
                out.append({**msg, "content": prefix})
            merged = True
            continue
        out.append(msg)
    if not merged:
        out.insert(0, {"role": "user", "content": prefix})
    return out
