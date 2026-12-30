from __future__ import annotations

"""
LLM Router - 多模态自适应路由器

根据请求类型（文本、图像、音频、视频等）自动选择最佳LLM模型。
支持多模态自适应切换，包括：
- 文本聊天
- 图像理解
- 音频理解
- 视频理解
- 文生图
- 图生图
- 文生视频
- 图生视频
- 语音合成
- 语音识别
"""

from neurova.core.logger import get_logger
import random
import threading
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

logger = get_logger(__name__)

# D-R2：加权分流的随机源（模块级，测试可注入/播种）
_rng = random.Random()


class RequestType(Enum):
    """请求类型枚举"""

    CHAT = "chat"  # 文本聊天
    IMAGE_UNDERSTANDING = "image_understanding"  # 图像理解
    AUDIO_UNDERSTANDING = "audio_understanding"  # 音频理解
    VIDEO_UNDERSTANDING = "video_understanding"  # 视频理解
    TEXT_TO_IMAGE = "text_to_image"  # 文生图
    IMAGE_TO_IMAGE = "image_to_image"  # 图生图
    TEXT_TO_VIDEO = "text_to_video"  # 文生视频
    IMAGE_TO_VIDEO = "image_to_video"  # 图生视频
    TEXT_TO_SPEECH = "text_to_speech"  # 语音合成 (TTS)
    SPEECH_TO_TEXT = "speech_to_text"  # 语音识别 (STT)


class ModelCapability(Enum):
    """模型能力枚举"""

    TEXT = "text"  # 文本处理
    REASONING = "reasoning"  # 深度推理
    VISION = "vision"  # 视觉理解
    AUDIO = "audio"  # 音频处理
    VIDEO = "video"  # 视频处理
    IMAGE_GENERATION = "image_generation"  # 图像生成
    VIDEO_GENERATION = "video_generation"  # 视频生成
    TTS = "tts"  # 语音合成
    STT = "stt"  # 语音识别
    MULTIMODAL = "multimodal"  # 多模态
    TOOL_USE = "tool_use"  # 工具使用


@dataclass
class ModelSelectionResult:
    """模型选择结果"""

    provider_id: str
    provider_name: str
    model: str
    capabilities: List[ModelCapability] = field(default_factory=list)
    priority: int = 0
    health_status: str = "unknown"
    response_time: float = 0.0
    weight: float = 1.0


