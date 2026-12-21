# -*- coding: utf-8 -*-
"""知识页面契约（UO-5）：知识条目 + 业务域（category）+ 可选本体术语链接。

单一事实源纪律：
- 页面**不是第二知识库**：载体是既有 knowledge entry，正文/版本/审阅/归属全部沿用；
- 业务域**不是第二套域体系**：域＝既有 knowledge `category`（`knowledge_categories`
  注册表 + v69 分类审核员映射），domain 元数据只读注册表；
- 页面状态由既有字段派生（visibility / submission.status / lifecycle_status），
  不另存一份状态列；
- 术语链接只存 term_id 列表（`linked_term_ids`），写时按条目租户校验存在，
  读时现解析——术语已删/退役时标记 resolved=false，不静默丢弃链接。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from neurova.core.tenant_scope import resolve_tenant
from neurova.knowledge.lifecycle import ARCHIVED, normalizeLifecycleStatus

PAGE_STATE_DRAFT = "draft"
PAGE_STATE_PENDING_REVIEW = "pending_review"
PAGE_STATE_PUBLISHED = "published"
PAGE_STATE_ARCHIVED = "archived"
MAX_LINKED_TERMS = 50


def normalizeLinkedTermIds(raw: Any) -> List[str]:
    """`linked_term_ids` 规范化：字符串列表、去空白/去重、上限 50；坏形状如实拒绝。"""
    if raw is None:
        return []
    if isinstance(raw, str) or not isinstance(raw, (list, tuple)):
        raise ValueError("linked_term_ids 必须是术语 id 列表")
    out: List[str] = []
    seen = set()
    for value in raw:
        if not isinstance(value, str):
            raise ValueError("linked_term_ids 只接受字符串术语 id")
        tid = value.strip()
        if not tid:
            raise ValueError("linked_term_ids 不能包含空术语 id")
        if tid not in seen:
            seen.add(tid)
            out.append(tid)
    if len(out) > MAX_LINKED_TERMS:
        raise ValueError("linked_term_ids 最多 %d 个" % MAX_LINKED_TERMS)
    return out


def validateLinkedTermIds(store: Any, tenantId: str, raw: Any) -> List[str]:
    """规范化并校验术语链接：每个 term_id 必须在条目租户内已登记（未知即拒）。"""
    termIds = normalizeLinkedTermIds(raw)
    if not termIds:
        return []
    from .ontology.term_registry import OntologyTermRegistry

    registry = OntologyTermRegistry(store)
    tenant = str(tenantId or "default")
    unknown = [tid for tid in termIds if registry.term(tid, tenantId=tenant) is None]
    if unknown:
        raise ValueError("未知本体术语（租户 %s）：%s" % (tenant, ", ".join(unknown[:10])))
    return termIds


def resolveLinkedTerms(store: Any, tenantId: str,
                       termIds: Optional[List[str]]) -> List[Dict[str, Any]]:
    """把 term_id 列表解析为页面术语条目；已不存在的术语保留链接并标 resolved=false。"""
    ids = list(termIds or [])
    if not ids:
        return []
    from .ontology.term_registry import OntologyTermRegistry

    registry = OntologyTermRegistry(store)
    tenant = str(tenantId or "default")
    out: List[Dict[str, Any]] = []
    for tid in ids:
        term = registry.term(tid, tenantId=tenant)
        if term is None:
            out.append({"term_id": tid, "resolved": False})
            continue
        out.append({
            "term_id": tid,
            "resolved": True,
            "label": str(term.get("label") or tid),
            "kind": str(term.get("kind") or ""),
            "namespace": str(term.get("namespace") or ""),
            "definition": str(term.get("definition") or ""),
            "module": str(term.get("module") or ""),
            "deprecated": bool(term.get("deprecated")),
            "replaced_by": str(term.get("replaced_by") or ""),
        })
    return out


def pageStateOf(item: Dict[str, Any]) -> str:
    """页面状态（派生，不另存）：archived > pending_review > published > draft。"""
    from .repository import _SUBMISSION_PENDING, VISIBILITY_PUBLIC

    if normalizeLifecycleStatus(item.get("lifecycle_status")) == ARCHIVED:
        return PAGE_STATE_ARCHIVED
    submission = item.get("submission") or {}
    if submission.get("status") == _SUBMISSION_PENDING:
        return PAGE_STATE_PENDING_REVIEW
    if item.get("visibility") == VISIBILITY_PUBLIC:
        return PAGE_STATE_PUBLISHED
    return PAGE_STATE_DRAFT


def domainOfCategory(store: Any, categoryId: Any) -> Optional[Dict[str, Any]]:
    """域元数据（域＝既有 knowledge category）；未登记分类返回 None（不猜）。"""
    from .categories_registry import CategoryRegistry, normalizeCategoryId

    cid = normalizeCategoryId(str(categoryId or ""))
    if not cid:
        return None
    info = CategoryRegistry(store).get(cid)
    if info is None:
        return None
    return {
        "category_id": info["category_id"],
        "name": info["name"],
        "description": info["description"],
        "is_active": bool(info.get("is_active")),
        "reviewer_ids": list(info.get("reviewer_ids") or []),
    }


def buildPageView(item: Dict[str, Any], store: Any) -> Dict[str, Any]:
    """组装页面视图：条目 + 派生状态 + domain + 解析术语 + 既有版本/修订计数。"""
    tenant = resolve_tenant(item)
    linkedIds = list(item.get("linked_term_ids") or [])
    return {
        "kind": "knowledge_page",
        "knowledge_id": str(item.get("knowledge_id") or ""),
        "title": str(item.get("title") or ""),
        "content": str(item.get("content") or ""),
        "category": str(item.get("category") or "general"),
        "tags": list(item.get("tags") or []),
        "visibility": str(item.get("visibility") or "private"),
        "owner_user_id": str(item.get("owner_user_id") or ""),
        "page_state": pageStateOf(item),
        "domain": domainOfCategory(store, item.get("category")),
        "linked_term_ids": linkedIds,
        "linked_terms": resolveLinkedTerms(store, tenant, linkedIds),
        "submission": item.get("submission"),
        "version_count": len(item.get("version_snapshots") or []),
        "revision_count": len(item.get("revisions") or []),
        "created_at": item.get("created_at", 0),
        "updated_at": item.get("updated_at", 0),
    }
