# -*- coding: utf-8 -*-
"""S2 凭据封禁表（方案 §5）：持久化、longest-wins、多作用域。

记账键 = (provider_id, credential_id, scope)；scope 空=账号级，
``model:<model_id>``=模型级。读取时多作用域取最大值：账号级封禁挡全部
模型，模型级只挡该模型。截止来源 timed=True 表示上游明示（头/正文/
用量报告重置时刻），False 为启发猜测。

存储：独立 SQLite 库 ``llm_credential_blocks.db``（不蹭 memory 库的
user_version；域 ``llm_credential_blocks`` v1 建表）。进程内镜像供热路径
读，写入 longest-wins 合并后落盘；镜像过期以库为准在下次读写对账。
"""
from __future__ import annotations

import sqlite3
import threading
import time
from typing import Dict, Optional, Tuple

from neurova.core.db_migration import register_migration
from neurova.core.logger import get_logger

logger = get_logger(__name__)

_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS credential_blocks (
    provider_id TEXT NOT NULL,
    credential_id TEXT NOT NULL,
    scope TEXT NOT NULL DEFAULT '',
    blocked_until_ms INTEGER NOT NULL,
    timed INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL DEFAULT '',
    updated_at_ms INTEGER NOT NULL,
    PRIMARY KEY (provider_id, credential_id, scope)
);
CREATE INDEX IF NOT EXISTS idx_cred_blocks_provider
    ON credential_blocks(provider_id, credential_id);
