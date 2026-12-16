# -*- coding: utf-8 -*-
"""AJ-4 CQ 驱动 TBox 片段扩展（零新索引词面检索版；主文档 §5.4）。

- `buildOntologyElements`：术语/规则/形状 → 只读 OntologyElement 列表
  （IRI/termId、label、definition、parent、domain/range、aliases、externalIris、
  最小 Turtle 片段；规则/形状带最小声明字段）。
- `retrieveOntologyFragment`：按 CQ 问题做**词面**最小片段检索（复用
  `answerability.extractEntities` 确定性分词），租户隔离，零新索引依赖。
- `proposeOntologyExtension`：CQ/问题 + 片段 → 注入式 llmCall 产出严格 JSON
  候选 → 入既有 `ontology_schema_suggestions`（kind=cq_term|cq_rule，
  source_id=cq-extension），失败/空候选不造建议；批准走 `schema_suggester`
  的 cq_* 分支（经 `OntologyPipeline.run` dry-run+基线）。
- `cqExtensionMode`：env `NEUROVA_ONTOLOGY_CQ_EXTENSION`，默认 off（D-28）。
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

CQ_EXTENSION_ENV = "NEUROVA_ONTOLOGY_CQ_EXTENSION"
CQ_EXTENSION_SOURCE = "cq-extension"
CQ_EXTENSION_SUGGESTION_KINDS = ("cq_term", "cq_rule")
DEFAULT_FRAGMENT_LIMIT = 8

CQ_EXTENSION_PROMPT_TEMPLATE = """你是本体建模助手。根据能力问题（CQ）与已有本体最小片段，指出仍缺失的术语或规则候选。
只输出严格 JSON（不要解释、不要 Markdown 代码块）：
{{"candidates": [{{"type": "term", "termId": "...", "kind": "concept", "label": "...", "definition": "...", "parentTermId": "", "rationale": "..."}}, {{"type": "rule", "ruleId": "...", "headPredicate": "...", "body": [{{"atom": "...", "subject": "X", "object": "Y"}}], "rationale": "..."}}]}}
约束：termId/ruleId 必须非空；term 的 kind 只能是 concept 或 relation；rule 的 body 元素只能是 atom 或 not；每项 rationale 必填。
能力问题（CQ）：{question}
已登记 CQ 编号：{cqId}
已有本体最小片段（JSON）：{fragment}
"""

_FALLBACK_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]{2,}|[A-Za-z][A-Za-z0-9_\-]{1,}")


def cqExtensionMode() -> str:
    """CQ 扩展开关现值：默认 off；仅 on/1/true/yes 视为 on，非法值回落 off。"""
    raw = str(os.environ.get(CQ_EXTENSION_ENV) or "off").strip().lower()
    return "on" if raw in ("on", "1", "true", "yes") else "off"


def resolveCqQuestion(cqId: str = "", question: str = "") -> Tuple[str, str]:
    """CQ 编号/自由问题 → (规范 cqId, question)；未知 CQ 抛 LookupError，两者皆空抛 ValueError。"""
    q = str(question or "").strip()
    cid = str(cqId or "").strip()
    if cid:
        from .cq_matrix import CQ_TRACE_ROWS

        row = next((r for r in CQ_TRACE_ROWS
                    if r.cqId.upper() == cid.upper()), None)
        if row is None:
            raise LookupError("CQ 不存在: %s" % cqId)
        if not q:
            q = row.question
        cid = row.cqId
    if not q:
        raise ValueError("question 或 cqId 不能为空")
    return cid, q


def _escapeTurtle(text: Any) -> str:
    return str(text or "").replace("\\", "\\\\").replace('"', '\\"')


def _termTurtleFragment(term: Dict[str, Any]) -> str:
    termId = str(term.get("term_id") or "")
    kind = str(term.get("kind") or "")
    parts = ["a %s" % ("owl:Class" if kind == "concept" else "owl:ObjectProperty")]
    if term.get("label"):
        parts.append('rdfs:label "%s"' % _escapeTurtle(term.get("label")))
    if term.get("definition"):
        parts.append('rdfs:comment "%s"' % _escapeTurtle(term.get("definition")))
    parent = str(term.get("parent_term_id") or "")
    if parent:
        parts.append("%s <kbg:%s>" % (
            "rdfs:subClassOf" if kind == "concept" else "rdfs:subPropertyOf", parent))
    for alias in term.get("aliases") or []:
        parts.append('skos:altLabel "%s"' % _escapeTurtle(alias))
    return "<kbg:%s> %s ." % (termId, " ; ".join(parts))


def _normText(*parts: Any) -> str:
    chunks: List[str] = []
    for part in parts:
        if isinstance(part, (list, tuple, set)):
            chunks.extend(str(item) for item in part if str(item).strip())
        elif isinstance(part, dict):
            chunks.extend(str(value) for value in part.values() if str(value).strip())
        elif part is not None and str(part).strip():
            chunks.append(str(part))
    return " ".join(chunks)


def buildOntologyElements(store: Any, tenantId: str = "default") -> List[Dict[str, Any]]:
    """从本租户术语/规则/形状构建只读 OntologyElement 列表（不写任何状态）。"""
    from .rule_engine import ForwardChainingEngine
    from .shapes import ShapeRegistry
    from .term_registry import OntologyTermRegistry

    tenant = str(tenantId or "default")
    elements: List[Dict[str, Any]] = []
    for term in OntologyTermRegistry(store).terms(tenantId=tenant):
        termId = str(term.get("term_id") or "")
        if not termId:
            continue
        element = {
            "elementType": "term", "elementId": termId,
            "iri": "kbg:%s" % termId,
            "kind": str(term.get("kind") or ""),
            "label": str(term.get("label") or ""),
            "definition": str(term.get("definition") or ""),
            "parent": str(term.get("parent_term_id") or ""),
            "domain": list(term.get("domain_terms") or []),
            "rangeTerms": list(term.get("range_terms") or []),
            "rangeKinds": list(term.get("range_kinds") or []),
            "aliases": list(term.get("aliases") or []),
            "externalIris": list(term.get("external_iris") or []),
            "turtle": _termTurtleFragment(term),
        }
        element["text"] = _normText(
            termId, element["label"], element["definition"], element["parent"],
            element["domain"], element["rangeTerms"], element["rangeKinds"],
            element["aliases"], element["kind"])
        elements.append(element)
    for rule in ForwardChainingEngine(store).rules(tenantId=tenant):
        ruleId = str(rule.get("rule_id") or "")
        if not ruleId:
            continue
        body = list(rule.get("body") or [])
        element = {
            "elementType": "rule", "elementId": ruleId,
            "headPredicate": str(rule.get("head_predicate") or ""),
            "body": body,
            "shape": str(rule.get("shape") or ""),
            "materialization": str(rule.get("materialization") or "observe"),
        }
        element["text"] = _normText(
            ruleId, element["headPredicate"], element["shape"],
            [atom.get("predicate") for atom in body],
            [atom.get("objectConst") for atom in body])
        elements.append(element)
    for shape in ShapeRegistry(store).list(tenantId=tenant):
        shapeId = str(shape.get("shape_id") or "")
        if not shapeId:
            continue
        element = {
            "elementType": "shape", "elementId": shapeId,
            "targetKind": str(shape.get("target_kind") or ""),
            "targetTermId": str(shape.get("target_term_id") or ""),
            "constraintKind": str(shape.get("constraint_kind") or ""),
            "constraint": dict(shape.get("constraint") or {}),
            "severity": str(shape.get("severity") or ""),
            "enabled": bool(shape.get("enabled")),
        }
        element["text"] = _normText(
            shapeId, element["targetTermId"], element["constraintKind"],
            shape.get("message"), element["constraint"])
        elements.append(element)
    return elements


def _questionTokens(question: str) -> List[str]:
    from .answerability import extractEntities

    tokens: List[str] = []
    for token in extractEntities(question, llmCall=None, maxEntities=12):
        text = str(token or "").strip().lower()
        if text and text not in tokens:
            tokens.append(text)
    if not tokens:
        for token in _FALLBACK_TOKEN_RE.findall(str(question or "")):
            text = token.strip().lower()
            if text and text not in tokens:
                tokens.append(text)
    return tokens


def retrieveOntologyFragment(
    store: Any, tenantId: str, question: str, *,
    limit: int = DEFAULT_FRAGMENT_LIMIT,
    elementTypes: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """按 CQ 问题词面检索最小 OntologyElement 片段（只读、租户隔离、确定性）。"""
    allowedTypes = {str(t).strip() for t in (elementTypes or ()) if str(t).strip()}
    tokens = _questionTokens(question)
    elements = buildOntologyElements(store, tenantId)
    if allowedTypes:
        elements = [el for el in elements if el["elementType"] in allowedTypes]
    scored: List[Dict[str, Any]] = []
    for element in elements:
        text = str(element.get("text") or "").lower()
        matched = [token for token in tokens if token in text]
        if not matched:
            continue
        item = dict(element)
        item["score"] = round(len(matched) / max(len(tokens), 1), 4)
        item["matchedTokens"] = matched
        scored.append(item)
    scored.sort(key=lambda el: (-el["score"], el["elementType"], el["elementId"]))
    capped = int(limit) if int(limit or 0) > 0 else DEFAULT_FRAGMENT_LIMIT
    return {
        "question": str(question or ""),
        "tokens": tokens,
        "elementTypes": sorted(allowedTypes),
        "totalElements": len(elements),
        "elements": scored[:capped],
    }


def _normalizeCandidate(raw: Any, cqId: str, question: str) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    ctype = str(raw.get("type") or raw.get("candidateType") or "").strip().lower()
    rationale = str(raw.get("rationale") or "").strip()
    if ctype == "term":
        termId = str(raw.get("termId") or raw.get("term_id") or "").strip()
        kind = str(raw.get("kind") or "concept").strip().lower()
        if not termId or kind not in ("concept", "relation"):
            return None
        candidate: Dict[str, Any] = {
            "type": "term", "termId": termId, "kind": kind,
            "label": str(raw.get("label") or termId),
            "definition": str(raw.get("definition") or ""),
        }
        parent = str(raw.get("parentTermId") or raw.get("parent_term_id") or "").strip()
        if parent:
            candidate["parentTermId"] = parent
        aliases = raw.get("aliases")
        if isinstance(aliases, list):
            cleanAliases = [str(a).strip() for a in aliases if str(a).strip()]
            if cleanAliases:
                candidate["aliases"] = cleanAliases
    elif ctype == "rule":
        ruleId = str(raw.get("ruleId") or raw.get("rule_id") or "").strip()
        headPredicate = str(raw.get("headPredicate") or raw.get("head_predicate") or "").strip()
        body = raw.get("body")
        if not ruleId or not headPredicate or not isinstance(body, list) or not body:
            return None
        candidate = {"type": "rule", "ruleId": ruleId,
                     "headPredicate": headPredicate, "body": body}
        if raw.get("headSubjectVar") or raw.get("head_subject_var"):
            candidate["headSubjectVar"] = str(
                raw.get("headSubjectVar") or raw.get("head_subject_var"))
        if raw.get("headObjectConst") or raw.get("head_object_const"):
            candidate["headObjectConst"] = str(
                raw.get("headObjectConst") or raw.get("head_object_const"))
        if raw.get("materialization"):
            candidate["materialization"] = str(raw["materialization"])
    else:
        return None
    if not rationale:
        rationale = "CQ 驱动扩展建议：%s" % (str(question or cqId)[:60] or "未命名")
    candidate["rationale"] = rationale
    rawRefs = raw.get("evidenceRefs")
    if not rawRefs:
        rawRefs = raw.get("evidence_refs")
    if isinstance(rawRefs, str):
        refs = [rawRefs.strip()] if rawRefs.strip() else []
    elif isinstance(rawRefs, (list, tuple)):
        refs = [str(item).strip() for item in rawRefs if str(item).strip()]
    else:
        refs = []
    if not refs and cqId:
        refs = ["cq:%s" % cqId]
    candidate["evidenceRefs"] = refs
    return candidate


def proposeOntologyExtension(
    store: Any,
    tenantId: str = "default",
    *,
    question: str = "",
    cqId: str = "",
    llmCall: Optional[Callable[[str], str]] = None,
    limit: int = DEFAULT_FRAGMENT_LIMIT,
    enqueue: bool = True,
    elementTypes: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """CQ/问题 → 最小片段 → LLM 严格 JSON 候选 → 入既有建议审批流（失败不造建议）。"""
    tenant = str(tenantId or "default")
    cid, q = resolveCqQuestion(cqId, question)
    fragment = retrieveOntologyFragment(
        store, tenant, q, limit=limit, elementTypes=elementTypes)
    base: Dict[str, Any] = {
        "question": q, "cqId": cid, "fragment": fragment,
        "candidates": [], "recorded": [], "skipped": [],
    }
    if llmCall is None:
        return {**base, "status": "llm_unavailable"}
    fragmentPayload = [{
        "elementType": el["elementType"], "elementId": el["elementId"],
        "text": el["text"],
    } for el in fragment["elements"]]
    prompt = CQ_EXTENSION_PROMPT_TEMPLATE.format(
        question=q, cqId=cid or "无",
        fragment=json.dumps(fragmentPayload, ensure_ascii=False)[:4000])
    try:
        raw = llmCall(prompt)
    except Exception as exc:  # noqa: BLE001 - LLM 故障如实以状态回报，不吞
        return {**base, "status": "llm_error", "error": str(exc)[:300]}
    from .schema_suggester import SchemaSuggester, parseLlmJson

    parsed = parseLlmJson(str(raw or ""))
    if not isinstance(parsed, dict) or not isinstance(parsed.get("candidates"), list):
        return {**base, "status": "llm_invalid"}
    rawCandidates = parsed["candidates"]
    if not rawCandidates:
        return {**base, "status": "no_candidates"}
    candidates = []
    for rawCandidate in rawCandidates:
        candidate = _normalizeCandidate(rawCandidate, cid, q)
        if candidate is not None:
            candidates.append(candidate)
    if not candidates:
        return {**base, "status": "llm_invalid"}
    base["candidates"] = candidates
    if not enqueue:
        return {**base, "status": "ok", "recorded": [], "skipped": []}
    suggester = SchemaSuggester(store)
    recorded: List[Dict[str, str]] = []
    skipped: List[Dict[str, str]] = []
    seenTargets: set = set()
    for candidate in candidates:
        if candidate["type"] == "term":
            kind = "cq_term"
            target = "term:%s" % candidate["termId"]
        else:
            kind = "cq_rule"
            target = "rule:%s" % candidate["ruleId"]
        dedupeKey = (kind, target)
        if dedupeKey in seenTargets:
            skipped.append({"kind": kind, "target": target, "reason": "duplicate_in_batch"})
            continue
        seenTargets.add(dedupeKey)
        if suggester._hasActiveSuggestion(tenant, CQ_EXTENSION_SOURCE, kind, target):
            skipped.append({"kind": kind, "target": target, "reason": "existing_suggestion"})
            continue
        suggestionId = suggester._recordSuggestion(
            tenant, CQ_EXTENSION_SOURCE, kind, target, candidate,
            "llm", 0.5)
        recorded.append({"suggestionId": suggestionId, "kind": kind, "target": target})
    return {**base, "status": "ok", "recorded": recorded, "skipped": skipped}


__all__ = [
    "CQ_EXTENSION_ENV", "CQ_EXTENSION_SOURCE", "CQ_EXTENSION_SUGGESTION_KINDS",
    "CQ_EXTENSION_PROMPT_TEMPLATE", "DEFAULT_FRAGMENT_LIMIT",
    "cqExtensionMode", "resolveCqQuestion", "buildOntologyElements",
    "retrieveOntologyFragment", "proposeOntologyExtension",
]
