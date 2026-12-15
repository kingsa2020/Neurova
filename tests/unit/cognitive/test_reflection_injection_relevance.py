"""反思注入相关性：当前输入零重叠的教训不占 ≤3 名额（2026-12-15）。

背景：`select_reflection_logs` 只按状态/置信取反思，调用点手里有 `user_input`
却不传——旧教训会被无条件取回，与当前任务无关也进 prompt。契约：

1. 传了非空 `user_input` 且**至少一条**候选与它相关时，只保有重叠的条目；
2. 全部零重叠时退回原全集（不能因为查不到就把反思注入饿死）；
3. 缺省 `user_input` 时行为与旧实现一致（validated 置信 top2 → pending/applied 时间序 → ≤3）。

相关判定复用知识库批次的单源分词（`_tokenize_for_match`），不引入新分词器。
"""

import asyncio
import os
import shutil
import tempfile
import unittest

from neurova.cognitive_layers.memory_layer.manager import MemoryManager
from neurova.cognitive_layers.meta_cognition_layer.growth_log import (
    GrowthLogManager,
    ReflectionLogStatus,
    ReflectionType,
)


def _make_glog(pool):
    """真 MemoryManager（临时库）+ GrowthLogManager——绝不连生产库。"""
    d = tempfile.mkdtemp()
    pool.append(d)
    mm = MemoryManager(
        db_path=os.path.join(d, "relevance.db"),
        agent_id="relevance_agent",
        user_id="relevance_user",
    )
    return GrowthLogManager(memory_manager=mm)


class SelectReflectionRelevanceTest(unittest.TestCase):
    def setUp(self):
        self._tmp = []
        self.glog = _make_glog(self._tmp)

    def tearDown(self):
        shutil.rmtree(self._tmp[0], ignore_errors=True)

    def _add(self, lesson, confidence=0.5, status=None):
        entry = asyncio.run(
            self.glog.generate_log(
                type=ReflectionType.INSIGHT,
                title=lesson[:20],
                content=lesson,
                insights=[lesson],
                confidence=confidence,
            )
        )
        if status is not None:
            entry.status = status
        return entry

    def test_query_keeps_only_overlapping(self):
        from neurova.context.orchestrator import select_reflection_logs

        self._add("排序任务按降序把大数放在前面")
        db = self._add("数据库查询先枚举可能的价格字段再核对单位")
        self._add("回答前先确认用户真正关心的点")

        selected = select_reflection_logs(
            self.glog, user_input="数据库里的价格字段怎么查"
        )

        assert [e.id for e in selected] == [db.id]

    def test_no_query_keeps_old_selection(self):
        from neurova.context.orchestrator import select_reflection_logs

        for lesson in ("第一条教训", "第二条教训", "第三条教训"):
            self._add(lesson)

        selected = select_reflection_logs(self.glog)

        assert len(selected) == 3, "缺省 user_input 必须保持旧行为（≤3 条）"

    def test_no_overlap_falls_back_to_full_set(self):
        from neurova.context.orchestrator import select_reflection_logs

        for lesson in (
            "排序任务按降序把大数放在前面",
            "数据库查询先枚举可能的价格字段再核对单位",
            "回答前先确认用户真正关心的点",
        ):
            self._add(lesson)

        selected = select_reflection_logs(self.glog, user_input="今天天气怎么样")

        assert len(selected) == 3, "全部零重叠时应退回全集，而不是注入空块"

    def test_validated_priority_and_cap_preserved_with_query(self):
        from neurova.context.orchestrator import select_reflection_logs

        v1 = self._add(
            "数据库价格字段先核对单位",
            confidence=0.9,
            status=ReflectionLogStatus.VALIDATED,
        )
        v2 = self._add(
            "数据库查询先枚举价格列",
            confidence=0.8,
            status=ReflectionLogStatus.VALIDATED,
        )
        self._add(
            "回答前先确认用户真正关心的点",
            confidence=0.99,
            status=ReflectionLogStatus.VALIDATED,
        )  # 与查询无关的 validated：应被相关过滤剔除
        pending = self._add("数据库价格字段有多个候选")

        selected = select_reflection_logs(
            self.glog, user_input="数据库价格字段怎么查"
        )

        assert len(selected) == 3, "总预算仍 ≤3"
        assert selected[0].id == v1.id, "validated 按置信排序"
        assert selected[1].id == v2.id
        assert pending.id in [e.id for e in selected]


if __name__ == "__main__":
    unittest.main()
