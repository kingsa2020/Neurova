"""
GraphChannel — 图通道（关系图谱）

薄适配：委托规范引擎 ``_channel_graph``（NEURON 依赖图谱，作用域感知）。
原未接线的独立知识图谱分支已按审计 A1/F-02 退役。
"""

from typing import List

from ..base import (
    BaseChannel,
    ChannelMetadata,
    ChannelResult,
    recalledToChannelResults,
    resolveRecallEngine,
)


class GraphChannel(BaseChannel):
    """图通道：基于 NEURON 依赖图谱检索关联记忆"""

    @property
    def metadata(self) -> ChannelMetadata:
        return ChannelMetadata(
            name="graph",
            display_name="图通道",
            description="基于 NEURON 依赖图谱检索关联记忆",
            capabilities=["graph", "relation", "entity", "path"],
        )

    async def retrieve(self, query: str, limit: int = 10, weight: float = 1.0, **kwargs) -> List[ChannelResult]:
        engine = resolveRecallEngine(kwargs)
        if engine is None:
            return []
        memories = engine._channel_graph(query, limit, scope=kwargs.get("graph_scope"))
        return recalledToChannelResults(memories, "graph", weight, limit)
