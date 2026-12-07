# -*- coding: utf-8 -*-
"""本体向量索引（AH-4a 独立薄壳，D-AH3=B）：为 `(tenant, agent)` 作用域的主体/事实
提供增量向量索引，供语义种子召回（AH-4b）查询"这条查询在问谁"。

R7 偏离登记（计划 §5 / §10 D-AH3）：与 `KnowledgeVectorIndex` 并存两份索引类，
**不是终态**。补偿三件：

- ① 只复用既有原子件、不复制整类实现——分片 IO 走 `vector_shard_io`（同一组
  纯函数），引擎经 `vector_index.resolveEmbeddingEngine()`（同一默认引擎），
  ANN 经 `vector_ann` 原子件，指纹同"文本 sha1 前 16 位"口径；
- ② `test_ontologyVectorIndexParity` 对拍同语料的向量/排序/版本/删除语义；
- ③ 退役条件 AH-4a-R：AH-4b/AH-5 连续 2 个发布周期无索引回归且本体索引测试
  ≥30 条全绿后，启动"抽 `VectorShardStore` 核心、两索引改薄壳"的收口卡；
  未触发前不得再复制第三份索引编排。

与条目索引的三处领域差异（为何不直接复用那个类）：

- 作用域是 `(tenant, agent)` 不是 user——可见性由文件边界保证，分片名安全字符化
  （复用 `safeScopeName` 同法），缺租户 fail-closed：search 空结果、ensure 边界错误，
  不默认 `default`、不跨租户回退；
- 数据源是底座库的 `listSubjects` + `searchableFacts`（当前窗口、非叙述、非合并），
  不是条目仓库的 `visible_items`；嵌入文本是本体语义（主体名/别名/类型，事实
  statement/qualifier/谓词），不是条目标题正文；
- 单向量即可（不需要双向量的标题/正文通道）：锚点解析关心"说的是谁/说什么"，
  标题正文之分在这里不存在。
"""

from __future__ import annotations

import hashlib
import os
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from neurova.core import vector_math
from neurova.core.logger import get_logger
from neurova.knowledge.foundation.storage_fence import (
    PRODUCTION_STORAGE_DIR,
    assertNotUnderProductionStorage,
)
from neurova.knowledge.vector_ann import (
    annMinRecords,
    prepareVectors,
    resolveAnnBackend,
)
from neurova.knowledge.vector_index import _engine_id, resolveEmbeddingEngine
from neurova.knowledge.vector_shard_io import (
    loadShard,
    readRevision,
    revisionPathFor,
    saveShard,
    shardHealth,
    shardPath,
    stampRevision,
)

logger = get_logger(__name__)

DEFAULT_STORAGE_DIR = PRODUCTION_STORAGE_DIR
_SENTINEL_DEFAULT = "__default__"

#: 两个集合（AH-4b）：主体索引（"问的是谁"）与事实索引（"问的这件事"）
COLLECTION_SUBJECTS = "ontology_subjects"
COLLECTION_FACTS = "ontology_facts"
#: AH-12 第三集合：历史事实（过期/已取代），仅 D-26 非 off 时构建。
COLLECTION_HISTORICAL = "ontology_historical"
COLLECTIONS = (COLLECTION_SUBJECTS, COLLECTION_FACTS, COLLECTION_HISTORICAL)

#: 行数上限（AH-4b）：默认 20000，超限截断并标 truncated，不静默
ENV_MAX_ROWS = "NEUROVA_ONTOLOGY_VECTOR_MAX_ROWS"
DEFAULT_MAX_ROWS = 20000


def maxRows(value: Optional[int] = None) -> int:
    """行数上限解析（同 `vector_ann.annMinRecords` 同法：显式参数优先，env 次之）。"""
    if value is not None:
        return max(1, int(value))
    raw = os.environ.get(ENV_MAX_ROWS, "")
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return DEFAULT_MAX_ROWS


def subjectEmbeddingText(subject: Dict[str, Any], typeLabel: str = "") -> str:
    """主体嵌入文本单点：`canonical_label + 别名 + 类型 label`。

    计算侧与指纹侧都必须读这一份（与条目索引 §6-473 同法：指纹＝实际入库文本）。
    """
    parts = [str(subject.get("canonical_label") or "")]
    parts += [str(a) for a in (subject.get("aliases") or []) if str(a)]
    if typeLabel:
        parts.append(typeLabel)
    return "\n".join(p for p in parts if p)