class LLMRouter:
    """
    LLM 单例路由器

    根据请求类型自动选择最佳模型，支持：
    - 多提供商注册
    - 能力匹配
    - 优先级排序
    - 健康状态检查
    - 响应时间优化
    """

    _instance: Optional["LLMRouter"] = None
    # 懒建单例的双检锁（AGENTS.md §3）：RLock 允许构造链回落到同一入口
    _instanceLock = threading.RLock()

    def __new__(cls) -> "LLMRouter":
        """单例模式"""
        if cls._instance is None:
            with cls._instanceLock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        """初始化路由器"""
        if self._initialized:
            return

        # 键为复合键 `f"{scope}:{provider_id}"`（P2-10：不同 scope 的同名
        # provider_id 不再互相顶掉；scope 缺省 "admin"＝全局表）。
        self._providers: Dict[str, Dict[str, Any]] = {}
        self._initialized = True
        logger.info("LLMRouter initialized")

    @staticmethod
    def _scopedKey(provider_id: str, scope: str) -> str:
        """provider_id → 注册表复合键（scope 段在前，provider_id 可含冒号）。"""
        return f"{scope or 'admin'}:{provider_id}"

    def register_provider(
        self,
        provider_id: str,
        provider_name: str,
        models: List[Dict[str, Any]],
        scope: str = "admin",
    ):
        """
        注册提供商

        Args:
            provider_id: 提供商ID
            provider_name: 提供商名称
            models: 模型列表，每个模型包含：
                - name: 模型名称
                - capabilities: 能力列表
                - priority: 优先级
                - health_status: 健康状态
                - response_time: 响应时间
                - weight: 权重
            scope: 注册表作用域（P2-10）。缺省 "admin"＝全局表；用户域传
                scope_for_owner(owner) 等域键，同名 provider_id 各域独立。
        """
        key = self._scopedKey(provider_id, scope)
        # P2-10：_providers 读写一律持单例锁——注册/选型并发时不再
        # 抛 "dictionary changed size during iteration"。
        with self._instanceLock:
            self._providers[key] = {"name": provider_name, "models": models}
        logger.info("Provider registered: %s (%s) with %s models (scope=%s)", provider_id, provider_name, len(models), scope)

    def unregister_provider(self, provider_id: str, scope: str = "admin"):
        """
        注销提供商

        Args:
            provider_id: 提供商ID
            scope: 注册表作用域（P2-10，与 register_provider 同口径）。
        """
        key = self._scopedKey(provider_id, scope)
        with self._instanceLock:
            if key in self._providers:
                del self._providers[key]
                logger.info("Provider unregistered: %s (scope=%s)", provider_id, scope)

    def providerCount(self) -> int:
        """当前注册条目数（线程安全读；select_model_for_request 惰性同步判定用）。"""
        with self._instanceLock:
            return len(self._providers)

    def list_providers(self, scope: str = "admin") -> List[Dict[str, Any]]:
        """
        列出提供商

        Args:
            scope: 注册表作用域（P2-10）。缺省 "admin"＝全局表（存量行为）；
                传域键只看该域。provider_id 返回剥掉 scope 前缀的原始 ID。

        Returns:
            提供商列表
        """
        prefix = f"{scope or 'admin'}:"
        with self._instanceLock:
            snapshot = [(k, v) for k, v in self._providers.items() if k.startswith(prefix)]
        result = []
        for key, provider_data in snapshot:
            result.append(
                {
                    "provider_id": key[len(prefix):],
                    "provider_name": provider_data["name"],
                    "models": provider_data["models"],
                }
            )
        return result

    def select_model(
        self,
        request_type: RequestType,
        required_capabilities: Optional[List[ModelCapability]] = None,
        exclude_providers: Optional[List[str]] = None,
        scope: str = "admin",
    ) -> Optional[ModelSelectionResult]:
        """
        根据请求类型选择最佳模型

        Args:
            request_type: 请求类型
            required_capabilities: 必需的能力列表
            exclude_providers: 排除的提供商列表（原始 provider_id，同 scope 内比较）
            scope: 注册表作用域（P2-10）——只在该 scope 前缀的注册条目里选型。

        Returns:
            最佳模型选择结果，如果没有合适的模型返回None
        """
        exclude_providers = exclude_providers or []
        prefix = f"{scope or 'admin'}:"

        # 锁内取该 scope 的快照，锁外遍历——注册并发时不再
        # 抛 "dictionary changed size during iteration"。
        with self._instanceLock:
            scoped_items = [(k, v) for k, v in self._providers.items() if k.startswith(prefix)]

        # 收集所有候选模型
        candidates = []

        for key, provider_data in scoped_items:
            provider_id = key[len(prefix):]
            if provider_id in exclude_providers:
                continue

            for model_data in provider_data["models"]:
                # 检查健康状态
                if model_data.get("health_status") == "unhealthy":
                    continue

                # 检查能力匹配（未知能力字符串防御性跳过，不炸路由链路）
                model_capabilities: List[ModelCapability] = []
                for cap in model_data.get("capabilities", []):
                    try:
                        model_capabilities.append(ModelCapability(cap))
                    except ValueError:
                        continue

                # 检查是否满足必需能力
                if required_capabilities:
                    if not all(cap in model_capabilities for cap in required_capabilities):
                        continue

                # 检查请求类型匹配
                if not self._matches_request_type(request_type, model_capabilities):
                    continue

                # 创建候选结果
                candidate = ModelSelectionResult(
                    provider_id=provider_id,
                    provider_name=provider_data["name"],
                    model=model_data["name"],
                    capabilities=model_capabilities,
                    priority=model_data.get("priority", 0),
                    health_status=model_data.get("health_status", "healthy"),
                    response_time=model_data.get("response_time", 0.0),
                    weight=model_data.get("weight", 1.0),
                )

                candidates.append(candidate)

        if not candidates:
            logger.warning("No model found for request type: %s", request_type.value)
            return None

        # auto 路由健康过滤：429 退避暂停中的模型本轮跳过（落到同能力下一候选）。
        # 全部暂停时降级返回排序首位（路由可用的兜底，由限流器在调用前拦截）。
        try:
            from neurova.llm.model_rate_limiter import get_shared_limiter

            limiter = get_shared_limiter()
            healthy = [c for c in candidates if limiter.pause_remaining(c.model) <= 0.0]
            if healthy:
                candidates = healthy
        except Exception as e:  # noqa: BLE001 - 限流器不可用时按原序路由
            logger.debug("路由健康过滤跳过（限流器不可用）: %s", e)

        # 按优先级和响应时间排序
        candidates.sort(key=lambda x: (-x.priority, x.response_time, -x.weight))

        # D-R2：同优先级组内加权分流——组内权重不全相等时按份额加权抽取；
        # 全相等 → 保持既有确定性序（不进随机分支，零回归）。
        # weight=0 = 仅兜底（不参与日常分配，failover 链仍可达）。
        top_priority = candidates[0].priority
        group = [c for c in candidates if c.priority == top_priority]
        if len(group) > 1:
            weights = [max(0.0, float(c.weight or 0.0)) for c in group]
            if len(set(weights)) > 1:
                total = sum(weights)
                if total > 0:
                    pick = _rng.random() * total
                    acc = 0.0
                    for candidate, weight in zip(group, weights):
                        if weight <= 0:
                            continue
                        acc += weight
                        if pick <= acc:
                            return candidate
                    return group[-1]

        selected = candidates[0]
        logger.info("Model selected: %s/%s ""for %s", selected.provider_name, selected.model, request_type.value)

        return selected

    def _matches_request_type(self, request_type: RequestType, capabilities: List[ModelCapability]) -> bool:
        """
        检查模型能力是否匹配请求类型

        Args:
            request_type: 请求类型
            capabilities: 模型能力列表

        Returns:
            是否匹配
        """
        # 必需能力只认模块级那份 `REQUEST_TYPE_CAPABILITIES`。此前这里内联着一份逐字
        # 相同的 dict、而模块级那份全仓零消费者——两份并存就是"改了读得到的、忘了写不到的"
        # 那类漂移的温床（教义第 6 条），故收口成一处并被消费方读取。
        required = REQUEST_TYPE_CAPABILITIES.get(request_type, [ModelCapability.TEXT])

        # 检查是否满足所有必需能力
        return all(cap in capabilities for cap in required)


