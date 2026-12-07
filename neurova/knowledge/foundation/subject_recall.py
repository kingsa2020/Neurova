# -*- coding: utf-8 -*-
"""「这条查询在问谁」的唯一解析器（AH-4b 语义种子召回，D-22 默认 shadow）。

此前两条检索分支各自回答"问的是谁"：时效读面用 `subjectsMentionedIn`（强判据，
子串命中），多跳走查再叠一层 BM25 种子兜底（`_seedAnchors`，默认关）。换说法的
查询（不含主体名/别名）两路同时空转。本模块把锚点解析收成**一个函数**：

- **精确段永远优先且零额外成本**：`subjectsMentionedIn` 命中即返回，不建索引、
  不扫描（`test_exactAnchorStillWinsAndSkipsIndex` 钉死）；
- **精确为空才走语义兜底**：本体主体向量索引（AH-4a 薄壳）top-k 与事实 BM25
  （FactSurface，闸开时）做 RRF 合并（k=60 单点），语义阈值 0.5 单点常量，
  由 AH-1 的 case 标定后再定默认值，不在代码里散写多个阈值；
- **三态**（`NEUROVA_ONTOLOGY_SEED_RECALL`，读数单点 `seedRecallMode`）：
  off＝零索引零扫描零记录；shadow＝建索引算候选记 `would_anchors`，但
  `subjectKeys` 仍返回精确段（不改调用方行为）；on＝精确为空时用语义候选；
- **租户硬约束**：tenantId 必填，空/缺失直接 ValueError——不默认 default、
  不跨租户回退。历史调用面（`forQuery`/`walkFromQuery`）的 tenant 缺省语义是
  精确段不滤租户，那一格不走本解析器（包装层各自守这条边界）；
- **指标**：`retrieval_metrics.seed_recall` 段影子态也记，off 零记录（观测跟闸走）。

`_seedAnchors`（走查的 BM25 兜底分支）与本路径的合并/退役由 AH-1 benchmark 对比
裁定（计划 §5 AH-4b：语义 ≥ BM25 则退役前者；否则并进本 RRF）——裁定前 off/shadow
档保留旧兜底链以保证行为逐位，on 档的候选生成本身已含 BM25 腿，不另起分支。
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from neurova.core.logger import get_logger
from neurova.knowledge.foundation.ontology_vector_index import (
    COLLECTION_FACTS,
    COLLECTION_SUBJECTS,
    DEFAULT_STORAGE_DIR,
    OntologyVectorIndex,
)
from neurova.knowledge.foundation.temporal_facts import subjectsMentionedIn

logger = get_logger(__name__)

ENV_SEED_RECALL = "NEUROVA_ONTOLOGY_SEED_RECALL"
#: 语义阈值单点常量（计划 §5：由 AH-1 case 标定后再定默认值，不散写）
SEMANTIC_THRESHOLD = 0.5
#: RRF 常数单点（标准 k=60：头部命中差异被 1/(60+rank) 抹平，多腿合排才稳定）
_RRF_K = 60
_VALID_MODES = ("off", "shadow", "on")


@dataclass(frozen=True)
class SubjectRecallResult:
    """一次锚点解析的全部读数（调用方实际用的是 `subjectKeys`）。"""

    #: 调用方实际使用的锚点
    subjectKeys: Tuple[str, ...]
    #: exact | semantic | semantic+bm25 | bm25 | none
    source: str
    #: shadow 档「若开闸会用的锚点」
    wouldKeys: Tuple[str, ...] = ()
    latencyMs: float = 0.0
    truncated: bool = False
    #: 语义路降级（索引单例缺席/构建或查询失败）：锚点回精确段，读数面可见
    degraded: bool = False


def seedRecallMode() -> str:
    """D-22 现值形读数：off | shadow | on；非法值回落 shadow（票面默认态）。"""
    raw = str(os.environ.get(ENV_SEED_RECALL) or "").strip().lower()
    return raw if raw in _VALID_MODES else "shadow"


_singleton: Optional[OntologyVectorIndex] = None
_singleton_lock = threading.Lock()


def get_ontology_vector_index() -> Optional[OntologyVectorIndex]:
    """本体向量索引进程级单例（默认目录 + 惰性默认引擎；DCL + RLock）。

    返回 None＝默认单例建不起来（生产目录围栏拒绝/目录不可用）：语义路由调用方
    降级为精确段并把降级记进 `seed_recall.degraded`——不静默，也不让可选加速面
    变成检索硬依赖。测试要语义路时自行注入隔离实例（`index=` 参数或 monkeypatch）。
    """
    global _singleton
    with _singleton_lock:
        if _singleton is None:
            try:
                _singleton = OntologyVectorIndex(str(DEFAULT_STORAGE_DIR))
            except Exception as e:  # noqa: BLE001 - 围栏/目录不可用＝单例缺席（degraded 可见）
                logger.debug("subject_recall：本体向量索引单例缺席（语义路降级）: %s", e)
                return None
    return _singleton


def _rrfMerge(semanticRanked: List[str], bm25Ranked: List[str], limit: int
              ) -> Tuple[List[str], str]:
    """两腿 RRF 合并（k=60 单点）：返回 `(候选键序, 腿标签)`。

    腿标签按固定序 `semantic+bm25` 拼接，只反映**返回候选**实际用到的腿，
    不把"闸开着但没命中"算成贡献。
    """
    scores: Dict[str, float] = {}
    legs: Dict[str, set] = {}
    for rank, key in enumerate(semanticRanked):
        scores[key] = scores.get(key, 0.0) + 1.0 / (_RRF_K + rank + 1)
        legs.setdefault(key, set()).add("semantic")
    for rank, key in enumerate(bm25Ranked):
        scores[key] = scores.get(key, 0.0) + 1.0 / (_RRF_K + rank + 1)
        legs.setdefault(key, set()).add("bm25")
    ordered = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    keys = [key for key, _score in ordered[: max(1, int(limit))]]
    used: set = set()
    for key in keys:
        used |= legs.get(key) or set()
    label = "+".join(leg for leg in ("semantic", "bm25") if leg in used) or "none"
    return keys, label


def _semanticSubjectRanking(idx: Any, query: str, tenant: str, agentId: str,
                            limit: int) -> List[str]:
    """语义腿：主体集合直命中 + 事实集合命中回填主体（AH-4b：把本体事实纳入语义召回）。

    问句里的属性词（如"上海园区"）住在事实 statement 里、不在主体名里——只查主体
    集合会漏。两集合各自 top-k，逐条过语义阈值；事实命中经记录里的 `subject_key`
    回到主体，按主体直命中优先、事实回填补后的去重序。任何一集合失败只丢该腿。
    """
    ranked: List[str] = []
    seen: set = set()
    for collection in (COLLECTION_SUBJECTS, COLLECTION_FACTS):
        try:
            hits = idx.search(query, tenant, agentId, limit=max(1, int(limit)),
                              collection=collection)
        except Exception as e:  # noqa: BLE001 - 单集合失败只丢该腿，另一腿照走
            logger.debug("subject_recall：%s 语义腿失败让路: %s", collection, e)
            continue
        for hit in hits:
            if float(hit.get("score") or 0.0) < SEMANTIC_THRESHOLD:
                continue
            key = str(hit.get("subject_key") or "")
            if not key and collection == COLLECTION_SUBJECTS:
                key = str(hit.get("id") or "")
            if key and key not in seen:
                seen.add(key)
                ranked.append(key)
    return ranked


def _bm25SubjectRanking(store: Any, query: str, tenant: str, agentId: str,
                        limit: int) -> List[str]:
    """事实池 BM25 腿：返回按排名排序的主体键（闸关/失败让路回空）。"""
    try:
        from .read_surface import FactSurface

        surface = FactSurface(store)
        if not surface.enabled:
            return []  # 闸关：零扫描
        keys: List[str] = []
        for hit in surface.search(query, limit=limit, agentId=agentId, tenantId=tenant):
            key = str(hit.get("subject_key") or "")
            if key and key not in keys:
                keys.append(key)
        return keys
    except Exception as e:  # noqa: BLE001 - BM25 腿失败让路，语义腿照走
        logger.debug("subject_recall：BM25 腿失败让路: %s", e)
        return []


def resolveQuerySubjects(
    store: Any,
    query: str,
    *,
    agentId: Optional[str] = None,
    tenantId: Optional[str] = None,
    now: Any = None,
    mode: Optional[str] = None,
    limit: int = 3,
    index: Any = None,
) -> SubjectRecallResult:
    """解析"这条查询在问谁"：精确段永远先跑，精确为空才按档位走语义兜底。

    tenantId 必填：空/缺失直接 ValueError（边界错误），不默认 default、不跨租户回退。
    `now` 仅作签名对齐（时效窗口由调用方自算）；`mode=None` 跟 D-22 现值
    （`seedRecallMode()`），显式传值供测试与调用方钉死档位；`index` 注入测试用
    索引实例，None 用进程单例。
    """
    tenant = str(tenantId or "").strip()
    if not tenant:
        raise ValueError(
            "resolveQuerySubjects 需要 tenantId——缺租户不得默认 default、不得跨租户回退")
    effectiveMode = str(mode).strip().lower() if mode else seedRecallMode()
    if effectiveMode not in _VALID_MODES:
        effectiveMode = "shadow"
    started = time.monotonic()
    exact = subjectsMentionedIn(store, str(query or ""), agentId, tenant)
    keys: Tuple[str, ...] = tuple(exact)
    would: Tuple[str, ...] = ()
    source = "exact" if exact else "none"
    semanticCandidates = 0
    indexRows = 0
    truncated = False
    degraded = False
    idx = None

    if not exact and effectiveMode != "off":
        # 精确为零才建索引/扫描（精确段零额外成本）
        idx = index if index is not None else get_ontology_vector_index()
        if idx is None:
            # 默认单例缺席（围栏/目录不可用）：语义路降级为精确段，读数面可见
            degraded = True
        else:
            try:
                stats = idx.ensure_indexed(store, tenant, agentId)
                indexRows = int(stats.get("subject_count", 0) or 0) + \
                    int(stats.get("fact_count", 0) or 0)
                truncated = bool(stats.get("truncated"))
                semanticRanked = _semanticSubjectRanking(
                    idx, str(query or ""), tenant, str(agentId or ""), max(1, int(limit)))
                semanticCandidates = len(semanticRanked)
                bm25Ranked = _bm25SubjectRanking(store, str(query or ""), tenant,
                                                 str(agentId or ""), max(1, int(limit)))
                merged, source = _rrfMerge(semanticRanked, bm25Ranked, int(limit))
                would = tuple(merged)
                if effectiveMode == "on":
                    keys = would
                # shadow：keys 保持精确段（不改调用方行为），候选只进 would_anchors
            except Exception as e:  # noqa: BLE001 - 语义路降级为精确段，degraded 计数可见
                degraded = True
                source = "exact" if exact else "none"
                logger.warning("subject_recall：语义路失败降级为精确段: %s", e)

    rewriteMode = "off"
    historical = {"anchors": [], "historicalHits": 0, "latencyMs": 0.0,
                  "triggered": False}
    if not exact and effectiveMode != "off":
        from .temporal_rewrite import resolveHistoricalAnchors, temporalRewriteMode

        rewriteMode = temporalRewriteMode()
        if rewriteMode != "off":
            historical = resolveHistoricalAnchors(
                store, str(query or ""), tenantId=tenant,
                agentId=agentId, limit=max(1, int(limit)),
                vectorIndex=idx)
            if effectiveMode == "on" and rewriteMode == "on" and historical["anchors"]:
                mergedKeys = list(keys) + [
                    key for key in historical["anchors"] if key not in keys]
                keys = tuple(mergedKeys)
                source = ((source + "+historical")
                          if source not in ("none", "") else "historical")
            try:
                from neurova.knowledge.retrieval_metrics import get_retrieval_metrics

                get_retrieval_metrics().recordTemporalRewrite(
                    triggered=bool(historical["triggered"]),
                    rewritten=len(historical["anchors"])
                    if (effectiveMode == "on" and rewriteMode == "on") else 0,
                    historicalHits=len(historical["anchors"]),
                    currentUsed=bool(keys),
                    latencyMs=float(historical["latencyMs"]),
                    vectorPath=(historical.get("path") == "vector"),
                )
            except Exception as e:  # noqa: BLE001 - 观测面故障不影响解析
                logger.debug("subject_recall：时序改写指标失败让路: %s", e)

    latencyMs = (time.monotonic() - started) * 1000.0
    if effectiveMode != "off":
        # 观测跟闸走：off 档零记录
        try:
            from neurova.knowledge.retrieval_metrics import get_retrieval_metrics

            get_retrieval_metrics().recordSeedRecall(
                exactHits=len(exact),
                semanticCandidates=semanticCandidates,
                wouldAnchors=len(would),
                usedAnchors=len(keys),
                latencyMs=latencyMs,
                indexRows=indexRows,
                truncated=truncated,
                degraded=degraded,
            )
        except Exception as e:  # noqa: BLE001 - 观测面故障绝不影响解析
            logger.debug("subject_recall：指标记录失败让路: %s", e)
    return SubjectRecallResult(
        subjectKeys=keys,
        source=source,
        wouldKeys=would,
        latencyMs=round(latencyMs, 3),
        truncated=truncated,
        degraded=degraded,
    )
