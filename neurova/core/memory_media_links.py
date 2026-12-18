# -*- coding: utf-8 -*-
"""记忆 ↔ 媒体资产关系注册表（唯一事实源）。

背景（2026-12-19）：三条资产存储各自为政——`files_api` 的对话附件、`media.py`
的媒体库、`artifacts_api` 的工具产物——而「哪条记忆引用了哪个资产」没有统一落点：
`models.Attachment` 是零实例化死模型、`media_index.json` 的 `memory_id` 没有生产
写入方、`artifacts` 表没有记忆关联、旧 `memory_attachments` 迁移时也丢掉了
`memory_ids`。结果记忆侧看不到图，资产侧反查不到记忆，删除资产也无从清理引用。

本模块把关系收成 users.db 里**唯一一张表** `memory_media_links`：
- `(agent_id, memory_id, asset_kind, asset_id)` 为主键；`asset_kind` 闭集
  `file` / `media` / `artifact`；`user_id` 记链接归属，`created_at` 记时间；
- 写入面：post_chat 记忆落库时把本轮附件挂到当轮两条记忆（`file`）、
  `/media/save` 带 `memory_id`（`media`）、artifact 注册/迁移带 `memory_ids`
  （`artifact`）；
- 读取面：memory API 投影 `media` 字段；`/media/memory/{id}` 与本模块
  `listMemoryIdsForAsset` 给出反向记忆集合；媒体/文件/产物元数据回填
  `memory_ids`；
- 清理面：资产永久删除时 `unlinkAsset` 清掉关系，不留悬空行。

schema 走 `core.db_migration` 的 `memory_media_links` 版本域（users.db 多域共用
物理库，经 `apply_domain_steps` 幂等应用；不触碰单枚 `user_version`）。
"""

from __future__ import annotations

import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence

from neurova.core.db_migration import apply_domain_steps, register_migration
from neurova.core.logger import get_logger

logger = get_logger(__name__)

MEMORY_MEDIA_DB_DOMAIN = "memory_media_links"
MEMORY_MEDIA_SCHEMA_VERSION = 1
ASSET_KINDS = frozenset({"file", "media", "artifact"})

_SCHEMA_READY: set = set()
_SCHEMA_LOCK = threading.RLock()


def _migrateMemoryMediaLinks(conn) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS memory_media_links (
            memory_id TEXT NOT NULL,
            agent_id TEXT NOT NULL DEFAULT '',
            asset_kind TEXT NOT NULL,
            asset_id TEXT NOT NULL,
            user_id TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL,
            PRIMARY KEY (agent_id, memory_id, asset_kind, asset_id)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_memory_media_links_asset"
        " ON memory_media_links(asset_kind, asset_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_memory_media_links_memory"
        " ON memory_media_links(agent_id, memory_id)"
    )


register_migration(
    MEMORY_MEDIA_SCHEMA_VERSION,
    _migrateMemoryMediaLinks,
    domain=MEMORY_MEDIA_DB_DOMAIN,
)


def _defaultDbPath() -> str:
    """默认落点：数据根 users.db（与 files/artifacts 同一物理库，调用时解析）。"""
    from neurova.core.data_root import get_data_root

    return str(get_data_root() / "users.db")


def _resolveDbPath(db_path: Optional[str]) -> str:
    return str(db_path or _defaultDbPath())


def _ensureSchema(db_path: str) -> None:
    if db_path in _SCHEMA_READY:
        return
    with _SCHEMA_LOCK:
        if db_path in _SCHEMA_READY:
            return
        from neurova.core.database import get_short_connection, release_short_connection

        conn = get_short_connection(db_path)
        try:
            apply_domain_steps(conn, MEMORY_MEDIA_DB_DOMAIN)
        finally:
            release_short_connection(conn)
        _SCHEMA_READY.add(db_path)


def _cleanIds(values: Iterable[Any]) -> List[str]:
    out: List[str] = []
    for value in values or ():
        text = str(value or "").strip()
        if text and text not in out:
            out.append(text)
    return out


def _validateKind(asset_kind: str) -> str:
    kind = str(asset_kind or "").strip()
    if kind not in ASSET_KINDS:
        raise ValueError(f"非法 asset_kind: {asset_kind!r}（允许: {sorted(ASSET_KINDS)}）")
    return kind


