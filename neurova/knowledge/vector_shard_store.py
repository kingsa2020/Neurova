# -*- coding: utf-8 -*-
"""向量分片的生命周期核心（R7 抽核）：条目索引与本体索引共用的唯一实现。

分片文件格式/版本进位/摘要仍由 `vector_shard_io` 原子件负责；本模块只收
“缓存与失效编排 + 记录版本 + ANN handle”这三件两份索引此前各写一遍的事。
索引壳只保留自己的领域逻辑（可见集合、嵌入文本、双向量通道、集合划分）。
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from neurova.core.logger import get_logger
from neurova.knowledge.vector_ann import prepareVectors, resolveAnnBackend
from neurova.knowledge.vector_shard_io import (
    loadShard,
    readRevision,
    revisionPathFor,
    saveShard,
    stampRevision,
)

logger = get_logger(__name__)


class VectorShardStore:
    """一份分片目录的缓存/版本/ANN 生命周期；键由索引壳按自己的作用域给。"""

    def __init__(
        self,
        directory: str | Path,
        *,
        lock: Optional[threading.RLock] = None,
        annBackend: Any = None,
        annResolved: bool = True,
        annReason: str = "",
        annMinRecords: int = 0,
    ) -> None:
        self._dir = Path(directory)
        self._lock = lock or threading.RLock()
        # ANN 是可选加速：已解析（含显式禁用）与惰性探测两种形态都由调用方声明。
        self._annBackend = annBackend
        self._annResolved = bool(annResolved)
        self._annReason = str(annReason or "")
        self._annMinRecords = int(annMinRecords)
        self._annIndexes: Dict[str, Any] = {}
        self._annVersions: Dict[str, int] = {}
        self._annFailures: Dict[str, int] = {}
        self._annLastError = ""
        self._recordVersions: Dict[str, int] = {}
        self._cache: Dict[str, Dict[str, Dict[str, Any]]] = {}
        self._loadedRevisions: Dict[str, Tuple[int, str]] = {}

    # ── 读面 ─────────────────────────────────────────────────

    @property
    def cache(self) -> Dict[str, Dict[str, Dict[str, Any]]]:
        return self._cache

    @property
    def recordVersions(self) -> Dict[str, int]:
        return self._recordVersions

    @property
    def loadedRevisions(self) -> Dict[str, Tuple[int, str]]:
        return self._loadedRevisions

    @property
    def annReason(self) -> str:
        return self._annReason

    @property
    def annIndexes(self) -> Dict[str, Any]:
        return self._annIndexes

    @property
    def annVersions(self) -> Dict[str, int]:
        return self._annVersions

    @property
    def annFailures(self) -> Dict[str, int]:
        return self._annFailures

    @property
    def annLastError(self) -> str:
        return self._annLastError

    def version(self, key: str) -> int:
        return int(self._recordVersions.get(key, 0))

    def bump(self, key: str) -> None:
        """记录内容变了一版：ANN 缓存按版本号自然失效，不必立即扔 handle。"""
        self._recordVersions[key] = self.version(key) + 1

    def invalidateAnn(self, key: str) -> None:
        self._annIndexes.pop(key, None)
        self._annVersions.pop(key, None)
        self._annFailures.pop(key, None)

    def load(self, key: str, shard: Path) -> Dict[str, Dict[str, Any]]:
        """按盘上 revision 决定吃缓存还是重读；重读即作废旧 ANN handle。"""
        revision = readRevision(shard)
        with self._lock:
            if key in self._cache and revision != (-1, "") \
                    and revision == self._loadedRevisions.get(key):
                return self._cache[key]
            records, _engineId = loadShard(shard)
            if key in self._cache:
                # 盘上版本变了（含别的进程改写/擦除）：旧记录建的 handle 不能再赌
                self.invalidateAnn(key)
            self._cache[key] = records
            self._loadedRevisions[key] = revision
            return records

    def engineId(self, shard: Path) -> str:
        """分片头里的引擎身份；不存在/坏文件按空串（调用方按无引擎处理）。"""
        if not shard.exists():
            return ""
        try:
            return str(loadShard(shard)[1])
        except Exception:  # noqa: BLE001 - 坏分片让上层按无引擎重建
            return ""

    # ── 写面 ─────────────────────────────────────────────────

    def stamp(self, key: str, shard: Path,
              records: Dict[str, Dict[str, Any]]) -> None:
        stamped = stampRevision(shard, records)
        if stamped is not None:
            self._loadedRevisions[key] = stamped

    def save(self, key: str, shard: Path,
             records: Dict[str, Dict[str, Any]], engineId: str) -> bool:
        if not saveShard(shard, records, engineId):
            return False
        # 版本必须在分片落稳之后进位：先写版本再写数据，读侧会读到新版本配半份分片
        self.stamp(key, shard, records)
        self._cache[key] = records
        return True

    def clear(self, key: str, shard: Path) -> None:
        """删分片与 revision，并清掉本进程的全部派生缓存。"""
        for target in (shard, revisionPathFor(shard)):
            try:
                target.unlink(missing_ok=True)
            except Exception as e:  # noqa: BLE001 - 单文件删不掉不挡检索
                logger.debug("向量分片核心：清分片失败 %s: %s", target, e)
        self._cache.pop(key, None)
        self._loadedRevisions.pop(key, None)
        self._recordVersions.pop(key, None)
        self.invalidateAnn(key)

    # ── ANN ──────────────────────────────────────────────────

    def annBackend(self) -> Any:
        if self._annResolved:
            return self._annBackend
        with self._lock:
            if not self._annResolved:
                backend, reason = resolveAnnBackend()
                self._annBackend = backend
                self._annReason = reason
                self._annResolved = True
        return self._annBackend

    def searchAnn(self, key: str, records: Dict[str, Dict[str, Any]],
                  queryVector: List[float], topK: int
                  ) -> Optional[List[Tuple[str, float]]]:
        """ANN 命中 `(id, score)`；None＝本路不可用/失败，调用方回退全量余弦。"""
        backend = self.annBackend()
        if backend is None or len(records) < self._annMinRecords:
            return None
        version = self.version(key)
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
                logger.warning("向量 ANN 构建失败，回退全量余弦: %s", exc)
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
            logger.warning("向量 ANN 查询失败，回退全量余弦: %s", exc)
            return None
        with self._lock:
            self._annFailures.pop(key, None)
            self._annLastError = ""
        hits: List[Tuple[str, float]] = []
        for kid, score in rawHits:
            kid = str(kid)
            if kid in records and float(score) > 0.0:
                hits.append((kid, float(score)))
        hits.sort(key=lambda item: item[1], reverse=True)
        return hits[: max(1, int(topK))]

    def health(self) -> Dict[str, Any]:
        backend = self.annBackend()
        return {
            "ann_backend": type(backend).__name__ if backend is not None else None,
            "ann_reason": self._annReason or None,
            "cached_scopes": len(self._cache),
            "indexed_scopes": len(self._annIndexes),
            "failed_scopes": len(self._annFailures),
            "last_error": self._annLastError or None,
        }
