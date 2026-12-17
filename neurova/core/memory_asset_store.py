# -*- coding: utf-8 -*-
"""P0-2：团队记忆资产注册表 + Agent Loadout/ACL（SQLite 单库单源）。

设计要点（对照「TencentDB Agent Memory」启发，自研实现）：
- 资产 = Chat Memory / Skill / Wiki / CodeGraph 等可复用记忆的统一登记行；
  Owner、版本、状态、可见性、ACL、使用计数均落本库，不新建第二份资产表。
- 可见性四档：`private`（仅 owner，管理员也不隐式放行）、`team`（同 tenant
  可读/可装配，同 tenant admin 可管）、`restricted`（仅显式 ACL 授权）、
  `agent`（同 tenant 且已绑定该 agent 或为该 agent 属主资产）。
- Agent Loadout：`agent_asset_bindings` 记录每个 agent 固定装配的资产、
  注入方式（direct/summary/tool/reference）与优先级；渲染有单条/总字符预算。
- 身份只认调用方从鉴权依赖传入的 actor（服务端派生）；不接收 body 里的
  owner/tenant 字段做授权依据。
- 迁移经 `core.db_migration.register_migration(domain="memory_assets")`，
  域独立、防降级、导入即登记。
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from neurova.core.db_migration import migrate as _applyDomainMigrations
from neurova.core.db_migration import register_migration
from neurova.core.logger import get_logger

logger = get_logger(__name__)

MEMORY_ASSET_DB_DOMAIN = "memory_assets"
MEMORY_ASSET_SCHEMA_VERSION = 1
MEMORY_ASSET_DB_ENV = "NEUROVA_MEMORY_ASSETS_DB"

ASSET_TYPE_CHAT_MEMORY = "chat_memory"
ASSET_TYPE_SKILL = "skill"
ASSET_TYPE_WIKI = "wiki"
ASSET_TYPE_CODE_GRAPH = "code_graph"
ASSET_TYPES = frozenset({
    ASSET_TYPE_CHAT_MEMORY, ASSET_TYPE_SKILL, ASSET_TYPE_WIKI, ASSET_TYPE_CODE_GRAPH,
})

VISIBILITY_PRIVATE = "private"
VISIBILITY_TEAM = "team"
VISIBILITY_RESTRICTED = "restricted"
VISIBILITY_AGENT = "agent"
VISIBILITIES = frozenset({
    VISIBILITY_PRIVATE, VISIBILITY_TEAM, VISIBILITY_RESTRICTED, VISIBILITY_AGENT,
})

INJECTION_DIRECT = "direct"
INJECTION_SUMMARY = "summary"
INJECTION_TOOL = "tool"
INJECTION_REFERENCE = "reference"
INJECTION_MODES = frozenset({
    INJECTION_DIRECT, INJECTION_SUMMARY, INJECTION_TOOL, INJECTION_REFERENCE,
})

ACL_PRINCIPALS = frozenset({"user", "role", "agent"})
ACL_PERMISSIONS = frozenset({"read", "use", "admin"})
STATUS_ACTIVE = "active"
STATUS_ARCHIVED = "archived"

MAX_NAME_CHARS = 200
MAX_DESCRIPTION_CHARS = 4000
MAX_CONTENT_CHARS = 20_000
MAX_METADATA_JSON_CHARS = 16_000
DEFAULT_LOADOUT_MAX_PER_ASSET = 1200
DEFAULT_LOADOUT_MAX_TOTAL = 4000

_MEMORY_ASSET_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_assets (
    asset_id TEXT PRIMARY KEY,
    asset_type TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    content_text TEXT NOT NULL DEFAULT '',
    owner_user_id TEXT NOT NULL,
    owner_agent_id TEXT NOT NULL DEFAULT '',
    tenant_id TEXT NOT NULL DEFAULT 'default',
    visibility TEXT NOT NULL DEFAULT 'private',
    status TEXT NOT NULL DEFAULT 'active',
    version INTEGER NOT NULL DEFAULT 1,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_memory_assets_owner
    ON memory_assets(owner_user_id, tenant_id);
CREATE INDEX IF NOT EXISTS idx_memory_assets_tenant_type
    ON memory_assets(tenant_id, asset_type, status);

CREATE TABLE IF NOT EXISTS memory_asset_acl (
    asset_id TEXT NOT NULL,
    principal_type TEXT NOT NULL,
    principal_id TEXT NOT NULL,
    permission TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    PRIMARY KEY (asset_id, principal_type, principal_id, permission)
);
CREATE INDEX IF NOT EXISTS idx_memory_asset_acl_principal
    ON memory_asset_acl(principal_type, principal_id, permission);

CREATE TABLE IF NOT EXISTS agent_asset_bindings (
    tenant_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    asset_id TEXT NOT NULL,
    injection_mode TEXT NOT NULL DEFAULT 'summary',
    priority INTEGER NOT NULL DEFAULT 50,
    enabled INTEGER NOT NULL DEFAULT 1,
    bound_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, agent_id, asset_id)
);
CREATE INDEX IF NOT EXISTS idx_agent_asset_bindings_asset
    ON agent_asset_bindings(asset_id);
"""

