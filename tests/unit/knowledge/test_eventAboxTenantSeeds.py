# -*- coding: utf-8 -*-
"""AH-6 E3 红灯：非 default 租户 upper-lite 播种/候选类型租户化/事件投影。"""

from __future__ import annotations

import pytest

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

AGENT = "agent_ah6_e3"
TENANT = "tenant_ah6_e3"
KID = "kid_e3"


def _item():
    text = "2026-12-05 张伟与李娜开会"
    return {
        "knowledge_id": KID, "title": "会议", "content": text,
        "agent_id": AGENT, "tenant_id": TENANT, "tenant_explicit": True,
        "chunks": [{"index": 0, "content": text, "char_start": 0, "char_end": len(text)}],
    }


def _data():
    return {"entities": [{"label": "张伟", "references": [1]},
                         {"label": "李娜", "references": [1]}], "relations": []}


@pytest.fixture()
def store():
    s = KnowledgeFactStore(":memory:")
    yield s
    s.close()


def test_ensureTenantSeedsIncludesUpperLite(store):
    from neurova.knowledge.ontology.validation import OntologyValidationReport

    registry = OntologyTermRegistry(store)
    report = OntologyValidationReport(registry)
    report.ensureTenantSeeds(TENANT)
    for termId in ("Event", "hasParticipant", "hasTime"):
        assert registry.term(termId, tenantId=TENANT), "%s 未随租户播种" % termId


def test_registeredTypesAreTenantScoped(store):
    from neurova.knowledge.graph_bridge import registeredNodeTypes

    registry = OntologyTermRegistry(store)
    registry.register("TenantOnlyConcept", "concept", label="租户独有",
                      tenantId=TENANT)
    assert "TenantOnlyConcept" in registeredNodeTypes(registry, TENANT)
    assert "TenantOnlyConcept" not in registeredNodeTypes(registry, "default")


def test_nonDefaultTenantEventProjection(store, monkeypatch):
    from neurova.knowledge.foundation.event_abox import eventsForEntry, projectEventAbox

    monkeypatch.setenv("NEUROVA_ONTOLOGY_EVENT_ABOX", "on")
    summary = projectEventAbox(_item(), _data(), [{"id": 1, "chunk_index": 0}], store)
    assert summary["events"] == 1 and summary["participants"] == 2
    facts = store.searchableFacts(agentId=AGENT, tenantId=TENANT, includeEvents=True)
    assert len(facts) == 3
    assert all(f["tenant_id"] == TENANT and f["record_kind"] == "event" for f in facts)
    events = eventsForEntry(store, AGENT, TENANT, KID)
    assert events and events[0]["participants"] == ["张伟", "李娜"]
    assert store.searchableFacts(agentId=AGENT, tenantId="default",
                                 includeEvents=True) == []
