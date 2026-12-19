"""
TextChannel — 文本通道（语义相似度）

基于关键词/TF-IDF 的文本匹配检索。
"""

import re
from typing import List, Set

from ..base import BaseChannel, ChannelMetadata, ChannelResult
from neurova.memory_discipline import disciplineRecallTag

_WORD_RE = re.compile(r"[a-z0-9_]+")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")


def _queryTerms(query: str) -> Set[str]:
    """查询词元：ASCII 词 + 中文二元组（不再整句 split 成一个 token）。"""
    text = str(query or "").lower()
    terms = set(_WORD_RE.findall(text))
    for run in _CJK_RE.findall(text):
        if len(run) == 1:
            terms.add(run)
        else:
            terms.update(run[i:i + 2] for i in range(len(run) - 1))
    return terms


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
        memory_manager = kwargs.get("memory_manager")
        if not memory_manager:
            return []

        try:
            all_memories = kwargs.get("memory_snapshot")
            if all_memories is None:
                all_memories = memory_manager.get_all_memories(scoped=True)
            query_words = _queryTerms(query)
            if not query_words:
                return []
            scored = []

            for mem in all_memories:
                content = mem.get("content", "")
                content_lower = content.lower()
                matched = sum(1 for w in query_words if w in content_lower)
                if matched <= 0:
                    continue
                score = (matched / len(query_words)) * weight
                scored.append(
                    ChannelResult(
                        memory_id=mem.get("id", ""),
                        content=content,
                        score=score,
                        channel="text",
                        metadata={
                            "match_type": "keyword",
                            **disciplineRecallTag(mem.get("metadata") or {}),
                        },
                    )
                )

            scored.sort(key=lambda m: m.score, reverse=True)
            return scored[:limit]

        except Exception as e:
            self._logger.debug("文本通道检索失败: %s", e)
            return []
