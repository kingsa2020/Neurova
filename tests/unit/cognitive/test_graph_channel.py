"""
图通道单元测试

GraphChannel 是规范引擎 ``_channel_graph``（NEURON 依赖图谱）的薄适配；
原未接线的独立知识图谱分支已按审计 A1/F-02 退役。
"""
import asyncio

from neurova.cognitive_layers.memory_layer.channels.builtin.graph import GraphChannel


class TestGraphChannel:
    """GraphChannel 薄适配测试"""

    def test_init(self):
        channel = GraphChannel()
        assert channel is not None

    def test_metadata(self):
        channel = GraphChannel()
        meta = channel.metadata
        assert meta.name == "graph"
        assert "graph" in meta.capabilities

    def test_retired_knowledge_graph_api_removed(self):
        channel = GraphChannel()
        for name in (
            "set_knowledge_graph", "_extract_entities",
            "find_related_memories", "find_shortest_path",
        ):
            assert not hasattr(channel, name), f"未接线旧分支接口应退役: {name}"

    def test_retrieve_without_engine_or_manager_returns_empty(self):
        result = asyncio.run(GraphChannel().retrieve("test query"))
        assert result == []

    def test_retrieve_delegates_to_canonical_engine_channel(self):
        from neurova.cognitive_layers.memory_layer.neurova_recall import RecalledMemory

        calls = []

        class _Engine:
            def _channel_graph(self, query, limit, scope=None):
                calls.append((query, limit, scope))
                return [
                    RecalledMemory(memory_id="m1", content="图记忆", score=0.7),
                ]

        result = asyncio.run(
            GraphChannel().retrieve(
                "python", limit=5, recall_engine=_Engine(), graph_scope=("s",),
            )
        )
        assert calls == [("python", 5, ("s",))]
        assert [row.memory_id for row in result] == ["m1"]
        assert result[0].score == 0.7
