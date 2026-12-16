"""
MemoryRetrievalChain 深度模块 - 记忆检索责任链

提供统一的记忆检索管理接口，包括：
1. 责任链模式：支持多级降级
2. 质量评估：每个检索器返回质量分数
3. 缓存降级：完全不可用时返回缓存结果
4. 智能选择：基于质量分数选择最佳检索器

设计原则：
- 深度模块：小接口，深实现
- 责任链：一个接口，多个实现
- 质量监控：每个检索器都有质量评估
- 优雅降级：有状态的降级策略
"""

import asyncio
import hashlib
import os
import time
from neurova.core.logger import get_logger
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import (
    Any,
    Callable,
    Dict,
    List,
    Mapping,
    Optional,
    Protocol,
    Sequence,
    Tuple,
    runtime_checkable,
)

logger = get_logger(__name__)


#: M5：每源校准权重接融合层的回滚开关。默认 on；`off` 时权重恒 1.0，
#: 与接校准前逐位一致。样本侧仍只认 measured（见 source_calibration）。
SOURCE_WEIGHT_ENV = "NEUROVA_RECALL_SOURCE_WEIGHTS"
#: 权重缓存：事实采纳反馈变化慢，且每次融合都读库会拖慢热路径。
SOURCE_WEIGHT_CACHE_TTL = 60.0
_SOURCE_WEIGHT_CACHE: Dict[Tuple[str, str], Tuple[float, Dict[str, float]]] = {}
_SOURCE_WEIGHT_LOCK = threading.RLock()


def sourceWeightGateEnabled() -> bool:
    """每源校准权重是否生效（`off`/`0`/`false` 供 A/B 与回滚）。"""
    value = str(os.environ.get(SOURCE_WEIGHT_ENV) or "on").strip().lower()
    return value not in ("0", "off", "false", "no", "disabled")


def resetSourceCalibrationWeightCache() -> None:
    """清空每源权重缓存（A/B、回滚与测试的显式复位口）。"""
    with _SOURCE_WEIGHT_LOCK:
        _SOURCE_WEIGHT_CACHE.clear()


def _recordCanaryOutcome(context: Any, ok: bool) -> None:
    """把一次 on 融合结果计入 S3 金丝雀作用域窗口（仅 canary 开启时）。"""
    try:
        from neurova.agent.recall_canary import (
            canaryEnabled,
            recordCanaryOutcome,
        )

        if not canaryEnabled():
            return
        metadata = getattr(context, "metadata", None) or {}
        if not isinstance(metadata, Mapping):
            return
        tenant = str(metadata.get("tenant_id") or "").strip()
        agent = str(metadata.get("agent_id") or "").strip()
        if tenant or agent:
            recordCanaryOutcome(tenant, agent, success=bool(ok))
    except Exception as exc:  # noqa: BLE001 - 观测面故障不阻断检索
        logger.debug("记录召回金丝雀结果失败（不阻断检索）: %s", exc)


def _rowSourceOf(row: Any) -> str:
    """检索行的事实来源：行自带 `source` 优先，其次 `_source_profile.sourceType`。"""
    if isinstance(row, Mapping):
        source = row.get("source")
        if source:
            return str(source).strip().lower()
        for key in ("metadata", "qualifier"):
            block = row.get(key)
            if not isinstance(block, Mapping):
                continue
            profile = block.get("_source_profile")
            if isinstance(profile, Mapping) and profile.get("sourceType"):
                return str(profile["sourceType"]).strip().lower()
        return ""
    source = getattr(row, "source", None)
    if source:
        return str(source).strip().lower()
    metadata = getattr(row, "metadata", None)
    if isinstance(metadata, Mapping):
        profile = metadata.get("_source_profile")
        if isinstance(profile, Mapping) and profile.get("sourceType"):
            return str(profile["sourceType"]).strip().lower()
    return ""


def _loadSourceCalibrationWeights(agentId: str, tenantId: str) -> Dict[str, float]:
    """从 KnowledgeFactStore 的 adoption 样本算每源权重；失败如实回落空表。

    返回的是**带 measured 样本的源**（含权重恰好 1.0 的源），供调用方区分
    “该源测过但无偏”和“该源根本没测过”。任何异常都不阻断检索，只退化为
    全部 1.0（旧行为）。
    """
    if not sourceWeightGateEnabled():
        return {}
    cacheKey = (str(agentId or "default"), str(tenantId or "default"))
    now = time.monotonic()
    with _SOURCE_WEIGHT_LOCK:
        cached = _SOURCE_WEIGHT_CACHE.get(cacheKey)
        if cached is not None and now - cached[0] < SOURCE_WEIGHT_CACHE_TTL:
            return dict(cached[1])
    try:
        from neurova.knowledge.foundation.knowledge_facts import (
            get_knowledge_fact_store,
        )
        from neurova.benchmark.source_calibration import (
            fusionWeightsFromSamples,
            samplesFromFacts,
        )

        facts = get_knowledge_fact_store().searchableFacts(
            agentId=cacheKey[0], tenantId=cacheKey[1]
        )
        weights = fusionWeightsFromSamples(samplesFromFacts(facts))
    except Exception as exc:  # noqa: BLE001 - 校准权重是增强读数，失败不阻断检索
        logger.debug("[retrieval-shadow] source_weight_load_failed=%s", exc)
        weights = {}
    with _SOURCE_WEIGHT_LOCK:
        _SOURCE_WEIGHT_CACHE[cacheKey] = (now, dict(weights))
    return weights


