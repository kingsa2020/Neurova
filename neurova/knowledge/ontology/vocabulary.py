# -*- coding: utf-8 -*-
"""UO-8：本体域公开词汇表与稳定公共 IRI 单源。

对外发布稳定公共 IRI 与机器可读词汇表，让导出面、术语命名空间与外部消费者
共享同一份契约，而不是各自读代码猜形状。

单一事实源（修复教义第 6 条）：

- 谓词闭集来自 `turtle.PROJECTION_PREDICATES`（导出面实际发射的 kbg: 谓词），
  本模块不另写第二份谓词清单——导出加了谓词而词表没跟上，常驻守卫当场红；
- 默认命名空间复用 `turtle.NAMESPACE`，扩展前缀复用 `term_registry.NAMESPACE_REGISTRY`；
- 版本化 IRI 复用 `term_registry.versionedIri`（`<base>/<version>/<term>`）。

输出两形：`renderVocabularyTurtle()`（text/turtle，可被自家 `parseTurtle` 读回）
与 `renderVocabularyJson()`；`vocabularyDigest()` 是规范化 JSON 的 SHA-256，
供契约端点与消费者钉版本。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Tuple

from neurova.knowledge.ontology.term_registry import NAMESPACE_REGISTRY, versionedIri
from neurova.knowledge.ontology.turtle import (
    NAMESPACE as PUBLIC_NAMESPACE,
    PROJECTION_PREDICATES,
    literal,
)

VOCABULARY_FORMAT = "neurova-ontology-vocabulary/1"
VOCABULARY_VERSION = "1.0.0"
PUBLIC_PREFIX = "kbg"
VOCABULARY_IRI = versionedIri("vocabulary", VOCABULARY_VERSION)

#: 词汇表核心类层级（Term 为根，Concept/Relation/Property 对应注册表三种 kind）
VOCABULARY_CLASSES: Tuple[Dict[str, Any], ...] = (
    {"id": "Term", "label": "Term", "parent": None},
    {"id": "Concept", "label": "Concept", "parent": "Term"},
    {"id": "Relation", "label": "Relation", "parent": "Term"},
    {"id": "Property", "label": "Property", "parent": "Term"},
    {"id": "Rule", "label": "Rule", "parent": None},
    {"id": "Fact", "label": "Fact", "parent": None},
    {"id": "Qualifier", "label": "Qualifier", "parent": None},
)

_TERM_PREDICATES = frozenset({
    "termId", "kind", "label", "parentTermId", "cardinality", "domainTerms",
    "rangeTerms", "rangeKinds", "disjointWith", "requiredProps", "aliases",
    "externalIris", "definition", "version", "altLabel",
})
_RULE_PREDICATES = frozenset({
    "ruleId", "headPredicate", "headSubjectVar", "body", "negatedPredicates",
    "stratificationLevel", "enabled",
})
_QUALIFIER_PREDICATES = frozenset({"key", "value", "valueType"})
_OBJECT_PROPERTIES = {"parentTermId": "kbg:Term", "qualifier": "kbg:Qualifier"}
_NUMERIC_PROPERTIES = {"cardinality": "xsd:integer", "stratificationLevel": "xsd:integer",
                       "enabled": "xsd:boolean", "assertionCount": "xsd:integer",
                       "confidence": "xsd:decimal"}


def _domainOf(predicate: str) -> str:
    if predicate in _TERM_PREDICATES:
        return "kbg:Term"
    if predicate in _RULE_PREDICATES:
        return "kbg:Rule"
    if predicate in _QUALIFIER_PREDICATES:
        return "kbg:Qualifier"
    return "kbg:Fact"


def _propertyRow(predicate: str) -> Dict[str, Any]:
    if predicate in _OBJECT_PROPERTIES:
        return {
            "iri": "kbg:%s" % predicate,
            "propertyType": "ObjectProperty",
            "domain": _domainOf(predicate),
            "range": _OBJECT_PROPERTIES[predicate],
        }
    return {
        "iri": "kbg:%s" % predicate,
        "propertyType": "DatatypeProperty",
        "domain": _domainOf(predicate),
        "range": _NUMERIC_PROPERTIES.get(predicate, "xsd:string"),
    }


def _baseDocument() -> Dict[str, Any]:
    """词汇表正文（不含 digest，避免自引用）。"""
    prefixes = {PUBLIC_PREFIX: PUBLIC_NAMESPACE}
    for prefix in sorted(NAMESPACE_REGISTRY):
        prefixes[prefix] = NAMESPACE_REGISTRY[prefix]
    return {
        "format": VOCABULARY_FORMAT,
        "version": VOCABULARY_VERSION,
        "iri": VOCABULARY_IRI,
        "prefix": PUBLIC_PREFIX,
        "namespace": PUBLIC_NAMESPACE,
        "prefixes": prefixes,
        "iriPolicy": {
            "termIri": "kbg:<termId>（命名空间非空时为 <namespace>:<termId>）",
            "versionedIriPattern": "{iriBase}/{version}/{termId}",
            "versionedIriExample": versionedIri("is_a", VOCABULARY_VERSION),
            "namespaces": dict(prefixes),
        },
        "classes": [
            {"iri": "kbg:%s" % item["id"], "name": item["id"],
             "label": item["label"],
             "parent": ("kbg:%s" % item["parent"]) if item["parent"] else None}
            for item in VOCABULARY_CLASSES
        ],
        "properties": [_propertyRow(predicate) for predicate in PROJECTION_PREDICATES],
    }


def _canonicalJson(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def vocabularyDigest() -> str:
    """规范化 JSON 正文的 SHA-256（钉版本用；不含 digest 字段自身）。"""
    return hashlib.sha256(_canonicalJson(_baseDocument()).encode("utf-8")).hexdigest()


def buildVocabulary() -> Dict[str, Any]:
    """公开词汇表文档（dict）。"""
    document = _baseDocument()
    document["digest"] = vocabularyDigest()
    return document


def renderVocabularyJson() -> str:
    return json.dumps(buildVocabulary(), ensure_ascii=False, sort_keys=True, indent=1) + "\n"


def _block(subject: str, rows: List[Tuple[str, str]]) -> str:
    lines = ["%s %s" % (subject, rows[0][0] + " " + rows[0][1])]
    for predicate, value in rows[1:]:
        lines.append("  %s %s" % (predicate, value))
    return " ;\n".join(lines) + " ."


def renderVocabularyTurtle() -> str:
    """公开词汇表 Turtle 文档（逐字节确定，自家 parseTurtle 可读回）。"""
    document = buildVocabulary()
    lines: List[str] = [
        "@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .",
        "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .",
        "@prefix owl: <http://www.w3.org/2002/07/owl#> .",
        "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .",
        "@prefix kbg: <%s> ." % PUBLIC_NAMESPACE,
    ]
    for prefix in sorted(NAMESPACE_REGISTRY):
        lines.append("@prefix %s: <%s> ." % (prefix, NAMESPACE_REGISTRY[prefix]))
    lines.append("")
    lines.append(_block("kbg:vocabulary", [
        ("rdf:type", "owl:Ontology"),
        ("rdfs:label", literal("Neurova Ontology Vocabulary", lang="en")),
        ("owl:versionInfo", literal(document["version"], lang="en")),
        ("owl:versionIRI", "<%s>" % document["iri"]),
        ("kbg:preferredPrefix", literal(document["prefix"], lang="en")),
        ("kbg:namespace", literal(document["namespace"], lang="en")),
        ("kbg:contentDigest", literal(document["digest"], lang="en")),
    ]))
    for cls in document["classes"]:
        rows: List[Tuple[str, str]] = [("rdf:type", "owl:Class")]
        if cls["parent"]:
            rows.append(("rdfs:subClassOf", cls["parent"]))
        rows.append(("rdfs:label", literal(cls["label"], lang="en")))
        lines.append(_block(cls["iri"], rows))
    for prop in document["properties"]:
        rows = [
            ("rdf:type", "owl:%s" % prop["propertyType"]),
            ("rdfs:domain", prop["domain"]),
            ("rdfs:range", prop["range"]),
        ]
        lines.append(_block(prop["iri"], rows))
    return "\n".join(lines) + "\n"


__all__ = [
    "PUBLIC_NAMESPACE",
    "PUBLIC_PREFIX",
    "VOCABULARY_FORMAT",
    "VOCABULARY_IRI",
    "VOCABULARY_VERSION",
    "buildVocabulary",
    "renderVocabularyJson",
    "renderVocabularyTurtle",
    "vocabularyDigest",
]