def linkMemoryAsset(
    memory_id: str,
    asset_kind: str,
    asset_id: str,
    *,
    agent_id: str = "",
    user_id: str = "",
    db_path: Optional[str] = None,
) -> bool:
    """写一条记忆 ↔ 资产关系；幂等（已存在返回 False）。失败仅告警并返回 False。"""
    mid = str(memory_id or "").strip()
    aid = str(asset_id or "").strip()
    kind = _validateKind(asset_kind)
    if not mid or not aid:
        raise ValueError("memory_id 与 asset_id 不能为空")
    path = _resolveDbPath(db_path)
    try:
        _ensureSchema(path)
        from neurova.core.database import short_transaction

        with short_transaction(path) as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO memory_media_links"
                " (memory_id, agent_id, asset_kind, asset_id, user_id, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (mid, str(agent_id or ""), kind, aid, str(user_id or ""), time.time()),
            )
            return cur.rowcount > 0
    except Exception as e:  # noqa: BLE001 - 关系表写入是旁路，失败留告警不阻断主流程
        logger.warning(
            "记忆媒体关系写入失败 memory=%s asset=%s/%s: %s", mid, kind, aid, e
        )
        return False


def linkMemoryAssets(
    memory_id: str,
    refs: Iterable[Dict[str, Any]],
    *,
    agent_id: str = "",
    user_id: str = "",
    db_path: Optional[str] = None,
) -> int:
    """批量写关系；refs 项为 `{"kind": ..., "asset_id": ...}`（或 `assetId`）。"""
    linked = 0
    for ref in refs or ():
        if not isinstance(ref, dict):
            continue
        kind = ref.get("kind") or ref.get("asset_kind") or ""
        assetId = ref.get("asset_id") or ref.get("assetId") or ""
        if not str(assetId or "").strip():
            continue
        if linkMemoryAsset(
            memory_id,
            str(kind),
            str(assetId),
            agent_id=agent_id,
            user_id=user_id,
            db_path=db_path,
        ):
            linked += 1
    return linked


def listMemoryAssetRefs(
    memory_id: str,
    *,
    agent_id: Optional[str] = None,
    asset_kind: Optional[str] = None,
    db_path: Optional[str] = None,
) -> List[Dict[str, str]]:
    """记忆引用的资产列表（按写入时间/类型/id 稳定排序）；读失败返回空。"""
    mid = str(memory_id or "").strip()
    if not mid:
        return []
    path = _resolveDbPath(db_path)
    try:
        _ensureSchema(path)
        from neurova.core.database import short_transaction

        sql = (
            "SELECT asset_kind, asset_id FROM memory_media_links WHERE memory_id = ?"
        )
        params: List[Any] = [mid]
        if agent_id is not None:
            sql += " AND agent_id = ?"
            params.append(str(agent_id or ""))
        if asset_kind is not None:
            sql += " AND asset_kind = ?"
            params.append(_validateKind(asset_kind))
        sql += " ORDER BY created_at, asset_kind, asset_id"
        with short_transaction(path) as conn:
            rows = conn.execute(sql, params).fetchall()
        return [
            {"kind": str(row["asset_kind"]), "asset_id": str(row["asset_id"])}
            for row in rows
        ]
    except Exception as e:  # noqa: BLE001 - 读面旁路：失败返回空并留告警
        logger.warning("记忆媒体关系读取失败 memory=%s: %s", mid, e)
        return []


def listAssetsForMemory(
    memory_id: str,
    *,
    asset_kind: str = "media",
    agent_id: Optional[str] = None,
    db_path: Optional[str] = None,
) -> List[str]:
    """某条记忆关联的某类资产 id 列表。"""
    refs = listMemoryAssetRefs(
        memory_id, agent_id=agent_id, asset_kind=asset_kind, db_path=db_path
    )
    return _cleanIds(ref["asset_id"] for ref in refs)


def listMemoryIdsForAsset(
    asset_kind: str,
    asset_id: str,
    *,
    db_path: Optional[str] = None,
) -> List[str]:
    """资产反查记忆 id 列表（按写入时间/id 稳定排序）。"""
    kind = _validateKind(asset_kind)
    aid = str(asset_id or "").strip()
    if not aid:
        return []
    path = _resolveDbPath(db_path)
    try:
        _ensureSchema(path)
        from neurova.core.database import short_transaction

        with short_transaction(path) as conn:
            rows = conn.execute(
                "SELECT memory_id FROM memory_media_links"
                " WHERE asset_kind = ? AND asset_id = ?"
                " ORDER BY created_at, memory_id",
                (kind, aid),
            ).fetchall()
        return _cleanIds(row["memory_id"] for row in rows)
    except Exception as e:  # noqa: BLE001
        logger.warning("资产记忆关系反查失败 asset=%s/%s: %s", kind, aid, e)
        return []


