# -*- coding: utf-8 -*-
"""知识 F-04：entry/fact token 分摊消费总 token 参数、超限显式 ValueError 且原子不落行。"""
from __future__ import annotations

import pytest

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore


@pytest.fixture()
def store(tmp_path):
    s = KnowledgeFactStore(str(tmp_path / "kb.db"))
    yield s
    s.close()


def _turnRow(store, turnId):
    return store._conn.execute(
        "SELECT * FROM knowledge_turn_usage WHERE turn_id = ?", (turnId,)
    ).fetchone()


def testEntryOnlyAllocationWritesPromptCompletionOnTurnRow(store):
    count = store.recordEntryTokenUsageAllocations(
        "turn-entry-only",
        {"entry1": (6, 4)},
        promptTokens=10,
        completionTokens=5,
        sourceTurnId="sess-1",
        model="m-1",
    )
    assert count == 1
    row = _turnRow(store, "turn-entry-only")
    assert row is not None
    assert int(row["prompt_tokens"]) == 10, "独立 entry 写账未把 promptTokens 落轮总量"
    assert int(row["completion_tokens"]) == 5, "独立 entry 写账未把 completionTokens 落轮总量"
    assert int(row["entry_attributed_tokens"]) == 10
    assert int(row["attributed_tokens"]) == 0
    assert int(row["unattributed_tokens"]) == 5


def testEntryAllocationOverLimitRaisesAndWritesNothing(store):
    with pytest.raises(ValueError) as exc:
        store.recordEntryTokenUsageAllocations(
            "turn-entry-over",
            {"entry1": (8, 4)},
            promptTokens=10,
            completionTokens=1,
            sourceTurnId="sess-1",
        )
    assert "token" in str(exc.value).lower()
    assert store._conn.execute(
        "SELECT COUNT(*) FROM knowledge_entry_usage WHERE turn_id = 'turn-entry-over'"
    ).fetchone()[0] == 0
    assert _turnRow(store, "turn-entry-over") is None


def testFactAllocationOverLimitRaisesAndWritesNothing(store, monkeypatch):
    monkeypatch.setattr(store, "_requireFact", lambda factId: None)
    with pytest.raises(ValueError):
        store.recordTokenUsageAllocations(
            "turn-fact-over",
            {"f1": (9, 0), "f2": (0, 9)},
            promptTokens=10,
            completionTokens=5,
            sourceTurnId="sess-1",
        )
    assert store._conn.execute(
        "SELECT COUNT(*) FROM knowledge_fact_usage WHERE turn_id = 'turn-fact-over'"
    ).fetchone()[0] == 0
    assert _turnRow(store, "turn-fact-over") is None
