# -*- coding: utf-8 -*-
"""AH-9 P1：租户安全知识包的格式、闭集、canonical 摘要与限额。

本模块只做**格式层**（校验/摘要/封包），不做导出/导入编排：
- formatVersion 1：subjects 只有 label/aliases；
- formatVersion 2：subjects 增 externalKey/type，要求目标库 v61（调用方传 schema 版本）；
- 顶层/段/事实/术语/主体字段闭集；`confidence/assertions/assertionCount` 不入包；
- contentDigest 排除 createdAt/vectorManifest/inventory.digest，数组按稳定键排序；
- 导入前按实际字节与条数双判（有界读取，不信 Content-Length）。
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from neurova.knowledge.vector_shard_io import canonicalJsonDigest

PACK_FORMAT = "neurova-knowledge-pack"
SUPPORTED_FORMAT_VERSIONS = (1, 2)
V2_REQUIRED_SCHEMA_VERSION = 61
MAX_PACK_BYTES = 20 * 1024 * 1024
MAX_TERMS = 5000
MAX_SUBJECTS = 20000
MAX_FACTS = 20000

_TOP_FIELDS = {
    "format", "formatVersion", "packId", "packVersion", "license", "upstream",
    "createdAt", "inventory", "terms", "subjects", "facts",
}
_INVENTORY_FIELDS = {"tenantId", "agentId", "sections", "digest", "vectorManifest"}
_SECTION_FIELDS = {"sha256", "count"}
_TERM_FIELDS = {
    "termId", "kind", "label", "parentTermId", "domain", "rangeTerms",
    "rangeKinds", "cardinality", "disjointWith", "requiredProps", "inverseOf",
    "symmetric", "transitive", "aliases", "externalIris", "definition",
    "datatype", "namespace", "deprecated", "replacedBy", "identityKeys",
    "labels", "altLabels", "module", "qualifierSchema", "conflictPolicy",
    "version",
}
_SUBJECT_FIELDS_V1 = {"label", "aliases"}
_SUBJECT_FIELDS_V2 = {"label", "aliases", "externalKey", "type"}
_FACT_FIELDS = {
    "subjectLabel", "predicate", "object", "content", "qualifier",
    "validFrom", "validUntil", "category", "relationKind", "recordKind",
    "sourceCreatedAt", "sourceModifiedAt", "sourceSpan",
}
_EVENT_PREDICATES = {"hasParticipant", "hasTime"}


class PackValidationError(ValueError):
    """知识包校验失败（显式点名原因，不吞）。"""


class PackTooLarge(PackValidationError):
    """字节超限（有界读取在超限点立即断流）。"""


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise PackValidationError(reason)


def _sortedTerms(pack: Dict[str, Any]) -> List[Dict[str, Any]]:
    return sorted(pack.get("terms") or [], key=lambda item: str(item.get("termId") or ""))


def _sortedSubjects(pack: Dict[str, Any]) -> List[Dict[str, Any]]:
    return sorted(pack.get("subjects") or [], key=lambda item: str(item.get("label") or ""))


def _sortedFacts(pack: Dict[str, Any]) -> List[Dict[str, Any]]:
    def key(item: Dict[str, Any]):
        return (str(item.get("subjectLabel") or ""), str(item.get("predicate") or ""),
                str(item.get("object") or ""),
                canonicalJsonDigest(item.get("qualifier") or {}))

    return sorted(pack.get("facts") or [], key=key)


def sectionDigests(pack: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {
        "terms": {"sha256": canonicalJsonDigest(_sortedTerms(pack)),
                  "count": len(pack.get("terms") or [])},
        "subjects": {"sha256": canonicalJsonDigest(_sortedSubjects(pack)),
                     "count": len(pack.get("subjects") or [])},
        "facts": {"sha256": canonicalJsonDigest(_sortedFacts(pack)),
                  "count": len(pack.get("facts") or [])},
    }


def _contentPayload(pack: Dict[str, Any]) -> Dict[str, Any]:
    inventory = pack.get("inventory") or {}
    return {
        "format": pack.get("format"),
        "formatVersion": pack.get("formatVersion"),
        "packId": pack.get("packId"),
        "packVersion": pack.get("packVersion"),
        "license": pack.get("license") or "",
        "upstream": pack.get("upstream") or "",
        "inventory": {
            "tenantId": inventory.get("tenantId") or "",
            "agentId": inventory.get("agentId") or "",
            "sections": sectionDigests(pack),
        },
        "terms": _sortedTerms(pack),
        "subjects": _sortedSubjects(pack),
        "facts": _sortedFacts(pack),
    }


def contentDigest(pack: Dict[str, Any]) -> str:
    """登记用摘要：排除 createdAt/vectorManifest/inventory.digest。"""
    return canonicalJsonDigest(_contentPayload(pack))


def packDigest(pack: Dict[str, Any]) -> str:
    """整包完整性摘要：含 createdAt/vectorManifest，排除 inventory.digest 自身。"""
    payload = _contentPayload(pack)
    payload["createdAt"] = pack.get("createdAt") or ""
    payload["inventory"]["vectorManifest"] = (pack.get("inventory") or {}).get(
        "vectorManifest") or {}
    return canonicalJsonDigest(payload)


def sealPack(pack: Dict[str, Any]) -> Dict[str, Any]:
    """填段计数/摘要与整包 digest（导出/测试共用；不静默改业务字段）。"""
    inventory = pack.setdefault("inventory", {})
    inventory["sections"] = sectionDigests(pack)
    inventory["digest"] = packDigest(pack)
    return pack


def _checkFields(item: Any, allowed: set, where: str) -> None:
    _require(isinstance(item, dict), "%s_not_object" % where)
    unknown = set(item) - allowed
    if unknown:
        raise PackValidationError("unknown_field:%s:%s" % (where, sorted(unknown)[0]))


def _validateTerms(terms: Any) -> None:
    _require(isinstance(terms, list), "terms_not_list")
    _require(len(terms) <= MAX_TERMS, "count_exceeds:terms")
    for term in terms:
        _checkFields(term, _TERM_FIELDS, "term")
        _require(bool(str(term.get("termId") or "").strip()), "term_id_missing")
        _require(bool(str(term.get("kind") or "").strip()), "term_kind_missing")


def _validateSubjects(subjects: Any, version: int) -> None:
    _require(isinstance(subjects, list), "subjects_not_list")
    _require(len(subjects) <= MAX_SUBJECTS, "count_exceeds:subjects")
    allowed = _SUBJECT_FIELDS_V1 if version == 1 else _SUBJECT_FIELDS_V2
    for subject in subjects:
        _checkFields(subject, allowed, "subject")
        _require(bool(str(subject.get("label") or "").strip()), "subject_label_missing")
        if version == 2:
            externalKey = str(subject.get("externalKey") or "")
            _require(not externalKey.startswith("event:"), "event_not_allowed")
        _require("aliases" not in subject or isinstance(subject.get("aliases"), list),
                 "subject_aliases_not_list")


def _validateFacts(facts: Any) -> None:
    _require(isinstance(facts, list), "facts_not_list")
    _require(len(facts) <= MAX_FACTS, "count_exceeds:facts")
    for fact in facts:
        _checkFields(fact, _FACT_FIELDS, "fact")
        for required in ("subjectLabel", "predicate", "object"):
            _require(bool(str(fact.get(required) or "").strip()),
                     "fact_%s_missing" % required)
        recordKind = str(fact.get("recordKind") or "triple")
        _require(recordKind != "event", "event_not_allowed")
        _require(str(fact.get("predicate") or "") not in _EVENT_PREDICATES,
                 "event_not_allowed")
        _require("qualifier" not in fact or isinstance(fact.get("qualifier"), dict),
                 "fact_qualifier_not_object")
        _require("sourceSpan" not in fact or isinstance(fact.get("sourceSpan"), dict),
                 "fact_source_span_not_object")


def validatePack(pack: Dict[str, Any],
                 requireSchemaVersion: Optional[int] = None) -> Dict[str, Any]:
    """闭集/版本/摘要/限额校验；返回读数报告（contentDigest 供 registry 用）。"""
    _require(isinstance(pack, dict), "pack_not_object")
    unknown = set(pack) - _TOP_FIELDS
    if unknown:
        raise PackValidationError("unknown_field:top:%s" % sorted(unknown)[0])
    _require(pack.get("format") == PACK_FORMAT, "format_mismatch")
    version = pack.get("formatVersion")
    _require(version in SUPPORTED_FORMAT_VERSIONS, "formatVersionUnsupported")
    if version == 2 and requireSchemaVersion is not None:
        _require(int(requireSchemaVersion) >= V2_REQUIRED_SCHEMA_VERSION,
                 "external_keys_unsupported")
    _require(bool(str(pack.get("packId") or "").strip()), "packId_missing")
    _require(bool(str(pack.get("packVersion") or "").strip()), "packVersion_missing")

    inventory = pack.get("inventory")
    _checkFields(inventory, _INVENTORY_FIELDS, "inventory")
    _require(isinstance(inventory.get("sections"), dict), "inventory_sections_missing")
    unknownSections = set(inventory["sections"]) - {"terms", "subjects", "facts"}
    if unknownSections:
        raise PackValidationError(
            "unknown_field:sections:%s" % sorted(unknownSections)[0])

    _validateTerms(pack.get("terms") or [])
    _validateSubjects(pack.get("subjects") or [], int(version))
    _validateFacts(pack.get("facts") or [])

    actual = sectionDigests(pack)
    for name, expected in actual.items():
        provided = inventory["sections"].get(name)
        _checkFields(provided, _SECTION_FIELDS, "section")
        count = provided.get("count")
        _require(isinstance(count, int) and count == expected["count"],
                 "count_mismatch:%s" % name)
        _require(str(provided.get("sha256") or "") == expected["sha256"],
                 "checksum_mismatch:%s" % name)
    _require(str(inventory.get("digest") or "") == packDigest(pack),
             "checksum_mismatch:pack")
    return {
        "formatVersion": int(version),
        "contentDigest": contentDigest(pack),
        "packDigest": packDigest(pack),
        "sections": actual,
        "counts": {name: expected["count"] for name, expected in actual.items()},
    }


def validatePackBytes(data: bytes, requireSchemaVersion: Optional[int] = None
                      ) -> Dict[str, Any]:
    if len(data) > MAX_PACK_BYTES:
        raise PackTooLarge("pack_too_large")
    try:
        pack = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PackValidationError("invalid_json") from exc
    return validatePack(pack, requireSchemaVersion=requireSchemaVersion)


def readBounded(stream: Any, limit: int = MAX_PACK_BYTES) -> bytes:
    """同步有界读取：超限点立即停（不信 Content-Length）。"""
    chunks = []
    total = 0
    while True:
        chunk = stream.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise PackTooLarge("pack_too_large")
        chunks.append(chunk)
    return b"".join(chunks)


async def readBoundedAsync(stream: Any, limit: int = MAX_PACK_BYTES) -> bytes:
    """异步有界读取：逐块累计，超限立即抛错断流。"""
    chunks = []
    total = 0
    async for chunk in stream:
        total += len(chunk)
        if total > limit:
            raise PackTooLarge("pack_too_large")
        chunks.append(chunk)
    return b"".join(chunks)