def listMemoryIdsByAssets(
    asset_kind: str,
    asset_ids: Sequence[str],
    *,
    db_path: Optional[str] = None,
) -> Dict[str, List[str]]:
    """批量反查：`{asset_id: [memory_id, ...]}`（列表/元数据面一次查询用）。"""
    kind = _validateKind(asset_kind)
    ids = _cleanIds(asset_ids)
    if not ids:
        return {}
    path = _resolveDbPath(db_path)
    try:
        _ensureSchema(path)
        from neurova.core.database import short_transaction

        placeholders = ",".join("?" for _ in ids)
        with short_transaction(path) as conn:
            rows = conn.execute(
                "SELECT asset_id, memory_id FROM memory_media_links"
                f" WHERE asset_kind = ? AND asset_id IN ({placeholders})"
                " ORDER BY created_at, memory_id",
                [kind, *ids],
            ).fetchall()
        mapping: Dict[str, List[str]] = {}
        for row in rows:
            bucket = mapping.setdefault(str(row["asset_id"]), [])
            mid = str(row["memory_id"])
            if mid not in bucket:
                bucket.append(mid)
        return mapping
    except Exception as e:  # noqa: BLE001
        logger.warning("资产记忆关系批量反查失败 asset=%s: %s", kind, e)
        return {}


def linkTurnAttachments(
    memory_manager: Any,
    metadata: Any,
    memory_ids: Iterable[Any],
) -> int:
    """把一轮对话的附件（`metadata["attachments"]` 的 file_id）挂到该轮记忆行。

    两条落记忆路径（post_chat `_step_save_memory` 与 `MemCore.save_conversation_memory`）
    共用这一份逻辑：一处解析 `attachments` 形状、一处去重、一处读作用域。
    失败留告警并返回已成行数（关系是增强面，不阻断记忆落库）。
    """
    attachments = metadata.get("attachments") if isinstance(metadata, dict) else None
    if not isinstance(attachments, list) or not attachments:
        return 0
    fileIds: List[str] = []
    for att in attachments:
        if not isinstance(att, dict):
            continue
        fileId = str(att.get("file_id") or att.get("fileId") or "").strip()
        if fileId and fileId not in fileIds:
            fileIds.append(fileId)
    targets = list(dict.fromkeys(str(mid) for mid in (memory_ids or ()) if mid))
    if not fileIds or not targets:
        return 0
    agent_id = str(getattr(memory_manager, "_agent_id", "") or "")
    user_id = str(metadata.get("user_id") or "") if isinstance(metadata, dict) else ""
    if not user_id:
        try:
            scopeFn = getattr(memory_manager, "memoryScope", None)
            scope = scopeFn() if callable(scopeFn) else None
            if isinstance(scope, (tuple, list)) and len(scope) >= 2:
                user_id = str(scope[1] or "")
        except Exception:  # noqa: BLE001 - 关系归属回退可取可用值
            logger.debug("读取记忆作用域失败（附件关系 user_id 留空）", exc_info=True)
    try:
        linked = 0
        for memoryId in targets:
            for fileId in fileIds:
                if linkMemoryAsset(
                    memoryId,
                    "file",
                    fileId,
                    agent_id=agent_id,
                    user_id=user_id,
                ):
                    linked += 1
        return linked
    except Exception as e:  # noqa: BLE001 - 关系旁路失败不阻断记忆落库
        logger.warning("本轮附件记忆关系写入失败: %s", e)
        return 0


def unlinkMemory(
    memory_id: str,
    *,
    agent_id: Optional[str] = None,
    db_path: Optional[str] = None,
) -> int:
    """删除某条记忆的全部资产关系（记忆硬删除时调用），返回删除行数。"""
    mid = str(memory_id or "").strip()
    if not mid:
        return 0
    path = _resolveDbPath(db_path)
    try:
        _ensureSchema(path)
        from neurova.core.database import short_transaction

        sql = "DELETE FROM memory_media_links WHERE memory_id = ?"
        params: List[Any] = [mid]
        if agent_id is not None:
            sql += " AND agent_id = ?"
            params.append(str(agent_id or ""))
        with short_transaction(path) as conn:
            cur = conn.execute(sql, params)
            return int(cur.rowcount or 0)
    except Exception as e:  # noqa: BLE001
        logger.warning("记忆媒体关系清理失败 memory=%s: %s", mid, e)
        return 0


def unlinkAsset(
    asset_kind: str,
    asset_id: str,
    *,
    db_path: Optional[str] = None,
) -> int:
    """删除某资产的全部记忆关系（资产永久删除时调用），返回删除行数。"""
    kind = _validateKind(asset_kind)
    aid = str(asset_id or "").strip()
    if not aid:
        return 0
    path = _resolveDbPath(db_path)
    try:
        _ensureSchema(path)
        from neurova.core.database import short_transaction

        with short_transaction(path) as conn:
            cur = conn.execute(
                "DELETE FROM memory_media_links WHERE asset_kind = ? AND asset_id = ?",
                (kind, aid),
            )
            return int(cur.rowcount or 0)
    except Exception as e:  # noqa: BLE001
        logger.warning("资产记忆关系清理失败 asset=%s/%s: %s", kind, aid, e)
        return 0
