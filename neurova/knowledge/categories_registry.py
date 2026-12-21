"""知识库自定义分类注册表（specs/2026-11-07 批 A）：受控分类清单的单一事实源。

分组白名单（`allowed_categories`）、前端分类下拉、导入分类选择全部引用本表；
注册表只管"有哪些分类"，不做租户/部门切分——部门级开放由分组白名单表达
（设计 §2.1：写入面第一阶段不强制校验，登记为后续收紧项）。

UO-5：分类同时是**业务域**（不造第二套域体系）——v69 增分类审核员映射
`knowledge_category_reviewers`，分类级 curator 据此审批本分类的公共库提交；
reviewer_ids 存 user_id（与 submission.submitted_by/reviewed_by 同口径）。

存储：foundation 库（knowledge_facts.db）v38 建表；读写走 KnowledgeFactStore
的同一把锁与连接（与事实/本体同库同纪律）。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional
from neurova.core.time_utils import nowIso as _now

_SCHEMA_V38_CATEGORIES = """
CREATE TABLE IF NOT EXISTS knowledge_categories (
    category_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1,
    created_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);
"""

#: v69：分类审核员映射（UO-5）——分类级 curator，单个分类可有多个审核员。
_SCHEMA_V69_CATEGORY_REVIEWERS = """
CREATE TABLE IF NOT EXISTS knowledge_category_reviewers (
    category_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    added_by TEXT NOT NULL DEFAULT '',
    added_at TEXT NOT NULL,
    PRIMARY KEY (category_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_category_reviewers_user
    ON knowledge_category_reviewers(user_id, category_id);
"""


def normalizeCategoryId(raw: str) -> str:
    """分类标识规范化：去首尾空白、小写。分组白名单与注册表同规。"""
    return str(raw or "").strip().lower()


def normalizeReviewerIds(raw: Optional[List[str]]) -> List[str]:
    """审核员 user_id 清单规范化：去空白/去重/排序；非列表或空值如实拒绝。"""
    if raw is None:
        return []
    if isinstance(raw, str) or not isinstance(raw, (list, tuple)):
        raise ValueError("reviewer_ids 必须是 user_id 列表")
    out: List[str] = []
    seen = set()
    for value in raw:
        if not isinstance(value, str):
            raise ValueError("reviewer_ids 只接受字符串 user_id")
        uid = value.strip()
        if not uid:
            raise ValueError("reviewer_ids 不能包含空值")
        if uid not in seen:
            seen.add(uid)
            out.append(uid)
    return sorted(out)


class CategoryRegistry:
    """`knowledge_categories` 的唯一读写面（create/get/list/update/delete 五动词）。"""

    def __init__(self, store: Any) -> None:
        self._store = store
        self._ensureTable()

    def _ensureTable(self) -> None:
        from .foundation.foundation_schema import applyTo  # 惰性：注册处反向依赖本域模块

        with self._store._lock, self._store._conn:
            applyTo(self._store._conn)

    @staticmethod
    def _rowToDict(row: Any, reviewerIds: Optional[List[str]] = None) -> Dict[str, Any]:
        return {
            "category_id": row["category_id"],
            "name": row["name"],
            "description": row["description"],
            "is_active": bool(row["is_active"]),
            "reviewer_ids": list(reviewerIds or []),
            "created_by": row["created_by"],
            "created_at": row["created_at"],
            "updated_by": row["updated_by"],
            "updated_at": row["updated_at"],
        }

    def _reviewersFor(self, categoryId: str) -> List[str]:
        with self._store._lock:
            rows = self._store._conn.execute(
                "SELECT user_id FROM knowledge_category_reviewers"
                " WHERE category_id = ? ORDER BY user_id",
                (categoryId,),
            ).fetchall()
        return [str(r["user_id"]) for r in rows]

    def _replaceReviewersLocked(self, categoryId: str, userIds: List[str], actor: str) -> None:
        self._store._conn.execute(
            "DELETE FROM knowledge_category_reviewers WHERE category_id = ?",
            (categoryId,),
        )
        now = _now()
        for uid in userIds:
            self._store._conn.execute(
                "INSERT INTO knowledge_category_reviewers"
                " (category_id, user_id, added_by, added_at) VALUES (?,?,?,?)",
                (categoryId, uid, str(actor or ""), now),
            )

    def create(self, categoryId: str, name: str, description: str = "",
               reviewerIds: Optional[List[str]] = None, actor: str = "") -> Dict[str, Any]:
        cid = normalizeCategoryId(categoryId)
        if not cid:
            raise ValueError("分类标识不能为空")
        if not str(name or "").strip():
            raise ValueError("分类名称不能为空")
        reviewers = normalizeReviewerIds(reviewerIds)
        with self._store._lock, self._store._conn:
            exists = self._store._conn.execute(
                "SELECT 1 FROM knowledge_categories WHERE category_id = ?", (cid,)
            ).fetchone()
            if exists:
                raise ValueError(f"分类 '{cid}' 已注册")
            now = _now()
            self._store._conn.execute(
                "INSERT INTO knowledge_categories (category_id, name, description, is_active,"
                " created_by, created_at, updated_by, updated_at) VALUES (?,?,?,1,?,?,?,?)",
                (cid, str(name).strip(), str(description or ""), str(actor or ""), now,
                 str(actor or ""), now),
            )
            if reviewers:
                self._replaceReviewersLocked(cid, reviewers, actor)
        return self.get(cid)

    def get(self, categoryId: str) -> Optional[Dict[str, Any]]:
        cid = normalizeCategoryId(categoryId)
        with self._store._lock:
            row = self._store._conn.execute(
                "SELECT * FROM knowledge_categories WHERE category_id = ?", (cid,),
            ).fetchone()
            if row is None:
                return None
            reviewerRows = self._store._conn.execute(
                "SELECT user_id FROM knowledge_category_reviewers"
                " WHERE category_id = ? ORDER BY user_id",
                (cid,),
            ).fetchall()
        return self._rowToDict(row, [str(r["user_id"]) for r in reviewerRows])

    def list(self, activeOnly: bool = True) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM knowledge_categories"
        if activeOnly:
            sql += " WHERE is_active = 1"
        sql += " ORDER BY category_id"
        with self._store._lock:
            rows = self._store._conn.execute(sql).fetchall()
            reviewerRows = self._store._conn.execute(
                "SELECT category_id, user_id FROM knowledge_category_reviewers"
                " ORDER BY category_id, user_id"
            ).fetchall()
        reviewers: Dict[str, List[str]] = {}
        for row in reviewerRows:
            reviewers.setdefault(str(row["category_id"]), []).append(str(row["user_id"]))
        return [self._rowToDict(r, reviewers.get(str(r["category_id"]), [])) for r in rows]

    def update(
        self,
        categoryId: str,
        name: Optional[str] = None,
        description: Optional[str] = None,
        is_active: Optional[bool] = None,
        reviewerIds: Optional[List[str]] = None,
        actor: str = "",
    ) -> Dict[str, Any]:
        cid = normalizeCategoryId(categoryId)
        if self.get(cid) is None:
            raise ValueError(f"分类 '{cid}' 未注册")
        fields: List[str] = []
        params: List[Any] = []
        if name is not None:
            if not str(name).strip():
                raise ValueError("分类名称不能为空")
            fields.append("name = ?")
            params.append(str(name).strip())
        if description is not None:
            fields.append("description = ?")
            params.append(str(description))
        if is_active is not None:
            fields.append("is_active = ?")
            params.append(1 if is_active else 0)
        reviewers = normalizeReviewerIds(reviewerIds) if reviewerIds is not None else None
        fields.append("updated_by = ?")
        params.append(str(actor or ""))
        fields.append("updated_at = ?")
        params.append(_now())
        params.append(cid)
        with self._store._lock, self._store._conn:
            self._store._conn.execute(
                f"UPDATE knowledge_categories SET {', '.join(fields)} WHERE category_id = ?",
                params,
            )
            if reviewers is not None:
                self._replaceReviewersLocked(cid, reviewers, actor)
        return self.get(cid)

    def setReviewers(self, categoryId: str, userIds: List[str], actor: str = "") -> Dict[str, Any]:
        """整体替换某分类的审核员清单（分类不存在即拒）。"""
        return self.update(categoryId=categoryId, reviewerIds=userIds, actor=actor)

    def reviewers(self, categoryId: str) -> List[str]:
        """某分类的审核员 user_id 清单（按 user_id 排序）。"""
        cid = normalizeCategoryId(categoryId)
        if not cid:
            return []
        return self._reviewersFor(cid)

    def categoriesReviewedBy(self, userId: str) -> List[str]:
        """某用户担任审核员的分类 id 清单（排序；无则空列表）。"""
        uid = str(userId or "").strip()
        if not uid:
            return []
        with self._store._lock:
            rows = self._store._conn.execute(
                "SELECT category_id FROM knowledge_category_reviewers"
                " WHERE user_id = ? ORDER BY category_id",
                (uid,),
            ).fetchall()
        return [str(r["category_id"]) for r in rows]

    def delete(self, categoryId: str) -> bool:
        cid = normalizeCategoryId(categoryId)
        with self._store._lock, self._store._conn:
            self._store._conn.execute(
                "DELETE FROM knowledge_category_reviewers WHERE category_id = ?", (cid,)
            )
            cursor = self._store._conn.execute(
                "DELETE FROM knowledge_categories WHERE category_id = ?", (cid,)
            )
            deleted = cursor.rowcount > 0
        return deleted
