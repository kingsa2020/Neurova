# -*- coding: utf-8 -*-
"""本体工件存储读面走 TenantConnection（Batch 3 余量）。"""

from __future__ import annotations

import inspect

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology import artifact_store
from neurova.api.endpoints import knowledge_ontology_graph_io as graphIo


def test_artifactReadsUseTenantConnection():
    for fn in (
        artifact_store.getArtifact,
        artifact_store.getArtifactForTenant,
        artifact_store.verifyArtifact,
        artifact_store.latestArtifact,
        artifact_store.listArtifacts,
    ):
        source = inspect.getsource(fn)
        assert "TenantConnection" in source, fn.__name__
        assert "tenantSqlPredicate" in source, fn.__name__
        assert "tenant_sql_where" not in source, fn.__name__
        assert "store._conn.execute" not in source, fn.__name__


def test_artifactReadsAreTenantScoped():
    store = KnowledgeFactStore(":memory:")
    try:
        recA = artifact_store.putArtifact(
            store, "rdf_import", b"tenant-a-bytes", tenantId="tenant-a"
        )
        recB = artifact_store.putArtifact(
            store, "rdf_import", b"tenant-b-bytes", tenantId="tenant-b"
        )
        assert [r["sha256"] for r in artifact_store.listArtifacts(store, tenantId="tenant-a")] == [
            recA["sha256"]
        ]
        assert artifact_store.latestArtifact(store, "rdf_import", tenantId="tenant-a")[
            "content"
        ] == b"tenant-a-bytes"
        assert artifact_store.getArtifact(store, recA["sha256"], tenantId="tenant-a") == b"tenant-a-bytes"
        assert artifact_store.getArtifact(store, recA["sha256"], tenantId="tenant-b") is None
        assert artifact_store.getArtifactForTenant(store, recA["sha256"], "tenant-b") is None
        assert artifact_store.verifyArtifact(store, recA["sha256"], tenantId="tenant-b")["status"] == "missing"
        assert artifact_store.verifyArtifact(store, recB["sha256"], tenantId="tenant-b")["status"] == "ok"
    finally:
        store.close()


def test_artifactContentAndVerifyEndpointsPassTenant():
    contentSource = inspect.getsource(graphIo.get_ontology_artifact_content)
    verifySource = inspect.getsource(graphIo.verify_ontology_artifact)
    assert "tenantId=_tenantOf(current_user)" in contentSource
    assert "tenantId=_tenantOf(current_user)" in verifySource