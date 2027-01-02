# -*- coding: utf-8 -*-
"""O5 候选队列（JSONL）：入队、幂等、显式审批/拒绝。

自动晋升只写候选状态；`approveQueuedCandidate` 是唯一 ontology 落笔点，
`rejectQueuedCandidate` 只改队列状态，不写本体。队列可审计、可重放。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence

from neurova.knowledge.ontology.prototype_approval import approvePrototype

DEFAULT_STATUSES = ("auto_promoted", "pending")


def _candidateId(candidate: Mapping[str, Any]) -> str:
    label = str(candidate.get("suggestedLabel") or candidate.get("label") or "").strip()
    raw = "%s|%s" % (candidate.get("code"), label)
    return "proto-" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def loadQueue(path: Any) -> List[Dict[str, Any]]:
    target = Path(path)
    if not target.exists():
        return []
    rows: List[Dict[str, Any]] = []
    for lineNumber, line in enumerate(
        target.read_text(encoding="utf-8").splitlines(), start=1
    ):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError as exc:
            raise ValueError(
                "候选队列第 %s 行不是合法 JSON: %s" % (lineNumber, exc)
            ) from exc
        if not isinstance(row, dict):
            raise ValueError("候选队列第 %s 行不是对象" % lineNumber)
        rows.append(row)
    return rows


def _writeQueue(path: Any, rows: Sequence[Mapping[str, Any]]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(
        "".join(
            json.dumps(dict(row), ensure_ascii=False, sort_keys=True) + "\n"
            for row in rows
        ),
        encoding="utf-8",
    )
    temporary.replace(target)


def enqueueCandidates(
    path: Any,
    candidates: Sequence[Mapping[str, Any]],
    *,
    source: str = "codebook",
    queuedAt: str = "",
) -> List[Dict[str, Any]]:
    """候选入队；同 candidateId 幂等跳过。返回本次新增行。"""
    target = Path(path)
    existing = {str(row.get("candidateId") or "") for row in loadQueue(target)}
    stamp = queuedAt or datetime.now(timezone.utc).isoformat()
    inserted: List[Dict[str, Any]] = []
    for candidate in candidates:
        label = str(
            candidate.get("suggestedLabel") or candidate.get("label") or ""
        ).strip()
        if not label:
            raise ValueError("候选缺 suggestedLabel/label")
        candidateId = _candidateId(candidate)
        if candidateId in existing:
            continue
        status = str(candidate.get("status") or "pending")
        if status not in DEFAULT_STATUSES:
            status = "pending"
        row = {
            "candidateId": candidateId,
            "code": candidate.get("code"),
            "suggestedLabel": label,
            "support": candidate.get("support"),
            "purity": candidate.get("purity"),
            "status": status,
            "source": str(source),
            "queuedAt": stamp,
        }
        memberKeys = [str(key) for key in (candidate.get("memberKeys") or [])
                      if str(key)]
        if memberKeys:
            row["memberKeys"] = memberKeys
        # AJ-3：schema 编辑证据随候选行持久化（缺省兼容旧行；审批回执原样展示）
        rationale = str(candidate.get("rationale") or "").strip()
        if rationale:
            row["rationale"] = rationale
        rawRefs = candidate.get("evidenceRefs")
        if not rawRefs:
            rawRefs = candidate.get("evidence_refs")
        if isinstance(rawRefs, str):
            refs = [rawRefs.strip()] if rawRefs.strip() else []
        elif isinstance(rawRefs, (list, tuple)):
            refs = [str(item).strip() for item in rawRefs if str(item).strip()]
        else:
            refs = []
        if refs:
            row["evidenceRefs"] = refs
        existing.add(candidateId)
        inserted.append(row)
    if inserted:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as handle:
            for row in inserted:
                handle.write(
                    json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n"
                )
    return inserted


def _update(path: Any, candidateId: str, **changes: Any) -> Dict[str, Any]:
    rows = loadQueue(path)
    updated = None
    for row in rows:
        if str(row.get("candidateId") or "") == str(candidateId):
            row.update(changes)
            updated = row
            break
    if updated is None:
        raise ValueError("候选不存在: %s" % candidateId)
    _writeQueue(path, rows)
    return dict(updated)


def approveQueuedCandidate(
    registry: Any,
    path: Any,
    candidateId: str,
    *,
    approvedBy: str = "",
    kind: str = "concept",
    evidenceMode: str = "shadow",
) -> Dict[str, Any]:
    """显式审批：写 ontology 术语并把队列行标 approved。"""
    row = next(
        (item for item in loadQueue(path)
         if str(item.get("candidateId") or "") == str(candidateId)),
        None,
    )
    if row is None:
        raise ValueError("候选不存在: %s" % candidateId)
    if str(row.get("status") or "") == "approved":
        return {**row, "status": "approved"}
    receipt = approvePrototype(
        registry, row, kind=kind, approvedBy=approvedBy,
        evidenceMode=evidenceMode,
    )
    termId = str(receipt.get("termId") or "")
    boundSubjects = 0
    bindErrors: List[Dict[str, str]] = []
    if termId:
        for subjectKey in row.get("memberKeys") or []:
            try:
                registry.assignSubjectType(str(subjectKey), termId)
                boundSubjects += 1
            except Exception as exc:  # noqa: BLE001 - 逐主体记录，不吞审批
                bindErrors.append({
                    "subjectKey": str(subjectKey),
                    "error": str(exc)[:200],
                })
    updated = _update(
        path, candidateId,
        status="approved",
        approvedBy=str(approvedBy or ""),
        approvedAt=datetime.now(timezone.utc).isoformat(),
        kind=kind,
        termId=termId,
        boundSubjects=boundSubjects,
        bindErrors=bindErrors,
    )
    return {
        **updated, **receipt, "candidateId": candidateId,
        "boundSubjects": boundSubjects, "bindErrors": bindErrors,
    }


def approvedPrototypeUsage(
    store: Any, path: Any, *, tenantId: str = "default",
) -> List[Dict[str, Any]]:
    """已批准原型的引用面：主体类型/谓词/客体/规则头各多少（只读）。

    `termId` 以队列批准时落的值优先；旧行没存则用 suggestedLabel（审批桥
    当时以 label 作 term_id）。零引用也如实列出，供人工决定绑定或退役。
    """
    tenant = str(tenantId or "default")
    from neurova.core.tenant_db import TenantConnection
    from neurova.core.tenant_scope import TenantScope, tenantSqlPredicate

    scope = TenantScope(tenant.strip() or "default")
    connection = TenantConnection(store.connection, scope=scope)
    rows: List[Dict[str, Any]] = []
    try:
        for row in loadQueue(path):
            if str(row.get("status") or "") != "approved":
                continue
            termId = str(row.get("termId") or row.get("suggestedLabel") or "")
            if not termId:
                continue
            subjectTypes = connection.fetchOne(
                "SELECT COUNT(*) AS n FROM knowledge_subjects WHERE "
                + tenantSqlPredicate() + " AND type_term_id = :termId",
                {"termId": termId},
            )["n"]
            predicateFacts = connection.fetchOne(
                "SELECT COUNT(*) AS n FROM knowledge_facts WHERE "
                + tenantSqlPredicate() + " AND predicate_term_id = :termId",
                {"termId": termId},
            )["n"]
            objectFacts = connection.fetchOne(
                "SELECT COUNT(*) AS n FROM knowledge_facts WHERE "
                + tenantSqlPredicate() + " AND object_term = :termId",
                {"termId": termId},
            )["n"]
            rules = connection.fetchOne(
                "SELECT COUNT(*) AS n FROM ontology_rules WHERE "
                + tenantSqlPredicate()
                + " AND (head_predicate = :termId OR body_json LIKE :pattern)",
                {"termId": termId, "pattern": f'%"{termId}"%'},
            )["n"]
            rows.append({
                "candidateId": str(row.get("candidateId") or ""),
                "termId": termId,
                "label": str(row.get("suggestedLabel") or ""),
                "subjectTypes": int(subjectTypes),
                "predicateFacts": int(predicateFacts),
                "objectFacts": int(objectFacts),
                "ruleRefs": int(rules),
            })
    finally:
        connection.close()
    return rows


def rejectQueuedCandidate(
    path: Any, candidateId: str, *, rejectedBy: str = ""
) -> Dict[str, Any]:
    """显式拒绝：只改队列状态，不写 ontology。"""
    return _update(
        path, candidateId,
        status="rejected",
        rejectedBy=str(rejectedBy or ""),
        rejectedAt=datetime.now(timezone.utc).isoformat(),
    )
