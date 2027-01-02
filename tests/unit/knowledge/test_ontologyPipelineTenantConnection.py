# -*- coding: utf-8 -*-
"""OntologyPipeline 基线写入与事实快照 SQL 走 TenantConnection（Batch 3 余量）。"""

from __future__ import annotations

import inspect

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.pipeline import OntologyPipeline, _factSnapshot


def test_pipelineSqlSitesUseTenantConnection():
    runSource = inspect.getsource(OntologyPipeline.run)
    assert "TenantConnection" in runSource
    assert ":__tenantScope" in runSource
    assert "self._store._conn.execute" not in runSource
    snapSource = inspect.getsource(_factSnapshot)
    assert "TenantConnection" in snapSource
    assert "tenantSqlPredicate" in snapSource
    assert "tenant_sql_where" not in snapSource
    assert "store._conn.execute" not in snapSource


def test_pipelineBaselineAndSnapshotAreTenantScoped():
    store = KnowledgeFactStore(":memory:")
    try:
        pipeline = OntologyPipeline(store)
        result = pipeline.run(
            agentId="a1", tenantId="t1",
            termUpserts=[{"termId": "device", "kind": "concept", "label": "设备"}],
            refreshCommunities=False,
        )
        assert result["accepted"] is True
        baselineId = result["baselineId"]
        rows = store.queryReadOnly(
            "SELECT tenant_id FROM knowledge_baselines WHERE baseline_id = ?",
            (baselineId,),
        )
        assert [r["tenant_id"] for r in rows] == ["t1"]

        keyT1 = store.upsertSubject("a1", "甲", tenantId="t1")
        keyT2 = store.upsertSubject("a1", "乙", tenantId="t2")
        factT1 = store.upsertFact("a1", keyT1, "has_name", "甲甲", "has_name 甲甲 正文",
                                  tenantId="t1")
        store.upsertFact("a1", keyT2, "has_name", "乙乙", "has_name 乙乙 正文",
                         tenantId="t2")
        assert list(_factSnapshot(store, "a1", "t1")) == [factT1]
    finally:
        store.close()