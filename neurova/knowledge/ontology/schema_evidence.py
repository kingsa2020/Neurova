# -*- coding: utf-8 -*-
"""AJ-3 schema 层编辑证据校验（确定性，零 LLM 硬门；主文档 §5.3）。

给 schema 层提案（术语/规则 upsert、原型候选、schema 建议）的可选字段：
- `rationale`：编辑理由（非空字符串）；
- `evidenceRefs`：证据锚点闭集，每项 `kind:value`：
  - `fact:<fact_id>`  当前事实存在；
  - `term:<term_id>`  本租户术语存在；
  - `rule:<rule_id>`  本租户规则存在；
  - `shape:<shape_id>` 本租户形状存在；
  - `cq:<CQ-xx>`（或裸 `CQ-xx`） CQ 目录内登记。

首期只做锚点存在与格式校验（语义一致性不塞 LLM 硬门）；缺理由/缺引用/
坏引用按 issue 如实报告，由调用方按 off|shadow|enforce 处置（默认 shadow
只记账不拒绝）。与 AJ-2 的 `ontology_change_log` 共用写面：调用方把
per-proposal rationale 作为该条变更的 reason 落账。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

SCHEMA_EVIDENCE_MODES = ("off", "shadow", "enforce")
_REF_KINDS = ("fact", "term", "rule", "shape", "cq")
_CQ_ID_RE = re.compile(r"^CQ-\d+$", re.IGNORECASE)


def extractSchemaEvidence(spec: Mapping[str, Any]) -> Tuple[str, List[str]]:
    """从提案 dict 取 (rationale, evidenceRefs)；兼容 snake_case 字段名。"""
    rationale = str(spec.get("rationale") or "").strip()
    rawRefs = spec.get("evidenceRefs")
    if not rawRefs:
        rawRefs = spec.get("evidence_refs")
    if isinstance(rawRefs, str):
        refs = [rawRefs.strip()] if rawRefs.strip() else []
    elif isinstance(rawRefs, (list, tuple)):
        refs = [str(item).strip() for item in rawRefs if str(item).strip()]
    else:
        refs = []
    return rationale, refs


def _cqCatalogIds() -> set:
    from .cq_matrix import CQ_TRACE_ROWS

    return {str(row.cqId).upper() for row in CQ_TRACE_ROWS}


def validateSchemaEditEvidence(
    store: Any,
    tenantId: str,
    entries: Sequence[Mapping[str, Any]],
    *,
    registry: Any = None,
    engine: Any = None,
    shapes: Any = None,
) -> Dict[str, Any]:
    """逐提案确定性校验；返回 {items, summary, verdict}，不修改任何状态。"""
    tenant = str(tenantId or "default")
    lazy = {"registry": registry, "engine": engine, "shapes": shapes}
    cqIds: Optional[set] = None

    def _dependency(kind: str) -> Any:
        if lazy[kind] is None:
            if kind == "registry":
                from .term_registry import OntologyTermRegistry

                lazy[kind] = OntologyTermRegistry(store)
            elif kind == "engine":
                from .rule_engine import ForwardChainingEngine

                lazy[kind] = ForwardChainingEngine(store)
            elif kind == "shapes":
                from .shapes import ShapeRegistry

                lazy[kind] = ShapeRegistry(store)
        return lazy[kind]

    items: List[Dict[str, Any]] = []
    for index, rawEntry in enumerate(entries or []):
        entry = rawEntry if isinstance(rawEntry, Mapping) else {}
        rationale, refs = extractSchemaEvidence(entry)
        issues: List[Dict[str, Any]] = []
        if not rationale:
            issues.append({"code": "missing_rationale",
                           "message": "编辑缺 rationale 理由"})
        if not refs:
            issues.append({"code": "missing_evidence_refs",
                           "message": "编辑缺 evidenceRefs 证据引用"})
        resolved: List[Dict[str, str]] = []
        for ref in refs:
            if ":" in ref:
                kind, value = ref.split(":", 1)
                kind = kind.strip().lower()
                value = value.strip()
            elif _CQ_ID_RE.match(ref):
                kind, value = "cq", ref.upper()
            else:
                issues.append({"code": "invalid_ref", "ref": ref,
                               "message": "证据引用须为 kind:value（或 CQ-xx）"})
                continue
            if kind not in _REF_KINDS:
                issues.append({
                    "code": "unsupported_ref", "ref": ref,
                    "message": "不支持的证据引用（闭集: fact/term/rule/shape/cq）"})
                continue
            if not value:
                issues.append({"code": "invalid_ref", "ref": ref,
                               "message": "证据引用缺值"})
                continue
            try:
                if kind == "fact":
                    ok = store is not None and store.fact(value) is not None
                elif kind == "term":
                    ok = _dependency("registry").term(value, tenantId=tenant) is not None
                elif kind == "rule":
                    ok = _dependency("engine").rule(value, tenantId=tenant) is not None
                elif kind == "shape":
                    ok = _dependency("shapes").get(value, tenantId=tenant) is not None
                else:  # cq
                    if cqIds is None:
                        cqIds = _cqCatalogIds()
                    ok = value.upper() in cqIds
            except Exception as exc:  # noqa: BLE001 - 校验依赖故障显式记 issue，不吞
                issues.append({"code": "ref_check_error", "ref": ref,
                               "message": "证据引用校验失败：%s" % exc})
                continue
            if ok:
                resolved.append({"ref": ref, "kind": kind, "value": value})
            else:
                issues.append({"code": "missing_ref", "ref": ref, "kind": kind,
                               "value": value,
                               "message": "证据引用在库中不存在：%s" % ref})
        items.append({
            "index": index,
            "targetType": str(entry.get("targetType") or entry.get("target_type") or ""),
            "targetId": str(entry.get("targetId") or entry.get("target_id") or ""),
            "rationale": rationale,
            "rationalePresent": bool(rationale),
            "evidenceRefs": refs,
            "resolvedRefs": resolved,
            "issues": issues,
            "verdict": "fail" if issues else "pass",
        })

    summary = {
        "total": len(items),
        "pass": sum(1 for item in items if item["verdict"] == "pass"),
        "fail": sum(1 for item in items if item["verdict"] == "fail"),
        "missingRationale": sum(
            1 for item in items
            if any(issue["code"] == "missing_rationale" for issue in item["issues"])),
        "missingEvidenceRefs": sum(
            1 for item in items
            if any(issue["code"] == "missing_evidence_refs" for issue in item["issues"])),
        "invalidRefs": sum(
            1 for item in items for issue in item["issues"]
            if issue["code"] in ("invalid_ref", "missing_ref")),
        "unsupportedRefs": sum(
            1 for item in items for issue in item["issues"]
            if issue["code"] == "unsupported_ref"),
    }
    return {
        "items": items,
        "summary": summary,
        "verdict": "fail" if any(item["verdict"] == "fail" for item in items)
        else "pass",
    }


__all__ = ["SCHEMA_EVIDENCE_MODES", "extractSchemaEvidence",
           "validateSchemaEditEvidence"]
