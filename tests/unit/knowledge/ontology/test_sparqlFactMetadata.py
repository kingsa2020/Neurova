# -*- coding: utf-8 -*-
"""OC-3：SPARQL opt-in 事实元数据投影（reification）与缓存/诊断同步。"""

from __future__ import annotations

import pytest

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology import sparql_query
from neurova.knowledge.ontology.turtle import serializeAll


@pytest.fixture
def store(tmp_path):
    s = KnowledgeFactStore(str(tmp_path / "knowledge_facts.db"))
    yield s
    s.close()


@pytest.fixture
def seeded(store):
    key = store.upsertSubject("default", "OrderMeta01", tenantId="default")
    f1 = store.upsertFact(
        "default", key, "hasStatus", "open", "OrderMeta01 hasStatus open",
        qualifier={"unit": "kg", "n": 2}, confidence=0.9,
        validUntil="2099-01-01T00:00:00+00:00", tenantId="default")
    f2 = store.upsertFact(
        "default", key, "hasStatus", "closed", "OrderMeta01 hasStatus closed",
        qualifier={}, confidence=0.4,
        validUntil="2099-02-01T00:00:00+00:00", tenantId="default")
    return store, key, f1, f2


QUERY_FILTER = """
PREFIX kbg: <https://neurova.local/knowledge/>
PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>
SELECT ?fact ?state ?conf ?unit WHERE {
  ?f rdf:type rdf:Statement ;
     rdf:subject ?s ;
     rdf:predicate kbg:hasStatus ;
     rdf:object ?state ;
     kbg:factId ?fact ;
     kbg:confidence ?conf ;
     kbg:qualifier ?q .
  ?q kbg:key "unit" ;
     kbg:value ?unit .
  FILTER(?conf > 0.8)
}
"""

QUERY_VALID_UNTIL = """
PREFIX kbg: <https://neurova.local/knowledge/>
PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>
SELECT ?fact ?until WHERE {
  ?f rdf:type rdf:Statement ;
     kbg:factId ?fact ;
     kbg:validUntil ?until .
  FILTER (?until > "2099-01-15T00:00:00+00:00"^^<http://www.w3.org/2001/XMLSchema#dateTime>)
}
"""

QUERY_SIMPLE = """
PREFIX kbg: <https://neurova.local/knowledge/>
SELECT ?s ?o WHERE { ?s kbg:hasStatus ?o }
"""

QUERY_METADATA_DIAG = """
PREFIX kbg: <https://neurova.local/knowledge/>
PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>
SELECT ?fact ?conf WHERE {
  ?f rdf:type rdf:Statement ;
     kbg:factId ?fact ;
     kbg:confidence ?conf ;
     kbg:qualifier ?q .
  ?q kbg:key "unit" ;
     kbg:value "kg" ;
     kbg:valueType "string" .
}
"""


class TestMetadataProjection:
    def test_serializeAllMetadataDeterministic(self, seeded):
        store, _key, _f1, _f2 = seeded
        first = serializeAll(store, tenantId="default", includeFactMetadata=True)
        second = serializeAll(store, tenantId="default", includeFactMetadata=True)
        assert first == second
        assert "rdf:Statement" in first
        assert "rdf:predicate kbg:hasStatus" in first
        assert "kbg:confidence" in first
        assert "kbg:qualifier" in first
        # 默认输出不因开关而漂移
        default = serializeAll(store, tenantId="default")
        assert "rdf:Statement" not in default

    def test_metadataQueryFiltersQualifierAndConfidence(self, seeded):
        store, _key, f1, _f2 = seeded
        result = sparql_query.runSparqlQuery(
            store, QUERY_FILTER, agentId="default", tenantId="default",
            includeMetadata=True)
        assert result["row_count"] == 1
        row = result["rows"][0]
        assert row["fact"] == f1
        assert row["conf"] in ("0.9", "0.9000")
        assert row["unit"] == "kg"

    def test_metadataQuerySeesValidUntil(self, seeded):
        store, _key, _f1, f2 = seeded
        result = sparql_query.runSparqlQuery(
            store, QUERY_VALID_UNTIL, agentId="default", tenantId="default",
            includeMetadata=True)
        assert result["row_count"] == 1
        assert result["rows"][0]["fact"] == f2
        assert "2099-02-01" in result["rows"][0]["until"]

    def test_defaultProjectionStillWorksAndMetadataOptIn(self, seeded):
        store, _key, _f1, _f2 = seeded
        base = sparql_query.runSparqlQuery(
            store, QUERY_SIMPLE, agentId="default", tenantId="default")
        assert base["row_count"] == 2
        with_meta = sparql_query.runSparqlQuery(
            store, QUERY_SIMPLE, agentId="default", tenantId="default",
            includeMetadata=True)
        assert with_meta["row_count"] == 2
        assert with_meta.get("projection", {}).get("include_metadata") is True
        assert "projection" not in base

    def test_cacheInvalidatesOnConfidenceChange(self, seeded):
        store, _key, f1, _f2 = seeded
        first = sparql_query.runSparqlQuery(
            store, QUERY_FILTER, agentId="default", tenantId="default",
            includeMetadata=True)
        assert first["row_count"] == 1
        store.setConfidence(f1, 0.2)
        second = sparql_query.runSparqlQuery(
            store, QUERY_FILTER, agentId="default", tenantId="default",
            includeMetadata=True)
        assert second["row_count"] == 0, "confidence 变化必须击穿元数据投影/行集缓存"

    def test_metadataTenantIsolation(self, store):
        key = store.upsertSubject("default", "TenantFact", tenantId="tenant-a")
        store.upsertFact("default", key, "hasStatus", "open", "TenantFact hasStatus open",
                         confidence=0.9, tenantId="tenant-a")
        result = sparql_query.runSparqlQuery(
            store, QUERY_SIMPLE, agentId="default", tenantId="default",
            includeMetadata=True)
        assert result["row_count"] == 0

    def test_metadataQueryDiagnosticsDoNotFlagProjectionPredicates(self, seeded):
        store, _key, _f1, _f2 = seeded
        result = sparql_query.runSparqlQuery(
            store, QUERY_METADATA_DIAG, agentId="default", tenantId="default",
            includeMetadata=True, diagnostics=True)
        assert result["diagnostics"]["findings"] == []