# ---------------------------------------------------------------------------
# 全局单例与 Provider 同步
# ---------------------------------------------------------------------------
# 根因修复（code-review P0-#4）：原先每次调用都 `LLMRouter()` 新建空实例且从未
# 调用 `register_provider()`，导致 `select_model()` 永远返回 None、多模态路由
# 静默降级。改为共享单例 + 从 LLMProviderManager 单例惰性同步 provider。

_router_lock = threading.RLock()


def get_llm_router() -> "LLMRouter":
    """获取全局 LLMRouter 单例。

    单一事实源（2026-11-14）：直接走 `LLMRouter()` 的类级 DCL 单例。此前这里
    另持一个模块级 `_router_instance`，与 `LLMRouter._instance` 是两个槽——
    测试里重置 `LLMRouter._instance` 后两者分叉，便捷函数拿到的是没注册
    新 provider 的旧实例（"No model found" 假红即此）。
    """
    return LLMRouter()


def _infer_capabilities(model_name: str) -> List[ModelCapability]:
    """根据模型名关键词推断能力（委托 capability_detector 单一来源）。"""
    from neurova.llm.capability_detector import infer_capabilities as _detect

    return [
        ModelCapability(c)
        for c in _detect(model_name)
        if c in {m.value for m in ModelCapability}
    ]


# 上下文窗口查询的保守默认（完全未知模型：宁可早压缩不可撑爆 prompt）
_UNKNOWN_MODEL_WINDOW = 16_000

#: 模型 key 前缀匹配的边界字符：避免「gpt-4」反向命中更长的「gpt-4.1」。
_WINDOW_KEY_BOUNDARIES = "-._:/@ "


def _normalizeWindowKey(value: Any) -> str:
    return str(value or "").strip().lower()


def _canonicalWindowKey(value: Any) -> str:
    """去掉 provider 前缀后的规范模型名（openai/gpt-4o → gpt-4o）。"""
    text = _normalizeWindowKey(value)
    if "/" in text:
        tail = text.rsplit("/", 1)[-1].strip()
        if tail:
            return tail
    return text


def _isWindowKeyPrefix(query: str, key: str) -> bool:
    """key 是 query 的前缀且下一字符是分隔符（不反向匹配更长变体）。"""
    if not key or not query.startswith(key):
        return False
    if len(query) == len(key):
        return True
    return query[len(key)] in _WINDOW_KEY_BOUNDARIES


