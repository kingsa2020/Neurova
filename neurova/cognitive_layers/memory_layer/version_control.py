"""
版本控制与演进 - 记忆版本快照、演变追踪、版本回滚
"""

from __future__ import annotations

import datetime
import json
from neurova.core.logger import get_logger
import threading
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

logger = get_logger(__name__)


class VersionType(str, Enum):
    """版本类型"""

    SNAPSHOT = "snapshot"  # 完整快照
    DELTA = "delta"  # 增量更新
    ROLLBACK = "rollback"  # 回滚点
    MERGE = "merge"  # 合并点


@dataclass
class MemoryVersion:
    """记忆版本"""

    version_id: str
    memory_id: str
    version_type: VersionType
    timestamp: datetime.datetime
    content: str
    metadata: Dict[str, Any] = field(default_factory=dict)
    parent_version_id: Optional[str] = None
    changes: Optional[Dict[str, Any]] = None
    author: str = "system"
    description: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典"""
        result = {
            "version_id": self.version_id,
            "memory_id": self.memory_id,
            "version_type": self.version_type.value,
            "timestamp": self.timestamp.isoformat(),
            "content": self.content,
            "metadata": self.metadata,
            "author": self.author,
            "description": self.description,
        }
        if self.parent_version_id:
            result["parent_version_id"] = self.parent_version_id
        if self.changes:
            result["changes"] = self.changes
        return result

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "MemoryVersion":
        """从字典创建"""
        return cls(
            version_id=data["version_id"],
            memory_id=data["memory_id"],
            version_type=VersionType(data["version_type"]),
            timestamp=datetime.datetime.fromisoformat(data["timestamp"]),
            content=data["content"],
            metadata=data.get("metadata", {}),
            parent_version_id=data.get("parent_version_id"),
            changes=data.get("changes"),
            author=data.get("author", "system"),
            description=data.get("description", ""),
        )


@dataclass
class VersionDiff:
    """版本差异"""

    version_id_1: str
    version_id_2: str
    content_diff: str
    metadata_diff: Dict[str, Any] = field(default_factory=dict)
    timestamp_diff_seconds: float = 0.0
    changes_summary: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典"""
        return {
            "version_id_1": self.version_id_1,
            "version_id_2": self.version_id_2,
            "content_diff": self.content_diff,
            "metadata_diff": self.metadata_diff,
            "timestamp_diff_seconds": self.timestamp_diff_seconds,
            "changes_summary": self.changes_summary,
        }


VersionScope = Tuple[str, str, str, str]


def metadataScope(metadata: Optional[Dict[str, Any]]) -> VersionScope:
    return tuple(
        str((metadata or {}).get(key) or "")
        for key in ("agent_id", "neuser_id", "user_id", "chat_scope")
    )


def versionScope(version: MemoryVersion) -> VersionScope:
    return metadataScope(version.metadata)


class _NoopLock:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class SqliteVersionStorage:
    """把 MemoryManager 的持久库 SQLite 连接适配成版本表需要的存储面。

    `MemoryVersionControl` 只依赖 `execute(sql[, params])` / `fetch_all(sql)`；
    生产装配（`wire_memory_guards`）把 manager 的 `_persist_conn` 包成本适配器，
    使 `memory_versions` 与记忆正文同库、同锁、可跨重启重载。写语句立即 commit
    （原内存态实现无提交概念）；SELECT 不提交。
    """

    def __init__(self, conn: Any, lock: Any = None):
        self._conn = conn
        self._lock = lock or _NoopLock()
        # 表结构 DDL 单源在 manager_storage.ensureMemoryVersionsSchema（memory 域
        # v13 迁移共用同一函数）；适配器构造时幂等兜底，防独立连接尚未经过迁移。
        try:
            if hasattr(conn, "execute"):
                from neurova.cognitive_layers.memory_layer.manager_storage import (
                    ensureMemoryVersionsSchema,
                )

                with self._lock:
                    ensureMemoryVersionsSchema(conn)
                    commit = getattr(conn, "commit", None)
                    if callable(commit):
                        commit()
        except Exception as e:  # noqa: BLE001 - 表初始化失败在控制面记告警，写入路径会再报
            logger.warning("初始化版本表失败: %s", e)

    def execute(self, sql: str, params: Any = None):
        with self._lock:
            cursor = self._conn.execute(sql, params if params is not None else ())
            if not str(sql).lstrip().upper().startswith("SELECT"):
                commit = getattr(self._conn, "commit", None)
                if callable(commit):
                    commit()
            return cursor

    def fetch_all(self, sql: str, params: Any = None) -> List[Any]:
        with self._lock:
            cursor = self._conn.execute(sql, params if params is not None else ())
            rows = cursor.fetchall()
        converted: List[Any] = []
        for row in rows:
            if hasattr(row, "keys"):
                converted.append(dict(row))
            else:
                converted.append(tuple(row))
        return converted


