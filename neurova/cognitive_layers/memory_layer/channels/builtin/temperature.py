"""
TemperatureChannel — 温度通道（热记忆优先）

检索温度最高的记忆，模拟"热记忆优先浮现"。
"""

from typing import List

from ..base import BaseChannel, ChannelMetadata, ChannelResult
from neurova.memory_discipline import disciplineRecallTag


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
        memory_manager = kwargs.get("memory_manager")
        if not memory_manager:
            return []

        try:
            top_reader = getattr(memory_manager, "get_top_memories_by_temperature", None)
            if callable(top_reader):
                all_memories = top_reader(limit) or []
            else:
                all_memories = kwargs.get("memory_snapshot")
                if all_memories is None:
                    all_memories = memory_manager.get_all_memories(scoped=True)
            scored = []

            for mem in all_memories:
                temp = float(mem.get("temperature", 50))
                content = mem.get("content", "")
                score = (temp / 100.0) * weight

                scored.append(
                    ChannelResult(
                        memory_id=mem.get("id", ""),
                        content=content,
                        score=score,
                        channel="temperature",
                        metadata={
                            "temperature": temp,
                            **disciplineRecallTag(mem.get("metadata") or {}),
                        },
                    )
                )

            scored.sort(key=lambda m: m.score, reverse=True)
            return scored[:limit]

        except Exception as e:
            self._logger.debug("温度通道检索失败: %s", e)
            return []
