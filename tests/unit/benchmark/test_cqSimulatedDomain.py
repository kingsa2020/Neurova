# -*- coding: utf-8 -*-
"""O1 模拟生产域真值：单域 fixture 跨 CQ 对拍（simulated，不冒充生产）。"""
from __future__ import annotations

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
    assert set(auto) == {"CQ-01", "CQ-02", "CQ-03", "CQ-05", "CQ-10"}
    assert all(row["accuracyState"] == "measured" for row in auto.values())
    assert all(row["accuracy"] == 1.0 for row in auto.values())
    store.close()


def testSimulatedProductionRowsMeasureCq01And10(tmp_path):
    from neurova.benchmark.cq_simulated_domain import simulatedProductionRows

    store = KnowledgeFactStore(str(tmp_path / "rows.db"))
    context = buildSimulatedDomain(store)

    report = simulatedProductionRows(store, context)

    byId = {row["cqId"]: row for row in report["rows"]}
    assert report["simulated"] is True
    assert len(byId) == 25
    for cqId in ("CQ-01", "CQ-02", "CQ-03", "CQ-05", "CQ-10"):
        assert byId[cqId]["accuracyState"] == "measured", cqId
        assert byId[cqId]["accuracy"] == 1.0, cqId
    store.close()
