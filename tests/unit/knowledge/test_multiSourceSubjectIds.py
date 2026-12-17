# -*- coding: utf-8 -*-
"""OC-1：多源外部身份键（knowledge_subject_source_ids）与 admission 源坐标接入。"""

from __future__ import annotations

import pytest

from neurova.knowledge.foundation.admission import (
    AdmissionRequest,
    productionAdmissionGate,
)
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.foundation.source_entity_adapter import SourceEntityAdapter
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry


@pytest.fixture
def store(tmp_path):
    s = KnowledgeFactStore(str(tmp_path / "knowledge_facts.db"))
    yield s
    s.close()


def _admit(store, subject, predicate, obj, **kwargs):
    content = "%s %s %s" % (subject, predicate, obj)
    return productionAdmissionGate(store, toolVersion="oc1").admit(AdmissionRequest(
        agentId="default", subjectLabel=subject, predicateTermId=predicate, objectTerm=obj,
        content=content,
        assertions=[{"actorType": "pipeline", "actorId": "unit", "mediumRef": "unit:test",
                     "statementText": content}],
        **kwargs,
    ))


class TestSourceIdStore:
    def test_linkAndResolveBySourceCoordinate(self, store):
        key = store.upsertSubject("default", "客户甲", tenantId="default",
                                  externalKey="crm:C001")
        items = store.linkSubjectSourceIds(
            "default", key,
            [{"sourceScope": "crm", "sourceId": "C001"},
             {"sourceScope": "erp", "sourceId": "A-9001"}],
            tenantId="default")
        assert {i["source_scope"] for i in items} == {"crm", "erp"}
        assert store.subjectKeyBySourceRef(
            "default", "crm", "C001", tenantId="default") == key
        assert store.subjectKeyBySourceRef(
            "default", "erp", "A-9001", tenantId="default") == key
        read = store.subjectSourceIds(key, tenantId="default", agentId="default")
        assert {(i["source_scope"], i["source_id"]) for i in read} == {
            ("crm", "C001"), ("erp", "A-9001")}
        # 幂等重链：不新建行、不报错
        again = store.linkSubjectSourceIds(
            "default", key, [{"sourceScope": "erp", "sourceId": "A-9001"}],
            tenantId="default")
        assert len(again) == 2

    def test_conflictRefusesRebind(self, store):
        keyA = store.upsertSubject("default", "客户甲", tenantId="default")
        keyB = store.upsertSubject("default", "客户乙", tenantId="default")
        store.linkSubjectSourceIds(
            "default", keyA, [{"sourceScope": "crm", "sourceId": "C001"}],
            tenantId="default")
        with pytest.raises(ValueError, match="已绑定"):
            store.linkSubjectSourceIds(
                "default", keyB, [{"sourceScope": "crm", "sourceId": "C001"}],
                tenantId="default")
        assert store.subjectKeyBySourceRef(
            "default", "crm", "C001", tenantId="default") == keyA
        assert store.subjectSourceIds(keyB, tenantId="default") == []

    def test_crossTenantAndAgentIsolation(self, store):
        keyA = store.upsertSubject("agent-a", "客户甲", tenantId="tenant-a")
        keyB = store.upsertSubject("agent-b", "客户甲", tenantId="tenant-b")
        store.linkSubjectSourceIds(
            "agent-a", keyA, [{"sourceScope": "crm", "sourceId": "C001"}],
            tenantId="tenant-a")
        store.linkSubjectSourceIds(
            "agent-b", keyB, [{"sourceScope": "crm", "sourceId": "C001"}],
            tenantId="tenant-b")
        assert store.subjectKeyBySourceRef(
            "agent-a", "crm", "C001", tenantId="tenant-b") is None
        assert store.subjectKeyBySourceRef(
            "agent-b", "crm", "C001", tenantId="tenant-b") == keyB

    def test_mergeFollowsOldKeyToRootAndKeepsSourceIds(self, store):
        old = store.upsertSubject("default", "客户旧名", tenantId="default")
        new = store.upsertSubject("default", "客户新名", tenantId="default")
        store.linkSubjectSourceIds(
            "default", old, [{"sourceScope": "erp", "sourceId": "A-9001"}],
            tenantId="default")
        store.mergeSubjects(old, new, reason="unit merge")
        assert store.subjectKeyBySourceRef(
            "default", "erp", "A-9001", tenantId="default") == new
        rootItems = store.subjectSourceIds(new, tenantId="default", agentId="default")
        assert {i["source_id"] for i in rootItems} == {"A-9001"}

    def test_listSubjectsExcludeKeyedAlsoExcludesSourceKeyed(self, store):
        key = store.upsertSubject("default", "客户丙", tenantId="default")
        store.linkSubjectSourceIds(
            "default", key, [{"sourceScope": "crm", "sourceId": "C009"}],
            tenantId="default")
        names = [s["subject_key"] for s in store.listSubjects(
            "default", tenantId="default", excludeKeyed=True)]
        assert key not in names

    def test_invalidCoordinateRejected(self, store):
        key = store.upsertSubject("default", "客户丁", tenantId="default")
        with pytest.raises(ValueError):
            store.linkSubjectSourceIds(
                "default", key, [{"sourceScope": "", "sourceId": "X"}],
                tenantId="default")


