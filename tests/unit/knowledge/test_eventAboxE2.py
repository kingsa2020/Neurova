# -*- coding: utf-8 -*-
"""AH-6 E2 红灯：事件 ABox 投影、内容身份、三态与读面隔离。

对齐合并文档 v6 §2.2(c)/§2.4 红 #8–#13、#16。
"""

from __future__ import annotations

import pytest

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore

AGENT = "agent_ah6_e2"
TENANT = "default"


def _item(chunks, kid="kid_e2"):
    return {
        "knowledge_id": kid, "title": "会议纪要", "content": "".join(
            str(c.get("content") or "") for c in chunks),
        "agent_id": AGENT, "tenant_id": TENANT, "tenant_explicit": True,
        "chunks": chunks,
    }


def _chunks(texts):
    return [{"index": i, "content": t, "char_start": 0, "char_end": len(t)}
            for i, t in enumerate(texts)]


def _data(*entities):
    return {"entities": [{"label": label, "references": list(refs)}
                         for label, refs in entities], "relations": []}


@pytest.fixture()
def store():
    s = KnowledgeFactStore(":memory:")
    yield s
    s.close()


def test_eventKeyStableAndTextSensitive():
    from neurova.knowledge.foundation.event_abox import eventKeyFor, eventLabelFor

    a = eventKeyFor("kid1", 0, "张伟 李娜 开会")
    b = eventKeyFor("kid1", 0, "张伟 李娜 开会")
    c = eventKeyFor("kid1", 0, "张伟 李娜 开会（改期）")
    assert a == b
    assert a != c
    assert a.startswith("event:") and "c:0" in a
    assert eventLabelFor(a).startswith("事件#")


def test_eventFactContentDiffersPerParticipantAndTime():
    from neurova.knowledge.foundation.event_abox import eventFactContent

    key = "event:abc#c:0#s:def"
    p1 = eventFactContent(key, "hasParticipant", "张伟", {"participant": "张伟"})
    p2 = eventFactContent(key, "hasParticipant", "李娜", {"participant": "李娜"})
    t1 = eventFactContent(key, "hasTime", "2026-12-05", {"time": "2026-12-05"})
    t2 = eventFactContent(key, "hasTime", "2026-12-06", {"time": "2026-12-06"})
    assert len({p1, p2, t1, t2}) == 4


def test_buildEventCandidatesFromChunksAndRefs():
    from neurova.knowledge.foundation.event_abox import buildEventCandidates

    item = _item(_chunks(["2026-12-05 张伟与李娜开会", "无关片段"]))
    data = _data(("张伟", [1]), ("李娜", [1]))
    candidates = buildEventCandidates(item, data, [{"id": 1, "chunk_index": 0}])
    assert len(candidates) == 1
    assert candidates[0]["participants"] == ["张伟", "李娜"]
    assert candidates[0]["times"] == ["2026-12-05"]


def test_buildEventCandidatesCoversChunksBeyondExtractionBudget():
    from neurova.knowledge.foundation.event_abox import buildEventCandidates

    texts = ["片段%d" % i for i in range(10)]
    texts[9] = "2026-12-09 末段会议"
    item = _item(_chunks(texts))
    candidates = buildEventCandidates(item, _data(("张伟", [1])), [{"id": 1, "chunk_index": 0}])
    indexes = sorted(c["chunk_index"] for c in candidates)
    assert 9 in indexes, "第 9 块（0-based）必须被事件构建覆盖"


