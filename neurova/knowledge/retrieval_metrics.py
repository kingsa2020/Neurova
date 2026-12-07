"""知识检索进程内指标（在线快照，不持久化）。

只记录检索链实际产生的读数：请求数、命中数、空结果、异常、延迟、各路命中数，
以及回答完成态里可识别的 model_refusal（finish_reason=content_filter）。
token 成本按命中事实均分归因（knowledge_token_usage，非逐条真实成本）；
人工接管与一般拒答仍需要上游结构化事件，未接前在 uninstrumented 点名。
"""
from __future__ import annotations

import threading
from typing import Any, Dict, Optional


class RetrievalMetrics:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self._requests = 0
            self._hits = 0
            self._empty = 0
            self._errors = 0
            self._latency_ms_sum = 0.0
            self._latency_ms_max = 0.0
            self._routes: Dict[str, int] = {}
            self._outcomes: Dict[str, int] = {"model_refusal": 0}
            self._queryNorm = {"retrievals": 0, "with_matches": 0, "matched_subjects_total": 0}
            self._graphShadow = {
                "retrievals_with_candidates": 0,
                "candidates_total": 0,
                "top5_reach": 0,
                "top1_reach": 0,
            }
            # 种子锚点观测（对比批 C1 后续观测项，2026-11-05）：观测跟闸走
            # （NEUROVA_KB_FACT_SURFACE 关闸零记录）。转正判定读这些数：
            # 延迟 avg/max 达压测基线且 anchors/walk_hits 非零 → 闸默认开；
            # 超限 → 池上限或保持关闸。
            self._seedAnchors = {
                "triggers": 0,
                "latency_ms_sum": 0.0,
                "latency_ms_max": 0.0,
                "pool_size_total": 0,
                "pool_size_max": 0,
                "anchors_total": 0,
                "walk_hits_total": 0,
            }
            # 本体语义种子召回（AH-4b，D-22 默认 shadow）：影子态也记，off 零记录
            # （观测跟闸走）。转正判定读这些数：would_anchors 有命中且延迟达标 →
            # 讨论默认态翻转；index_rows/truncated 看索引规模与截断。
            self._seedRecall = {
                "triggers": 0,
                "exact_hits": 0,
                "semantic_candidates": 0,
                "would_anchors": 0,
                "used_anchors": 0,
                "latency_ms_max": 0.0,
                "index_rows": 0,
                "truncated": 0,
                "degraded": 0,
            }
            # 共享实体扩展（AH-5，D-23 默认 shadow）：影子态也记，off 零记录。
            self._sharedExpansion = {
                "triggers": 0,
                "reverse_facts": 0,
                "sibling_facts": 0,
                "candidates": 0,
                "used_entries": 0,
                "latency_ms_max": 0.0,
            }
            # 时序改写查询面（AH-12，D-26 默认 off）：观测跟闸走。
            self._temporalRewrite = {
                "triggers": 0,
                "rewritten": 0,
                "historical_hits": 0,
                "current_used": 0,
                "vector_paths": 0,
                "latency_ms_max": 0.0,
            }

    def recordQueryNormalization(self, *, matchedSubjects: int) -> None:
        """查询侧别名归一读数（specs/2026-10-30 W1）：只在 shadow/on 生效时被调。"""
        with self._lock:
            self._queryNorm["retrievals"] += 1
            if int(matchedSubjects) > 0:
                self._queryNorm["with_matches"] += 1
                self._queryNorm["matched_subjects_total"] += int(matchedSubjects)

    def record(
        self,
        *,
        hits: int,
        elapsedMs: float,
        routeCounts: Optional[Dict[str, int]] = None,
        error: bool = False,
        graphShadow: Optional[Dict[str, Any]] = None,
    ) -> None:
        with self._lock:
            self._requests += 1
            self._hits += max(0, int(hits))
            if hits <= 0:
                self._empty += 1
            if error:
                self._errors += 1
            elapsed = max(0.0, float(elapsedMs))
            self._latency_ms_sum += elapsed
            self._latency_ms_max = max(self._latency_ms_max, elapsed)
            for route, count in (routeCounts or {}).items():
                if int(count) > 0:
                    self._routes[route] = self._routes.get(route, 0) + int(count)
            if graphShadow:
                self._graphShadow["retrievals_with_candidates"] += 1
                self._graphShadow["candidates_total"] += max(0, int(
                    graphShadow.get("candidates", 0) or 0
                ))
                rank = graphShadow.get("top_candidate_final_rank")
                if rank is not None:
                    if int(rank) <= 5:
                        self._graphShadow["top5_reach"] += 1
                    if int(rank) == 1:
                        self._graphShadow["top1_reach"] += 1

    def recordSeedScan(self, *, latencyMs: float, poolSize: int, anchors: int) -> None:
        """种子锚点扫描读数（对比批 C1 观测项）：只在种子闸实际执行扫描时被调。"""
        with self._lock:
            self._seedAnchors["triggers"] += 1
            elapsed = max(0.0, float(latencyMs))
            self._seedAnchors["latency_ms_sum"] += elapsed
            self._seedAnchors["latency_ms_max"] = max(
                self._seedAnchors["latency_ms_max"], elapsed)
            pool = max(0, int(poolSize))
            self._seedAnchors["pool_size_total"] += pool
            self._seedAnchors["pool_size_max"] = max(
                self._seedAnchors["pool_size_max"], pool)
            self._seedAnchors["anchors_total"] += max(0, int(anchors))

    def recordSeedWalkHits(self, *, walkHits: int) -> None:
        """种子驱动的走查命中读数（收益面）：零锚点兜底路径实际返回的行数。"""
        with self._lock:
            self._seedAnchors["walk_hits_total"] += max(0, int(walkHits))

    def recordSeedRecall(self, *, exactHits: int, semanticCandidates: int,
                         wouldAnchors: int, usedAnchors: int, latencyMs: float,
                         indexRows: int, truncated: bool, degraded: bool = False) -> None:
        """语义种子召回读数（AH-4b）：只在 shadow/on 生效时由解析器调用。"""
        with self._lock:
            self._seedRecall["triggers"] += 1
            self._seedRecall["exact_hits"] += max(0, int(exactHits))
            self._seedRecall["semantic_candidates"] += max(0, int(semanticCandidates))
            self._seedRecall["would_anchors"] += max(0, int(wouldAnchors))
            self._seedRecall["used_anchors"] += max(0, int(usedAnchors))
            elapsed = max(0.0, float(latencyMs))
            self._seedRecall["latency_ms_max"] = max(
                self._seedRecall["latency_ms_max"], elapsed)
            self._seedRecall["index_rows"] = max(0, int(indexRows))
            if truncated:
                self._seedRecall["truncated"] += 1
            if degraded:
                self._seedRecall["degraded"] += 1

    def recordSharedExpansion(self, *, reverseFacts: int, siblingFacts: int,
                              candidates: int, usedEntries: int,
                              latencyMs: float) -> None:
        """共享实体扩展读数（AH-5）：只在 shadow/on 生效时由图谱路由调用。"""
        with self._lock:
            self._sharedExpansion["triggers"] += 1
            self._sharedExpansion["reverse_facts"] += max(0, int(reverseFacts))
            self._sharedExpansion["sibling_facts"] += max(0, int(siblingFacts))
            self._sharedExpansion["candidates"] += max(0, int(candidates))
            self._sharedExpansion["used_entries"] += max(0, int(usedEntries))
            elapsed = max(0.0, float(latencyMs))
            self._sharedExpansion["latency_ms_max"] = max(
                self._sharedExpansion["latency_ms_max"], elapsed)

    def recordTemporalRewrite(self, *, triggered: bool, rewritten: int,
                              historicalHits: int, currentUsed: bool,
                              latencyMs: float, vectorPath: bool = False) -> None:
        """D-26 读数：只收触发/改写/历史命中/当前值使用/向量路径。"""
        if not triggered:
            return
        with self._lock:
            self._temporalRewrite["triggers"] += 1
            self._temporalRewrite["rewritten"] += max(0, int(rewritten))
            self._temporalRewrite["historical_hits"] += max(0, int(historicalHits))
            if currentUsed:
                self._temporalRewrite["current_used"] += 1
            if vectorPath:
                self._temporalRewrite["vector_paths"] += 1
            self._temporalRewrite["latency_ms_max"] = max(
                self._temporalRewrite["latency_ms_max"], max(0.0, float(latencyMs)))

    def recordOutcome(self, kind: str, count: int = 1) -> None:
        """记录回答完成态的硬信号；只收本层真能识别的 kind。"""
        with self._lock:
            if kind in self._outcomes:
                self._outcomes[kind] += max(0, int(count))

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            measured = self._requests > 0
            return {
                "measure_state": "measured" if measured else "unevidenced",
                "requests": self._requests,
                "hits": self._hits,
                "empty": self._empty,
                "errors": self._errors,
                "latency_ms": {
                    "avg": round(self._latency_ms_sum / self._requests, 3) if measured else None,
                    "max": round(self._latency_ms_max, 3) if measured else None,
                },
                "route_hits": dict(sorted(self._routes.items())),
                "outcomes": dict(self._outcomes),
                **(
                    {"query_normalization": dict(self._queryNorm)}
                    if self._queryNorm["retrievals"] > 0
                    else {}
                ),
                **(
                    {"graph_shadow": dict(self._graphShadow)}
                    if self._graphShadow["retrievals_with_candidates"] > 0
                    else {}
                ),
                **(
                    {
                        "seed_anchors": {
                            "triggers": self._seedAnchors["triggers"],
                            "latency_ms": {
                                "avg": round(
                                    self._seedAnchors["latency_ms_sum"]
                                    / self._seedAnchors["triggers"], 3,
                                ) if self._seedAnchors["triggers"] > 0 else None,
                                "max": round(self._seedAnchors["latency_ms_max"], 3),
                            },
                            "pool_size": {
                                "total": self._seedAnchors["pool_size_total"],
                                "max": self._seedAnchors["pool_size_max"],
                            },
                            "anchors_total": self._seedAnchors["anchors_total"],
                            "walk_hits_total": self._seedAnchors["walk_hits_total"],
                            "note": "观测跟闸走（NEUROVA_KB_FACT_SURFACE 关闸零记录）；"
                                    "转正判定＝延迟达压测基线且 anchors/walk_hits 非零",
                        }
                    }
                    if self._seedAnchors["triggers"] > 0
                    else {}
                ),
                **(
                    {
                        "seed_recall": {
                            "triggers": self._seedRecall["triggers"],
                            "exact_hits": self._seedRecall["exact_hits"],
                            "semantic_candidates": self._seedRecall["semantic_candidates"],
                            "would_anchors": self._seedRecall["would_anchors"],
                            "used_anchors": self._seedRecall["used_anchors"],
                            "latency_ms_max": round(self._seedRecall["latency_ms_max"], 3),
                            "index_rows": self._seedRecall["index_rows"],
                            "truncated": self._seedRecall["truncated"],
                            "degraded": self._seedRecall["degraded"],
                            "note": "本体语义种子召回（D-22，默认 shadow）：观测跟闸走"
                                    "（off 零记录）；shadow 只记 would_anchors 不改锚点；"
                                    "转正判定＝would_anchors 有命中且延迟达标",
                        }
                    }
                    if self._seedRecall["triggers"] > 0
                    else {}
                ),
                **(
                    {
                        "temporal_rewrite": {
                            "triggers": self._temporalRewrite["triggers"],
                            "rewritten": self._temporalRewrite["rewritten"],
                            "historical_hits": self._temporalRewrite["historical_hits"],
                            "current_used": self._temporalRewrite["current_used"],
                            "vector_paths": self._temporalRewrite["vector_paths"],
                            "latency_ms_max": round(
                                self._temporalRewrite["latency_ms_max"], 3),
                            "note": "时序改写查询面（D-26，默认 off）：观测跟闸走"
                                    "（off 零记录）；only D-22=on + D-26=on 改锚点",
                        }
                    }
                    if self._temporalRewrite["triggers"] > 0
                    else {}
                ),
                **(
                    {
                        "shared_expansion": {
                            "triggers": self._sharedExpansion["triggers"],
                            "reverse_facts": self._sharedExpansion["reverse_facts"],
                            "sibling_facts": self._sharedExpansion["sibling_facts"],
                            "candidates": self._sharedExpansion["candidates"],
                            "used_entries": self._sharedExpansion["used_entries"],
                            "latency_ms_max": round(
                                self._sharedExpansion["latency_ms_max"], 3),
                            "note": "共享实体扩展（D-23，默认 shadow）：观测跟闸走"
                                    "（off 零记录）；shadow 只记候选不并入 graphRanks；"
                                    "转正判定＝sibling/reverse 有收益且延迟达标",
                        }
                    }
                    if self._sharedExpansion["triggers"] > 0
                    else {}
                ),
                "uninstrumented": {
                    "refusal_rate": "本进程只统计 finish_reason=content_filter；safety_refusal/tool_failure 等完成态见 /v1/quality/metrics",
                    "human_takeover_rate": "接管事件按 /v1/quality/metrics 的 channel_event/console_mark/api 分账，不在检索进程指标内",
                },
                "note": "进程内自启动以来累计；重启清零。缺的指标在 uninstrumented 里点名，不伪造 0。",
            }


_metrics = RetrievalMetrics()
_metrics_lock = threading.Lock()


def get_retrieval_metrics() -> RetrievalMetrics:
    return _metrics


def reset_retrieval_metrics() -> None:
    with _metrics_lock:
        _metrics.reset()
