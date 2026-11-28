"""MemoryManager 统计读面。"""
from __future__ import annotations

from typing import Any, Dict


class MemoryStatsMixin:
    def stats(self) -> Dict[str, Any]:
        """获取统计信息"""
        return self.get_stats()

    def get_stats(self, agent_wide: bool = False) -> Dict[str, Any]:
        """获取统计信息"""
        with self._lock:
            # M-06: 基集构造移入锁内（同 recall/get_memories 修复）
            base = self._agent_memories() if agent_wide else self._scoped_memories()
            # Issue #68：分类分布是"17 维分类是否真起作用"的唯一可观测读数——
            # 此前库里 99% 是 general 却无处可查。按生效作用域统计，与 total 同口径。
            by_category: Dict[str, int] = {}
            by_type: Dict[str, int] = {}
            for m in base:
                cat = getattr(getattr(m, "category", None), "value", None) or "unknown"
                mtype = getattr(getattr(m, "memory_type", None), "value", None) or "unknown"
                by_category[cat] = by_category.get(cat, 0) + 1
                by_type[mtype] = by_type.get(mtype, 0) + 1
            return {
                # 审计修复: 统计按生效作用域计数, 不泄漏其他用户的数据量;
                # agent_wide=True(管理页)按 agent 全量口径计数。
                "total_memories": len(base),
                "remember_count": self._stats["remember_count"],
                "recall_count": self._stats["recall_count"],
                "bus_events": self._memoryEventsPublished,
                "bus_handlers": self._memoryBusHandlerCount(),
                # 联想线索读数（TM-2a）：写入侧长了多少条、覆盖多少行、归一键去重后剩多少。
                # 该面已被 `GET /v1/memory/stats` 读（api/endpoints/memory/crud.py:118-125），
                # 不是只写不读的指标。批 C 的模型生成计数也挂在这里分账。
                "association_cues": self.associationCueStats(),
                # 通道点火读数（批 C-1）：fired/injected/droppedByGate/skipped* 全部要有出口，
                # 否则「加了线索但没人用它」与「线索没生效」两种形态在观测上同形。
                "cue_channel": self.associationCueChannelStats(),
                # 分类闭环读数（0 是正常态；auto_classified_count 为 0 表示
                # 自动分类没有被任何写入路径使用）
                "by_category": by_category,
                "by_memory_type": by_type,
                "auto_classified_count": self._stats["auto_classified_count"],
                "auto_classify_declared_skipped_count": self._stats[
                    "auto_classify_declared_skipped_count"
                ],
                "unknown_memory_type_count": self._stats["unknown_memory_type_count"],
                "unknown_category_count": self._stats["unknown_category_count"],
                # 导入侧累计的"取代声明落了空"：写进 _stats 就要在读面看得见，
                # 否则这条读数只写不读（/memory/stats 走的就是本方法）。
                "supersede_unresolved_count": self._stats.get(
                    "supersede_unresolved_count", 0
                ),
                # Issue #72：冲突是记忆侧的一条真实产出，读数必须与检测链同源。
                # 此前 `get_conflict_summary()` 全仓零调用方，检出了什么在读取侧看不见。
                "conflicts": self._conflictReading(),
            }

    def get_full_stats(self, agent_wide: bool = False) -> Dict[str, Any]:
        """获取完整统计"""
        return self.get_stats(agent_wide=agent_wide)
