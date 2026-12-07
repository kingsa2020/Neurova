# -*- coding: utf-8 -*-
"""AH-6 E2b 红灯：按 entry 的最小事件读面。"""

from __future__ import annotations

import pytest

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore

AGENT = "agent_ah6_e2b"
TENANT = "default"
KID = "kid_e2b"


def _item():
    text = "2026-12-05 张伟与李娜开会"
    return {
        "knowledge_id": KID, "title": "会议", "content": text,
        "agent_id": AGENT, "tenant_id": TENANT, "tenant_explicit": True,
        "chunks": [{"index": 0, "content": text, "char_start": 0, "char_end": len(text)}],
    }


def _data(participants=("张伟", "李娜")):
    return {"entities": [{"label": p, "references": [1]} for p in participants],
            "relations": []}


@pytest.fixture()
def store():
    s = KnowledgeFactStore(":memory:")
    yield s
    s.close()


def test_eventsForEntryReturnsParticipantsTimesAndSpan(store, monkeypatch):
    from neurova.knowledge.foundation.event_abox import eventsForEntry, projectEventAbox

    monkeypatch.setenv("NEUROVA_ONTOLOGY_EVENT_ABOX", "on")
    projectEventAbox(_item(), _data(), [{"id": 1, "chunk_index": 0}], store)
    events = eventsForEntry(store, AGENT, TENANT, KID)
    assert len(events) == 1
    event = events[0]
    assert event["chunk_index"] == 0
    assert event["participants"] == ["张伟", "李娜"]
    assert event["times"] == ["2026-12-05"]
    assert all(item["source_span"] for item in event["facts"] if item["predicate"] == "hasParticipant")


def test_eventsForEntryIsTenantScoped(store, monkeypatch):
    from neurova.knowledge.foundation.event_abox import eventsForEntry, projectEventAbox

    monkeypatch.setenv("NEUROVA_ONTOLOGY_EVENT_ABOX", "on")
    projectEventAbox(_item(), _data(), [{"id": 1, "chunk_index": 0}], store)
    assert eventsForEntry(store, AGENT, TENANT, KID)
    assert eventsForEntry(store, AGENT, "tenant_other", KID) == []
    with pytest.raises(ValueError):
        eventsForEntry(store, AGENT, "   ", KID)


def test_eventsForEntryExcludesRetractedParticipant(store, monkeypatch):
    from neurova.knowledge.foundation.event_abox import eventsForEntry, projectEventAbox

    monkeypatch.setenv("NEUROVA_ONTOLOGY_EVENT_ABOX", "on")
    contentItems = [{"id": 1, "chunk_index": 0}]
    projectEventAbox(_item(), _data(), contentItems, store)
    projectEventAbox(_item(), _data(("张伟",)), contentItems, store)
    events = eventsForEntry(store, AGENT, TENANT, KID)
    assert events[0]["participants"] == ["张伟"]
    assert events[0]["times"] == ["2026-12-05"]


def test_eventsForEntryUnknownReturnsEmpty(store):
    from neurova.knowledge.foundation.event_abox import eventsForEntry

    assert eventsForEntry(store, AGENT, TENANT, "kid_missing") == []


def test_eventsEndpointConsumesReadFace(store, monkeypatch):
    """生产消费点：GET /ontology/events 经 _ontologyParts 读同一 store。"""
    import asyncio

    from neurova.api.endpoints import knowledge_ontology_read as ko
    from neurova.knowledge.foundation.event_abox import projectEventAbox

    monkeypatch.setenv("NEUROVA_ONTOLOGY_EVENT_ABOX", "on")
    projectEventAbox(_item(), _data(), [{"id": 1, "chunk_index": 0}], store)
    monkeypatch.setattr(ko, "_ontologyParts", lambda: (store, None, None))
    result = asyncio.run(ko.list_ontology_events(
        entry_id=KID, agent_id=AGENT,
        current_user={"tenant_id": TENANT, "role": "user", "user_id": "u1"},
    ))
    items = result["data"]["items"]
    assert len(items) == 1
    assert items[0]["participants"] == ["张伟", "李娜"]
    with pytest.raises(Exception):
        asyncio.run(ko.list_ontology_events(
            entry_id="", agent_id=AGENT,
            current_user={"tenant_id": TENANT, "role": "user", "user_id": "u1"},
        ))
