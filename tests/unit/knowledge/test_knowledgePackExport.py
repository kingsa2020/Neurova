# -*- coding: utf-8 -*-
"""AH-9 P2 红灯：知识包导出快照/subjects/格式版本/admin 下载与跨租户审计。"""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi import HTTPException

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

AGENT = "agent_ah9_p2"
TENANT = "default"


@pytest.fixture()
def store():
    s = KnowledgeFactStore(":memory:")
    yield s
    s.close()


@pytest.fixture()
def seeded(store):
    from neurova.knowledge.foundation.event_abox import projectEventAbox

    registry = OntologyTermRegistry(store)
    registry.register("Order", "concept", label="订单")
    key = store.upsertSubject(AGENT, "订单M", typeTermId="Order", tenantId=TENANT)
    keyed = store.upsertSubject(AGENT, "订单N", externalKey="source:erp:9",
                                typeTermId="Order", tenantId=TENANT)
    store.upsertFact(AGENT, key, "located_in", "上海", "订单M located_in 上海",
                     tenantId=TENANT)
    store.upsertFact(AGENT, key, "derived_rel", "X", "订单M derived_rel X",
                     qualifier={"derived_by": "rule:r1"}, tenantId=TENANT)
    store.upsertFact(AGENT, key, "shared_rel", "Y", "订单M shared_rel Y",
                     qualifier={"shared_from": "tenant_src"}, tenantId=TENANT)
    store.upsertFact(AGENT, keyed, "located_in", "北京", "订单N located_in 北京",
                     tenantId=TENANT)
    item = {"knowledge_id": "kid_p2", "title": "会议", "content": "2026-12-05 张伟开会",
            "agent_id": AGENT, "tenant_id": TENANT, "tenant_explicit": True,
            "chunks": [{"index": 0, "content": "2026-12-05 张伟开会",
                        "char_start": 0, "char_end": 14}]}
    import os
    os.environ["NEUROVA_ONTOLOGY_EVENT_ABOX"] = "on"
    projectEventAbox(item, {"entities": [{"label": "张伟", "references": [1]}],
                            "relations": []}, [{"id": 1, "chunk_index": 0}], store)
    return store, registry


def test_exportSnapshotExcludesEventDerivedShared(seeded):
    from neurova.knowledge.ontology.knowledge_pack import validatePack
    from neurova.knowledge.ontology.knowledge_pack_export import buildKnowledgePack

    store, registry = seeded
    pack, stats = buildKnowledgePack(
        store, registry, tenantId=TENANT, agentId=AGENT,
        packId="acme.kb", packVersion="2026.12.1", formatVersion=1)
    validatePack(pack)
    predicates = {f["predicate"] for f in pack["facts"]}
    assert predicates == {"located_in"}, "event/derived/shared 事实不得入包"
    assert stats["eventsSkipped"] >= 1
    assert stats["derivedSkipped"] >= 1 and stats["sharedSkipped"] >= 1
    assert all("externalKey" not in s and "type" not in s for s in pack["subjects"])
    assert all(s["label"] != "事件" and not s["label"].startswith("事件#")
               for s in pack["subjects"])


def test_exportV2CarriesExternalKeyAndType(seeded):
    from neurova.knowledge.ontology.knowledge_pack_export import (
        PackValidationError, buildKnowledgePack,
    )

    store, registry = seeded
    pack, _ = buildKnowledgePack(
        store, registry, tenantId=TENANT, agentId=AGENT,
        packId="acme.kb", packVersion="2026.12.1", formatVersion=2)
    subjects = {s["label"]: s for s in pack["subjects"]}
    assert subjects["订单N"]["externalKey"] == "source:erp:9"
    assert subjects["订单N"]["type"] == "Order"
    with pytest.raises(PackValidationError, match="external_keys_unsupported"):
        buildKnowledgePack(
            store, registry, tenantId=TENANT, agentId=AGENT,
            packId="acme.kb", packVersion="2026.12.1", formatVersion=2,
            schemaVersion=60)


def test_exportEndpointAdminDownloadAndCrossTenantAudit(seeded, monkeypatch):
    from neurova.api.endpoints import knowledge_ontology_knowledge_pack as ko

    store, registry = seeded
    monkeypatch.setenv("NEUROVA_ONTOLOGY_KNOWLEDGE_PACK", "full")
    monkeypatch.setattr(ko, "_ontologyParts", lambda: (store, registry, None))
    admin = {"role": "admin", "tenant_id": TENANT, "user_id": "1", "username": "a"}
    response = asyncio.run(ko.export_knowledge_pack(
        agent_id=AGENT, pack_id="acme.kb", pack_version="2026.12.1",
        format_version=1, tenant_id="", current_user=admin))
    payload = json.loads(response.body)
    assert payload["format"] == "neurova-knowledge-pack"
    assert "attachment" in response.headers.get("content-disposition", "")
    with pytest.raises(HTTPException):
        asyncio.run(ko.export_knowledge_pack(
            agent_id=AGENT, pack_id="acme.kb", pack_version="2026.12.1",
            format_version=1, tenant_id="",
            current_user={"role": "user", "tenant_id": TENANT, "user_id": "2"}))

    asyncio.run(ko.export_knowledge_pack(
        agent_id=AGENT, pack_id="acme.kb", pack_version="2026.12.2",
        format_version=1, tenant_id="tenant_other", current_user=admin))
    rows = store._conn.execute(
        "SELECT COUNT(*) FROM knowledge_activities"
        " WHERE activity_kind = 'knowledge_pack_export'").fetchone()
    assert rows[0] >= 1, "跨租户导出必须留审计活动"


def test_exportSkipsHasStateFacts(seeded):
    from neurova.knowledge.ontology.knowledge_pack_export import buildKnowledgePack

    store, registry = seeded
    key = store.resolveSubjectKey(AGENT, "订单M")
    store.upsertFact(AGENT, key, "has_state", "created", "订单M 状态 created",
                     tenantId=TENANT)
    pack, stats = buildKnowledgePack(
        store, registry, tenantId=TENANT, agentId=AGENT,
        packId="acme.kb", packVersion="2026.12.1", formatVersion=1)
    assert "has_state" not in {f["predicate"] for f in pack["facts"]}
    assert stats["hasStateSkipped"] >= 1
