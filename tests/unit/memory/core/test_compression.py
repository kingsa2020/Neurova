"""
MemoryCompressor（记忆压缩）单元测试 — 按当前真实 API 重写

真实 API:
- MemoryCompressor(storage=None, llm_client=None, config=None)
- compress(memories: List[Dict], strategy=CompressionStrategy.*, **kwargs) -> CompressionResult
  CompressionResult: original_count/compressed_count/removed_count/merged_count/strategy/duration_ms/details
"""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from neurova.cognitive_layers.memory_layer.compression import (
    CompressionStrategy,
    MemoryCompressor,
)


@pytest.fixture
def compressor():
    return MemoryCompressor()


def _mem(i, content, category="conversation", temperature=50.0):
    return {
        "id": f"mem_{i}",
        "content": content,
        "category": category,
        "temperature": temperature,
    }


class TestInit:
    def test_default_init(self, compressor):
        assert compressor is not None
        assert hasattr(compressor, "compress")

    def test_strategies_available(self):
        assert {s.value for s in CompressionStrategy} >= {
            "tier", "semantic", "aggregation", "rule_based",
        }


class TestSemanticCompression:
    def test_identical_memories_merged(self, compressor):
        memories = [
            _mem(1, "用户喜欢喝咖啡"),
            _mem(2, "用户喜欢喝咖啡"),
            _mem(3, "完全不同的内容关于量子物理"),
        ]
        result = compressor.compress(memories, strategy=CompressionStrategy.SEMANTIC)
        assert result.original_count == 3
        assert result.merged_count >= 1 or result.removed_count >= 1
        assert result.duration_ms >= 0

    def test_unique_memories_preserved(self, compressor):
        memories = [
            _mem(1, "量子计算机的运算原理"),
            _mem(2, "今天下午去超市买了苹果"),
        ]
        result = compressor.compress(memories, strategy=CompressionStrategy.SEMANTIC)
        # 完全不相似的记忆不应被合并掉
        assert result.original_count == result.compressed_count + result.merged_count or (
            result.compressed_count == result.original_count
        )

    def test_empty_input(self, compressor):
        result = compressor.compress([], strategy=CompressionStrategy.SEMANTIC)
        assert result.original_count == 0
        assert result.compressed_count == 0

    @pytest.mark.parametrize("maxGroupSize, expectedMergedCount", [(1, 0), (2, 3), (10, 5)])
    def testSemanticCompressionHonorsConfiguredGroupLimit(
        self, maxGroupSize, expectedMergedCount
    ):
        compressor = MemoryCompressor(
            config={"similarity_threshold": 0.7, "max_memories_per_group": 10}
        )
        memories = [_mem(i, "用户喜欢喝咖啡和茶") for i in range(6)]

        result = compressor.compress(
            memories,
            strategy=CompressionStrategy.SEMANTIC,
            max_group_size=maxGroupSize,
        )

        groups = result.details["groups"]
        memberIds = [
            memberId for group in groups for memberId in group["member_ids"]
        ]
        assert all(len(group["member_ids"]) <= maxGroupSize for group in groups)
        if maxGroupSize == 1:
            assert not groups
        else:
            assert groups
            assert sorted(memberIds) == sorted(memory["id"] for memory in memories)
            assert len(memberIds) == len(set(memberIds))
        assert result.merged_count == expectedMergedCount

    def testSemanticCompressionConcurrentBatchesMatchSerialResults(self):
        from neurova.cognitive_layers.memory_layer.compression import get_memory_compressor

        compressor = get_memory_compressor()
        batchA = [_mem(f"a{i}", "用户喜欢喝咖啡和茶") for i in range(6)]
        batchB = [_mem(f"b{i}", "山间清晨云雾弥漫") for i in range(4)]
        expectedA = compressor.compress(batchA)
        expectedB = compressor.compress(batchB)
        assert (expectedA.merged_count, expectedB.merged_count) == (5, 3)
        ready = threading.Event()
        resume = threading.Event()

        class PausingBatch(list):
            """A 第一次遍历完正文后暂停，让 B 完成同一单例上的压缩。"""

            def __iter__(self):
                yield from super().__iter__()
                ready.set()
                assert resume.wait(10)

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(compressor.compress, PausingBatch(batchA))
            try:
                assert ready.wait(5)
                second = pool.submit(get_memory_compressor().compress, batchB)
                resultB = second.result(timeout=5)
            finally:
                resume.set()
            resultA = first.result(timeout=5)
        assert resultA.details == expectedA.details
        assert resultB.details == expectedB.details
        assert (resultA.merged_count, resultB.merged_count) == (5, 3)

    def testBatchWithoutIdsDoesNotShareVectors(self, compressor):
        result = compressor.compress([{"content": "apple"}, {"content": "river"}])
        assert result.details["groups"] == []
        assert result.compressed_count == 2


