# -*- coding: utf-8 -*-
"""live-verify：真实多源**配对** A/B（同一批捕获候选上比较三档）。

真 SQLite + 真 CognitiveStorageEngine + 真 NeurovaRecallEngine（legacy / rrf 两路）。
每个 query 只真跑一次两路检索并捕获候选；`off / shadow / on` 三档排序都在
同一批候选上计算，跨运行漂移被消除——差异只来自融合口径本身。

另跑一次真链 shadow 与 on：前者证明 `lastShadow` 读数落地，后者证明
`on` 分支真的走 `fuseRecallSources`。不是 HTTP 后端；是进程内真管线。
"""
from __future__ import annotations

import asyncio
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
from neurova.agent.recall_coordinate import fuseRecallSources  # noqa: E402
from neurova.benchmark.recall_quality import (  # noqa: E402
    DECOY_MAP,
    build_seeded_manager,
    make_engine,
    warmup_engine,
)
from neurova.cognitive_layers.memory_layer.neurova_recall import (  # noqa: E402
    NeurovaRecallEngine,
)

PROBE_CLOCK = lambda: datetime(2026, 11, 1, 8, 0, 0, tzinfo=timezone.utc)  # noqa: E731
TOPK = int(os.environ.get("NEUROVA_AB_TOPK") or "5")


class _RecallAdapter:
    def __init__(self, engine, name: str, priority: int):
        self.engine = engine
        self.name = name
        self.priority = priority

    async def retrieve(self, context: RetrievalContext) -> RetrievalResult:
        rows = self.engine.recall_flat(context.query, limit=context.limit)
        memories = [row.to_dict() for row in rows]
        quality = 1.0 if memories else 0.0
        return RetrievalResult(
            memories=memories,
            source=self.name,
            quality=quality,
            quality_level=qualityFromScore(quality),
            retrieval_time=0.0,
        )

    def get_quality_score(self, results, query):
        return 1.0 if results else 0.0


def _buildChain(recallLegacy, recallRrf):
    chain = MemoryRetrievalChain()
    chain.add_retriever(_RecallAdapter(recallLegacy, "RecallLegacy", 10))
    chain.add_retriever(_RecallAdapter(recallRrf, "RecallRRF", 20))
    return chain


async def _capture(recallLegacy, recallRrf, queries):
    captured = []
    for _category, query, expectedRid, _confusableRid in queries:
        legacyRows = [
            row.to_dict() for row in recallLegacy.recall_flat(query, limit=TOPK)
        ]
        rrfRows = [
            row.to_dict() for row in recallRrf.recall_flat(query, limit=TOPK)
        ]
        captured.append(
            {
                "query": query,
                "expected": expectedRid,
                "legacy": legacyRows,
                "rrf": rrfRows,
            }
        )
    return captured


def _result(rows, source):
    quality = 1.0 if rows else 0.0
    return RetrievalResult(
        memories=list(rows),
        source=source,
        quality=quality,
        quality_level=qualityFromScore(quality),
        retrieval_time=0.0,
    )


def _onFused(item):
    return fuseRecallSources(
        [_result(item["legacy"], "RecallLegacy"), _result(item["rrf"], "RecallRRF")],
        limit=TOPK,
    )


def _onIds(item):
    return [row.get("memory_id") for row in _onFused(item)["shadow"]]