"""

register_migration(1, _CREATE_SQL, domain="llm_credential_blocks")

_shared: Optional["CredentialBlockStore"] = None
_shared_lock = threading.RLock()


def _now_ms() -> int:
    return int(time.time() * 1000)


class CredentialBlockStore:
    """凭据封禁单源（线程安全；DCL 由 get_shared_block_store 承担）。"""

    def __init__(self, db_path: str):
        self._db_path = db_path
        self._lock = threading.RLock()
        self._mirror: Dict[Tuple[str, str, str], Tuple[int, bool]] = {}
        self._ensure_schema()
        self._load_mirror()

    # ── 存储 ──────────────────────────────────────────────────────
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path, timeout=10.0, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _ensure_schema(self) -> None:
        import os

        parent = os.path.dirname(os.path.abspath(self._db_path))
        os.makedirs(parent, exist_ok=True)
        with self._lock:
            conn = self._connect()
            try:
                from neurova.core.db_migration import migrate

                # 版本语义：本域步骤幂等（IF NOT EXISTS），重复执行无副作用
                try:
                    migrate(conn, domain="llm_credential_blocks")
                except Exception:
                    conn.executescript(_CREATE_SQL)
                    conn.commit()
            finally:
                conn.close()

    def _load_mirror(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT provider_id, credential_id, scope, blocked_until_ms, timed "
                    "FROM credential_blocks"
                ).fetchall()
            finally:
                conn.close()
            self._mirror = {
                (r[0], r[1], r[2]): (int(r[3]), bool(r[4])) for r in rows
            }

    # ── 写入（longest-wins）────────────────────────────────────────
    def markBlocked(self, provider_id: str, credential_id: str, scope: str,
                    blocked_until_ms: int, timed: bool = False,
                    reason: str = "") -> int:
        """记录封禁，返回合并后的截止时间（只延长不缩短）。

        等长时 timed 取或（任一为上游明示即为明示）。
        """
        scope = scope or ""
        key = (provider_id, credential_id, scope)
        with self._lock:
            existing = self._mirror.get(key)
            if existing is None:
                merged, merged_timed = int(blocked_until_ms), bool(timed)
            else:
                exist_until, exist_timed = existing
                if blocked_until_ms > exist_until:
                    merged, merged_timed = int(blocked_until_ms), bool(timed)
                elif blocked_until_ms == exist_until:
                    merged, merged_timed = exist_until, exist_timed or bool(timed)
                else:
                    merged, merged_timed = exist_until, exist_timed
            # 落盘（INSERT ... ON CONFLICT 以合并值覆盖，保证多 worker 收敛）
            conn = self._connect()
            try:
                conn.execute(
                    "INSERT INTO credential_blocks"
                    "(provider_id, credential_id, scope, blocked_until_ms, timed, reason, updated_at_ms) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(provider_id, credential_id, scope) DO UPDATE SET "
                    "blocked_until_ms=excluded.blocked_until_ms, timed=excluded.timed, "
                    "reason=excluded.reason, updated_at_ms=excluded.updated_at_ms",
                    (provider_id, credential_id, scope, merged,
                     1 if merged_timed else 0, reason or "", _now_ms()),
                )
                conn.commit()
            except Exception as e:  # noqa: BLE001 - 落盘失败不吞：镜象仍生效并点名
                logger.error("credential block persist failed (%s/%s): %s",
                             provider_id, credential_id, e)
            finally:
                conn.close()
            self._mirror[key] = (merged, merged_timed)
            return merged

    def clearScope(self, provider_id: str, credential_id: str, scope: str) -> bool:
        scope = scope or ""
        with self._lock:
            self._mirror.pop((provider_id, credential_id, scope), None)
            conn = self._connect()
            try:
                cur = conn.execute(
                    "DELETE FROM credential_blocks WHERE provider_id=? AND credential_id=? AND scope=?",
                    (provider_id, credential_id, scope))
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()

    # ── 读取 ──────────────────────────────────────────────────────
    def blockedUntilMs(self, provider_id: str, credential_id: str,
                       scope: str) -> Optional[int]:
        """该作用域下的封禁截止（墙钟毫秒）；过期仍返回原值由调用方判过期。"""
        with self._lock:
            hit = self._mirror.get((provider_id, credential_id, scope or ""))
        return hit[0] if hit else None

    def isTimed(self, provider_id: str, credential_id: str, scope: str) -> bool:
        with self._lock:
            hit = self._mirror.get((provider_id, credential_id, scope or ""))
        return bool(hit[1]) if hit else False

    def isBlocked(self, provider_id: str, credential_id: str, scope: str = "",
                  model_id: Optional[str] = None) -> bool:
        """多作用域合并判定：直查作用域与账号级（及模型级当 model_id 给出）。

        scope 参数为请求方主作用域（通常空）；模型级按 model_id 追加，
        账号级空作用域恒参与（模型级封禁不挡其他模型，账号级挡全部）。
        """
        now = _now_ms()
        scopes = {scope or ""}
        if model_id:
            scopes.add(f"model:{model_id}")
        with self._lock:
            for s in scopes:
                hit = self._mirror.get((provider_id, credential_id, s))
                if hit is not None and hit[0] > now:
                    return True
        return False

    def earliestUnblockMs(self, provider_id: str, credential_ids, model_id: Optional[str] = None) -> Optional[int]:
        """池内候选最早解封时间（无封禁返回 None）。"""
        now = _now_ms()
        best: Optional[int] = None
        scopes_for = lambda mid: ["", f"model:{mid}"] if mid else [""]
        with self._lock:
            for cid in credential_ids:
                for s in scopes_for(model_id):
                    hit = self._mirror.get((provider_id, cid, s))
                    if hit is not None and hit[0] > now:
                        if best is None or hit[0] < best:
                            best = hit[0]
        return best


def get_shared_block_store() -> CredentialBlockStore:
    """进程级单例（DCL；库落数据根 llm_credential_blocks.db）。"""
    global _shared
    if _shared is None:
        with _shared_lock:
            if _shared is None:
                from neurova.core.data_root import dataLanding

                path = str(dataLanding("llm_credential_blocks.db"))
                _shared = CredentialBlockStore(path)
    return _shared


def reset_shared_block_store() -> None:
    global _shared
    with _shared_lock:
        _shared = None
