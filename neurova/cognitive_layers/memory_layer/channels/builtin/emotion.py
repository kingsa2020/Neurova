"""
EmotionChannel — 情感通道（情感相似度）

薄适配：委托规范引擎 ``_channel_emotion``。
"""

from typing import List

from ..base import (
    BaseChannel,
    ChannelMetadata,
    ChannelResult,
    recalledToChannelResults,
    resolveRecallEngine,
)


class EmotionChannel(BaseChannel):
    """情感通道：基于情感相似度检索记忆"""

    @property
    def metadata(self) -> ChannelMetadata:
        return ChannelMetadata(
            name="emotion",
            display_name="情感通道",
            description="检索与查询情感相似的记忆",
            capabilities=["emotion", "sentiment"],
        )

    async def retrieve(self, query: str, limit: int = 10, weight: float = 1.0, **kwargs) -> List[ChannelResult]:
        engine = resolveRecallEngine(kwargs)
        if engine is None:
            return []
        memories = engine._channel_emotion(query, limit)
        return recalledToChannelResults(memories, "emotion", weight, limit)