def factEmbeddingText(fact: Dict[str, Any], predicateLabel: str = "") -> str:
    """事实嵌入文本单点：`statement(content) + qualifier 值 + predicate label`。

    谓词无注册 label 时由调用方退原始 term id（保留信号，不留空）。
    """
    parts = [str(fact.get("content") or "")]
    qualifier = fact.get("qualifier") or {}
    if isinstance(qualifier, dict):
        parts += [str(v) for v in qualifier.values() if str(v)]
    if predicateLabel:
        parts.append(predicateLabel)
    return "\n".join(p for p in parts if p)


def _fingerprint(text: str) -> str:
    """指纹＝实际入库文本的哈希（与条目索引同法：文本 sha1 前 16 位）。"""
    return hashlib.sha1((text or "").encode("utf-8")).hexdigest()[:16]


class OntologyVectorIndex:
    """按 `(tenant, agent)` 分文件的持久化向量索引（本体主体/事实视图镜像）。"""

    def __init__(
        self,
        storage_dir: str,
        engine: Any = _SENTINEL_DEFAULT,
        annBackend: Any = _SENTINEL_DEFAULT,
        annMinRecordCount: Optional[int] = None,
        maxRowCount: Optional[int] = None,
    ) -> None:
        assertNotUnderProductionStorage(storage_dir, "本体向量缓存")
        self.storage_dir = str(storage_dir)
        self._dir = Path(storage_dir)
        self._dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._engine = engine  # 哨兵=惰性默认；None=禁用；其他=注入实例
        self._maxRows = maxRows(maxRowCount)
        self._annBackend = annBackend
        self._annResolved = annBackend is not _SENTINEL_DEFAULT
        self._annReason = "disabled" if annBackend is None else ""
        self._annMinRecords = annMinRecords(annMinRecordCount)
        self._annIndexes: Dict[str, Any] = {}
        self._annVersions: Dict[str, int] = {}
        self._annFailures: Dict[str, int] = {}
        self._annLastError = ""
        self._recordVersions: Dict[str, int] = {}
        # 缓存键＝"{collection}:{scope}"，scope＝"{tenant}_{agent}"（原始值分键，
        # 只有文件名做字符化）——不得用单表缓存多租户记录。
        self._cache: Dict[str, Dict[str, Dict[str, Any]]] = {}
        self._loadedRevisions: Dict[str, Tuple[int, str]] = {}
        self._computed = 0
        self._lastEnsure: Dict[str, Any] = {}
        self._emptyTenantQueries = 0

    # ── 引擎 ─────────────────────────────────────────────────

    def _get_engine(self):
        if self._engine is _SENTINEL_DEFAULT:
            eng = resolveEmbeddingEngine()
            if eng is None:
                return None  # 保持哨兵，下次调用重试
            self._engine = eng
        return self._engine

    def _getAnn(self):
        if self._annResolved:
            return self._annBackend
        with self._lock:
            if not self._annResolved:
                backend, reason = resolveAnnBackend()
                self._annBackend = backend
                self._annReason = reason
                self._annResolved = True
        return self._annBackend

    # ── 持久化（缓存/失效编排；读写本体走 vector_shard_io 原子件）──

    def _cacheKey(self, collection: str, scope: str) -> str:
        return "%s:%s" % (collection, scope)

    def _shardFile(self, collection: str, scope: str) -> Path:
        return shardPath(self._dir, collection, scope)

    def _loadCollection(self, collection: str, scope: str) -> Dict[str, Dict[str, Any]]:
        path = self._shardFile(collection, scope)
        revision = readRevision(path)
        key = self._cacheKey(collection, scope)
        # 与条目索引同判据：盘上版本与我上次读到的相同才吃缓存；"读不出版本"必重读。
        if key in self._cache and revision != (-1, "") \
                and revision == self._loadedRevisions.get(key):
            return self._cache[key]
        records, _engineId = loadShard(path)
        if key in self._cache:
            # 别的进程改过这份分片：旧记录建的 ANN handle 不能再赌它没变
            self._annIndexes.pop(key, None)
            self._annVersions.pop(key, None)
            self._annFailures.pop(key, None)
        self._cache[key] = records
        self._loadedRevisions[key] = revision
        return records

    def _syncCollection(self, collection: str, scope: str,
                        texts: Dict[str, str], engine: Any, engineId: str,
                        extras: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, int]:
        """desired 集对比 → 指纹增量 → 删除剔除 → 落盘进位（编排与条目索引同构）。

        `extras`：记录附加负载（事实记录带 subject_key，AH-4b 语义事实腿要用它
        回到"问的是谁"）。只在记录（重）算时写入；负载本身不参与指纹——fact 的
        subject_key 不随文本变化，不需要触发重算。
        """
        key = self._cacheKey(collection, scope)
        records = self._loadCollection(collection, scope)
        shardFile = self._shardFile(collection, scope)
        fileEngine = loadShard(shardFile)[1] if shardFile.exists() else ""
        engineReset = bool(fileEngine and fileEngine != engineId)
        if engineReset:
            records = {}  # 模型变更 → 重建（旧向量空间不得复用）
            self._cache[key] = records
            self._recordVersions[key] = self._recordVersions.get(key, 0) + 1
            self._annIndexes.pop(key, None)
            self._annVersions.pop(key, None)
            self._annFailures.pop(key, None)

        toCompute: List[Tuple[str, str]] = []
        for kid, text in texts.items():
            fp = _fingerprint(text)
            rec = records.get(kid)
            if rec is None or rec.get("fingerprint") != fp:
                toCompute.append((kid, text))
        removed = 0
        for kid in list(records.keys()):
            if kid not in texts:
                del records[kid]
                removed += 1

        computed = 0
        if toCompute:
            vectors = self._encodeTexts(engine, [t for _kid, t in toCompute])
            if vectors is not None:
                for i, ((kid, text), vec) in enumerate(zip(toCompute, vectors)):
                    if vec is None or vector_math.isZeroVector(vec):
                        # 全零向量写进索引就永久隐身（指纹未变不重算），同条目索引口径：不落
                        continue
                    computed += 1
                    record = {
                        "vector": [float(x) for x in vec],
                        "fingerprint": _fingerprint(text),
                        "title": text.split("\n", 1)[0][:200],
                        "content": text[:2000],
                    }
                    if extras and kid in extras:
                        record.update(extras[kid])
                    records[kid] = record
                self._computed += computed

        if toCompute or removed or engineReset:
            self._recordVersions[key] = self._recordVersions.get(key, 0) + 1

        path = self._shardFile(collection, scope)
        if not saveShard(path, records, engineId):
            return {"computed": computed, "count": len(records)}
        stamped = stampRevision(path, records)
        if stamped is not None:
            self._loadedRevisions[key] = stamped
        self._cache[key] = records
        return {"computed": computed, "count": len(records)}

    @staticmethod
    def _encodeTexts(engine: Any, texts: List[str]) -> Optional[List[Any]]:
        """嵌入计算链（与条目索引同契约：encodeOrNone > encode_batch > encode）。

        返回 None＝本批计算失败（索引照旧、computed 不记），不把失败画成零向量。
        """
        try:
            if hasattr(engine, "encodeOrNone"):
                # 逐条走 encodeOrNone：算不出的条目当场缺席，绝不把零向量当向量
                return [engine.encodeOrNone(t) for t in texts]
            if hasattr(engine, "encode_batch"):
                batch = engine.encode_batch(texts)
                vectors = getattr(batch, "vectors", batch)
                if not isinstance(vectors, list):
                    return [engine.encode(t) for t in texts]
                return vectors
            return [engine.encode(t) for t in texts]
        except Exception as e:  # noqa: BLE001
            logger.warning("本体向量索引：embedding 批量计算失败: %s", e)
            return None

    # ── 数据源 → 嵌入文本 ────────────────────────────────────

    def _termLabels(self, store: Any, tenant: str) -> Dict[str, str]:
        """术语 id → label（类型 label 与谓词 label 同一张表）；失败让路回空表。"""
        try:
            from ..ontology.term_registry import OntologyTermRegistry

            registry = OntologyTermRegistry(store)
            labels: Dict[str, str] = {}
            for term in registry.terms(tenantId=str(tenant or "default")):
                termId = str(term.get("term_id") or "")
                label = str(term.get("label") or "")
                if termId and label:
                    labels[termId] = label
            return labels
        except Exception as e:  # noqa: BLE001 - 标签读取失败退原始 id，不挡索引
            logger.debug("本体向量索引：术语标签读取失败（退原始 id）: %s", e)
            return {}

    def _desiredTexts(self, store: Any, tenant: str, agent: str
                      ) -> Tuple[Dict[str, str], Dict[str, str], Dict[str, Dict[str, Any]], bool]:
        """`(主体文本集, 事实文本集, 事实附加负载, 是否截断)`——数据源与截断的唯一判定处。"""
        subjects = [
            s for s in store.listSubjects(agentId=agent, tenantId=tenant)
            # 与 subjectsMentionedIn 同判据：非 active 主体不进语义索引
            if str(s.get("status") or "") == "active"
        ]
        facts = store.searchableFacts(agentId=agent, tenantId=tenant)
        truncated = False
        if len(subjects) > self._maxRows:
            subjects = subjects[: self._maxRows]
            truncated = True
        if len(facts) > self._maxRows:
            facts = facts[: self._maxRows]
            truncated = True
        labels = self._termLabels(store, tenant)
        subjectTexts: Dict[str, str] = {}
        for s in subjects:
            key = str(s.get("subject_key") or "")
            text = subjectEmbeddingText(s, labels.get(str(s.get("type_term_id") or ""), ""))
            if key and text.strip():
                subjectTexts[key] = text
        factTexts: Dict[str, str] = {}
        factExtras: Dict[str, Dict[str, Any]] = {}
        for f in facts:
            factId = str(f.get("fact_id") or "")
            predicateId = str(f.get("predicate_term_id") or "")
            text = factEmbeddingText(f, labels.get(predicateId, predicateId))
            if factId and text.strip():
                factTexts[factId] = text
                # 语义事实腿命中后要能回到"问的是谁"（AH-4b）
                factExtras[factId] = {"subject_key": str(f.get("subject_key") or "")}
        return subjectTexts, factTexts, factExtras, truncated

    def _historicalTexts(self, store: Any, tenant: str, agent: str
                         ) -> Tuple[Dict[str, str], Dict[str, Dict[str, Any]], bool]:
        """历史事实文本集（AH-12）：独立集合，不占当前事实的 20000 行名额。"""
        facts = store.historicalFacts(agent, tenant, limit=self._maxRows + 1)
        truncated = False
        if len(facts) > self._maxRows:
            facts = facts[: self._maxRows]
            truncated = True
        labels = self._termLabels(store, tenant)
        texts: Dict[str, str] = {}
        extras: Dict[str, Dict[str, Any]] = {}
        for f in facts:
            factId = str(f.get("fact_id") or "")
            predicateId = str(f.get("predicate_term_id") or "")
            text = factEmbeddingText(f, labels.get(predicateId, predicateId))
            if factId and text.strip():
                texts[factId] = text
                extras[factId] = {"subject_key": str(f.get("subject_key") or "")}
        return texts, extras, truncated

    def _clearCollection(self, collection: str, scope: str) -> None:
        """D-26 off 时清掉历史集合分片，保证“零索引”不是文案。"""
        key = self._cacheKey(collection, scope)
        path = self._shardFile(collection, scope)
        for target in (path, revisionPathFor(path)):
            try:
                target.unlink(missing_ok=True)
            except Exception as e:  # noqa: BLE001 - 单文件删不掉不挡检索
                logger.debug("本体向量索引：清集合失败 %s: %s", target, e)
        self._cache.pop(key, None)
        self._loadedRevisions.pop(key, None)
        self._annIndexes.pop(key, None)
        self._annVersions.pop(key, None)
        self._annFailures.pop(key, None)

    # ── 同步与检索 ────────────────────────────────────────────

    def ensure_indexed(self, store: Any, tenantId: str, agentId: str) -> Dict[str, Any]:
        """把该 `(tenant, agent)` 作用域的主体/事实增量写入索引分片。

        tenantId 必填：空/缺失直接 ValueError（边界错误），不默认 default、不跨租户回退。
        Returns:
            {"computed": 本次新算向量数, "subject_count": 主体索引行数,
             "fact_count": 事实索引行数, "historical_count": 历史集合行数,
             "historical_error": 历史集合失败原因（空串＝正常）,
             "truncated": 是否触发行上限截断}
        """
        tenant = str(tenantId or "").strip()
        if not tenant:
            raise ValueError("本体向量索引需要 tenantId——缺租户不得默认 default、不得跨租户回退")
        agent = str(agentId or "")
        engine = self._get_engine()
        if engine is None:
            return {"computed": 0, "subject_count": 0, "fact_count": 0,
                    "historical_count": 0, "historical_error": "",
                    "truncated": False}
        engineId = _engine_id(engine)
        scope = "%s_%s" % (tenant, agent)
        with self._lock:
            subjectTexts, factTexts, factExtras, truncated = self._desiredTexts(
                store, tenant, agent)
            subjectStats = self._syncCollection(COLLECTION_SUBJECTS, scope,
                                                subjectTexts, engine, engineId)
            factStats = self._syncCollection(COLLECTION_FACTS, scope,
                                             factTexts, engine, engineId,
                                             extras=factExtras)
            from .temporal_rewrite import temporalRewriteMode

            historicalStats = {"computed": 0, "count": 0}
            historicalError = ""
            if temporalRewriteMode() != "off":
                try:
                    historicalTexts, historicalExtras, historicalTruncated = (
                        self._historicalTexts(store, tenant, agent))
                    truncated = truncated or historicalTruncated
                    historicalStats = self._syncCollection(
                        COLLECTION_HISTORICAL, scope, historicalTexts, engine,
                        engineId, extras=historicalExtras)
                except Exception as e:  # noqa: BLE001 - 历史集合失败不拖垮当前集合
                    historicalError = str(e)
                    logger.warning("本体向量索引：历史集合构建失败（当前集合照常）: %s", e)
            else:
                self._clearCollection(COLLECTION_HISTORICAL, scope)
            result = {
                "computed": subjectStats["computed"] + factStats["computed"]
                + historicalStats["computed"],
                "subject_count": subjectStats["count"],
                "fact_count": factStats["count"],
                "historical_count": historicalStats["count"],
                "historical_error": historicalError,
                "truncated": truncated,
            }
            self._lastEnsure = result
            return result

    def search(self, query: str, tenantId: Optional[str], agentId: Optional[str],
               limit: int = 5, collection: str = COLLECTION_SUBJECTS
               ) -> List[Dict[str, Any]]:
        """在该作用域的索引内做余弦相似度检索；缺租户 fail-closed（空结果 + 计数）。"""
        tenant = str(tenantId or "").strip()
        if not tenant:
            # 指标：缺租户查询计数（不默认 default、不跨租户回退的读数面）
            with self._lock:
                self._emptyTenantQueries += 1
            return []
        agent = str(agentId or "")
        engine = self._get_engine()
        if engine is None or not query:
            return []
        scope = "%s_%s" % (tenant, agent)
        key = self._cacheKey(collection, scope)
        with self._lock:
            records = self._loadCollection(collection, scope)
            items = [(kid, dict(rec)) for kid, rec in records.items()]
        if not items:
            return []

        try:
            qv = engine.encodeOrNone(query) if hasattr(engine, "encodeOrNone") \
                else engine.encode(query)
        except Exception as e:  # noqa: BLE001
            logger.warning("本体向量索引：query 编码失败: %s", e)
            return []
        if qv is None or vector_math.isZeroVector(qv):
            return []

        annHits = self._searchAnn(key, dict(items), qv, limit)
        if annHits is not None:
            return annHits

        scored: List[Tuple[str, float, Dict[str, Any]]] = []
        for kid, rec in items:
            score = vector_math.cosineSimilarity(qv, rec.get("vector") or [])
            if score > 0.0:
                scored.append((kid, score, rec))
        scored.sort(key=lambda x: x[1], reverse=True)
        return [
            {
                "id": kid,
                "title": rec.get("title", ""),
                "content": rec.get("content", ""),
                "score": round(float(score), 4),
                # 事实命中带主体键；主体命中即自身（AH-4b 语义事实腿的映射面）
                "subject_key": (
                    str(rec.get("subject_key") or "")
                    or (kid if collection == COLLECTION_SUBJECTS else "")
                ),
            }
            for kid, score, rec in scored[: max(1, int(limit))]
        ]

    def _searchAnn(self, key: str, records: Dict[str, Dict[str, Any]],
                   queryVector: List[float], topK: int) -> Optional[List[Dict[str, Any]]]:
        """ANN 命中列表；None＝本路不可用/失败，调用方回退全量余弦。"""
        backend = self._getAnn()
        if backend is None or len(records) < self._annMinRecords:
            return None
        version = self._recordVersions.get(key, 0)
        handle = None
        with self._lock:
            if self._annFailures.get(key) == version:
                return None
            if self._annVersions.get(key) == version:
                handle = self._annIndexes.get(key)
        if handle is None:
            vectors = prepareVectors(records)
            if vectors is None:
                return None
            try:
                handle = backend.build(vectors)
            except Exception as exc:  # noqa: BLE001 - ANN 构建失败只降级，不打断检索
                self._annFailures[key] = version
                self._annLastError = "build:%s" % exc
                logger.warning("本体向量 ANN 构建失败，回退全量余弦: %s", exc)
                return None
            with self._lock:
                self._annIndexes[key] = handle
                self._annVersions[key] = version
                self._annFailures.pop(key, None)
        try:
            rawHits = backend.search(handle, queryVector, max(1, int(topK)))
        except Exception as exc:  # noqa: BLE001 - 查询失败同上
            self._annFailures[key] = version
            self._annLastError = "search:%s" % exc
            logger.warning("本体向量 ANN 查询失败，回退全量余弦: %s", exc)
            return None
        with self._lock:
            self._annFailures.pop(key, None)
            self._annLastError = ""
        hits: List[Dict[str, Any]] = []
        for kid, score in rawHits:
            record = records.get(str(kid))
            if record is None or float(score) <= 0.0:
                continue
            hits.append({
                "id": str(kid),
                "title": record.get("title", ""),
                "content": record.get("content", ""),
                "score": round(float(score), 4),
                "subject_key": str(record.get("subject_key") or ""),
            })
        hits.sort(key=lambda item: item["score"], reverse=True)
        return hits[: max(1, int(topK))]

    # ── 作用域处置与读数 ─────────────────────────────────────

    def dropScope(self, tenantId: str, agentId: str) -> Dict[str, int]:
        """删除一个 `(tenant, agent)` 作用域的全部分片（文件可删重建，无迁移）。"""
        tenant = str(tenantId or "").strip()
        agent = str(agentId or "")
        scope = "%s_%s" % (tenant, agent)
        files = 0
        with self._lock:
            for collection in COLLECTIONS:
                key = self._cacheKey(collection, scope)
                path = self._shardFile(collection, scope)
                for target in (path, revisionPathFor(path)):
                    try:
                        target.unlink(missing_ok=True)
                    except Exception as e:  # noqa: BLE001 - 单文件删不掉不顶住整轮
                        logger.warning("本体向量分片删除失败 %s: %s", target, e)
                        continue
                    files += 1
                self._cache.pop(key, None)
                self._loadedRevisions.pop(key, None)
                self._annIndexes.pop(key, None)
                self._annVersions.pop(key, None)
                self._annFailures.pop(key, None)
        return {"files": files}

    def stats(self) -> Dict[str, Any]:
        """最近一次 ensure/search 的观测值（测试与读数面用）。"""
        with self._lock:
            out = dict(self._lastEnsure)
            out.setdefault("computed", self._computed)
            out["empty_tenant_queries"] = self._emptyTenantQueries
            return out

    def health(self) -> Dict[str, Any]:
        """只读索引健康度：分片文件数、向量总数、引擎分布、坏文件。"""
        with self._lock:
            files = sorted(self._dir.glob("ontology_*.json"))
            records = 0
            engines: Dict[str, int] = {}
            errors: List[Dict[str, str]] = []
            for path in files:
                count, engineId, error = shardHealth(path)
                if error:
                    # 坏分片要报，不顶住健康读数
                    errors.append({"file": path.name, "error": error})
                records += count
                engine = engineId or "unknown"
                engines[engine] = engines.get(engine, 0) + 1
            annBackend = self._getAnn()
            return {
                "files": len(files),
                "records": records,
                "engines": engines,
                "cached_scopes": len(self._cache),
                "computed": self._computed,
                "max_rows": self._maxRows,
                "empty_tenant_queries": self._emptyTenantQueries,
                "errors": errors,
                "ann": {
                    "enabled": annBackend is not None,
                    "backend": getattr(annBackend, "name", None) if annBackend else None,
                    "reason": self._annReason or None,
                    "min_records": self._annMinRecords,
                    "indexed_scopes": len(self._annIndexes),
                    "failed_scopes": len(self._annFailures),
                    "last_error": self._annLastError or None,
                },
            }
