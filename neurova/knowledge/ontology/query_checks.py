# -*- coding: utf-8 -*-
"""AK-1 查询期本体感知校验与诊断（只读、建议性）。

只判三类位置，避免把投影主体/其它宾语误当术语：
- 谓词位：未登记 → warning（unregistered_term），kind=concept → error（kind_mismatch）；
- `rdf:type` 宾语位：未登记 → warning，kind!=concept → error（kind_mismatch）；
- `rdfs:subClassOf` / `rdfs:subPropertyOf` / `owl:inverseOf` 宾语位：未登记 → warning。
标准词汇（rdf/rdfs/owl/skos/xsd）与 Turtle 投影结构谓词（turtle.PROJECTION_PREDICATES）
跳过；主体位与其它宾语位不判（可能是 subject_key/fact_id）。

未知术语按 term_registry.findTermsBySurface + difflib 近似给出建议（确定性排序）。
只读：不写任何表、不改查询、不调 admission；rdflib 缺席时与 sparql_query 同款
显式 not_supported，不静默降级。
"""

from __future__ import annotations

from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional, Tuple

MAX_DIAGNOSTICS = 20

_RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
_RDFS_SUBCLASS = "http://www.w3.org/2000/01/rdf-schema#subClassOf"
_RDFS_SUBPROP = "http://www.w3.org/2000/01/rdf-schema#subPropertyOf"
_OWL_INVERSE = "http://www.w3.org/2002/07/owl#inverseOf"
_OBJECT_PROPERTY_POSITIONS = {
    _RDFS_SUBCLASS: "subClassOf",
    _RDFS_SUBPROP: "subPropertyOf",
    _OWL_INVERSE: "inverseOf",
}


def _ontologyBases() -> List[Tuple[str, str]]:
    """本体 IRI 基座（长前缀优先），返回 [(base, prefix)]。"""
    from .term_registry import NAMESPACE_REGISTRY
    from .turtle import NAMESPACE

    bases = [(str(NAMESPACE), "kbg")]
    for prefix, base in (NAMESPACE_REGISTRY or {}).items():
        bases.append((str(base), str(prefix)))
    return sorted(bases, key=lambda item: len(item[0]), reverse=True)


def _splitOntologyIri(iri: str) -> Optional[Tuple[str, str]]:
    for base, prefix in _ontologyBases():
        if iri.startswith(base):
            return prefix, iri[len(base):]
    return None


def _iterTriples(node: Any):
    """遍历 rdflib 代数树，产出 BGP 三元组。"""
    from rdflib.plugins.sparql.parserutils import CompValue

    if isinstance(node, CompValue):
        if str(getattr(node, "name", "")) == "BGP":
            triples = node.get("triples") if hasattr(node, "get") else node["triples"]
            for triple in (triples or []):
                yield triple
            return
        for value in node.values():
            yield from _iterTriples(value)
    elif isinstance(node, (list, tuple)):
        for item in node:
            yield from _iterTriples(item)