class MemoryVersionControl:
    """记忆版本控制

    提供记忆的版本快照、演变追踪、版本回滚功能。
    """

    def __init__(
        self,
        storage: Any = None,
        max_versions_per_memory: int = 100,
        max_total_versions: int = 10000,
    ):
        """初始化版本控制

        Args:
            storage: 存储引擎
            max_versions_per_memory: 每个记忆的最大版本数
            max_total_versions: 总最大版本数
        """
        self._storage = storage
        self._max_versions_per_memory = max_versions_per_memory
        self._max_total_versions = max_total_versions

        # 版本索引
        self._versions: Dict[str, List[MemoryVersion]] = defaultdict(list)  # memory_id -> versions
        self._version_index: Dict[str, MemoryVersion] = {}  # version_id -> version

        # 线程安全
        self._lock = threading.RLock()

        # 统计信息
        self._stats = {
            "total_versions": 0,
            "total_snapshots": 0,
            "total_rollbacks": 0,
            "total_merges": 0,
        }

        # 初始化版本表
        self._init_version_table()

        logger.info("MemoryVersionControl 初始化完成")

    def attach_storage(self, storage: Any) -> None:
        """给已有（无存储）实例补挂存储并建表/重载（单例复用时幂等）。"""
        if storage is None:
            return
        with self._lock:
            if self._storage is not None:
                return
            self._storage = storage
            self._init_version_table()

    def _init_version_table(self) -> None:
        """加载既有版本表（表结构由 memory 域 v13 迁移/适配器单源建表）。"""
        if self._storage is None:
            return

        try:
            # 创建版本表（如果不存在）
            if hasattr(self._storage, "fetch_all"):
                # 加载现有版本
                self._load_versions()

        except Exception as e:
            logger.warning("初始化版本表失败: %s", e)

    def _load_versions(self) -> None:
        """加载现有版本"""
        if self._storage is None:
            return

        try:
            if hasattr(self._storage, "fetch_all"):
                rows = self._storage.fetch_all("SELECT * FROM memory_versions ORDER BY timestamp DESC")

                for row in rows:
                    version = self._row_to_version(row)
                    if version:
                        self._versions[version.memory_id].append(version)
                        self._version_index[version.version_id] = version
                        self._stats["total_versions"] += 1

                logger.info("加载了 %s 个版本", self._stats['total_versions'])
        except Exception as e:
            logger.warning("加载版本失败: %s", e)

    def _row_to_version(self, row: Any) -> Optional[MemoryVersion]:
        """将数据库行转换为版本对象

        Args:
            row: 数据库行

        Returns:
            版本对象
        """
        try:
            if isinstance(row, dict):
                normalized = dict(row)
                # SQLite TEXT 列存 JSON 字符串：from_dict 要 dict（旧实现假设调用方
                # 已反序列化，落盘路径首次把真实 DB 行喂进来时必须在此归一）。
                metadata = normalized.get("metadata")
                if isinstance(metadata, str):
                    normalized["metadata"] = json.loads(metadata) if metadata else {}
                changes = normalized.get("changes")
                if isinstance(changes, str):
                    normalized["changes"] = json.loads(changes) if changes else None
                return MemoryVersion.from_dict(normalized)
            elif isinstance(row, (tuple, list)):
                # 假设列顺序：version_id, memory_id, version_type, timestamp, content, metadata, parent_version_id, changes, author, description
                return MemoryVersion(
                    version_id=row[0],
                    memory_id=row[1],
                    version_type=VersionType(row[2]),
                    timestamp=datetime.datetime.fromisoformat(row[3]),
                    content=row[4],
                    metadata=json.loads(row[5]) if row[5] else {},
                    parent_version_id=row[6],
                    changes=json.loads(row[7]) if row[7] else None,
                    author=row[8] or "system",
                    description=row[9] or "",
                )
            return None
        except Exception as e:
            logger.warning("转换版本行失败: %s", e)
            return None

    def _save_version(self, version: MemoryVersion) -> None:
        """保存版本到存储

        Args:
            version: 版本对象
        """
        if self._storage is None:
            return

        try:
            if hasattr(self._storage, "execute"):
                self._storage.execute(
                    """
                    INSERT OR REPLACE INTO memory_versions 
                    (version_id, memory_id, version_type, timestamp, content, metadata, parent_version_id, changes, author, description)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        version.version_id,
                        version.memory_id,
                        version.version_type.value,
                        version.timestamp.isoformat(),
                        version.content,
                        json.dumps(version.metadata),
                        version.parent_version_id,
                        json.dumps(version.changes) if version.changes else None,
                        version.author,
                        version.description,
                    ),
                )
        except Exception as e:
            logger.warning("保存版本失败: %s", e)

    def create_snapshot(
        self,
        memory_id: str,
        content: str,
        metadata: Optional[Dict[str, Any]] = None,
        author: str = "system",
        description: str = "",
    ) -> MemoryVersion:
        """创建快照

        Args:
            memory_id: 记忆ID
            content: 记忆内容
            metadata: 附加元数据
            author: 作者
            description: 描述

        Returns:
            创建的版本
        """
        with self._lock:
            # 生成版本ID。同毫秒多快照是管线常态（_step_version_snapshot 每轮
            # 最多连写 3 条），纯毫秒戳必撞号——_version_index 按后写覆盖，
            # "按 version_id 回滚"随之歧义。补随机尾保证唯一。
            version_id = f"v_{memory_id}_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"

            # 获取父版本
            parent_version_id = None
            if memory_id in self._versions and self._versions[memory_id]:
                scope = metadataScope(metadata)
                candidates = [
                    version for version in self._versions[memory_id]
                    if versionScope(version) == scope
                ]
                if candidates:
                    parent_version_id = candidates[-1].version_id

            # 创建版本
            version = MemoryVersion(
                version_id=version_id,
                memory_id=memory_id,
                version_type=VersionType.SNAPSHOT,
                timestamp=datetime.datetime.now(datetime.timezone.utc),
                content=content,
                metadata=metadata or {},
                parent_version_id=parent_version_id,
                author=author,
                description=description,
            )

            # 添加到索引
            self._versions[memory_id].append(version)
            self._version_index[version_id] = version

            # 限制版本数量
            self._cleanup_old_versions(memory_id, metadataScope(metadata))

            # 保存到存储
            self._save_version(version)

            # 更新统计
            self._stats["total_versions"] += 1
            self._stats["total_snapshots"] += 1

            logger.debug("创建快照: %s for memory %s", version_id, memory_id)
            return version

    def _cleanup_old_versions(self, memory_id: str, scope: VersionScope) -> None:
        """按完整作用域清理旧版本，禁止跨用户或跨聊天淘汰历史。"""
        def removeVersion(targetMemoryId: str, version: MemoryVersion) -> None:
            remaining = [
                item for item in self._versions.get(targetMemoryId, [])
                if item.version_id != version.version_id
            ]
            self._versions[targetMemoryId] = remaining
            self._version_index.pop(version.version_id, None)
            self._stats["total_versions"] -= 1
            if self._storage is not None:
                try:
                    self._storage.execute(
                        "DELETE FROM memory_versions WHERE version_id = ?",
                        (version.version_id,),
                    )
                except Exception as exc:  # noqa: BLE001 - 淘汰落盘失败留痕不阻断快照
                    logger.warning("淘汰旧版本落盘失败 %s: %s", version.version_id, exc)

        scopedVersions = [
            version for version in self._versions.get(memory_id, [])
            if versionScope(version) == scope
        ]
        if len(scopedVersions) > self._max_versions_per_memory:
            for version in scopedVersions[: -self._max_versions_per_memory]:
                removeVersion(memory_id, version)

        totalInScope = [
            (targetMemoryId, version)
            for targetMemoryId, versions in self._versions.items()
            for version in versions
            if versionScope(version) == scope
        ]
        if len(totalInScope) > self._max_total_versions:
            totalInScope.sort(key=lambda item: item[1].timestamp)
            for targetMemoryId, version in totalInScope[: -self._max_total_versions]:
                removeVersion(targetMemoryId, version)

    def get_version_history(
        self,
        memory_id: str,
        limit: Optional[int] = 50,
        version_type: Optional[VersionType] = None,
        scope: Optional[VersionScope] = None,
    ) -> List[MemoryVersion]:
        """获取版本历史

        Args:
            memory_id: 记忆ID
            limit: 返回数量限制；None＝返回当前保留的全部历史
            version_type: 版本类型过滤
            scope: 四元作用域；缺省元数据的版本在指定作用域时不可见

        Returns:
            版本列表
        """
        with self._lock:
            versions = list(self._versions.get(memory_id, []))

            if scope is not None:
                versions = [v for v in versions if versionScope(v) == scope]
            if version_type:
                versions = [v for v in versions if v.version_type == version_type]

            # 同一毫秒连写多条是管线常态，单靠 timestamp 无法稳定区分新旧。
            # parent_version_id 是 create_snapshot 写下的确定顺序：从链头回溯
            # 得到最新→最旧；清理/旧数据缺父链时再按时间与保留顺序兜底。
            by_id = {version.version_id: version for version in versions}
            parent_ids = {
                version.parent_version_id
                for version in versions
                if version.parent_version_id in by_id
            }
            heads = [
                (index, version)
                for index, version in enumerate(versions)
                if version.version_id not in parent_ids
            ]
            ordered: List[MemoryVersion] = []
            seen = set()
            for _, head in sorted(
                heads, key=lambda item: (item[1].timestamp, item[0]), reverse=True
            ):
                current = head
                while current is not None and current.version_id not in seen:
                    seen.add(current.version_id)
                    ordered.append(current)
                    current = by_id.get(current.parent_version_id)
            remaining = [
                (index, version)
                for index, version in enumerate(versions)
                if version.version_id not in seen
            ]
            ordered.extend(
                version
                for _, version in sorted(
                    remaining,
                    key=lambda item: (item[1].timestamp, item[0]),
                    reverse=True,
                )
            )
            return ordered if limit is None else ordered[:limit]

    def get_version(self, version_id: str) -> Optional[MemoryVersion]:
        """获取特定版本

        Args:
            version_id: 版本ID

        Returns:
            版本对象
        """
        with self._lock:
            return self._version_index.get(version_id)

    def rollback_to_version(self, version_id: str) -> Optional[MemoryVersion]:
        """回滚到特定版本

        Args:
            version_id: 版本ID

        Returns:
            回滚后的版本，如果失败返回None
        """
        with self._lock:
            # 获取目标版本
            target_version = self._version_index.get(version_id)
            if not target_version:
                logger.warning("版本不存在: %s", version_id)
                return None

            # 创建回滚版本
            rollback_version = self.create_snapshot(
                memory_id=target_version.memory_id,
                content=target_version.content,
                metadata={
                    **target_version.metadata,
                    "rollback_from": version_id,
                    "rollback_timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                },
                author="system",
                description=f"回滚到版本 {version_id}",
            )

            # 更新版本类型
            rollback_version.version_type = VersionType.ROLLBACK

            # 更新统计
            self._stats["total_rollbacks"] += 1

            logger.info("回滚到版本: %s", version_id)
            return rollback_version

    def compare_versions(self, version_id_1: str, version_id_2: str) -> Optional[VersionDiff]:
        """比较两个版本

        Args:
            version_id_1: 版本1 ID
            version_id_2: 版本2 ID

        Returns:
            版本差异
        """
        with self._lock:
            version_1 = self._version_index.get(version_id_1)
            version_2 = self._version_index.get(version_id_2)

            if not version_1 or not version_2:
                logger.warning("版本不存在")
                return None

            # 简单的内容差异比较
            content_diff = ""
            if version_1.content != version_2.content:
                content_diff = f"内容已更改 (长度: {len(version_1.content)} -> {len(version_2.content)})"

            # 元数据差异
            metadata_diff = {}
            all_keys = set(version_1.metadata.keys()) | set(version_2.metadata.keys())
            for key in all_keys:
                val1 = version_1.metadata.get(key)
                val2 = version_2.metadata.get(key)
                if val1 != val2:
                    metadata_diff[key] = {"from": val1, "to": val2}

            # 时间差异
            timestamp_diff = (version_2.timestamp - version_1.timestamp).total_seconds()

            # 变更摘要
            changes_summary = []
            if content_diff:
                changes_summary.append("内容已修改")
            if metadata_diff:
                changes_summary.append(f"元数据有 {len(metadata_diff)} 处变更")

            return VersionDiff(
                version_id_1=version_id_1,
                version_id_2=version_id_2,
                content_diff=content_diff,
                metadata_diff=metadata_diff,
                timestamp_diff_seconds=timestamp_diff,
                changes_summary=changes_summary,
            )

    def get_latest_version(self, memory_id: str) -> Optional[MemoryVersion]:
        """获取最新版本

        Args:
            memory_id: 记忆ID

        Returns:
            最新版本
        """
        with self._lock:
            versions = self._versions.get(memory_id, [])
            if not versions:
                return None

            # 按时间排序，返回最新的
            versions.sort(key=lambda v: v.timestamp, reverse=True)
            return versions[0]

    def _get_current_version(self, memory_id: str) -> Optional[str]:
        """获取当前版本ID

        Args:
            memory_id: 记忆ID

        Returns:
            版本ID
        """
        latest = self.get_latest_version(memory_id)
        return latest.version_id if latest else None

    def _safe_json_loads(self, json_str: Optional[str]) -> Dict[str, Any]:
        """安全JSON解析

        Args:
            json_str: JSON字符串

        Returns:
            解析后的字典
        """
        if not json_str:
            return {}

        try:
            return json.loads(json_str)
        except json.JSONDecodeError as e:
            logger.warning("JSON解析失败: %s", e)
            return {}

    def get_stats(self) -> Dict[str, Any]:
        """获取统计信息

        Returns:
            统计信息字典
        """
        with self._lock:
            return {
                **self._stats,
                "memories_with_versions": len(self._versions),
            }

    def clear(self) -> None:
        """清空版本历史"""
        with self._lock:
            self._versions.clear()
            self._version_index.clear()

            self._stats = {
                "total_versions": 0,
                "total_snapshots": 0,
                "total_rollbacks": 0,
                "total_merges": 0,
            }

            logger.info("版本历史已清空")


# 全局实例管理
_version_control_instances: Dict[str, MemoryVersionControl] = {}
_version_control_lock = threading.Lock()


def get_version_control(
    storage: Any = None,
    instance_id: str = "default",
) -> MemoryVersionControl:
    """获取版本控制单例

    Args:
        storage: 存储引擎
        instance_id: 实例ID

    Returns:
        版本控制实例
    """
    global _version_control_instances

    with _version_control_lock:
        instance = _version_control_instances.get(instance_id)
        if instance is None:
            instance = MemoryVersionControl(storage=storage)
            _version_control_instances[instance_id] = instance
        elif storage is not None:
            instance.attach_storage(storage)
        return instance


def get_version_control_for_manager(
    manager: Any,
    agent_id: Optional[str] = None,
) -> MemoryVersionControl:
    """按 MemoryManager 解析版本控制单例（HS-05 单源）。

    agent_core 装配与观察态版本快照共用同一口径：
    - 有持久库连接（``_persist_conn``）：``SqliteVersionStorage`` 绑管理器连接与锁，
      instance_id = ``"{agent_id}:{db_path}"``（同进程多 agent/多临时库不共用内存索引）；
    - 无连接：内存态默认实例（instance_id="default"）。
    """
    storage = None
    instanceId = "default"
    conn = getattr(manager, "_persist_conn", None) if manager is not None else None
    if conn is not None:
        storage = SqliteVersionStorage(conn, getattr(manager, "_persist_db_lock", None))
        aid = str(agent_id or getattr(manager, "_agent_id", "") or "default")
        db_path = ""
        if hasattr(manager, "persistenceDbPath"):
            try:
                db_path = str(manager.persistenceDbPath() or "")
            except Exception:  # noqa: BLE001 - 路径读数失败按空串（与旧装配口径一致）
                db_path = ""
        instanceId = f"{aid}:{db_path}"
    return get_version_control(storage=storage, instance_id=instanceId)


def reset_version_control(instance_id: Optional[str] = None) -> None:
    """重置版本控制单例

    Args:
        instance_id: 实例ID，为None时重置所有
    """
    global _version_control_instances

    with _version_control_lock:
        if instance_id is None:
            _version_control_instances.clear()
        elif instance_id in _version_control_instances:
            _version_control_instances[instance_id].clear()
            del _version_control_instances[instance_id]


def reset_all_version_control() -> None:
    """重置所有版本控制单例"""
    reset_version_control(None)
