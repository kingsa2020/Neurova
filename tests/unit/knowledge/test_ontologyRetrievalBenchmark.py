# -*- coding: utf-8 -*-
"""本体检索评测扩展（AH-1）：事实召回、AE@k、证据区间与租户收窄。

红灯先行：本文件在 schema v3 / runOntology 实现前应红（AttributeError/字段缺失），
实现后转绿。判据只吃内存库与注入 searchFn，不碰生产 data/，不调模型。
"""

from __future__ import annotations

import json

import pytest

from neurova.knowledge.evaluation.retrieval_benchmark import RetrievalBenchmark


@pytest.fixture()
def bench(tmp_path) -> RetrievalBenchmark:
    return RetrievalBenchmark(str(tmp_path / "eval" / "knowledge_evaluation.db"))


def _ontologyCase(
    bench: RetrievalBenchmark,
    *,
    query: str = "甲公司的海外业务由谁负责",
    expectedEntries=("entry_a",),
    expectedFacts=("fact_a",),
    expectedSpans=None,
    tenantId: str = "tenant_a",
    agentId: str = "agent_1",
    caseKind: str = "multi_hop",
    scopeCheck=None,
) -> str:
    return bench.addCase(
        query,
        list(expectedEntries),
        caseKind=caseKind,
        expectedFactIds=list(expectedFacts),
        expectedSpans=list(expectedSpans or [{"entry_id": "entry_a", "start": 0, "end": 12}]),
        tenantId=tenantId,
        agentId=agentId,
        scopeCheck=scopeCheck,
    )


def _fakeSearch(result: dict):
    def _search(_query: str) -> dict:
        return result

    return _search


class TestSchemaV3:
    def test_oldRunsNewColumnsAreNull(self, bench):
        """迁移只加列；旧 run 的新指标必须是 NULL，不是 0。"""
        bench._conn.execute(
            "INSERT INTO evaluation_runs (run_id, started_at, case_count, top_k)"
            " VALUES ('legacy', '2026-01-01T00:00:00Z', 1, 5)"
        )
        bench._conn.commit()

        run = bench.runById("legacy")

        assert run["entry_recall_at_k"] is None
        assert run["fact_recall_at_k"] is None
        assert run["all_evidence_at_k"] is None
        assert run["span_recall_at_k"] is None

    def test_caseColumnsRoundTrip(self, bench):
        case_id = _ontologyCase(bench)
        case = next(c for c in bench.cases() if c["case_id"] == case_id)

        assert case["case_kind"] == "multi_hop"
        assert json.loads(case["expected_fact_ids"]) == ["fact_a"]
        assert json.loads(case["expected_spans"]) == [
            {"entry_id": "entry_a", "start": 0, "end": 12}
        ]
        assert case["tenant_id"] == "tenant_a"
        assert case["agent_id"] == "agent_1"


class TestOntologyMetrics:
    def test_factRecallAndAllEvidence(self, bench):
        _ontologyCase(bench)
        cases = bench.cases(tenantId="tenant_a", agentId="agent_1")

        report = bench.runOntology(
            cases,
            _fakeSearch({
                "entry_ids": ["entry_a", "entry_x"],
                "fact_ids": ["fact_a", "fact_y"],
                "spans": [{"entry_id": "entry_a", "start": 0, "end": 20}],
            }),
            tenantId="tenant_a",
            agentId="agent_1",
            topK=5,
        )

        assert report["measure_state"] == "measured"
        assert report["entry_recall_at_k"] == 1.0
        assert report["fact_recall_at_k"] == 1.0
        assert report["all_evidence_at_k"] == 1.0
        assert report["span_recall_at_k"] == 1.0

    def test_missingEvidenceBreaksAllEvidence(self, bench):
        _ontologyCase(bench)
        cases = bench.cases(tenantId="tenant_a", agentId="agent_1")

        report = bench.runOntology(
            cases,
            _fakeSearch({
                "entry_ids": ["entry_a"],
                "fact_ids": [],
                "spans": [],
            }),
            tenantId="tenant_a",
            agentId="agent_1",
        )

        assert report["entry_recall_at_k"] == 1.0
        assert report["fact_recall_at_k"] == 0.0
        assert report["all_evidence_at_k"] == 0.0
        assert report["span_recall_at_k"] == 0.0

    def test_spanRecallRequiresContainment(self, bench):
        _ontologyCase(
            bench,
            expectedSpans=[{"entry_id": "entry_a", "start": 10, "end": 20}],
        )
        cases = bench.cases(tenantId="tenant_a", agentId="agent_1")

        partial = bench.runOntology(
            cases,
            _fakeSearch({
                "entry_ids": ["entry_a"],
                "fact_ids": ["fact_a"],
                "spans": [{"entry_id": "entry_a", "start": 0, "end": 15}],
            }),
            tenantId="tenant_a",
            agentId="agent_1",
        )
        exact = bench.runOntology(
            cases,
            _fakeSearch({
                "entry_ids": ["entry_a"],
                "fact_ids": ["fact_a"],
                "spans": [{"entry_id": "entry_a", "start": 0, "end": 30}],
            }),
            tenantId="tenant_a",
            agentId="agent_1",
        )

        assert partial["span_recall_at_k"] == 0.0
        assert exact["span_recall_at_k"] == 1.0

    def test_emptyCasesIsUnevidencedNotZero(self, bench):
        report = bench.runOntology(
            [],
            _fakeSearch({"entry_ids": [], "fact_ids": [], "spans": []}),
            tenantId="tenant_a",
            agentId="agent_1",
        )

        assert report["measure_state"] == "unevidenced"
        assert report["fact_recall_at_k"] is None
        assert report["all_evidence_at_k"] is None
        assert report["missing_reason"]


