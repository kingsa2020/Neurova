# -*- coding: utf-8 -*-
"""SPARQL 投影图缓存（C 维增强批 P1-1）：投影图按 (租户, agent) 复用＋增量拼接。

U2 的行集缓存（query_cache.py）免掉了「同一查询重复求值」，但事实水印一变，
未命中路径仍要 `serializeAll` 全量重投影＋rdflib 全量重解析。本模块把**投影图
本身**缓存下来：

- 水印未变（逐主体内容指纹全等）→ 直接复用已解析的 rdflib 图，零投影零解析；
- 水印变了 → 按**主体粒度内容指纹**（逐行滚动哈希）对比出增/删/改的脏主体，
  只对脏主体 `serializeAll(subjectKeys=…)` 重投影，先从缓存图摘掉脏主体的
  旧三元组、再把子图并回去——**增量拼接**。

正确性锚点（为什么按主语摘除就是完整摘除）：

- facts 段的客体一律是字面量或术语 IRI（is_a 走 `rdf:type` 独立行），不存在
  「某主体的 IRI 出现在他人三元组宾语位」的交叉引用——摘主语即摘净该主体的
  全部投影痕迹；
- `serializeAll(subjectKeys=…)` 的子图永远带全量 terms/rules/standards 段，
  rdflib 图是集合语义（重复加无副作用）：主体块与术语块 IRI 撞名时，摘除波及
  的术语块会由子图原样补回，不丢行；
- 主体指纹的过滤条件与 `serializeAll` 的 facts 段同形（tenant_sql_where ＋
  currentFactWhere ＋ triple ＋ 真值 agentId 过滤），指纹看不到的行就是投影里
  没有的行；时间跨过生效/到期边界时，主体集合与内容指纹随可见行一起变化。

术语/规则指纹变化（本体结构变更）→ 整图重建：terms/rules 段是全量导出，
增量拼不安全；结构行数小，全量重建成本可控。

容量：`NEUROVA_ONTOLOGY_GRAPH_CACHE`（缺省 4 个图；0=禁用，回退每次全量
重投影）。rdflib 由调用方（sparql_query）先行校验可用，本模块惰性 import。
"""

from __future__ import annotations

import threading
from contextlib import contextmanager, nullcontext
from typing import Any, Dict, Optional, Tuple

from neurova.core.cache import MemoryCache
from neurova.core.logger import get_logger
from neurova.core.tenant_scope import tenant_sql_where
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.query_cache import termsFingerprint

logger = get_logger(__name__)

#: 图缓存容量环境变量；0 = 禁用（查询一律全量重投影）
GRAPH_CACHE_CAPACITY_ENV = "NEUROVA_ONTOLOGY_GRAPH_CACHE"
#: 缺省容量：图对象比行集重得多，缺省只留个位数的 (租户, agent) 组合
DEFAULT_GRAPH_CACHE_CAPACITY = 4
#: 条目锁固定分片数（审计 Knowledge F-16）：按 key 哈希取模，恒有界；
#: 不同 key 落在同一片只增加一次串行机会，不生成无界 dict 项。
ENTRY_LOCK_SHARD_COUNT = 64

_MISS = object()


def resolveGraphCacheCapacity(explicit: Optional[int] = None) -> int:
    """容量口径：显式入参优先，否则读环境变量；0=禁用，负数按 0（禁用）。

    环境变量非法（非整数）时告警并回退缺省——缓存配置错误不该把查询面打挂。
    """
    import os

    if explicit is not None:
        return max(0, int(explicit))
    raw = str(os.environ.get(GRAPH_CACHE_CAPACITY_ENV) or "").strip()
    if not raw:
        return DEFAULT_GRAPH_CACHE_CAPACITY
    try:
        return max(0, int(raw))
    except ValueError:
        logger.warning("环境变量 %s=%r 不是整数，回退缺省容量 %d",
                       GRAPH_CACHE_CAPACITY_ENV, raw,
                       DEFAULT_GRAPH_CACHE_CAPACITY)
        return DEFAULT_GRAPH_CACHE_CAPACITY


