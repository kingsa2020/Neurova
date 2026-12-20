"""依赖图谱 - 存储实体及其依赖关系

基于 MEEM 基准测试的 NEURON 架构核心组件。
支持 SQLite 持久化、内存索引、BFS/DFS 图查询、缓存机制。

V15 实体-知识主体映射（2026-12-16）：本图实体默认是 schema/intention/归纳
节点，不自动创建 `knowledge_subjects` 主体；需要与知识主体对齐时，由写方
显式提供 `subject_key`（或调用 `bindSubjectKey`），图只做一层只读引用并
按 `entitiesBySubjectKey` 提供消费面。不同 `subject_key` 的同名实体拒绝
归一合并，避免把两个知识主体压成一个身份源（R6）。

运行时成本: $0（纯规则+图算法，无LLM调用）
"""

import json
from neurova.core.logger import get_logger
import sqlite3
import threading
import time
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

from neurova.cognitive_layers.memory_layer.entity_normalization import (
    DEFAULT_SCOPE,
    NON_FUZZY_ENTITY_TYPES,
    attachCreateAudit,
    chooseCanonical,
    entityScoringEnabled,
    evaluateNormalizationDecision,
    evidenceKeys,
    hasAliasShape,
    mergedMetadata,
    normalizeName,
    normalizeScope,
)
from neurova.core.db_migration import migrate, register_migration
from neurova.core.sql_like import likePattern

logger = get_logger(__name__)


# ────── Enums ──────


class DependencyType(Enum):
    """依赖关系类型"""
    CAUSAL = "causal"           # 因果关系: A导致B
    TEMPORAL = "temporal"       # 时序关系: A在B之前
    CONDITIONAL = "conditional" # 条件关系: 如果A则B
    HIERARCHICAL = "hierarchical"  # 层次关系: A包含B
    CONFLICT = "conflict"       # 冲突关系: A与B矛盾
    SUPPORT = "support"         # 支持关系: A支持B
    PREREQUISITE = "prerequisite"  # 前置条件: A是B的前提


# ────── Data Classes ──────


@dataclass
class EntityNode:
    """实体节点"""
    id: str
    name: str
    entity_type: str
    metadata: Dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    agent_id: str = "default"
    neuser_id: str = "default"
    user_id: str = "default"
    chat_scope: str = "direct"
    #: 可选：显式关联的 knowledge_subjects.subject_key（不自动建主体）
    subject_key: str = ""

    @property
    def scope(self) -> Tuple[str, str, str, str]:
        if (self.agent_id, self.neuser_id, self.user_id, self.chat_scope) == DEFAULT_SCOPE:
            legacy = (self.metadata or {}).get("scope")
            if isinstance(legacy, (list, tuple)) and len(legacy) in (3, 4):
                return normalizeScope((*legacy, "direct") if len(legacy) == 3 else legacy)
        return normalizeScope((self.agent_id, self.neuser_id, self.user_id, self.chat_scope))


@dataclass
class DependencyEdge:
    """依赖关系边"""
    id: str
    source_id: str
    target_id: str
    dep_type: DependencyType
    confidence: float = 1.0
    evidence: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    agent_id: str = "default"
    neuser_id: str = "default"
    user_id: str = "default"
    chat_scope: str = "direct"

    @property
    def scope(self) -> Tuple[str, str, str, str]:
        if (self.agent_id, self.neuser_id, self.user_id, self.chat_scope) == DEFAULT_SCOPE:
            legacy = (self.metadata or {}).get("scope")
            if isinstance(legacy, (list, tuple)) and len(legacy) in (3, 4):
                return normalizeScope((*legacy, "direct") if len(legacy) == 3 else legacy)
        return normalizeScope((self.agent_id, self.neuser_id, self.user_id, self.chat_scope))


# ────── Main Graph ──────