def _fusionReadout(captured, role_to_id):
    """切换门：top-k overlap / Kendall tau 按查询聚合，不只看单条。"""
    overlaps = []
    taus = []
    divergent = []
    for item in captured:
        fused = _onFused(item)
        divergence = fused["divergence"]
        overlaps.append(divergence["topOverlap"])
        taus.append(divergence["kendallTau"])
        if divergence["topOverlap"] < 0.5:
            expected = role_to_id[item["expected"]]
            legacyIds = [row.get("memory_id") for row in item["legacy"]]
            shadowIds = [row.get("memory_id") for row in fused["shadow"]]
            legacyRank = legacyIds.index(expected) + 1 if expected in legacyIds else 0
            shadowRank = shadowIds.index(expected) + 1 if expected in shadowIds else 0
            divergent.append(
                {
                    "query": item["query"],
                    "overlap": divergence["topOverlap"],
                    "expectedRankLegacy": legacyRank,
                    "expectedRankOn": shadowRank,
                    "legacyTop": divergence["legacyTop"],
                    "shadowTop": divergence["shadowTop"],
                }
            )
    total = max(1, len(captured))
    return {
        "meanTopOverlap": round(sum(overlaps) / total, 4),
        "minTopOverlap": round(min(overlaps), 4) if overlaps else 0.0,
        "meanKendallTau": round(sum(taus) / total, 4),
        "highDivergence": len(divergent),
        "samples": divergent,
    }


def _metrics(captured, role_to_id, mode):
    hit = 0
    mrr = 0.0
    trapFail = 0
    trapBaselineHit = 0
    trapQueries = []
    rows = 0
    for item in captured:
        if mode in ("off", "shadow"):
            ids = [row.get("memory_id") for row in item["legacy"]][:TOPK]
        else:
            ids = _onIds(item)
        expected = role_to_id[item["expected"]]
        rank = ids.index(expected) + 1 if expected in ids else 0
        if rank and rank <= TOPK:
            hit += 1
        if rank:
            mrr += 1.0 / rank
        decoys = {
            role_to_id[rid] for rid in DECOY_MAP.get(item["query"], []) if rid in role_to_id
        }
        baselineIds = [row.get("memory_id") for row in item["legacy"]][:TOPK]
        baselineHit = expected in baselineIds
        before = [decoy for decoy in decoys if rank and decoy in ids[:rank]]
        if before:
            trapFail += 1
            if baselineHit:
                trapBaselineHit += 1
            trapQueries.append(
                {"query": item["query"], "expectedRank": rank, "decoysBefore": before}
            )
        rows += len(ids)
    total = max(1, len(captured))
    return {
        "hit": round(hit / total, 4),
        "mrr": round(mrr / total, 4),
        "trapFail": trapFail,
        "trapBaselineHit": trapBaselineHit,
        "rows": rows,
        "trapQueries": trapQueries,
    }


async def _integrationReadout(manager, role_to_id, queries, captured):
    """真链 shadow/on 各跑一次：证明接线与读数，不参与指标。"""
    target = None
    for item in captured:
        if item["legacy"] and item["rrf"]:
            target = item
            break
    if target is None:
        return {"shadow": {}, "on": {}}

    recallLegacy = make_engine(manager, clock=PROBE_CLOCK)
    recallRrf = NeurovaRecallEngine(
        memory_manager=manager,
        use_plugins=False,
        clock=PROBE_CLOCK,
        fusion_mode="rrf",
    )
    warmup_engine(recallLegacy, queries, role_to_id)
    warmup_engine(recallRrf, queries, role_to_id)

    context = RetrievalContext(
        query=target["query"], limit=TOPK, strategy=RetrievalStrategy.CHAIN
    )
    os.environ["NEUROVA_RECALL_FUSION_V2"] = "shadow"
    shadowChain = _buildChain(recallLegacy, recallRrf)
    await shadowChain.retrieve(context)

    os.environ["NEUROVA_RECALL_FUSION_V2"] = "on"
    os.environ["NEUROVA_RECALL_FUSION_BASELINE"] = "1"
    onChain = _buildChain(recallLegacy, recallRrf)
    onResult = await onChain.retrieve(context)
    fusionWindow = onChain.lastShadow.get("fusionWindow", {}) or {}
    return {
        "shadow": dict(shadowChain.lastShadow),
        "on": {
            "source": onResult.source,
            "fusionState": onChain.lastShadow.get("fusion_state"),
            "shadowTop": onChain.lastShadow.get("shadowTop"),
            "pairedCount": fusionWindow.get("pairedCount"),
            "pairedP95Ms": fusionWindow.get("pairedP95Ms"),
            "legacyP95Ms": fusionWindow.get("legacyP95Ms"),
            "pairedRatio": fusionWindow.get("pairedRatio"),
        },
    }