def test_projectOffAndShadowDoNotWrite(store, monkeypatch):
    from neurova.knowledge.foundation.event_abox import projectEventAbox

    item = _item(_chunks(["2026-12-05 张伟与李娜开会"]))
    contentItems = [{"id": 1, "chunk_index": 0}]

    monkeypatch.setenv("NEUROVA_ONTOLOGY_EVENT_ABOX", "off")
    off = projectEventAbox(item, _data(("张伟", [1]), ("李娜", [1])),
                           contentItems, store)
    assert off["events"] == 0

    monkeypatch.setenv("NEUROVA_ONTOLOGY_EVENT_ABOX", "shadow")
    shadow = projectEventAbox(item, _data(("张伟", [1]), ("李娜", [1])),
                              contentItems, store)
    assert shadow["events"] == 1 and shadow["participants"] == 2
    assert store.listSubjects(AGENT, tenantId=TENANT) == []
    assert store.searchableFacts(agentId=AGENT, tenantId=TENANT) == []


def test_projectOnWritesEventFactsAndHidesFromReadSurfaces(store, monkeypatch):
    from neurova.knowledge.foundation.event_abox import projectEventAbox

    monkeypatch.setenv("NEUROVA_ONTOLOGY_EVENT_ABOX", "on")
    item = _item(_chunks(["2026-12-05 张伟与李娜开会"]))
    summary = projectEventAbox(item, _data(("张伟", [1]), ("李娜", [1])),
                               [{"id": 1, "chunk_index": 0}], store)
    assert summary["events"] == 1 and summary["participants"] == 2 and summary["times"] == 1
    assert store.searchableFacts(agentId=AGENT, tenantId=TENANT) == [], \
        "普通事实读面不得包含事件事实"
    assert store.listSubjects(AGENT, tenantId=TENANT) == [], \
        "普通主体读面不得包含事件主体"
    assert store.createBaseline(scopeKey=AGENT, tenantId=TENANT)["fact_count"] == 0
    facts = store.searchableFacts(agentId=AGENT, tenantId=TENANT, includeEvents=True)
    assert len(facts) == 3
    assert all(f["record_kind"] == "event" for f in facts)
    # 断言面：entry 锚 + span（断言在 lineage 表，facts 行只带计数）
    assert all(int(f.get("assertion_count") or 0) >= 1 for f in facts)
    for fact in facts:
        assertions = store.assertions(fact["fact_id"])
        assert assertions, "事件事实必须带断言"
        assert all(a.get("medium_ref", "").startswith("entry:") for a in assertions)
        assert all(a.get("source_span") for a in assertions)


def test_reprojectRetractsDisappearedParticipant(store, monkeypatch):
    from neurova.knowledge.foundation.event_abox import projectEventAbox

    monkeypatch.setenv("NEUROVA_ONTOLOGY_EVENT_ABOX", "on")
    item = _item(_chunks(["2026-12-05 张伟与李娜开会"]))
    contentItems = [{"id": 1, "chunk_index": 0}]
    projectEventAbox(item, _data(("张伟", [1]), ("李娜", [1])), contentItems, store)
    summary = projectEventAbox(item, _data(("张伟", [1])), contentItems, store)
    assert summary["retracted"] >= 1
    facts = store.searchableFacts(agentId=AGENT, tenantId=TENANT, includeEvents=True)
    objects = {f["object_term"] for f in facts if f["predicate_term_id"] == "hasParticipant"}
    assert objects == {"张伟"}


def test_ordinaryEventTypedEntityStaysVisible(store):
    store.upsertSubject(AGENT, "年度大会", typeTermId="Event", tenantId=TENANT)
    subjects = store.listSubjects(AGENT, tenantId=TENANT)
    assert any(s["canonical_label"] == "年度大会" for s in subjects), \
        "普通实体被抽成 Event 类型仍须可见（事件判据是 external_key）"

def test_buildEventCandidatesFiltersNonParticipantTypes():
    from neurova.knowledge.foundation.event_abox import buildEventCandidates

    item = _item(_chunks(["2026-12-05 张伟与李娜开会"]))
    data = {"entities": [
        {"label": "张伟", "type": "Person", "references": [1]},
        {"label": "李娜", "type": "Person", "references": [1]},
        {"label": "However", "type": "Concept", "references": [1]},
        {"label": "旧实体", "references": [1]},
        {"label": "However", "type": "Person", "references": [1]},
    ], "relations": []}
    candidates = buildEventCandidates(item, data, [{"id": 1, "chunk_index": 0}])
    # 逐字接地：However 不在原文，即使 typed Person 也剔除；旧实体不在原文同样剔除。
    assert candidates[0]["participants"] == ["张伟", "李娜"]

