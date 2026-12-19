"""
VoiceChannel — 语音通道（语音转写记忆检索）

检索语音转写记忆（用户通过语音说过的内容）。
"""

from typing import List

from ...voice_memory_contract import (
    ASR_TRANSCRIPTION_TYPE,
    voiceMemoryKind,
    voiceMemoryScore,
)
from ..base import BaseChannel, ChannelMetadata, ChannelResult
from neurova.memory_discipline import disciplineRecallTag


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
        memory_manager = kwargs.get("memory_manager")
        if not memory_manager:
            return []

        try:
            all_memories = kwargs.get("memory_snapshot")
            if all_memories is None:
                all_memories = memory_manager.get_all_memories(scoped=True)
            voice_memories = []

            for mem in all_memories:
                if voiceMemoryKind(mem) != ASR_TRANSCRIPTION_TYPE:
                    continue
                content = mem.get("content", "")
                if query.lower() in content.lower() or not query.strip():
                    score, fields = voiceMemoryScore(mem)
                    voice_memories.append(
                        ChannelResult(
                            memory_id=mem.get("id", ""),
                            content=content,
                            score=score * weight,
                            channel="voice",
                            metadata={
                                **(fields or {}),
                                **disciplineRecallTag(mem.get("metadata") or {}),
                            },
                        )
                    )

            voice_memories.sort(key=lambda m: m.score, reverse=True)
            return voice_memories[:limit]

        except Exception as e:
            self._logger.debug("语音通道检索失败: %s", e)
            return []
