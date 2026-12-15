# -*- coding: utf-8 -*-
"""TKG（时效知识图谱）检索适配器（补课 5.2）。

旧私有 TKG 存储（temporal_knowledge_graph.py）曾是全仓零实例化的孤岛模块，
本适配器把它接入 MemoryRetrievalChain 作为补充知识源；012 之后权威移到底座
knowledge_facts（工单 012 灭 B01），旧存储已按教义第 7 条整体退役（2026-11-14）——
本适配器现在适配的是底座读面 TemporalFactReader。

- priority=26：在 KnowledgeRetriever(25) 之后、Cache(30) 之前
  （记忆 >> 知识库 >> TKG 事实 >> 缓存）
- 检索调 query_tkg_for_context/forQuery（只取当前有效事实，时效语义由底座自管）
- 事实转 dict：{id, content: "subject predicate object", ...}
"""
import asyncio
import time
from typing import Any, Dict, List, Optional

from neurova.agent.memory_retrieval_chain import qualityFromKnowledgeScore
from neurova.agent.retrieval_quality import QualityReading, qualityFromEvidence
from neurova.core.logger import get_logger
from neurova.core.tenant_scope import resolve_tenant

logger = get_logger(__name__)

class TKGRetrieverAdapter:
    """适配底座时效事实读面（TemporalFactReader），作为检索链的事实级补充源。"""

    def __init__(self, tkg):
        """
        参数:
            tkg: 时效事实读面实例（需有 forQuery 或 query_tkg_for_context 方法）
        """
        self._tkg = tkg
        self._name = "TKGRetriever"
        self._priority = 26

    @property
    def name(self) -> str:
        return self._name

    @property
    def priority(self) -> int:
        return self._priority

    async def retrieve(self, context) -> Any:
        """执行 TKG 事实检索"""
        from neurova.agent.memory_retrieval_chain import RetrievalResult, RetrievalQuality

        start_time = time.monotonic()

        try:
            # query_tkg_for_context：关键词抽取 + 时效窗口 + 置信度排序，
            # 直接返回 dict 列表（query_current 只按 S/P/O 精确匹配，不适合文本查询）
            metadata = getattr(context, "metadata", None) or {}
            tenantId = resolve_tenant(metadata)
            # 部门分类白名单（specs/2026-11-07 批 E）：时效读面同口径收口
            allowedCats = metadata.get("allowed_categories")
            allowedArg = list(allowedCats) if allowedCats is not None else None
            if hasattr(self._tkg, "forQuery"):
                result = self._tkg.forQuery(
                    context.query, maxFacts=context.limit, tenantId=tenantId,
                    allowedCategories=allowedArg,
                )
            else:
                result = self._tkg.query_tkg_for_context(
                    context.query, max_facts=context.limit
                )
            if asyncio.iscoroutine(result):
                facts = await result
            else:
                facts = result

            elapsed = time.monotonic() - start_time

            if not facts:
                return RetrievalResult(
                    memories=[],
                    source=self._name,
                    quality=0.0,
                    quality_level=RetrievalQuality.FAILED,
                    quality_state="unevidenced",
                    retrieval_time=elapsed,
                    metadata={"retriever_type": "tkg", "hits": 0},
                )

            memories = [self._fact_to_dict(f) for f in facts[: context.limit]]
            reading = self.get_quality_reading(memories, context.query)
            quality = reading.score
            quality_level = qualityFromKnowledgeScore(quality)

            return RetrievalResult(
                memories=memories,
                source=self._name,
                quality=quality,
                quality_level=quality_level,
                quality_state=reading.state,
                retrieval_time=elapsed,
                metadata={"retriever_type": "tkg", "hits": len(memories)},
            )

        except Exception as e:
            logger.error("TKGRetriever failed: %s", e)
            raise

    @staticmethod
    def _fact_to_dict(fact: Any) -> Dict[str, Any]:
        """TemporalFact（dict 或对象）→ 检索链标准 memory dict。"""
        if isinstance(fact, dict):
            subject = fact.get("subject", "")
            predicate = fact.get("predicate", "")
            object_ = fact.get("object", "")
            fid = fact.get("id", "")
            created = fact.get("valid_from", "")
        else:
            subject = getattr(fact, "subject", "")
            predicate = getattr(fact, "predicate", "")
            object_ = getattr(fact, "object", "")
            fid = getattr(fact, "id", "")
            created = getattr(fact, "valid_from", "") or ""
        content = " ".join(p for p in (subject, predicate, object_) if p)
        return {
            "id": fid,
            "fact_id": fid,   # 句柄认得出这是底座事实，引用才能点到血缘（工单 024）
            "content": content,
            "type": "tkg_fact",
            "created_at": str(created),
        }

    def get_quality_reading(self, results: List[Dict[str, Any]], query: str) -> QualityReading:
        """评估 TKG 检索质量：数量 30% + 关键词重合 70%。"""
        if not results:
            return qualityFromEvidence(source="tkg", hits=0)

        query_keywords = set((query or "").lower().split())
        relevance_score = 0.0
        if query_keywords:
            total_overlap = 0.0
            n = 0
            for item in results:
                content = (item.get("content") or "").lower()
                combined = set(content.split())
                overlap = len(query_keywords.intersection(combined))
                if combined:
                    total_overlap += overlap / len(query_keywords)
                n += 1
            if n:
                relevance_score = total_overlap / n

        return qualityFromEvidence(
            source="tkg", hits=len(results), relevance=relevance_score,
            weights={"count": 0.3, "relevance": 0.7},
        )

    def get_quality_score(self, results: List[Dict[str, Any]], query: str) -> float:
        """协议兼容：只返回 float；三态由 get_quality_reading 提供。"""
        return self.get_quality_reading(results, query).score