class TestAdmissionAndAdapter:
    def test_admissionSubjectSourceRefsLinksAndResolves(self, store):
        registry = OntologyTermRegistry(store)
        registry.registerMany([
            {"termId": "Customer", "kind": "concept"},
            {"termId": "hasStatus", "kind": "relation"},
        ])
        receipt = _admit(
            store, "客户甲", "hasStatus", "active",
            subjectSourceRefs=[{"sourceScope": "crm", "sourceId": "C001"},
                               {"sourceScope": "erp", "sourceId": "A-9001"}])
        assert store.subjectKeyBySourceRef(
            "default", "crm", "C001", tenantId="default") == receipt.subjectKey
        assert store.subjectKeyBySourceRef(
            "default", "erp", "A-9001", tenantId="default") == receipt.subjectKey
        # 再以第二源坐标解析同一主体并写事实
        second = _admit(
            store, "客户甲", "hasStatus", "paused",
            subjectSourceRefs=[{"sourceScope": "erp", "sourceId": "A-9001"}])
        assert second.subjectKey == receipt.subjectKey

    def test_admissionSourceRefConflictRefuses(self, store):
        registry = OntologyTermRegistry(store)
        registry.registerMany([{"termId": "hasStatus", "kind": "relation"}])
        first = _admit(store, "客户甲", "hasStatus", "active",
                       subjectSourceRefs=[{"sourceScope": "crm", "sourceId": "C001"}])
        _admit(store, "客户乙", "hasStatus", "active")
        otherKey = store.resolveSubjectKey("default", "客户乙")
        assert otherKey and otherKey != first.subjectKey
        # 把已有坐标挂到另一主体：显式拒绝
        with pytest.raises(ValueError, match="已绑定"):
            store.linkSubjectSourceIds(
                "default", otherKey, [{"sourceScope": "crm", "sourceId": "C001"}],
                tenantId="default")

    def test_sourceAdapterWritesStructuredCoordinate(self, store):
        adapter = SourceEntityAdapter(store, sourceType="crm", tenantId="default",
                                      agentId="default")
        key = adapter.resolve("C001", "客户甲")
        assert store.subjectKeyBySourceRef(
            "default", "crm", "C001", tenantId="default") == key
        # 旧 external_key 仍可查（向后兼容）
        assert store.subjectKeyByExternalKey("default", "crm:C001", tenantId="default") == key

    def test_sourceCoordinateSkipsSimilarityAutoMerge(self, store):
        """显式源坐标请求零命中时不得被相似度自动并走（与 external_key 同安全语义）。"""
        registry = OntologyTermRegistry(store)
        registry.registerMany([{"termId": "hasStatus", "kind": "relation"}])
        existing = _admit(store, "Acme Corporation", "hasStatus", "active")
        receipt = _admit(
            store, "Acme Corporaton", "hasStatus", "active",
            subjectSourceRefs=[{"sourceScope": "erp", "sourceId": "E-77"}])
        assert receipt.subjectKey != existing.subjectKey
        assert store.subjectKeyBySourceRef(
            "default", "erp", "E-77", tenantId="default") == receipt.subjectKey
