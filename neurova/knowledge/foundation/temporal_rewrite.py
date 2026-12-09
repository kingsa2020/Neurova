# -*- coding: utf-8 -*-
"""AH-12：时序改写查询面（D-26 三态、触发词、历史锚点发现）。

查询里出现“改到/调整为/原计划/改期”等变更标记时，才去历史事实里找
“这条话题此前说的是谁”；未触发时行为逐位不变。只做历史锚点发现，
事实值仍由既有当前读面选择，不另造第二套读路。
"""

from __future__ import annotations

import os
import re
import time
from typing import Any, Dict, List, Optional

from neurova.core.tenant_scope import requireTenant, tenant_sql_where

ENV_TEMPORAL_REWRITE = "NEUROVA_ONTOLOGY_TEMPORAL_REWRITE"
_MODES = ("off", "shadow", "on")
_HIGH = ("改到", "调整为", "原计划", "改期")
_LOW = ("之前", "以前", "旧", "曾经", "过去")
_CHANGE = ("变更", "改成", "改到", "调整为", "现在", "原来")


def temporalRewriteMode() -> str:
    """D-26 现值形读数：off|shadow|on；unset/非法回落默认 on（2026-12-09 翻）。"""
    raw = str(os.environ.get(ENV_TEMPORAL_REWRITE) or "").strip().lower()
    return raw if raw in _MODES else "on"


def shouldRewrite(query: str) -> bool:
    """高精度词直接触发；低精度词必须与变更标记共现。"""
    text = str(query or "")
    if any(word in text for word in _HIGH):
        return True
    return any(word in text for word in _LOW) and any(word in text for word in _CHANGE)


def _grams(text: str) -> set:
    out = set()
    for chunk in re.findall(r"[A-Za-z0-9]+|[\u4e00-\u9fff]+", str(text or "")):
        if len(chunk) == 1:
            continue
        if re.match(r"[A-Za-z0-9]+", chunk):
            out.add(chunk.casefold())
            continue
        out.update(chunk[i:i + 2] for i in range(len(chunk) - 1))
    return out


def historicalAnchors(store: Any, query: str, *, tenantId: str,
                      agentId: Optional[str] = None,
                      limit: int = 3) -> List[str]:
    """从历史事实里找与查询共享词元的主体（D-26 触发时才被调用）。"""
    tenant = requireTenant(tenantId)
    if not shouldRewrite(query):
        return []
    grams = _grams(query)
    if not grams:
        return []
    clause, params = store.historicalFactWhere("f")
    tenantClause, tenantParams = tenant_sql_where(tenant, alias="f")
    sql = ("SELECT f.subject_key, f.content FROM knowledge_facts f"
           " JOIN knowledge_subjects s ON s.subject_key = f.subject_key"
           " WHERE %s AND %s AND f.record_kind = 'triple'"
           " AND s.status = 'active'" % (clause, tenantClause))
    qparams: List[Any] = [*params, *tenantParams]
    if agentId:
        sql += " AND f.agent_id = ?"
        qparams.append(str(agentId))
    sql += " ORDER BY f.valid_from DESC, f.rowid DESC LIMIT 200"
    with store._lock:
        rows = store._conn.execute(sql, qparams).fetchall()
    scored = []
    for row in rows:
        content = str(row["content"] or "")
        score = len(grams & _grams(content))
        if score:
            scored.append((score, str(row["subject_key"])))
    scored.sort(key=lambda item: (-item[0], item[1]))
    keys: List[str] = []
    for _score, key in scored:
        if key not in keys:
            keys.append(key)
        if len(keys) >= max(1, int(limit)):
            break
    return keys


def _vectorHistoricalAnchors(vectorIndex: Any, query: str, *, tenantId: str,
                             agentId: Optional[str], limit: int) -> List[str]:
    """第三集合（AH-12 P1）检索历史主体；阈值与语义腿单一事实源共用。"""
    from .ontology_vector_index import COLLECTION_HISTORICAL
    from .subject_recall import SEMANTIC_THRESHOLD

    hits = vectorIndex.search(query, tenantId, agentId,
                              limit=max(1, int(limit)),
                              collection=COLLECTION_HISTORICAL)
    keys: List[str] = []
    for hit in hits or []:
        if float(hit.get("score") or 0.0) < SEMANTIC_THRESHOLD:
            continue
        key = str(hit.get("subject_key") or "")
        if key and key not in keys:
            keys.append(key)
        if len(keys) >= max(1, int(limit)):
            break
    return keys


def resolveHistoricalAnchors(store: Any, query: str, *, tenantId: str,
                             agentId: Optional[str] = None,
                             limit: int = 3,
                             vectorIndex: Any = None) -> Dict[str, Any]:
    """执行一次历史锚点发现并返回读数（供解析器写指标）。

    `vectorIndex` 注入时先走历史向量集合；未命中/失败回落 SQL 历史扫描。
    `path` 记录实际生效的路径（vector|sql|none），不把"建了集合没用上"算成命中。
    """
    started = time.monotonic()
    triggered = shouldRewrite(query)
    keys: List[str] = []
    path = "none"
    if triggered and vectorIndex is not None:
        try:
            keys = _vectorHistoricalAnchors(
                vectorIndex, query, tenantId=tenantId,
                agentId=agentId, limit=limit)
            if keys:
                path = "vector"
        except Exception:  # noqa: BLE001 - 向量腿失败回落 SQL，历史锚点不丢
            keys = []
    if triggered and not keys:
        keys = historicalAnchors(store, query, tenantId=tenantId,
                                 agentId=agentId, limit=limit)
        path = "sql" if keys else "none"
    return {"anchors": keys, "historicalHits": len(keys),
            "latencyMs": (time.monotonic() - started) * 1000.0,
            "triggered": triggered, "path": path}