def _addWindowCandidate(
    candidates: List[tuple],
    *,
    model_key: Any,
    window: Optional[int],
    needle: str,
    canonicalNeedle: str,
    activePenalty: int,
    providerOrder: int,
) -> None:
    if window is None:
        return
    key = _normalizeWindowKey(model_key)
    canonicalKey = _canonicalWindowKey(model_key)
    rank: Optional[int] = None
    keyLength = len(key)
    if key and key == needle:
        rank, keyLength = 0, len(key)
    elif canonicalKey and canonicalKey == canonicalNeedle:
        rank, keyLength = 1, len(canonicalKey)
    elif key and _isWindowKeyPrefix(needle, key):
        rank, keyLength = 2, len(key)
    elif canonicalKey and canonicalKey != key and _isWindowKeyPrefix(canonicalNeedle, canonicalKey):
        rank, keyLength = 3, len(canonicalKey)
    if rank is not None:
        candidates.append((rank, -keyLength, activePenalty, providerOrder, window))


def resolveModelContextWindowDetail(
    model_name: str,
    provider_id: str = "",
    *,
    manager: Any = None,
) -> tuple[Optional[int], str]:
    """模型上下文窗口解析明细（单一事实源）：(窗口, 来源)。

    来源：metadata / preset / catalog / unknown。供 `llm_router`、
    `model_facts`、主动压缩、输入 token 闸门与组成统计共用——任何一处再
    直接查静态表或自己遍历 provider 元数据，都会重新制造口径分叉。

    匹配优先级（同一 provider 精确 > 其他 provider 精确 > 前缀 > 静态源）：
    1. 当前 provider 的模型元数据精确命中（用户配置/探测/发现值）；
    2. 其他 provider 元数据的精确命中（同规范模型名）；
    3. 其他 provider 元数据的**前缀**命中（key 是 query 前缀且边界为分隔符，
       如 `deepseek/deepseek-v4.1-flash` → `...-1214-free`；不反向匹配更长键）；
    4. MODEL_PRESETS → model_limits 静态目录 → unknown。
    占位 4096（source 非显式）由 `metadataContextWindow` 过滤为未知后继续回退。
    全程异常保护：provider 目录异常留 debug 并落静态源。
    """
    from neurova.llm.model_metadata import metadataContextWindow

    needle = _normalizeWindowKey(model_name)
    if not needle:
        return None, "unknown"
    canonicalNeedle = _canonicalWindowKey(needle)
    activeId = str(provider_id or "").strip()

    # 1-3) provider 元数据（含对象形态 models/discovered_models 条目）
    try:
        if manager is None:
            from neurova.llm.provider_manager import get_provider_manager

            manager = get_provider_manager()
        candidates: List[tuple] = []
        providers = list(manager.list_providers() or [])
        for providerOrder, cfg in enumerate(providers):
            cfgId = str(getattr(cfg, "id", "") or "")
            activePenalty = 0 if (activeId and cfgId == activeId) else 1
            metadata = getattr(cfg, "model_metadata", None) or {}
            if isinstance(metadata, dict):
                for mid, meta in metadata.items():
                    if not isinstance(meta, dict):
                        continue
                    _addWindowCandidate(
                        candidates,
                        model_key=mid,
                        window=metadataContextWindow(meta),
                        needle=needle,
                        canonicalNeedle=canonicalNeedle,
                        activePenalty=activePenalty,
                        providerOrder=providerOrder,
                    )
            entries = list(getattr(cfg, "discovered_models", None) or []) + list(
                getattr(cfg, "models", None) or []
            )
            for entry in entries:
                if isinstance(entry, str):
                    continue
                mid = str(getattr(entry, "id", "") or "")
                window = metadataContextWindow({
                    "context_window": getattr(entry, "context_window", None),
                    "context_window_source": getattr(entry, "context_window_source", None),
                })
                _addWindowCandidate(
                    candidates,
                    model_key=mid,
                    window=window,
                    needle=needle,
                    canonicalNeedle=canonicalNeedle,
                    activePenalty=activePenalty,
                    providerOrder=providerOrder,
                )
        if candidates:
            candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
            return int(candidates[0][4]), "metadata"
    except Exception as exc:  # noqa: BLE001 — 元数据源失败不得阻断静态源回退
        logger.debug("上下文窗口元数据读取失败，回退静态源: %s: %s", type(exc).__name__, exc)

    # 4) 族级预埋档案（capability_detector）→ model_limits 静态目录
    for candidateName in dict.fromkeys((needle, canonicalNeedle)):
        try:
            from neurova.llm.capability_detector import lookup_model_preset

            preset = lookup_model_preset(candidateName)
            if preset is not None and getattr(preset, "context_window", None):
                return int(preset.context_window), "preset"
        except Exception:
            pass
        try:
            from neurova.llm.model_limits import get_model_context_window

            window = get_model_context_window(candidateName)
            if window:
                return int(window), "catalog"
        except Exception:
            pass

    return None, "unknown"


