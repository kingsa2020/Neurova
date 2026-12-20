"""
Neurova 统一记忆检索引擎 — 多维融合 + 意图钻取

架构：
  Phase 1: 多维融合召回 — 5通道并行，多信号加权排序
  Phase 2: 意图驱动钻取 — 从种子记忆沿关系路径定向深入

核心理念：
  不是"搜索"，而是"浮现"——热的、情感的、相关的记忆自然浮现
  不是"遍历"，而是"钻探"——有意图、有方向、可解释地深入
"""

import asyncio
import contextvars
import datetime
import json
import math
import os
import threading
import time
from neurova.core.logger import get_logger
from neurova.memory_discipline import (
    DISCIPLINE_RECALL_META_KEY,
    disciplineRecallMultiplier,
    disciplineRecallTag,
    disciplineStatusOf,
    memoryDisciplineEnabled,
)
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError, as_completed
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = get_logger(__name__)

# M-13: 插件通道挂起曾永久阻塞召回 —— 协程线程 join 与 gather 均无超时。
# gather 层统一走 recall 链路 self.timeout_seconds（与 _phase1_multichannel_recall
# 的 as_completed(timeout=) 先例同口径）；此处为协程等待的模块级兜底值。
_COROUTINE_JOIN_TIMEOUT_SECONDS = 12.0
_PLUGIN_RECALL_JOIN_GRACE_SECONDS = 5.0


# ────── B-10: 召回专用常驻事件循环线程 ──────
# 历史：BUG-5 用"每次派生新线程 + asyncio.run()"，M-13 补 join 超时。但每轮
# chat 召回都要新建线程+事件循环（churn），且 join 超时后线程被弃置、协程
# 不可取消 —— 插件挂起场景线程渐进堆积。现改为模块级常驻单事件循环线程
# （daemon、懒启动、永久运行），投递用 run_coroutine_threadsafe + 有界等待。
_recall_loop_holder: Dict[str, Any] = {}
_recall_loop_lock = threading.Lock()


def _get_recall_loop() -> "asyncio.AbstractEventLoop":
    """取（或懒启动）召回共享事件循环；线程存活即视为有效。"""
    with _recall_loop_lock:
        entry = _recall_loop_holder.get("entry")
        if entry is not None:
            loop, thread = entry
            if thread.is_alive():
                return loop
        loop = asyncio.new_event_loop()
        thread = threading.Thread(
            target=loop.run_forever, name="neurova-recall-loop", daemon=True
        )
        thread.start()
        _recall_loop_holder["entry"] = (loop, thread)
        return loop


def shutdown_recall_loop(timeout: float = 5.0) -> None:
    """停机收口：取消共享 loop 上残留协程并停止线程（测试/进程退出用）。"""
    with _recall_loop_lock:
        entry = _recall_loop_holder.pop("entry", None)
    if entry is None:
        return
    loop, thread = entry

    async def _drain():
        current = asyncio.current_task()
        pending = [t for t in asyncio.all_tasks(loop) if t is not current]
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    try:
        asyncio.run_coroutine_threadsafe(_drain(), loop).result(timeout=timeout)
    except Exception:  # noqa: BLE001 - 收口尽力而为
        pass
    loop.call_soon_threadsafe(loop.stop)
    thread.join(timeout=timeout)
    loop.close()


# ────── Enums ──────


class RecallChannel(Enum):
    """检索通道"""

    TEMPERATURE = "temperature"  # 温度通道（热记忆优先）
    TEXT = "text"  # 文本通道（语义相似度）
    CATEGORY = "category"  # 分类通道（同类别记忆）
    GRAPH = "graph"  # 图通道（关系图谱）
    EMOTION = "emotion"  # 情感通道（情感相似度）
    VOICE = "voice"  # 语音通道（语音转写记忆）
    TEMPORAL = "temporal"  # 时间窗通道（T2：occurred_at 窗过滤+分桶 spread）


class DrillIntent(Enum):
    """钻取意图"""

    EXPLORE = "explore"  # 探索（发现新知识）
    DEEPEN = "deepen"  # 深化（深入理解）
    CONNECT = "connect"  # 连接（建立关联）
    CONTRAST = "contrast"  # 对比（寻找差异）
    VALIDATE = "validate"  # 验证（确认事实）


class QueryIntent(Enum):
    """查询意图 — 决定检索策略选择"""

    FACTUAL = "factual"  # 事实查询（精确匹配）
    TEMPORAL = "temporal"  # 时间查询（时间敏感）
    CAUSAL = "causal"  # 因果查询（因果推理）
    COMPARATIVE = "comparative"  # 比较查询（多维对比）
    EXPLORATORY = "exploratory"  # 探索查询（广泛发现）
    UNKNOWN = "unknown"  # 未知意图


class QueryIntentDetector:
    """查询意图检测器

    基于关键词匹配检测查询意图，支持中英文。
    每个意图维护一组关键词，通过计分选择最佳匹配。
    """

    INTENT_KEYWORDS = {
        QueryIntent.TEMPORAL: [
            # 英文
            "when",
            "time",
            "date",
            "before",
            "after",
            "during",
            "recently",
            "lately",
            "ago",
            "last",
            "next",
            "today",
            "yesterday",
            "tomorrow",
            "latest",
            "recent",
            "history",
            "timeline",
            "schedule",
            # 中文
            "什么时候",
            "时间",
            "日期",
            "之前",
            "之后",
            "期间",
            "最近",
            "以来",
            "昨天",
            "今天",
            "明天",
            "上次",
            "下次",
            "历史",
            "时间线",
        ],
        QueryIntent.CAUSAL: [
            # 英文
            "why",
            "because",
            "cause",
            "reason",
            "result",
            "lead to",
            "due to",
            "effect",
            "consequence",
            "impact",
            "how did",
            "what caused",
            "therefore",
            "hence",
            "consequently",
            # 中文
            "为什么",
            "原因",
            "导致",
            "因为",
            "结果",
            "影响",
            "因素",
            "故而",
            "因此",
            "之所以",
            "造成",
            "引发",
            "致使",
        ],
        QueryIntent.COMPARATIVE: [
            # 英文
            "compare",
            "difference",
            "vs",
            "versus",
            "better",
            "worse",
            "similar",
            "different",
            "alternative",
            "which",
            "prefer",
            "advantage",
            "disadvantage",
            "pros",
            "cons",
            "trade-off",
            # 中文
            "比较",
            "对比",
            "区别",
            "差异",
            "哪个",
            "更好",
            "更差",
            "类似",
            "不同",
            "替代",
            "优势",
            "劣势",
            "优缺点",
            "权衡",
        ],
        QueryIntent.EXPLORATORY: [
            # 英文
            "explore",
            "discover",
            "find",
            "search",
            "look for",
            "what",
            "how",
            "tell me about",
            "describe",
            "explain",
            "overview",
            "introduction",
            "learn",
            "understand",
            "know about",
            # 中文
            "什么是",
            "介绍",
            "描述",
            "解释",
            "概述",
            "了解",
            "探索",
            "发现",
            "查找",
            "搜索",
            "学习",
            "理解",
            "知道",
            "知识",
        ],
        QueryIntent.FACTUAL: [
            # 英文
            "who",
            "where",
            "how many",
            "how much",
            "exact",
            "specific",
            "define",
            "definition",
            "name",
            "list",
            "count",
            # 中文
            "谁",
            "哪里",
            "多少",
            "具体",
            "定义",
            "名称",
            "列表",
            "数量",
            "确切",
            "精确",
            "几个",
            "哪些",
        ],
    }

    def detect_intent(self, query: str) -> QueryIntent:
        """检测查询意图

        Args:
            query: 查询文本

        Returns:
            QueryIntent: 检测到的意图
        """
        if not query or not query.strip():
            return QueryIntent.UNKNOWN

        scores = {}
        for intent, keywords in self.INTENT_KEYWORDS.items():
            score = self._score_keywords(query, keywords)
            scores[intent] = score

        best_intent = max(scores, key=scores.get)
        if scores[best_intent] > 0:
            return best_intent

        return QueryIntent.EXPLORATORY  # 默认探索意图

    def get_intent_confidence(self, query: str, intent: QueryIntent) -> float:
        """获取指定意图的置信度

        Args:
            query: 查询文本
            intent: 意图类型

        Returns:
            float: 置信度 (0.0 - 1.0)
        """
        if not query or not query.strip():
            return 0.0

        keywords = self.INTENT_KEYWORDS.get(intent, [])
        if not keywords:
            return 0.0

        score = self._score_keywords(query, keywords)

        # 计算所有意图的总分用于归一化
        total_score = sum(self._score_keywords(query, kw) for kw in self.INTENT_KEYWORDS.values())

        if total_score == 0:
            return 0.0

        # 置信度 = 该意图得分 / 总分（归一化）
        raw_confidence = score / total_score

        # 多关键词匹配提升置信度
        matched_count = sum(1 for kw in keywords if kw.lower() in query.lower())
        boost = min(0.3, matched_count * 0.1)

        return min(1.0, raw_confidence + boost)

    @staticmethod
    def _score_keywords(query: str, keywords: List[str]) -> int:
        """计算查询与关键词列表的匹配分数

        Args:
            query: 查询文本
            keywords: 关键词列表

        Returns:
            int: 匹配分数
        """
        query_lower = query.lower()
        score = 0
        for keyword in keywords:
            if keyword.lower() in query_lower:
                # 长关键词权重更高
                score += len(keyword)
        return score


class IntentAwareRecallStrategy:
    """意图感知检索策略

    为每种查询意图维护独立的通道权重和检索参数，
    使检索引擎能根据意图自适应调整检索行为。
    """

    # 意图 → 通道权重（总和 = 1.0）。T2：TEMPORAL 键入表，各意图原有权重
    # 按 0.85 等比缩放腾出 0.15（和=1 契约不破）。
    # 注意：volume_renderer.VolumeRenderer 另有一份字符串键的 INTENT_CHANNEL_WEIGHTS，
    # 那是**渲染层**的通道权重——数值不同、语义不同层（2026-11-19 逐值比对确证），
    # 两表不是重复实现，勿按"第二份定义"合并（fullrepo 审计 2026-11-18 复核注记）。
    INTENT_CHANNEL_WEIGHTS: Dict[QueryIntent, Dict[RecallChannel, float]] = {
        QueryIntent.FACTUAL: {
            RecallChannel.TEMPERATURE: 0.17,
            RecallChannel.TEXT: 0.34,
            RecallChannel.CATEGORY: 0.17,
            RecallChannel.GRAPH: 0.085,
            RecallChannel.EMOTION: 0.0425,
            RecallChannel.VOICE: 0.0425,
            RecallChannel.TEMPORAL: 0.15,
        },
        QueryIntent.TEMPORAL: {
            RecallChannel.TEMPERATURE: 0.425,
            RecallChannel.TEXT: 0.1275,
            RecallChannel.CATEGORY: 0.085,
            RecallChannel.GRAPH: 0.085,
            RecallChannel.EMOTION: 0.085,
            RecallChannel.VOICE: 0.0425,
            RecallChannel.TEMPORAL: 0.15,
        },
        QueryIntent.CAUSAL: {
            RecallChannel.TEMPERATURE: 0.085,
            RecallChannel.TEXT: 0.1275,
            RecallChannel.CATEGORY: 0.085,
            RecallChannel.GRAPH: 0.425,
            RecallChannel.EMOTION: 0.085,
            RecallChannel.VOICE: 0.0425,
            RecallChannel.TEMPORAL: 0.15,
        },
        QueryIntent.COMPARATIVE: {
            RecallChannel.TEMPERATURE: 0.085,
            RecallChannel.TEXT: 0.2125,
            RecallChannel.CATEGORY: 0.2975,
            RecallChannel.GRAPH: 0.1275,
            RecallChannel.EMOTION: 0.085,
            RecallChannel.VOICE: 0.0425,
            RecallChannel.TEMPORAL: 0.15,
        },
        QueryIntent.EXPLORATORY: {
            RecallChannel.TEMPERATURE: 0.17,
            RecallChannel.TEXT: 0.2125,
            RecallChannel.CATEGORY: 0.1275,
            RecallChannel.GRAPH: 0.17,
            RecallChannel.EMOTION: 0.085,
            RecallChannel.VOICE: 0.085,
            RecallChannel.TEMPORAL: 0.15,
        },
        QueryIntent.UNKNOWN: {
            RecallChannel.TEMPERATURE: 0.2125,
            RecallChannel.TEXT: 0.255,
            RecallChannel.CATEGORY: 0.1275,
            RecallChannel.GRAPH: 0.085,
            RecallChannel.EMOTION: 0.085,
            RecallChannel.VOICE: 0.085,
            RecallChannel.TEMPORAL: 0.15,
        },
    }

    # 意图 → 检索参数
    INTENT_PARAMS: Dict[QueryIntent, Dict[str, Any]] = {
        QueryIntent.FACTUAL: {
            "limit": 5,
            "min_score": 0.3,
        },
        QueryIntent.TEMPORAL: {
            "limit": 10,
            "min_score": 0.2,
            "time_decay": 0.8,
        },
        QueryIntent.CAUSAL: {
            "limit": 8,
            "min_score": 0.2,
            "max_depth": 4,
        },
        QueryIntent.COMPARATIVE: {
            "limit": 10,
            "min_score": 0.2,
            "diversity": 0.7,
        },
        QueryIntent.EXPLORATORY: {
            "limit": 15,
            "min_score": 0.1,
            "serendipity": 0.3,
        },
        QueryIntent.UNKNOWN: {
            "limit": 10,
            "min_score": 0.2,
        },
    }

    def __init__(self, namespace: str = "default"):
        # 运行时可覆盖的权重（深拷贝默认值）；namespace＝agent 域，反馈落盘按域隔离。
        self._overrides: Dict[QueryIntent, Dict[RecallChannel, float]] = {}
        self._namespace = namespace or "default"
        self._lock = threading.RLock()
        self._loadOverrides()

    def _overridesFile(self):
        from pathlib import Path
        from neurova.core.data_root import get_data_root
        safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in self._namespace)[:80]
        return Path(get_data_root()) / "channel_weights" / f"{safe or 'default'}.json"

    def _loadOverrides(self) -> None:
        path = self._overridesFile()
        if not path.is_file():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            logger.warning("通道权重覆盖文件读取失败 %s: %s", path, e)
            return
        for intent_name, weights in (data or {}).items():
            try:
                intent = QueryIntent(intent_name)
            except ValueError:
                continue
            mapped: Dict[RecallChannel, float] = {}
            for channel_name, weight in (weights or {}).items():
                try:
                    mapped[RecallChannel(channel_name)] = float(weight)
                except (ValueError, TypeError):
                    continue
            if mapped:
                self._overrides[intent] = mapped

    def _saveOverrides(self) -> None:
        path = self._overridesFile()
        payload = {
            intent.value: {channel.value: round(float(weight), 6)
                           for channel, weight in weights.items()}
            for intent, weights in self._overrides.items()
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, path)
        except OSError as e:
            logger.warning("通道权重覆盖文件写入失败 %s: %s", path, e)

    def get_channel_weights(self, intent: QueryIntent) -> Dict[RecallChannel, float]:
        """获取意图对应的通道权重

        Args:
            intent: 查询意图

        Returns:
            Dict[RecallChannel, float]: 通道权重映射
        """
        with self._lock:
            if intent in self._overrides:
                return dict(self._overrides[intent])
            return dict(self.INTENT_CHANNEL_WEIGHTS.get(
                intent, self.INTENT_CHANNEL_WEIGHTS[QueryIntent.UNKNOWN]))

    def applyFeedback(
        self, intent: QueryIntent, channels: List[str], positive: bool
    ) -> Dict[RecallChannel, float]:
        """按一轮反馈调整该意图的通道权重（写入侧）。

        只调整本轮**实际贡献过结果的通道**；+/-0.05 后夹到 [0.02, 0.6] 并归一化。
        落盘按 `namespace` 隔离，重启后由同一策略实例读回。
        """
        targets: List[RecallChannel] = []
        for channel in channels or []:
            try:
                targets.append(channel if isinstance(channel, RecallChannel) else RecallChannel(channel))
            except ValueError:
                continue
        with self._lock:
            weights = dict(self.get_channel_weights(intent))
            if not targets:
                return weights
            delta = 0.05 if positive else -0.05
            for channel in targets:
                weights[channel] = max(0.02, min(0.6, weights.get(channel, 0.1) + delta))
            total = sum(weights.values())
            if total > 0:
                weights = {channel: value / total for channel, value in weights.items()}
            self._overrides[intent] = weights
            self._saveOverrides()
            return dict(weights)

    def get_retrieval_params(self, intent: QueryIntent) -> Dict[str, Any]:
        """获取意图对应的检索参数

        Args:
            intent: 查询意图

        Returns:
            Dict[str, Any]: 检索参数
        """
        return dict(self.INTENT_PARAMS.get(intent, self.INTENT_PARAMS[QueryIntent.UNKNOWN]))

    def update_channel_weights(self, intent: QueryIntent, weights: Dict[RecallChannel, float]) -> None:
        """动态更新指定意图的通道权重

        Args:
            intent: 查询意图
            weights: 新的通道权重映射
        """
        with self._lock:
            self._overrides[intent] = dict(weights)
            self._saveOverrides()
        logger.debug("更新意图 %s 的通道权重: %s", intent.value, weights)


