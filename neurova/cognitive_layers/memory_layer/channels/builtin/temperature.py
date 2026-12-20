"""
TemperatureChannel — 温度通道（热记忆优先）

薄适配：委托规范引擎 ``_channel_temperature``（含 D8 查询相关性门）。
"""

from typing import List

from ..base import (
    BaseChannel,
    ChannelMetadata,
    ChannelResult,
    recalledToChannelResults,
    resolveRecallEngine,
)


class TemperatureChannel(BaseChannel):
    """温度通道：按温度（活跃度）排序检索记忆"""

    @property
    def metadata(self) -> ChannelMetadata:
        return ChannelMetadata(
            name="temperature",
            display_name="温度通道",
            description="按记忆温度（活跃度）排序检索热记忆",
            capabilities=["temperature", "recency"],
        )

    async def retrieve(self, query: str, limit: int = 10, weight: float = 1.0, **kwargs) -> List[ChannelResult]:
        engine = resolveRecallEngine(kwargs)
        if engine is None:
            return []
        memories = engine._channel_temperature(query, limit)
        return recalledToChannelResults(memories, "temperature", weight, limit)
