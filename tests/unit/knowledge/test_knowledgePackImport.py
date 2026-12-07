# -*- coding: utf-8 -*-
"""AH-9 P3 红灯：导入预检/dedupe/profile/v63 registry/verify。"""

from __future__ import annotations

import pytest

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry


@pytest.fixture()
def store():
    s = KnowledgeFactStore(":memory:")
    yield s
    s.close()


def _pack(facts, subjects=None, terms=None, version=1, tenant="tenant_src"):
    from neurova.knowledge.ontology.knowledge_pack import sealPack

    pack = {
        "format": "neurova-knowledge-pack", "formatVersion": version,
        "packId": "acme.kb", "packVersion": "2026.12.1",
        "license": "", "upstream": "", "createdAt": "2026-12-05T00:00:00+00:00",
        "inventory": {"tenantId": tenant, "agentId": "agent_src",
                      "sections": {}, "digest": "",
                      "vectorManifest": {"engine": "", "note": "diagnostic"}},
        "terms": terms if terms is not None else [
            {"termId": "Order", "kind": "concept", "label": "订单"}],
        "subjects": subjects if subjects is not None else [
            {"label": "订单M", "aliases": []}],
        "facts": facts,
    }
    return sealPack(pack)


_FACT = {
    "subjectLabel": "订单M", "predicate": "located_in", "object": "上海",
    "content": "订单M located_in 上海", "qualifier": {}, "validFrom": None,
    "validUntil": None, "category": "", "relationKind": "literal",
    "recordKind": "triple", "sourceCreatedAt": None, "sourceModifiedAt": None,
}


def _seed_existing(store):
    key = store.upsertSubject("agent_dst", "订单M", tenantId="tenant_dst")
    store.upsertFact("agent_dst", key, "located_in", "上海",
                     "订单M located_in 上海", contentKey="订单Mlocated_in上海",
                     tenantId="tenant_dst")
    store.upsertFact("agent_dst", key, "near_xyz", "北京",
                     "订单M位于上海", tenantId="tenant_dst")


def test_precheckSkipsDedupeAndRejectsCrossTriple(store):
    from neurova.knowledge.ontology.knowledge_pack_import import (
        precheckPack,
    )

    _seed_existing(store)
    fact = dict(_FACT)
    cross = dict(_FACT, predicate="near_xyz", object="上海")
    report = precheckPack(store, _pack([fact, cross], tenant="tenant_dst"),
                          targetTenantId="tenant_dst",
                          targetAgentId="agent_dst")
    assert report["factsDeduped"] == 1
    assert report["contentConflicts"] == 1
    assert report["tripleConflicts"] == 0


def test_import_writesViaAdmissionProfileAndRegisters(store):
    from neurova.knowledge.ontology.knowledge_pack_import import importKnowledgePack

    receipt = importKnowledgePack(
        store, _pack([_FACT]), targetTenantId="tenant_dst",
        targetAgentId="agent_dst",
        tenantMapping={"from": "tenant_src", "to": "tenant_dst"})
    assert receipt["factsAdded"] == 1
    assert receipt["checksumOk"] is True
    assert receipt["conflictJudgement"] == "skipped"
    assert store.searchableFacts(agentId="agent_dst", tenantId="tenant_dst")
    with store._lock:
        row = store._conn.execute(
            "SELECT content_digest, source_tenant_id FROM knowledge_pack_registry"
            " WHERE tenant_id = 'tenant_dst'").fetchone()
    assert row is not None and row["source_tenant_id"] == "tenant_src"


def test_reimportIsIdempotent(store):
    from neurova.knowledge.ontology.knowledge_pack_import import importKnowledgePack

    kwargs = dict(targetTenantId="tenant_dst", targetAgentId="agent_dst",
                  tenantMapping={"from": "tenant_src", "to": "tenant_dst"})
    first = importKnowledgePack(store, _pack([_FACT]), **kwargs)
    second = importKnowledgePack(store, _pack([_FACT]), **kwargs)
    assert first["subjectsAdded"] == 1 and first["factsAdded"] == 1
    assert second["subjectsAdded"] == 0 and second["factsAdded"] == 0
    assert second["factsDeduped"] == 1


def test_importRejectsAllHasStateFacts(store):
    from neurova.knowledge.ontology.knowledge_pack import PackValidationError
    from neurova.knowledge.ontology.knowledge_pack_import import importKnowledgePack

    stateFact = dict(_FACT, predicate="has_state", object="paid",
                     content="订单M 状态 paid")
    with pytest.raises(PackValidationError, match="state_plan_import_unsupported"):
        importKnowledgePack(
            store, _pack([stateFact]), targetTenantId="tenant_dst",
            targetAgentId="agent_dst",
            tenantMapping={"from": "tenant_src", "to": "tenant_dst"})


def test_import_tenantMismatchRequiresMapping(store):
    from neurova.knowledge.ontology.knowledge_pack_import import (
        PackValidationError, importKnowledgePack,
    )

    with pytest.raises(PackValidationError, match="tenant_mismatch"):
        importKnowledgePack(store, _pack([_FACT]), targetTenantId="tenant_other",
                            targetAgentId="agent_dst")


