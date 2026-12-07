# -*- coding: utf-8 -*-
"""D-24 shadow 报表红灯/契约：解析、门槛判定、unknown 不冒充 pass。"""

from __future__ import annotations

import pytest

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.foundation.event_abox_shadow import (
    buildShadowReport,
    parseMetricsText,
)

METRICS = """# HELP x
neurova_event_abox_events_total{mode="shadow"} 100.0
neurova_event_abox_dropped_total{reason="tenant_missing"} 1.0
neurova_event_abox_dropped_total{reason="no_payload"} 1.0
neurova_event_abox_rebuild_same_total{outcome="same"} 99.0
neurova_event_abox_rebuild_same_total{outcome="changed"} 1.0
neurova_event_abox_duration_seconds_count{mode="shadow",phase="build"} 100.0
neurova_event_abox_duration_seconds_bucket{mode="shadow",phase="build",le="0.01"} 80.0
neurova_event_abox_duration_seconds_bucket{mode="shadow",phase="build",le="0.05"} 96.0
neurova_event_abox_duration_seconds_bucket{mode="shadow",phase="build",le="0.1"} 100.0
"""


@pytest.fixture()
def store():
    s = KnowledgeFactStore(":memory:")
    yield s
    s.close()


def test_parseAndGateReadings(store):
    for tenant in ("t1", "t2", "t3"):
        for _ in range(2):
            store.insertActivity("extract", {"tenant": tenant}, tenantId=tenant)
    report = buildShadowReport(METRICS, store, minItems=2, minDays=0,
                               minTenants=3, maxDropRate=0.05,
                               minRebuildRate=0.99)
    assert report["g1"]["pass"] is True
    assert report["g3"]["dropRate"] == pytest.approx(0.0196, abs=1e-3)
    assert report["g3"]["pass"] is True
    assert report["g4"]["rebuildRate"] == 0.99
    assert report["g4"]["pass"] is True
    assert report["g5"]["buildP95"] == 0.05
    assert report["g2"]["manual"] is True


def test_emptyDataIsUnknownNotPass(store):
    report = buildShadowReport("", store, minItems=30000, minDays=30)
    assert report["g1"]["pass"] is False
    assert report["g3"]["pass"] is None
    assert report["g4"]["pass"] is None
    assert report["g5"]["buildP95"] is None

METRICS_ON = METRICS.replace('mode="shadow"', 'mode="on"')

def test_onModeReportUsesOnSamples(store):
    from neurova.knowledge.foundation.event_abox_shadow import buildShadowReport

    report = buildShadowReport(METRICS_ON, store, mode="on",
                               minItems=0, minDays=0, minTenants=0)
    assert report["g3"]["triggers"] == 102
    assert report["g3"]["dropRate"] == pytest.approx(0.0196, abs=1e-3)
