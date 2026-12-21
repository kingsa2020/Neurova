# -*- coding: utf-8 -*-
"""UO-8：互操作格式层共享件——术语载荷、流水线 spec 映射、预检与拓扑排序。

Ossie（原生风格与 Apache Ossie ontology）与 OKF 三种格式都要做同一件事：
把注册表术语声明无损地放进格式负载，再从负载还原成 `OntologyPipeline` 的
`termUpserts` spec。字段映射与预检只在这里写一份（修复教义第 6 条）。

快照字段用 snake_case（与 `OntologyTermRegistry.term()` 返回键同名），
spec 字段用 camelCase（与 `PipelineTermUpsert` / `declarePartial` 参数同名）。
"""

from __future__ import annotations

from typing import Any, Dict, List

#: 进互操作负载的术语声明字段（读面 snake_case）
TERM_PAYLOAD_FIELDS = (
    "term_id", "kind", "label", "definition", "aliases", "parent_term_id",
    "domain_terms", "range_terms", "range_kinds", "cardinality",
    "disjoint_with", "required_props", "inverse_of", "symmetric", "transitive",
    "external_iris", "datatype", "deprecated", "replaced_by", "identity_keys",
    "labels", "alt_labels", "module", "namespace", "iri_base", "version",
    "qualifier_schema", "conflict_policy",
)

#: snake_case → declarePartial 参数名；同名字段不列（termId/label/version/...）
_SNAKE_TO_SPEC = {
    "term_id": "termId",
    "parent_term_id": "parentTermId",
    "domain_terms": "domain",
    "range_terms": "rangeTerms",
    "range_kinds": "rangeKinds",
    "disjoint_with": "disjointWith",
    "required_props": "requiredProps",
    "inverse_of": "inverseOf",
    "external_iris": "externalIris",
    "replaced_by": "replacedBy",
    "identity_keys": "identityKeys",
    "alt_labels": "altLabels",
    "iri_base": "iriBase",
    "qualifier_schema": "qualifierSchema",
    "conflict_policy": "conflictPolicy",
}


def termPayload(term: Dict[str, Any]) -> Dict[str, Any]:
    """术语行 → 可序列化负载（全字段，空容器保留；None 字段省略）。"""
    payload: Dict[str, Any] = {}
    for field in TERM_PAYLOAD_FIELDS:
        value = term.get(field)
        if value is None:
            continue
        payload[field] = value
    return payload


def specFromPayload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """互操作负载 → `declarePartial` spec（未知键忽略，不造新字段）。"""
    spec: Dict[str, Any] = {}
    for key, value in (payload or {}).items():
        if key not in TERM_PAYLOAD_FIELDS:
            continue
        target = _SNAKE_TO_SPEC.get(key, key)
        spec[target] = value
    return spec


def preflightSpecs(store: Any, tenantId: str,
                   termSpecs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """只读预检（与原生 Ossie 导入同一判据）：kind 翻转与悬空父类。

    父类允许在同批引入（`known` 含本批全部 termId）；已有租户登记以注册表为准。
    """
    from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

    registry = OntologyTermRegistry(store)
    known = {str(t.get("term_id")) for t in registry.terms(tenantId=tenantId)}
    known |= {str(spec.get("termId") or "") for spec in termSpecs}
    findings: List[Dict[str, Any]] = []
    for spec in termSpecs:
        termId = str(spec.get("termId") or "")
        existing = registry.term(termId, tenantId=tenantId)
        if existing is not None and str(existing.get("kind")) != str(spec.get("kind")):
            findings.append({
                "term_id": termId,
                "finding": "kind 翻转（%s→%s）不允许，跳过该条"
                           % (existing.get("kind"), spec.get("kind")),
            })
        parent = spec.get("parentTermId")
        if parent and parent not in known and registry.term(parent, tenantId=tenantId) is None:
            findings.append({"term_id": termId, "finding": "父类 %s 未登记" % parent})
    return findings


def orderSpecsForApply(termSpecs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """父类先于子类（同层按 termId 稳定排序）；环不吞，留给 register 拒。"""
    remaining = {str(spec.get("termId") or ""): spec for spec in termSpecs}
    ordered: List[Dict[str, Any]] = []
    emitted: set = set()
    pending = {key: spec for key, spec in remaining.items()}
    while pending:
        progressed = False
        for termId in sorted(pending):
            spec = pending[termId]
            parent = str(spec.get("parentTermId") or "")
            if parent and parent in pending and parent != termId:
                continue
            ordered.append(spec)
            emitted.add(termId)
            del pending[termId]
            progressed = True
        if not progressed:
            # 有环：按 termId 顺序吐出，register 的父子环判定会显式拒绝
            for termId in sorted(pending):
                ordered.append(pending[termId])
            break
    return ordered


__all__ = [
    "TERM_PAYLOAD_FIELDS",
    "orderSpecsForApply",
    "preflightSpecs",
    "specFromPayload",
    "termPayload",
]