def test_packImportProfileClosesConflictAndDerivation(store):
    from neurova.knowledge.foundation.admission import KnowledgeAdmissionGate

    defaultGate = KnowledgeAdmissionGate(store)
    importGate = KnowledgeAdmissionGate(store, profile="pack_import")
    assert "conflict_judgement" in defaultGate.pendingSegments()
    assert "conflict_judgement" not in importGate.pendingSegments()


def test_packImportWritesRivalObjectsWithoutConflictJudgement(store):
    from neurova.knowledge.ontology.knowledge_pack_import import importKnowledgePack

    rival = dict(_FACT, object="北京", content="订单M located_in 北京")
    receipt = importKnowledgePack(
        store, _pack([_FACT, rival]), targetTenantId="tenant_dst",
        targetAgentId="agent_dst",
        tenantMapping={"from": "tenant_src", "to": "tenant_dst"})
    assert receipt["factsAdded"] == 2
    assert receipt["conflictJudgement"] == "skipped"
    facts = store.searchableFacts(agentId="agent_dst", tenantId="tenant_dst")
    assert len([f for f in facts if f.get("predicate_term_id") == "located_in"]) == 2


def test_verifyDetectsTermDrift(store):
    from neurova.knowledge.ontology.knowledge_pack_export import buildKnowledgePack
    from neurova.knowledge.ontology.knowledge_pack_import import (
        importKnowledgePack, verifyKnowledgePack,
    )

    importKnowledgePack(store, _pack([_FACT]), targetTenantId="tenant_dst",
                        targetAgentId="agent_dst",
                        tenantMapping={"from": "tenant_src", "to": "tenant_dst"})
    with store._lock, store._conn:
        store._conn.execute(
            "UPDATE ontology_terms SET label = '订单改'"
            " WHERE tenant_id = 'tenant_dst' AND term_id = 'Order'")
    rebuilt, _stats = buildKnowledgePack(
        store, OntologyTermRegistry(store), tenantId="tenant_dst",
        agentId="agent_dst", packId="acme.kb", packVersion="2026.12.1",
        formatVersion=1, schemaVersion=63)
    result = verifyKnowledgePack(store, tenantId="tenant_dst", packId="acme.kb",
                                 packVersion="2026.12.1", pack=rebuilt)
    assert result["integrity"] == "drift"
    assert result["termsDrift"] == ["Order"]


def test_importPackEndpoint(store):
    import asyncio
    import json

    from starlette.requests import Request

    from neurova.api.endpoints import knowledge_ontology_knowledge_pack as ko

    monkey = pytest.MonkeyPatch()
    monkey.setenv("NEUROVA_ONTOLOGY_KNOWLEDGE_PACK", "full")
    monkey.setattr(ko, "_ontologyParts", lambda: (store, OntologyTermRegistry(store), None))
    dropped = []
    monkey.setattr(ko, "_dropKnowledgePackScope",
                   lambda tenant, agent: dropped.append((tenant, agent)) or {"files": 1})
    from neurova.core.metrics import get_metrics

    importsBefore = get_metrics().knowledge_pack_imports_total._value.get()
    payload = json.dumps({
        "pack": _pack([_FACT]), "targetTenantId": "tenant_dst",
        "targetAgentId": "agent_dst",
        "tenantMapping": {"from": "tenant_src", "to": "tenant_dst"},
    }).encode("utf-8")

    async def receive():
        return {"type": "http.request", "body": payload, "more_body": False}

    request = Request({"type": "http", "method": "POST", "path": "/",
                       "headers": [], "client": ("127.0.0.1", 1234)}, receive)
    result = asyncio.run(ko.import_knowledge_pack(
        request, current_user={"role": "admin", "tenant_id": "tenant_dst",
                               "user_id": "1"}))
    assert result["data"]["factsAdded"] == 1
    assert result["data"]["indexDrop"] == {"files": 1}
    assert dropped == [("tenant_dst", "agent_dst")]
    assert get_metrics().knowledge_pack_imports_total._value.get() == importsBefore + 1
    monkey.undo()


def test_verifyPackEndpoint(store):
    import asyncio

    from neurova.api.endpoints import knowledge_ontology_knowledge_pack as ko
    from neurova.knowledge.ontology.knowledge_pack_import import importKnowledgePack

    monkey = pytest.MonkeyPatch()
    monkey.setenv("NEUROVA_ONTOLOGY_KNOWLEDGE_PACK", "full")
    monkey.setattr(ko, "_ontologyParts", lambda: (store, OntologyTermRegistry(store), None))
    importKnowledgePack(store, _pack([_FACT]), targetTenantId="tenant_dst",
                        targetAgentId="agent_dst",
                        tenantMapping={"from": "tenant_src", "to": "tenant_dst"})
    result = asyncio.run(ko.verify_knowledge_pack(
        pack_id="acme.kb", pack_version="2026.12.1", agent_id="agent_dst",
        tenant_id="tenant_dst",
        current_user={"role": "admin", "tenant_id": "tenant_dst", "user_id": "1"}))
    assert result["data"]["integrity"] == "ok"
    monkey.undo()
