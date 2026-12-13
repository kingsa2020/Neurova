# -*- coding: utf-8 -*-
"""O2：共享实体坐标适配器（源 ID/标签 → 唯一 subject_key）。"""
from __future__ import annotations

import pytest

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.foundation.source_entity_adapter import (
    SourceEntityAdapter,
    sourceEntityKey,
)


@pytest.fixture
def store(tmp_path):
    instance = KnowledgeFactStore(str(tmp_path / "entities.db"))
    yield instance
    instance.close()


def _adapter(store, sourceType="crm"):
    return SourceEntityAdapter(store=store, sourceType=sourceType)


def testSourceEntityKeyIsSingleConstruction():
    assert sourceEntityKey("crm", "u1") == "crm:u1"
    with pytest.raises(ValueError):
        sourceEntityKey("", "u1")
    with pytest.raises(ValueError):
        sourceEntityKey("crm", "")


def testSameSourceIdResolvesSameSubject(store):
    adapter = _adapter(store)

    first = adapter.resolve("u1", "张三")
    second = adapter.resolve("u1", "张三")

    assert first == second
    assert store.subjectFor(first)["canonical_label"] == "张三"


def testLabelDriftKeepsSameSubject(store):
    adapter = _adapter(store)

    original = adapter.resolve("u1", "张三")
    drifted = adapter.resolve("u1", "张三丰")

    assert drifted == original
    assert store.subjectFor(original)["canonical_label"] == "张三"
    assert store.resolveSubjectKey("default", "张三丰") is None, "漂移标签不得新建主体"


def testDifferentSourcesSameLabelShareSubject(store):
    crm = _adapter(store, "crm")
    erp = _adapter(store, "erp")

    first = crm.resolve("1", "李四")
    second = erp.resolve("9", "李四")

    assert first == second, "同名标签应共享坐标，不因源不同各建一主体"


def testDifferentSourceDifferentLabelStaysSeparate(store):
    crm = _adapter(store, "crm")
    erp = _adapter(store, "erp")

    first = crm.resolve("1", "王五")
    second = erp.resolve("9", "赵六")

    assert first != second