def _migrateDependencyGraphScope(conn) -> None:
    """dependency_graph v1：实体/边作用域列与复合索引。"""
    conn.execute(
        """CREATE TABLE IF NOT EXISTS entities (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            entity_type TEXT NOT NULL,
            metadata TEXT DEFAULT '{}',
            created_at REAL,
            updated_at REAL,
            agent_id TEXT NOT NULL DEFAULT 'default',
            neuser_id TEXT NOT NULL DEFAULT 'default',
            user_id TEXT NOT NULL DEFAULT 'default',
            chat_scope TEXT NOT NULL DEFAULT 'direct'
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS edges (
            id TEXT PRIMARY KEY,
            source_id TEXT NOT NULL,
            target_id TEXT NOT NULL,
            dep_type TEXT NOT NULL,
            confidence REAL DEFAULT 1.0,
            evidence TEXT DEFAULT '[]',
            metadata TEXT DEFAULT '{}',
            created_at REAL,
            agent_id TEXT NOT NULL DEFAULT 'default',
            neuser_id TEXT NOT NULL DEFAULT 'default',
            user_id TEXT NOT NULL DEFAULT 'default',
            chat_scope TEXT NOT NULL DEFAULT 'direct',
            FOREIGN KEY (source_id) REFERENCES entities(id),
            FOREIGN KEY (target_id) REFERENCES entities(id)
        )"""
    )
    for table in ("entities", "edges"):
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for column, default in (("agent_id", "default"), ("neuser_id", "default"),
                                ("user_id", "default"), ("chat_scope", "direct")):
            if column not in columns:
                conn.execute(
                    f"ALTER TABLE {table} ADD COLUMN {column} TEXT NOT NULL DEFAULT '{default}'"
                )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_entities_scope_name"
        " ON entities(agent_id, neuser_id, user_id, chat_scope, name, entity_type)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_edges_scope"
        " ON edges(agent_id, neuser_id, user_id, chat_scope, source_id, target_id)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_edges_source ON edges(source_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_edges_target ON edges(target_id)")


register_migration(1, _migrateDependencyGraphScope, domain="dependency_graph")


def _migrateDependencyGraphSubjectKey(conn) -> None:
    """dependency_graph v2：可选 subject_key 映射列与查询索引。"""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(entities)")}
    if "subject_key" not in columns:
        conn.execute(
            "ALTER TABLE entities ADD COLUMN subject_key TEXT NOT NULL DEFAULT ''"
        )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_entities_subject_key"
        " ON entities(agent_id, neuser_id, user_id, chat_scope, subject_key)"
    )


register_migration(2, _migrateDependencyGraphSubjectKey, domain="dependency_graph")


def _entityNames(entity: "EntityNode") -> set:
    names = {normalizeName(entity.name)}
    aliases = entity.metadata.get("aliases") or []
    if isinstance(aliases, str):
        aliases = [aliases]
    names.update(normalizeName(alias) for alias in aliases)
    names.discard("")
    return names


