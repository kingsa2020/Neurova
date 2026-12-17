# -*- coding: utf-8 -*-
"""O1 模拟生产域真值：单域 fixture 跨 CQ 对拍（simulated，不冒充生产）。"""
from __future__ import annotations

import pytest

from neurova.benchmark.cq_simulated_domain import (
    buildSimulatedDomain,
    evaluateSimulatedDomain,
)
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore


def testSimulatedDomainCoversTwelveCqsAtFullAccuracy(tmp_path):
    store = KnowledgeFactStore(str(tmp_path / "domain.db"))
    context = buildSimulatedDomain(store)

    report = evaluateSimulatedDomain(store, context)

    assert report["simulated"] is True
    assert report["source"] == "simulated-domain-v1"
    assert report["caseCount"] == 12
    assert report["accuracy"] == 1.0
    assert {case["cqId"] for case in report["cases"]} >= {
        "CQ-01", "CQ-02", "CQ-03", "CQ-04", "CQ-05", "CQ-06", "CQ-08", "CQ-10", "CQ-12", "CQ-13", "CQ-14", "CQ-15",
    }
    store.close()


def testSimulatedDomainReportsMismatchInsteadOfForcingPass(tmp_path):
    store = KnowledgeFactStore(str(tmp_path / "domain2.db"))
    context = buildSimulatedDomain(store)
    context["expected"]["CQ-13"] = ["ghost"]

    report = evaluateSimulatedDomain(store, context)

    cq13 = next(case for case in report["cases"] if case["cqId"] == "CQ-13")
    assert cq13["exact"] is False
    assert report["accuracy"] < 1.0
    store.close()


def testSimulatedDomainAutoOraclesMeasureAllFiveCqs(tmp_path):
    store = KnowledgeFactStore(str(tmp_path / "auto.db"))
    context = buildSimulatedDomain(store)

    report = evaluateSimulatedDomain(store, context)

    auto = {row["cqId"]: row for row in report["auto"]}
    for cqId in ("CQ-01", "CQ-02", "CQ-03", "CQ-05", "CQ-10"):
        assert auto[cqId]["accuracyState"] == "measured", cqId
        assert auto[cqId]["accuracy"] == 1.0, cqId
    store.close()


def testSimulatedProductionRowsMeasureCq01And10(tmp_path):
    from neurova.benchmark.cq_simulated_domain import simulatedProductionRows
    from neurova.knowledge.ontology.cq_matrix import CQ_TRACE_ROWS

    store = KnowledgeFactStore(str(tmp_path / "rows.db"))
    context = buildSimulatedDomain(store)

    report = simulatedProductionRows(store, context)

    byId = {row["cqId"]: row for row in report["rows"]}
    assert report["simulated"] is True
    assert len(byId) == len(CQ_TRACE_ROWS)
    for cqId in ("CQ-01", "CQ-02", "CQ-03", "CQ-05", "CQ-10"):
        assert byId[cqId]["accuracyState"] == "measured", cqId
        assert byId[cqId]["accuracy"] == 1.0, cqId
    store.close()


# ── 全 25 CQ 模拟数据源（CQ-07/09/11/16..25 补齐）─────────────────────


def testSimulatedAllCqsCoverTwentyFiveAtFullAccuracy(tmp_path):
    pytest.importorskip("rdflib")  # CQ-22 SPARQL 面为可选生产依赖（CI 已装）
    from neurova.benchmark.cq_simulated_sources import (
        buildSimulatedAllCqs,
        evaluateSimulatedAllCqs,
    )

    store = KnowledgeFactStore(str(tmp_path / "all.db"))
    context = buildSimulatedAllCqs(store)

    report = evaluateSimulatedAllCqs(store, context)

    assert report["simulated"] is True
    assert report["caseCount"] == 25
    assert report["accuracy"] == 1.0
    assert {case["cqId"] for case in report["cases"]} == {
        "CQ-%02d" % index for index in range(1, 26)
    }
    missed = [case["cqId"] for case in report["cases"] if not case["exact"]]
    assert missed == [], "未 exact 的 CQ: %s" % missed
    assert all(case["simulated"] is True for case in report["cases"])
    store.close()


def testSimulatedAllCqsReportMismatchInsteadOfForcingPass(tmp_path):
    pytest.importorskip("rdflib")  # CQ-22 SPARQL 面为可选生产依赖（CI 已装）
    from neurova.benchmark.cq_simulated_sources import (
        buildSimulatedAllCqs,
        evaluateSimulatedAllCqs,
    )

    store = KnowledgeFactStore(str(tmp_path / "all2.db"))
    context = buildSimulatedAllCqs(store)
    context["expected"]["CQ-16"] = [{"decision_id": "ghost", "link_kind": "caused",
                                     "side": "up"}]

    report = evaluateSimulatedAllCqs(store, context)

    cq16 = next(case for case in report["cases"] if case["cqId"] == "CQ-16")
    assert cq16["exact"] is False
    assert report["accuracy"] < 1.0
    store.close()


def testSimulatedCqMatrixRowsMarksAllTwentyFiveMeasured(tmp_path):
    from neurova.benchmark.cq_simulated_sources import (
        buildSimulatedAllCqs,
        simulatedCqMatrixRows,
    )

    store = KnowledgeFactStore(str(tmp_path / "simrows.db"))
    context = buildSimulatedAllCqs(store)

    report = simulatedCqMatrixRows(store, context)

    assert report["simulated"] is True
    assert report["caseCount"] == 25 and report["passed"] == 25
    assert len(report["rows"]) == 25
    assert all(row["simulated"] is True for row in report["rows"])
    assert all(row["accuracyState"] == "measured" for row in report["rows"])
    assert all(row["accuracy"] == 1.0 for row in report["rows"])
    store.close()


def testSimulatedAllCqsDoNotWriteProductionMatrix(tmp_path, monkeypatch):
    """模拟域只读生产读面之外的部分：不得调用 cqTraceRowsWithAccuracy 写矩阵。"""
    from neurova.knowledge.ontology import cq_matrix
    pytest.importorskip("rdflib")  # CQ-22 SPARQL 面为可选生产依赖（CI 已装）
    from neurova.benchmark.cq_simulated_sources import (
        buildSimulatedAllCqs,
        evaluateSimulatedAllCqs,
    )

    def forbidden(*args, **kwargs):
        raise AssertionError("模拟域不得调用生产 CQ 矩阵读面")

    monkeypatch.setattr(cq_matrix, "cqTraceRowsWithAccuracy", forbidden)
    store = KnowledgeFactStore(str(tmp_path / "all3.db"))
    context = buildSimulatedAllCqs(store)

    report = evaluateSimulatedAllCqs(store, context)

    assert report["accuracy"] == 1.0
    store.close()