# 模块导入即登记（与 memory/agent 域同范式；重复登记幂等）
register_migration(MEMORY_ASSET_SCHEMA_VERSION, _MEMORY_ASSET_SCHEMA, domain=MEMORY_ASSET_DB_DOMAIN)


class MemoryAssetError(ValueError):
    """记忆资产本域业务错误（参数/权限/状态），诚实上抛由 API 翻 4xx。"""


def _nowIso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _cleanText(value: Any, limit: int, field: str) -> str:
    text = str(value or "").strip()
    if len(text) > limit:
        raise MemoryAssetError(f"{field} 超过长度上限 {limit}")
    return text


def makeActor(
    userId: str,
    *,
    tenantId: str = "default",
    role: str = "user",
    agentId: str = "",
    neuserId: str = "",
) -> Dict[str, str]:
    """构造调用方身份（服务端派生）。字段命名对齐 auth 身份字典。"""
    uid = str(userId or "").strip()
    if not uid:
        raise MemoryAssetError("caller user_id 不能为空")
    return {
        "user_id": uid,
        "role": str(role or "user"),
        "tenant_id": str(tenantId or "default").strip() or "default",
        "neuser_id": str(neuserId or uid),
        "agent_id": str(agentId or ""),
    }


def actorFromUser(user: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """从鉴权依赖返回的身份字典派生 actor（不接受 body 覆盖）。"""
    from neurova.core.tenant_scope import resolve_tenant

    payload = user or {}
    uid = str(payload.get("user_id") or "").strip()
    if not uid:
        raise MemoryAssetError("未认证身份缺少 user_id")
    return makeActor(
        uid,
        tenantId=resolve_tenant(payload),
        role=str(payload.get("role") or "user"),
        agentId=str(payload.get("agent_id") or ""),
        neuserId=str(payload.get("neuser_id") or uid),
    )


def _expandPermission(permission: str) -> Set[str]:
    p = str(permission or "").strip().lower()
    if p == "admin":
        return {"read", "use", "admin"}
    if p == "use":
        return {"read", "use"}
    if p == "read":
        return {"read"}
    return set()


def _validateAssetType(assetType: str) -> str:
    value = str(assetType or "").strip()
    if value not in ASSET_TYPES:
        raise MemoryAssetError(f"非法 asset_type: {value!r}")
    return value


def _validateVisibility(visibility: str) -> str:
    value = str(visibility or "").strip()
    if value not in VISIBILITIES:
        raise MemoryAssetError(f"非法 visibility: {value!r}")
    return value


def _validateInjectionMode(mode: str) -> str:
    value = str(mode or "").strip()
    if value not in INJECTION_MODES:
        raise MemoryAssetError(f"非法 injection_mode: {value!r}")
    return value


def defaultMemoryAssetDbPath() -> str:
    override = (os.environ.get(MEMORY_ASSET_DB_ENV) or "").strip()
    if override:
        return override
    from neurova.core.data_root import dataPath

    return dataPath("memory_assets.db")


class MemoryAssetStore:
    """记忆资产注册表 / ACL / Agent Loadout 单一存储实现（SQLite + RLock）。"""

    def __init__(self, db_path: str):
        self._path = str(db_path)
        if self._path != ":memory:":
            Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA busy_timeout = 4000")
        if self._path != ":memory:":
            try:
                self._conn.execute("PRAGMA journal_mode = WAL")
            except sqlite3.DatabaseError:
                pass
        self._applySchema()

    def _applySchema(self) -> None:
        register_migration(MEMORY_ASSET_SCHEMA_VERSION, _MEMORY_ASSET_SCHEMA, domain=MEMORY_ASSET_DB_DOMAIN)
        _applyDomainMigrations(self._conn, domain=MEMORY_ASSET_DB_DOMAIN)
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ── 内部读/权限 ─────────────────────────────────────────────

    def _fetchAssetRow(self, assetId: str) -> Optional[sqlite3.Row]:
        return self._conn.execute(
            "SELECT * FROM memory_assets WHERE asset_id = ?", (str(assetId or ""),),
        ).fetchone()

    def _fetchAclRows(self, assetId: str) -> List[sqlite3.Row]:
        return self._conn.execute(
            "SELECT principal_type, principal_id, permission, created_by, created_at"
            " FROM memory_asset_acl WHERE asset_id = ? ORDER BY created_at, principal_type, principal_id",
            (str(assetId or ""),),
        ).fetchall()

    @staticmethod
    def _assetToDict(row: sqlite3.Row, acl: Optional[Iterable[sqlite3.Row]] = None) -> Dict[str, Any]:
        try:
            metadata = json.loads(row["metadata_json"] or "{}")
        except (TypeError, ValueError):
            metadata = {}
        out: Dict[str, Any] = {
            "asset_id": row["asset_id"],
            "asset_type": row["asset_type"],
            "name": row["name"],
            "description": row["description"],
            "content_text": row["content_text"],
            "owner_user_id": row["owner_user_id"],
            "owner_agent_id": row["owner_agent_id"],
            "tenant_id": row["tenant_id"],
            "visibility": row["visibility"],
            "status": row["status"],
            "version": int(row["version"]),
            "metadata": metadata if isinstance(metadata, dict) else {},
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "deleted_at": row["deleted_at"],
        }
        if acl is not None:
            out["acl"] = [
                {
                    "principal_type": item["principal_type"],
                    "principal_id": item["principal_id"],
                    "permission": item["permission"],
                    "created_by": item["created_by"],
                    "created_at": item["created_at"],
                }
                for item in acl
            ]
        return out

    def _permissionsFor(self, row: sqlite3.Row, actor: Dict[str, str], agentId: str = "") -> Set[str]:
        """有效权限集合（read/use/admin）。deleted 行一律无权（owner 也不返回）。"""
        if row["deleted_at"]:
            return set()
        caller = str(actor.get("user_id") or "")
        role = str(actor.get("role") or "user")
        tenant = str(actor.get("tenant_id") or "default")
        callerAgent = str(actor.get("agent_id") or agentId or "")
        assetId = row["asset_id"]
        if row["owner_user_id"] == caller:
            return {"read", "use", "admin"}
        visibility = row["visibility"]
        if visibility == VISIBILITY_PRIVATE:
            return set()
        if visibility == VISIBILITY_TEAM:
            if tenant != row["tenant_id"]:
                return set()
            perms = {"read", "use"}
            if role == "admin":
                perms.add("admin")
            return perms
        if visibility == VISIBILITY_RESTRICTED:
            perms: Set[str] = set()
            for acl in self._fetchAclRows(assetId):
                ptype = acl["principal_type"]
                pid = acl["principal_id"]
                matched = (
                    (ptype == "user" and pid == caller)
                    or (ptype == "role" and pid == role)
                    or (ptype == "agent" and bool(callerAgent) and pid == callerAgent)
                )
                if matched:
                    perms |= _expandPermission(acl["permission"])
            return perms
        if visibility == VISIBILITY_AGENT:
            if tenant != row["tenant_id"]:
                return set()
            perms = set()
            if callerAgent:
                if callerAgent == row["owner_agent_id"]:
                    perms |= {"read", "use"}
                else:
                    bound = self._conn.execute(
                        "SELECT 1 FROM agent_asset_bindings"
                        " WHERE tenant_id = ? AND agent_id = ? AND asset_id = ? AND enabled = 1",
                        (row["tenant_id"], callerAgent, assetId),
                    ).fetchone()
                    if bound is not None:
                        perms |= {"read", "use"}
            return perms
        return set()

    # ── 资产 CRUD ───────────────────────────────────────────────

    def createAsset(
        self,
        *,
        actor: Dict[str, str],
        assetType: str,
        name: str,
        description: str = "",
        contentText: str = "",
        visibility: str = VISIBILITY_PRIVATE,
        ownerAgentId: str = "",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        actor = dict(actor or {})
        if not str(actor.get("user_id") or "").strip():
            raise MemoryAssetError("创建资产需要服务端调用方身份")
        aType = _validateAssetType(assetType)
        vis = _validateVisibility(visibility)
        cleanName = _cleanText(name, MAX_NAME_CHARS, "name")
        if not cleanName:
            raise MemoryAssetError("name 不能为空")
        cleanDesc = _cleanText(description, MAX_DESCRIPTION_CHARS, "description")
        cleanContent = _cleanText(contentText, MAX_CONTENT_CHARS, "content_text")
        ownerAgent = _cleanText(ownerAgentId, MAX_NAME_CHARS, "owner_agent_id")
        if vis == VISIBILITY_AGENT and not ownerAgent:
            raise MemoryAssetError("visibility=agent 需要 ownerAgentId")
        if metadata is not None and not isinstance(metadata, dict):
            raise MemoryAssetError("metadata 必须是对象")
        metadataJson = json.dumps(metadata or {}, ensure_ascii=False, sort_keys=True)
        if len(metadataJson) > MAX_METADATA_JSON_CHARS:
            raise MemoryAssetError("metadata 过大")
        now = _nowIso()
        assetId = f"ma_{uuid.uuid4().hex}"
        tenant = str(actor.get("tenant_id") or "default")
        with self._lock:
            self._conn.execute(
                "INSERT INTO memory_assets"
                " (asset_id, asset_type, name, description, content_text, owner_user_id,"
                "  owner_agent_id, tenant_id, visibility, status, version, metadata_json,"
                "  created_at, updated_at, deleted_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, NULL)",
                (
                    assetId, aType, cleanName, cleanDesc, cleanContent,
                    str(actor["user_id"]), ownerAgent, tenant, vis, STATUS_ACTIVE,
                    metadataJson, now, now,
                ),
            )
            self._conn.commit()
            row = self._fetchAssetRow(assetId)
            out = self._assetToDict(row)  # type: ignore[arg-type]
        out["permissions"] = ["admin", "read", "use"]
        return out

    def getAsset(
        self,
        assetId: str,
        *,
        actor: Optional[Dict[str, str]] = None,
        agentId: str = "",
    ) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._fetchAssetRow(assetId)
            if row is None:
                return None
            if actor is None:
                return self._assetToDict(row, self._fetchAclRows(assetId))
            perms = self._permissionsFor(row, actor, agentId=agentId)
            if "read" not in perms:
                return None
            out = self._assetToDict(row)
            out["permissions"] = sorted(perms)
            return out

    def listAccessible(
        self,
        actor: Dict[str, str],
        *,
        assetType: str = "",
        includeArchived: bool = False,
    ) -> List[Dict[str, Any]]:
        clauses = ["deleted_at IS NULL"]
        params: List[Any] = []
        if not includeArchived:
            clauses.append("status = ?")
            params.append(STATUS_ACTIVE)
        if assetType:
            clauses.append("asset_type = ?")
            params.append(_validateAssetType(assetType))
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM memory_assets WHERE " + " AND ".join(clauses)
                + " ORDER BY updated_at DESC, asset_id",
                params,
            ).fetchall()
            items: List[Dict[str, Any]] = []
            for row in rows:
                perms = self._permissionsFor(row, actor)
                if "read" not in perms:
                    continue
                out = self._assetToDict(row)
                out["permissions"] = sorted(perms)
                items.append(out)
            return items

    def _requireAdmin(self, assetId: str, actor: Dict[str, str]) -> sqlite3.Row:
        row = self._fetchAssetRow(assetId)
        if row is None or row["deleted_at"]:
            raise MemoryAssetError("资产不存在")
        if "admin" not in self._permissionsFor(row, actor):
            raise MemoryAssetError("无权管理该资产")
        return row

    def updateAsset(self, assetId: str, *, actor: Dict[str, str], **fields: Any) -> Dict[str, Any]:
        allowed = {"name", "description", "contentText", "visibility", "metadata"}
        unknown = set(fields) - allowed
        if unknown:
            raise MemoryAssetError(f"不支持更新的字段: {sorted(unknown)}")
        with self._lock:
            row = self._requireAdmin(assetId, actor)
            updates: List[str] = []
            params: List[Any] = []
            if "name" in fields:
                name = _cleanText(fields["name"], MAX_NAME_CHARS, "name")
                if not name:
                    raise MemoryAssetError("name 不能为空")
                updates.append("name = ?")
                params.append(name)
            if "description" in fields:
                updates.append("description = ?")
                params.append(_cleanText(fields["description"], MAX_DESCRIPTION_CHARS, "description"))
            if "contentText" in fields:
                updates.append("content_text = ?")
                params.append(_cleanText(fields["contentText"], MAX_CONTENT_CHARS, "content_text"))
            if "visibility" in fields:
                vis = _validateVisibility(fields["visibility"])
                ownerAgent = row["owner_agent_id"]
                if vis == VISIBILITY_AGENT and not ownerAgent:
                    raise MemoryAssetError("visibility=agent 需要该资产已有 owner_agent_id")
                updates.append("visibility = ?")
                params.append(vis)
            if "metadata" in fields:
                metadata = fields["metadata"]
                if not isinstance(metadata, dict):
                    raise MemoryAssetError("metadata 必须是对象")
                metadataJson = json.dumps(metadata, ensure_ascii=False, sort_keys=True)
                if len(metadataJson) > MAX_METADATA_JSON_CHARS:
                    raise MemoryAssetError("metadata 过大")
                updates.append("metadata_json = ?")
                params.append(metadataJson)
            if not updates:
                return self.getAsset(assetId, actor=actor) or {}
            updates.append("version = version + 1")
            updates.append("updated_at = ?")
            params.append(_nowIso())
            params.append(assetId)
            self._conn.execute(
                "UPDATE memory_assets SET " + ", ".join(updates) + " WHERE asset_id = ?",
                params,
            )
            self._conn.commit()
            out = self.getAsset(assetId, actor=actor)
            assert out is not None
            return out

    def deleteAsset(self, assetId: str, *, actor: Dict[str, str]) -> bool:
        with self._lock:
            row = self._requireAdmin(assetId, actor)
            if row["deleted_at"]:
                return False
            now = _nowIso()
            self._conn.execute(
                "UPDATE memory_assets SET deleted_at = ?, updated_at = ? WHERE asset_id = ?",
                (now, now, assetId),
            )
            self._conn.execute("DELETE FROM agent_asset_bindings WHERE asset_id = ?", (assetId,))
            self._conn.commit()
            return True

    # ── ACL ────────────────────────────────────────────────────

    def grantAcl(
        self,
        assetId: str,
        *,
        actor: Dict[str, str],
        principalType: str,
        principalId: str,
        permission: str = "read",
    ) -> Dict[str, Any]:
        ptype = str(principalType or "").strip()
        pid = str(principalId or "").strip()
        perm = str(permission or "").strip().lower()
        if ptype not in ACL_PRINCIPALS:
            raise MemoryAssetError(f"非法 principal_type: {ptype!r}")
        if not pid:
            raise MemoryAssetError("principal_id 不能为空")
        if perm not in ACL_PERMISSIONS:
            raise MemoryAssetError(f"非法 permission: {perm!r}")
        with self._lock:
            self._requireAdmin(assetId, actor)
            self._conn.execute(
                "INSERT OR IGNORE INTO memory_asset_acl"
                " (asset_id, principal_type, principal_id, permission, created_by, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (assetId, ptype, pid, perm, str(actor.get("user_id") or ""), _nowIso()),
            )
            self._conn.commit()
            return {"asset_id": assetId, "acl": [dict(r) for r in self._fetchAclRows(assetId)]}

    def revokeAcl(
        self,
        assetId: str,
        *,
        actor: Dict[str, str],
        principalType: str,
        principalId: str,
        permission: str = "read",
    ) -> Dict[str, Any]:
        ptype = str(principalType or "").strip()
        pid = str(principalId or "").strip()
        perm = str(permission or "").strip().lower()
        if ptype not in ACL_PRINCIPALS or not pid or perm not in ACL_PERMISSIONS:
            raise MemoryAssetError("非法 ACL 撤销参数")
        with self._lock:
            self._requireAdmin(assetId, actor)
            self._conn.execute(
                "DELETE FROM memory_asset_acl WHERE asset_id = ? AND principal_type = ?"
                " AND principal_id = ? AND permission = ?",
                (assetId, ptype, pid, perm),
            )
            self._conn.commit()
            return {"asset_id": assetId, "acl": [dict(r) for r in self._fetchAclRows(assetId)]}

    def listAcl(self, assetId: str, *, actor: Dict[str, str]) -> Optional[List[Dict[str, Any]]]:
        with self._lock:
            row = self._fetchAssetRow(assetId)
            if row is None or row["deleted_at"]:
                return None
            if "read" not in self._permissionsFor(row, actor):
                return None
            return [dict(r) for r in self._fetchAclRows(assetId)]

    # ── Agent Loadout ──────────────────────────────────────────

    def bindAsset(
        self,
        assetId: str,
        *,
        actor: Dict[str, str],
        agentId: str,
        injectionMode: str = INJECTION_SUMMARY,
        priority: int = 50,
    ) -> Dict[str, Any]:
        agent = str(agentId or "").strip()
        if not agent:
            raise MemoryAssetError("agent_id 不能为空")
        mode = _validateInjectionMode(injectionMode)
        try:
            prio = int(priority)
        except (TypeError, ValueError) as exc:
            raise MemoryAssetError("priority 必须是 0-100 整数") from exc
        if prio < 0 or prio > 100:
            raise MemoryAssetError("priority 必须是 0-100 整数")
        with self._lock:
            row = self._requireAdmin(assetId, actor)
            now = _nowIso()
            self._conn.execute(
                "INSERT INTO agent_asset_bindings"
                " (tenant_id, agent_id, asset_id, injection_mode, priority, enabled, bound_by, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?)"
                " ON CONFLICT(tenant_id, agent_id, asset_id) DO UPDATE SET"
                " injection_mode = excluded.injection_mode, priority = excluded.priority,"
                " enabled = 1, bound_by = excluded.bound_by, updated_at = excluded.updated_at",
                (row["tenant_id"], agent, assetId, mode, prio, str(actor.get("user_id") or ""), now, now),
            )
            self._conn.commit()
            return {
                "tenant_id": row["tenant_id"], "agent_id": agent, "asset_id": assetId,
                "injection_mode": mode, "priority": prio, "enabled": True,
                "bound_by": str(actor.get("user_id") or ""),
            }

    def unbindAsset(self, assetId: str, *, actor: Dict[str, str], agentId: str) -> bool:
        agent = str(agentId or "").strip()
        if not agent:
            raise MemoryAssetError("agent_id 不能为空")
        with self._lock:
            row = self._requireAdmin(assetId, actor)
            cur = self._conn.execute(
                "DELETE FROM agent_asset_bindings WHERE tenant_id = ? AND agent_id = ? AND asset_id = ?",
                (row["tenant_id"], agent, assetId),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def resolveLoadout(
        self,
        agentId: str,
        *,
        actor: Dict[str, str],
        tenantId: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        agent = str(agentId or "").strip()
        if not agent:
            return []
        tenant = str(tenantId or actor.get("tenant_id") or "default")
        with self._lock:
            rows = self._conn.execute(
                "SELECT b.injection_mode, b.priority, b.tenant_id AS bind_tenant_id, a.*"
                " FROM agent_asset_bindings b JOIN memory_assets a ON a.asset_id = b.asset_id"
                " WHERE b.tenant_id = ? AND b.agent_id = ? AND b.enabled = 1"
                "   AND a.deleted_at IS NULL AND a.status = ?"
                " ORDER BY b.priority DESC, b.created_at ASC, a.asset_id",
                (tenant, agent, STATUS_ACTIVE),
            ).fetchall()
            items: List[Dict[str, Any]] = []
            for row in rows:
                assetRow = self._fetchAssetRow(row["asset_id"])
                if assetRow is None:
                    continue
                perms = self._permissionsFor(assetRow, actor, agentId=agent)
                if "use" not in perms:
                    continue
                item = self._assetToDict(assetRow)
                item["injection_mode"] = row["injection_mode"]
                item["priority"] = int(row["priority"])
                item["permissions"] = sorted(perms)
                items.append(item)
            return items

    @staticmethod
    def renderLoadoutBlocks(
        items: Iterable[Dict[str, Any]],
        *,
        maxPerAssetChars: int = DEFAULT_LOADOUT_MAX_PER_ASSET,
        maxTotalChars: int = DEFAULT_LOADOUT_MAX_TOTAL,
    ) -> List[str]:
        """按注入模式渲染 loadout 文本块；边界转义 + 单条/总预算双裁剪。"""
        perCap = max(64, int(maxPerAssetChars))
        totalCap = max(64, int(maxTotalChars))

        def _escape(text: str) -> str:
            return (
                str(text or "")
                .replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
            )

        blocks: List[str] = []
        used = 0
        for item in items:
            mode = str(item.get("injection_mode") or INJECTION_SUMMARY)
            aType = str(item.get("asset_type") or "memory")
            name = _escape(str(item.get("name") or ""))
            desc = _escape(str(item.get("description") or ""))
            body = _escape(str(item.get("content_text") or ""))
            assetId = _escape(str(item.get("asset_id") or ""))
            if mode == INJECTION_DIRECT:
                content = body or desc
                block = f"[记忆资产:{aType}] {name}\n{content}"
            elif mode == INJECTION_TOOL:
                block = f"[记忆资产工具:{aType}] {name}：{desc} (id={assetId})"
            elif mode == INJECTION_REFERENCE:
                descPart = f"：{desc}" if desc else ""
                block = f"[记忆资产引用:{aType}] {name}{descPart} (id={assetId})"
            else:
                content = desc or body[:240]
                block = f"[记忆资产:{aType}] {name}：{content}"
            if len(block) > perCap:
                marker = "…[截断]"
                block = block[: max(0, perCap - len(marker))] + marker
            sep = 1 if blocks else 0
            if used + sep + len(block) > totalCap:
                remaining = totalCap - used - sep
                if remaining >= 64:
                    marker = "…[截断]"
                    blocks.append(block[: max(0, remaining - len(marker))] + marker)
                    used = totalCap
                break
            blocks.append(block)
            used += sep + len(block)
        return blocks


_process_store: Optional[MemoryAssetStore] = None
_process_lock = threading.RLock()


def get_memory_asset_store(db_path: str = "") -> MemoryAssetStore:
    """进程级单例（与 PendingMemoryStore 同式）；显式 db_path 仅测试隔离使用。"""
    global _process_store
    target = str(db_path or defaultMemoryAssetDbPath())
    with _process_lock:
        if _process_store is None or _process_store._path != target:
            if _process_store is not None:
                try:
                    _process_store.close()
                except Exception:  # noqa: BLE001 - 旧连接关闭失败不阻断替换
                    pass
            _process_store = MemoryAssetStore(target)
        return _process_store


def resetMemoryAssetStoreForTests() -> None:
    """测试隔离：关闭并清空进程级单例（生产不调用）。"""
    global _process_store
    with _process_lock:
        if _process_store is not None:
            try:
                _process_store.close()
            except Exception:  # noqa: BLE001 - 测试清理宽容
                pass
        _process_store = None


def memoryAssetStorePathForTests() -> str:
    return defaultMemoryAssetDbPath()


def _lookupUserRole(userId: str) -> str:
    """从既有用户库查角色（只为上下文注入侧恢复 role ACL；失败 fail-soft 为 user）。"""
    uid = str(userId or "").strip()
    if not uid:
        return "user"
    try:
        from neurova.auth.user_model import UserModel

        model = UserModel()
        user = None
        if uid.isdigit():
            user = model.get_user_by_id(int(uid))
        if user is None:
            user = model.get_user_by_username(uid)
        return str(getattr(user, "role", "") or "user") if user else "user"
    except Exception:  # noqa: BLE001 - 用户库不可用按普通用户（绝不升权）
        return "user"


def resolveLoadoutBlocksForTurn(
    agentId: str,
    userId: str,
    tenantId: str = "default",
    *,
    role: str = "",
    callerAgentId: str = "",
    maxPerAssetChars: int = DEFAULT_LOADOUT_MAX_PER_ASSET,
    maxTotalChars: int = DEFAULT_LOADOUT_MAX_TOTAL,
) -> List[str]:
    """对话/上下文注入侧单点：按本轮身份解析 agent loadout 并渲染；故障 fail-soft 返回 []。"""
    agent = str(agentId or "").strip()
    uid = str(userId or "").strip()
    if not agent or not uid:
        return []
    try:
        effectiveRole = str(role or "").strip() or _lookupUserRole(uid)
        actor = makeActor(
            uid, tenantId=str(tenantId or "default"), role=effectiveRole,
            agentId=str(callerAgentId or ""),
        )
        store = get_memory_asset_store()
        items = store.resolveLoadout(agent, actor=actor, tenantId=str(tenantId or "default"))
        if not items:
            return []
        return store.renderLoadoutBlocks(
            items, maxPerAssetChars=maxPerAssetChars, maxTotalChars=maxTotalChars,
        )
    except Exception as exc:  # noqa: BLE001 - 资产注入是增强面，故障不中断主对话
        logger.debug("记忆资产 loadout 注入解析失败（忽略）: %s", exc)
        return []
