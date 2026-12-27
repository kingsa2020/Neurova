"""
PatternMiner v1.0.0 — PrefixSpan 序列模式挖掘

Phase 2 P2-1: 从工具执行日志中发现高频工具序列模式。
使用 PrefixSpan 算法进行频繁序列模式挖掘。

核心流程:
  当轮工具调用序列（post_chat_pipeline 从 tool 消息取 `tool_name`）──▶ add_sequence()
      │
      ▼
  PrefixSpan 投影数据库增长
...
"""

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set, Tuple

from neurova.core.logger import get_logger
from neurova.evolution.persistence import PersistedStateMixin

logger = get_logger(__name__)


@dataclass
class FrequentPattern:
    """频繁模式数据。

    `success_rate` 是三态（工单 013）：来自**含该模式的序列所携带的客观结果**聚合
    （`wins/(wins+losses)`），None = 这些序列一条客观结果都没有（无证据），
    既不是 0.5 也不是 0.0。消费方（遗传种子、技能模板）据 None 判"无据不投票"。
    """

    tools: List[str]
    support: int
    context: str = ""
    success_rate: Optional[float] = None


class PatternMiner(PersistedStateMixin):
    """
    PatternMiner v1.0.0 — PrefixSpan 序列模式挖掘

    从工具执行日志中发现高频工具序列模式。
    使用 PrefixSpan 算法进行频繁序列模式挖掘。
    """

    def __init__(self, min_support: int = 2, min_length: int = 2, max_length: int = 10):
        """
        初始化 PatternMiner

        Args:
            min_support: 最小支持度阈值
            min_length: 最小模式长度
            max_length: 最大模式长度
        """
        self.min_support = min_support
        self.min_length = min_length
        self.max_length = max_length

        # 存储所有序列
        self._sequences: List[List[str]] = []
        # 存储序列上下文
        self._contexts: List[str] = []
        # 与序列按位对齐的客观结果位（True/False/None，None=本轮无票据，工单 013）
        self._outcomes: List[Optional[bool]] = []
        # 存储所有工具
        self._all_tools: Set[str] = set()
        # 存储挖掘结果
        self._patterns: List[FrequentPattern] = []
        # 持久化挂载（未挂载=纯内存/测试语义，零 IO）
        self._init_state_persistence()

        logger.info(
            f"PatternMiner initialized: min_support={min_support}, min_length={min_length}, max_length={max_length}"
        )

    @property
    def sequence_count(self) -> int:
        """记录序列总数"""
        return len(self._sequences)

    @property
    def unique_tools_count(self) -> int:
        """统计唯一工具数"""
        return len(self._all_tools)

    def add_sequence(self, sequence, context: str = "",
                     success: Optional[bool] = None) -> None:
        """
        添加工具调用序列

        Args:
            sequence: 工具调用序列，可以是字符串列表或 ToolEntry 对象列表
            context: 上下文描述（可选）
            success: 本条序列的**客观结果位**（工单 013）：服务端票据三态
                （`TicketEvidence.ticket`）。None = 无证据，既不投成功票也不投失败票；
                调用方不得用判空/默认 True 把它抹成有票。
        """
        # 提取工具名称
        tool_names = []
        for item in sequence:
            if hasattr(item, "tool_name"):
                tool_names.append(item.tool_name)
            elif isinstance(item, str):
                tool_names.append(item)
            else:
                logger.warning("Unknown sequence item type: %s", type(item))
                continue

        if tool_names:
            self._sequences.append(tool_names)
            self._all_tools.update(tool_names)
            if context:
                self._contexts.append(context)
            else:
                self._contexts.append("")
            self._outcomes.append(success)
            logger.debug("Added sequence: %s", tool_names)
            self._maybe_persist()

    def mine(self) -> List[FrequentPattern]:
        """
        挖掘频繁模式

        Returns:
            FrequentPattern 列表
        """
        if not self._sequences:
            return []

        # 使用 PrefixSpan 算法挖掘频繁模式
        self._patterns = self._mine_sequences()

        # 按支持度排序
        self._patterns.sort(key=lambda p: p.support, reverse=True)

        logger.info(" mined %s patterns", len(self._patterns))
        return self._patterns

    def get_top_patterns(self, k: int = 10) -> List[FrequentPattern]:
        """
        获取 Top-K 模式（按支持度排序）

        Args:
            k: 返回的模式数量

        Returns:
            Top-K 频繁模式列表
        """
        if not self._patterns:
            self.mine()

        return self._patterns[:k]

    def reset(self) -> None:
        """清空所有数据"""
        self._sequences.clear()
        self._contexts.clear()
        self._outcomes.clear()
        self._all_tools.clear()
        self._patterns.clear()
        self._maybe_persist()
        logger.info("PatternMiner reset")

    def _snapshot_payload(self) -> Dict[str, Any]:
        """序列缓冲快照（_patterns 为派生态，不落盘、按需重挖）。"""
        return {
            "version": 1,
            "sequences": [list(seq) for seq in self._sequences],
            "contexts": list(self._contexts),
            "outcomes": list(self._outcomes),
        }

    def _restore_payload(self, data: Dict[str, Any]) -> None:
        sequences = data.get("sequences", [])
        contexts = data.get("contexts", [])
        outcomes = data.get("outcomes", [])
        self._sequences = [
            [str(t) for t in seq] for seq in sequences if isinstance(seq, list)
        ]
        # 上下文与序列按位置对齐：缺失补空串、超长截断（损坏容忍）
        self._contexts = [str(c) for c in contexts][: len(self._sequences)]
        while len(self._contexts) < len(self._sequences):
            self._contexts.append("")
        # 结果位同套对齐，但缺失补 None：旧状态文件没有 outcomes 时是"无证据"，
        # 补 False 会把历史上每一次复用都记成客观失败票（工单 013）
        self._outcomes = [
            o if isinstance(o, bool) else None for o in outcomes
        ][: len(self._sequences)]
        while len(self._outcomes) < len(self._sequences):
            self._outcomes.append(None)
        self._all_tools = {tool for seq in self._sequences for tool in seq}
        self._patterns = []

    def to_skill_template_list(
        self,
        min_support: Optional[int] = None,
        min_success_rate: float = 0.0,
        top_n: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """
        将挖掘出的高频模式导出为 AutoSkillBuilder 可用的格式

        Args:
            min_support: 最小支持度阈值，如果为 None 则使用 self.min_support
            min_success_rate: 最小成功率（暂未使用）

        Returns:
            技能模板列表
        """
        if not self._patterns:
            self.mine()

        support_threshold = min_support if min_support is not None else self.min_support

        templates = []
        for pattern in self._patterns:
            if pattern.support >= support_threshold:
                template = {
                    "tools": pattern.tools,
                    "context": pattern.context,
                    "support": pattern.support,
                    # 工单 013：不再谎报 1.0 —— None 表示这些序列没有客观结果，
                    # 消费方（技能封装/注册）据此判无据，不得当满分票用
                    "success_rate": pattern.success_rate,
                }
                templates.append(template)

        if top_n is not None:
            templates = templates[:top_n]
        logger.info("Exported %s skill templates", len(templates))
        return templates

    def _mine_sequences(self) -> List[FrequentPattern]:
        """
        使用 PrefixSpan 算法挖掘频繁模式

        支持度与客观成功率都在**投影数据库**上这一趟算出（`_projected_stats`）——
        原实现每个候选模式都回调 `_pattern_stats` 回扫全部原始序列，实测
        （135 序列 / 442k 模式）耗时 38.7s；投影库统计把每层扩展收敛为
        当前投影子集一趟扫描，语义不变（支持度＝含该模式的序列数）。
        """
        entries = list(zip(self._sequences, self._outcomes))
        if not entries:
            return []

        patterns: List[FrequentPattern] = []

        # 1. 频繁 1-项集（投影根库 = 全部序列）
        for item, (support, success_rate) in self._projected_stats(entries).items():
            # 2. 递归挖掘投影数据库
            patterns.extend(self._prefix_span(self._project_entries(entries, item), [item], 1))
            # 3. 单个频繁项作为模式（如果长度 >= min_length，即 min_length <= 1）
            if self.min_length <= 1:
                patterns.append(
                    FrequentPattern(
                        tools=[item],
                        support=support,
                        context=f"Single item: {item}",
                        success_rate=success_rate,
                    )
                )

        return patterns

    def _projected_stats(
        self, entries: List[Tuple[List[str], Optional[bool]]]
    ) -> Dict[str, Tuple[int, Optional[float]]]:
        """一趟扫投影库：每个项的（支持度, 客观成功率）。

        支持度 = 投影库中含该项的序列数；成功率 = 这些序列结果位
        `wins/(wins+losses)`，一条客观结果都没有时为 None（无证据）。
        """
        support: Dict[str, int] = {}
        wins: Dict[str, int] = {}
        losses: Dict[str, int] = {}
        for seq, outcome in entries:
            for item in set(seq):
                support[item] = support.get(item, 0) + 1
                if outcome is True:
                    wins[item] = wins.get(item, 0) + 1
                elif outcome is False:
                    losses[item] = losses.get(item, 0) + 1
        stats: Dict[str, Tuple[int, Optional[float]]] = {}
        for item, count in support.items():
            if count < self.min_support:
                continue
            evidenced = wins.get(item, 0) + losses.get(item, 0)
            rate = (wins.get(item, 0) / evidenced) if evidenced else None
            stats[item] = (count, rate)
        return stats

    @staticmethod
    def _project_entries(
        entries: List[Tuple[List[str], Optional[bool]]], item: str
    ) -> List[Tuple[List[str], Optional[bool]]]:
        """投影数据库：保留每条序列中 item 首次出现之后的后缀（携带原结果位）。

        原序列每个最多产出一条后缀（1:1 对应原序列）——支持度计数随之成立。
        """
        projected: List[Tuple[List[str], Optional[bool]]] = []
        for seq, outcome in entries:
            for index, seq_item in enumerate(seq):
                if seq_item == item:
                    suffix = seq[index + 1 :]
                    if suffix:
                        projected.append((suffix, outcome))
                    break
        return projected

    def _prefix_span(
        self,
        projected_db: List[Tuple[List[str], Optional[bool]]],
        prefix: List[str],
        depth: int,
    ) -> List[FrequentPattern]:
        """
        PrefixSpan 递归挖掘

        Args:
            projected_db: 投影数据库（后缀 + 原序列结果位）
            prefix: 当前前缀
            depth: 递归深度

        Returns:
            FrequentPattern 列表
        """
        patterns = []

        # 检查深度限制
        if depth >= self.max_length:
            return patterns

        # 统计投影数据库中每个项出现次数 + 结果位（一趟）
        for item, (support, success_rate) in self._projected_stats(projected_db).items():
            new_prefix = prefix + [item]

            # 如果模式长度符合要求，添加到结果
            if len(new_prefix) >= self.min_length:
                patterns.append(
                    FrequentPattern(
                        tools=new_prefix,
                        support=support,
                        context=f"Pattern: {' -> '.join(new_prefix)}",
                        success_rate=success_rate,
                    )
                )

            # 递归挖掘新的投影数据库
            new_projected_db = self._project_entries(projected_db, item)
            if new_projected_db:
                sub_patterns = self._prefix_span(new_projected_db, new_prefix, depth + 1)
                patterns.extend(sub_patterns)

        return patterns

    def _pattern_stats(self, pattern: List[str]) -> Tuple[int, Optional[float]]:
        """模式的支持度与客观成功率（一趟扫描，两者共用"含该模式的序列"这一域）。

        成功率 = 这些序列结果位的 `wins/(wins+losses)`；None 只出现在一个客观结果
        都没有时 —— 那是"无证据"，不是"全失败"（0.0）也不是中性票（0.5）。
        """
        support = wins = losses = 0
        for seq, outcome in zip(self._sequences, self._outcomes):
            if not self._is_subsequence(pattern, seq):
                continue
            support += 1
            if outcome is True:
                wins += 1
            elif outcome is False:
                losses += 1

        evidenced = wins + losses
        return support, (wins / evidenced if evidenced else None)

    def _count_pattern_support(self, pattern: List[str]) -> int:
        """
        计算模式在原始序列中的支持度

        Args:
            pattern: 模式（工具序列）

        Returns:
            支持度（出现次数）
        """
        return self._pattern_stats(pattern)[0]

    def _is_subsequence(self, pattern: List[str], sequence: List[str]) -> bool:
        """
        检查模式是否是序列的子序列

        Args:
            pattern: 模式
            sequence: 序列

        Returns:
            是否是子序列
        """
        if not pattern:
            return True

        pattern_idx = 0
        for seq_item in sequence:
            if pattern_idx < len(pattern) and seq_item == pattern[pattern_idx]:
                pattern_idx += 1
                if pattern_idx == len(pattern):
                    return True

        return False