def _termIndex(terms: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """term_id 与其 IRI 局部名（iriLocal 字形）双索引。"""
    from .turtle import iriLocal

    index: Dict[str, Dict[str, Any]] = {}
    for term in terms:
        termId = str(term.get("term_id") or "")
        if not termId:
            continue
        index.setdefault(termId, term)
        index.setdefault(iriLocal(termId), term)
    return index


def _surfaceSuggestions(surface: str, terms: List[Dict[str, Any]],
                        registry: Any, tenantId: str, limit: int = 3) -> List[Dict[str, Any]]:
    from .term_registry import OntologyTermRegistry

    out: List[Dict[str, Any]] = []
    seen: set = set()
    try:
        exact = registry.findTermsBySurface(surface, tenantId=tenantId, limit=limit)
    except Exception:  # noqa: BLE001 - 建议面失败不影响诊断主判
        exact = []
    for hit in exact:
        termId = str(hit.get("term_id") or "")
        if termId and termId not in seen:
            seen.add(termId)
            out.append({"term_id": termId, "label": str(hit.get("label") or ""),
                        "score": float(hit.get("score") or 0.0)})
    if len(out) >= limit:
        return out[:limit]
    needle = OntologyTermRegistry._normalizeSurface(surface)
    scored: List[Tuple[float, str, str]] = []
    for term in terms:
        termId = str(term.get("term_id") or "")
        if not termId or termId in seen:
            continue
        candidates = [termId, str(term.get("label") or "")]
        candidates += [str(a) for a in (term.get("aliases") or [])]
        labels = term.get("labels") if isinstance(term.get("labels"), dict) else {}
        candidates += [str(v) for v in labels.values() if str(v or "").strip()]
        alt = term.get("alt_labels") if isinstance(term.get("alt_labels"), dict) else {}
        for values in alt.values():
            if isinstance(values, list):
                candidates += [str(v) for v in values if str(v or "").strip()]
        best = 0.0
        for candidate in candidates:
            norm = OntologyTermRegistry._normalizeSurface(candidate)
            if not norm:
                continue
            if needle and needle in norm:
                best = max(best, 0.99 if len(needle) >= 3 else 0.8)
            ratio = SequenceMatcher(None, needle, norm).ratio()
            if ratio > best:
                best = ratio
        if best >= 0.5:
            scored.append((best, termId, str(term.get("label") or "")))
    scored.sort(key=lambda item: (-item[0], item[1]))
    for score, termId, label in scored:
        if termId in seen:
            continue
        seen.add(termId)
        out.append({"term_id": termId, "label": label, "score": round(score, 3)})
        if len(out) >= limit:
            break
    return out[:limit]


def diagnoseSparqlQuery(store: Any, query: str, *, tenantId: str = "default") -> Dict[str, Any]:
    """对一个 SELECT/ASK SPARQL 查询做本体感知诊断（只读）。

    返回 {"findings": [...], "healthy": bool}；finding 形状：
    {"level": warning|error, "code": unregistered_term|kind_mismatch,
     "term": str, "iri": str, "message": str, "suggestions": [...]}。
    """
    from . import sparql_query as _sparql

    text = str(query or "").strip()
    if not text:
        raise ValueError("SPARQL 查询为空")
    if not _sparql._rdflibAvailable():
        raise _sparql.SparqlNotSupported(
            "rdflib 未安装：SPARQL 面显式 not_supported（可选生产依赖，惰性 import）")
    try:
        from rdflib import URIRef
        from rdflib.plugins.sparql import prepareQuery
        from rdflib.plugins.sparql.parserutils import CompValue
    except ImportError as exc:  # pragma: no cover - _rdflibAvailable 已守
        raise _sparql.SparqlNotSupported(str(exc)) from exc

    from .term_registry import OntologyTermRegistry
    from .turtle import PROJECTION_PREDICATES

    try:
        prepared = prepareQuery(text)
    except Exception as exc:  # noqa: BLE001 - 解析失败诚实上抛，不吞
        raise ValueError("SPARQL 解析失败: %s" % exc) from exc

    registry = OntologyTermRegistry(store)
    terms = registry.terms(tenantId=tenantId)
    lookup = _termIndex(terms)
    structural = set(PROJECTION_PREDICATES or ())

    findings: List[Dict[str, Any]] = []
    seen: set = set()

    def _add(level: str, code: str, term: str, iri: str, message: str) -> None:
        key = (level, code, term, iri)
        if key in seen:
            return
        seen.add(key)
        suggestions = [s for s in _surfaceSuggestions(term, terms, registry, tenantId)
                       if s.get("term_id") != term]
        findings.append({
            "level": level, "code": code, "term": term, "iri": iri,
            "message": message,
            "suggestions": suggestions,
        })

    def _resolve(iriObj: Any, *, expectedKinds: Tuple[str, ...], position: str) -> None:
        if not isinstance(iriObj, URIRef):
            return
        iriText = str(iriObj)
        split = _splitOntologyIri(iriText)
        if split is None:
            return
        _prefix, local = split
        if not local or local in structural:
            return
        term = lookup.get(local)
        if term is None:
            _add("warning", "unregistered_term", local, iriText,
                 "%s使用了未登记术语 kbg:%s" % (position, local))
            return
        kind = str(term.get("kind") or "")
        if kind not in expectedKinds:
            _add("error", "kind_mismatch", local, iriText,
                 "%s要求 %s 类别，但 kbg:%s 是 %s"
                 % (position, "/".join(expectedKinds), local, kind or "未知"))

    for triple in _iterTriples(prepared.algebra):
        try:
            _subj, predicate, obj = triple
        except Exception:  # noqa: BLE001 - 非三元形状跳过
            continue
        predText = str(predicate) if isinstance(predicate, URIRef) else ""
        if predText == _RDF_TYPE:
            _resolve(obj, expectedKinds=("concept",), position="rdf:type 宾语位")
            continue
        if predText in _OBJECT_PROPERTY_POSITIONS:
            _resolve(obj, expectedKinds=("concept", "relation"),
                     position="%s 宾语位" % _OBJECT_PROPERTY_POSITIONS[predText])
            continue
        _resolve(predicate, expectedKinds=("relation", "property"),
                 position="谓词位")

    findings.sort(key=lambda f: (0 if f["level"] == "error" else 1,
                                 str(f["code"]), str(f["term"])))
    truncated = len(findings) > MAX_DIAGNOSTICS
    if truncated:
        findings = findings[:MAX_DIAGNOSTICS]
    result: Dict[str, Any] = {"findings": findings, "healthy": not findings}
    if truncated:
        result["truncated"] = True
    return result


def diagnosticErrors(diagnostics: Dict[str, Any]) -> List[Dict[str, Any]]:
    """strict 档判据：只把 error 级 finding 当拒绝理由。"""
    return [f for f in (diagnostics or {}).get("findings", [])
            if f.get("level") == "error"]