def resolve_model_context_window(model_name: str, provider_id: str = "") -> int:
    """模型上下文窗口统一查询（llmrouter 层单一来源，2026-09-10）。

    优先级同 `resolveModelContextWindowDetail`，最终保留未知模型的保守默认
    16000（宁可早压缩不可撑爆 prompt）。须要区分“未知（None）”的调用方
    （model_facts 证据/主动压缩/输入闸门）直接调用明细入口。
    """
    window, _source = resolveModelContextWindowDetail(model_name, provider_id)
    return window if window is not None else _UNKNOWN_MODEL_WINDOW


def register_provider_from_config(
    provider_id: str,
    provider_name: str,
    model_names: List[str],
    model_metadata: Optional[Dict[str, Dict[str, Any]]] = None,
    scope: str = "admin",
    priority: int = 0,
    weight: float = 1.0,
) -> None:
    """将 ProviderConfig 风格的 providers 注册到全局 LLMRouter。

    能力来源：provider.model_metadata 中已持久化的 capabilities 优先
    （模型管理页"自动检测"写入），缺失时名称推断兜底 —— 路由与标记同源。
    scope 透传给注册表复合键（P2-10），缺省 "admin"＝全局表。
    priority 透传 provider 配置的优先级（R3，2026-11-22：此前硬编码 1，
    provider 优先级进不了路由表，选型排序退化为插入序）。
    weight 透传同优先级组内的流量份额（D-R2，2026-11-22：此前硬编码
    1.0，weight 仅是排序末位 tiebreaker；负值钳 0，0=仅兜底）。
    """
    from neurova.llm.capability_detector import detect_model_capabilities

    router = get_llm_router()
    metadata = model_metadata or {}
    from neurova.llm.providers.types import capability_names

    models = []
    for m in model_names or []:
        meta = metadata.get(m, {}) or {}
        caps = detect_model_capabilities(
            m,
            existing=capability_names(meta.get("capabilities")),
            display_name=str(meta.get("name") or ""),
        )
        models.append(
            {
                "name": m,
                "capabilities": [c for c in caps if c in {mc.value for mc in ModelCapability}],
                "priority": priority,
                "health_status": "healthy",
                "response_time": 0.0,
                "weight": max(0.0, float(weight)),
            }
        )
    router.register_provider(provider_id, provider_name, models, scope=scope)


def sync_llm_router(scope: Optional[str] = None, manager: Optional[Any] = None) -> bool:
    """Best-effort：将 LLMProviderManager 的 providers 同步到全局 LLMRouter。

    P1-15（全库断点审计 2026-11-12）：scope 缺省（None）＝全局 admin 注册表
    （存量行为）；传入 scope_for_owner(owner) 等用户域时按该域注册表同步——
    普通用户 agent 的多模态路由从此看得见自己的 provider。
    P2-10：同步目标键带 scope 前缀，各域同名 provider_id 互不顶掉。
    E-08：按作用域做全量对齐——新增/修改的 provider 重新注册，管理器中已
    不存在（或已禁用）的 provider 从路由表摘除；manager 显式传入时直接同步
    该实例快照（配置提交处调用，不依赖全局单例反查）。
    """
    try:
        from neurova.llm.provider_manager import get_provider_manager

        target_scope = scope or "admin"
        with _router_lock:
            mgr = manager
            if mgr is None:
                mgr = get_provider_manager(scope=scope) if scope else get_provider_manager()
            if mgr is None:
                return False

            entries: List[Any] = []
            if target_scope == "admin":
                lock = getattr(mgr, "_config_lock", None)
                if lock is not None:
                    with lock:
                        raw = list((getattr(mgr, "_providers", None) or {}).items())
                else:
                    raw = list((getattr(mgr, "_providers", None) or {}).items())
                for pid, pconf in raw:
                    if getattr(pconf, "enabled", True) is False:
                        continue
                    entries.append((str(pid), pconf, target_scope))
            else:
                from neurova.llm.provider_manager import mergedProvidersForScope

                try:
                    merged = mergedProvidersForScope(mgr, get_provider_manager(scope="admin"))
                except Exception:  # noqa: BLE001 — 桩/旧形态管理器回落本域直同步
                    merged = list(mgr.list_providers()) if hasattr(mgr, "list_providers") else list((getattr(mgr, "_providers", None) or {}).values())
                for pconf in merged:
                    if getattr(pconf, "enabled", True) is False:
                        continue
                    pid = getattr(pconf, "id", None) or getattr(pconf, "name", None)
                    if not pid:
                        continue
                    entries.append((str(pid), pconf, target_scope))

            router = get_llm_router()
            liveIds = {p["provider_id"] for p in router.list_providers(scope=target_scope)}
            seen: set = set()
            for pid, pconf, entry_scope in entries:
                if pid in seen:
                    continue
                seen.add(pid)
                register_provider_from_config(
                    pid,
                    pconf.name,
                    pconf.models,
                    pconf.model_metadata,
                    scope=entry_scope,
                    priority=getattr(pconf, "priority", 0),
                    weight=getattr(pconf, "weight", 1.0),
                )
            for stale in sorted(liveIds - seen):
                router.unregister_provider(stale, scope=target_scope)
            _synced_scopes.add(target_scope)
            return True
    except Exception as e:  # noqa: BLE001
        logger.warning("sync_llm_router 失败（多模态路由将惰性回退）: %s", e)
        return False


