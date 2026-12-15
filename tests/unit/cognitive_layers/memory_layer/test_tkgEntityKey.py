# -*- coding: utf-8 -*-
"""O2 记忆实体显式键接缝：上游模拟 externalId 可落到 subject.external_key。"""
from __future__ import annotations

from neurova.cognitive_layers.memory_layer.modules.tkg_module import TKGModule
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore


def testAddFactAcceptsExplicitSubjectKey(tmp_path):
    store = KnowledgeFactStore(str(tmp_path / "tkg_key.db"))
    tkg = TKGModule(factStore=store)
    tkg.bindAgent("default")

    tkg.add_fact(
        "张三", "hasRole", "负责人",
        subjectExternalKey="memory:m1",
    )

    subject = store.subjectFor(store.resolveSubjectKey("default", "张三"))
    assert subject["external_key"] == "memory:m1"
    store.close()


def testAddFactLabelDriftReusesMemorySubject(tmp_path):
    """O2：同一 memory:<id> 下源侧标签改名，复用原 subject_key 而不是拒收。"""
    store = KnowledgeFactStore(str(tmp_path / "tkg_drift.db"))
    tkg = TKGModule(factStore=store)
    tkg.bindAgent("default")

    tkg.add_fact("张三", "hasRole", "负责人", subjectExternalKey="memory:m1")
    original = store.subjectKeyByExternalKey("default", "memory:m1")
    tkg.add_fact("张三改名", "hasRole", "成员", subjectExternalKey="memory:m1")

    assert store.subjectKeyByExternalKey("default", "memory:m1") == original
    assert store.subjectFor(original)["external_key"] == "memory:m1"
    store.close()


def testAddFactWithoutKeyKeepsLegacy(tmp_path):
    store = KnowledgeFactStore(str(tmp_path / "tkg_plain.db"))
    tkg = TKGModule(factStore=store)
    tkg.bindAgent("default")

    tkg.add_fact("李四", "hasRole", "成员")

    subject = store.subjectFor(store.resolveSubjectKey("default", "李四"))
    assert subject["external_key"] in (None, "")
    store.close()