class TestTenantIsolation:
    def test_crossTenantCaseIsRejectedByScopeCheck(self, bench):
        def scope_check(ids, tenantId, agentId):
            assert tenantId == "tenant_a"
            return [i for i in ids if i.startswith("foreign_")]

        with pytest.raises(ValueError, match="跨租户"):
            _ontologyCase(bench, expectedFacts=("foreign_fact",), scopeCheck=scope_check)

    def test_casesFilterByTenantAndAgent(self, bench):
        _ontologyCase(bench, tenantId="tenant_a", agentId="agent_1")
        _ontologyCase(bench, tenantId="tenant_b", agentId="agent_1")

        assert len(bench.cases(tenantId="tenant_a", agentId="agent_1")) == 1
        assert len(bench.cases(tenantId="tenant_b", agentId="agent_1")) == 1
        assert bench.cases(tenantId="tenant_a", agentId="agent_2") == []

    def test_baselineIsTenantScoped(self, bench):
        _ontologyCase(bench, tenantId="tenant_a")
        report_a = bench.runOntology(
            bench.cases(tenantId="tenant_a", agentId="agent_1"),
            _fakeSearch({"entry_ids": ["entry_a"], "fact_ids": ["fact_a"], "spans": []}),
            tenantId="tenant_a",
            agentId="agent_1",
        )
        bench.freezeBaseline(report_a, note="tenant a baseline")

        assert bench.baseline(tenantId="tenant_a", agentId="agent_1") is not None
        assert bench.baseline(tenantId="tenant_b", agentId="agent_1") is None

    def test_compareRejectsDifferentTenants(self, bench):
        _ontologyCase(bench, tenantId="tenant_a")
        _ontologyCase(bench, tenantId="tenant_b")
        run_a = bench.runOntology(
            bench.cases(tenantId="tenant_a", agentId="agent_1"),
            _fakeSearch({"entry_ids": ["entry_a"], "fact_ids": ["fact_a"], "spans": []}),
            tenantId="tenant_a",
            agentId="agent_1",
        )
        run_b = bench.runOntology(
            bench.cases(tenantId="tenant_b", agentId="agent_1"),
            _fakeSearch({"entry_ids": ["entry_a"], "fact_ids": ["fact_a"], "spans": []}),
            tenantId="tenant_b",
            agentId="agent_1",
        )

        with pytest.raises(ValueError, match="租户"):
            bench.compareVariants(run_a, run_b, minCases=1)


class TestPortability:
    def test_exportLoadRoundTripKeepsNewFields(self, bench, tmp_path):
        _ontologyCase(bench)
        snapshot = tmp_path / "cases.json"

        assert bench.exportCases(str(snapshot)) == 1
        fresh = RetrievalBenchmark(str(tmp_path / "fresh.db"))
        assert fresh.loadCases(str(snapshot)) == 1
        case = fresh.cases(tenantId="tenant_a", agentId="agent_1")[0]

        assert case["case_kind"] == "multi_hop"
        assert json.loads(case["expected_fact_ids"]) == ["fact_a"]
        assert case["tenant_id"] == "tenant_a"

    def test_loadLegacyV1SnapshotDefaultsToEntry(self, bench, tmp_path):
        snapshot = tmp_path / "legacy.json"
        snapshot.write_text(json.dumps({
            "schema": "neurova.knowledge.evaluation.cases/v1",
            "case_count": 1,
            "labeling_breakdown": {"manual": 1},
            "cases": [{"query": "旧案例", "expected_ids": ["k1"], "domain": "",
                       "labeling_method": "manual", "created_by": ""}],
        }), encoding="utf-8")

        assert bench.loadCases(str(snapshot)) == 1
        case = bench.cases()[0]

        assert case["case_kind"] == "entry"
        assert case["tenant_id"] == "default"
