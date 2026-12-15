# -*- coding: utf-8 -*-
"""V1 余 7 条 CQ 的 fixture-only 判据（只算模拟域，不冒充生产 measured）。

这些 CQ 在生产库没有可独立取数的域数据；先把模拟域 fixture 的设计真值
固化成逐条判据，等真实数据到位再写生产 oracle。生产矩阵仍不得出现它们。
"""
from __future__ import annotations

from neurova.benchmark.cq_simulated_sources import (
    buildSimulatedAllCqs,
    evaluateSimulatedAllCqs,
)
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore

FIXTURE_ONLY_CRITERIA = {
    "CQ-04": ["发货"],
    "CQ-11": {"findingCounts": {"High": 0, "Medium": 1},
              "allowedAdmitted": True},
    "CQ-12": {"W1": 100.0, "W2": 50.0},
    "CQ-14": {
        "added": [["C1", "located_in", "RegionZ"],
                  ["RegionA", "located_in", "RegionZ"],
                  ["W1", "stock_level", "100"],
                  ["W2", "stock_level", "50"]],
        "removed": [],
    },
    "CQ-18": ["甲。", "乙。", "丙。"],
    "CQ-21": [["A21", "B21"], ["A21", "C21"], ["B21", "C21"]],
    "CQ-23": {"admitted": 2,
              "facts": [["order:alpha", "has_status", "open"],
                        ["order:beta", "has_status", "closed"]]},
}


def testFixtureOnlyCriteriaHoldInSimulatedDomain(tmp_path):
    store = KnowledgeFactStore(str(tmp_path / "fixture_only.db"))
    context = buildSimulatedAllCqs(store)

    report = evaluateSimulatedAllCqs(store, context)
    cases = {case["cqId"]: case for case in report["cases"]}

    for cqId, criteria in FIXTURE_ONLY_CRITERIA.items():
        case = cases[cqId]
        assert case["simulated"] is True, cqId
        assert case["truthKind"] == "independent", cqId
        assert case["expected"] == criteria, cqId
        assert case["actual"] == criteria, cqId
        assert case["exact"] is True, cqId
    store.close()


def testProductionOracleDoesNotClaimFixtureOnlyCqs(tmp_path):
    from neurova.benchmark.cq_accuracy import evaluateCqAccuracy

    store = KnowledgeFactStore(str(tmp_path / "fixture_only_prod.db"))
    context = buildSimulatedAllCqs(store)

    reports = {item["cqId"]: item for item in evaluateCqAccuracy(
        store, context["engine"])}

    for cqId in FIXTURE_ONLY_CRITERIA:
        assert cqId not in reports, "%s 不得由生产 oracle 冒充" % cqId
    store.close()


def testVirtualMissingDomainReportCoversSevenFixtureOnlyCqs(tmp_path):
    from neurova.benchmark.cq_simulated_sources import virtualMissingDomainReport

    store = KnowledgeFactStore(str(tmp_path / "virtual_missing.db"))
    context = buildSimulatedAllCqs(store)

    report = virtualMissingDomainReport(store, context)

    assert report["simulated"] is True
    assert report["caseCount"] == 7
    assert report["passed"] == 7
    assert report["accuracy"] == 1.0
    assert {case["cqId"] for case in report["cases"]} == set(FIXTURE_ONLY_CRITERIA)
    assert all(case["simulated"] is True for case in report["cases"])
    store.close()
