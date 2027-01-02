# -*- coding: utf-8 -*-
"""knowledge_pack_import 全部 SQL 面走 TenantConnection（Batch 3 余量）。"""

from __future__ import annotations

import inspect

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology import knowledge_pack_import as packImport


def _pack():
    from neurova.knowledge.ontology.knowledge_pack import sealPack

    return sealPack({
        "format": "neurova-knowledge-pack", "formatVersion": 1,
        "packId": "acme.tc", "packVersion": "2026.12.1",
        "license": "", "upstream": "", "createdAt": "2026-12-05T00:00:00+00:00",
        "inventory": {"tenantId": "tenant_src", "agentId": "agent_src",
                      "sections": {}, "digest": "",
                      "vectorManifest": {"engine": "", "note": "diagnostic"}},
        "terms": [{"termId": "Order", "kind": "concept", "label": "订单"}],
        "subjects": [{"label": "订单M", "aliases": []}],
        "facts": [{
            "subjectLabel": "订单M", "predicate": "located_in", "object": "上海",
            "content": "订单M located_in 上海", "qualifier": {},
            "validFrom": None, "validUntil": None, "category": "",
            "relationKind": "literal", "recordKind": "triple",
            "sourceCreatedAt": None, "sourceModifiedAt": None,
        }],
    })


def test_knowledgePackImportSqlSitesUseTenantConnection():
    for fn in (
        packImport._baseline,
        packImport.precheckPack,
        packImport.importKnowledgePack,
        packImport.verifyKnowledgePack,
    ):
        source = inspect.getsource(fn)
        assert "TenantConnection" in source, fn.__name__
        assert "tenant_sql_where" not in source, fn.__name__
        assert "store._conn.execute" not in source, fn.__name__
    for fn in (packImport._baseline, packImport.precheckPack,
               packImport.verifyKnowledgePack):
        assert "tenantSqlPredicate" in inspect.getsource(fn), fn.__name__
    assert ":__tenantScope" in inspect.getsource(packImport.importKnowledgePack)


def test_knowledgePackImportAndVerifyAreTenantScoped():
    store = KnowledgeFactStore(":memory:")
    try:
        pack = _pack()
        receipt = packImport.importKnowledgePack(
            store, pack, targetTenantId="tenant_dst", targetAgentId="agent_dst",
            tenantMapping={"from": "tenant_src", "to": "tenant_dst"},
        )
        assert receipt["factsAdded"] == 1
        own = packImport.verifyKnowledgePack(
            store, tenantId="tenant_dst", packId="acme.tc",
            packVersion="2026.12.1", pack=pack,
        )
        other = packImport.verifyKnowledgePack(
            store, tenantId="tenant_other", packId="acme.tc",
            packVersion="2026.12.1", pack=pack,
        )
        assert own["integrity"] == "ok"
        assert other["integrity"] == "missing"
    finally:
        store.close()