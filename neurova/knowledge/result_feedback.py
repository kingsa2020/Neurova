# -*- coding: utf-8 -*-
"""逐结果反馈写面（UO-6）：把 citations/feedback/outcome 统一写进既有采纳三态。

不新造第二套反馈存储：
- layer=fact → `KnowledgeFactStore.recordAdoption`；
- layer=item → `KnowledgeRepository.recordEntryAdoption`；
- layer=term（术语无采纳字段）→ 如实 skipped（error=unsupported_layer）。

读权沿用读面单源：
- fact：租户匹配（tenant_matches）+ 平台唯一 Agent 属主门（resolveReadAgent）+
  部门分类白名单（allowedCategories/categoryAllowed）；
- item：知识仓库 `can_view`（租户/可见性/部门白名单都在其内）。
不可见与不存在一律回同一条 `not_found_or_forbidden`，不泄露存在性。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from neurova.core.logger import get_logger
from neurova.core.tenant_scope import tenant_matches
from neurova.knowledge.feedback_prior import outcomeFromFeedback

logger = get_logger(__name__)

LAYER_ALIASES: Dict[str, str] = {
    "fact": "fact", "facts": "fact",
    "item": "item", "items": "item", "knowledge": "item", "entry": "item",
    "term": "term", "terms": "term",
}
NOT_FOUND = "not_found_or_forbidden"
UNSUPPORTED_LAYER = "unsupported_layer"
MAX_RESULTS = 100


def normalizeFeedbackLayer(raw: Any) -> str:
    """反馈层规范化：空值返回 ""；未知层如实拒绝。"""
    key = str(raw or "").strip().lower()
    if not key:
        return ""
    if key not in LAYER_ALIASES:
        raise ValueError("不支持的反馈层: %r（有效值: fact/item/term）" % (raw,))
    return LAYER_ALIASES[key]


def _canRateFact(user: Optional[Dict[str, Any]], fact: Dict[str, Any]) -> bool:
    """事实反馈读权：租户 + Agent 属主门 + 部门分类白名单（读面单源）。"""
    if not tenant_matches(user, fact):
        return False
    from neurova.knowledge.access_scope import (
        allowedCategories,
        categoryAllowed,
        resolveReadAgent,
    )

    try:
        resolveReadAgent(user, str(fact.get("agent_id") or "default"))
    except PermissionError:
        return False
    return categoryAllowed(fact.get("category"), allowedCategories(user))


def applyResultFeedback(
    user: Optional[Dict[str, Any]],
    *,
    results: Optional[List[Dict[str, Any]]] = None,
    citations: Optional[List[str]] = None,
    outcome: Optional[str] = None,
    feedback: Optional[str] = None,
    correctedAnswer: str = "",
    note: str = "",
    store: Any = None,
    repo: Any = None,
) -> Dict[str, Any]:
    """逐结果反馈写面：返回逐条回执 + 汇总。

    - `results` 每项 {layer, id, outcome?, rank?, reason?}；outcome 优先级：
      单项 outcome > 顶层 outcome > feedback/corrected_answer 映射；
    - `citations` 裸 id 列表：按 fact 优先、item 兜底推断层，使用顶层口径；
    - 空目标或无法确定三态 → ValueError（API 层转 400）。
    """
    if store is None:
        from neurova.knowledge.foundation.knowledge_facts import (
            get_knowledge_fact_store,
        )

        store = get_knowledge_fact_store()
    if repo is None:
        from neurova.knowledge.repository import get_knowledge_repository

        repo = get_knowledge_repository()

    resultList = list(results or [])
    citationList = [str(cid).strip() for cid in (citations or []) if str(cid).strip()]
    if not resultList and not citationList:
        raise ValueError("results 与 citations 至少提供一个")
    if len(resultList) + len(citationList) > MAX_RESULTS:
        raise ValueError("单次反馈目标最多 %d 个" % MAX_RESULTS)

    receipts: List[Dict[str, Any]] = []
    seen = set()
    resultIds = set()

    def rateFact(targetId: str, targetOutcome: str) -> Dict[str, Any]:
        fact = store.fact(targetId)
        if fact is None or not _canRateFact(user, fact):
            return {"layer": "fact", "id": targetId, "outcome": targetOutcome,
                    "recorded": False, "error": NOT_FOUND}
        try:
            store.recordAdoption(targetId, targetOutcome)
        except (LookupError, ValueError, TypeError) as exc:
            return {"layer": "fact", "id": targetId, "outcome": targetOutcome,
                    "recorded": False, "error": "write_failed:%s" % type(exc).__name__}
        return {"layer": "fact", "id": targetId, "outcome": targetOutcome,
                "recorded": True}

    def rateItem(targetId: str, targetOutcome: str) -> Dict[str, Any]:
        found = repo.find_item(targetId)
        if found is None or not repo.can_view(user, found[1]):
            return {"layer": "item", "id": targetId, "outcome": targetOutcome,
                    "recorded": False, "error": NOT_FOUND}
        agentId, _item = found
        try:
            written = repo.recordEntryAdoption(agentId, targetId, targetOutcome)
        except (LookupError, ValueError, TypeError) as exc:
            return {"layer": "item", "id": targetId, "outcome": targetOutcome,
                    "recorded": False, "error": "write_failed:%s" % type(exc).__name__}
        if not written:
            return {"layer": "item", "id": targetId, "outcome": targetOutcome,
                    "recorded": False, "error": NOT_FOUND}
        return {"layer": "item", "id": targetId, "outcome": targetOutcome,
                "recorded": True}

    for entry in resultList:
        if not isinstance(entry, dict):
            raise ValueError("results 每项必须是对象")
        layer = normalizeFeedbackLayer(entry.get("layer"))
        targetId = str(entry.get("id") or entry.get("knowledge_id") or "").strip()
        if not targetId:
            raise ValueError("results 每项缺少 id")
        if not layer:
            raise ValueError("results[%s] 缺少 layer（fact/item/term）" % targetId)
        resultIds.add(targetId)
        targetOutcome = outcomeFromFeedback(
            feedback, correctedAnswer,
            explicitOutcome=entry.get("outcome") or outcome,
        )
        if targetOutcome is None:
            raise ValueError("缺少 outcome 或 feedback（无法确定采纳三态）")
        key = (layer, targetId)
        if key in seen:
            continue
        seen.add(key)
        if layer == "term":
            receipt = {"layer": "term", "id": targetId, "outcome": targetOutcome,
                       "recorded": False, "error": UNSUPPORTED_LAYER}
        elif layer == "fact":
            receipt = rateFact(targetId, targetOutcome)
        else:
            receipt = rateItem(targetId, targetOutcome)
        for extraKey in ("rank", "reason"):
            if entry.get(extraKey) is not None:
                receipt[extraKey] = entry.get(extraKey)
        receipts.append(receipt)

    if citationList:
        topOutcome = outcomeFromFeedback(
            feedback, correctedAnswer, explicitOutcome=outcome)
        if topOutcome is None:
            raise ValueError("citations 反馈需要 outcome 或 feedback 才能确定三态")
        for cid in citationList:
            if cid in resultIds or ("fact", cid) in seen or ("item", cid) in seen:
                continue
            if ("unknown", cid) in seen:
                continue
            fact = store.fact(cid)
            if fact is not None:
                seen.add(("fact", cid))
                receipts.append(rateFact(cid, topOutcome))
                continue
            found = repo.find_item(cid)
            if found is not None:
                seen.add(("item", cid))
                receipts.append(rateItem(cid, topOutcome))
                continue
            seen.add(("unknown", cid))
            receipts.append({"layer": "unknown", "id": cid, "outcome": topOutcome,
                             "recorded": False, "error": NOT_FOUND})

    recorded = sum(1 for row in receipts if row.get("recorded"))
    summary = {
        "recorded": recorded,
        "results": receipts,
        "count": len(receipts),
    }
    if note:
        summary["note"] = str(note)[:1000]

    # 反馈审计留痕（fail-soft：活动账失败不阻断已落库的采纳三态，但必须出声）
    try:
        insert = getattr(store, "insertActivity", None)
        if callable(insert):
            insert(
                "knowledge_result_feedback",
                inputs={
                    "actor": str((user or {}).get("user_id") or ""),
                    "recorded": recorded,
                    "targets": [
                        {"layer": row.get("layer"), "id": row.get("id"),
                         "outcome": row.get("outcome"), "recorded": row.get("recorded")}
                        for row in receipts
                    ],
                    "note": str(note or "")[:1000],
                },
                basis="逐结果反馈写回采纳三态",
                tenantId=str((user or {}).get("tenant_id") or "default"),
            )
    except Exception as exc:  # noqa: BLE001 - 审计失败不吞主结果
        logger.warning("逐结果反馈审计留痕失败: %s", exc)
    return summary
