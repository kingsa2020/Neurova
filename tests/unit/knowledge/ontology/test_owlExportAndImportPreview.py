# -*- coding: utf-8 -*-
"""OC-5：OWL 导出对齐（disjoint/单值 domain·range）与 RDF/XML 导入预览。"""

from __future__ import annotations

import pytest

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.artifact_store import (
    getArtifactForTenant,
    putArtifact,
)
from neurova.knowledge.ontology.export.owl import exportOwlAxioms
from neurova.knowledge.ontology.rdf_import import importRdfXml, summarizeRdfImport
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry


@pytest.fixture
def store(tmp_path):
    s = KnowledgeFactStore(str(tmp_path / "knowledge_facts.db"))
    yield s
    s.close()


class TestOwlExportAlignment:
    def test_exportIncludesDisjointAndSingleDomainRange(self, store):
        registry = OntologyTermRegistry(store)
        registry.registerMany([
            {"termId": "Customer", "kind": "concept", "disjointWith": ["Organization"]},
            {"termId": "Organization", "kind": "concept"},
            {"termId": "hasName", "kind": "relation",
             "domain": ["Customer"], "rangeTerms": ["Customer"]},
        ])
        doc = exportOwlAxioms(store, tenantId="default")
        assert "owl:disjointWith" in doc
        assert "rdfs:domain" in doc
        assert "rdfs:range" in doc
        assert "kbg:hasName rdfs:domain kbg:Customer" in doc
        assert "kbg:hasName rdfs:range kbg:Customer" in doc
        # 逐字节确定 + rdflib 可解析
        assert doc == exportOwlAxioms(store, tenantId="default")
        import rdflib
        rdflib.Graph().parse(data=doc, format="turtle")

    def test_disjointPairsDeduplicatedSymmetric(self, store):
        registry = OntologyTermRegistry(store)
        registry.registerMany([
            {"termId": "A", "kind": "concept", "disjointWith": ["B"]},
            {"termId": "B", "kind": "concept", "disjointWith": ["A"]},
        ])
        doc = exportOwlAxioms(store, tenantId="default")
        disjointLines = [line for line in doc.splitlines() if "owl:disjointWith" in line]
        assert len(disjointLines) == 1, disjointLines
        assert "kbg:A owl:disjointWith kbg:B" in doc

    def test_multiValuedDomainRangeSkipped(self, store):
        registry = OntologyTermRegistry(store)
        registry.registerMany([
            {"termId": "Person", "kind": "concept"},
            {"termId": "Company", "kind": "concept"},
            {"termId": "Thing", "kind": "concept"},
            {"termId": "worksAt", "kind": "relation",
             "domain": ["Person", "Company"], "rangeTerms": ["Company", "Thing"]},
        ])
        doc = exportOwlAxioms(store, tenantId="default")
        assert "kbg:worksAt rdfs:domain" not in doc, "多值定义域是 any-of，不能误写成 OWL 交集"
        assert "kbg:worksAt rdfs:range" not in doc
        # 单值情形仍输出
        registry.register("likes", "relation", domain=["Person"], rangeTerms=["Thing"])
        doc2 = exportOwlAxioms(store, tenantId="default")
        assert "kbg:likes rdfs:domain kbg:Person" in doc2
        assert "kbg:likes rdfs:range kbg:Thing" in doc2

    def test_crossTenantTermsNotExported(self, store):
        registry = OntologyTermRegistry(store)
        registry.registerMany([
            {"termId": "Local", "kind": "concept"},
            {"termId": "relA", "kind": "relation", "domain": ["Local"]},
        ], tenantId="tenant-a")
        doc = exportOwlAxioms(store, tenantId="default")
        assert "relA" not in doc and "Local" not in doc


class TestRdfImportPreviewSummary:
    XML = (
        b'<?xml version="1.0"?>'
        b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"'
        b' xmlns:rdfs="http://www.w3.org/2000/01/rdf-schema#"'
        b' xmlns:owl="http://www.w3.org/2002/07/owl#"'
        b' xmlns:sh="http://www.w3.org/ns/shacl#"'
        b' xmlns:ex="http://example.org/">'
        b'<owl:Class rdf:about="http://example.org/Customer"/>'
        b'<rdf:Description rdf:about="http://example.org/Customer">'
        b'<rdfs:subClassOf rdf:resource="http://example.org/Party"/>'
        b'</rdf:Description>'
        b'<owl:ObjectProperty rdf:about="http://example.org/hasName"/>'
        b'<sh:NodeShape rdf:about="http://example.org/Shape1">'
        b'<sh:targetClass rdf:resource="http://example.org/Customer"/>'
        b'</sh:NodeShape>'
        b'</rdf:RDF>'
    )

    def test_summaryCategorizesOwlShaclAndPredicates(self):
        result = importRdfXml(self.XML)
        summary = summarizeRdfImport(result)
        assert summary["inert"] is True
        assert summary["triple_count"] == result.triple_count
        assert summary["unsupported_total"] == len(result.unsupported)
        assert summary["owl"]["class_count"] == 1
        assert summary["owl"]["object_property_count"] == 1
        assert summary["owl"]["sub_class_of"] == 1
        assert summary["shacl"]["node_shape_count"] == 1
        assert summary["shacl"]["target_class"] == 1
        assert any("targetClass" in line for line in result.unsupported)
        assert summary["predicates"]

    def test_summaryCapsUnsupportedAndKeepsTotal(self):
        # 构造多个 shacl 谓词三元组，验证截断仍给 total
        xml = self.XML.replace(
            b'<sh:NodeShape rdf:about="http://example.org/Shape1">',
            b'<sh:NodeShape rdf:about="http://example.org/Shape1">'
            b'<sh:message>m</sh:message>')
        result = importRdfXml(xml)
        summary = summarizeRdfImport(result, limit=1)
        assert summary["unsupported_total"] == len(result.unsupported)
        assert len(summary["unsupported"]) <= 1
        assert summary["unsupported_truncated"] is True

    def test_getArtifactForTenantIsolates(self, store):
        rec = putArtifact(store, "rdf_import", b"<rdf:RDF/>",
                          tenantId="tenant-a")
        assert getArtifactForTenant(
            store, rec["sha256"], "tenant-a", kind="rdf_import") == b"<rdf:RDF/>"
        assert getArtifactForTenant(
            store, rec["sha256"], "tenant-b", kind="rdf_import") is None
        assert getArtifactForTenant(
            store, rec["sha256"], "tenant-a", kind="domain_pack") is None