class DependencyGraph:
    """
    依赖图谱 - SQLite 持久化的有向图

    Features:
        - 实体/边的增删查改
        - 下游/上游 BFS 遍历
        - 级联路径 DFS 搜索
        - 循环依赖检测
        - TTL 缓存机制
        - 线程安全 (RLock)
        - SQLite WAL 模式
    """

    def __init__(self, db_path: Optional[str] = None):
        self._db_path = db_path
        self._lock = threading.RLock()

        # 内存索引
        self.entities: Dict[str, EntityNode] = {}
        self.edges: List[DependencyEdge] = []
        self.adjacency: Dict[str, List[DependencyEdge]] = defaultdict(list)
        self.reverse_adjacency: Dict[str, List[DependencyEdge]] = defaultdict(list)
        self._edge_index: Dict[str, DependencyEdge] = {}

        # 缓存
        self._downstream_cache: Dict[str, Tuple[List[str], float]] = {}
        self._upstream_cache: Dict[str, Tuple[List[str], float]] = {}
        self._cache_ttl: float = 300  # 5 分钟
        self._last_normalization_trace: Optional[Dict[str, Any]] = None

        # 持久化
        if db_path:
            self._init_db()
            self._load_from_db()
            logger.info("DependencyGraph 初始化完成 (db=%s, entities=%d, edges=%d)",
                        db_path, len(self.entities), len(self.edges))
        else:
            logger.info("DependencyGraph 初始化完成 (内存模式)")

    # ────── Database ──────

    def _init_db(self) -> None:
        """初始化 SQLite 数据库；schema 演进只走 dependency_graph 版本域。"""
        conn = sqlite3.connect(self._db_path)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            migrate(conn, "dependency_graph")
        finally:
            conn.close()

    def _load_from_db(self) -> None:
        """从 SQLite 加载到内存（资源修复: 全表无上限, 大库时整库物化;
        现按实体/边分别截断, 超限告警, 保证图查询可用而非最坏场景无界）"""
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        try:
            entities = conn.execute("SELECT * FROM entities LIMIT 50000").fetchall()
            edges = conn.execute("SELECT * FROM edges LIMIT 200000").fetchall()
            total_e = conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
            total_g = conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
            if total_e > len(entities) or total_g > len(edges):
                logger.warning(
                    "依赖图加载截断: entities %s/%s, edges %s/%s",
                    len(entities), total_e, len(edges), total_g,
                )
            for row in entities:
                self.entities[row["id"]] = EntityNode(
                    id=row["id"],
                    name=row["name"],
                    entity_type=row["entity_type"],
                    metadata=json.loads(row["metadata"] or "{}"),
                    created_at=row["created_at"],
                    updated_at=row["updated_at"],
                    agent_id=row["agent_id"],
                    neuser_id=row["neuser_id"],
                    user_id=row["user_id"],
                    chat_scope=row["chat_scope"],
                    subject_key=row["subject_key"] or "",
                )
            for row in conn.execute("SELECT * FROM edges LIMIT 200000"):
                edge = DependencyEdge(
                    id=row["id"],
                    source_id=row["source_id"],
                    target_id=row["target_id"],
                    dep_type=DependencyType(row["dep_type"]),
                    confidence=row["confidence"],
                    evidence=json.loads(row["evidence"] or "[]"),
                    metadata=json.loads(row["metadata"] or "{}"),
                    created_at=row["created_at"],
                    agent_id=row["agent_id"],
                    neuser_id=row["neuser_id"],
                    user_id=row["user_id"],
                    chat_scope=row["chat_scope"],
                )
                self.edges.append(edge)
                self.adjacency[edge.source_id].append(edge)
                self.reverse_adjacency[edge.target_id].append(edge)
                self._edge_index[edge.id] = edge
        finally:
            conn.close()

    def _save_entity_to_db(self, entity: EntityNode) -> None:
        """保存实体到 SQLite"""
        if not self._db_path:
            return
        conn = sqlite3.connect(self._db_path)
        try:
            conn.execute(
                "INSERT OR REPLACE INTO entities"
                " (id,name,entity_type,metadata,created_at,updated_at,agent_id,neuser_id,user_id,chat_scope,subject_key)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (entity.id, entity.name, entity.entity_type,
                 json.dumps(entity.metadata), entity.created_at, entity.updated_at,
                 *entity.scope, str(entity.subject_key or ""))
            )
            conn.commit()
        finally:
            conn.close()

    def _save_edge_to_db(self, edge: DependencyEdge) -> None:
        """保存边到 SQLite"""
        if not self._db_path:
            return
        conn = sqlite3.connect(self._db_path)
        try:
            conn.execute(
                "INSERT OR REPLACE INTO edges"
                " (id,source_id,target_id,dep_type,confidence,evidence,metadata,created_at,"
                " agent_id,neuser_id,user_id,chat_scope) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (edge.id, edge.source_id, edge.target_id, edge.dep_type.value,
                 edge.confidence, json.dumps(edge.evidence),
                 json.dumps(edge.metadata), edge.created_at, *edge.scope)
            )
            conn.commit()
        finally:
            conn.close()

    # ────── Entity Operations ──────

    def add_entity(self, entity: EntityNode) -> bool:
        """在公共写门完成作用域隔离与同桶实体归一。"""
        with self._lock:
            if not entity.id or not entity.name:
                logger.warning("实体 ID 或名称为空")
                return False
            incomingKey = str(entity.subject_key or "").strip()
            entity.subject_key = incomingKey

            existing = self.entities.get(entity.id)
            if existing is not None:
                if existing.scope != entity.scope:
                    logger.warning("拒绝跨作用域复用实体 ID: %s", entity.id)
                    return False
                if existing.entity_type != entity.entity_type:
                    logger.warning(
                        "拒绝同 ID 覆写实体类型: %s (%s -> %s)",
                        entity.id, existing.entity_type, entity.entity_type,
                    )
                    return False
                existingKey = str(existing.subject_key or "").strip()
                if incomingKey and existingKey and incomingKey != existingKey:
                    logger.warning(
                        "拒绝覆盖实体 subject_key 映射: %s (%s -> %s)",
                        entity.id, existingKey, incomingKey,
                    )
                    return False
                if incomingKey and not existingKey:
                    existing.subject_key = incomingKey
                existing.name = entity.name
                existing.entity_type = entity.entity_type
                existing.metadata.update(entity.metadata)
                existing.updated_at = time.time()
                self._save_entity_to_db(existing)
                self._invalidate_cache()
                return True

            scope = entity.scope
            candidates = self._normalizationCandidates(entity)
            conflicting = [
                candidate for candidate in candidates
                if incomingKey
                and str(candidate.subject_key or "").strip()
                and str(candidate.subject_key or "").strip() != incomingKey
            ]
            if conflicting:
                logger.warning(
                    "拒绝把不同 subject_key 的同名实体归一: %s vs %s",
                    incomingKey, conflicting[0].subject_key,
                )
                return False
            neighborMap = self._neighborMapForScope(scope)
            decision = evaluateNormalizationDecision(entity, candidates, neighborMap=neighborMap)
            self._last_normalization_trace = decision
            canonical = chooseCanonical(entity, candidates, neighborMap=neighborMap)
            if canonical is None:
                attachCreateAudit(entity, decision)
                self.entities[entity.id] = entity
                self._save_entity_to_db(entity)
                self._invalidate_cache()
                return True

            if incomingKey and not str(canonical.subject_key or "").strip():
                canonical.subject_key = incomingKey
            canonical.metadata = mergedMetadata(canonical, entity, decision=decision)
            canonical.updated_at = time.time()
            logger.info(
                "实体归一合并: %s(%s) -> %s(%s) score=%.4f signal=%s",
                entity.id, entity.name, canonical.id, canonical.name,
                decision["score"], decision["signals"]["signalType"],
            )
            self._save_entity_to_db(canonical)
            self.entities.pop(entity.id, None)
            if self._db_path:
                conn = sqlite3.connect(self._db_path)
                try:
                    conn.execute("DELETE FROM entities WHERE id=?", (entity.id,))
                    for edge in list(self.edges):
                        if edge.scope != scope:
                            continue
                        if edge.source_id == entity.id:
                            edge.source_id = canonical.id
                        if edge.target_id == entity.id:
                            edge.target_id = canonical.id
                        self._save_edge_to_db(edge)
                    conn.commit()
                finally:
                    conn.close()
            self._invalidate_cache()
            return True

    def lastNormalizationTrace(self) -> Optional[Dict[str, Any]]:
        """HS-11 读面：返回最近一次实体归一决策 trace（含信号分解与阈值）。"""
        with self._lock:
            if self._last_normalization_trace is None:
                return None
            return dict(self._last_normalization_trace)

    def _neighborMapForScope(self, scope: Tuple[str, str, str, str]) -> Dict[str, set]:
        """构建同作用域实体邻接表（仅含本作用域边，绝不跨作用域串共现）。"""
        neighbors: Dict[str, set] = defaultdict(set)
        for edge in self.edges:
            if edge.scope != scope:
                continue
            neighbors[edge.source_id].add(edge.target_id)
            neighbors[edge.target_id].add(edge.source_id)
        return neighbors

    def _normalizationCandidates(self, entity: EntityNode) -> List[EntityNode]:
        candidate_ids = set()
        if self._db_path:
            conn = sqlite3.connect(self._db_path)
            try:
                rows = conn.execute(
                    "SELECT id FROM entities WHERE agent_id=? AND neuser_id=? AND user_id=?"
                    " AND chat_scope=? AND name LIKE ? ESCAPE '\\'",
                    (*entity.scope, likePattern(entity.name)),
                )
                candidate_ids.update(row[0] for row in rows)
                person_ids = entity.metadata.get("person_id")
                if person_ids:
                    rows = conn.execute(
                        "SELECT id FROM entities WHERE agent_id=? AND neuser_id=? AND user_id=?"
                        " AND chat_scope=? AND json_extract(metadata, '$.person_id')=?",
                        (*entity.scope, str(person_ids)),
                    )
                    candidate_ids.update(row[0] for row in rows)
            finally:
                conn.close()
        incoming_name = normalizeName(entity.name)
        incoming_person_id = str(entity.metadata.get("person_id") or "")
        incoming_evidence = evidenceKeys(entity.metadata or {})
        scoped_nodes = self.entitiesInScope(entity.scope)
        use_composite = entityScoringEnabled() and entity.entity_type not in NON_FUZZY_ENTITY_TYPES
        for candidate in scoped_nodes:
            if incoming_person_id and str(candidate.metadata.get("person_id") or "") == incoming_person_id:
                candidate_ids.add(candidate.id)
                continue
            if any(
                name.startswith(incoming_name) or incoming_name.startswith(name)
                or hasAliasShape(incoming_name, name)
                for name in _entityNames(candidate)
            ):
                candidate_ids.add(candidate.id)
                continue
            # HS-11：同作用域同类型非模糊实体，开放字符 bigram / 共享证据候选召回
            if use_composite and candidate.entity_type == entity.entity_type:
                if incoming_evidence and (incoming_evidence & evidenceKeys(candidate.metadata or {})):
                    candidate_ids.add(candidate.id)
                    continue
                cand_norm = normalizeName(candidate.name)
                if len(incoming_name) >= 2 and len(cand_norm) >= 2:
                    in_bigrams = {incoming_name[i:i + 2] for i in range(len(incoming_name) - 1)}
                    ex_bigrams = {cand_norm[i:i + 2] for i in range(len(cand_norm) - 1)}
                    if in_bigrams & ex_bigrams:
                        candidate_ids.add(candidate.id)
        return [self.entities[entity_id] for entity_id in candidate_ids if entity_id in self.entities]

    def entitiesInScope(self, scope) -> List[EntityNode]:
        normalized = normalizeScope(scope)
        return [entity for entity in self.entities.values() if entity.scope == normalized]

    def edgesInScope(self, scope) -> List[DependencyEdge]:
        normalized = normalizeScope(scope)
        return [edge for edge in self.edges if edge.scope == normalized]

    def find_entities(
        self, name: str, scope, *, entity_type: Optional[str] = None,
    ) -> List[EntityNode]:
        normalizedName = normalizeName(name)
        return [
            entity for entity in self.entitiesInScope(scope)
            if (entity_type is None or entity.entity_type == entity_type)
            and (
                entity.id == name or name in (entity.metadata.get("merged_from") or [])
                or normalizedName in _entityNames(entity)
            )
        ]

    def get_entity(self, entity_id: str, scope=None) -> Optional[EntityNode]:
        """获取实体；给定作用域时只返回该桶内实体。"""
        entity = self.entities.get(entity_id)
        if entity is None or (scope is not None and entity.scope != normalizeScope(scope)):
            return None
        return entity

    def bindSubjectKey(self, entity_id: str, subject_key: str) -> bool:
        """把既有实体显式绑定到 knowledge subject_key；冲突映射拒绝覆盖。"""
        key = str(subject_key or "").strip()
        if not key:
            return False
        with self._lock:
            entity = self.entities.get(entity_id)
            if entity is None:
                return False
            existing = str(entity.subject_key or "").strip()
            if existing and existing != key:
                logger.warning(
                    "拒绝覆盖实体 subject_key 映射: %s (%s -> %s)",
                    entity_id, existing, key,
                )
                return False
            if existing != key:
                entity.subject_key = key
                entity.updated_at = time.time()
                self._save_entity_to_db(entity)
                self._invalidate_cache()
            return True

    def entitiesBySubjectKey(self, subject_key: str, scope=None) -> List[EntityNode]:
        """按显式 subject_key 查实体；`scope` 缺省跨作用域，仅作只读查询。"""
        key = str(subject_key or "").strip()
        if not key:
            return []
        normalized = normalizeScope(scope) if scope is not None else None
        return [
            entity for entity in self.entities.values()
            if str(entity.subject_key or "").strip() == key
            and (normalized is None or entity.scope == normalized)
        ]

    def remove_entity(self, entity_id: str, scope=None) -> bool:
        """移除实体及其所有关联边"""
        with self._lock:
            entity = self.get_entity(entity_id, scope)
            if entity is None:
                return False

            del self.entities[entity_id]
            for edge in list(self.adjacency.get(entity_id, [])) + list(self.reverse_adjacency.get(entity_id, [])):
                self._remove_edge_internal(edge)
            self.adjacency.pop(entity_id, None)
            self.reverse_adjacency.pop(entity_id, None)
            if self._db_path:
                conn = sqlite3.connect(self._db_path)
                try:
                    conn.execute("DELETE FROM entities WHERE id=?", (entity_id,))
                    conn.commit()
                finally:
                    conn.close()
            self._invalidate_cache()
            return True

    # ────── Edge Operations ──────

    def add_dependency(self, edge: DependencyEdge) -> bool:
        """只接受同作用域且端点已存在的边，并把别名端点重挂到规范实体。"""
        with self._lock:
            if not edge.source_id or not edge.target_id:
                logger.warning("边的 source_id 或 target_id 为空")
                return False
            source = self.get_entity(edge.source_id)
            if source is None:
                matches = self.find_entities(edge.source_id, edge.scope)
                source = matches[0] if len(matches) == 1 else None
            if source is not None and edge.scope == DEFAULT_SCOPE:
                edge.agent_id, edge.neuser_id, edge.user_id, edge.chat_scope = source.scope
            target = self.get_entity(edge.target_id, edge.scope)
            if target is None:
                matches = self.find_entities(edge.target_id, edge.scope)
                target = matches[0] if len(matches) == 1 else None
            if source is None or target is None or source.scope != edge.scope or target.scope != edge.scope:
                logger.warning("拒绝缺失端点或跨作用域依赖边: %s", edge.id)
                return False
            edge.source_id = source.id
            edge.target_id = target.id
            if edge.id in self._edge_index:
                return False

            self.edges.append(edge)
            self.adjacency[edge.source_id].append(edge)
            self.reverse_adjacency[edge.target_id].append(edge)
            self._edge_index[edge.id] = edge

            self._save_edge_to_db(edge)
            self._invalidate_cache()
            return True

    def _remove_edge_internal(self, edge: DependencyEdge) -> None:
        """内部移除边（不加锁）"""
        if edge.id in self._edge_index:
            del self._edge_index[edge.id]

        if edge.source_id in self.adjacency:
            self.adjacency[edge.source_id] = [
                e for e in self.adjacency[edge.source_id] if e.id != edge.id
            ]

        if edge.target_id in self.reverse_adjacency:
            self.reverse_adjacency[edge.target_id] = [
                e for e in self.reverse_adjacency[edge.target_id] if e.id != edge.id
            ]

        self.edges = [e for e in self.edges if e.id != edge.id]
        if self._db_path:
            conn = sqlite3.connect(self._db_path)
            try:
                conn.execute("DELETE FROM edges WHERE id=?", (edge.id,))
                conn.commit()
            finally:
                conn.close()

    def remove_dependency(self, edge_id: str) -> bool:
        """移除依赖关系边"""
        with self._lock:
            edge = self._edge_index.get(edge_id)
            if not edge:
                return False
            self._remove_edge_internal(edge)
            self._invalidate_cache()
            return True

    # ────── Query Operations ──────

    def get_downstream(self, entity_id: str, max_depth: int = 5, scope=None) -> List[str]:
        """BFS 获取当前作用域的下游实体（受影响的实体）。"""
        normalizedScope = normalizeScope(scope) if scope is not None else None
        cache_key = f"down:{entity_id}:{max_depth}:{normalizedScope}"
        cached = self._downstream_cache.get(cache_key)
        if cached:
            val, ts = cached
            if time.time() - ts < self._cache_ttl:
                return val

        if self.get_entity(entity_id, scope) is None:
            return []

        visited = {entity_id}
        result: List[str] = []
        queue: deque = deque([(entity_id, 0)])

        while queue:
            current_id, depth = queue.popleft()
            if depth >= max_depth:
                continue

            for edge in self.adjacency.get(current_id, []):
                if normalizedScope is not None and edge.scope != normalizedScope:
                    continue
                if self.get_entity(edge.target_id, scope) is None:
                    continue
                if edge.target_id not in visited:
                    visited.add(edge.target_id)
                    result.append(edge.target_id)
                    queue.append((edge.target_id, depth + 1))

        self._downstream_cache[cache_key] = (result, time.time())
        return result

    def get_upstream(self, entity_id: str, max_depth: int = 5, scope=None) -> List[str]:
        """BFS 获取当前作用域的上游实体（影响源实体）。"""
        normalizedScope = normalizeScope(scope) if scope is not None else None
        cache_key = f"up:{entity_id}:{max_depth}:{normalizedScope}"
        cached = self._upstream_cache.get(cache_key)
        if cached:
            val, ts = cached
            if time.time() - ts < self._cache_ttl:
                return val

        if self.get_entity(entity_id, scope) is None:
            return []

        visited = {entity_id}
        result: List[str] = []
        queue: deque = deque([(entity_id, 0)])

        while queue:
            current_id, depth = queue.popleft()
            if depth >= max_depth:
                continue

            for edge in self.reverse_adjacency.get(current_id, []):
                if normalizedScope is not None and edge.scope != normalizedScope:
                    continue
                if self.get_entity(edge.source_id, scope) is None:
                    continue
                if edge.source_id not in visited:
                    visited.add(edge.source_id)
                    result.append(edge.source_id)
                    queue.append((edge.source_id, depth + 1))

        self._upstream_cache[cache_key] = (result, time.time())
        return result

    def find_cascade_paths(
        self, source_id: str, target_id: str, max_paths: int = 5, scope=None
    ) -> List[List[str]]:
        """DFS 查找当前作用域的级联路径。"""
        if self.get_entity(source_id, scope) is None or self.get_entity(target_id, scope) is None:
            return []
        normalizedScope = normalizeScope(scope) if scope is not None else None

        paths: List[List[str]] = []
        visited: set = set()

        def dfs(current_id: str, path: List[str]) -> None:
            if len(paths) >= max_paths:
                return
            if current_id == target_id:
                paths.append(path.copy())
                return
            if current_id in visited:
                return
            visited.add(current_id)
            for edge in self.adjacency.get(current_id, []):
                if normalizedScope is not None and edge.scope != normalizedScope:
                    continue
                if self.get_entity(edge.target_id, scope) is None:
                    continue
                path.append(edge.target_id)
                dfs(edge.target_id, path)
                path.pop()
            visited.remove(current_id)

        dfs(source_id, [source_id])
        return paths

    def detect_circular_dependencies(self, scope=None) -> List[List[str]]:
        """检测当前作用域的循环依赖。"""
        normalized_scope = normalizeScope(scope) if scope is not None else None
        visited: set = set()
        recursion_stack: set = set()
        cycles: List[List[str]] = []

        def dfs(node: str, path: List[str]) -> None:
            visited.add(node)
            recursion_stack.add(node)
            path.append(node)
            for edge in self.adjacency.get(node, []):
                if normalized_scope is not None and edge.scope != normalized_scope:
                    continue
                if edge.target_id not in visited:
                    dfs(edge.target_id, path)
                elif edge.target_id in recursion_stack:
                    cycle_start = path.index(edge.target_id)
                    cycles.append(path[cycle_start:] + [edge.target_id])
            path.pop()
            recursion_stack.remove(node)

        nodes = self.entities.keys() if normalized_scope is None else (
            entity.id for entity in self.entitiesInScope(normalized_scope)
        )
        for node in list(nodes):
            if node not in visited:
                dfs(node, [])

        return cycles

    def get_edges_between(self, source_id: str, target_id: str, scope=None) -> List[DependencyEdge]:
        """获取当前作用域内两个实体之间的所有边。"""
        return [
            edge for edge in self.adjacency.get(source_id, [])
            if edge.target_id == target_id
            and (scope is None or edge.scope == normalizeScope(scope))
        ]

    def get_entity_degree(self, entity_id: str, scope=None) -> Tuple[int, int]:
        """获取当前作用域内实体的入度和出度。"""
        out_degree = sum(
            1 for edge in self.adjacency.get(entity_id, [])
            if scope is None or edge.scope == normalizeScope(scope)
        )
        in_degree = sum(
            1 for edge in self.reverse_adjacency.get(entity_id, [])
            if scope is None or edge.scope == normalizeScope(scope)
        )
        return in_degree, out_degree

    # ────── Cache ──────

    def _invalidate_cache(self) -> None:
        """清除所有缓存"""
        self._downstream_cache.clear()
        self._upstream_cache.clear()

    def clear_cache(self) -> int:
        """清除缓存并返回清除条目数"""
        count = len(self._downstream_cache) + len(self._upstream_cache)
        self._invalidate_cache()
        return count

    # ────── Stats ──────

    def get_stats(self, scope=None) -> Dict[str, Any]:
        """获取当前作用域的图谱统计信息。"""
        entities = self.entities.values() if scope is None else self.entitiesInScope(scope)
        edges = self.edges if scope is None else self.edgesInScope(scope)
        entity_list = list(entities)
        return {
            "entity_count": len(entity_list),
            "edge_count": len(edges),
            "cache_size": len(self._downstream_cache) + len(self._upstream_cache),
            "entity_types": self._count_entity_types(entity_list),
            "edge_types": self._count_edge_types(edges),
        }

    def _count_entity_types(self, entities=None) -> Dict[str, int]:
        counts: Dict[str, int] = defaultdict(int)
        for entity in (self.entities.values() if entities is None else entities):
            counts[entity.entity_type] += 1
        return dict(counts)

    def _count_edge_types(self, edges=None) -> Dict[str, int]:
        counts: Dict[str, int] = defaultdict(int)
        for edge in (self.edges if edges is None else edges):
            counts[edge.dep_type.value] += 1
        return dict(counts)


# ────── Factory ──────

_graph_instance: Optional[DependencyGraph] = None
_graph_lock = threading.Lock()


def get_dependency_graph(db_path: Optional[str] = None) -> DependencyGraph:
    """获取 DependencyGraph 单例"""
    global _graph_instance
    if _graph_instance is None:
        with _graph_lock:
            if _graph_instance is None:
                _graph_instance = DependencyGraph(db_path=db_path)
    return _graph_instance


def reset_dependency_graph() -> None:
    """重置 DependencyGraph 单例"""
    global _graph_instance
    with _graph_lock:
        _graph_instance = None
