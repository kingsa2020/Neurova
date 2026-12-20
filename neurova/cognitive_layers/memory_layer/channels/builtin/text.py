"""
TextChannel — 文本通道（语义相似度）

薄适配：委托规范引擎 ``_channel_text``（关键词倒排 + 稠密相似度兜底）。
"""

from typing import List

from ..base import (
    BaseChannel,
    ChannelMetadata,
    ChannelResult,
    recalledToChannelResults,
    resolveRecallEngine,
)


class TextChannel(BaseChannel):
    """文本通道：基于文本相似度检索记忆"""

    @property
    def metadata(self) -> ChannelMetadata:
        return ChannelMetadata(
            name="text",
            display_name="文本通道",
            description="基于文本关键词匹配和语义相似度检索记忆",
            capabilities=["text", "semantic", "keyword"],
        )

    async def retrieve(self, query: str, limit: int = 10, weight: float = 1.0, **kwargs) -> List[ChannelResult]:
        engine = resolveRecallEngine(kwargs)
        if engine is None:
            return []
        memories = engine._channel_text(
            query, limit, memory_snapshot=kwargs.get("memory_snapshot"),
        )
        return recalledToChannelResults(memories, "text", weight, limit)