def sourceCalibrationWeights(
    sources: Sequence[str], *, agentId: str = "default", tenantId: str = "default"
) -> Dict[str, float]:
    """按源名取校准权重；未 measured/样本不足/开关 off 一律 1.0。"""
    names = [str(source or "unknown").strip().lower() for source in sources or []]
    if not names:
        return {}
    measured = _loadSourceCalibrationWeights(agentId, tenantId)
    return {name: float(measured.get(name, 1.0)) for name in names}


def fusionWeightsForResults(
    results: Sequence[Any],
    *,
    agentId: str = "default",
    tenantId: str = "default",
) -> Dict[str, float]:
    """为一批检索结果生成 route → 权重。

    路由名本身命中 measured 源时直接取该源权重；否则按该结果返回行的
    `source`/`_source_profile.sourceType` 取均值——知识检索器的路由名是
    `KnowledgeRetriever`，事实来源却是 crm/erp 这类 sourceType，缺了这一段
    校准就只对同名路由生效，等于没接生产。
    """
    measured = _loadSourceCalibrationWeights(agentId, tenantId)
    weights: Dict[str, float] = {}
    for result in results or []:
        route = str(getattr(result, "source", "") or "unknown")
        direct = measured.get(route.strip().lower())
        if direct is not None:
            weights[route] = float(direct)
            continue
        rowWeights: List[float] = []
        for row in list(getattr(result, "memories", None) or []):
            source = _rowSourceOf(row)
            value = measured.get(source) if source else None
            if value is not None:
                rowWeights.append(float(value))
        weights[route] = (
            round(sum(rowWeights) / len(rowWeights), 4) if rowWeights else 1.0
        )
    return weights


class RetrievalQuality(Enum):
    """检索质量等级"""

    EXCELLENT = "excellent"  # 优秀 (0.9-1.0)
    GOOD = "good"  # 良好 (0.7-0.9)
    FAIR = "fair"  # 一般 (0.5-0.7)
    POOR = "poor"  # 较差 (0.3-0.5)
    FAILED = "failed"  # 失败 (0.0-0.3)


def qualityFromScore(score: float) -> RetrievalQuality:
    """通用画像：0.9 / 0.7 / 0.5 / 0.3（记忆/路由/缓存/降级四适配器共用）。"""
    if score >= 0.9:
        return RetrievalQuality.EXCELLENT
    if score >= 0.7:
        return RetrievalQuality.GOOD
    if score >= 0.5:
        return RetrievalQuality.FAIR
    if score >= 0.3:
        return RetrievalQuality.POOR
    return RetrievalQuality.FAILED


def qualityFromKnowledgeScore(score: float) -> RetrievalQuality:
    """知识/TKG 画像：0.9 / 0.7 / 0.4 / >0。

    与通用画像不同（0.4 与 >0 两档）是知识检索分数偏低时的既有语义，
    收口时按行为保留，不擅自统一到通用阈值（审计 2026-12-03 §5.5）。
    """
    if score >= 0.9:
        return RetrievalQuality.EXCELLENT
    if score >= 0.7:
        return RetrievalQuality.GOOD
    if score >= 0.4:
        return RetrievalQuality.FAIR
    if score > 0.0:
        return RetrievalQuality.POOR
    return RetrievalQuality.FAILED


class RetrievalStrategy(Enum):
    """检索策略"""

    CHAIN = "chain"  # 责任链（按优先级尝试）
    PARALLEL = "parallel"  # 并行（同时尝试所有检索器）
    BEST = "best"  # 最佳（选择质量最高的结果）
    FALLBACK = "fallback"  # 降级（主检索器失败时降级）


