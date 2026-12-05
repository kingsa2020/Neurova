# -*- coding: utf-8 -*-
"""D-24 翻 on 前置红灯：延迟直方图、rebuild_same、租户白名单。"""

from __future__ import annotations

import pytest

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore

AGENT = "agent_d24_flip"
TENANT = "tenant_d24_a"


def _item(tenant=TENANT):
    text = "2026-12-05 张伟与李娜开会"
    return {"knowledge_id": "kid_d24_flip", "title": "会议", "content": text,
            "agent_id": AGENT, "tenant_id": tenant, "tenant_explicit": True,
            "chunks": [{"index": 0, "content": text,
                        "char_start": 0, "char_end": len(text)}]}


def _data(participants=("张伟", "李娜")):
    return {"entities": [{"label": p, "references": [1]} for p in participants],
            "relations": []}


@pytest.fixture()
def store():
    s = KnowledgeFactStore(":memory:")
    yield s
    s.close()


def _sample(name, labels):
    from prometheus_client import REGISTRY

    return REGISTRY.get_sample_value(name, labels)


def test_durationHistogramOnlyWhenModeRuns(store, monkeypatch):
    from neurova.knowledge.foundation.event_abox import projectEventAbox

    monkeypatch.setenv("NEUROVA_ONTOLOGY_EVENT_ABOX", "off")
    projectEventAbox(_item(), _data(), [{"id": 1, "chunk_index": 0}], store)
    assert _sample("neurova_event_abox_duration_seconds_count",
                   {"mode": "off", "phase": "build"}) is None

    monkeypatch.setenv("NEUROVA_ONTOLOGY_EVENT_ABOX", "shadow")
    projectEventAbox(_item(), _data(), [{"id": 1, "chunk_index": 0}], store)
    assert _sample("neurova_event_abox_duration_seconds_count",
                   {"mode": "shadow", "phase": "build"}) >= 1

    monkeypatch.setenv("NEUROVA_ONTOLOGY_EVENT_ABOX", "on")
    projectEventAbox(_item(), _data(), [{"id": 1, "chunk_index": 0}], store)
    assert _sample("neurova_event_abox_duration_seconds_count",
                   {"mode": "on", "phase": "write"}) >= 1


def test_rebuildSameAndChangedCounters(store, monkeypatch):
    from neurova.knowledge.foundation.event_abox import projectEventAbox

    monkeypatch.setenv("NEUROVA_ONTOLOGY_EVENT_ABOX", "on")
    contentItems = [{"id": 1, "chunk_index": 0}]
    first = projectEventAbox(_item(), _data(), contentItems, store)
    assert first["rebuildSame"] == 0 and first["rebuildChanged"] == 0
    same = projectEventAbox(_item(), _data(), contentItems, store)
    assert same["rebuildSame"] == 1 and same["rebuildChanged"] == 0
    changed = projectEventAbox(_item(), _data(("张伟",)), contentItems, store)
    assert changed["rebuildChanged"] == 1


def test_tenantWhitelistBlocksUnlistedTenant(store, monkeypatch):
    from neurova.knowledge.foundation.event_abox import projectEventAbox

    monkeypatch.setenv("NEUROVA_ONTOLOGY_EVENT_ABOX", "on")
    monkeypatch.setenv("NEUROVA_ONTOLOGY_EVENT_ABOX_TENANTS", TENANT)
    blocked = projectEventAbox(_item("tenant_d24_b"), _data(),
                               [{"id": 1, "chunk_index": 0}], store)
    assert blocked.get("skippedTenant") == 1
    assert store.searchableFacts(agentId=AGENT, tenantId="tenant_d24_b",
                                 includeEvents=True) == []
    allowed = projectEventAbox(_item(), _data(), [{"id": 1, "chunk_index": 0}], store)
    assert allowed["events"] == 1
    assert store.searchableFacts(agentId=AGENT, tenantId=TENANT, includeEvents=True)

def test_noPayloadCountsTriggerAndDrop(store, monkeypatch):
    from prometheus_client import REGISTRY
    from neurova.knowledge.foundation.event_abox import projectEventAbox

    monkeypatch.setenv("NEUROVA_ONTOLOGY_EVENT_ABOX", "shadow")
    monkeypatch.delenv("NEUROVA_ONTOLOGY_EVENT_ABOX_TENANTS", raising=False)
    item = {"knowledge_id": "kid_nopayload", "title": "空白", "content": "没有任何人名或日期",
            "agent_id": AGENT, "tenant_id": TENANT, "tenant_explicit": True,
            "chunks": [{"index": 0, "content": "没有任何人名或日期"}]}
    summary = projectEventAbox(item, {"entities": [], "relations": []},
                               [{"id": 1, "chunk_index": 0}], store)
    assert summary["dropped"] == 1 and summary["events"] == 0
    assert REGISTRY.get_sample_value(
        "neurova_event_abox_triggers_total", {"mode": "shadow"}) >= 1
