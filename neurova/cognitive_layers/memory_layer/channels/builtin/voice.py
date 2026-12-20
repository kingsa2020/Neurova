"""
VoiceChannel — 语音通道（语音转写记忆检索）

薄适配：委托规范引擎 ``_channel_voice``。
"""

from typing import List

from ..base import (
    BaseChannel,
    ChannelMetadata,
    ChannelResult,
    recalledToChannelResults,
    resolveRecallEngine,
)


class VoiceChannel(BaseChannel):
    """语音通道：检索语音转写记忆"""

    @property
    def metadata(self) -> ChannelMetadata:
        return ChannelMetadata(
            name="voice",
            display_name="语音通道",
            description="检索语音转写记忆",
            capabilities=["voice", "asr", "transcription"],
        )

    async def retrieve(self, query: str, limit: int = 10, weight: float = 1.0, **kwargs) -> List[ChannelResult]:
        engine = resolveRecallEngine(kwargs)
        if engine is None:
            return []
        memories = engine._channel_voice(
            query, limit, memory_snapshot=kwargs.get("memory_snapshot"),
        )
        return recalledToChannelResults(memories, "voice", weight, limit)
