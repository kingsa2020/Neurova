# -*- coding: utf-8 -*-
"""AH-1b resume：配置/身份一致才续跑，已完成的 case 不重跑，指标按全量重算。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from neurova.knowledge.evaluation.retrieval_benchmark import RetrievalBenchmark


@pytest.fixture()
def bench(tmp_path):
    b = RetrievalBenchmark(str(tmp_path / "evaluation.db"))
    yield b
    b.close()


def _seed(bench):
    bench.addCase("q-one", ["e1"], tenantId="default", agentId="",
                  externalId="ext1")
    bench.addCase("q-two", ["e2"], tenantId="default", agentId="",
                  externalId="ext2")
    return bench.cases(tenantId="default", agentId="")


def _search(calls):
    def fn(query):
        calls.append(query)
        entry = "e1" if query == "q-one" else "e2"
        return {"entry_ids": [entry], "fact_ids": [], "spans": []}
    return fn


def _dropLastDetail(bench, runDir, runId):
    detailsPath = Path(runDir) / "details.jsonl"
    lines = detailsPath.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    dropped = json.loads(lines[-1])
    detailsPath.write_text(lines[0] + "\n", encoding="utf-8")
    with bench._lock, bench._conn:
        bench._conn.execute(
            "DELETE FROM evaluation_findings WHERE run_id = ? AND case_id = ?",
            (runId, dropped["case_id"]))
        bench._conn.execute(
            "UPDATE evaluation_runs SET finished_at = '', case_count = 0"
            " WHERE run_id = ?", (runId,))
    return dropped


def test_resumeRunsOnlyMissingCaseAndRecomputesFromAll(bench):
    cases = _seed(bench)
    calls = []
    first = bench.runOntology(cases, _search(calls), topK=5)
    runDir = first["artifact_dir"]
    assert first["case_count"] == 2 and len(calls) == 2
    dropped = _dropLastDetail(bench, runDir, first["run_id"])

    calls.clear()
    resumed = bench.runOntology(cases, _search(calls), topK=5, resumeDir=runDir)

    assert calls == [dropped["query"]], "resume 只跑 details 缺席的 case"
    assert resumed["run_id"] == first["run_id"], "续跑必须落回同一 run"
    assert resumed["case_count"] == 2
    assert resumed["entry_recall_at_k"] == 1.0, "分母含已完成的 case"

    lines = (Path(runDir) / "details.jsonl").read_text(encoding="utf-8").splitlines()
    ids = [json.loads(line)["case_id"] for line in lines]
    assert len(ids) == 2 and len(set(ids)) == 2, "details 不重复、不丢行"
    with bench._lock:
        findings = bench._conn.execute(
            "SELECT COUNT(*) FROM evaluation_findings WHERE run_id = ?",
            (first["run_id"],)).fetchone()[0]
        row = bench._conn.execute(
            "SELECT case_count, finished_at FROM evaluation_runs WHERE run_id = ?",
            (first["run_id"],)).fetchone()
    assert findings == 2
    assert row["case_count"] == 2 and row["finished_at"]


def test_resumeRejectsConfigMismatch(bench):
    cases = _seed(bench)
    first = bench.runOntology(cases, _search([]), topK=5)
    with pytest.raises(ValueError, match="resume 配置不一致"):
        bench.runOntology(cases, _search([]), topK=3,
                          resumeDir=first["artifact_dir"])


def test_resumeRejectsIdentityMismatch(bench):
    cases = _seed(bench)
    first = bench.runOntology(cases, _search([]), topK=5)
    detailsPath = Path(first["artifact_dir"]) / "details.jsonl"
    lines = detailsPath.read_text(encoding="utf-8").splitlines()
    firstLine = json.loads(lines[0])
    firstLine["query"] = "tampered-query"
    lines[0] = json.dumps(firstLine, ensure_ascii=False, sort_keys=True)
    detailsPath.write_text("\n".join(lines) + "\n", encoding="utf-8")

    with pytest.raises(ValueError, match="身份不一致"):
        bench.runOntology(cases, _search([]), topK=5,
                          resumeDir=first["artifact_dir"])


def test_resumeRejectsCaseSetDrift(bench):
    cases = _seed(bench)
    first = bench.runOntology(cases, _search([]), topK=5)
    bench.addCase("q-three", ["e3"], tenantId="default", agentId="",
                  externalId="ext3")
    drifted = bench.cases(tenantId="default", agentId="")
    with pytest.raises(ValueError, match="case_count|case_digest"):
        bench.runOntology(drifted, _search([]), topK=5,
                          resumeDir=first["artifact_dir"])


def test_resumeBaselineArmRunsOnlyMissingCase(bench):
    """N-08 红灯：resume 时 baseline 臂只补缺席 case，已完成读数复用不重跑。"""
    cases = _seed(bench)
    baselineCalls = []

    def baseline(query):
        baselineCalls.append(query)
        entry = "e1" if query == "q-one" else "e2"
        return {"entry_ids": [entry], "fact_ids": [], "spans": []}

    first = bench.runOntology(cases, _search([]), topK=5,
                              baselineSearchFn=baseline)
    assert len(baselineCalls) == 2
    runDir = first["artifact_dir"]
    dropped = _dropLastDetail(bench, runDir, first["run_id"])

    baselineCalls.clear()
    resumed = bench.runOntology(cases, _search([]), topK=5,
                                baselineSearchFn=baseline, resumeDir=runDir)
    assert baselineCalls == [dropped["query"]], "baseline 臂只跑 details 缺席的 case"
    assert resumed["context"]["baseline_metrics"]["entry_recall_at_k"] == 1.0, \
        "已完成 case 的基线读数必须复用，均值分母仍是全量"


def test_baselineErrorCountedAndExcludedFromMean(bench):
    """N-09 红灯：基线异常必须点名 error_class 且不计入均值，不能冒充零命中。"""
    cases = _seed(bench)

    def baseline(query):
        if query == "q-two":
            raise TimeoutError("baseline down")
        return {"entry_ids": ["e1"], "fact_ids": [], "spans": []}

    report = bench.runOntology(cases, _search([]), topK=5,
                               baselineSearchFn=baseline)
    assert report["context"]["baseline_error_count"] == 1
    assert report["context"]["baseline_metrics"]["entry_recall_at_k"] == 1.0, \
        "故障 case 不进基线均值（否则被误读为零命中）"

    artifacts = json.loads(
        (Path(report["artifact_dir"]) / "baseline_results.json").read_text(encoding="utf-8"))
    errored = [row for row in artifacts["cases"] if row.get("status") == "error"]
    qTwo = next(case for case in cases if case["query"] == "q-two")
    assert len(errored) == 1
    assert errored[0]["case_id"] == qTwo["case_id"]
    assert errored[0]["error_class"] == "TimeoutError"

    metrics = json.loads(
        (Path(report["artifact_dir"]) / "metrics.json").read_text(encoding="utf-8"))
    assert metrics["baseline_error_count"] == 1
