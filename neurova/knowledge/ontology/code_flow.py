# -*- coding: utf-8 -*-
"""UO-8：本体即代码流程原语（validate 计划 → diff → approve 绑定摘要 → apply）。

把校验、差异、审批、导出串成可跑的 CLI 流程，而不是只给一堆散命令。
本模块提供流程的两枚纯原语，CLI 只做薄壳转交：

- `buildOntologyPlan(store, document, tenantId=...)`：只读。解析源文档
  （原生 Ossie 风格或 Apache Ossie ontology 文档，复用 `ossie.py` /
  `ossie_official.py` 的转换单源）→ 预检 → 对当前实况算新增/变更与影响标注 →
  产出 `planDigest`。摘要 = `sha256(canonicalJson({源 specs, 租户, 当前实况}))`，
  实况或文档任一变动都会使旧摘要失效。
- `applyOntologySource(store, document, approveDigest=..., ...)`：核对摘要与预检，
  不匹配直接拒（零落盘）；匹配则走既有 `OntologyPipeline.run` 整批成版写基线。

不新造写通路：版本推进、变更账、基线快照、回滚点全部沿用 OntologyPipeline。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List

import yaml

from neurova.knowledge.ontology.interop_common import preflightSpecs
from neurova.knowledge.ontology.ossie import ossieDocumentSpecs
from neurova.knowledge.ontology.ossie_official import (
    convertOssieOntologyDocument,
    validateOssieOntologyDocument,
)
from neurova.knowledge.ontology.semver import impactOfDiff

_SOURCE_FORMAT_NATIVE = "ossie_native"
_SOURCE_FORMAT_OSSIE_ONTOLOGY = "ossie_ontology"

#: spec camelCase 字段 → 注册表读面 snake_case 字段（差异比较用）
_SPEC_TO_TERM_FIELD = {
    "kind": "kind",
    "label": "label",
    "definition": "definition",
    "parentTermId": "parent_term_id",
    "domain": "domain_terms",
    "rangeTerms": "range_terms",
    "rangeKinds": "range_kinds",
    "cardinality": "cardinality",
    "disjointWith": "disjoint_with",
    "requiredProps": "required_props",
    "inverseOf": "inverse_of",
    "symmetric": "symmetric",
    "transitive": "transitive",
    "aliases": "aliases",
    "externalIris": "external_iris",
    "datatype": "datatype",
    "deprecated": "deprecated",
    "replacedBy": "replaced_by",
    "identityKeys": "identity_keys",
    "labels": "labels",
    "altLabels": "alt_labels",
    "module": "module",
    "namespace": "namespace",
    "iriBase": "iri_base",
    "version": "version",
    "qualifierSchema": "qualifier_schema",
    "conflictPolicy": "conflict_policy",
}


def _parseSource(document: Any) -> Dict[str, Any]:
    if isinstance(document, str):
        try:
            parsed = yaml.safe_load(document)
        except yaml.YAMLError as exc:
            raise ValueError("源文档 YAML 解析失败: %s" % exc) from exc
    else:
        parsed = document
    if not isinstance(parsed, dict):
        raise ValueError("源文档必须是 YAML/JSON 映射")
    if "semantic_layer" in parsed or str(parsed.get("format") or "").startswith(
            "neurova-ontology-ossie"):
        converted = ossieDocumentSpecs(parsed)
        return {
            "format": _SOURCE_FORMAT_NATIVE,
            "termSpecs": converted["termSpecs"],
            "ruleSpecs": converted["ruleSpecs"],
            "shapeCount": converted.get("shapeCount", 0),
        }
    if "concepts" in parsed:
        report = validateOssieOntologyDocument(parsed)
        if not report["valid"]:
            raise ValueError("Ossie ontology 文档不符合规范: %s"
                             % "; ".join(report["errors"]))
        converted = convertOssieOntologyDocument(parsed)
        return {
            "format": _SOURCE_FORMAT_OSSIE_ONTOLOGY,
            "termSpecs": converted["termSpecs"],
            "ruleSpecs": converted["ruleSpecs"],
            "shapeCount": converted.get("shapeCount", 0),
        }
    raise ValueError(
        "无法识别的源文档格式（支持 neurova-ontology-ossie/1 语义模型文档与 "
        "Apache Ossie ontology 文档）")


def _canonicalJson(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _liveStateFingerprint(store: Any, tenantId: str) -> str:
    from neurova.knowledge.ontology.rule_engine import ForwardChainingEngine
    from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

    terms = OntologyTermRegistry(store).terms(tenantId=tenantId)
    rules = ForwardChainingEngine(store).rules(tenantId=tenantId)
    return hashlib.sha256(
        _canonicalJson({"terms": terms, "rules": rules}).encode("utf-8")
    ).hexdigest()


def _normalizeCompare(value: Any) -> Any:
    if isinstance(value, list):
        return value
    return value


def _termChanges(store: Any, tenantId: str,
                 termSpecs: List[Dict[str, Any]]) -> Dict[str, Any]:
    from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

    registry = OntologyTermRegistry(store)
    current = {str(t.get("term_id")): t for t in registry.terms(tenantId=tenantId)}
    added: List[str] = []
    changed: List[Dict[str, Any]] = []
    changedForImpact: List[Dict[str, Any]] = []
    for spec in termSpecs:
        termId = str(spec.get("termId") or "")
        if not termId:
            continue
        before = current.get(termId)
        if before is None:
            added.append(termId)
            continue
        fields: List[str] = []
        projectedBefore: Dict[str, Any] = {}
        projectedAfter: Dict[str, Any] = {}
        for specKey, termField in _SPEC_TO_TERM_FIELD.items():
            if specKey not in spec or spec.get(specKey) is None:
                continue
            beforeValue = before.get(termField)
            afterValue = spec.get(specKey)
            if _normalizeCompare(beforeValue) != _normalizeCompare(afterValue):
                fields.append(termField)
                projectedBefore[termField] = beforeValue
                projectedAfter[termField] = afterValue
        if fields:
            changed.append({"id": termId, "fields": fields})
            changedForImpact.append({
                "id": termId, "from": projectedBefore, "to": projectedAfter})
    return {"added": sorted(added), "removed": [], "changed": sorted(
        changed, key=lambda item: item["id"]), "changedForImpact": changedForImpact}


def _ruleChanges(store: Any, tenantId: str,
                 ruleSpecs: List[Dict[str, Any]]) -> Dict[str, Any]:
    from neurova.knowledge.ontology.rule_engine import ForwardChainingEngine

    engine = ForwardChainingEngine(store)
    current = {str(r.get("rule_id")): r for r in engine.rules(tenantId=tenantId)}
    added: List[str] = []
    changed: List[Dict[str, Any]] = []
    changedForImpact: List[Dict[str, Any]] = []
    for spec in ruleSpecs:
        ruleId = str(spec.get("ruleId") or "")
        if not ruleId:
            continue
        before = current.get(ruleId)
        if before is None:
            added.append(ruleId)
            continue
        fields: List[str] = []
        beforeBody = list(before.get("body") or [])
        toAuthoring = getattr(engine, "toAuthoringBody", None)
        if callable(toAuthoring):
            try:
                beforeBody = list(toAuthoring(beforeBody))
            except Exception:  # noqa: BLE001
                pass
        pairs = (
            ("headPredicate", "head_predicate", spec.get("headPredicate")),
            ("headSubjectVar", "head_subject_var",
             spec.get("headSubjectVar", before.get("head_subject_var"))),
            ("headObjectConst", "head_object_const",
             spec.get("headObjectConst", before.get("head_object_const") or "")),
            ("materialization", "materialization",
             spec.get("materialization", before.get("materialization") or "observe")),
            ("enabled", "enabled", bool(spec.get("enabled", before.get("enabled", True)))),
            ("version", "version", spec.get("version", before.get("version") or "v1")),
        )
        projectedBefore: Dict[str, Any] = {}
        projectedAfter: Dict[str, Any] = {}
        for _key, termField, afterValue in pairs:
            if before.get(termField) != afterValue:
                fields.append(termField)
                projectedBefore[termField] = before.get(termField)
                projectedAfter[termField] = afterValue
        if beforeBody != list(spec.get("body") or []):
            fields.append("body")
            projectedBefore["body"] = beforeBody
            projectedAfter["body"] = list(spec.get("body") or [])
        if fields:
            changed.append({"id": ruleId, "fields": fields})
            changedForImpact.append({
                "id": ruleId, "from": projectedBefore, "to": projectedAfter})
    return {"added": sorted(added), "removed": [], "changed": sorted(
        changed, key=lambda item: item["id"]), "changedForImpact": changedForImpact}


def buildOntologyPlan(store: Any, document: Any, tenantId: str = "default",
                      agentId: str = "default") -> Dict[str, Any]:
    """只读计划：解析 → 预检 → 新增/变更/影响 → 计划摘要（绑定源与实况）。"""
    tenant = str(tenantId or "default")
    source = _parseSource(document)
    termSpecs = source["termSpecs"]
    ruleSpecs = source["ruleSpecs"]
    preflight = preflightSpecs(store, tenant, termSpecs)
    termChanges = _termChanges(store, tenant, termSpecs)
    ruleChanges = _ruleChanges(store, tenant, ruleSpecs)
    impact = impactOfDiff({
        "terms": {
            "added": termChanges["added"],
            "removed": [],
            "changed": termChanges["changedForImpact"],
        },
        "rules": {
            "added": ruleChanges["added"],
            "removed": [],
            "changed": ruleChanges["changedForImpact"],
        },
    })
    stateFingerprint = _liveStateFingerprint(store, tenant)
    digest = hashlib.sha256(_canonicalJson({
        "tenantId": tenant,
        "agentId": str(agentId or "default"),
        "format": source["format"],
        "termSpecs": termSpecs,
        "ruleSpecs": ruleSpecs,
        "state": stateFingerprint,
    }).encode("utf-8")).hexdigest()
    return {
        "format": source["format"],
        "digest": digest,
        "valid": not preflight,
        "preflight": preflight,
        "terms": len(termSpecs),
        "rules": len(ruleSpecs),
        "shapes": source.get("shapeCount", 0),
        "changes": {
            "terms": {
                "added": termChanges["added"],
                "removed": [],
                "changed": [{k: v for k, v in item.items() if k != "changedForImpact"}
                            for item in termChanges["changed"]],
            },
            "rules": {
                "added": ruleChanges["added"],
                "removed": [],
                "changed": [{k: v for k, v in item.items() if k != "changedForImpact"}
                            for item in ruleChanges["changed"]],
            },
        },
        "impact": impact,
        "tenantId": tenant,
    }


def applyOntologySource(store: Any, document: Any, approveDigest: str,
                        tenantId: str = "default", agentId: str = "default",
                        actor: str = "", reason: str = "",
                        evidenceMode: str = "shadow") -> Dict[str, Any]:
    """按审批摘要应用源文档；摘要不匹配/预检失败一律拒且零落盘。"""
    from neurova.knowledge.ontology.pipeline import OntologyPipeline

    tenant = str(tenantId or "default")
    plan = buildOntologyPlan(store, document, tenantId=tenant, agentId=agentId)
    provided = str(approveDigest or "").strip().lower()
    if provided != plan["digest"]:
        raise ValueError(
            "计划摘要不匹配：审批须绑定最近一次 validate 的摘要（当前摘要 %s）；"
            "请重新 validate 后再审批" % plan["digest"][:16])
    if not plan["valid"]:
        raise ValueError(
            "计划预检未通过，拒绝应用：%s"
            % json.dumps(plan["preflight"], ensure_ascii=False))
    source = _parseSource(document)
    pipeline = OntologyPipeline(store)
    result = pipeline.run(
        agentId=str(agentId or "default"), tenantId=tenant,
        termUpserts=source["termSpecs"], ruleRegistrations=source["ruleSpecs"],
        factCandidates=[], createdBy=str(actor or ""),
        reason=str(reason or ""), evidenceMode=str(evidenceMode or "shadow"),
    )
    result["digest"] = plan["digest"]
    result["format"] = plan["format"]
    return result


def loadSourceDocument(path: str) -> Any:
    """读取 YAML/JSON 源文档文件。"""
    with open(path, "r", encoding="utf-8") as handle:
        text = handle.read()
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ValueError("源文档 YAML 解析失败: %s" % exc) from exc


__all__ = [
    "applyOntologySource",
    "buildOntologyPlan",
    "loadSourceDocument",
]
