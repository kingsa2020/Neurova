# -*- coding: utf-8 -*-
"""Neurflow 已连接店铺注册表领域。"""
from __future__ import annotations

import json
import sqlite3
from typing import List, Optional

from neurova.core.database import short_transaction

from ..models import StoreConnection


class StoreConnectionStorageMixin:
    """店铺连接注册表领域 mixin"""

    def save_store_connection(self, conn: StoreConnection) -> bool:
        """保存/覆盖同属主店铺行；跨属主同 store_id 必须拒绝而非 REPLACE。"""
        if self._conn is None:
            raise RuntimeError("NeurflowStorage 已关闭")
        with self._lock:
            self._pooledWrites = True
            with short_transaction(self.db_path) as db:
                cur = db.execute(
                    """
                    INSERT INTO connected_stores (
                        store_id, platform, store_name, user_id, seller_id, marketplace_id, region,
                        status, last_error, token_expires_at, extra_json,
                        created_at, updated_at, last_used_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(store_id) DO UPDATE SET
                        platform=excluded.platform,
                        store_name=excluded.store_name,
                        user_id=excluded.user_id,
                        seller_id=excluded.seller_id,
                        marketplace_id=excluded.marketplace_id,
                        region=excluded.region,
                        status=excluded.status,
                        last_error=excluded.last_error,
                        token_expires_at=excluded.token_expires_at,
                        extra_json=excluded.extra_json,
                        created_at=excluded.created_at,
                        updated_at=excluded.updated_at,
                        last_used_at=excluded.last_used_at
                    WHERE connected_stores.user_id=excluded.user_id
                    """,
                    (
                        conn.store_id,
                        conn.platform,
                        conn.store_name,
                        conn.user_id,
                        conn.seller_id,
                        conn.marketplace_id,
                        conn.region,
                        conn.status,
                        conn.last_error,
                        conn.token_expires_at,
                        json.dumps(conn.extra or {}, ensure_ascii=False),
                        conn.created_at,
                        conn.updated_at,
                        conn.last_used_at,
                    ),
                )
                if cur.rowcount == 0:
                    raise PermissionError("店铺 ID 已被其他用户占用")
        return True

    def get_store_connection(self, store_id: str, user_id: str = "") -> Optional[StoreConnection]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM connected_stores WHERE store_id = ? AND user_id = ?",
                (store_id, user_id),
            ).fetchone()
        return self._row_to_store_connection(row) if row else None

    def delete_store_connection(self, store_id: str, user_id: str = "") -> bool:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM connected_stores WHERE store_id = ? AND user_id = ?",
                (store_id, user_id),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def list_store_connections(self, platform: str = "", user_id: str = "") -> List[StoreConnection]:
        with self._lock:
            if platform and user_id:
                cursor = self._conn.execute(
                    "SELECT * FROM connected_stores WHERE platform = ? AND user_id = ? "
                    "ORDER BY updated_at DESC",
                    (platform, user_id),
                )
            elif platform:
                cursor = self._conn.execute(
                    "SELECT * FROM connected_stores WHERE platform = ? ORDER BY updated_at DESC",
                    (platform,),
                )
            elif user_id:
                cursor = self._conn.execute(
                    "SELECT * FROM connected_stores WHERE user_id = ? ORDER BY updated_at DESC",
                    (user_id,),
                )
            else:
                cursor = self._conn.execute("SELECT * FROM connected_stores ORDER BY updated_at DESC")
            rows = cursor.fetchall()
        return [self._row_to_store_connection(r) for r in rows]

    @staticmethod
    def _row_to_store_connection(row: sqlite3.Row) -> StoreConnection:
        try:
            extra = json.loads(row["extra_json"] or "{}")
        except (TypeError, ValueError):
            extra = {}
        return StoreConnection(
            store_id=row["store_id"],
            platform=row["platform"],
            store_name=row["store_name"],
            user_id=row["user_id"] or "",
            seller_id=row["seller_id"] or "",
            marketplace_id=row["marketplace_id"] or "",
            region=row["region"] or "",
            status=row["status"] or "pending",
            last_error=row["last_error"] or "",
            token_expires_at=row["token_expires_at"] or 0,
            extra=extra or {},
            created_at=row["created_at"] or 0,
            updated_at=row["updated_at"] or 0,
            last_used_at=row["last_used_at"] or 0,
        )