# 已同步过的 scope（首次惰性同步后记录；配置提交处显式 sync，或经
# invalidate_router_scope 标记失效后在下一次选型时重新对齐）
_synced_scopes: set = set()


def invalidate_router_scope(scope: Optional[str] = None) -> None:
    """使路由作用域缓存失效，下一次选型重新按 ProviderManager 对齐。

    传 None 清空全部作用域；传具体 scope 只清该域。配置提交处通常已直接
    sync，本入口供外部配置/测试在绕过 manager 变更方法后强制失效。
    """
    with _router_lock:
        if scope is None:
            _synced_scopes.clear()
        else:
            _synced_scopes.discard(scope or "admin")


def _sync_scope_once(scope: str) -> None:
    if scope in _synced_scopes:
        return
    with _router_lock:
        if scope in _synced_scopes:
            return
        ok = sync_llm_router(scope)
        if ok is not False:
            _synced_scopes.add(scope)


# 便捷函数
def select_model_for_request(
    request_type: RequestType,
    required_capabilities: Optional[List[ModelCapability]] = None,
    scope: Optional[str] = None,
) -> Optional[ModelSelectionResult]:
    """
    为请求类型选择最佳模型的便捷函数

    Args:
        request_type: 请求类型
        required_capabilities: 必需的能力列表
        scope: P1-15——provider 注册表作用域（scope_for_owner(owner)）。
            缺省 None＝全局 admin 表（存量行为）。候选空时回全局兜底。
            P2-10：scope 透传给路由器按 `f"{scope}:"` 前缀过滤候选，
            各域同名 provider_id 不再互相顶掉。

    Returns:
        最佳模型选择结果
    """
    router = get_llm_router()
    # 惰性同步：首次调用且无 provider 时，尝试从 LLMProviderManager 拉取；
    # 带 scope 时按该域注册表同步（普通用户 agent 看得见自己的 provider）
    if scope:
        _sync_scope_once(scope)
    elif not router.providerCount():
        sync_llm_router()
    result = router.select_model(request_type, required_capabilities, scope=scope or "admin")
    if result is None and scope:
        _sync_scope_once(scope)
        result = router.select_model(request_type, required_capabilities, scope=scope)
    return result


# 请求类型到能力的映射
REQUEST_TYPE_CAPABILITIES: Dict[RequestType, List[ModelCapability]] = {
    RequestType.CHAT: [ModelCapability.TEXT],
    RequestType.IMAGE_UNDERSTANDING: [ModelCapability.VISION],
    RequestType.AUDIO_UNDERSTANDING: [ModelCapability.AUDIO],
    RequestType.VIDEO_UNDERSTANDING: [ModelCapability.VIDEO],
    RequestType.TEXT_TO_IMAGE: [ModelCapability.IMAGE_GENERATION],
    RequestType.IMAGE_TO_IMAGE: [ModelCapability.IMAGE_GENERATION],
    RequestType.TEXT_TO_VIDEO: [ModelCapability.VIDEO_GENERATION],
    RequestType.IMAGE_TO_VIDEO: [ModelCapability.VIDEO_GENERATION],
    RequestType.TEXT_TO_SPEECH: [ModelCapability.TTS],
    RequestType.SPEECH_TO_TEXT: [ModelCapability.STT],
}
