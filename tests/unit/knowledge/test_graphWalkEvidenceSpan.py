# -*- coding: utf-8 -*-
"""AH-3 证据锚定：references → assertion sourceSpan → 图走查透出。"""

from __future__ import annotations

import pytest

from neurova.knowledge.foundation.graph_walk import GraphFactWalker
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.graph_bridge import admitExtractedFacts
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry


@pytest.fixture()
def store():
    return KnowledgeFactStore(":memory:")


def _contentItems():
    return [
        {"id": 1, "content": "甲公司总部位于上海。",
         "char_start": 0, "char_end": 11, "chunk_index": 0},
        {"id": 2, "content": "上海属于华东地区。",
         "char_start": 12, "char_end": 22, "chunk_index": 1},
    ]


def _seedChain(store, registry):
    """A --r1--> B --r2--> C：B→C 事实挂 entry:k9（walkFromQuery 的 hop=2 叶子）。"""
    # E3：类型判据按条目租户读；夹具把四个术语登记在 item 的 tenant_span，
    # 不再借用 default 租户的登记（那正是跨租户类型可见的旧口径）。
    registry.register("organization", "concept", label="组织", tenantId="tenant_span")
    registry.register("location", "concept", label="地点", tenantId="tenant_span")
    registry.register("located_in", "relation", label="位于", tenantId="tenant_span")
    registry.register("belongs_to", "relation", label="属于", tenantId="tenant_span")
    data = {
        "entities": [
            {"label": "甲公司", "type": "organization", "references": [1]},
            {"label": "上海", "type": "location", "references": [1]},
            {"label": "华东地区", "type": "location", "references": [2]},
        ],
        "relations": [
            {"source": "甲公司", "target": "上海", "type": "located_in", "references": [1]},
            {"source": "上海", "target": "华东地区", "type": "belongs_to", "references": [2]},
        ],
    }
    item = {
        "knowledge_id": "k9", "title": "证据锚定样例",
        "content": "甲公司总部位于上海。上海属于华东地区。",
        "chunks": [
            {"content": "甲公司总部位于上海。", "index": 0,
             "char_start": 0, "char_end": 11},
            {"content": "上海属于华东地区。", "index": 1,
             "char_start": 12, "char_end": 22},
        ],
        "agent_id": "agent_span",
        "tenant_id": "tenant_span",
    }
    factIds = admitExtractedFacts(data, item, store, registry,
                                  contentItems=_contentItems())
    assert len(factIds) == 5, "实体 3 条 is_a + 关系 2 条应全部落库"
    return factIds


def test_referencesProduceSourceSpan(store):
    registry = OntologyTermRegistry(store)
    factIds = _seedChain(store, registry)

    spans = []
    for factId in factIds:
        for assertion in store.assertions(factId):
            if assertion.get("source_span"):
                spans.append(assertion["source_span"])
    assert spans, "带 references 的抽取必须给断言写 source_span"
    assert any(span.get("start") == 0 and span.get("end") == 11 for span in spans)
    assert any(span.get("start") == 12 and span.get("end") == 22 for span in spans)


def test_missingReferenceLeavesSpanEmptyButStatementStillGrounded(store):
    registry = OntologyTermRegistry(store)
    data = {
        "entities": [{"label": "孤立主体", "type": "organization"}],
        "relations": [],
    }
    item = {"knowledge_id": "k10", "title": "t",
            "content": "孤立主体在这里。", "agent_id": "agent_span",
            "tenant_id": "tenant_span"}
    factIds = admitExtractedFacts(data, item, store, registry)

    assert len(factIds) == 1
    assertion = store.assertions(factIds[0])[0]
    assert not assertion.get("source_span"), "无 refs 且正文找不到主体名时 span 必须留空"


def test_walkHydratesSourceSpan(store):
    registry = OntologyTermRegistry(store)
    _seedChain(store, registry)

    walker = GraphFactWalker(store, agentId="agent_span")
    hops = walker.walkFromQuery("甲公司", maxHops=2, limit=5,
                                tenantId="tenant_span")

    assert hops, "两跳链必须可达"
    hydrated = [hop for hop in hops if hop.get("source_span")]
    assert hydrated, "hop>=2 的终点事实必须带 source_span（其断言在 contentItems 锚定）"
    span = hydrated[0]["source_span"]
    assert span.get("start") is not None and span.get("end") is not None