def _subjectFingerprints(store: Any, tenantId: str,
                         agentId: Any, includeMetadata: bool = False) -> Dict[str, int]:
    """主体粒度内容指纹：投影可见行（与 serializeAll 的 facts 段同形过滤与排序）
    按 subject_key 做滚动哈希。

    必须是**内容**指纹而非长度/行号聚合：主体合并与版本回滚会就地改写
    object_term（等长改写连长度和都探不到），行号聚合也只探增删。这里逐行
    取 (predicate, object, fact_id) 滚动哈希——同一主体任一行内容变化，
    指纹必变；哈希只在进程内用于失效比对（缓存不跨进程存活），随机化无妨。
    includeMetadata=True 时把投影发射的元数据列一并入哈希（防元数据变了不击穿）。
    """
    clause, clauseParams = tenant_sql_where(str(tenantId or "default"))
    currentClause, currentParams = KnowledgeFactStore.currentFactWhere()
    columns = "subject_key, predicate_term_id, object_term, fact_id"
    if includeMetadata:
        columns += (", status, recorded_at, valid_from, valid_until, confidence,"
                    " evidence_state, qualifier_json, source_turn_id, assertion_count")
    sql = ("SELECT %s"
           " FROM knowledge_facts WHERE %s AND %s AND record_kind = 'triple'"
           % (columns, clause, currentClause))
    params: list = [*clauseParams, *currentParams]
    if agentId:
        sql += " AND agent_id = ?"
        params.append(str(agentId))
    sql += " ORDER BY subject_key, predicate_term_id, object_term, fact_id"
    with store._lock:
        rows = store._conn.execute(sql, params).fetchall()
    fps: Dict[str, int] = {}
    for row in rows:
        key = str(row["subject_key"])
        if includeMetadata:
            item = (
                str(row["predicate_term_id"]), str(row["object_term"]),
                str(row["fact_id"]), str(row["status"]), str(row["recorded_at"]),
                str(row["valid_from"] or ""), str(row["valid_until"] or ""),
                str(row["confidence"] if row["confidence"] is not None else ""),
                str(row["evidence_state"] or ""), str(row["qualifier_json"] or ""),
                str(row["source_turn_id"] or ""), str(row["assertion_count"]),
            )
        else:
            item = (str(row["predicate_term_id"]), str(row["object_term"]),
                    str(row["fact_id"]))
        fps[key] = ((fps.get(key, 0) * 1000003) ^ hash(item)) & 0xFFFFFFFFFFFFFFFF
    return fps