class TestAggregationCompression:
    @staticmethod
    def _windowMemory(
        i,
        category="conversation",
        created_at="2026-12-28T10:00:00+00:00",
    ):
        return {
            "id": f"m{i}",
            "content": f"第{i}条记录",
            "category": category,
            "created_at": created_at,
            "importance": 0.5,
            "temperature": 50.0,
        }

    def testAggregationKeepsGroupAtLimitUnchanged(self):
        memories = [self._windowMemory(i) for i in range(10)]
        result = MemoryCompressor().compress(
            memories, strategy=CompressionStrategy.AGGREGATION
        )
        assert "error" not in result.details
        assert result.original_count == 10
        assert result.compressed_count == 10
        assert result.removed_count == 0
        assert result.merged_count == 0
        groups = result.details["aggregation_groups"]
        assert len(groups) == 1
        assert groups[0]["aggregated"] is False
        assert groups[0]["member_ids"] == [m["id"] for m in memories]
        assert groups[0]["output_ids"] == [m["id"] for m in memories]

    def testAggregationCollapsesGroupAboveLimit(self):
        memories = [self._windowMemory(i) for i in range(11)]
        result = MemoryCompressor().compress(
            memories, strategy=CompressionStrategy.AGGREGATION
        )
        assert "error" not in result.details
        assert result.original_count == 11
        assert result.compressed_count == 1
        assert result.removed_count == 10
        assert result.merged_count == 10
        groups = result.details["aggregation_groups"]
        assert len(groups) == 1
        group = groups[0]
        assert group["aggregated"] is True
        assert group["member_ids"] == [m["id"] for m in memories]
        assert len(group["output_ids"]) == 1
        assert group["output_ids"][0].startswith("agg_")

    def testAggregationSeparatesCategoryAndTimeWindows(self):
        windowA = [self._windowMemory(i) for i in range(11)]
        windowB = [
            self._windowMemory(100 + i, created_at="2026-12-29T10:00:00+00:00")
            for i in range(5)
        ]
        otherCategory = [
            self._windowMemory(200 + i, category="knowledge")
            for i in range(3)
        ]
        memories = windowA + windowB + otherCategory
        result = MemoryCompressor().compress(
            memories, strategy=CompressionStrategy.AGGREGATION
        )
        assert "error" not in result.details
        assert result.original_count == 19
        assert result.compressed_count == 1 + 5 + 3
        assert result.merged_count == 10
        groups = result.details["aggregation_groups"]
        assert len(groups) == 3
        inputIds = [m["id"] for m in memories]
        memberIds = [mid for g in groups for mid in g["member_ids"]]
        assert sorted(memberIds) == sorted(inputIds)
        byMembers = {tuple(g["member_ids"]): g for g in groups}
        assert byMembers[tuple(m["id"] for m in windowA)]["aggregated"] is True
        assert byMembers[tuple(m["id"] for m in windowB)]["aggregated"] is False
        assert byMembers[tuple(m["id"] for m in otherCategory)]["aggregated"] is False

    def testUnknownStrategyRaisesInsteadOfZeroChange(self):
        compressor = MemoryCompressor()
        with pytest.raises(ValueError, match="Unknown compression strategy"):
            compressor.compress([_mem(1, "内容")], strategy="unknown_strategy")

    def testAggregateGroupPinsContentAndMembership(self):
        from neurova.cognitive_layers.memory_layer.compression import MemoryGroup

        compressor = MemoryCompressor()
        group = MemoryGroup(
            category="conversation",
            time_window="2026-12-28T00:00:00+00:00",
            memories=[
                self._windowMemory(1),
                self._windowMemory(2),
                self._windowMemory(3),
            ],
        )
        aggregated = compressor._aggregate_group(group)
        assert len(aggregated) == 1
        item = aggregated[0]
        assert item["type"] == "aggregated"
        assert item["content"] == "第1条记录 | 第2条记录 | 第3条记录"
        assert item["metadata"]["compression"] == "aggregation"
        assert item["metadata"]["original_ids"] == ["m1", "m2", "m3"]
        assert item["metadata"]["original_count"] == 3
        assert item["metadata"]["time_window"] == "2026-12-28T00:00:00+00:00"
        assert compressor._aggregate_group(
            MemoryGroup(category="conversation", time_window="t", memories=[])
        ) == []


class TestRuleBasedCompression:
    def test_rule_based_runs(self, compressor):
        memories = [
            _mem(1, "低重要性旧记忆A", temperature=5.0),
            _mem(2, "低重要性旧记忆B", temperature=6.0),
            _mem(3, "重要记忆：用户生日是1月1日", temperature=90.0),
        ]
        result = compressor.compress(memories, strategy=CompressionStrategy.RULE_BASED)
        assert result.original_count == 3


class TestTierCompression:
    def test_tier_runs(self, compressor):
        memories = [_mem(i, f"分层压缩测试{i}", temperature=30.0 + i) for i in range(8)]
        result = compressor.compress(memories, strategy=CompressionStrategy.TIER)
        assert result.original_count == 8


class TestStats:
    def test_get_stats_dict(self, compressor):
        stats = compressor.get_stats()
        assert isinstance(stats, dict)