async def main() -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        manager, role_to_id, queries = build_seeded_manager(
            str(Path(tmp) / "ab.db"), "C", fixed_ids=True, now_override=PROBE_CLOCK(),
        )
        manager._hit_writeback = False
        recallLegacy = make_engine(manager, clock=PROBE_CLOCK)
        recallRrf = NeurovaRecallEngine(
            memory_manager=manager,
            use_plugins=False,
            clock=PROBE_CLOCK,
            fusion_mode="rrf",
        )
        warmup_engine(recallLegacy, queries, role_to_id)
        warmup_engine(recallRrf, queries, role_to_id)

        captured = await _capture(recallLegacy, recallRrf, queries)
        results = {mode: _metrics(captured, role_to_id, mode) for mode in ("off", "shadow", "on")}
        divergence = _fusionReadout(captured, role_to_id)
        readout = await _integrationReadout(manager, role_to_id, queries, captured)

        for mode in ("off", "shadow", "on"):
            row = results[mode]
            print(
                f"{mode:6s} hit@{TOPK}={row['hit']:.4f} mrr={row['mrr']:.4f} "
                f"trap={row['trapFail']} trapBaseHit={row['trapBaselineHit']} rows={row['rows']}"
            )
        for mode in ("off", "on"):
            if results[mode].get("trapQueries"):
                print(f"trap {mode}: {results[mode]['trapQueries']}")
        print(f"readout shadow: fusion={readout['shadow'].get('fusion_state', '-')} "
              f"candidates={readout['shadow'].get('candidateCount', 0)} "
              f"top={readout['shadow'].get('shadowTop')}")
        print(f"readout on: source={readout['on'].get('source')} "
              f"fusion={readout['on'].get('fusionState', '-')} "
              f"top={readout['on'].get('shadowTop')} "
              f"paired={readout['on'].get('pairedCount')} "
              f"fusionP95={readout['on'].get('pairedP95Ms')}ms "
              f"legacyP95={readout['on'].get('legacyP95Ms')}ms "
              f"ratio={readout['on'].get('pairedRatio')}")
        print(f"divergence: meanTopOverlap={divergence['meanTopOverlap']:.4f} "
              f"minTopOverlap={divergence['minTopOverlap']:.4f} "
              f"meanKendallTau={divergence['meanKendallTau']:.4f} "
              f"highDivergence={divergence['highDivergence']}/{len(captured)}")
        for sample in divergence["samples"]:
            print(
                f"  divergent query={sample['query']!r} overlap={sample['overlap']:.4f} "
                f"expectedRank legacy={sample['expectedRankLegacy']} "
                f"on={sample['expectedRankOn']} "
                f"legacyTop={sample['legacyTop']} shadowTop={sample['shadowTop']}"
            )

        assert results["off"] == results["shadow"], "shadow 改了排序指标"
        assert readout["shadow"].get("fusion_state") in (
            "ok", "fallback_unevidenced"
        ), "shadow 无读数"
        assert readout["on"].get("source") == "recall_fusion_v2", "on 未走新融合"
        assert results["on"]["mrr"] >= results["off"]["mrr"] - 0.01, "on MRR 回退超 0.01"
        assert results["on"]["hit"] >= results["off"]["hit"], "on hit 回退"
        assert results["on"]["trapBaselineHit"] <= results["off"]["trapBaselineHit"], (
            "on 在基线已召回集合内 decoy trap 恶化"
        )
        if TOPK <= 5:
            assert results["on"]["trapFail"] <= results["off"]["trapFail"], "on decoy trap 恶化"
        elif results["on"]["trapFail"] > results["off"]["trapFail"]:
            print(
                "WARN: raw trap 增加来自基线未召回期望的查询（召回增益副作用），"
                "条件 trap 未恶化"
            )
        print("PASS: 配对 A/B 三档完成，on 未回退（是否翻默认仍由人工拍板）")
        return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