@dataclass
class RetrievalResult:
    """检索结果"""

    memories: List[Dict[str, Any]]
    source: str
    quality: float
    quality_level: RetrievalQuality
    retrieval_time: float  # 检索耗时（秒）
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    metadata: Optional[Dict[str, Any]] = None
    #: 质量三态：measured | unevidenced。默认 measured 保护既有构造器；
    #: `quality` 仍是 float（M1 契约：不得把字符串塞进分数）。
    quality_state: str = "measured"

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典"""
        return {
            "memories": self.memories,
            "source": self.source,
            "quality": self.quality,
            "quality_level": self.quality_level.value,
            "retrieval_time": self.retrieval_time,
            "timestamp": self.timestamp.isoformat(),
            "metadata": self.metadata,
            "quality_state": self.quality_state,
        }


@dataclass
class RetrievalContext:
    """检索上下文"""

    query: str
    limit: int = 10
    user_id: Optional[str] = None
    #: P1-10 残留实装：检索链身份形参透传（第 2 层）——显式覆盖位，缺省走
    #: ContextVar 唯一通道
    neuser_id: Optional[str] = None
    session_id: Optional[str] = None
    strategy: RetrievalStrategy = RetrievalStrategy.CHAIN
    min_quality: float = 0.3  # 最低质量要求
    metadata: Optional[Dict[str, Any]] = None
    timeout: float = 15.0  # C-2: 单次检索超时(秒)
    # 实时检索进度回调（UI 聊天界面显示检索过程用；不落盘不记录）
    # 回调签名: (event: Dict[str, Any]) -> None，异常由发射方吞掉
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None


@runtime_checkable
class Retriever(Protocol):
    """检索器协议"""

    @property
    def name(self) -> str:
        """检索器名称"""
        ...

    @property
    def priority(self) -> int:
        """优先级（数字越小优先级越高）"""
        ...

    async def retrieve(self, context: RetrievalContext) -> RetrievalResult:
        """执行检索"""
        ...

    def get_quality_score(self, results: List[Dict[str, Any]], query: str) -> float:
        """评估检索结果质量"""
        ...


def should_need_more_context(
    result: Optional["RetrievalResult"],
    min_quality: float = 0.5,
) -> bool:
    """判断检索结果是否不足以支撑回答（批次 4 / Adaptive Retrieval）。

    判定为"需要更多上下文"：
    - result 为 None，或
    - memories 为空，或
    - quality_level 为 POOR / FAILED，或
    - quality 分数低于 min_quality 阈值

    任何属性缺失按"需要"处理（宁可多查一次，不做静默假设）。
    """
    if result is None:
        return True
    memories = getattr(result, "memories", None) or []
    if not memories:
        return True
    # unevidenced＝没有读数，不等于低分：走“补证据/旧门控”，不按 0 分淘汰。
    if str(getattr(result, "quality_state", "measured") or "measured") == "unevidenced":
        return True
    level = str(getattr(result, "quality_level", ""))
    if level in (RetrievalQuality.POOR.value, RetrievalQuality.FAILED.value):
        return True
    quality = getattr(result, "quality", None)
    if not isinstance(quality, (int, float)):
        return True
    return float(quality) < min_quality


def qualityRankKey(result: "RetrievalResult") -> tuple:
    """排序键：measured 读数优先于 unevidenced；同态内仍按 float 分。"""
    state = str(getattr(result, "quality_state", "measured") or "measured")
    quality = getattr(result, "quality", 0.0)
    score = float(quality) if isinstance(quality, (int, float)) else 0.0
    return (state != "unevidenced", score)


def meetsMinQuality(result: Optional["RetrievalResult"], min_quality: float) -> bool:
    """链级质量门：`unevidenced` 不是低分，不按 0 分淘汰；空结果仍不通过。"""
    memories = getattr(result, "memories", None) or []
    if not memories:
        return False
    if str(getattr(result, "quality_state", "measured") or "measured") == "unevidenced":
        return True
    quality = getattr(result, "quality", None)
    if not isinstance(quality, (int, float)):
        return False
    return float(quality) >= float(min_quality)


class MemoryRetrievalChain:
    """
    记忆检索责任链

    提供统一的记忆检索管理接口，支持：
    1. 多级降级：按优先级尝试不同检索器
    2. 质量评估：每个检索器返回质量分数
    3. 缓存降级：完全不可用时返回缓存结果
    4. 智能选择：基于质量分数选择最佳检索器

    使用示例：
        chain = MemoryRetrievalChain()

        # 添加检索器
        chain.add_retriever(UnifiedRetrieverAdapter())
        chain.add_retriever(MoERetrieverAdapter())
        chain.add_retriever(CacheRetrieverAdapter())

        # 执行检索
        result = await chain.retrieve(RetrievalContext(
            query="用户输入",
            limit=10,
        ))

        print(f"检索质量: {result.quality_level.value}")
        print(f"检索源: {result.source}")
        print(f"结果数量: {len(result.memories)}")
    """

    #: S4：连续错误阈值；达到即熔断到 legacy（本实例生命周期内）。
    FUSION_CIRCUIT_THRESHOLD = 3

    def __init__(self):
        """初始化 MemoryRetrievalChain"""
        self._retrievers: List[Retriever] = []
        # S4（specs/2026-10-31-full-repo-defect-sweep-fixplan.md）：条目改为
        # (result, cached_at)——键含用户/agent 作用域（跨用户串味根因）且带 TTL
        # （陈旧结果永不过期的根因）。
        self._cache: OrderedDict[str, tuple] = OrderedDict()  # C-3: LRU 缓存
        self._cache_max_size: int = 200
        self._cache_ttl_seconds: float = 300.0
        self._statistics: Dict[str, Any] = {
            "total_retrievals": 0,
            "successful_retrievals": 0,
            "failed_retrievals": 0,
            "cache_hits": 0,
            "average_quality": 0.0,
            "_quality_sum": 0.0,  # C-4: 用单独计数做分母
            "_success_quality_count": 0,
        }
        self._stats_lock = threading.Lock()  # C-4: 统计更新加锁
        #: S1 shadow 观测面：只记录新融合秩与旧 top，不改返回结果。
        self.lastShadow: Dict[str, Any] = {}
        #: S4 熔断状态：连续错误达到阈值后，本实例回退 legacy。
        self._fusionErrorStreak = 0
        self._fusionCircuitOpen = False
        from neurova.agent.recall_coordinate import FusionWindow

        self._fusionWindow = FusionWindow()

        logger.debug("MemoryRetrievalChain initialized")

    def add_retriever(self, retriever: Retriever) -> None:
        """
        添加检索器

        参数:
            retriever: 检索器实例（需实现 Retriever 协议）
        """
        if not isinstance(retriever, Retriever):
            raise TypeError(f"Retriever must implement Retriever protocol, got {type(retriever)}")

        # 按优先级插入（数字越小优先级越高）
        inserted = False
        for i, existing in enumerate(self._retrievers):
            if retriever.priority < existing.priority:
                self._retrievers.insert(i, retriever)
                inserted = True
                break

        if not inserted:
            self._retrievers.append(retriever)

        logger.debug("Added retriever: %s (priority: %s)", retriever.name, retriever.priority)

    def remove_retriever(self, name: str) -> bool:
        """
        移除检索器

        参数:
            name: 检索器名称

        返回:
            True 表示移除成功，False 表示未找到
        """
        for i, retriever in enumerate(self._retrievers):
            if retriever.name == name:
                del self._retrievers[i]
                logger.debug("Removed retriever: %s", name)
                return True

        logger.warning("Retriever not found: %s", name)
        return False

    def get_retrievers(self) -> List[Retriever]:
        """获取所有检索器"""
        return self._retrievers.copy()

    async def retrieve(self, context: RetrievalContext) -> RetrievalResult:
        """
        执行检索（统一入口）

        参数:
            context: 检索上下文

        返回:
            RetrievalResult 实例
        """
        with self._stats_lock:
            self._statistics["total_retrievals"] += 1
        self.lastShadow = {}

        logger.info("Starting retrieval: query='%s...', strategy=%s", context.query[:50], context.strategy.value)

        try:
            if context.strategy == RetrievalStrategy.CHAIN:
                result = await self._retrieve_chain(context)
            elif context.strategy == RetrievalStrategy.PARALLEL:
                result = await self._retrieve_parallel(context)
            elif context.strategy == RetrievalStrategy.BEST:
                result = await self._retrieve_best(context)
            elif context.strategy == RetrievalStrategy.FALLBACK:
                result = await self._retrieve_fallback(context)
            else:
                raise ValueError(f"Unknown retrieval strategy: {context.strategy}")

            # 检查质量是否满足要求
            if not meetsMinQuality(result, context.min_quality):
                logger.warning("Retrieval quality %.2f < min_quality %.2f", result.quality, context.min_quality)
                # 尝试缓存降级
                cache_result = await self._retrieve_from_cache(context)
                if meetsMinQuality(cache_result, context.min_quality):
                    result = cache_result
                    # BUG#3: 质量不达标路径采用 cache_result 后补齐 cache_hits 统计
                    with self._stats_lock:
                        self._statistics["cache_hits"] += 1

            # 更新缓存
            self._update_cache(context, result)

            # C-1: 根据 result.source 判定成功/失败
            is_exhausted = result.source.endswith(("_exhausted", "_failed", "_all_failed")) or result.source == "no_retrievers"

            with self._stats_lock:
                if is_exhausted:
                    self._statistics["failed_retrievals"] += 1
                else:
                    self._statistics["successful_retrievals"] += 1
                    self._statistics["_quality_sum"] += result.quality
                    self._statistics["_success_quality_count"] += 1
                    # C-4: 用成功计数做分母
                    count = self._statistics["_success_quality_count"]
                    self._statistics["average_quality"] = self._statistics["_quality_sum"] / count if count > 0 else 0.0

            logger.info(
                f"Retrieval completed: source={result.source}, quality={result.quality_level.value}, memories={len(result.memories)}"
            )

            return result

        except Exception as e:
            logger.error("Retrieval failed: %s", e)
            with self._stats_lock:
                self._statistics["failed_retrievals"] += 1

            # 尝试缓存降级
            cache_result = await self._retrieve_from_cache(context)
            if cache_result:
                with self._stats_lock:
                    self._statistics["cache_hits"] += 1
                return cache_result

            # 返回空结果
            return RetrievalResult(
                memories=[],
                source="error",
                quality=0.0,
                quality_level=RetrievalQuality.FAILED,
                retrieval_time=0.0,
                metadata={"error": str(e)},
            )

    def get_statistics(self) -> Dict[str, Any]:
        """获取统计信息"""
        return self._statistics.copy()

    def clear_cache(self) -> int:
        """清空缓存"""
        count = len(self._cache)
        self._cache.clear()
        logger.debug("Cleared cache: %s entries", count)
        return count

    # ================================================================
    # 内部方法
    # ================================================================

    def _fusionWeights(
        self, results: Sequence[RetrievalResult], context: RetrievalContext
    ) -> Dict[str, float]:
        """M5：按请求作用域取每源校准权重交给 M1 融合。"""
        metadata = context.metadata if isinstance(context.metadata, Mapping) else {}
        return fusionWeightsForResults(
            results,
            agentId=str(metadata.get("agent_id") or "default"),
            tenantId=str(metadata.get("tenant_id") or "default"),
        )

    def _recordShadow(
        self,
        result: RetrievalResult,
        validResults: List[RetrievalResult],
        context: RetrievalContext,
    ) -> None:
        """S1：在副本上算新融合，只记录，不改 `result`。"""
        from neurova.agent.recall_coordinate import (
            memoryKey,
            fusionModeForContext,
            fuseRecallSources,
        )

        mode = fusionModeForContext(context)
        if mode == "on":
            legacyTop = [memoryKey(row) for row in result.memories[: context.limit]]
            if not self.lastShadow:
                self.lastShadow = {
                    "fusion_mode": "on",
                    "fusion_state": "legacy_single",
                }
            self.lastShadow["legacyTop"] = legacyTop
            return

        if mode not in ("shadow", "on") or not validResults:
            return
        try:
            weights = self._fusionWeights(validResults, context)
            shadow = fuseRecallSources(
                validResults, limit=context.limit, weights=weights
            )
        except Exception as exc:  # noqa: BLE001 - shadow 是观测面，失败不阻断检索
            self.lastShadow = {"error": f"{type(exc).__name__}: {exc}"}
            logger.warning("[retrieval-shadow] shadow_error=%s", self.lastShadow["error"])
            return
        divergence = shadow.get("divergence", {}) or {}
        shadowTop = [memoryKey(row) for row in shadow.get("shadow", [])]
        self.lastShadow = {
            "legacyTop": [memoryKey(row) for row in result.memories[: context.limit]],
            "shadowTop": shadowTop,
            "candidateCount": shadow.get("candidateCount", 0),
            "routes": shadow.get("routes", []),
            "weights": weights,
            "topOverlap": divergence.get("topOverlap"),
            "kendallTau": divergence.get("kendallTau"),
            "fusion_state": "ok" if shadowTop else "fallback_unevidenced",
            "divergence": divergence,
        }
        logger.info(
            "[retrieval-shadow] legacy=%s shadow=%s candidates=%s routes=%s "
            "topOverlap=%s kendallTau=%s",
            self.lastShadow["legacyTop"],
            self.lastShadow["shadowTop"],
            self.lastShadow["candidateCount"],
            self.lastShadow["routes"],
            self.lastShadow.get("topOverlap"),
            self.lastShadow.get("kendallTau"),
        )

    async def _retrieve_chain(self, context: RetrievalContext) -> RetrievalResult:
        """
        责任链检索：按优先级尝试，第一个成功即返回。

        补充检索器（KnowledgeRetriever）：即使主检索命中，也会执行知识库检索，
        将与 query 相关的知识条目合并追加到结果（保证知识库内容可用）。
        """
        primary_result: Optional[RetrievalResult] = None
        supplement_result: Optional[RetrievalResult] = None
        accepted_results: List[RetrievalResult] = []
        from neurova.agent.recall_coordinate import fusionModeForContext

        mode = fusionModeForContext(context)
        for retriever in self._retrievers:
            try:
                logger.debug("Trying retriever: %s", retriever.name)
                start_time = time.monotonic()

                # 实时进度：检索器开始（UI 聊天界面显示检索过程，不落盘）
                progress_cb = getattr(context, "progress_callback", None)
                if progress_cb:
                    try:
                        progress_cb({"stage": "retriever_start", "retriever": retriever.name})
                    except Exception as exc:  # noqa: BLE001 - 进度回调失败不阻断检索
                        logger.debug("progress_callback(retriever_start) 失败: %s", exc)

                # C-2: 添加超时控制
                try:
                    result = await asyncio.wait_for(
                        retriever.retrieve(context), timeout=context.timeout
                    )
                except asyncio.TimeoutError:
                    logger.warning("Retriever %s timed out after %.1fs", retriever.name, context.timeout)
                    if progress_cb:
                        try:
                            progress_cb({"stage": "retriever_timeout", "retriever": retriever.name})
                        except Exception as exc:  # noqa: BLE001
                            logger.debug("progress_callback(retriever_timeout) 失败: %s", exc)
                    continue

                elapsed = time.monotonic() - start_time
                result.retrieval_time = elapsed

                # 实时进度：检索器完成（命中数/耗时）
                if progress_cb:
                    try:
                        progress_cb(
                            {
                                "stage": "retriever_done",
                                "retriever": retriever.name,
                                "count": len(result.memories),
                                "ms": round(elapsed * 1000, 1),
                                "accepted": meetsMinQuality(result, context.min_quality),
                            }
                        )
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("progress_callback(retriever_done) 失败: %s", exc)

                if meetsMinQuality(result, context.min_quality):
                    accepted_results.append(result)
                    # 知识库检索器作为补充源：即使主检索命中，也保留知识结果
                    # 并继续执行（不提前返回），最终合并知识条目到主结果
                    if retriever.name == "KnowledgeRetriever":
                        supplement_result = result
                    else:
                        # 批 C2：主源已找到时不再被后续检索器覆写——
                        # Annotation(quality=1.0) 命中后被 MoE(0.35) 顶掉是
                        # 人为降级，修前无"主源已找到"标记
                        if primary_result is None:
                            primary_result = result
                        # 非知识检索器命中即视为主源完成，但让知识检索器仍有机会执行
                        # 知识检索器优先级 25，位于 Cache(30) 之前
                        if mode != "on" and not any(
                            r.name == "KnowledgeRetriever" for r in self._retrievers
                        ):
                            self._recordShadow(result, accepted_results, context)
                            return result
                else:
                    logger.debug("Retriever %s returned insufficient results", retriever.name)

            except Exception as e:
                logger.warning("Retriever %s failed: %s", retriever.name, e)
                if getattr(context, "progress_callback", None):
                    try:
                        context.progress_callback({"stage": "retriever_error", "retriever": retriever.name})
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("progress_callback(retriever_error) 失败: %s", exc)
                continue

        if mode == "on" and len(accepted_results) > 1:
            from neurova.agent.recall_coordinate import (
                memoryKey,
                fuseRecallSources,
            )

            if self._fusionWindow.shouldTrip():
                self._fusionCircuitOpen = True
            if self._fusionCircuitOpen:
                self.lastShadow = {
                    "fusion_mode": "on",
                    "fusion_state": "fallback_circuit_open",
                    "fusionWindow": self._fusionWindow.readout(),
                }
                logger.warning(
                    "[retrieval-shadow] on_fallback=circuit_open window=%s",
                    self.lastShadow["fusionWindow"],
                )
            else:
                started = time.monotonic()
                try:
                    weights = self._fusionWeights(accepted_results, context)
                    fused = fuseRecallSources(
                        accepted_results, limit=context.limit, weights=weights
                    )
                except Exception as exc:  # noqa: BLE001 - 熔断降级，不阻断检索
                    elapsedMs = (time.monotonic() - started) * 1000.0
                    self._fusionWindow.record(False, elapsedMs)
                    _recordCanaryOutcome(context, False)
                    self._fusionErrorStreak += 1
                    if self._fusionErrorStreak >= self.FUSION_CIRCUIT_THRESHOLD:
                        self._fusionCircuitOpen = True
                    self.lastShadow = {
                        "fusion_mode": "on",
                        "fusion_state": "fallback_error",
                        "error": f"{type(exc).__name__}: {exc}",
                        "errorStreak": self._fusionErrorStreak,
                        "fusionWindow": self._fusionWindow.readout(),
                    }
                    logger.warning(
                        "[retrieval-shadow] on_fallback=error error=%s streak=%s",
                        self.lastShadow["error"],
                        self._fusionErrorStreak,
                    )
                else:
                    elapsedMs = (time.monotonic() - started) * 1000.0
                    self._fusionWindow.record(True, elapsedMs)
                    _recordCanaryOutcome(context, True)
                    if self._fusionWindow.shouldTrip():
                        self._fusionCircuitOpen = True
                    self._fusionErrorStreak = 0
                    shadow_rows = list(fused.get("shadow") or [])
                    if shadow_rows:
                        best = max(accepted_results, key=qualityRankKey)
                        fused_result = RetrievalResult(
                            memories=shadow_rows,
                            source="recall_fusion_v2",
                            quality=best.quality,
                            quality_level=best.quality_level,
                            quality_state=best.quality_state,
                            retrieval_time=max(
                                r.retrieval_time for r in accepted_results
                            ),
                            metadata={
                                "recall_fusion": {
                                    "routes": fused.get("routes", []),
                                    "coordinates": fused.get("coordinates", []),
                                    "candidateCount": fused.get("candidateCount", 0),
                                    "weights": weights,
                                    "shadowTop": [
                                        memoryKey(row) for row in shadow_rows
                                    ],
                                }
                            },
                        )
                        divergence = fused.get("divergence", {}) or {}
                        self.lastShadow = {
                            "fusion_mode": "on",
                            "fusion_state": "ok",
                            "shadowTop": [
                                memoryKey(row) for row in shadow_rows
                            ],
                            "candidateCount": fused.get("candidateCount", 0),
                            "routes": fused.get("routes", []),
                            "weights": weights,
                            "topOverlap": divergence.get("topOverlap"),
                            "kendallTau": divergence.get("kendallTau"),
                            "divergence": divergence,
                            "fusionWindow": self._fusionWindow.readout(),
                        }
                        logger.info(
                            "[retrieval-shadow] on top=%s candidates=%s routes=%s "
                            "topOverlap=%s kendallTau=%s",
                            self.lastShadow["shadowTop"],
                            self.lastShadow["candidateCount"],
                            self.lastShadow["routes"],
                            self.lastShadow.get("topOverlap"),
                            self.lastShadow.get("kendallTau"),
                        )
                        return fused_result
                    divergence = fused.get("divergence", {}) or {}
                    self.lastShadow = {
                        "fusion_mode": "on",
                        "fusion_state": "fallback_unevidenced",
                        "shadowTop": [],
                        "candidateCount": fused.get("candidateCount", 0),
                        "routes": fused.get("routes", []),
                        "divergence": divergence,
                        "fusionWindow": self._fusionWindow.readout(),
                    }
                    logger.info(
                        "[retrieval-shadow] on_fallback=unevidenced candidates=%s routes=%s",
                        self.lastShadow["candidateCount"],
                        self.lastShadow["routes"],
                    )

        # 合并：主检索结果 + 知识库补充结果（知识命中时追加，保证知识可用）
        if primary_result is not None and supplement_result is not None:
            merged_memories = list(primary_result.memories)
            # 去重（按 memory_id/knowledge_id/content）
            seen = {m.get("memory_id") or m.get("content") for m in merged_memories}
            for k in supplement_result.memories:
                key = k.get("memory_id") or k.get("knowledge_id") or k.get("content")
                if key not in seen:
                    merged_memories.append(k)
                    seen.add(key)
            # 知识并入后质量略升（不虚高，取主结果质量）
            mergedMetadata: Dict[str, Any] = {
                ** (primary_result.metadata or {}),
                "knowledge_supplement": len(supplement_result.memories),
                "lineage_ids": list(dict.fromkeys(
                    list((primary_result.metadata or {}).get("lineage_ids") or [])
                    + list((supplement_result.metadata or {}).get("lineage_ids") or [])
                )),
            }
            # 歧义载荷来自知识路（W4）：合并时不许静默丢——丢了就是"算了但没人看得见"
            supplementAmbiguity = (supplement_result.metadata or {}).get("ambiguity")
            if supplementAmbiguity:
                mergedMetadata["ambiguity"] = supplementAmbiguity
            merged = RetrievalResult(
                memories=merged_memories,
                source=f"{primary_result.source}+KnowledgeRetriever",
                quality=primary_result.quality,
                quality_level=primary_result.quality_level,
                retrieval_time=primary_result.retrieval_time,
                metadata=mergedMetadata,
            )
            self._recordShadow(merged, accepted_results, context)
            return merged

        # 知识独立命中（主源未命中）
        if supplement_result is not None:
            self._recordShadow(supplement_result, accepted_results, context)
            return supplement_result

        # 主源命中（无知识补充）
        if primary_result is not None:
            self._recordShadow(primary_result, accepted_results, context)
            return primary_result

        # 所有检索器都失败，返回空结果
        return RetrievalResult(
            memories=[],
            source="chain_exhausted",
            quality=0.0,
            quality_level=RetrievalQuality.FAILED,
            retrieval_time=0.0,
        )

    async def _retrieve_parallel(self, context: RetrievalContext) -> RetrievalResult:
        """
        并行检索：同时尝试所有检索器，选择最佳结果

        参数:
            context: 检索上下文

        返回:
            RetrievalResult 实例
        """
        if not self._retrievers:
            return RetrievalResult(
                memories=[],
                source="no_retrievers",
                quality=0.0,
                quality_level=RetrievalQuality.FAILED,
                retrieval_time=0.0,
            )

        start_time = time.monotonic()

        # 并行执行所有检索器
        tasks = []
        for retriever in self._retrievers:
            tasks.append(self._safe_retrieve(retriever, context))

        results = await asyncio.gather(*tasks, return_exceptions=True)

        # 过滤有效结果
        valid_results = []
        for result in results:
            if isinstance(result, RetrievalResult) and result.memories:
                valid_results.append(result)

        if not valid_results:
            return RetrievalResult(
                memories=[],
                source="parallel_all_failed",
                quality=0.0,
                quality_level=RetrievalQuality.FAILED,
                retrieval_time=time.monotonic() - start_time,
            )

        # M1 新融合接管并行链：多源并列时用统一坐标融合，不再走旧链级 RRF。
        from neurova.agent.recall_coordinate import (
            fusionModeForContext,
            fuseRecallSources,
        )

        if fusionModeForContext(context) == "on" and len(valid_results) > 1:
            weights = self._fusionWeights(valid_results, context)
            fusion = fuseRecallSources(
                valid_results, limit=context.limit, weights=weights
            )
            shadowRows = list(fusion.get("shadow") or [])
            if shadowRows:
                best = max(valid_results, key=qualityRankKey)
                fused_result = RetrievalResult(
                    memories=shadowRows,
                    source="recall_fusion_v2",
                    quality=best.quality,
                    quality_level=best.quality_level,
                    quality_state=best.quality_state,
                    retrieval_time=time.monotonic() - start_time,
                    metadata={
                        "recall_fusion": {
                            "routes": fusion.get("routes") or [],
                            "coordinates": fusion.get("coordinates") or [],
                            "candidateCount": fusion.get("candidateCount"),
                            "weights": weights,
                        },
                        "retriever_type": "recall_fusion_v2",
                    },
                )
                self._recordShadow(fused_result, valid_results, context)
                return fused_result

        # 选择质量最高的结果（单源/融合无结果时的旧行为）
        best_result = max(valid_results, key=qualityRankKey)
        best_result.retrieval_time = time.monotonic() - start_time

        self._recordShadow(best_result, valid_results, context)
        return best_result

    async def _retrieve_best(self, context: RetrievalContext) -> RetrievalResult:
        """
        最佳检索：尝试所有检索器，返回质量最高的结果（即使低于 min_quality）

        参数:
            context: 检索上下文

        返回:
            RetrievalResult 实例
        """
        all_results = []
        start_time = time.monotonic()

        for retriever in self._retrievers:
            try:
                # BUG#2: _retrieve_best 同样需要尊重 context.timeout
                try:
                    result = await asyncio.wait_for(
                        retriever.retrieve(context), timeout=context.timeout
                    )
                except asyncio.TimeoutError:
                    logger.warning(
                        "Retriever %s timed out after %.1fs (best)",
                        retriever.name,
                        context.timeout,
                    )
                    continue
                result.retrieval_time = time.monotonic() - start_time
                all_results.append(result)
            except Exception as e:
                logger.warning("Retriever %s failed: %s", retriever.name, e)
                continue

        if not all_results:
            return RetrievalResult(
                memories=[],
                source="best_all_failed",
                quality=0.0,
                quality_level=RetrievalQuality.FAILED,
                retrieval_time=time.monotonic() - start_time,
            )

        # 选择质量最高的结果
        best_result = max(all_results, key=qualityRankKey)
        return best_result

    async def _retrieve_fallback(self, context: RetrievalContext) -> RetrievalResult:
        """
        降级检索：主检索器失败时降级到备用检索器

        参数:
            context: 检索上下文

        返回:
            RetrievalResult 实例
        """
        if not self._retrievers:
            return RetrievalResult(
                memories=[],
                source="no_retrievers",
                quality=0.0,
                quality_level=RetrievalQuality.FAILED,
                retrieval_time=0.0,
            )

        start_time = time.monotonic()

        # 尝试主检索器（第一个）
        primary_retriever = self._retrievers[0]
        try:
            logger.debug("Trying primary retriever: %s", primary_retriever.name)
            # BUG#2: 主检索器同样需要尊重 context.timeout
            try:
                result = await asyncio.wait_for(
                    primary_retriever.retrieve(context), timeout=context.timeout
                )
            except asyncio.TimeoutError:
                logger.warning(
                    "Primary retriever %s timed out after %.1fs",
                    primary_retriever.name,
                    context.timeout,
                )
                result = None
            if result is not None:
                result.retrieval_time = time.monotonic() - start_time

                if meetsMinQuality(result, context.min_quality):
                    return result
                else:
                    logger.debug("Primary retriever %s failed quality check", primary_retriever.name)

        except Exception as e:
            logger.warning("Primary retriever %s failed: %s", primary_retriever.name, e)

        # 降级到备用检索器
        for retriever in self._retrievers[1:]:
            try:
                logger.debug("Falling back to retriever: %s", retriever.name)
                # BUG#2: 备用检索器同样需要尊重 context.timeout
                try:
                    result = await asyncio.wait_for(
                        retriever.retrieve(context), timeout=context.timeout
                    )
                except asyncio.TimeoutError:
                    logger.warning(
                        "Fallback retriever %s timed out after %.1fs",
                        retriever.name,
                        context.timeout,
                    )
                    continue
                result.retrieval_time = time.monotonic() - start_time

                # BUG#5: 备用检索器也要检查 quality >= min_quality(与 _retrieve_chain:326 对齐)
                if meetsMinQuality(result, context.min_quality):
                    return result
                else:
                    logger.debug("Fallback retriever %s failed quality check", retriever.name)

            except Exception as e:
                logger.warning("Fallback retriever %s failed: %s", retriever.name, e)
                continue

        # 所有检索器都失败
        return RetrievalResult(
            memories=[],
            source="fallback_exhausted",
            quality=0.0,
            quality_level=RetrievalQuality.FAILED,
            retrieval_time=time.monotonic() - start_time,
        )

    async def _safe_retrieve(self, retriever: Retriever, context: RetrievalContext) -> Optional[RetrievalResult]:
        """安全执行检索（捕获异常）"""
        try:
            result = await retriever.retrieve(context)
            return result
        except Exception as e:
            logger.warning("Retriever %s failed: %s", retriever.name, e)
            return None

    async def _retrieve_from_cache(self, context: RetrievalContext) -> Optional[RetrievalResult]:
        """从缓存检索(LRU: 命中时移到末尾；S4：键带作用域、条目带 TTL)"""
        cache_key = self._get_cache_key(context)
        entry = self._cache.get(cache_key)
        if entry is None:
            return None
        cached, cached_at = entry
        if time.monotonic() - cached_at > self._cache_ttl_seconds:
            # S4：过期条目失效重检，不再让陈旧结果永生
            self._cache.pop(cache_key, None)
            logger.debug("Cache expired for query: %s...", context.query[:50])
            return None
        # C-3: LRU — 命中时移到末尾
        self._cache.move_to_end(cache_key)
        logger.debug("Cache hit for query: %s...", context.query[:50])
        return cached

    def _update_cache(self, context: RetrievalContext, result: RetrievalResult) -> None:
        """更新缓存(LRU: 超限时淘汰最旧条目；S4：键带作用域、带落缓存时刻)"""
        if (result.memories and result.quality_state == "measured"
                and result.quality > 0.5):  # 只缓存有证据的高质量结果
            cache_key = self._get_cache_key(context)
            self._cache[cache_key] = (result, time.monotonic())
            # C-3: 新条目移到末尾
            self._cache.move_to_end(cache_key)

            # 限制缓存大小
            while len(self._cache) > self._cache_max_size:
                # C-3: LRU — 淘汰最旧(第一个)条目
                self._cache.popitem(last=False)

    def _get_cache_key(self, context: RetrievalContext) -> str:
        """C-3: 生成缓存键；S4：键含 user/agent/tenant 作用域——同一 agent 服务
        多用户时，缓存必须按请求者隔离（跨用户记忆泄漏的根因在键缺失维度）。"""
        normalized = context.query.strip().lower()
        metadata = context.metadata or {}
        scope = "|".join([
            str(context.user_id or ""),
            str(metadata.get("agent_id") or ""),
            str(metadata.get("tenant_id") or ""),
        ])
        return hashlib.md5(f"{scope}|{normalized}".encode("utf-8")).hexdigest()

    def __repr__(self) -> str:
        """字符串表示"""
        return f"MemoryRetrievalChain(retrievers={len(self._retrievers)})"
