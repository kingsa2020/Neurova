# -*- coding: utf-8 -*-
"""O5 原型审批桥：码本候选经**显式审批**才写 ontology 术语。

自动晋升只改候选状态，不自动写本体；本函数是唯一审批落笔点，
写入仍走 `OntologyTermRegistry.register` 的术语校验与租户门。
"""
from __future__ import annotations

from typing import Any, Dict, Mapping

#: 允许审批落笔的术语类别（候选原型只做概念/关系，不造实例）。
APPROVABLE_KINDS = ("concept", "relation")


def approvePrototype(
    registry: Any,
    candidate: Mapping[str, Any],
    *,
    kind: str = "concept",
    approvedBy: str = "",
    definition: str = "",
) -> Dict[str, Any]:
    """候选 → 术语注册回执；类别/标签非法显式拒绝。"""
    label = str(candidate.get("suggestedLabel") or candidate.get("label") or "").strip()
    if not label:
        raise ValueError("suggestedLabel/label 不能为空")
    if kind not in APPROVABLE_KINDS:
        raise ValueError(
            "kind 仅允许 %s，收到 %r" % ("/".join(APPROVABLE_KINDS), kind)
        )
    term = registry.register(
        label,
        kind,
        label=label,
        definition=definition or "codebook prototype",
        version="v1",
        actorId=str(approvedBy or ""),
        reason="原型候选批准：%s" % label,
    ) or {}
    return {
        "status": "approved",
        "termId": str(term.get("termId") or term.get("term_id") or label),
        "kind": kind,
        "approvedBy": str(approvedBy or ""),
        "sourceCode": candidate.get("code"),
        "purity": candidate.get("purity"),
        "support": candidate.get("support"),
    }