# ────── Data Models ──────


def _graphFreshnessMetadata(entity_node: Any) -> Dict[str, Any]:
    """HS-07：图实体上的 stale/invalid 标记 → 召回 metadata（无标记返回空 dict）。"""
    try:
        from neurova.cognitive_layers.memory_layer.freshness import (
            freshnessInfo,
            memoryFreshnessEnabled,
        )

        if not memoryFreshnessEnabled():
            return {}
        info = freshnessInfo(getattr(entity_node, "metadata", None))
        if not info:
            return {}
        return {
            "freshness": info,
            "stale": info["stale"],
            "invalid": info["invalid"],
            "freshness_hint": info["hint"],
        }
    except Exception:  # noqa: BLE001 - 读面附加失败不影响图通道
        return {}


@dataclass
class RecalledMemory:
    """召回的记忆"""

    memory_id: str = ""
    content: str = ""
    score: float = 0.0
    channel: RecallChannel = RecallChannel.TEXT
    metadata: Dict[str, Any] = field(default_factory=dict)
    recalled_at: datetime.datetime = field(default_factory=lambda: datetime.datetime.now(datetime.timezone.utc))
    # BUG-2 修复: 记忆的原始创建时间（用于时间衰减计算），从原始 memory 的 created_at/timestamp 提取
    # 默认回退到 recalled_at，保持向后兼容
    created_at: Optional[datetime.datetime] = None
    # HS-02：includeContext 开启时从源行 metadata 展开的邻接上下文（缺省为空，序列化不加键）
    context_before: str = ""
    context_after: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典格式

        包含 channel_scores（如果有）用于前端 NeRF 可视化。
        """
        result = {
            "memory_id": self.memory_id,
            "content": self.content,
            "score": self.score,
            "channel": self.channel.value,
            "metadata": self.metadata,
            "recalled_at": self.recalled_at.isoformat(),
            "created_at": (self.created_at or self.recalled_at).isoformat(),
        }
        # 从 metadata 中提取 channel_scores（NeRF 体渲染数据）
        if self.metadata and "channel_scores" in self.metadata:
            result["channel_scores"] = self.metadata["channel_scores"]
            result["nerf_rendered"] = self.metadata.get("nerf_rendered", False)
        # HS-02：仅在实际展开出邻接上下文时才加键（缺省输出逐字段不变）
        if self.context_before:
            result["context_before"] = self.context_before
        if self.context_after:
            result["context_after"] = self.context_after
        return result


@dataclass
class RecallResult:
    """检索结果"""

    query: str = ""
    intent: QueryIntent = QueryIntent.UNKNOWN
    recalled_memories: List[RecalledMemory] = field(default_factory=list)
    total_score: float = 0.0
    phase1_duration_ms: float = 0.0
    phase2_duration_ms: float = 0.0
    total_duration_ms: float = 0.0
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "query": self.query,
            "intent": self.intent.value,
            "recalled_memories": [m.to_dict() for m in self.recalled_memories],
            "total_score": self.total_score,
            "phase1_duration_ms": self.phase1_duration_ms,
            "phase2_duration_ms": self.phase2_duration_ms,
            "total_duration_ms": self.total_duration_ms,
            "metadata": self.metadata,
        }


#: includeContext 展开时单侧邻接上下文（context_before/after）的字符封顶
#: （与入库邻接上下文 addChunkContext 默认 300 对齐，单源常量）
MEMORY_CONTEXT_CHAR_CAP = 300


class TokenBudgetError(ValueError):
    """检索 token 预算参数非法（<=0 / 非整数）——显式拒绝，不静默忽略。"""


def _memoryTokenText(memory: Any) -> str:
    """预算核算文本：正文 + 已展开的前后邻接上下文（未展开时仅正文）。"""
    content = str(getattr(memory, "content", "") or "")
    before = str(getattr(memory, "context_before", "") or "")
    after = str(getattr(memory, "context_after", "") or "")
    parts = [content]
    if before:
        parts.append(before)
    if after:
        parts.append(after)
    return "\n".join(parts)


def defaultMemoryTokenCounter(text: str) -> int:
    """默认 token 计数：复用全仓唯一尺子 token_estimator，不另造第二份估算。"""
    from neurova.context.token_estimator import estimate_tokens

    return int(estimate_tokens(text))


def packMemoriesByTokenBudget(
    memories: List["RecalledMemory"],
    budgetTokens: int,
    tokenCounter: Optional[Callable[[str], int]] = None,
) -> Dict[str, Any]:
    """按顺序装入 token 预算：top1 必回；装不下跳过继续；恰好等于预算可装。

    返回 ``{"packed": [...], "skipped": [...], "usedTokens": n, "budgetTokens": b}``。
    非法预算（<=0、bool、非整数）显式抛 ``TokenBudgetError``（ValueError 子类）。
    """
    if isinstance(budgetTokens, bool) or not isinstance(budgetTokens, int) or budgetTokens <= 0:
        raise TokenBudgetError(f"token budget 必须为正整数: {budgetTokens!r}")
    counter = tokenCounter or defaultMemoryTokenCounter
    items = list(memories or [])
    packed: List[RecalledMemory] = []
    skipped: List[RecalledMemory] = []
    usedTokens = 0
    for index, memory in enumerate(items):
        try:
            tokens: Optional[int] = max(0, int(counter(_memoryTokenText(memory))))
        except Exception as e:  # noqa: BLE001 - 计数失败如实跳过（留告警，不静默吞）
            logger.warning("token 计数失败（该条按跳过处理）: %s", e)
            tokens = None
        if index == 0:
            # top1 必回：即便自身超预算也保留（高相关首条不得因预算被饿死）
            packed.append(memory)
            usedTokens += int(tokens or 0)
            continue
        if tokens is None or usedTokens + tokens > budgetTokens:
            skipped.append(memory)
            continue
        packed.append(memory)
        usedTokens += tokens
    return {
        "packed": packed,
        "skipped": skipped,
        "usedTokens": usedTokens,
        "budgetTokens": budgetTokens,
    }


def expandRecallContext(
    memories: List["RecalledMemory"],
    manager: Any,
    *,
    charCap: int = MEMORY_CONTEXT_CHAR_CAP,
) -> List["RecalledMemory"]:
    """从当前作用域行的 metadata 展开邻接上下文（context_before/context_after），封顶 charCap。

    作用域门沿用 ``manager.get_memory`` 的归属判据（isOwnedByRequestScope）：别的
    作用域读不到（返回 None）即不展开，绝不跨作用域拼上下文；行内无字段时不加键。
    """
    if manager is None or not memories:
        return memories
    for memory in memories:
        memoryId = str(getattr(memory, "memory_id", "") or "")
        if not memoryId:
            continue
        try:
            row = manager.get_memory(memoryId)
        except Exception as e:  # noqa: BLE001 - 单条拉取失败按无上下文处理
            logger.debug("includeContext 读取失败(%s): %s", memoryId, e)
            row = None
        meta = row.get("metadata") if isinstance(row, dict) else None
        if not isinstance(meta, dict):
            continue
        before = str(meta.get("context_before") or "")
        after = str(meta.get("context_after") or "")
        if before:
            memory.context_before = before[:charCap]
        if after:
            memory.context_after = after[:charCap]
    return memories


class RecallFilterError(ValueError):
    """召回过滤参数非法（未知键/类型错误/负 minScore）——显式拒绝，不静默忽略。"""


_RECALL_FILTER_KEYS = ("tagsAny", "tagsAll", "tagsExclude", "minScore")


def normalizeTagSet(tags: Any) -> List[str]:
    """标签归一单源：trim + casefold + 去空 + 去重保序（tag 来源=metadata.tags）。"""
    if tags is None:
        return []
    if isinstance(tags, str):
        tags = [tags]
    if not isinstance(tags, (list, tuple, set)):
        raise RecallFilterError(f"tags 必须为字符串列表: {tags!r}")
    out: List[str] = []
    for tag in tags:
        if not isinstance(tag, str):
            raise RecallFilterError(f"tag 必须为字符串: {tag!r}")
        norm = tag.strip().casefold()
        if norm and norm not in out:
            out.append(norm)
    return out


def normalizeRecallFilters(filters: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """规范化召回过滤参数（tagsAny/tagsAll/tagsExclude/minScore）。

    None 或空过滤 → None（调用方保持逐字段不变行为）；未知键/类型错误/负
    minScore 抛 RecallFilterError（显式拒绝，不静默忽略）。
    """
    if filters is None:
        return None
    if not isinstance(filters, dict):
        raise RecallFilterError("filters 必须为字典")
    unknown = [key for key in filters if key not in _RECALL_FILTER_KEYS]
    if unknown:
        raise RecallFilterError(f"未知过滤键: {unknown}")
    normalized: Dict[str, Any] = {}
    for key in ("tagsAny", "tagsAll", "tagsExclude"):
        value = filters.get(key)
        if value is None:
            normalized[key] = []
            continue
        if not isinstance(value, (list, tuple)):
            raise RecallFilterError(f"{key} 必须为字符串列表: {value!r}")
        normalized[key] = normalizeTagSet(value)
    minScore = filters.get("minScore")
    if minScore is not None:
        if isinstance(minScore, bool) or not isinstance(minScore, (int, float)):
            raise RecallFilterError(f"minScore 必须为数字: {minScore!r}")
        if not math.isfinite(float(minScore)) or float(minScore) < 0:
            raise RecallFilterError(f"minScore 必须为非负有限数: {minScore!r}")
        normalized["minScore"] = float(minScore)
    else:
        normalized["minScore"] = None
    if not any(normalized[k] for k in ("tagsAny", "tagsAll", "tagsExclude")) and normalized["minScore"] is None:
        return None
    return normalized


# ────── Main Engine ──────


# D8：温度通道的相关性门限——候选热记忆与查询的嵌入相似度须达到此值
# 才注入融合（热而无关的记忆不得借温度分挤掉相关命中）。与文本通道
# 稠密兜底同尺；0.6 为 D7 语料扫描的最优档（0.5/0.6/0.7/0.8 对照，
# 0.6 时 MRR 最高且冷门强相关类不劣化）。
TEMP_CHANNEL_RELEVANCE_FLOOR: float = 0.6


def _temp_channel_floor() -> float:
    """D8 门限解析：记忆设置 recall.temp_channel_relevance_floor 优先，
    缺省/非法回退常量 0.6。自动调参工具（recall_auto_tune）把最优档写进
    记忆设置，运行期由此读取。
    """
    try:
        from neurova.cognitive_layers.memory_layer.settings_config import (
            get_memory_settings,
        )

        v = get_memory_settings().get("recall.temp_channel_relevance_floor")
        if isinstance(v, (int, float)) and 0.0 <= float(v) <= 1.0:
            return float(v)
    except Exception:
        pass
    return TEMP_CHANNEL_RELEVANCE_FLOOR


#: 记忆重排的本地 rank 权重：融合先验 + 各召回通道**名次**（rank 空间）。
#: 默认姿态必须先保证不劣化：E1 三态实测 fusion 0.80 时逐 query 同序（0 回归），
#: 真正的增量留给模型 provider（env 在场自动切 model）。
MEMORY_RERANK_WEIGHTS: Dict[str, float] = {
    "fusion": 0.80,
    "text": 0.10,
    "graph": 0.05,
    "temporal": 0.03,
    "temperature": 0.01,
    "category": 0.005,
    "emotion": 0.005,
    "voice": 0.0,
}

#: 显式 ``weight`` 模式的原始分权重（min-max 归一后加权）——量纲异质，
#: 仅在运维明确要"通道原始分重排"时使用；模型 provider 的 fallback 也取这份。
MEMORY_RERANK_RAW_WEIGHTS: Dict[str, float] = {
    "fusion": 0.30,
    "text": 0.35,
    "graph": 0.12,
    "temporal": 0.07,
    "temperature": 0.06,
    "category": 0.04,
    "emotion": 0.03,
    "voice": 0.03,
}


#: 本地 rank 混合重排常数（与 RRF 同款 k=60；rank 空间免疫通道量纲）
LOCAL_RERANK_K = 60

#: HS-01：本地词法增益特征权重 + 默认姿态（E1 冻结重放门控结论；False=显式档）
MEMORY_RERANK_LEXICAL_WEIGHT = 0.15
LOCAL_RERANK_LEXICAL_DEFAULT = False

#: A7：重排调用超时秒数（超时 fail-open 回退融合序并留痕，不阻塞召回主链）
MEMORY_RERANK_TIMEOUT_SECONDS: float = 5.0


def memoryRerankLexicalEnabled() -> bool:
    """本地重排词法特征开关：显式 env 优先，未设取 E1 门控结论常量。"""
    raw = str(os.environ.get("NEUROVA_MEMORY_RERANK_LEXICAL") or "").strip().lower()
    if not raw:
        return bool(LOCAL_RERANK_LEXICAL_DEFAULT)
    return raw not in ("0", "false", "off", "no", "disabled")


def memoryRerankTimeoutSeconds() -> float:
    """重排超时解析：env 优先，缺省/非法/非正回退默认常量。"""
    raw = str(os.environ.get("NEUROVA_MEMORY_RERANK_TIMEOUT_SECONDS") or "").strip()
    if not raw:
        return MEMORY_RERANK_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except (TypeError, ValueError):
        logger.warning("NEUROVA_MEMORY_RERANK_TIMEOUT_SECONDS 非法(%r)，回退 %.1fs",
                       raw, MEMORY_RERANK_TIMEOUT_SECONDS)
        return MEMORY_RERANK_TIMEOUT_SECONDS
    if not math.isfinite(value) or value <= 0:
        logger.warning("NEUROVA_MEMORY_RERANK_TIMEOUT_SECONDS 必须为正有限数(%r)，回退 %.1fs",
                       raw, MEMORY_RERANK_TIMEOUT_SECONDS)
        return MEMORY_RERANK_TIMEOUT_SECONDS
    return value


def _memoryLexicalTokens(text: str) -> set:
    """查询/正文词法 token：英文数字词（>=2）+ 中文 2-gram。"""
    import re

    lowered = str(text or "").lower()
    tokens = {word for word in re.findall(r"[a-z0-9]{2,}", lowered)}
    cjk = "".join(re.findall(r"[\u4e00-\u9fff]", lowered))
    for idx in range(len(cjk) - 1):
        tokens.add(cjk[idx:idx + 2])
    return tokens


def _memoryLexicalOverlap(query: str, content: str) -> float:
    """查询侧 token 被候选正文覆盖的比例（0..1）。"""
    queryTokens = _memoryLexicalTokens(query)
    if not queryTokens:
        return 0.0
    contentTokens = _memoryLexicalTokens(content)
    if not contentTokens:
        return 0.0
    return len(queryTokens & contentTokens) / float(len(queryTokens))


def _buildLocalRankReranker(lexical: Optional[bool] = None):
    """默认本地混合重排：通道 rank + 融合先验再加权（零外部依赖）。

    与 ``weight`` 模式的区别：weight 吃的是通道原始分（量纲异质，min-max
    归一后仍可能被 category 这类常数分带偏）；本模式吃的是各通道**名次**，
    与生产 RRF 同一 rank 空间——默认姿态必须先保证不劣化，再谈提升。
    HS-01：``lexical`` 开时追加查询-正文词法重叠秩通道（仅重叠>0 的候选入秩，
    权重 ``MEMORY_RERANK_LEXICAL_WEIGHT``）；默认姿态由 E1 门控常量决定。
    """
    lexicalEnabled = memoryRerankLexicalEnabled() if lexical is None else bool(lexical)

    def rerank(query, memories):
        channels: Dict[str, List[Tuple[float, str]]] = {}
        for mem in memories:
            for channel, value in ((mem.metadata or {}).get("channel_scores") or {}).items():
                try:
                    channels.setdefault(str(channel), []).append(
                        (float(value), str(mem.memory_id))
                    )
                except (TypeError, ValueError):
                    continue
        channels["fusion"] = [
            (float(getattr(mem, "score", 0.0) or 0.0), str(mem.memory_id))
            for mem in memories
        ]
        weights = dict(MEMORY_RERANK_WEIGHTS)
        if lexicalEnabled:
            lexicalPairs: List[Tuple[float, str]] = []
            for mem in memories:
                overlap = _memoryLexicalOverlap(
                    query, str(getattr(mem, "content", "") or "")
                )
                if overlap > 0:
                    lexicalPairs.append((overlap, str(mem.memory_id)))
            if lexicalPairs:
                channels["lexical"] = lexicalPairs
                weights["lexical"] = MEMORY_RERANK_LEXICAL_WEIGHT
        ranks: Dict[str, Dict[str, int]] = {}
        for channel, pairs in channels.items():
            pairs.sort(key=lambda item: (-item[0], item[1]))
            ranks[channel] = {mid: index + 1 for index, (_, mid) in enumerate(pairs)}
        scored: List[Tuple[float, str]] = []
        for mem in memories:
            memoryId = str(mem.memory_id)
            score = 0.0
            for channel, weight in weights.items():
                rank = ranks.get(channel, {}).get(memoryId)
                if rank:
                    score += weight / (LOCAL_RERANK_K + rank)
            scored.append((score, memoryId))
        scored.sort(key=lambda item: (-item[0], item[1]))
        rerank.lastTrace = {
            "method": "local_rank",
            "note": None,
            "channels": sorted(channels),
            "lexical": lexicalEnabled,
        }
        return [memoryId for _, memoryId in scored]

    rerank.lastTrace = {"method": "local_rank", "note": None, "lexical": lexicalEnabled}
    return rerank


def memoryRerankMode() -> str:
    """重排模式解析：未设=auto（本地 rank 混合；有 provider 自动切模型）。

    - 空/auto：本地 rank 混合重排；若配置了 ``NEUROVA_MEMORY_RERANK_PROVIDER``
      则自动用 model（provider 不可用由 buildRunner 诚实退化并带 note）；
    - 0/false/off/no/disabled：关闭；
    - local/local_rank/hybrid：本地 rank 混合；weight：通道原始分加权
      （修掉旧版 docs 无通道分的空转）；model/llm/http 显式模型。
    """
    method = str(os.environ.get("NEUROVA_MEMORY_RERANK") or "").strip().lower()
    if method in ("", "auto"):
        return "auto"
    if method in ("0", "false", "off", "no", "disabled"):
        return "off"
    return method


def _normalizedRerankDocs(memories: List["RecalledMemory"]) -> List[Dict[str, Any]]:
    """把召回候选转成重排 docs：通道分按列 min-max 归一 + 融合分先验。

    归一化在本次候选池内做，消除通道量纲差（温度 0-100、文本相似度 0-1、
    图通道常数分等）。某通道全池同值时记 0（不因"出现即加分"制造虚假区分）。
    """
    channelValues: Dict[str, List[float]] = {}
    for mem in memories:
        scores = (mem.metadata or {}).get("channel_scores") or {}
        for channel, value in scores.items():
            try:
                channelValues.setdefault(str(channel), []).append(float(value))
            except (TypeError, ValueError):
                continue
    ranges: Dict[str, Tuple[float, float]] = {}
    for channel, values in channelValues.items():
        low, high = min(values), max(values)
        ranges[channel] = (low, high)
    fusionValues = [float(getattr(mem, "score", 0.0) or 0.0) for mem in memories]
    fusionLow = min(fusionValues) if fusionValues else 0.0
    fusionHigh = max(fusionValues) if fusionValues else 0.0
    docs: List[Dict[str, Any]] = []
    for index, mem in enumerate(memories):
        doc: Dict[str, Any] = {
            "index": index,
            "id": str(mem.memory_id),
            "content": str(getattr(mem, "content", "") or ""),
            "fusion": _normalizeValue(
                float(getattr(mem, "score", 0.0) or 0.0), fusionLow, fusionHigh
            ),
        }
        for channel, value in ((mem.metadata or {}).get("channel_scores") or {}).items():
            try:
                number = float(value)
            except (TypeError, ValueError):
                continue
            low, high = ranges.get(str(channel), (number, number))
            doc[str(channel)] = _normalizeValue(number, low, high)
        docs.append(doc)
    return docs


def _normalizeValue(value: float, low: float, high: float) -> float:
    """列内 min-max 归一；全列同值返回 0（候选间无差异，不制造伪区分）。"""
    if high <= low:
        return 0.0
    return (value - low) / (high - low)


def buildMemoryReranker():
    """按配置装配记忆重排器（默认本地混合，provider 在场自动切模型）。"""
    method = memoryRerankMode()
    if method == "off":
        return None
    providerName = str(os.environ.get("NEUROVA_MEMORY_RERANK_PROVIDER") or "").strip()
    providerKind = str(
        os.environ.get("NEUROVA_MEMORY_RERANK_PROVIDER_KIND") or "http"
    ).strip().lower()
    if method == "auto":
        if providerName:
            method = "model"
        else:
            return _buildLocalRankReranker()
    elif method in ("local", "local_rank", "hybrid"):
        return _buildLocalRankReranker()
    elif method in ("local_bge", "local-lexical"):
        method, providerKind = "weight", "local_bge"
    elif method == "llm":
        method, providerKind = "model", "llm"

    from neurova.knowledge.rerank.rerank_factory import MemberChainRerankRunner, buildRunner

    fallbackRaw = str(os.environ.get("NEUROVA_MEMORY_RERANK_FALLBACK_PROVIDERS") or "").strip()
    memberSpecs = [(providerName, providerKind)]
    memberSpecs.extend(
        (name.strip(), providerKind) for name in fallbackRaw.split(",") if name.strip()
    )
    members = []
    constructionNotes = []
    for memberName, memberKind in memberSpecs:
        memberRunner, actualMemberMethod, memberNote = buildRunner({
            "method": "model",
            "weights": MEMORY_RERANK_RAW_WEIGHTS,
            "fallback_weights": None,  # HS-01：成员失败必须抛给链，不得成员内静默退化
            "rerank_provider": memberName,
            "rerank_provider_kind": memberKind,
        })
        if actualMemberMethod == "model":
            members.append({"name": memberName or "(default)", "runner": memberRunner})
        else:
            constructionNotes.append({
                "member": memberName or "(default)", "note": memberNote,
            })

    if members:
        try:
            cooldownSeconds = float(
                os.environ.get("NEUROVA_MEMORY_RERANK_COOLDOWN_SECONDS") or 30.0
            )
        except (TypeError, ValueError):
            cooldownSeconds = 30.0
        chain = MemberChainRerankRunner(members, cooldownSeconds=cooldownSeconds)

        def rerank(query, memories):
            docs = _normalizedRerankDocs(memories)
            scored = chain.rerank(query, docs)
            chainTrace = dict(getattr(chain, "lastTrace", {}) or {})
            rerank.lastTrace = {
                "method": chainTrace.get("method", "model"),
                "note": chainTrace.get("note"),
                "degraded": bool(chainTrace.get("degraded", False)),
                "member": chainTrace.get("member"),
                "failedMembers": list(chainTrace.get("failedMembers") or []),
                "cooldownRemaining": dict(chainTrace.get("cooldownRemaining") or {}),
                "errors": list(chainTrace.get("errors") or []),
                "members": [m["name"] for m in members],
                "constructionNotes": constructionNotes,
                "channels": sorted({
                    key for doc in docs for key in doc
                    if key not in ("index", "id", "content")
                }),
            }
            return [docs[int(row["index"])]["id"] for row in scored]

        rerank.lastTrace = {
            "method": "model", "note": None, "degraded": False,
            "member": None, "failedMembers": [], "cooldownRemaining": {},
            "members": [m["name"] for m in members],
            "constructionNotes": constructionNotes,
        }
        return rerank

    # 无可用成员：沿用旧单 runner 装配（诚实退化 weight + note）
    runner, actualMethod, note = buildRunner({
        "method": method,
        "weights": MEMORY_RERANK_RAW_WEIGHTS,
        "rerank_provider": providerName,
        "rerank_provider_kind": providerKind,
    })

    def rerank(query, memories):
        docs = _normalizedRerankDocs(memories)
        scored = runner.rerank(query, docs)
        rerank.lastTrace = {
            "method": actualMethod,
            "note": note,
            "channels": sorted({
                key for doc in docs for key in doc
                if key not in ("index", "id", "content")
            }),
        }
        return [docs[int(row["index"])]["id"] for row in scored]

    rerank.lastTrace = {"method": actualMethod, "note": note}
    return rerank


_RECALL_RERANKER_UNSET = object()


def buildRecallEngine(
    memory_manager: Any = None,
    *,
    clock: Optional[Callable[[], "datetime.datetime"]] = None,
    max_workers: int = 4,
    timeout_seconds: float = 10.0,
    intent_detector: Optional[QueryIntentDetector] = None,
    intent_strategy: Optional[IntentAwareRecallStrategy] = None,
    use_plugins: bool = True,
    registry: Any = None,
    fusion_mode: str = "rrf",
    density_scale: float = 1.0,
    reranker_fn: Any = _RECALL_RERANKER_UNSET,
) -> "NeurovaRecallEngine":
    """生产与评测台架共用的唯一召回装配入口（A1/F-02、R6/R7）。

    默认姿态即生产姿态：插件通道（薄适配统一到 legacy ``_channel_*``）、
    RRF 融合、默认重排层（``buildMemoryReranker``，env 可显式关闭）。
    显式传 ``reranker_fn=None`` 可关闭重排（冻结重放/对照实验用）。
    """
    if reranker_fn is _RECALL_RERANKER_UNSET:
        reranker_fn = buildMemoryReranker()
    return NeurovaRecallEngine(
        memory_manager=memory_manager,
        max_workers=max_workers,
        timeout_seconds=timeout_seconds,
        intent_detector=intent_detector,
        intent_strategy=intent_strategy,
        use_plugins=use_plugins,
        registry=registry,
        fusion_mode=fusion_mode,
        density_scale=density_scale,
        clock=clock,
        reranker_fn=reranker_fn,
    )


class NeurovaRecallEngine:
    """
    Neurova 统一记忆检索引擎

    多维融合召回 + 意图驱动钻取

    fusion_mode:
        "legacy" — 传统加权求和: score × weight × time_decay
        "nerf"   — NeRF 体渲染: Σ T_i · σ_i · c_i · w_i（透射率加权积分）
    """

    def __init__(
        self,
        memory_manager: Any = None,
        max_workers: int = 4,
        timeout_seconds: float = 10.0,
        intent_detector: Optional[QueryIntentDetector] = None,
        intent_strategy: Optional[IntentAwareRecallStrategy] = None,
        use_plugins: bool = True,
        registry: Any = None,
        fusion_mode: str = "legacy",
        density_scale: float = 1.0,
        clock: Optional[Callable[[], "datetime.datetime"]] = None,
        reranker_fn: Optional[Callable[[str, List["RecalledMemory"]], List[str]]] = None,
    ):
        """
        初始化检索引擎

        Args:
            memory_manager: 记忆管理器
            max_workers: 最大并行工作线程数
            timeout_seconds: 超时时间（秒）
            intent_detector: 查询意图检测器（可选，默认自动创建）
            intent_strategy: 意图检索策略（可选，默认自动创建）
            use_plugins: 是否使用插件化通道（Phase 1）
            registry: ChannelRegistry 实例（use_plugins=True 时使用）
            fusion_mode: 融合模式 "legacy" / "nerf" / "rrf"
            density_scale: 体渲染密度缩放因子（nerf 模式专用）
            clock: 打分时钟（可选，默认真实时钟）。recency 打分每次查询现算
                now（_recency_score），两次跑的时钟差会让新鲜记忆的衰减分微变、
                同分附近翻序——评测重放注入冻结时钟钉死该源（E1）。
            reranker_fn: 可插拔重排器（R1，可选）。签名 (query, memories) ->
                重排后的 memory_id 列表；抛错时 fail-open 降级融合序并留痕。
                默认 None 直通（重排 provider 接入后续卡）。
        """
        self.memory_manager = memory_manager
        self.max_workers = max_workers
        self.timeout_seconds = timeout_seconds
        self.use_plugins = use_plugins
        self.fusion_mode = fusion_mode
        self._clock_fn = clock or (lambda: datetime.datetime.now(datetime.timezone.utc))
        self._reranker_fn = reranker_fn
        # R1 tracer：最近一次召回的全链观测（通道计数/融合/重排/final top）
        self.last_trace: Dict[str, Any] = {}

        # 意图感知组件
        self.intent_detector = intent_detector or QueryIntentDetector()
        namespace = getattr(memory_manager, "agent_id", None) or getattr(
            memory_manager, "_agent_id", "default")
        self.intent_strategy = intent_strategy or IntentAwareRecallStrategy(
            namespace=str(namespace or "default"))

        # 反馈写侧的回合归属：session_id → 本轮意图/贡献通道（只留最近若干会话）
        self._recallAttribution: Dict[str, Dict[str, Any]] = {}
        self._attributionLock = threading.RLock()
        # 插件通道激活：注册 ≠ 可用（生产没有启动钩子调用 initialize_all）
        self._channelInitLock = threading.RLock()

        # 插件化通道注册表
        self._registry = registry
        if use_plugins and self._registry is None:
            from .channels.registry import get_channel_registry
            from .channels.builtin import BUILTIN_CHANNELS

            self._registry = get_channel_registry()
            # 自动注册内置通道（如果尚未注册）
            # BUG-13 修复: 用 get_active() 替代 get_all(), 与 recall 路径一致
            if not self._registry.get_active():
                for channel_cls in BUILTIN_CHANNELS:
                    channel = channel_cls()
                    self._registry.register(channel)

        # 体渲染器（nerf 模式）
        self._volume_renderer = None
        if fusion_mode == "nerf":
            from .volume_renderer import VolumeRenderer

            self._volume_renderer = VolumeRenderer(density_scale=density_scale)

        # NEURON 依赖图谱组件（图通道 + 级联推理）
        self._dependency_graph = None
        self._cascade_engine = None
        self._absence_reasoner = None
        self._dependency_extractor = None
        # BUG-3 修复: 用独立标志判断是否完整初始化, 避免 _dependency_graph 部分赋值后永久返回 True
        self._neuron_initialized = False

        # 默认通道权重（无意图时的 fallback）
        self._channel_weights = {
            RecallChannel.TEMPERATURE: 0.25,
            RecallChannel.TEXT: 0.30,
            RecallChannel.CATEGORY: 0.15,
            RecallChannel.GRAPH: 0.10,
            RecallChannel.EMOTION: 0.10,
            RecallChannel.VOICE: 0.10,
            RecallChannel.TEMPORAL: 0.15,
        }

        mode = "插件模式" if use_plugins else "传统模式"
        fusion_desc = "体渲染" if fusion_mode == "nerf" else "加权求和"
        logger.info("NeurovaRecallEngine 初始化完成（%s，%s融合，含意图感知）", mode, fusion_desc)

    def update_fusion_settings(
        self,
        fusion_mode: Optional[str] = None,
        density_scale: Optional[float] = None,
        channel_densities: Optional[Dict[str, float]] = None,
    ) -> None:
        """运行时更新体渲染融合设置

        Args:
            fusion_mode: "legacy" 或 "nerf"
            density_scale: 密度缩放因子 (0.1 ~ 5.0)
            channel_densities: 各通道密度 {"text": 0.9, ...}
        """
        if fusion_mode is not None and fusion_mode in ("legacy", "nerf", "rrf"):
            self.fusion_mode = fusion_mode
            if fusion_mode == "nerf" and self._volume_renderer is None:
                from .volume_renderer import VolumeRenderer

                self._volume_renderer = VolumeRenderer(density_scale=density_scale or 1.0)

        if density_scale is not None and self._volume_renderer is not None:
            self._volume_renderer.density_scale = max(0.1, min(5.0, density_scale))

        if channel_densities and self._volume_renderer is not None:
            for ch, val in channel_densities.items():
                if ch in self._volume_renderer.channel_densities:
                    self._volume_renderer.channel_densities[ch] = max(0.0, min(1.0, float(val)))

        logger.info("NeRF 融合设置已更新: mode=%s", self.fusion_mode)

    def get_fusion_settings(self) -> Dict[str, Any]:
        """获取当前融合设置"""
        settings: Dict[str, Any] = {
            "fusion_mode": self.fusion_mode,
            "density_scale": 1.0,
            "channel_densities": {},
        }
        if self._volume_renderer is not None:
            settings["density_scale"] = self._volume_renderer.density_scale
            settings["channel_densities"] = dict(self._volume_renderer.channel_densities)
        else:
            from .volume_renderer import VolumeRenderer

            settings["channel_densities"] = dict(VolumeRenderer.DEFAULT_CHANNEL_DENSITY)
        return settings

    def _requestGraphScope(self, session_id: Optional[str] = None):
        from .entity_normalization import graphScope
        from neurova.core.turn_context import get_turn_chat_scope

        manager_scope = getattr(self.memory_manager, "memoryScope", lambda: ("default", "default"))()
        return graphScope(
            getattr(self.memory_manager, "_agent_id", "default"),
            manager_scope[0], manager_scope[1],
            {"session_id": session_id or "", "chat_scope": get_turn_chat_scope() or ""},
        )

    def _resolveTimeWindow(self, query, channels, time_window, query_date=None):
        from neurova.cognitive_layers.memory_layer.temporal_query_parser import (
            parse_relative_time_window,
            parseQueryDate,
        )

        parsed_query_date = parseQueryDate(query_date)
        if time_window is None:
            time_window = parse_relative_time_window(query, now=parsed_query_date)
        if channels is None:
            channels = list(RecallChannel)
        if time_window is not None and RecallChannel.TEMPORAL not in channels:
            channels = list(channels) + [RecallChannel.TEMPORAL]
        return channels, time_window, parsed_query_date

    def _applyDateBoost(
        self,
        results: List[RecalledMemory],
        *,
        time_window: Optional[Tuple["datetime.datetime", "datetime.datetime"]] = None,
        query_date: Optional["datetime.datetime"] = None,
    ) -> List[RecalledMemory]:
        """HS-12：在融合/钻取后有界乘性日期 boost（不进 RRF rank），写 temporal_query trace。"""
        from neurova.cognitive_layers.memory_layer.temporal_query_parser import (
            buildTemporalTrace,
            computeDateBoostMultiplier,
            dateBoostEnabled,
        )

        if time_window is None and query_date is None:
            self.last_trace["temporal_query"] = buildTemporalTrace()
            return results
        if not dateBoostEnabled():
            self.last_trace["temporal_query"] = buildTemporalTrace(
                time_window=time_window, query_date=query_date,
            )
            return results

        mem_pool = getattr(self.memory_manager, "_memories", None) if self.memory_manager is not None else None
        factors: list = []
        reordered = False
        for item in results:
            probe: Any = item
            if isinstance(mem_pool, dict) and item.memory_id in mem_pool:
                probe = mem_pool[item.memory_id]
            elif isinstance(item.metadata, dict) and (
                "occurred_at" in item.metadata or item.created_at is not None
            ):
                probe = {
                    "occurred_at": item.metadata.get("occurred_at"),
                    "created_at": item.created_at,
                }
            factor, reason = computeDateBoostMultiplier(
                probe, time_window=time_window, query_date=query_date,
            )
            factors.append(factor)
            if factor != 1.0:
                item.score = float(item.score or 0.0) * factor
                if isinstance(item.metadata, dict):
                    item.metadata["date_boost"] = {"factor": round(factor, 6), "reason": reason}
                reordered = True
        if reordered and len(results) > 1:
            results = sorted(results, key=lambda m: (-float(m.score or 0.0), m.memory_id))
        self.last_trace["temporal_query"] = buildTemporalTrace(
            time_window=time_window, query_date=query_date, factors=factors,
        )
        return results

    def recall(
        self,
        query: str,
        intent: DrillIntent = DrillIntent.EXPLORE,
        limit: int = 20,
        channels: Optional[List[RecallChannel]] = None,
        query_intent: Optional[QueryIntent] = None,
        session_id: Optional[str] = None,
        time_window: Optional[Tuple["datetime.datetime", "datetime.datetime"]] = None,
        tokenBudget: Optional[int] = None,
        includeContext: bool = False,
        filters: Optional[Dict[str, Any]] = None,
        query_date: Optional[Any] = None,
    ) -> RecallResult:
        """
        检索记忆（两阶段 + 意图感知）

        Args:
            query: 查询文本
            intent: 钻取意图（Phase 2）
            limit: 返回数量限制
            channels: 启用的通道
            query_intent: 查询意图（Phase 1 策略选择），None 时自动检测
            time_window: 事件时间窗（T2，(start, end)）——非 None 时启用
                temporal 通道按 occurred_at 窗过滤；None 时行为不变（T3
                解析失败/不带窗退化现有路径）
            tokenBudget: 可选 token 预算（HS-02：top1 必回、装不下跳过继续）
            includeContext: 是否展开源行邻接上下文（HS-02：metadata.context_before/after）
            filters: 可选召回过滤（HS-04：tagsAny/tagsAll/tagsExclude/minScore）

        Returns:
            检索结果（metadata 包含 query_intent 和 intent_confidence）
        """
        normalizedFilters = normalizeRecallFilters(filters) if filters is not None else None
        start_time = time.time()
        graph_scope = self._requestGraphScope(session_id)

        # ── 意图检测 ──
        if query_intent is None:
            query_intent = self.intent_detector.detect_intent(query)

        intent_confidence = self.intent_detector.get_intent_confidence(query, query_intent)

        # 获取意图特定的通道权重和检索参数
        channel_weights = self.intent_strategy.get_channel_weights(query_intent)
        retrieval_params = self.intent_strategy.get_retrieval_params(query_intent)

        # 意图覆盖的 limit
        effective_limit = retrieval_params.get("limit", limit)

        # 确定启用的通道；带时间窗时 temporal 通道参战（T2）。T3/HS-12：调用方未
        # 显式给窗时自动解析查询时间表述（支持 queryDate 基准时钟；fail-open）。
        channels, time_window, parsed_query_date = self._resolveTimeWindow(
            query, channels, time_window, query_date=query_date,
        )

        # B1：插件模式同一轮召回只取一次作用域快照，Phase 1 通道与 Phase 2
        # 钻取共享（避免每通道/每阶段重复 get_all_memories 全量深拷贝）。
        memory_snapshot = None
        if self.use_plugins and self._registry is not None and self.memory_manager is not None:
            try:
                memory_snapshot = self.memory_manager.get_all_memories(scoped=True)
            except Exception as e:  # noqa: BLE001 — 快照失败交回各通道独立降级
                logger.debug("插件通道共享记忆快照失败（各通道独立降级）: %s", e)

        # Phase 1: 多维融合召回（使用意图感知的权重）
        phase1_start = time.time()
        phase1_results = self._phase1_multichannel_recall(
            query, channels, effective_limit * 2, channel_weights=channel_weights,
            time_window=time_window, graph_scope=graph_scope,
            memory_snapshot=memory_snapshot, filters=normalizedFilters,
        )
        phase1_duration = (time.time() - phase1_start) * 1000

        # Phase 2: 意图驱动钻取
        phase2_start = time.time()
        phase2_results = self._phase2_drill(
            query, intent, phase1_results, effective_limit,
            memory_snapshot=memory_snapshot,
        )
        phase2_duration = (time.time() - phase2_start) * 1000

        total_duration = (time.time() - start_time) * 1000

        # HS-12：有界乘性日期 boost（在融合/钻取后叠加，不进 RRF rank；无日期查询零变动）
        phase2_results = self._applyDateBoost(
            phase2_results, time_window=time_window, query_date=parsed_query_date,
        )

        # HS-21：注入特征检测——命中标 injectionRisk 并有界降权/可配 reject 剔除
        from neurova.cognitive_layers.memory_layer.injection_guard import (
            applyInjectionGuardToRecalled,
            injectionGuardEnabled,
        )

        if injectionGuardEnabled():
            manager = getattr(self, "memory_manager", None)
            scope = None
            if manager is not None:
                scope = (
                    str(getattr(manager, "_agent_id", "default") or "default"),
                    str(manager._eff_neuser_id() if hasattr(manager, "_eff_neuser_id") else "default"),
                    str(manager._eff_user_id() if hasattr(manager, "_eff_user_id") else "default"),
                    str(manager._eff_chat_scope() if hasattr(manager, "_eff_chat_scope") else "direct"),
                )
            phase2_results, injectionTrace = applyInjectionGuardToRecalled(
                phase2_results, source="neurova_recall", scope=scope,
            )
            self.last_trace["injection_guard"] = dict(injectionTrace)

        # HS-04：钻取可能带回新记忆——对最终结果再套一次 tag 过滤，确保过滤语义闭合
        if normalizedFilters and any(
            normalizedFilters.get(key) for key in ("tagsAny", "tagsAll", "tagsExclude")
        ):
            phase2_results = self._applyTagFilters(phase2_results, normalizedFilters)
        if normalizedFilters and normalizedFilters.get("minScore") is not None:
            beforeCount = len(phase2_results)
            threshold = float(normalizedFilters["minScore"])
            phase2_results = [m for m in phase2_results if float(m.score or 0.0) >= threshold]
            self.last_trace["min_score_filter"] = {
                "minScore": threshold, "before": beforeCount, "after": len(phase2_results),
            }

        # HS-02：includeContext 展开（先于预算核算，上下文 token 计入预算）
        if includeContext:
            expandRecallContext(phase2_results, self.memory_manager)
            self.last_trace["context_expanded"] = sum(
                1 for m in phase2_results if m.context_before or m.context_after
            )
        budgetSummary: Optional[Dict[str, Any]] = None
        if tokenBudget is not None:
            packed = packMemoriesByTokenBudget(phase2_results, tokenBudget)
            phase2_results = packed["packed"]
            budgetSummary = {
                "budgetTokens": packed["budgetTokens"],
                "usedTokens": packed["usedTokens"],
                "packed": [m.memory_id for m in packed["packed"]],
                "skipped": [m.memory_id for m in packed["skipped"]],
            }
            self.last_trace["budget"] = budgetSummary

        # 计算总分
        total_score = sum(m.score for m in phase2_results)
        self._recordRecallAttribution(session_id, query_intent, phase2_results)
        self._creditRecalledMemories(phase2_results)

        traceId = self._persistRecallTrace(query, phase2_results)
        resultMeta: Dict[str, Any] = {
            "channels_used": [c.value for c in channels],
            "limit": effective_limit,
            "query_intent": query_intent.value,
            "intent_confidence": intent_confidence,
            "retrieval_params": retrieval_params,
            "trace": dict(self.last_trace),
        }
        if includeContext:
            resultMeta["include_context"] = True
        if budgetSummary is not None:
            resultMeta["budget"] = budgetSummary
        if normalizedFilters is not None:
            resultMeta["filters"] = normalizedFilters
        if traceId:
            resultMeta["trace_id"] = traceId

        return RecallResult(
            query=query,
            intent=query_intent,
            recalled_memories=phase2_results,
            total_score=total_score,
            phase1_duration_ms=phase1_duration,
            phase2_duration_ms=phase2_duration,
            total_duration_ms=total_duration,
            metadata=resultMeta,
        )

    def recall_flat(
        self,
        query: str,
        limit: int = 20,
        channels: Optional[List[RecallChannel]] = None,
        query_intent: Optional[QueryIntent] = None,
        session_id: Optional[str] = None,
        time_window: Optional[Tuple["datetime.datetime", "datetime.datetime"]] = None,
        tokenBudget: Optional[int] = None,
        includeContext: bool = False,
        filters: Optional[Dict[str, Any]] = None,
        query_date: Optional[Any] = None,
    ) -> List[RecalledMemory]:
        """
        平坦检索（不进行意图钻取）

        Args:
            query: 查询文本
            limit: 返回数量限制
            channels: 启用的通道
            query_intent: 查询意图，None 时自动检测
            filters: 可选召回过滤（HS-04：tagsAny/tagsAll/tagsExclude/minScore）
            query_date: 可选参考日期（HS-12：相对时间基准与有界近因 boost）

        Returns:
            召回的记忆列表
        """
        normalizedFilters = normalizeRecallFilters(filters) if filters is not None else None
        start_time = time.time()
        channels, time_window, parsed_query_date = self._resolveTimeWindow(
            query, channels, time_window, query_date=query_date,
        )

        # 意图检测
        if query_intent is None:
            query_intent = self.intent_detector.detect_intent(query)

        channel_weights = self.intent_strategy.get_channel_weights(query_intent)
        retrieval_params = self.intent_strategy.get_retrieval_params(query_intent)
        effective_limit = retrieval_params.get("limit", limit)

        results = self._phase1_multichannel_recall(
            query, channels, effective_limit, channel_weights=channel_weights,
            time_window=time_window, graph_scope=self._requestGraphScope(session_id),
            filters=normalizedFilters,
        )

        # HS-12：有界乘性日期 boost（不进 RRF rank；无日期查询零变动）
        results = self._applyDateBoost(
            results, time_window=time_window, query_date=parsed_query_date,
        )

        # HS-21：注入特征检测——命中标 injectionRisk 并有界降权/可配 reject 剔除
        from neurova.cognitive_layers.memory_layer.injection_guard import (
            applyInjectionGuardToRecalled,
            injectionGuardEnabled,
        )

        injectionTrace = None
        if injectionGuardEnabled():
            manager = getattr(self, "memory_manager", None)
            scope = None
            if manager is not None:
                scope = (
                    str(getattr(manager, "_agent_id", "default") or "default"),
                    str(manager._eff_neuser_id() if hasattr(manager, "_eff_neuser_id") else "default"),
                    str(manager._eff_user_id() if hasattr(manager, "_eff_user_id") else "default"),
                    str(manager._eff_chat_scope() if hasattr(manager, "_eff_chat_scope") else "direct"),
                )
            results, injectionTrace = applyInjectionGuardToRecalled(
                results, source="neurova_recall", scope=scope,
            )
            self.last_trace["injection_guard"] = dict(injectionTrace)

        # 按分数排序
        results.sort(key=lambda m: m.score, reverse=True)
        if normalizedFilters and normalizedFilters.get("minScore") is not None:
            beforeCount = len(results)
            threshold = float(normalizedFilters["minScore"])
            results = [m for m in results if float(m.score or 0.0) >= threshold]
            self.last_trace["min_score_filter"] = {
                "minScore": threshold, "before": beforeCount, "after": len(results),
            }
        selected = results[:effective_limit]
        if includeContext:
            expandRecallContext(selected, self.memory_manager)
            self.last_trace["context_expanded"] = sum(
                1 for m in selected if m.context_before or m.context_after
            )
        if tokenBudget is not None:
            packed = packMemoriesByTokenBudget(selected, tokenBudget)
            selected = packed["packed"]
            self.last_trace["budget"] = {
                "budgetTokens": packed["budgetTokens"],
                "usedTokens": packed["usedTokens"],
                "packed": [m.memory_id for m in packed["packed"]],
                "skipped": [m.memory_id for m in packed["skipped"]],
            }
        self._persistRecallTrace(query, selected)
        self._recordRecallAttribution(session_id, query_intent, selected)
        self._creditRecalledMemories(selected)
        try:
            manager = getattr(self, "memory_manager", None)
            if manager is not None and getattr(manager, "_hit_writeback", True):
                from neurova.cognitive_layers.memory_layer.memory_operation_log import (
                    OPERATION_RECALL,
                    OUTCOME_FALLBACK,
                    OUTCOME_OK,
                    recordMemoryOperation,
                )

                fallback = bool((self.last_trace or {}).get("reranker_failed"))
                scope = (
                    str(getattr(manager, "_agent_id", "default") or "default"),
                    str(manager._eff_neuser_id() if hasattr(manager, "_eff_neuser_id") else "default"),
                    str(manager._eff_user_id() if hasattr(manager, "_eff_user_id") else "default"),
                    str(manager._eff_chat_scope() if hasattr(manager, "_eff_chat_scope") else "direct"),
                )
                recordMemoryOperation(
                    OPERATION_RECALL,
                    OUTCOME_FALLBACK if fallback else OUTCOME_OK,
                    reason="reranker_failed" if fallback else f"results={len(selected)}",
                    durationMs=(time.time() - start_time) * 1000.0,
                    scope=scope,
                )
        except Exception as exc:  # noqa: BLE001 - 操作记录失败不阻断召回（留告警）
            logger.warning("召回操作记录失败（不阻断召回）: %s", exc)
        return selected

    def _persistRecallTrace(self, query: str, memories: List[RecalledMemory]) -> Optional[str]:
        """HS-03：本轮 trace（metadata-only）落库并写 trace_id；失败不阻断召回。"""
        from neurova.cognitive_layers.memory_layer.recall_trace_store import (
            getRecallTraceStore,
            queryFingerprint,
            recallTracePersistEnabled,
        )

        if not recallTracePersistEnabled():
            return None
        try:
            from neurova.core.turn_context import get_turn_chat_scope

            manager = getattr(self, "memory_manager", None)
            agentId = (
                str(getattr(manager, "_agent_id", "") or getattr(manager, "agent_id", "") or "default")
                if manager is not None else "default"
            )
            neuserId, userId = "default", "default"
            if manager is not None and hasattr(manager, "memoryScope"):
                try:
                    scopePair = manager.memoryScope()
                    neuserId = str(scopePair[0] or "default")
                    userId = str(scopePair[1] or "default")
                except Exception:  # noqa: BLE001 - 作用域读数失败按 default（不阻断）
                    neuserId, userId = "default", "default"
            try:
                chatScope = str(get_turn_chat_scope() or "direct")
            except Exception:  # noqa: BLE001
                chatScope = "direct"
            # metadata-only：剥离查询原文与最终列表（query 以短哈希出现；不存记忆正文）
            traceView = {
                key: value
                for key, value in dict(self.last_trace or {}).items()
                if key not in ("query", "final_top", "trace_id")
            }
            payload = {
                "query_hash": queryFingerprint(query),
                "fusion_mode": self.fusion_mode,
                "trace": traceView,
                "final_top": [
                    {
                        "memory_id": getattr(m, "memory_id", ""),
                        "score": float(getattr(m, "score", 0.0) or 0.0),
                    }
                    for m in (memories or [])[:20]
                ],
            }
            traceId = getRecallTraceStore().record(
                scope=(agentId, neuserId, userId, chatScope), payload=payload,
            )
            self.last_trace["trace_id"] = traceId
            return traceId
        except Exception as e:  # noqa: BLE001 - trace 落库失败不阻断召回（留告警）
            logger.warning("召回 trace 持久化失败（不阻断召回）: %s", e)
            return None

    def _creditRecalledMemories(self, results: List[Any]) -> None:
        """D5-R7：召回命中统一记账——真回给调用方的记忆按比例回温。

        融合召回此前不记账（全仓只有 storage_engine.retrieve 一条通道记），
        同一条记忆走不同召回路径温度增长不一致。经 `creditRecallHits` 单点
        落盘（R5 同轮去重在其内生效）；记账失败不阻断召回（只留痕）。
        """
        ids = [m.memory_id for m in results if getattr(m, "memory_id", "")]
        if not ids or not getattr(self, "memory_manager", None):
            return
        try:
            self.memory_manager.creditRecallHits(ids)
        except Exception as e:
            logger.warning("召回命中记账失败（不阻断召回）: %s", e)

    def _recordRecallAttribution(
        self, session_id: Optional[str], intent: QueryIntent, results: List[Any]
    ) -> None:
        """记录本轮归属：哪个意图、哪些通道真贡献了结果（反馈写侧读它）。"""
        if not session_id:
            return
        channels = sorted({
            getattr(getattr(m, "channel", None), "value", None)
            or str(getattr(m, "channel", "") or "")
            for m in results
            if getattr(m, "channel", None)
        })
        with self._attributionLock:
            self._recallAttribution[str(session_id)] = {
                "intent": intent.value, "channels": channels,
            }
            while len(self._recallAttribution) > 64:
                self._recallAttribution.pop(next(iter(self._recallAttribution)))

    def getRecallAttribution(self, session_id: str) -> Optional[Dict[str, Any]]:
        with self._attributionLock:
            attribution = self._recallAttribution.get(str(session_id))
            return dict(attribution) if attribution else None

    def applyChannelFeedback(self, session_id: str, positive: bool) -> Dict[RecallChannel, float]:
        """把一轮 like/dislike 作用于该会话最近一轮的意图/贡献通道。"""
        attribution = self.getRecallAttribution(session_id)
        if not attribution or not attribution.get("channels"):
            return {}
        try:
            intent = QueryIntent(attribution["intent"])
        except ValueError:
            return {}
        return self.intent_strategy.applyFeedback(
            intent, attribution["channels"], bool(positive))

    def _run_with_timeout(self, func, *args, **kwargs) -> Any:
        """带超时执行"""
        from neurova.core.thread_pool import get_thread_pool

        executor = get_thread_pool()
        future = executor.submit(func, *args, **kwargs)
        try:
            return future.result(timeout=self.timeout_seconds)
        except TimeoutError:
            logger.warning("执行超时: %s", func.__name__)
            return []

    @staticmethod
    def _run_coroutine_in_thread(coro, join_timeout: Optional[float] = None) -> Any:
        """把协程投递到模块级常驻事件循环线程执行（B-10 单例化）。

        历史：BUG-5 修复曾用"每次派生新线程 + asyncio.run()"（避开
        "event loop already running"）；M-13 修复补 join 兜底超时。但每轮
        chat 召回都新建线程+事件循环，且 join 超时后线程被弃置、协程不可
        取消 —— 挂起场景线程渐进堆积。

        现契约：
        - 常驻单事件循环线程（daemon、懒启动，见 _get_recall_loop），
          本方法仅 run_coroutine_threadsafe 投递 + 有界等待；
        - 超时返回 None（M-13 语义不变：调用方以空结果继续）并**真取消**
          底层 task —— run_coroutine_threadsafe 的 future.cancel() 经
          _chain_future 传播为 asyncio Task.cancel()，CancelledError 在
          共享 loop 上就地消化：无线程弃置、无协程残留（B-10 根修口径）；
        - 协程异常照旧向调用方 re-raise；正常路径返回结果。
        shutdown_recall_loop() 供测试/停机收口。
        """
        effective_timeout = (
            join_timeout if join_timeout is not None else _COROUTINE_JOIN_TIMEOUT_SECONDS
        )
        loop = _get_recall_loop()
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        try:
            return future.result(timeout=effective_timeout)
        except FuturesTimeoutError:
            logger.warning(
                "召回协程 %ss 未完成, 已取消底层任务（常驻共享 loop, 无线程弃置）",
                effective_timeout,
            )
            future.cancel()
            return None

    def _phase1_multichannel_recall(
        self,
        query: str,
        channels: List[RecallChannel],
        limit: int,
        channel_weights: Optional[Dict[RecallChannel, float]] = None,
        time_window: Optional[Tuple["datetime.datetime", "datetime.datetime"]] = None,
        graph_scope=None,
        memory_snapshot=None,
        filters: Optional[Dict[str, Any]] = None,
    ) -> List[RecalledMemory]:
        """
        Phase 1: 多维融合召回

        Args:
            query: 查询文本
            channels: 启用的通道
            limit: 返回数量限制
            channel_weights: 意图感知的通道权重（可选，None 时使用默认权重）
            time_window: 事件时间窗（T2，temporal 通道专用，其余通道忽略）

        Returns:
            召回的记忆列表
        """
        # 插件模式：通过 ChannelRegistry 调用通道
        if self.use_plugins and self._registry is not None:
            return self._phase1_plugin_recall(
                query, channels, limit, channel_weights,
                time_window=time_window, graph_scope=graph_scope,
                memory_snapshot=memory_snapshot, filters=filters,
            )

        # 传统模式：直接调用硬编码通道
        all_results: List[RecalledMemory] = []
        # R1：各通道的 rank 映射（memory_id → 通道内名次，按通道返回序）——
        # RRF rank 空间融合的输入；去重会丢失通道内名次，必须在去重前收集。
        channel_ranks: Dict[RecallChannel, Dict[str, int]] = {}

        from neurova.core.thread_pool import get_thread_pool
        executor = get_thread_pool()
        futures = {}

        def _submitChannel(fn: Callable, *args) -> Any:
            # 线程池不继承调用方 ContextVar：memory 请求作用域/轮次 chat_scope/
            # 用户身份都在 ContextVar 里，裸 submit 会让 legacy 通道在工作线程
            # 读到 default 作用域（与插件路径预取快照的行为分叉）。逐任务拷贝
            # 上下文再提交，保证 scoped 请求下两条路径同源。
            ctx = contextvars.copy_context()
            return executor.submit(ctx.run, fn, *args)

        for channel in channels:
            if channel == RecallChannel.TEMPERATURE:
                futures[_submitChannel(self._channel_temperature, query, limit)] = channel
            elif channel == RecallChannel.TEXT:
                futures[_submitChannel(self._channel_text, query, limit)] = channel
            elif channel == RecallChannel.CATEGORY:
                futures[_submitChannel(self._channel_category, query, limit)] = channel
            elif channel == RecallChannel.GRAPH:
                futures[_submitChannel(self._channel_graph, query, limit, graph_scope)] = channel
            elif channel == RecallChannel.EMOTION:
                futures[_submitChannel(self._channel_emotion, query, limit)] = channel
            elif channel == RecallChannel.VOICE:
                futures[_submitChannel(self._channel_voice, query, limit)] = channel
            elif channel == RecallChannel.TEMPORAL:
                # T2：temporal 通道只在带时间窗时参战（无窗弃权返回空）
                futures[_submitChannel(self._channel_temporal, query, limit, time_window)] = channel

        # BUG-8 修复: as_completed 添加 timeout, 防止某通道永不返回时永久挂起
        try:
            for future in as_completed(futures, timeout=self.timeout_seconds):
                channel = futures[future]
                try:
                    results = future.result(timeout=self.timeout_seconds)
                    all_results.extend(results)
                    # R1：记录通道内名次（按通道返回序，重复 id 取首次出现）
                    ranks: Dict[str, int] = {}
                    for idx, mem in enumerate(results):
                        mid = getattr(mem, "memory_id", "")
                        if mid and mid not in ranks:
                            ranks[mid] = idx + 1
                    channel_ranks[channel] = ranks
                except (TypeError, AttributeError, NameError, ImportError) as e:
                    # BUG-7 修复: 编程错误必须 re-raise, 不能静默吞掉
                    logger.error("通道 %s 编程错误: %s", channel.value, e)
                    raise
                except Exception as e:
                    logger.error("通道 %s 检索失败: %s", channel.value, e)
        except FuturesTimeoutError:
            logger.warning("部分通道检索超时 (timeout=%ss), 返回已完成的 %d 条结果",
                           self.timeout_seconds, len(all_results))

        deduplicated = self._deduplicate_results(all_results)
        return self._fuseResults(
            query, deduplicated, channel_ranks, channel_weights, limit,
            filters=filters,
        )

    def _memoryTags(self, memoryId: str) -> List[str]:
        """当前请求作用域下该记忆的归一标签集（manager.get_memory 归属门）。"""
        manager = getattr(self, "memory_manager", None)
        if manager is None or not memoryId:
            return []
        try:
            row = manager.get_memory(memoryId)
        except Exception as e:  # noqa: BLE001 - 单条标签读取失败按无标签处理
            logger.debug("召回过滤读取标签失败(%s): %s", memoryId, e)
            row = None
        meta = row.get("metadata") if isinstance(row, dict) else None
        tags = meta.get("tags") if isinstance(meta, dict) else None
        try:
            return normalizeTagSet(tags)
        except RecallFilterError:
            return []

    def _applyTagFilters(self, memories: List[RecalledMemory], filters: Dict[str, Any]) -> List[RecalledMemory]:
        """HS-04：tagsAny（交集非空）/tagsAll（全含）/tagsExclude（任一命中剔除）。"""
        tagsAny = set(filters.get("tagsAny") or [])
        tagsAll = set(filters.get("tagsAll") or [])
        tagsExclude = set(filters.get("tagsExclude") or [])
        if not (tagsAny or tagsAll or tagsExclude):
            return memories
        kept: List[RecalledMemory] = []
        for memory in memories:
            tags = set(self._memoryTags(str(getattr(memory, "memory_id", "") or "")))
            if tagsAny and not (tags & tagsAny):
                continue
            if tagsAll and not tagsAll.issubset(tags):
                continue
            if tagsExclude and (tags & tagsExclude):
                continue
            kept.append(memory)
        return kept

    def _fuseResults(
        self,
        query: str,
        deduplicated: List[RecalledMemory],
        channel_ranks: Dict[RecallChannel, Dict[str, int]],
        channel_weights: Optional[Dict[RecallChannel, float]],
        limit: int,
        filters: Optional[Dict[str, Any]] = None,
    ) -> List[RecalledMemory]:
        channel_counts = {
            channel.value if hasattr(channel, "value") else str(channel): len(ranks or {})
            for channel, ranks in channel_ranks.items()
        }
        self.last_trace = {
            "query": query,
            "fusion_mode": self.fusion_mode,
            "channel_counts": channel_counts,
            "reranker_failed": False,
            "final_top": [],
        }
        # HS-07：读面消费 stale/invalid 标记（显式提示 + trace；无标记零变化）
        self._applyFreshnessSurface(deduplicated)

        if filters and any(filters.get(key) for key in ("tagsAny", "tagsAll", "tagsExclude")):
            beforeCount = len(deduplicated)
            deduplicated = self._applyTagFilters(deduplicated, filters)
            self.last_trace["tag_filter"] = {
                "before": beforeCount,
                "after": len(deduplicated),
                "criteria": {
                    key: filters.get(key)
                    for key in ("tagsAny", "tagsAll", "tagsExclude")
                    if filters.get(key)
                },
            }

        if self.fusion_mode == "nerf" and self._volume_renderer is not None:
            deduplicated = self._nerf_fusion(deduplicated, channel_weights, limit)
        elif self.fusion_mode == "rrf":
            deduplicated = self._rrf_fusion(
                deduplicated, channel_ranks, channel_weights, limit,
            )
        else:
            weights = channel_weights if channel_weights else self._channel_weights
            for memory in deduplicated:
                memory.score = self._fusion_score(memory, query, channel_weights=weights)
                memory.score *= self._disciplinePrior(memory)
            deduplicated.sort(key=lambda m: (-m.score, m.memory_id))
            deduplicated = deduplicated[:limit]

        deduplicated = self._apply_reranker(query, deduplicated)
        statuses = [disciplineStatusOf(m.metadata) for m in deduplicated]
        self.last_trace["discipline"] = {
            "enabled": memoryDisciplineEnabled(),
            "promoted": statuses.count("promoted"),
            "contested": statuses.count("contested"),
        }
        self.last_trace["final_top"] = [m.memory_id for m in deduplicated[:limit]]
        return deduplicated

    def _channel_temporal(
        self,
        query: str,
        limit: int,
        time_window: Optional[Tuple["datetime.datetime", "datetime.datetime"]] = None,
    ) -> List[RecalledMemory]:
        """时间窗通道（T2）：按 occurred_at 窗过滤 + 窗口分桶 spread。

        语义与 C6 isVisibleAt 正交（有效期=现在可见性，时间窗=历史问答）——
        窗内行仍须过 isVisibleAt。窗口谓词单点在 Memory.occurredWithin；
        跨度 >30 天分桶（桶数=min(5, 跨度/30 天)），每桶均摊名额防近因淹没。
        无窗/窗非法弃权（返回空，fail-open）。隔离：行池先过作用域仲裁再套窗。
        """
        results: List[RecalledMemory] = []
        if not self.memory_manager or not time_window:
            return results
        try:
            start, end = time_window
            # 作用域仲裁已在 scopedMemoryObjects 内走唯一仲裁器；谓词在
            # Memory 对象上单点调用（occurredWithin/isVisibleAt）
            all_memories = self.memory_manager.scopedMemoryObjects() or []
            in_window = []
            for mem in all_memories:
                if not mem.isVisibleAt():
                    continue
                if not mem.occurredWithin(start, end):
                    continue
                in_window.append(mem)
            if not in_window:
                return results
            # 窗口分桶 spread：大窗口按时间均分桶，各桶均摊名额
            span_days = (end - start).total_seconds() / 86400.0
            if span_days > 30:
                bucket_count = min(5, max(2, int(span_days // 30) + 1))
                bucket_span = span_days / bucket_count
                buckets: List[List[Any]] = [[] for _ in range(bucket_count)]
                for mem in in_window:
                    occ = mem.occurred_at
                    if occ.tzinfo is None:
                        occ = occ.replace(tzinfo=datetime.timezone.utc)
                    idx = int((occ - start).total_seconds() / 86400.0 / bucket_span)
                    idx = min(bucket_count - 1, max(0, idx))
                    buckets[idx].append(mem)
                per_bucket = max(1, limit // bucket_count)
                picked: List[Any] = []
                for bucket in buckets:
                    bucket.sort(
                        key=lambda m: m.occurred_at or m.created_at, reverse=True
                    )
                    picked.extend(bucket[:per_bucket])
                in_window = picked
            else:
                in_window.sort(key=lambda m: m.occurred_at or m.created_at, reverse=True)
                in_window = in_window[:limit]
            for mem in in_window[:limit]:
                results.append(
                    RecalledMemory(
                        memory_id=mem.id,
                        content=mem.plaintextContent(),
                        score=1.0,  # 窗内资格分：与文本/语义通道在融合层合成
                        channel=RecallChannel.TEMPORAL,
                        metadata=dict(mem.metadata or {}),
                        created_at=mem.created_at,
                    )
                )
            return results
        except (TypeError, ValueError) as e:
            # 窗口形态非法（参数错误）如实报错；运行期异常降级弃权
            logger.error("temporal 通道窗口参数非法: %s", e)
            raise
        except Exception as e:
            logger.warning("temporal 通道检索失败（弃权）: %s", e)
            return results

    # RRF 常数（对方同款 k=60）：纯 rank 空间，量纲免疫；加权项保留意图感知
    RRF_K = 60
    # RRF 主秩通道（R1）：只有「按相关性排序」的通道 rank 才有全额融合语义——
    # text/graph/temporal 按相关性/时间窗出序；category 是过滤型通道（general 全命中、
    # 序=装载序）、temperature 按温度排序（非相关序），其 rank 直接等权进 RRF 会主导
    # 输出（实测 category rank15 条把 RRF 拖成语料插入序）。
    RRF_RANK_CHANNELS = frozenset({
        RecallChannel.TEXT, RecallChannel.GRAPH, RecallChannel.TEMPORAL,
    })
    # 非相关序通道（temperature/emotion/voice/category）以**降权 rank 项**进入
    # 融合：保留名次+意图权重/反馈语义（D8 门、通道权重不再对排序无效），
    # 系数有界（0.25）保证不反客为主压过主通道相关性序；仅命中次级通道的行
    # 得正分并按加权名次定序，不再恒 0 按 id 垫底。
    RRF_SECONDARY_SCALE = 0.25

    def _rrf_fusion(
        self,
        deduplicated: List["RecalledMemory"],
        channel_ranks: Dict[RecallChannel, Dict[str, int]],
        channel_weights: Optional[Dict[RecallChannel, float]] = None,
        limit: int = 10,
    ) -> List["RecalledMemory"]:
        """加权 RRF 融合（R1）：主项=Σ_{相关序通道} w/(k+rank)，次级项=0.25×Σ_{非相关序通道} w/(k+rank)。

        rank 空间融合免疫各通道分数量纲差异与巨大同分群（legacy 的
        score×weight×recency 乘积实测 1e28 量级、同分群致 top5 边缘互换）；
        加权项保留意图感知通道权重（本仓特色，与对方纯等权 RRF 的合流）。
        非相关序通道降权进 rank 空间（见 RRF_SECONDARY_SCALE）：权重/反馈有
        排序语义但不占据主秩地位。D8 温度通道相关性门在通道内过滤已生效。
        """
        weights = channel_weights if channel_weights else self._channel_weights
        fused: List[RecalledMemory] = []
        for memory in deduplicated:
            rrf_score = 0.0
            for channel, ranks in channel_ranks.items():
                rank = ranks.get(memory.memory_id)
                if rank is None:
                    continue
                weight = weights.get(channel, 0.1)
                contribution = weight / (self.RRF_K + rank)
                if channel in self.RRF_RANK_CHANNELS:
                    rrf_score += contribution
                else:
                    rrf_score += self.RRF_SECONDARY_SCALE * contribution
            memory.score = rrf_score * self._disciplinePrior(memory)
            fused.append(memory)
        # 次级键 id：同 rrf 分行按 id 定序——as_completed 的通道完成序不影响
        # 最终序（同分群彻底消除，跨引擎/跨进程可复现）
        fused.sort(key=lambda m: (-m.score, m.memory_id))
        return fused[:limit]

    def _disciplinePrior(self, memory: "RecalledMemory") -> float:
        """S16：promoted/contested 状态的有界乘性权重（门控关闭时恒 1.0）。"""
        if not memoryDisciplineEnabled():
            return 1.0
        return disciplineRecallMultiplier(memory.metadata)

    def _applyFreshnessSurface(self, memories: List["RecalledMemory"]) -> None:
        """HS-07：把 stale/invalid 标记显式带进召回元数据/内容与 trace。

        只在确有标记时改写：无标记时内容与 trace 逐字段保持旧形态。
        """
        if not memories:
            return
        try:
            from neurova.cognitive_layers.memory_layer.freshness import (
                freshnessInfo,
                memoryFreshnessEnabled,
            )
        except Exception:  # noqa: BLE001
            return
        if not memoryFreshnessEnabled():
            return
        staleIds: List[str] = []
        invalidIds: List[str] = []
        hintCount = 0
        for memory in memories:
            info = freshnessInfo(getattr(memory, "metadata", None))
            if not info:
                continue
            if not isinstance(getattr(memory, "metadata", None), dict):
                memory.metadata = {}
            memory.metadata["freshness"] = info
            memory.metadata["stale"] = info["stale"]
            memory.metadata["invalid"] = info["invalid"]
            hint = str(info.get("hint") or "")
            if hint:
                memory.metadata["freshness_hint"] = hint
                content = str(getattr(memory, "content", "") or "")
                if hint not in content:
                    memory.content = (content + "\n" + hint).strip()
                hintCount += 1
            memoryId = str(getattr(memory, "memory_id", "") or "")
            if info["invalid"]:
                invalidIds.append(memoryId)
            else:
                staleIds.append(memoryId)
        if staleIds or invalidIds or hintCount:
            self.last_trace["freshness"] = {
                "stale": staleIds,
                "invalid": invalidIds,
                "hint_count": hintCount,
            }

    def _apply_reranker(
        self, query: str, memories: List["RecalledMemory"]
    ) -> List["RecalledMemory"]:
        """可插拔重排层（R1）：reranker_fn 注入，失败/超时 fail-open 降级融合序。

        契约：reranker_fn(query, memories) 返回重排后的 memory_id 列表；
        未注入（None）直通；抛错或超过 ``memoryRerankTimeoutSeconds()`` 时
        降级原融合序并在 tracer 留痕（override 不吞异常——fail-open 只降级
        排序，不伪装成功）。重排生效后按新序回写原融合分的有序分布（保留
        分差语义），调用方随后的 score 排序幂等保持重排序，不被覆盖。
        """
        if not memories or self._reranker_fn is None:
            return memories
        timeout = memoryRerankTimeoutSeconds()
        try:
            from neurova.core.thread_pool import get_thread_pool

            # 具名池隔离：挂起的模型重排不占用召回通道共享池工作线程
            future = get_thread_pool(2, name="memory-rerank").submit(
                self._reranker_fn, query, memories,
            )
            try:
                ordered_ids = future.result(timeout=timeout)
            except FuturesTimeoutError:
                future.cancel()
                logger.warning(
                    "重排层超时（%.3fs），降级融合序（fail-open）", timeout,
                )
                self.last_trace["reranker_failed"] = True
                self.last_trace["reranker_timeout"] = True
                self.last_trace["reranker"] = {
                    "method": "timeout", "timeout_seconds": timeout,
                }
                return memories
            self.last_trace["reranker"] = dict(getattr(self._reranker_fn, "lastTrace", {}) or {})
            id_set = {m.memory_id for m in memories}
            if ordered_ids is None:
                raise ValueError("reranker_fn 返回 None")
            unknown = [mid for mid in ordered_ids if mid not in id_set]
            if unknown:
                raise ValueError(f"reranker_fn 返回未知 memory_id：{unknown[:3]}")
            by_id = {m.memory_id: m for m in memories}
            reordered = [by_id[mid] for mid in ordered_ids if mid in by_id]
            # 未被重排器覆盖的行按原序补尾（诚实形态：不静默丢行）
            seen = set(ordered_ids)
            tail = [m for m in memories if m.memory_id not in seen]
            reordered.extend(tail)
            # 重排序回写分数：按新序分配原融合分的有序分布（不再压成
            # N-1…0 等距序数——等距压缩会让后置有界日期 boost（0.85/1.25）
            # 翻转原本相差数倍的相关性命中；同分用极小递减保严格序）。
            originalScores = sorted(
                (max(float(getattr(mem, "score", 0.0) or 0.0), 0.0) for mem in memories),
                reverse=True,
            )
            floor = max(originalScores[0] if originalScores else 1.0, 1.0) * 1e-6
            for rank_idx, mem in enumerate(reordered):
                baseScore = originalScores[rank_idx] if rank_idx < len(originalScores) else floor
                mem.score = max(baseScore, floor) * (1.0 - rank_idx * 1e-9)
            return reordered
        except Exception as e:
            logger.warning("重排层失败，降级融合序（fail-open）: %s", e)
            self.last_trace["reranker_failed"] = True
            return memories

    def _ensurePluginChannelsReady(self) -> None:
        """首次召回前激活已注册通道；初始化异常/超时如实记录，不伪装成空结果。

        幂等：已有 ACTIVE 通道时不重复初始化（测试/外部注入的注册表自行激活即可）。
        """
        if not self._registry or self._registry.get_active():
            return
        with self._channelInitLock:
            if self._registry.get_active():
                return
            results = self._run_coroutine_in_thread(
                self._registry.initialize_all(),
                join_timeout=self.timeout_seconds + _PLUGIN_RECALL_JOIN_GRACE_SECONDS,
            )
            if results is None:
                logger.warning("插件通道初始化超时，本轮按已激活通道继续")
                return
            failed = sorted(name for name, ok in results.items() if not ok)
            if failed:
                logger.warning("插件通道初始化失败（本轮不启用）: %s", failed)

    def _phase1_plugin_recall(
        self,
        query: str,
        channels: List[RecallChannel],
        limit: int,
        channel_weights: Optional[Dict[RecallChannel, float]] = None,
        time_window: Optional[Tuple["datetime.datetime", "datetime.datetime"]] = None,
        graph_scope=None,
        memory_snapshot=None,
        filters: Optional[Dict[str, Any]] = None,
    ) -> List[RecalledMemory]:
        """插件模式：通过 ChannelRegistry 执行通道检索"""
        from .channels.base import ChannelResult

        enabled_names = {rc.value for rc in channels}
        temporal_results = (
            self._channel_temporal(query, limit, time_window)
            if RecallChannel.TEMPORAL in channels and time_window is not None else []
        )
        channel_ranks: Dict[RecallChannel, Dict[str, int]] = {}
        all_results: List[RecalledMemory] = list(temporal_results)
        if temporal_results:
            channel_ranks[RecallChannel.TEMPORAL] = {
                memory.memory_id: index + 1
                for index, memory in enumerate(temporal_results)
            }

        # 映射 RecallChannel → 通道名称
        channel_name_map = {rc.value: rc.value for rc in RecallChannel}
        # BUG-4 修复: 检查参数 channel_weights 而非实例属性 self._channel_weights
        # 之前: `channel_weights if self._channel_weights else {}` — self._channel_weights 永远 truthy
        # 导致 channel_weights=None 时 weights=None, 后续 weights.get() 抛 AttributeError
        weights = channel_weights if channel_weights else {}

        # 注册不等于可用：`register()` 只入表，`get_active()` 只认 ACTIVE；生产没有启动钩子
        # 调用 `initialize_all()`，于是插件通道长期 INACTIVE、召回恒空。首次用到时补一次
        # （`BaseChannel.initialize()` 幂等，只置 ACTIVE）。
        self._ensurePluginChannelsReady()

        # 获取启用的插件通道
        enabled_names = {rc.value for rc in channels}
        plugin_channels = [
            ch for ch in self._registry.get_active()
            if ch.metadata.name in enabled_names and ch.metadata.name != RecallChannel.TEMPORAL.value
        ]

        # B1：同一轮召回只取一次作用域快照，供所有插件通道共享，避免每通道
        # 各做一次 get_all_memories(scoped=True) 全量深拷贝。
        if memory_snapshot is None and self.memory_manager is not None:
            try:
                memory_snapshot = self.memory_manager.get_all_memories(scoped=True)
            except Exception as e:  # noqa: BLE001 — 快照失败交回各通道独立降级
                logger.debug("插件通道共享记忆快照失败（各通道独立降级）: %s", e)

        # BUG-5 修复: 不再用废弃的 asyncio.get_event_loop(), 且确保 loop 关闭。
        # 在独立线程中用 asyncio.run() 运行协程 — 避开 "event loop already running" 问题。
        async def _run_all():
            tasks = []
            for ch in plugin_channels:
                ch_weight = weights.get(RecallChannel(ch.metadata.name), 1.0)
                tasks.append(
                    ch.retrieve(
                        query=query,
                        limit=limit,
                        weight=ch_weight,
                        memory_manager=self.memory_manager,
                        graph_scope=graph_scope,
                        memory_snapshot=memory_snapshot,
                        recall_engine=self,
                    )
                )
            # M-13 修复: gather 无超时 — 单个插件通道挂起即永久阻塞召回。
            # asyncio.wait 超时后保留已完成通道的部分结果, 挂起通道取消后放弃；
            # 异常任务以异常对象为占位（下游 isinstance(Exception) 跳过逻辑不变）。
            futures = [asyncio.ensure_future(t) for t in tasks]
            future_channels = {
                future: RecallChannel(ch.metadata.name)
                for future, ch in zip(futures, plugin_channels)
            }
            if not futures:
                return []
            done, pending = await asyncio.wait(futures, timeout=self.timeout_seconds)
            for f in pending:
                f.cancel()
            if pending:
                logger.warning(
                    "插件通道召回超时 (timeout=%ss), %d/%d 通道未完成, 以部分结果继续",
                    self.timeout_seconds, len(pending), len(futures),
                )
            results = []
            for f in done:
                if f.cancelled():
                    continue
                exc = f.exception()
                result = exc if exc is not None else f.result()
                results.append((future_channels[f], result))
            return results

        join_timeout = self.timeout_seconds + _PLUGIN_RECALL_JOIN_GRACE_SECONDS
        results_list = self._run_coroutine_in_thread(_run_all(), join_timeout=join_timeout)
        if results_list is None:
            # M-13: join 超时（通道抗取消导致 loop 未退出）—— 空结果继续而非崩溃
            results_list = []

        for channel, channel_results in results_list:
            if isinstance(channel_results, Exception):
                logger.warning("插件通道执行异常: %s", channel_results)
                continue
            if not isinstance(channel_results, list):
                continue
            ranks: Dict[str, int] = {}
            for index, cr in enumerate(channel_results):
                if isinstance(cr, ChannelResult) and cr.memory_id:
                    ranks.setdefault(cr.memory_id, index + 1)
            channel_ranks[channel] = ranks
            for cr in channel_results:
                if not isinstance(cr, ChannelResult):
                    continue
                all_results.append(
                    RecalledMemory(
                        memory_id=cr.memory_id,
                        content=cr.content,
                        score=cr.score,
                        channel=RecallChannel(cr.channel) if cr.channel in channel_name_map else RecallChannel.TEXT,
                        metadata=cr.metadata,
                    )
                )

        deduplicated = self._deduplicate_results(all_results)
        return self._fuseResults(
            query, deduplicated, channel_ranks, channel_weights, limit,
            filters=filters,
        )

    def _channel_temperature(self, query: str, limit: int) -> List[RecalledMemory]:
        """温度通道（热记忆优先；D8：按查询相关性门控）

        D7 三态基准实测：本通道原样注入 Top-30 最热记忆（score=温度/100，
        与查询无关），把相关但低温的记忆顶掉——C 态 MRR 0.751（去温度通道）
        → 0.459（含）。现按查询相关性门控：只有与查询相似度 ≥
        TEMP_CHANNEL_RELEVANCE_FLOOR 的热记忆才作为候选，温度分保留通道
        语义（越热越高）；无相关热记忆时本通道弃权（返回空），融合退回
        文本/向量等通道。
        """
        results = []

        # 从记忆管理器获取所有记忆
        if not self.memory_manager:
            return results

        try:
            # 审计 P1-D7：SQL ORDER BY temperature DESC LIMIT n（索引直取），
            # 替代全量 get_all_memories 深拷贝 + O(N log N) 排序。直调管理器
            # 公有 API——缺方法属编程错误，交由 BUG-7 re-raise 契约上抛
            limit = int(limit)
            top_memories = (
                self.memory_manager.get_top_memories_by_temperature(limit) or []
            )

            # D8 相关性门 + 评分：热但与查询无关的记忆不得借温度分挤掉相关
            # 命中。候选须与查询相似度 ≥ 门限（记忆设置 recall.
            # temp_channel_relevance_floor，缺省 0.6）；通道分 = 温度/100 ×
            # 相似度（越热越相关越高，且有界不越文本通道量级）。门失效时
            # 退回不过滤（旧行为）。
            floor = _temp_channel_floor()

            def _gate(rows: List[Dict[str, Any]]) -> List[tuple]:
                if not query or not rows:
                    return [(mem, None) for mem in rows]
                try:
                    from neurova.cognitive_layers.memory_layer.semantic_search import (
                        get_semantic_search,
                    )

                    search = get_semantic_search()
                    gated: List[tuple] = []
                    for mem in rows:
                        sim = search.compute_similarity(query, mem.get("content", ""))
                        if sim >= floor:
                            gated.append((mem, sim))
                    return gated
                except Exception as e:
                    logger.warning("温度通道相关性门失效，退回不过滤: %s", e)
                    return [(mem, None) for mem in rows]

            kept = _gate(top_memories)
            # 审计 A1/D8：候选池按 SQL 热度序截断时，冷门但强相关的记忆在
            # 塑形温度态下会被热门无关记忆挤出池子（均温 A 态却按 id 进池，
            # 造成态间不对称）。首池被 D8 门全过滤且确实发生截断时，扩大
            # 候选池重筛一次（仍受 SQL 热度序约束；常见命中路径零额外开销）。
            if query and not kept and len(top_memories) >= limit:
                expandedPool = max(limit * 4, 96)
                if expandedPool > limit:
                    expanded = (
                        self.memory_manager.get_top_memories_by_temperature(expandedPool)
                        or []
                    )
                    if len(expanded) > len(top_memories):
                        kept = _gate(expanded)

            # 转换为RecalledMemory（温度分 × 相关相似度；无相似度时退回纯温度分）
            for mem, sim in kept:
                temp_score = mem.get("temperature", 50) / 100.0
                score = temp_score * sim if sim is not None else temp_score
                results.append(RecalledMemory(
                    memory_id=mem.get("id", ""),
                    content=mem.get("content", ""),
                    score=score,
                    channel=RecallChannel.TEMPERATURE,
                    metadata={
                        "temperature": mem.get("temperature", 50),
                        "category": mem.get("category", ""),
                        **disciplineRecallTag(mem.get("metadata") or {}),
                    },
                ))
            
            logger.debug("温度通道检索: %s, 返回 %d 条", query, len(results))

        except (TypeError, AttributeError, NameError, ImportError) as e:
            # BUG-7 修复: 编程错误必须 re-raise, 不能被 except Exception 静默吞掉
            logger.error("温度通道编程错误: %s", e)
            raise
        except Exception as e:
            logger.warning("温度通道检索失败: %s", e)
        
        return results

    def _channel_text(
        self, query: str, limit: int, memory_snapshot=None,
    ) -> List[RecalledMemory]:
        """文本通道（语义相似度）"""
        results = []
        
        if not self.memory_manager:
            return results
        
        try:
            # 使用语义搜索
            from neurova.cognitive_layers.memory_layer.semantic_search import get_semantic_search
            
            search = get_semantic_search()
            all_memories = (
                memory_snapshot if memory_snapshot is not None
                else self.memory_manager.get_all_memories(scoped=True)
            )
            
            # 构建关键词索引
            memory_dicts = [m.to_dict() if hasattr(m, 'to_dict') else m for m in all_memories]
            if not search._keyword_index:
                # 全量重建必须带联想线索图（TM-2a）：不带就是「增量认线索、全量丢线索」
                # 的第二条陈旧路径。取不到（非本仓 manager 形态）时退空图，不改排序口径。
                search.build_keyword_index(
                    memory_dicts,
                    getattr(self.memory_manager, "associationCueTexts", lambda: {})(),
                )
            
            # 搜索
            matching_ids = search.search_by_keywords(query, limit=limit)

            # 转换为RecalledMemory
            # Bug 13 修复：用已转换的 memory_dicts 避免对象无 .get() 方法被 except 吞掉
            id_to_memory = {m.get("id", ""): m for m in memory_dicts}
            for mid in matching_ids:
                if mid in id_to_memory:
                    mem = id_to_memory[mid]
                    mem_content = mem.get("content", "")
                    # Bug 13 修复：用真实相似度替代硬编码 0.8
                    score = search.compute_similarity(query, mem_content) if query and mem_content else 0.0
                    results.append(RecalledMemory(
                        memory_id=mid,
                        content=mem_content,
                        score=score,
                        channel=RecallChannel.TEXT,
                        metadata={
                            "match_type": "semantic" if search._use_embedding else "keyword",
                            "category": mem.get("category", ""),
                            **disciplineRecallTag(mem.get("metadata") or {}),
                        },
                    ))
            
            # D7 评测暴露：词法候选为空时的稠密相似度兜底。关键词倒排用
            # 不重叠 2~4 字窗口，查询与正文差一个虚词（的/是）即窗口错位、
            # 零候选——此时按真实相似度（嵌入余弦）对全量快照兜底打分，
            # 相似度 ≥0.5 才入选，防止垃圾查询注入半随机结果。
            if not results and query:
                scored: List[RecalledMemory] = []
                for mem in memory_dicts:
                    mem_content = mem.get("content", "")
                    if not mem_content:
                        continue
                    score = search.compute_similarity(query, mem_content)
                    if score >= 0.5:
                        scored.append(RecalledMemory(
                            memory_id=mem.get("id", ""),
                            content=mem_content,
                            score=score,
                            channel=RecallChannel.TEXT,
                            metadata={
                                "match_type": "dense_fallback",
                                "category": mem.get("category", ""),
                                **disciplineRecallTag(mem.get("metadata") or {}),
                            },
                        ))
                scored.sort(key=lambda m: (-m.score, m.memory_id))
                results.extend(scored[:limit])
            elif results:
                results.sort(key=lambda m: (-m.score, m.memory_id))
                results = results[:limit]

            logger.debug("文本通道检索: %s, 返回 %d 条", query, len(results))

        except (TypeError, AttributeError, NameError, ImportError) as e:
            # BUG-7 修复: 编程错误必须 re-raise
            logger.error("文本通道编程错误: %s", e)
            raise
        except Exception as e:
            logger.warning("文本通道检索失败: %s", e)
        
        return results

    def _channel_category(
        self, query: str, limit: int, memory_snapshot=None,
    ) -> List[RecalledMemory]:
        """分类通道（同类别记忆）"""
        results = []
        
        if not self.memory_manager:
            return results
        
        try:
            # 从查询中推断类别
            category = self._infer_category(query)
            
            # 获取同类别记忆
            all_memories = (
                memory_snapshot if memory_snapshot is not None
                else self.memory_manager.get_all_memories(scoped=True)
            )
            
            # 筛选型通道：同类命中分数恒等，按重要性降序 + id 定序（不得
            # 继承快照装载序——温度态会改装载序，造成同库同查询漂移）。
            matches = [
                mem for mem in all_memories
                if mem.get("category", "") == category
            ]
            matches.sort(
                key=lambda mem: (
                    -float(mem.get("importance", 0.0) or 0.0),
                    str(mem.get("id", "")),
                )
            )
            for mem in matches:
                results.append(RecalledMemory(
                    memory_id=mem.get("id", ""),
                    content=mem.get("content", ""),
                    score=0.7,
                    channel=RecallChannel.CATEGORY,
                    metadata={
                        "category": category,
                        **disciplineRecallTag(mem.get("metadata") or {}),
                    },
                ))
            results = results[:limit]
            
            logger.debug("分类通道检索: %s (category=%s), 返回 %d 条", query, category, len(results))

        except (TypeError, AttributeError, NameError, ImportError) as e:
            # BUG-7 修复: 编程错误必须 re-raise
            logger.error("分类通道编程错误: %s", e)
            raise
        except Exception as e:
            logger.warning("分类通道检索失败: %s", e)
        
        return results
    
    def _infer_category(self, query: str) -> str:
        """从查询推断类别"""
        # 简单规则推断
        category_keywords = {
            "conversation": ["对话", "聊天", "说", "问", "答"],
            "technical": ["代码", "编程", "API", "数据库", "服务器"],
            "experience": ["经验", "教训", "学习", "实践"],
            "fact": ["事实", "数据", "统计", "信息"],
        }
        
        for category, keywords in category_keywords.items():
            for kw in keywords:
                if kw in query:
                    return category
        
        return "general"

    def _ensure_neuron_components(self) -> bool:
        """惰性初始化 NEURON 组件，返回是否可用

        BUG-3 修复: 用 _neuron_initialized 标志判断是否完整初始化。
        部分组件赋值后失败时, 回滚已赋值组件, 下次调用重试。
        """
        if self._neuron_initialized:
            return True
        # 清理可能的部分赋值 (上次调用失败遗留)
        self._dependency_graph = None
        self._cascade_engine = None
        self._absence_reasoner = None
        self._dependency_extractor = None
        try:
            from .dependency_graph import get_dependency_graph
            from .cascade_engine import CascadeEngine
            from .absence_reasoner import AbsenceReasoner
            from .moe_dependency_extractor import MOEDependencyExtractor

            # T4b 收口单源：NEURON 组件挂模块单例（与 neuron API、agent.dependency_graph
            # 同一份图）——此前这里自建 DependencyGraph()，图谱产物互相看不见。
            self._dependency_graph = get_dependency_graph()
            self._cascade_engine = CascadeEngine(self._dependency_graph)
            self._absence_reasoner = AbsenceReasoner(self._dependency_graph)
            self._dependency_extractor = MOEDependencyExtractor()
            self._neuron_initialized = True
            return True
        except Exception as e:
            # 回滚已赋值组件, 避免部分初始化状态
            self._dependency_graph = None
            self._cascade_engine = None
            self._absence_reasoner = None
            self._dependency_extractor = None
            self._neuron_initialized = False
            logger.debug("NEURON 组件初始化失败: %s", e)
            return False

    def _channel_graph(self, query: str, limit: int, scope=None) -> List[RecalledMemory]:
        """图通道（NEURON 依赖图谱检索）

        流程:
            1. 从查询中提取实体
            2. 查询下游/上游依赖实体
            3. 正向级联推理
            4. 去重并排序返回
        """
        if not self._ensure_neuron_components():
            return []
        scope = scope or self._requestGraphScope()

        recalled_memories: List[RecalledMemory] = []

        try:
            entities = self._dependency_extractor.entity_extractor.extract(query)
            seed_memory_ids = {
                str(match.metadata.get("memory_id"))
                for entity in entities
                for match in self._dependency_graph.find_entities(entity["name"], scope)
                if match.metadata.get("memory_id")
            }

            for entity in entities:
                matches = self._dependency_graph.find_entities(entity["name"], scope)
                for match in matches:
                    downstream = self._dependency_graph.get_downstream(match.id, scope=scope)
                    upstream = self._dependency_graph.get_upstream(match.id, scope=scope)

                    for entity_id in downstream + upstream:
                        entity_node = self._dependency_graph.get_entity(entity_id, scope)
                        if entity_node and "memory_id" in entity_node.metadata:
                            if str(entity_node.metadata["memory_id"]) in seed_memory_ids:
                                continue
                            try:
                                from neurova.cognitive_layers.memory_layer.semantic_search import get_semantic_search
                                graph_score = get_semantic_search().compute_similarity(query, entity_node.name) if query else 0.5
                            except Exception:
                                graph_score = 0.5
                            recalled_memories.append(RecalledMemory(
                                memory_id=entity_node.metadata["memory_id"],
                                content=entity_node.name,
                                score=graph_score,
                                channel=RecallChannel.GRAPH,
                                metadata=_graphFreshnessMetadata(entity_node),
                            ))

            if entities:
                matches = self._dependency_graph.find_entities(entities[0]["name"], scope)
                if matches:
                    cascade_result = self._cascade_engine.forward_cascade(matches[0].id, scope=scope)
                    for effect in cascade_result.effects:
                        entity_node = self._dependency_graph.get_entity(effect.entity_id, scope)
                        if entity_node and "memory_id" in entity_node.metadata:
                            if str(entity_node.metadata["memory_id"]) in seed_memory_ids:
                                continue
                            recalled_memories.append(RecalledMemory(
                                memory_id=entity_node.metadata["memory_id"],
                                content=entity_node.name,
                                score=effect.confidence,
                                channel=RecallChannel.GRAPH,
                                metadata=_graphFreshnessMetadata(entity_node),
                            ))
        except (TypeError, AttributeError, NameError, ImportError) as e:
            # BUG-7 修复: 编程错误必须 re-raise
            logger.error("图通道编程错误: %s", e)
            raise
        except Exception as e:
            logger.debug("图通道检索异常: %s", e)

        # 去重
        unique_memories: Dict[str, RecalledMemory] = {}
        for m in recalled_memories:
            if m.memory_id not in unique_memories or m.score > unique_memories[m.memory_id].score:
                unique_memories[m.memory_id] = m

        return sorted(unique_memories.values(), key=lambda x: x.score, reverse=True)[:limit]

    def _channel_emotion(self, query: str, limit: int) -> List[RecalledMemory]:
        """情感通道（情感相似度）

        检索与查询文本情感相似的记忆：
        1. 分析查询文本的情感
        2. 搜索相同情感类型的记忆
        3. 按情感强度排序
        """
        logger.debug("情感通道检索: %s", query)

        if not self.memory_manager:
            return []

        try:
            # 分析查询情感
            emotion_module = getattr(self.memory_manager, "emotion_module", None)
            if not emotion_module:
                return []

            # 分析查询情感
            emotion_state = emotion_module.analyze_text_emotion(query)
            if not emotion_state or emotion_state.primary_emotion.value == "neutral":
                return []

            # 搜索相同情感的记忆
            memory_ids = emotion_module.get_emotional_memories(
                emotion_type=emotion_state.primary_emotion,
                min_intensity=0.3,
                limit=limit,
            )

            results = []
            for mid in memory_ids:
                # BUG-6 修复: 用公共 API get_memory 替代直接访问 _memories 私有属性
                # BUG-10 修复: 删除未使用的 mem_dict = self.memory_manager.recall(...) 死代码
                mem_dict = self.memory_manager.get_memory(mid)
                if mem_dict:
                    mem_emotion = emotion_module.get_emotion(mid)
                    score = mem_emotion.intensity if mem_emotion else 0.5

                    results.append(
                        RecalledMemory(
                            memory_id=mid,
                            content=mem_dict.get("content", ""),
                            score=score,
                            channel=RecallChannel.EMOTION,
                            metadata={
                                "emotion": emotion_state.primary_emotion.value,
                                # BUG-14 修复: 用记忆自身的情感强度 (mem_emotion) 而非查询强度 (emotion_state)
                                "intensity": mem_emotion.intensity if mem_emotion else 0.5,
                                "category": mem_dict.get("category", ""),
                                **disciplineRecallTag(mem_dict.get("metadata") or {}),
                            },
                        )
                    )

            return results

        except (TypeError, AttributeError, NameError, ImportError) as e:
            # BUG-7 修复: 编程错误必须 re-raise
            logger.error("情感通道编程错误: %s", e)
            raise
        except Exception as e:
            logger.debug("情感通道检索失败: %s", e)
            return []

    def _channel_voice(
        self, query: str, limit: int, memory_snapshot=None,
    ) -> List[RecalledMemory]:
        """语音通道（语音转写记忆检索）

        检索语音转写记忆（用户通过语音说过的内容）：
        1. 搜索 memory_type="asr_transcription" 的记忆
        2. 按置信度和时间衰减排序
        3. 返回 RecalledMemory 对象列表
        """
        logger.debug("语音通道检索: %s", query)

        if not self.memory_manager:
            return []

        try:
            from .voice_memory_contract import (
                ASR_TRANSCRIPTION_TYPE,
                voiceMemoryKind,
                voiceMemoryScore,
            )

            # 搜索语音转写记忆
            all_memories = (
                memory_snapshot if memory_snapshot is not None
                else self.memory_manager.get_all_memories(scoped=True)
            )
            voice_memories = []

            for mem_dict in all_memories:
                if voiceMemoryKind(mem_dict) != ASR_TRANSCRIPTION_TYPE:
                    continue
                content = mem_dict.get("content", "")
                # 简单关键词匹配
                if query.lower() in content.lower() or not query.strip():
                    # 置信度×0.7 + 时间衰减×0.3（single source: voice_memory_contract）
                    score, fields = voiceMemoryScore(mem_dict, now=self._clock_fn())
                    voice_memories.append(
                        RecalledMemory(
                            memory_id=mem_dict.get("id", ""),
                            content=content,
                            score=score,
                            channel=RecallChannel.VOICE,
                            metadata={
                                **(fields or {}),
                                "category": mem_dict.get("category", ""),
                                **disciplineRecallTag(mem_dict.get("metadata") or {}),
                            },
                        )
                    )

            # 按分数排序
            voice_memories.sort(key=lambda m: m.score, reverse=True)

            return voice_memories[:limit]

        except (TypeError, AttributeError, NameError, ImportError) as e:
            # BUG-7 修复: 编程错误必须 re-raise
            logger.error("语音通道编程错误: %s", e)
            raise
        except Exception as e:
            logger.debug("语音通道检索失败: %s", e)
            return []

    def _compute_voice_recency_score(self, timestamp_str: str) -> float:
        """根据时间戳计算语音记忆的 recency_score (指数衰减)

        口径单源在 `voice_memory_contract.voiceMemoryRecency`（24h 半衰期；
        无/坏时间戳回退 0.5）。本方法保留为引擎内时钟注入适配：pluck
        `self._clock_fn()` 使冻结时钟可复现。
        """
        from .voice_memory_contract import voiceMemoryRecency

        return voiceMemoryRecency(timestamp_str, now=self._clock_fn())

    def _fusion_score(
        self,
        memory: RecalledMemory,
        query: str,
        channel_weights: Optional[Dict[RecallChannel, float]] = None,
    ) -> float:
        """计算融合分数（legacy 模式）

        Args:
            memory: 召回的记忆
            query: 查询文本
            channel_weights: 通道权重（可选，None 时使用默认权重）

        Returns:
            float: 融合分数
        """
        # 基础分数
        base_score = memory.score

        # 通道权重（意图感知或默认）
        weights = channel_weights if channel_weights else self._channel_weights

        # 时间衰减（越新越好）— BUG-2 修复: 用 created_at 而非 recalled_at
        time_decay = self._recency_score(memory)

        # HS-12 / T2 根修：temporal 通道窗内资格分恒为 1.0，去重时若覆盖 text/graph
        # 等相关性通道分，会让窗内所有记忆打平（丢掉相关性序）。多通道含 temporal
        # 时按各通道分×通道权重求和，使「窗内 + 词面更相关」自然胜出。
        channel_scores = (memory.metadata or {}).get("channel_scores") or {}
        if "temporal" in channel_scores and len(channel_scores) > 1:
            total = 0.0
            for ch_name, ch_score in channel_scores.items():
                try:
                    ch_enum = RecallChannel(ch_name)
                except ValueError:
                    ch_enum = memory.channel
                total += float(ch_score or 0.0) * float(weights.get(ch_enum, 0.1))
            return total * time_decay

        channel_weight = weights.get(memory.channel, 0.1)

        # 融合分数
        fusion_score = base_score * channel_weight * time_decay

        return fusion_score

    def _nerf_fusion(
        self,
        memories: List[RecalledMemory],
        channel_weights: Optional[Dict[RecallChannel, float]] = None,
        limit: int = 10,
    ) -> List[RecalledMemory]:
        """NeRF 体渲染融合

        将多通道 RecalledMemory 列表按通道分组，通过 VolumeRenderer
        执行透射率加权积分，再转换回 RecalledMemory 格式。

        Args:
            memories: 去重后的记忆列表
            channel_weights: 意图感知的通道权重
            limit: 返回数量

        Returns:
            体渲染后的 RecalledMemory 列表
        """
        # S16：纪律状态先乘进各通道贡献分——体渲染的分是贡献加权，
        # 在渲染前乘与在结果上乘同语义，且不会漏掉边界候选。
        for mem in memories:
            mem.score *= self._disciplinePrior(mem)

        # 按 memory_id 分组（同一条记忆可能出现在多个通道）
        memory_groups: Dict[str, List[RecalledMemory]] = {}
        for mem in memories:
            if mem.memory_id not in memory_groups:
                memory_groups[mem.memory_id] = []
            memory_groups[mem.memory_id].append(mem)

        # 转换为 VolumeRenderer 需要的格式
        channel_results: Dict[str, List[Dict]] = {}
        for mem in memories:
            ch_name = mem.channel.value if hasattr(mem.channel, "value") else str(mem.channel)
            if ch_name not in channel_results:
                channel_results[ch_name] = []
            channel_results[ch_name].append(
                {
                    "memory_id": mem.memory_id,
                    "content": mem.content,
                    "score": mem.score,
                    "metadata": mem.metadata,
                }
            )

        # 获取意图字符串
        intent_str = "exploratory"
        if channel_weights:
            # 从权重反推意图（取第一个匹配的）
            for intent in QueryIntent:
                if self.intent_strategy.get_channel_weights(intent) == channel_weights:
                    intent_str = intent.value
                    break

        # 体渲染
        rendered = self._volume_renderer.render(channel_results, intent=intent_str, limit=limit)

        # 转换回 RecalledMemory
        result = []
        for rm in rendered:
            # 找到原始记忆的元数据
            original = memory_groups.get(rm.memory_id, [None])[0]
            # 从 channel_scores 找最高贡献通道
            best_ch = "text"
            if rm.channel_scores:
                best_ch = max(rm.channel_scores, key=rm.channel_scores.get)
            try:
                channel_enum = RecallChannel(best_ch)
            except ValueError:
                channel_enum = RecallChannel.TEXT

            # 构建 metadata，包含 channel_scores 供前端展示
            meta = (
                rm.metadata.copy()
                if rm.metadata
                else (original.metadata.copy() if original and original.metadata else {})
            )
            # 将 channel_scores 注入 metadata，前端用作 NeRF 标识和可视化
            if rm.channel_scores:
                meta["channel_scores"] = rm.channel_scores
                meta["nerf_rendered"] = True

            result.append(
                RecalledMemory(
                    memory_id=rm.memory_id,
                    content=rm.content,
                    score=rm.score,
                    channel=channel_enum,
                    metadata=meta,
                )
            )

        return result

    def _recency_score(self, memory: "RecalledMemory") -> float:
        """计算时间衰减分数

        BUG-2 修复: 使用 memory.created_at (记忆原始创建时间) 而非 recalled_at (召回时间)。
        若 created_at 为 None (向后兼容), 回退到 recalled_at。

        Args:
            memory: 召回的记忆对象

        Returns:
            float: 时间衰减分数 (0.1 ~ 1.0)
        """
        # 优先用 created_at; 为 None 时回退到 recalled_at (向后兼容)
        reference_time = memory.created_at if memory.created_at is not None else memory.recalled_at
        now = self._clock_fn()
        # 时区对齐: 若 reference_time 是 naive datetime, 视为 UTC
        if reference_time.tzinfo is None:
            reference_time = reference_time.replace(tzinfo=datetime.timezone.utc)
        age_hours = (now - reference_time).total_seconds() / 3600

        # 指数衰减
        decay_rate = 0.1  # 每小时衰减10%
        score = math.exp(-decay_rate * age_hours)

        return max(0.1, score)  # 最低0.1分

    def _deduplicate_results(self, results: List[RecalledMemory]) -> List[RecalledMemory]:
        """去重结果，并合并同一条记忆的多通道证据。

        旧实现只保留分数最高的那一条命中，其余通道分与元数据直接丢弃——
        重排层（WeightRerankRunner）拿到的 docs 因此没有通道分可加权，
        所谓 weight 重排恒按原序返回（假重排）。现在同一 memory_id 的
        ``channel_scores`` 按通道取最大值合并，纪律状态等元数据也一并保留，
        供融合/重排/前端可视化共同消费。
        """
        seen: Dict[str, RecalledMemory] = {}

        for memory in results:
            channelKey = (
                memory.channel.value
                if hasattr(memory.channel, "value") else str(memory.channel)
            )
            incomingScore = float(memory.score or 0.0)
            if memory.memory_id not in seen:
                meta = dict(memory.metadata or {})
                scores = dict(meta.get("channel_scores") or {})
                previous = scores.get(channelKey)
                scores[channelKey] = (
                    max(float(previous), incomingScore)
                    if previous is not None else incomingScore
                )
                meta["channel_scores"] = scores
                memory.metadata = meta
                seen[memory.memory_id] = memory
                continue

            existing = seen[memory.memory_id]
            meta = dict(existing.metadata or {})
            for key, value in (memory.metadata or {}).items():
                if key == "channel_scores":
                    continue
                if key == DISCIPLINE_RECALL_META_KEY:
                    if not meta.get(key) and value:
                        meta[key] = value
                    continue
                meta.setdefault(key, value)
            scores = dict(meta.get("channel_scores") or {})
            previous = scores.get(channelKey)
            scores[channelKey] = (
                max(float(previous), incomingScore)
                if previous is not None else incomingScore
            )
            meta["channel_scores"] = scores
            if memory.score > existing.score:
                memory.metadata = meta
                seen[memory.memory_id] = memory
            else:
                existing.metadata = meta

        return list(seen.values())

    def _phase2_drill(
        self,
        query: str,
        intent: DrillIntent,
        seed_memories: List[RecalledMemory],
        limit: int,
        memory_snapshot=None,
    ) -> List[RecalledMemory]:
        """
        Phase 2: 意图驱动钻取

        Args:
            query: 查询文本
            intent: 钻取意图
            seed_memories: 种子记忆
            limit: 返回数量限制

        Returns:
            钻取后的记忆列表
        """
        if not seed_memories:
            return []

        # 推断钻取意图
        inferred_intent = self._infer_intent(query, intent)

        # 根据意图选择钻取策略
        if inferred_intent == DrillIntent.EXPLORE:
            return self._drill_explore(query, seed_memories, limit, memory_snapshot=memory_snapshot)
        elif inferred_intent == DrillIntent.DEEPEN:
            return self._drill_deepen(query, seed_memories, limit, memory_snapshot=memory_snapshot)
        elif inferred_intent == DrillIntent.CONNECT:
            return self._drill_connect(query, seed_memories, limit, memory_snapshot=memory_snapshot)
        elif inferred_intent == DrillIntent.CONTRAST:
            return self._drill_contrast(query, seed_memories, limit, memory_snapshot=memory_snapshot)
        elif inferred_intent == DrillIntent.VALIDATE:
            return self._drill_validate(query, seed_memories, limit, memory_snapshot=memory_snapshot)

        # 默认返回种子记忆
        return seed_memories[:limit]

    def _infer_intent(self, query: str, default_intent: DrillIntent) -> DrillIntent:
        """推断钻取意图"""
        query_lower = query.lower()

        # 关键词匹配
        if any(word in query_lower for word in ["什么是", "是什么", "定义", "概念"]):
            return DrillIntent.EXPLORE
        elif any(word in query_lower for word in ["为什么", "原因", "解释", "详细"]):
            return DrillIntent.DEEPEN
        elif any(word in query_lower for word in ["关联", "关系", "连接", "相关"]):
            return DrillIntent.CONNECT
        elif any(word in query_lower for word in ["区别", "不同", "对比", "比较"]):
            return DrillIntent.CONTRAST
        elif any(word in query_lower for word in ["确认", "验证", "正确", "真实"]):
            return DrillIntent.VALIDATE

        return default_intent

    def _active_channels(self, intent: DrillIntent) -> List[RecallChannel]:
        """根据意图确定活跃通道"""
        channel_mapping = {
            DrillIntent.EXPLORE: [RecallChannel.TEMPERATURE, RecallChannel.TEXT],
            DrillIntent.DEEPEN: [RecallChannel.TEXT, RecallChannel.GRAPH],
            DrillIntent.CONNECT: [RecallChannel.GRAPH, RecallChannel.CATEGORY],
            DrillIntent.CONTRAST: [RecallChannel.TEXT, RecallChannel.CATEGORY],
            DrillIntent.VALIDATE: [RecallChannel.TEXT, RecallChannel.EMOTION],
        }

        return channel_mapping.get(intent, list(RecallChannel))

    @staticmethod
    def _merge_drill_results(
        seed_memories: List[RecalledMemory],
        expansions: List[RecalledMemory],
        limit: int,
    ) -> List[RecalledMemory]:
        """钻取结果合并（D7 评测暴露的修复）：种子在前、扩芒补后、按 id 去重。

        此前五个钻取方法都 `return results[:limit]`——扩芒为空时把 Phase 1
        的相关命中整个丢掉；有扩芒时相关种子也会被新类别记忆顶掉。
        "X是什么"类高频问句全走 EXPLORE，召回曾因此恒空。
        """
        merged: List[RecalledMemory] = []
        seen: set = set()
        # 扩芒按分数降序 + id 定序：避免扩芒顺序继承快照装载序（温度态会
        # 改装载序），否则同库同查询的 phase2 结果随温度分布漂移。
        ordered_expansions = sorted(
            expansions, key=lambda m: (-float(m.score or 0.0), str(m.memory_id)),
        )
        for mem in list(seed_memories) + list(ordered_expansions):
            if mem.memory_id in seen:
                continue
            seen.add(mem.memory_id)
            merged.append(mem)
        return merged[:limit]

    def _drill_explore(self, query: str, seed_memories: List[RecalledMemory], limit: int, memory_snapshot=None) -> List[RecalledMemory]:
        """探索钻取 - 查找与种子记忆相关但不同类别的记忆"""
        results = []
        
        if not self.memory_manager or not seed_memories:
            return seed_memories[:limit]
        
        try:
            # 获取种子记忆的类别
            seed_categories = set()
            for mem in seed_memories:
                category = mem.metadata.get("category", "")
                if category:
                    seed_categories.add(category)
            
            # 查找不同类别的记忆
            all_memories = memory_snapshot if memory_snapshot is not None else self.memory_manager.get_all_memories(scoped=True)
            for mem in all_memories:
                mem_category = mem.get("category", "")
                mem_id = mem.get("id", "")
                
                # 排除已有的种子记忆
                seed_ids = {m.memory_id for m in seed_memories}
                if mem_id in seed_ids:
                    continue
                
                # 查找不同类别的记忆
                if mem_category and mem_category not in seed_categories:
                    results.append(RecalledMemory(
                        memory_id=mem_id,
                        content=mem.get("content", ""),
                        score=0.6,
                        channel=RecallChannel.GRAPH,
                        metadata={"drill_type": "explore", "category": mem_category},
                    ))
            
            logger.debug("探索钻取: 返回 %d 条新类别记忆", len(results))
            
        except Exception as e:
            logger.warning("探索钻取失败: %s", e)
        
        return self._merge_drill_results(seed_memories, results, limit)

    def _drill_deepen(self, query: str, seed_memories: List[RecalledMemory], limit: int, memory_snapshot=None) -> List[RecalledMemory]:
        """深化钻取 - 查找与种子记忆更深层相关的记忆"""
        results = []
        
        if not self.memory_manager or not seed_memories:
            return seed_memories[:limit]
        
        try:
            # 获取种子记忆的ID
            seed_ids = {m.memory_id for m in seed_memories}
            
            # 查找与种子记忆有共同关键词的记忆
            all_memories = memory_snapshot if memory_snapshot is not None else self.memory_manager.get_all_memories(scoped=True)
            
            for mem in all_memories:
                mem_id = mem.get("id", "")
                content = mem.get("content", "")
                
                # 排除已有的种子记忆
                if mem_id in seed_ids:
                    continue
                
                # 检查是否有共同关键词
                for seed_mem in seed_memories:
                    seed_content = seed_mem.content
                    # 简单的关键词重叠检查
                    seed_words = set(seed_content.split())
                    mem_words = set(content.split())
                    overlap = len(seed_words & mem_words)
                    
                    if overlap >= 2:  # 至少2个共同关键词
                        results.append(RecalledMemory(
                            memory_id=mem_id,
                            content=content,
                            score=0.7,
                            channel=RecallChannel.GRAPH,
                            metadata={"drill_type": "deepen", "overlap": overlap},
                        ))
                        break
            
            logger.debug("深化钻取: 返回 %d 条相关记忆", len(results))
            
        except Exception as e:
            logger.warning("深化钻取失败: %s", e)
        
        return self._merge_drill_results(seed_memories, results, limit)

    def _drill_connect(self, query: str, seed_memories: List[RecalledMemory], limit: int, memory_snapshot=None) -> List[RecalledMemory]:
        """连接钻取 - 查找连接两个种子记忆的中间记忆"""
        results = []
        
        if not self.memory_manager or len(seed_memories) < 2:
            return seed_memories[:limit]
        
        try:
            # 获取前两个种子记忆
            seed1 = seed_memories[0]
            seed2 = seed_memories[1]
            
            # 查找同时包含两个种子记忆关键词的记忆
            seed1_words = set(seed1.content.split())
            seed2_words = set(seed2.content.split())
            
            all_memories = memory_snapshot if memory_snapshot is not None else self.memory_manager.get_all_memories(scoped=True)
            seed_ids = {m.memory_id for m in seed_memories}
            
            for mem in all_memories:
                mem_id = mem.get("id", "")
                content = mem.get("content", "")
                
                # 排除已有的种子记忆
                if mem_id in seed_ids:
                    continue
                
                # 检查是否同时包含两个种子记忆的关键词
                mem_words = set(content.split())
                overlap1 = len(seed1_words & mem_words)
                overlap2 = len(seed2_words & mem_words)
                
                if overlap1 >= 1 and overlap2 >= 1:
                    results.append(RecalledMemory(
                        memory_id=mem_id,
                        content=content,
                        score=0.75,
                        channel=RecallChannel.GRAPH,
                        metadata={"drill_type": "connect", "bridge": True},
                    ))
            
            logger.debug("连接钻取: 返回 %d 条桥接记忆", len(results))
            
        except Exception as e:
            logger.warning("连接钻取失败: %s", e)
        
        return self._merge_drill_results(seed_memories, results, limit)

    def _drill_contrast(self, query: str, seed_memories: List[RecalledMemory], limit: int, memory_snapshot=None) -> List[RecalledMemory]:
        """对比钻取 - 查找与种子记忆矛盾或对比的记忆"""
        results = []
        
        if not self.memory_manager or not seed_memories:
            return seed_memories[:limit]
        
        try:
            # 查找包含否定词或对比词的记忆
            contrast_keywords = ["不", "没有", "但是", "然而", "相反", "对比", "差异"]
            
            all_memories = memory_snapshot if memory_snapshot is not None else self.memory_manager.get_all_memories(scoped=True)
            seed_ids = {m.memory_id for m in seed_memories}
            
            for mem in all_memories:
                mem_id = mem.get("id", "")
                content = mem.get("content", "")
                
                # 排除已有的种子记忆
                if mem_id in seed_ids:
                    continue
                
                # 检查是否包含对比关键词
                for keyword in contrast_keywords:
                    if keyword in content:
                        results.append(RecalledMemory(
                            memory_id=mem_id,
                            content=content,
                            score=0.65,
                            channel=RecallChannel.GRAPH,
                            metadata={"drill_type": "contrast", "keyword": keyword},
                        ))
                        break
            
            logger.debug("对比钻取: 返回 %d 条对比记忆", len(results))
            
        except Exception as e:
            logger.warning("对比钻取失败: %s", e)
        
        return self._merge_drill_results(seed_memories, results, limit)

    def _drill_validate(self, query: str, seed_memories: List[RecalledMemory], limit: int, memory_snapshot=None) -> List[RecalledMemory]:
        """验证钻取 - 查找验证种子记忆正确性的记忆"""
        results = []
        
        if not self.memory_manager or not seed_memories:
            return seed_memories[:limit]
        
        try:
            # 查找包含验证关键词的记忆
            validate_keywords = ["验证", "确认", "测试", "检查", "证明", "证据"]
            
            all_memories = memory_snapshot if memory_snapshot is not None else self.memory_manager.get_all_memories(scoped=True)
            seed_ids = {m.memory_id for m in seed_memories}
            
            for mem in all_memories:
                mem_id = mem.get("id", "")
                content = mem.get("content", "")
                
                # 排除已有的种子记忆
                if mem_id in seed_ids:
                    continue
                
                # 检查是否包含验证关键词
                for keyword in validate_keywords:
                    if keyword in content:
                        results.append(RecalledMemory(
                            memory_id=mem_id,
                            content=content,
                            score=0.6,
                            channel=RecallChannel.GRAPH,
                            metadata={"drill_type": "validate", "keyword": keyword},
                        ))
                        break
            
            logger.debug("验证钻取: 返回 %d 条验证记忆", len(results))
            
        except Exception as e:
            logger.warning("验证钻取失败: %s", e)
        
        return self._merge_drill_results(seed_memories, results, limit)
