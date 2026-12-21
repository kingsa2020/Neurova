# -*- coding: utf-8 -*-
"""UO-8：Apache Ossie (incubating) Ontology 文档兼容层。

公开规范（研究参考，仅作背景，不是事实源）：
- `apache/ossie` 的 ontology 规范（`ontology/ontology.md`、`ontology/ontology.json`），
  当前开发版 `0.3.0.dev0`。文档形状：顶层 `version` / `name` / `concepts`
  （必填）+ `description` / `prefixes` / `annotations` 等；concept 必填 `name` 与
  `type`（`EntityType` / `ValueType`）；relationship 必填 `name` 与 `verbalizes`，
  `roles[].concept` 引用已声明概念或内建概念，`multiplicity` 取
  `ManyToOne` / `OneToOne`；`annotations` 是规范允许的开放集合。

本仓映射（单一事实源在 `interop_common.py`）：

- `concept` 术语 → `EntityType` 概念；
- `property` 术语 → `ValueType` 概念，`extends` 按 datatype 映射内建值类型；
- `relation` 术语 → 挂在首个定义域概念下的 relationship，值域进 `roles`；
- 本仓全部声明字段（含 `definition` / `aliases` / `cardinality` / `inverse_of` /
  多语言标签等）进 `annotations.neurova`——规范允许的扩展窗，导入时无损还原；
- 规则随顶层 `annotations.neurova.rules` 携带（导入还原）；形状只随附导出，
  导入不执行（inert，职责仍归 shapes 注册表与显式审批）。

诚实边界：这是按公开规范形状实现的**兼容层**（转换 + 校验 + 往返契约测试），
不声称已通过 Apache Ossie 官方合规测试；规范处于 `0.3.0.dev0` 开发版，升级
spec 版本时本模块的 `OSSIE_ONTOLOGY_SPEC_VERSION` 必须跟随并重跑契约测试。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

import yaml

from neurova.knowledge.ontology.interop_common import (
    orderSpecsForApply,
    preflightSpecs,
    specFromPayload,
    termPayload,
)
from neurova.knowledge.ontology.term_registry import (
    NAMESPACE_REGISTRY,
    OntologyTermRegistry,
)
from neurova.knowledge.ontology.turtle import NAMESPACE as PUBLIC_NAMESPACE

OSSIE_ONTOLOGY_SPEC_VERSION = "0.3.0.dev0"
OSSIE_DOCUMENT_KIND = "ossie_ontology"

_BUILTIN_CONCEPTS = frozenset({
    "Any", "Boolean", "Date", "DateTime", "Decimal", "Float", "Integer",
    "String",
})
_BUILTIN_VALUE_TYPES = frozenset({
    "Boolean", "Date", "DateTime", "Decimal", "Float", "Integer", "String",
})
_VALUE_TYPE_TO_DATATYPE = {
    "Boolean": "boolean",
    "Date": "date",
    "DateTime": "date",
    "Decimal": "number",
    "Float": "number",
    "Integer": "number",
    "String": "text",
}
_DATATYPE_TO_VALUE_TYPE = {
    "boolean": "Boolean",
    "date": "Date",
    "number": "Decimal",
    "text": "String",
    "url": "String",
}

_ALLOWED_TOP = frozenset({
    "version", "name", "description", "ai_context", "requires", "concepts",
    "ontology_mappings", "annotations", "prefixes",
})
_ALLOWED_CONCEPT = frozenset({
    "name", "type", "description", "extends", "derived_by", "identify_by",
    "requires", "relationships", "annotations", "iri",
})
_ALLOWED_RELATIONSHIP = frozenset({
    "name", "description", "roles", "multiplicity", "derived_by", "requires",
    "verbalizes", "annotations", "iri",
})
_ALLOWED_ROLE = frozenset({"concept", "name", "annotations"})
_CONCEPT_TYPES = ("EntityType", "ValueType")
_MULTIPLICITIES = ("ManyToOne", "OneToOne")


class OssieOntologyValidationError(ValueError):
    """官方 Ossie ontology 文档不符合公开规范形状（显式点名，不静默）。"""


def _qname(term: Dict[str, Any]) -> str:
    prefix = str(term.get("namespace") or "") or "kbg"
    return "%s:%s" % (prefix, term.get("term_id"))


def _safeName(text: str, fallback: str = "default") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]", "_", str(text or ""))
    return cleaned or fallback


def _verbalize(containerTerm: Optional[Dict[str, Any]], containerName: str,
               relation: Dict[str, Any], roles: List[Dict[str, str]],
               termsById: Dict[str, Dict[str, Any]]) -> List[str]:
    containerLabel = str((containerTerm or {}).get("label") or containerName)
    relationLabel = str(relation.get("label") or relation.get("term_id") or "")
    roleLabels = []
    for role in roles:
        roleTerm = termsById.get(role.get("concept") or "")
        roleLabels.append(str((roleTerm or {}).get("label") or role.get("concept") or ""))
    parts = [containerLabel, relationLabel] + roleLabels
    text = " ".join(part for part in parts if part).strip()
    return [text or str(relation.get("term_id") or "relation")]


def _ruleRow(engine: Any, row: Dict[str, Any]) -> Dict[str, Any]:
    body = list(row.get("body") or [])
    toAuthoring = getattr(engine, "toAuthoringBody", None)
    if callable(toAuthoring):
        try:
            body = list(toAuthoring(body))
        except Exception:  # noqa: BLE001 - 已是 authoring 形时保持原样
            pass
    return {
        "rule_id": str(row.get("rule_id") or ""),
        "head_predicate": str(row.get("head_predicate") or ""),
        "head_subject_var": str(row.get("head_subject_var") or "X"),
        "head_object_const": str(row.get("head_object_const") or ""),
        "body": body,
        "negated_predicates": list(row.get("negated_predicates") or []),
        "materialization": str(row.get("materialization") or "observe"),
        "enabled": bool(row.get("enabled", True)),
        "version": str(row.get("version") or "v1"),
    }


def _shapeRow(shape: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "shape_id": str(shape.get("shape_id") or ""),
        "target_kind": str(shape.get("target_kind") or ""),
        "target_term_id": str(shape.get("target_term_id") or ""),
        "path": dict(shape.get("path") or {}),
        "constraint_kind": str(shape.get("constraint_kind") or ""),
        "constraint": dict(shape.get("constraint") or {}),
        "severity": str(shape.get("severity") or ""),
        "message": str(shape.get("message") or ""),
        "enabled": bool(shape.get("enabled", True)),
        "version": str(shape.get("version") or "v1"),
    }


def exportOssieOntology(store: Any, tenantId: str = "default",
                        name: str = "", description: str = "") -> Dict[str, Any]:
    """本体 → Apache Ossie ontology 文档（dict；YAML 序列化由消费方做）。

    确定性：全部排序固定，无时间戳/随机量；同一库两次导出逐字一致。
    """
    from neurova.knowledge.ontology.rule_engine import ForwardChainingEngine
    from neurova.knowledge.ontology.shapes import ShapeRegistry

    tenant = str(tenantId or "default")
    registry = OntologyTermRegistry(store)
    engine = ForwardChainingEngine(store)
    terms = registry.terms(tenantId=tenant)
    termsById = {str(t.get("term_id")): t for t in terms}

    conceptRows: List[Dict[str, Any]] = []
    declaredConceptNames = {
        tid for tid, term in termsById.items() if term.get("kind") in ("concept", "property")
    }
    for term in terms:
        kind = str(term.get("kind") or "")
        if kind not in ("concept", "property"):
            continue
        payload = termPayload(term)
        row: Dict[str, Any] = {
            "name": str(term.get("term_id") or ""),
            "annotations": {"neurova": payload},
            "iri": _qname(term),
        }
        if kind == "concept":
            row["type"] = "EntityType"
            parent = str(term.get("parent_term_id") or "")
            if parent and parent in termsById and termsById[parent].get("kind") == "concept":
                row["extends"] = [parent]
        else:
            row["type"] = "ValueType"
            row["extends"] = [_DATATYPE_TO_VALUE_TYPE.get(
                str(term.get("datatype") or ""), "String")]
        definition = str(term.get("definition") or "")
        if definition:
            row["description"] = definition
        conceptRows.append(row)

    contributions: Dict[str, List[Dict[str, Any]]] = {}
    syntheticName: Optional[str] = None
    for term in terms:
        if str(term.get("kind") or "") != "relation":
            continue
        payload = termPayload(term)
        domains = [str(d) for d in (term.get("domain_terms") or [])]
        container = next(
            (d for d in domains
             if d in termsById and termsById[d].get("kind") == "concept"),
            None,
        )
        if container is None:
            if syntheticName is None:
                candidate = "NeurovaRelationHost"
                while candidate in termsById or candidate in declaredConceptNames:
                    candidate += "_"
                syntheticName = candidate
                declaredConceptNames.add(syntheticName)
                conceptRows.append({
                    "name": syntheticName,
                    "type": "EntityType",
                    "description": "承载未声明定义域的关系",
                    "annotations": {"neurova": {"synthetic": True}},
                })
            container = syntheticName

        roles: List[Dict[str, str]] = []
        for rangeId in term.get("range_terms") or []:
            rangeId = str(rangeId or "")
            if rangeId and (rangeId in declaredConceptNames or rangeId in _BUILTIN_CONCEPTS):
                roles.append({"concept": rangeId})
        relationship: Dict[str, Any] = {
            "name": str(term.get("term_id") or ""),
            "verbalizes": _verbalize(termsById.get(container), container, term,
                                     roles, termsById),
            "annotations": {"neurova": payload},
            "iri": _qname(term),
        }
        definition = str(term.get("definition") or "")
        if definition:
            relationship["description"] = definition
        if roles:
            relationship["roles"] = roles
        cardinality = term.get("cardinality")
        if cardinality == 1:
            relationship["multiplicity"] = (
                "OneToOne" if bool(term.get("symmetric")) else "ManyToOne")
        contributions.setdefault(container, []).append(relationship)

    for row in conceptRows:
        rels = contributions.get(row["name"])
        if rels:
            row["relationships"] = sorted(rels, key=lambda item: item["name"])
    conceptRows.sort(key=lambda row: row["name"])

    prefixes: Dict[str, str] = {"kbg": PUBLIC_NAMESPACE}
    for prefix in sorted(NAMESPACE_REGISTRY):
        prefixes[prefix] = NAMESPACE_REGISTRY[prefix]

    rulesPayload = [_ruleRow(engine, row) for row in engine.rules(tenantId=tenant)]
    shapesPayload = [_shapeRow(row) for row in ShapeRegistry(store).list(tenantId=tenant)]
    return {
        "version": OSSIE_ONTOLOGY_SPEC_VERSION,
        "name": str(name or "").strip() or "neurova_ontology_%s" % _safeName(tenant),
        "description": str(description or "").strip()
                       or "Neurova ontology export for tenant %s" % tenant,
        "prefixes": prefixes,
        "concepts": conceptRows,
        "annotations": {
            "neurova": {
                "tenantId": tenant,
                "rules": rulesPayload,
                "shapes": shapesPayload,
            },
        },
    }


def _isNonEmptyString(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _checkStringList(value: Any, where: str, errors: List[str],
                     allowEmpty: bool = True) -> None:
    if value is None:
        return
    if not isinstance(value, list):
        errors.append("%s 必须是列表" % where)
        return
    if not allowEmpty and not value:
        errors.append("%s 不能为空列表" % where)
    for index, item in enumerate(value):
        if not _isNonEmptyString(item):
            errors.append("%s[%d] 必须是非空字符串" % (where, index))


def _validateConcepts(document: Dict[str, Any], errors: List[str]) -> None:
    concepts = document.get("concepts")
    if not isinstance(concepts, list) or not concepts:
        errors.append("concepts 必须是非空列表")
        return
    declared: set = set()
    for concept in concepts:
        name = concept.get("name") if isinstance(concept, dict) else None
        name = name if _isNonEmptyString(name) else None
        if name is not None:
            if name in declared:
                errors.append("concepts.name 重复: %s" % name)
            declared.add(name)

    for ci, concept in enumerate(concepts):
        where = "concepts[%d]" % ci
        if not isinstance(concept, dict):
            errors.append("%s 必须是对象" % where)
            continue
        unknown = set(concept) - _ALLOWED_CONCEPT
        if unknown:
            errors.append("%s 未知字段: %s" % (where, sorted(unknown)))
        name = concept.get("name")
        if not _isNonEmptyString(name):
            errors.append("%s.name 必须是非空字符串" % where)
        conceptType = concept.get("type")
        if conceptType not in _CONCEPT_TYPES:
            errors.append("%s.type 必须是 %s，收到 %r"
                          % (where, "/".join(_CONCEPT_TYPES), conceptType))
        if "description" in concept and not isinstance(concept.get("description"), str):
            errors.append("%s.description 必须是字符串" % where)
        if "annotations" in concept and not isinstance(concept.get("annotations"), dict):
            errors.append("%s.annotations 必须是对象" % where)
        if "iri" in concept and not _isNonEmptyString(concept.get("iri")):
            errors.append("%s.iri 必须是非空字符串" % where)
        _checkStringList(concept.get("extends"), "%s.extends" % where, errors)
        _checkStringList(concept.get("derived_by"), "%s.derived_by" % where, errors)
        _checkStringList(concept.get("identify_by"), "%s.identify_by" % where, errors)
        _checkStringList(concept.get("requires"), "%s.requires" % where, errors)
        if conceptType == "ValueType":
            extends = concept.get("extends") or []
            if not any(ext in _BUILTIN_VALUE_TYPES for ext in extends):
                errors.append("%s ValueType 必须 extends 内建值类型之一" % where)
        relationships = concept.get("relationships")
        if relationships is None:
            continue
        if not isinstance(relationships, list):
            errors.append("%s.relationships 必须是列表" % where)
            continue
        for ri, rel in enumerate(relationships):
            rwhere = "%s.relationships[%d]" % (where, ri)
            if not isinstance(rel, dict):
                errors.append("%s 必须是对象" % rwhere)
                continue
            runknown = set(rel) - _ALLOWED_RELATIONSHIP
            if runknown:
                errors.append("%s 未知字段: %s" % (rwhere, sorted(runknown)))
            if not _isNonEmptyString(rel.get("name")):
                errors.append("%s.name 必须是非空字符串" % rwhere)
            if "description" in rel and not isinstance(rel.get("description"), str):
                errors.append("%s.description 必须是字符串" % rwhere)
            if "annotations" in rel and not isinstance(rel.get("annotations"), dict):
                errors.append("%s.annotations 必须是对象" % rwhere)
            if "iri" in rel and not _isNonEmptyString(rel.get("iri")):
                errors.append("%s.iri 必须是非空字符串" % rwhere)
            verbalizes = rel.get("verbalizes")
            if not isinstance(verbalizes, list) or not verbalizes:
                errors.append("%s.verbalizes 必须是非空列表" % rwhere)
            else:
                _checkStringList(verbalizes, "%s.verbalizes" % rwhere, errors,
                                 allowEmpty=False)
            if "multiplicity" in rel and rel.get("multiplicity") not in _MULTIPLICITIES:
                errors.append("%s.multiplicity 必须是 %s，收到 %r"
                              % (rwhere, "/".join(_MULTIPLICITIES),
                                 rel.get("multiplicity")))
            _checkStringList(rel.get("derived_by"), "%s.derived_by" % rwhere, errors)
            _checkStringList(rel.get("requires"), "%s.requires" % rwhere, errors)
            roles = rel.get("roles")
            if roles is None:
                continue
            if not isinstance(roles, list):
                errors.append("%s.roles 必须是列表" % rwhere)
                continue
            for rolei, role in enumerate(roles):
                roleWhere = "%s.roles[%d]" % (rwhere, rolei)
                if not isinstance(role, dict):
                    errors.append("%s 必须是对象" % roleWhere)
                    continue
                runknownRole = set(role) - _ALLOWED_ROLE
                if runknownRole:
                    errors.append("%s 未知字段: %s" % (roleWhere, sorted(runknownRole)))
                ref = role.get("concept")
                if not _isNonEmptyString(ref):
                    errors.append("%s.concept 必须是非空字符串" % roleWhere)
                elif ref not in declared and ref not in _BUILTIN_CONCEPTS:
                    errors.append("%s.concept 引用未声明概念: %s" % (roleWhere, ref))


def validateOssieOntologyDocument(document: Any) -> Dict[str, Any]:
    """规范形状校验（结构/闭集/必填/引用）；返回 `{valid, errors, ...}`。"""
    errors: List[str] = []
    if isinstance(document, str):
        try:
            document = yaml.safe_load(document)
        except yaml.YAMLError as exc:
            return {"valid": False, "errors": ["YAML 解析失败: %s" % exc],
                    "documentKind": OSSIE_DOCUMENT_KIND,
                    "specVersion": OSSIE_ONTOLOGY_SPEC_VERSION}
    if not isinstance(document, dict):
        return {"valid": False, "errors": ["文档必须是映射对象"],
                "documentKind": OSSIE_DOCUMENT_KIND,
                "specVersion": OSSIE_ONTOLOGY_SPEC_VERSION}
    unknownTop = set(document) - _ALLOWED_TOP
    if unknownTop:
        errors.append("顶层未知字段: %s" % sorted(unknownTop))
    if document.get("version") != OSSIE_ONTOLOGY_SPEC_VERSION:
        errors.append("version 必须是 %s，收到 %r"
                      % (OSSIE_ONTOLOGY_SPEC_VERSION, document.get("version")))
    if not _isNonEmptyString(document.get("name")):
        errors.append("name 必须是非空字符串")
    if "description" in document and not isinstance(document.get("description"), str):
        errors.append("description 必须是字符串")
    if "annotations" in document and not isinstance(document.get("annotations"), dict):
        errors.append("annotations 必须是对象")
    prefixes = document.get("prefixes")
    if prefixes is not None:
        if not isinstance(prefixes, dict):
            errors.append("prefixes 必须是对象")
        else:
            for prefix, target in prefixes.items():
                if not _isNonEmptyString(prefix) or not _isNonEmptyString(target):
                    errors.append("prefixes 的键值必须是非空字符串")
    _checkStringList(document.get("requires"), "requires", errors)
    _validateConcepts(document, errors)
    return {
        "valid": not errors,
        "errors": errors,
        "documentKind": OSSIE_DOCUMENT_KIND,
        "specVersion": OSSIE_ONTOLOGY_SPEC_VERSION,
    }


def convertOssieOntologyDocument(document: Any) -> Dict[str, Any]:
    """官方 Ossie ontology 文档 → 流水线 spec 与预检输入（纯转换，零落库）。"""
    report = validateOssieOntologyDocument(document)
    if not report["valid"]:
        raise OssieOntologyValidationError(
            "Ossie ontology 文档不符合规范: %s" % "; ".join(report["errors"]))
    parsed = document
    if isinstance(parsed, str):
        parsed = yaml.safe_load(parsed) or {}

    termSpecs: List[Dict[str, Any]] = []
    nameToTermId: Dict[str, str] = {}
    seenIds: set = set()

    def _neurova(entry: Dict[str, Any]) -> Dict[str, Any]:
        annotations = entry.get("annotations")
        if isinstance(annotations, dict) and isinstance(annotations.get("neurova"), dict):
            return dict(annotations["neurova"])
        return {}

    for concept in parsed.get("concepts") or []:
        payload = _neurova(concept)
        if payload.get("synthetic"):
            continue
        name = str(concept.get("name") or "").strip()
        entityType = str(concept.get("type") or "")
        termId = str(payload.get("term_id") or payload.get("termId") or name)
        kind = str(payload.get("kind")
                   or ("concept" if entityType == "EntityType" else "property"))
        if kind not in ("concept", "property", "relation"):
            kind = "concept" if entityType == "EntityType" else "property"
        spec = specFromPayload(payload)
        spec["termId"] = termId
        spec["kind"] = kind
        spec["label"] = str(payload.get("label") or name)
        spec["definition"] = str(concept.get("description")
                                 or payload.get("definition") or "")
        extends = [str(item) for item in (concept.get("extends") or [])]
        customExtends = [item for item in extends if item not in _BUILTIN_CONCEPTS]
        if kind == "concept" and customExtends and not spec.get("parentTermId"):
            spec["parentTermId"] = customExtends[0]
        if kind == "property" and not spec.get("datatype"):
            for ext in extends:
                if ext in _VALUE_TYPE_TO_DATATYPE:
                    spec["datatype"] = _VALUE_TYPE_TO_DATATYPE[ext]
                    break
        iri = str(concept.get("iri") or "")
        if not spec.get("namespace") and ":" in iri and not iri.startswith("http"):
            prefix = iri.split(":", 1)[0]
            if prefix in NAMESPACE_REGISTRY:
                spec["namespace"] = prefix
        if termId in seenIds:
            raise OssieOntologyValidationError("术语 id 重复: %s" % termId)
        seenIds.add(termId)
        nameToTermId[name] = termId
        termSpecs.append(spec)

    for concept in parsed.get("concepts") or []:
        containerName = str(concept.get("name") or "").strip()
        for rel in concept.get("relationships") or []:
            payload = _neurova(rel)
            name = str(rel.get("name") or "").strip()
            termId = str(payload.get("term_id") or payload.get("termId") or name)
            spec = specFromPayload(payload)
            spec["termId"] = termId
            spec["kind"] = str(payload.get("kind") or "relation")
            spec["label"] = str(payload.get("label") or name)
            spec["definition"] = str(rel.get("description")
                                     or payload.get("definition") or "")
            if "domain" not in spec:
                containerTermId = nameToTermId.get(containerName, containerName)
                spec["domain"] = [containerTermId] if containerTermId else []
            if "rangeTerms" not in spec:
                ranges = []
                for role in rel.get("roles") or []:
                    ref = str(role.get("concept") or "")
                    if ref in nameToTermId:
                        ranges.append(nameToTermId[ref])
                    elif ref in _BUILTIN_CONCEPTS:
                        ranges.append(ref)
                spec["rangeTerms"] = ranges
            multiplicity = rel.get("multiplicity")
            if "cardinality" not in spec and multiplicity in _MULTIPLICITIES:
                spec["cardinality"] = 1
            if termId in seenIds:
                raise OssieOntologyValidationError("术语 id 重复: %s" % termId)
            seenIds.add(termId)
            termSpecs.append(spec)

    rules: List[Dict[str, Any]] = []
    topNeurova = {}
    annotations = parsed.get("annotations")
    if isinstance(annotations, dict) and isinstance(annotations.get("neurova"), dict):
        topNeurova = annotations["neurova"]
    for rule in topNeurova.get("rules") or []:
        if not isinstance(rule, dict):
            continue
        ruleId = str(rule.get("rule_id") or rule.get("ruleId") or "").strip()
        headPredicate = str(rule.get("head_predicate")
                            or rule.get("headPredicate") or "").strip()
        if not ruleId or not headPredicate:
            continue
        rules.append({
            "ruleId": ruleId,
            "headPredicate": headPredicate,
            "headSubjectVar": str(rule.get("head_subject_var")
                                  or rule.get("headSubjectVar") or "X"),
            "headObjectConst": str(rule.get("head_object_const")
                                   or rule.get("headObjectConst") or ""),
            "body": list(rule.get("body") or []),
            "materialization": str(rule.get("materialization") or "observe"),
            "enabled": bool(rule.get("enabled", True)),
            "version": str(rule.get("version") or "v1"),
        })
    shapeCount = len(topNeurova.get("shapes") or [])
    return {
        "termSpecs": orderSpecsForApply(termSpecs),
        "ruleSpecs": rules,
        "shapeCount": shapeCount,
        "documentKind": OSSIE_DOCUMENT_KIND,
        "specVersion": OSSIE_ONTOLOGY_SPEC_VERSION,
    }


def importOssieOntology(store: Any, document: Any, tenantId: str = "default",
                        apply: bool = False, createdBy: str = "",
                        reason: str = "") -> Dict[str, Any]:
    """Apache Ossie ontology 文档 → 本体流水线批。缺省 dry-run（零落库）。"""
    from neurova.knowledge.ontology.pipeline import OntologyPipeline
    from neurova.knowledge.ontology.rule_engine import ForwardChainingEngine

    converted = convertOssieOntologyDocument(document)
    tenant = str(tenantId or "default")
    termSpecs = converted["termSpecs"]
    ruleSpecs = converted["ruleSpecs"]
    preflight = preflightSpecs(store, tenant, termSpecs)
    base = {
        "documentKind": OSSIE_DOCUMENT_KIND,
        "specVersion": OSSIE_ONTOLOGY_SPEC_VERSION,
        "terms": len(termSpecs),
        "rules": len(ruleSpecs),
        "shapes": converted["shapeCount"],
        "preflight": preflight,
    }
    if converted["shapeCount"]:
        base["shapesNote"] = "形状随文档导出但不导入（inert，职责归 shapes 注册表）"
    if not apply:
        return {
            **base, "accepted": False, "dry_run": True,
            "note": "dry-run 未落库；apply=true 经本体流水线整批成版",
        }
    if preflight:
        return {
            **base, "accepted": False,
            "note": "预检有 finding，拒绝成版（零落盘）",
        }
    registry = OntologyTermRegistry(store)
    engine = ForwardChainingEngine(store)
    pipeline = OntologyPipeline(store, registry=registry, engine=engine)
    result = pipeline.run(
        agentId="default", tenantId=tenant,
        termUpserts=termSpecs, ruleRegistrations=ruleSpecs, factCandidates=[],
        createdBy=createdBy, reason=reason or "Ossie ontology 文档导入",
    )
    result.update(base)
    return result


def ossieCompatDescriptor() -> Dict[str, Any]:
    return {
        "standard": "Apache Ossie (incubating) Ontology",
        "specVersion": OSSIE_ONTOLOGY_SPEC_VERSION,
        "documentKind": OSSIE_DOCUMENT_KIND,
        "nativeFormat": "neurova-ontology-ossie/1",
        "lossy": ["shapes 随附导出但不导入（inert）"],
    }


__all__ = [
    "OSSIE_DOCUMENT_KIND",
    "OSSIE_ONTOLOGY_SPEC_VERSION",
    "OssieOntologyValidationError",
    "convertOssieOntologyDocument",
    "exportOssieOntology",
    "importOssieOntology",
    "ossieCompatDescriptor",
    "validateOssieOntologyDocument",
]
