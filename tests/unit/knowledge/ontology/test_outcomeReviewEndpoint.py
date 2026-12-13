# -*- coding: utf-8 -*-
"""O3 低接地复核队列读面：把 failure/低分 unevidenced 事实吐给人工校准。"""
from __future__ import annotations

import asyncio

from neurova.api.endpoints.knowledge_observability import (
    getOutcomeReviewCandidates,
)
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore


def testReviewCandidatesEndpointListsLowGrounding(tmp_path, monkeypatch):
    store = KnowledgeFactStore(str(tmp_path / "review.db"))
    key = store.upsertSubject("default", "神经瓦")
    failed = store.upsertFact(
        "default", key, "version", "1.0", "失败说法", confidence=0.2
    )
    store.recordAdoption(failed, "failure")
    good = store.upsertFact(
        "default", key, "version", "2.0", "成功说法", confidence=0.9
    )
    store.recordAdoption(good, "success")
    monkeypatch.setattr(
        "neurova.knowledge.foundation.get_knowledge_fact_store", lambda: store
    )

    result = asyncio.run(
        getOutcomeReviewCandidates(
            {"role": "user", "tenant_id": "default"},
            agent_id="default", limit=10,
        )
    )

    items = result["data"]["items"]
    assert [item["factId"] for item in items] == [failed]
    assert items[0]["reasons"] == ["adoption_failure"]
    store.close()
