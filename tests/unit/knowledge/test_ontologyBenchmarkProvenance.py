# -*- coding: utf-8 -*-
"""AH-1b 评测复现纪律：run 工件、身份、基线对照与配置摘要。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from neurova.knowledge.evaluation.retrieval_benchmark import RetrievalBenchmark


@pytest.fixture()
def bench(tmp_path) -> RetrievalBenchmark:
    return RetrievalBenchmark(str(tmp_path / "eval" / "knowledge_evaluation.db"))


def _case(bench: RetrievalBenchmark, *, externalId: str = "q1", tenant="tenant_a", agent="agent_1"):
    return bench.addCase(
        "甲公司 上海",
        ["e1"],
        caseKind="multi_hop",
        expectedFactIds=["f1"],
        expectedSpans=[{"entry_id": "e1", "start": 0, "end": 10}],
        tenantId=tenant,
        agentId=agent,
        externalId=externalId,
    )


def _search(result):
    return lambda _query: result


class TestArtifacts:
    def test_runWritesConfigCasesDetailsMetricsProvenance(self, bench):
        _case(bench)
        cases = bench.cases(tenantId="tenant_a", agentId="agent_1")

        report = bench.runOntology(
            cases,
            _search({
                "entry_ids": ["e1"], "fact_ids": ["f1"],
                "spans": [{"entry_id": "e1", "start": 0, "end": 20}],
            }),
            tenantId="tenant_a",
            agentId="agent_1",
            searchMeta={"search": "fake"},
        )

        run_dir = Path(report["artifact_dir"])
        assert run_dir.is_dir()
        assert report["config_digest"]
        for name in ("config.json", "cases.json", "details.jsonl", "metrics.json"):
            assert (run_dir / name).is_file(), name
        config = json.loads((run_dir / "config.json").read_text(encoding="utf-8"))
        assert config["tenant_id"] == "tenant_a"
        assert config["case_count"] == 1
        assert config["search"] == {"search": "fake"}
        details = [json.loads(line) for line in
                   (run_dir / "details.jsonl").read_text(encoding="utf-8").splitlines()]
        assert details[0]["status"] == "completed"
        assert details[0]["entry_recall"] == 1.0
        assert details[0]["usage"] is None
        provenance = json.loads((run_dir / "provenance.json").read_text(encoding="utf-8"))
        assert provenance["config_digest"] == report["config_digest"]
        assert "details.jsonl" in provenance["files"]

    def test_configDigestChangesWithParameters(self, bench):
        _case(bench)
        cases = bench.cases(tenantId="tenant_a", agentId="agent_1")
        first = bench.runOntology(
            cases, _search({"entry_ids": ["e1"], "fact_ids": ["f1"], "spans": []}),
            tenantId="tenant_a", agentId="agent_1", topK=5,
        )
        second = bench.runOntology(
            cases, _search({"entry_ids": ["e1"], "fact_ids": ["f1"], "spans": []}),
            tenantId="tenant_a", agentId="agent_1", topK=3,
        )

        assert first["config_digest"] != second["config_digest"]

    def test_artifactDirIsTenantScoped(self, bench):
        _case(bench, tenant="tenant_a")
        _case(bench, tenant="tenant_b", externalId="q2")
        run_a = bench.runOntology(
            bench.cases(tenantId="tenant_a", agentId="agent_1"),
            _search({"entry_ids": ["e1"], "fact_ids": ["f1"], "spans": []}),
            tenantId="tenant_a", agentId="agent_1",
        )
        run_b = bench.runOntology(
            bench.cases(tenantId="tenant_b", agentId="agent_1"),
            _search({"entry_ids": ["e1"], "fact_ids": ["f1"], "spans": []}),
            tenantId="tenant_b", agentId="agent_1",
        )

        assert run_a["artifact_dir"] != run_b["artifact_dir"]
        assert "tenant_a" in run_a["artifact_dir"]
        assert "tenant_b" in run_b["artifact_dir"]


class TestIdentity:
    def test_externalIdDuplicateRejected(self, bench):
        _case(bench, externalId="q1")
        with pytest.raises(ValueError, match="external_id"):
            _case(bench, externalId="q1")

    def test_externalIdRoundTrip(self, bench, tmp_path):
        _case(bench, externalId="q1")
        snapshot = tmp_path / "cases.json"
        bench.exportCases(str(snapshot))
        fresh = RetrievalBenchmark(str(tmp_path / "fresh.db"))
        fresh.loadCases(str(snapshot))

        assert fresh.cases(tenantId="tenant_a", agentId="agent_1")[0]["external_id"] == "q1"


class TestBaselineControl:
    def test_baselineResultsUseSameCases(self, bench):
        _case(bench)
        cases = bench.cases(tenantId="tenant_a", agentId="agent_1")
        report = bench.runOntology(
            cases,
            _search({"entry_ids": ["e1"], "fact_ids": ["f1"], "spans": []}),
            tenantId="tenant_a", agentId="agent_1",
            baselineSearchFn=_search({"entry_ids": [], "fact_ids": [], "spans": []}),
        )

        baseline = json.loads(
            (Path(report["artifact_dir"]) / "baseline_results.json").read_text(encoding="utf-8")
        )
        assert baseline["metrics"]["entry_recall_at_k"] == 0.0
        assert len(baseline["cases"]) == 1

    def test_excludedCasesAreWrittenExplicitly(self, bench):
        _case(bench)
        cases = bench.cases(tenantId="tenant_a", agentId="agent_1")
        report = bench.runOntology(
            cases,
            _search({"entry_ids": ["e1"], "fact_ids": ["f1"], "spans": []}),
            tenantId="tenant_a", agentId="agent_1",
            excludedCases=[{"external_id": "missing_gold", "reason": "no_gold"}],
        )

        assert report["excluded_count"] == 1
        excluded = (Path(report["artifact_dir"]) / "excluded.jsonl").read_text(encoding="utf-8")
        assert "missing_gold" in excluded