def test_entitiesWithoutReferencesFallBackToFirstChunk():
    from neurova.knowledge.foundation.event_abox import buildEventCandidates

    item = _item(_chunks(["2026-12-05 张伟与李娜开会"]))
    data = {"entities": [
        {"label": "张伟", "type": "Person"},          # v1 抽取无 references
        {"label": "不在原文", "type": "Person"},
    ], "relations": []}
    candidates = buildEventCandidates(item, data, [{"id": 1, "chunk_index": 0}])
    assert candidates[0]["participants"] == ["张伟"]

def test_participantPrecisionRejectsCommonNounsAndDocuments():
    from neurova.knowledge.foundation.event_abox import buildEventCandidates

    text = "Alice met the bank manager at Ridgecrest, CA and read a book"
    item = {"knowledge_id": "precision-1", "title": "", "content": text,
            "agent_id": "a", "tenant_id": "default", "tenant_explicit": True,
            "chunks": [{"index": 0, "content": text, "char_start": 0, "char_end": len(text)}]}
    data = {"entities": [
        {"label": "Alice", "type": "Person", "references": [1]},
        {"label": "bank", "type": "location", "references": [1]},
        {"label": "Ridgecrest, CA", "type": "location", "references": [1]},
        {"label": "book", "type": "Document", "references": [1]},
    ], "relations": []}
    candidates = buildEventCandidates(item, data, [{"id": 1, "chunk_index": 0}])
    assert candidates[0]["participants"] == ["Alice", "Ridgecrest, CA"]

def test_untypedParticipantsRequireProperNameShape():
    from neurova.knowledge.foundation.event_abox import buildEventCandidates

    text = "Mabel thought about 张伟 and the little door"
    item = {"knowledge_id": "precision-2", "title": "", "content": text,
            "agent_id": "a", "tenant_id": "default", "tenant_explicit": True,
            "chunks": [{"index": 0, "content": text, "char_start": 0, "char_end": len(text)}]}
    data = {"entities": [
        {"label": "Mabel", "references": [1]},
        {"label": "thought", "type": "Event", "references": [1]},
        {"label": "张伟", "references": [1]},
        {"label": "little door", "type": "Entity", "references": [1]},
    ], "relations": []}
    candidates = buildEventCandidates(item, data, [{"id": 1, "chunk_index": 0}])
    assert candidates[0]["participants"] == ["Mabel", "张伟"]

def test_pronounParticipantsAreExcluded():
    from neurova.knowledge.foundation.event_abox import buildEventCandidates

    item = _item(_chunks(["2026-12-05 Alice met you at the hall"]))
    data = {"entities": [
        {"label": "Alice", "type": "Person", "references": [1]},
        {"label": "you", "type": "Person", "references": [1]},
    ], "relations": []}
    candidates = buildEventCandidates(item, data, [{"id": 1, "chunk_index": 0}])
    assert candidates[0]["participants"] == ["Alice"]

def test_eventParticipantsRequireActorOrLocationRole():
    from neurova.knowledge.foundation.event_abox import buildEventCandidates

    item = _item(_chunks(["2026-12-05 Alice met the bank manager at the Hall"]))
    data = {"entities": [
        {"label": "Alice", "type": "Person", "role": "actor", "references": [1]},
        {"label": "Hall", "type": "location", "role": "location", "references": [1]},
        {"label": "bank", "type": "location", "role": "other", "references": [1]},
        {"label": "manager", "type": "Person", "role": "object", "references": [1]},
    ], "relations": []}
    candidates = buildEventCandidates(item, data, [{"id": 1, "chunk_index": 0}])
    assert candidates[0]["participants"] == ["Alice", "Hall"]