class GraphProjectionCache:
    """投影图 LRU 缓存：键 = (tenantId, agentId)，值 = 已解析 rdflib 图＋指纹。

    `reading()` 是唯一消费口：返回图的同时持有该条目的写锁，调用方在
    with 块内完成 SPARQL 求值——增量拼接与并发求值互斥，图不会边查边改。
    """

    def __init__(self, capacity: Optional[int] = None) -> None:
        self._capacity = resolveGraphCacheCapacity(capacity)
        self._lock = threading.RLock()
        self._cache: Optional[MemoryCache] = (
            MemoryCache(capacity=self._capacity, cleanup_interval=0)
            if self._capacity > 0 else None)
        self._entryLocks: Tuple[threading.RLock, ...] = tuple(
            threading.RLock() for _ in range(ENTRY_LOCK_SHARD_COUNT)
        )
        # 观测计数（stats 读面与判据用）
        self._fullRebuilds = 0
        self._incrementalSplices = 0
        self._subjectsSpliced = 0

    @property
    def capacity(self) -> int:
        return self._capacity

    @property
    def enabled(self) -> bool:
        return self._cache is not None

    def _entryLock(self, key: Tuple[str, str, bool]) -> threading.RLock:
        # Python 字符串哈希按进程随机化、同进程稳定：同 key 恒落同一分片，
        # 不同 key 至多共享分片，锁表大小不随 (tenant, agent) 组合增长。
        return self._entryLocks[hash(key) % len(self._entryLocks)]

    @contextmanager
    def reading(self, store: Any, *, tenantId: str, agentId: Any,
                includeMetadata: bool = False):
        """取出（或增量拼接出）当前投影图，并在条目锁内交给调用方求值。"""
        with self.readingSnapshot(
            store, tenantId=tenantId, agentId=agentId,
            includeMetadata=includeMetadata,
        ) as (graph, _snapshotKey):
            yield graph

    @contextmanager
    def readingSnapshot(self, store: Any, *, tenantId: str, agentId: Any,
                        includeMetadata: bool = False, keyBuilder: Any = None):
        """在条目锁内交出当前图，并在同一 store._lock 临界区内算快照键。

        审计 Knowledge F-16：行集缓存键与投影图必须描述同一库状态。启用图缓存
        时本方法先持条目锁，再持 store._lock 解析（或增量拼接）图并把
        `keyBuilder()` 放在同一临界区调用；退出 store 锁后仍持条目锁直至调用方
        求值结束，图不会被其它线程的增量拼接原地改写。图缓存禁用时同样在
        store._lock 内先建图再算键，退化为直查也保持同一快照语义。
        """
        meta = bool(includeMetadata)
        key = (str(tenantId or "default"), str(agentId) if agentId else "", meta)
        storeLock = getattr(store, "_lock", None)
        lockCtx = storeLock if storeLock is not None else nullcontext()
        if self._cache is None:
            with lockCtx:
                graph = self._buildFull(store, tenantId, agentId, meta)
                snapshotKey = keyBuilder() if keyBuilder is not None else None
            yield graph, snapshotKey
            return
        with self._entryLock(key):
            with lockCtx:
                graph = self._resolve(store, tenantId, agentId, key, meta)
                snapshotKey = keyBuilder() if keyBuilder is not None else None
            yield graph, snapshotKey

    def _resolve(self, store: Any, tenantId: str, agentId: Any,
                 key: Tuple[str, str, bool], includeMetadata: bool = False):
        import rdflib

        termsFp = termsFingerprint(store, str(tenantId or "default"))
        subjectFps = _subjectFingerprints(
            store, tenantId, agentId, includeMetadata=includeMetadata)
        with self._lock:
            entry = self._cache.get(key, _MISS)
        if entry is not _MISS and entry["termsFp"] == termsFp:
            graph = entry["graph"]
            oldFps: Dict[str, int] = entry["subjectFps"]
            dirty = sorted(k for k, fp in subjectFps.items()
                           if oldFps.get(k) != fp)
            gone = sorted(k for k in oldFps if k not in subjectFps)
            if dirty or gone:
                if includeMetadata:
                    # 元数据块的主语是事实节点而非主体 IRI，按主体摘除会留下旧
                    # fact/qualifier 三元组；元数据模式变化时全量重建保证正确。
                    graph = self._buildFull(store, tenantId, agentId, True)
                else:
                    self._splice(store, graph, tenantId, agentId, dirty, gone)
                    with self._lock:
                        self._incrementalSplices += 1
                        self._subjectsSpliced += len(dirty) + len(gone)
            with self._lock:
                self._cache.set(key, {"graph": graph, "termsFp": termsFp,
                                      "subjectFps": subjectFps})
            return graph
        graph = self._buildFull(store, tenantId, agentId, includeMetadata)
        with self._lock:
            self._cache.set(key, {"graph": graph, "termsFp": termsFp,
                                  "subjectFps": subjectFps})
        return graph

    def _buildFull(self, store: Any, tenantId: str, agentId: Any,
                   includeMetadata: bool = False):
        """全量重建：serializeAll 全库 → rdflib 解析。"""
        import rdflib

        from neurova.knowledge.ontology.turtle import serializeAll

        turtleText = serializeAll(store, tenantId=str(tenantId or "default"),
                                  agentId=agentId,
                                  includeFactMetadata=bool(includeMetadata))
        graph = rdflib.Graph()
        graph.parse(data=turtleText, format="turtle")
        with self._lock:
            self._fullRebuilds += 1
        return graph

    def _splice(self, store: Any, graph: Any, tenantId: str, agentId: Any,
                dirty: list, gone: list) -> None:
        """增量拼接：摘掉脏主体/消失主体的旧三元组，重投影脏主体并并回。"""
        import rdflib

        from neurova.knowledge.ontology.turtle import NAMESPACE, iriLocal, serializeAll

        # 先完成子图投影与解析，再动已缓存的图：serializeAll 抛错时不留半改图。
        subgraph = None
        if dirty:
            subgraphText = serializeAll(store, tenantId=str(tenantId or "default"),
                                        agentId=agentId, subjectKeys=dirty)
            subgraph = rdflib.Graph()
            subgraph.parse(data=subgraphText, format="turtle")
        for key in list(dirty) + list(gone):
            graph.remove((rdflib.URIRef(NAMESPACE + iriLocal(key)),
                          None, None))
        if subgraph is not None:
            for triple in subgraph:
                graph.add(triple)

    def stats(self) -> Dict[str, Any]:
        """缓存观测快照（P2-5 读面消费；禁用时 enabled=False、计数保持）。"""
        if self._cache is None:
            return {"enabled": False, "capacity": self._capacity, "size": 0,
                    "full_rebuilds": self._fullRebuilds,
                    "incremental_splices": self._incrementalSplices,
                    "subjects_spliced": self._subjectsSpliced}
        with self._lock:
            stats = self._cache.get_stats()
        stats["enabled"] = True
        stats["full_rebuilds"] = self._fullRebuilds
        stats["incremental_splices"] = self._incrementalSplices
        stats["subjects_spliced"] = self._subjectsSpliced
        return stats
