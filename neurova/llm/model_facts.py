# -*- coding: utf-8 -*-
"""模型能力事实单源（A1）——路由覆盖、auto 选型与电脑操控模式判定共读一份事实。

## 为什么要有它（R6 单一事实源）

`provider.model_metadata[model]["capabilities"]` / `context_window` 此前只被
`llm_routing_overlay`、`auto_selector`、`image_trim_policy` 等各读各的，电脑操控
（`computer_use`）工具面与执行链**零读取**——模型有没有 `tool_use`、有没有 `vision`、
上下文多大，快慢模式无从判断。若在 `mode_resolver` 里再抄一份名称推断与能力表，
就是「两条路由各说各话」。

故本模块收口三件事：
1. `resolveActiveModel(agent, scope)`：本轮实际会打到的模型（显式 > 视觉轮覆盖 >
   agent 冻结模型 / `auto` 走既有 `auto_selector` > 默认活跃模型）；
2. `modelCapabilityFacts(modelRef)`：三级自动补全——显式元数据 → 学习型缓存
   （`ModelCapabilityCache`，探测结果按 TTL 生效）→ 既有预设/名称推断
   （`capability_detector` / `model_limits`）。**不新建能力表、不改词表**；
   `realtime` 只认同一 `model_metadata` 上的显式协议标志，`audio`/`video` 理解位
   不等价（B5 能力门，默认不可用）；
3. `scheduleCapabilityProbe(ref)`：事实缺显式元数据时，复用既有
   `provider_manager.maybe_probe_multimodal` 的自动探测路径（非阻塞、按 TTL 去重），
   失败保守 slow 并在 TTL 后自动重试——无需人工触发。

`AgentLLMClient._resolve_call_model`、`llm_routing_overlay` 与 `mode_resolver`
全部消费本模块；改这一处，三边读数一起变（单源同步判据见
`tests/unit/computer_use/test_mode_resolver.py::TestSingleSource`）。
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

__all__ = [
    "ModelRef",
    "ModelCapabilityFacts",
    "PROBE_RETRY_TTL_SECONDS",
    "resolveActiveModel",
    "modelCapabilityFacts",
    "modelHasCapability",
    "scheduleCapabilityProbe",
    "resetProbeGuardsForTest",
]

#: 同一 (provider, model) 自动探测的最小重试间隔（秒）；探测失败按此 TTL 重试升级。
PROBE_RETRY_TTL_SECONDS = 600.0

_PROBE_LOCK = threading.RLock()
_PROBE_LAST: Dict[str, float] = {}


@dataclass(frozen=True)
class ModelRef:
    """本轮生效的模型引用（只描述"是谁"，不含密钥/内部配置）。"""

    provider_id: str = ""
    model: str = ""
    source: str = "active"       # explicit|override|agent|auto|active|facts
    attach_provider: bool = True  # 调用时是否钉住 provider_id（auto/覆盖不钉死）

    def asDict(self) -> Dict[str, Any]:
        return {
            "provider_id": self.provider_id,
            "model": self.model,
            "source": self.source,
        }


@dataclass(frozen=True)
class ModelCapabilityFacts:
    """模型能力事实（模式判定、可见性与 auto 路由共读的同一份画像）。"""

    provider_id: str = ""
    model: str = ""
    capabilities: Tuple[str, ...] = ()
    tool_use: bool = False
    vision: bool = False
    context_window: Optional[int] = None
    realtime: bool = False
    # 模型配置扩展（model_metadata 单源视图）
    input_types: Tuple[str, ...] = ()
    structured_output: bool = False
    native_web_search: bool = False
    system_messages: bool = True
    reasoning_levels: Tuple[str, ...] = ()
    evidence: Dict[str, str] = field(default_factory=dict)

    def asDict(self) -> Dict[str, Any]:
        """可观测/可进审计的画像（不含密钥与模型内部配置）。"""
        return {
            "provider_id": self.provider_id,
            "model": self.model,
            "capabilities": list(self.capabilities),
            "tool_use": self.tool_use,
            "vision": self.vision,
            "context_window": self.context_window,
            "realtime": self.realtime,
            "input_types": list(self.input_types),
            "structured_output": self.structured_output,
            "native_web_search": self.native_web_search,
            "system_messages": self.system_messages,
            "reasoning_levels": list(self.reasoning_levels),
            "evidence": dict(self.evidence),
        }


def _getProviderManager():
    """provider manager 访问器（测试 monkeypatch 缝，与既有路由覆盖同形）。"""
    from neurova.llm.provider_manager import get_provider_manager

    return get_provider_manager()


def _capabilityNames(caps: Any) -> List[str]:
    from neurova.llm.providers.types import capability_names

    return [str(name).strip().lower() for name in capability_names(caps) if str(name).strip()]


def _clientOf(agent: Any) -> Any:
    """取 LLM 客户端：Agent 持 `.llm_client`；AgentLLMClient 自身即客户端。"""
    if agent is None:
        return None
    client = getattr(agent, "llm_client", None)
    if client is not None:
        return client
    if hasattr(agent, "model") and hasattr(agent, "provider_id"):
        return agent
    return None


def _activeRefFromManager() -> Optional[ModelRef]:
    try:
        active = _getProviderManager().get_active_model()
    except Exception:  # noqa: BLE001 - 目录不可用不臆造能力
        return None
    if not active:
        return None
    model = str(active.get("model") or "").strip()
    if not model:
        return None
    return ModelRef(
        provider_id=str(active.get("provider_id") or ""),
        model=model,
        source="active",
        attach_provider=True,
    )


def resolveActiveModel(
    agent: Any = None,
    scope: Optional[str] = None,
    *,
    explicitModel: Optional[str] = None,
    needsTools: bool = True,
) -> Optional[ModelRef]:
    """解析本轮实际会打到的模型（唯一解析入口）。

    优先级与 `AgentLLMClient._resolve_call_model` 现行行为逐项一致：
    调用方显式模型 > 视觉轮请求级覆盖 > agent 冻结模型 / auto 走既有选型 >
    默认活跃模型（无 agent 的读面）。

    `Attach_provider=False` 的两种来源（视觉覆盖、auto 选型）刻意不携带
    provider_id：钉死 provider 会禁用 auto-failover。`provider_id` 字段仍保留
    真实选型来源，供能力事实读取。
    """
    explicit = str(explicitModel or "").strip()
    if explicit:
        client = _clientOf(agent)
        return ModelRef(
            provider_id=str(getattr(client, "provider_id", "") or ""),
            model=explicit,
            source="explicit",
            attach_provider=True,
        )

    try:
        from neurova.llm.llm_routing_overlay import get_vision_model_override

        override = get_vision_model_override()
    except Exception:  # noqa: BLE001 - 覆盖层不可用不阻断解析
        override = None
    if override:
        return ModelRef(
            provider_id=str(override[0] or ""),
            model=str(override[1] or ""),
            source="override",
            attach_provider=False,
        )

    client = _clientOf(agent)
    if client is not None:
        model = str(getattr(client, "model", "") or "").strip()
        if not model:
            config = getattr(client, "config", None)
            model = str(getattr(config, "model", "") or "").strip()
        provider_id = str(getattr(client, "provider_id", "") or "").strip()
        if scope is None:
            scope = getattr(client, "_scope", None)
        if model and model != "auto":
            return ModelRef(
                provider_id=provider_id,
                model=model,
                source="agent",
                attach_provider=True,
            )
        if model == "auto":
            try:
                from neurova.llm.routing.auto_selector import resolveAutoChatModel

                picked = resolveAutoChatModel(scope=scope, needs_tools=bool(needsTools))
            except Exception:  # noqa: BLE001 - 选型失败回既有兜底，不臆造能力
                picked = None
            if picked:
                return ModelRef(
                    provider_id=str(picked[0] or ""),
                    model=str(picked[1] or ""),
                    source="auto",
                    attach_provider=False,
                )
            return None
        # 冻结的空模型名（与既有 _resolve_call_model 逐字一致，不替它挑 auto）
        return ModelRef(provider_id=provider_id, model="", source="agent", attach_provider=True)

    return _activeRefFromManager()


def _providerFor(ref: ModelRef, provider: Any = None) -> Any:
    if provider is not None:
        return provider
    try:
        pm = _getProviderManager()
    except Exception:  # noqa: BLE001 - 目录不可用按无元数据（保守降级）
        return None
    pid = ref.provider_id
    model = ref.model
    if pid:
        getter = getattr(pm, "get_provider", None)
        if callable(getter):
            try:
                hit = getter(pid)
            except Exception:  # noqa: BLE001
                hit = None
            if hit is not None:
                return hit
    try:
        providers = list(pm.list_providers() or [])
    except Exception:  # noqa: BLE001
        providers = []
    for candidate in providers:
        models = list(getattr(candidate, "models", None) or [])
        if model in models or getattr(candidate, "default_model", None) == model:
            return candidate
    for candidate in providers:
        meta = getattr(candidate, "model_metadata", None) or {}
        if model in meta:
            return candidate
    return None


def _explicitFlags(meta: Dict[str, Any]) -> Tuple[Optional[bool], Dict[str, Any]]:
    """读显式布尔/模态声明（元数据优先于推断）。"""
    vision: Optional[bool] = None
    for key in ("vision", "image", "supports_vision"):
        if key in meta and isinstance(meta.get(key), bool):
            vision = bool(meta[key])
            break
    modalities = meta.get("input_modalities") or []
    if vision is None and modalities:
        if any(str(m).strip().lower() in ("image", "vision") for m in modalities):
            vision = True
    toolUse: Optional[bool] = None
    if isinstance(meta.get("tool_use"), bool):
        toolUse = bool(meta["tool_use"])
    return vision, {"vision": vision, "tool_use": toolUse}


def _learnedVision(provider_id: str, model: str) -> Optional[bool]:
    """学习型缓存（探测回写）里的视觉事实；无证据返回 None。"""
    if not model:
        return None
    key = f"{provider_id}:{model}" if provider_id else model
    try:
        from neurova.llm.model_capability_cache import (
            CAP_REJECTS_MEDIA,
            CAP_SUPPORTS_MULTIMODAL,
            ModelCapabilityCache,
        )

        cache = ModelCapabilityCache.get_instance()
        learned = cache.get(key, CAP_SUPPORTS_MULTIMODAL)
        if learned is not None:
            return bool(learned)
        if cache.get(key, CAP_REJECTS_MEDIA) is True:
            return False
    except Exception:  # noqa: BLE001 - 缓存不可用按无证据
        return None
    return None


def _contextWindow(meta: Dict[str, Any], model: str, provider_id: str = "") -> Tuple[Optional[int], str]:
    from neurova.llm.model_metadata import metadataContextWindow

    window = metadataContextWindow(meta)
    if window is not None:
        return window, "metadata"
    try:
        manager = _getProviderManager()
    except Exception:  # noqa: BLE001 - 目录不可用交由统一入口落静态源
        manager = None
    try:
        from neurova.llm.llm_router import resolveModelContextWindowDetail

        window, source = resolveModelContextWindowDetail(
            model, str(provider_id or ""), manager=manager
        )
        if window is not None:
            return int(window), source
    except Exception:  # noqa: BLE001 - 统一入口异常按未知（fail-safe）
        pass
    return None, "unknown"


def modelCapabilityFacts(
    modelRef: Any,
    *,
    provider: Any = None,
) -> ModelCapabilityFacts:
    """读取模型能力事实（元数据 → 学习缓存 → 预设/名称推断，三级自动补全）。

    `modelRef` 接受 `ModelRef` / `(provider_id, model)` / 字符串模型名；
    `provider` 可由调用方直接给出（`llm_routing_overlay` 逐 provider 扫描时）。
    """
    if isinstance(modelRef, ModelRef):
        ref = modelRef
    elif isinstance(modelRef, (tuple, list)) and len(modelRef) >= 2:
        ref = ModelRef(str(modelRef[0] or ""), str(modelRef[1] or ""))
    elif isinstance(modelRef, dict):
        ref = ModelRef(str(modelRef.get("provider_id") or ""), str(modelRef.get("model") or ""))
    else:
        ref = ModelRef("", str(modelRef or ""))
    model = ref.model
    if provider is not None and not ref.provider_id:
        ref = ModelRef(str(getattr(provider, "id", "") or ""), model, ref.source, ref.attach_provider)

    resolvedProvider = _providerFor(ref, provider=provider)
    if provider is None and resolvedProvider is not None:
        ref = ModelRef(
            str(getattr(resolvedProvider, "id", "") or ref.provider_id),
            model, ref.source, ref.attach_provider,
        )
    meta: Dict[str, Any] = {}
    if resolvedProvider is not None:
        meta = dict((getattr(resolvedProvider, "model_metadata", None) or {}).get(model, {}) or {})

    rawCaps = meta.get("capabilities")
    explicitCaps = _capabilityNames(rawCaps) if rawCaps else []
    explicitVision, explicitFlags = _explicitFlags(meta)

    evidence: Dict[str, str] = {}
    if explicitCaps:
        caps = list(dict.fromkeys(explicitCaps))
        capabilitiesSource = "metadata"
        toolUse = explicitFlags["tool_use"] if explicitFlags["tool_use"] is not None else ("tool_use" in caps)
        vision = explicitFlags["vision"] if explicitFlags["vision"] is not None else (
            "vision" in caps or "image" in caps
        )
        evidence["capabilities"] = capabilitiesSource
        evidence["vision"] = "metadata"
    else:
        learned = _learnedVision(ref.provider_id, model)
        try:
            from neurova.llm.capability_detector import infer_capabilities, lookup_model_preset

            preset = lookup_model_preset(model)
            caps = _capabilityNames(infer_capabilities(model)) if model else []
        except Exception:  # noqa: BLE001 - 推断失败按无能力（保守）
            preset = None
            caps = []
        capabilitiesSource = "preset" if preset is not None else ("name" if model else "none")
        toolUse = explicitFlags["tool_use"] if explicitFlags["tool_use"] is not None else ("tool_use" in caps)
        if explicitVision is not None:
            vision = explicitVision
            evidence["vision"] = "metadata"
        elif learned is not None:
            vision = bool(learned)
            evidence["vision"] = "learned"
        else:
            vision = "vision" in caps or "image" in caps
            evidence["vision"] = capabilitiesSource
        evidence["capabilities"] = capabilitiesSource

    nestedMeta = meta.get("metadata") if isinstance(meta.get("metadata"), dict) else {}
    nestedApi = nestedMeta.get("api") if isinstance(nestedMeta.get("api"), dict) else {}
    liveApi = nestedApi.get("live") if isinstance(nestedApi.get("live"), dict) else None
    recommendedApi = str(
        meta.get("recommended_api") or nestedMeta.get("recommended_api") or ""
    ).strip().lower()
    realtime = (
        meta.get("realtime") is True
        or meta.get("realtime_protocol") is True
        or "realtime" in _capabilityNames(rawCaps)
        or str(nestedMeta.get("type") or "").strip().lower() == "realtime"
        or recommendedApi == "live"
        or isinstance(liveApi, dict)
    )
    evidence["realtime"] = "metadata" if realtime else "none"

    contextWindow, contextSource = _contextWindow(meta, model, ref.provider_id)
    evidence["context_window"] = contextSource

    from neurova.llm.model_metadata import metadataView

    ext = metadataView(meta)
    # 显式 input_types 是模型编辑的权威值（image↔vision 同源）
    if "input_types" in meta:
        vision = "image" in ext["input_types"]
        evidence["vision"] = "metadata"

    return ModelCapabilityFacts(
        provider_id=ref.provider_id,
        model=model,
        capabilities=tuple(caps),
        tool_use=bool(toolUse),
        vision=bool(vision),
        context_window=contextWindow,
        realtime=bool(realtime),
        input_types=tuple(ext["input_types"]),
        structured_output=bool(ext["structured_output"]),
        native_web_search=bool(ext["native_web_search"]),
        system_messages=bool(ext["system_messages"]),
        reasoning_levels=tuple(ext["reasoning_levels"]),
        evidence=evidence,
    )


def modelHasCapability(provider: Any, modelId: str, capability: str) -> bool:
    """单模型能力判定（`llm_routing_overlay` 等消费方共用；替代各自推断）。"""
    facts = modelCapabilityFacts(
        ModelRef(str(getattr(provider, "id", "") or ""), str(modelId or "")),
        provider=provider,
    )
    if capability == "vision":
        return facts.vision
    if capability == "tool_use":
        return facts.tool_use
    return capability in facts.capabilities


def scheduleCapabilityProbe(ref: Any) -> bool:
    """为缺显式能力元数据的模型排队自动探测（非阻塞、按 TTL 去重）。

    复用既有 `provider_manager.maybe_probe_multimodal`（内部处理进程级学习缓存
    与 fire-and-forget 线程），不新增探测通道。返回是否实际排入。
    """
    if not isinstance(ref, ModelRef):
        return False
    provider_id = ref.provider_id
    model = ref.model
    if not model:
        return False
    key = f"{provider_id}:{model}"
    now = time.monotonic()
    with _PROBE_LOCK:
        last = _PROBE_LAST.get(key)
        if last is not None and now - last < PROBE_RETRY_TTL_SECONDS:
            return False
        _PROBE_LAST[key] = now
    try:
        pm = _getProviderManager()
        maybe = getattr(pm, "maybe_probe_multimodal", None)
        if not callable(maybe):
            return False
        if not provider_id:
            resolved = _providerFor(ref)
            provider_id = str(getattr(resolved, "id", "") or "") if resolved else ""
        if not provider_id:
            return False
        maybe(provider_id, model)
        return True
    except Exception:  # noqa: BLE001 - 探测失败保守降级，TTL 后自动重试
        return False


def resetProbeGuardsForTest() -> None:
    with _PROBE_LOCK:
        _PROBE_LAST.clear()
