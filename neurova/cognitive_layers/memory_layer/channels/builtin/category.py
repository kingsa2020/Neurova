"""
CategoryChannel — 分类通道（同类别记忆）

薄适配：委托规范引擎 ``_channel_category``（按查询推断类别过滤）。
"""

from typing import List

from ..base import (
    BaseChannel,
    ChannelMetadata,
    ChannelResult,
    recalledToChannelResults,
    resolveRecallEngine,
)


class CategoryChannel(BaseChannel):
    """分类通道：按类别匹配检索记忆"""

    @property
    def metadata(self) -> ChannelMetadata:
        return ChannelMetadata(
            name="category",
            display_name="分类通道",
            description="按记忆类别匹配检索同类记忆",
            capabilities=["category", "classification"],
        )

    async def retrieve(self, query: str, limit: int = 10, weight: float = 1.0, **kwargs) -> List[ChannelResult]:
        engine = resolveRecallEngine(kwargs)
        if engine is None:
            return []
        memories = engine._channel_category(
            query, limit, memory_snapshot=kwargs.get("memory_snapshot"),
        )
        return recalledToChannelResults(memories, "category", weight, limit)
