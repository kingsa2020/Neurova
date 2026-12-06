# -*- coding: utf-8 -*-
"""AH-9 P1 红灯：知识包格式 v1/闭集/canonical 摘要/版本矩阵/限额。"""

from __future__ import annotations

import io
import json

import pytest


def _basePack():
    return {
        "format": "neurova-knowledge-pack", "formatVersion": 1,
        "packId": "acme.kb", "packVersion": "2026.12.1",
        "license": "internal", "upstream": "", "createdAt": "2026-12-05T00:00:00+00:00",
        "inventory": {
            "tenantId": "tenant_a", "agentId": "agent_a",
            "sections": {}, "digest": "",
            "vectorManifest": {"engine": "test", "note": "diagnostic"},
        },
        "terms": [{"termId": "Order", "kind": "concept", "label": "订单"}],
        "subjects": [{"label": "订单M", "aliases": ["M"]}],
        "facts": [{
            "subjectLabel": "订单M", "predicate": "has_state", "object": "created",
            "content": "订单M has_state created", "qualifier": {},
            "validFrom": None, "validUntil": None, "category": "",
            "relationKind": "literal", "recordKind": "triple",
            "sourceCreatedAt": None, "sourceModifiedAt": None,
            "sourceSpan": {"start": 0, "end": 10},
        }],
    }


def _sealed():
    from neurova.knowledge.ontology.knowledge_pack import sealPack

    return sealPack(_basePack())


def test_sealValidateAndContentDigestStable():
    from neurova.knowledge.ontology.knowledge_pack import contentDigest, validatePack

    pack = _sealed()
    report = validatePack(pack)
    assert report["formatVersion"] == 1
    digest = contentDigest(pack)
    assert len(digest) == 64

    shuffled = _sealed()
    shuffled["facts"] = list(reversed(shuffled["facts"]))
    shuffled["terms"] = list(reversed(shuffled["terms"]))
    shuffled["subjects"] = list(reversed(shuffled["subjects"]))
    assert contentDigest(shuffled) == digest, "数组顺序不得改变 contentDigest"

    moved = _sealed()
    moved["createdAt"] = "2026-12-06T00:00:00+00:00"
    moved["inventory"]["vectorManifest"] = {"engine": "other", "note": "x"}
    assert contentDigest(moved) == digest, "createdAt/vectorManifest 不得进 contentDigest"


def test_tamperDetectedBySectionAndPackDigest():
    from neurova.knowledge.ontology.knowledge_pack import PackValidationError, validatePack

    pack = _sealed()
    pack["facts"][0]["object"] = "paid"
    with pytest.raises(PackValidationError, match="checksum_mismatch:facts"):
        validatePack(pack)

    pack = _sealed()
    pack["inventory"]["digest"] = "0" * 64
    with pytest.raises(PackValidationError, match="checksum_mismatch:pack"):
        validatePack(pack)


def test_closedFieldWhitelist():
    from neurova.knowledge.ontology.knowledge_pack import PackValidationError, validatePack

    pack = _sealed()
    pack["unknown"] = 1
    with pytest.raises(PackValidationError, match="unknown_field"):
        validatePack(pack)

    pack = _sealed()
    pack["facts"][0]["confidence"] = 0.9
    with pytest.raises(PackValidationError, match="unknown_field"):
        validatePack(pack)

    pack = _basePack()
    pack["subjects"][0]["externalKey"] = "source:x:1"
    from neurova.knowledge.ontology.knowledge_pack import sealPack

    with pytest.raises(PackValidationError, match="unknown_field"):
        validatePack(sealPack(pack))

    pack = _sealed()
    pack["facts"][0]["recordKind"] = "event"
    from neurova.knowledge.ontology.knowledge_pack import sealPack

    with pytest.raises(PackValidationError, match="event"):
        validatePack(sealPack(pack))


def test_versionMatrix():
    from neurova.knowledge.ontology.knowledge_pack import (
        PackValidationError, sealPack, validatePack,
    )

    v3 = _basePack()
    v3["formatVersion"] = 3
    with pytest.raises(PackValidationError, match="formatVersionUnsupported"):
        validatePack(sealPack(v3))

    v2 = _basePack()
    v2["formatVersion"] = 2
    v2["subjects"][0].update({"externalKey": "source:x:1", "type": "Order"})
    sealed = sealPack(v2)
    with pytest.raises(PackValidationError, match="external_keys_unsupported"):
        validatePack(sealed, requireSchemaVersion=60)
    report = validatePack(sealed, requireSchemaVersion=61)
    assert report["formatVersion"] == 2


def testLimitsAndBoundedReader():
    from neurova.knowledge.ontology import knowledge_pack as kp

    with pytest.raises(kp.PackTooLarge):
        kp.validatePackBytes(b"x" * (kp.MAX_PACK_BYTES + 1))
    with pytest.raises(kp.PackTooLarge):
        kp.readBounded(io.BytesIO(b"x" * (kp.MAX_PACK_BYTES + 1)), kp.MAX_PACK_BYTES)

    pack = _sealed()
    old = kp.MAX_FACTS
    kp.MAX_FACTS = 0
    try:
        data = json.dumps(pack).encode("utf-8")
        with pytest.raises(kp.PackValidationError, match="count_exceeds:facts"):
            kp.validatePackBytes(data)
    finally:
        kp.MAX_FACTS = old


def test_validateEndpointConsumesValidator(monkeypatch):
    import asyncio

    from fastapi import HTTPException
    from neurova.api.endpoints import knowledge_ontology as ko

    monkeypatch.setenv("NEUROVA_ONTOLOGY_KNOWLEDGE_PACK", "full")
    pack = _sealed()
    raw = json.dumps(pack).encode("utf-8")

    class _Req:
        headers = {}

        async def stream(self):
            yield raw

    result = asyncio.run(ko.validate_knowledge_pack(
        _Req(), {"role": "admin", "tenant_id": "default", "user_id": "1"}))
    assert result["data"]["formatVersion"] == 1
    with pytest.raises(HTTPException):
        asyncio.run(ko.validate_knowledge_pack(
            _Req(), {"role": "user", "tenant_id": "default", "user_id": "2"}))
