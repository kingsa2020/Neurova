# -*- coding: utf-8 -*-
"""live-verify：真 seeded manager + 真 NeurovaRecallEngine 的链级 shadow。

不是 HTTP 后端；是**真 SQLite + 真召回引擎 + 真 RetryChain** 的进程内活验：
shadow on/off 返回结果相等，`lastShadow` 有读数，旧结果不被改写。
"""
from __future__ import annotations

import asyncio
import copy
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from neurova.agent.memory_retrieval_chain import (  # noqa: E402
    MemoryRetrievalChain,
    RetrievalContext,
    RetrievalResult,
    RetrievalStrategy,
    qualityFromScore,
)
from neurova.benchmark.recall_quality import (  # noqa: E402
    build_seeded_manager,
    make_engine,
    warmup_engine,
)

PROBE_CLOCK = lambda: datetime(2026, 11, 1, 8, 0, 0, tzinfo=timezone.utc)  # noqa: E731


class _ReplayRetriever:
    """回放一次真 NeurovaRecallEngine 的 `RetrievalResult`（同一检索、两份副本）。

    两次独立引擎调用会因温度/时钟/内部计数产生分数漂移，不能用于严格
    相等比对；本活验先跑真引擎一次，再把同一结果回放给 shadow on/off。
    """

    name = "NeurovaRecall"
    priority = 10

    def __init__(self, captured: RetrievalResult):
        self._captured = captured

    async def retrieve(self, context: RetrievalContext) -> RetrievalResult:
        return RetrievalResult(
            memories=copy.deepcopy(self._captured.memories),
            source=self._captured.source,
            quality=self._captured.quality,
            quality_level=self._captured.quality_level,
            retrieval_time=self._captured.retrieval_time,
            metadata=copy.deepcopy(self._captured.metadata),
        )

    def get_quality_score(self, results, query):
        return self._captured.quality


async def _run(captured: RetrievalResult, query: str):
    chain = MemoryRetrievalChain()
    chain.add_retriever(_ReplayRetriever(captured))
    result = await chain.retrieve(
        RetrievalContext(query=query, limit=5, strategy=RetrievalStrategy.CHAIN)
    )
    return chain, result


async def main() -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        manager, role_to_id, queries = build_seeded_manager(
            str(Path(tmp) / "shadow.db"), "C", fixed_ids=True, now_override=PROBE_CLOCK(),
        )
        manager._hit_writeback = False
        engine = make_engine(manager, clock=PROBE_CLOCK)
        warmup_engine(engine, queries, role_to_id)
        query = queries[0][1]
        rows = engine.recall_flat(query, limit=5)
        captured = RetrievalResult(
            memories=[row.to_dict() for row in rows],
            source="NeurovaRecall",
            quality=1.0 if rows else 0.0,
            quality_level=qualityFromScore(1.0 if rows else 0.0),
            retrieval_time=0.0,
        )

        os.environ.pop("NEUROVA_RECALL_FUSION_V2", None)
        _, legacy = await _run(captured, query)

        os.environ["NEUROVA_RECALL_FUSION_V2"] = "shadow"
        shadow_chain, shadow = await _run(captured, query)

        print("captured top score:", max((r.get("score", 0) for r in captured.memories), default=0))
        print("legacy source:", legacy.source, "rows:", len(legacy.memories))
        print("shadow source:", shadow.source, "rows:", len(shadow.memories))
        print("legacy row ids:", [row.get("memory_id") for row in legacy.memories[:5]])
        print("shadow row ids:", [row.get("memory_id") for row in shadow.memories[:5]])
        print("lastShadow:", shadow_chain.lastShadow)

        assert legacy.source == shadow.source, "shadow 改了 source"
        assert legacy.quality == shadow.quality, "shadow 改了 quality"
        assert legacy.memories == shadow.memories, "shadow 改了返回 memories"
        assert shadow_chain.lastShadow.get("shadowTop"), "shadow 无读数"
        assert shadow_chain.lastShadow.get("candidateCount", 0) > 0, "shadow 无候选"
        print("PASS: shadow 只记录，不改返回结果")
        return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
