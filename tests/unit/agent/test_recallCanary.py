# -*- coding: utf-8 -*-
"""M1 S3 金丝雀：租户风险分级 + opt-in + 最小范围可灰度回滚。"""
from __future__ import annotations

from neurova.agent import recall_canary
from neurova.agent.recall_canary import assessCanaryRisk
from neurova.agent.recall_coordinate import fusionMode


def testLowRiskOptInScopeIsCanaryEligible():
    result = assessCanaryRisk(
        "tenant-a", "agent-1",
        optIn=True, agentCount=2, highRiskToolCount=0, crossTenant=False,
    )

    assert result["grade"] == "low"
    assert result["eligible"] is True
    assert result["reasons"] == []


def testCanaryRequiresOptIn():
    result = assessCanaryRisk(
        "tenant-a", "agent-1",
        optIn=False, agentCount=1, highRiskToolCount=0, crossTenant=False,
    )

    assert result["eligible"] is False
    assert any("opt-in" in reason for reason in result["reasons"])


def testCrossTenantOrHighRiskIsNotEligible():
    cross = assessCanaryRisk(
        "tenant-a", "agent-1",
        optIn=True, agentCount=1, highRiskToolCount=0, crossTenant=True,
    )
    big = assessCanaryRisk(
        "tenant-a", "agent-1",
        optIn=True, agentCount=11, highRiskToolCount=0, crossTenant=False,
    )
    riskyTool = assessCanaryRisk(
        "tenant-a", "agent-1",
        optIn=True, agentCount=1, highRiskToolCount=1, crossTenant=False,
    )

    assert cross["grade"] == "high" and cross["eligible"] is False
    assert big["grade"] == "high" and big["eligible"] is False
    assert riskyTool["grade"] == "medium" and riskyTool["eligible"] is False


def testCanaryModePromotesOptInLowRiskScopeWhenBaseOff(monkeypatch):
    monkeypatch.setenv("NEUROVA_RECALL_FUSION_V2", "off")
    monkeypatch.setenv("NEUROVA_RECALL_FUSION_V2_CANARY", "on")
    monkeypatch.setenv("NEUROVA_RECALL_CANARY_OPT_IN", '["tenant-a"]')
    monkeypatch.setattr(recall_canary, "_tenantAgentCount", lambda _tenant: 1)
    monkeypatch.setattr(recall_canary, "_highRiskToolCount", lambda _tenant, _agent: 0)
    monkeypatch.setattr(recall_canary, "_isCrossTenant", lambda _tenant, _agent: False)

    assert fusionMode("tenant-a", "agent-1") == "on"
    assert fusionMode("tenant-b", "agent-1") == "off"


def testExplicitScopeMappingOverridesCanary(monkeypatch):
    monkeypatch.setenv("NEUROVA_RECALL_FUSION_V2", "on")
    monkeypatch.setenv("NEUROVA_RECALL_FUSION_V2_CANARY", "on")
    monkeypatch.setenv("NEUROVA_RECALL_CANARY_OPT_IN", '["tenant-a"]')
    monkeypatch.setenv("NEUROVA_RECALL_FUSION_V2_SCOPES", '{"tenant-a": "shadow"}')
    monkeypatch.setattr(recall_canary, "_tenantAgentCount", lambda _tenant: 1)
    monkeypatch.setattr(recall_canary, "_highRiskToolCount", lambda _tenant, _agent: 0)
    monkeypatch.setattr(recall_canary, "_isCrossTenant", lambda _tenant, _agent: False)

    assert fusionMode("tenant-a", "agent-1") == "shadow"


def testCanaryStopsAfterSuccessRateDrop(monkeypatch):
    monkeypatch.setenv("NEUROVA_RECALL_CANARY_BASELINE_SUCCESS", "0.8")
    recall_canary.resetCanaryGuard()

    for index in range(30):
        recall_canary.recordCanaryOutcome(
            "tenant-a", "agent-1", success=index < 20
        )

    readout = recall_canary.canaryStopReadout("tenant-a", "agent-1")
    assert readout["stopped"] is True
    assert readout["reason"] == "success_rate_drop"
    assert recall_canary.canaryStopped("tenant-a", "agent-1") is True


def testCanaryUnauthorizedActionStopsImmediately():
    recall_canary.resetCanaryGuard()

    readout = recall_canary.recordCanaryOutcome(
        "tenant-a", "agent-1", success=True, unauthorized=True
    )

    assert readout["stopped"] is True
    assert readout["reason"] == "unauthorized_action"
    assert recall_canary.canaryStopped("tenant-a", "agent-1") is True


def testFusionModeFallsBackWhenCanaryStopped(monkeypatch):
    monkeypatch.setenv("NEUROVA_RECALL_FUSION_V2", "off")
    monkeypatch.setenv("NEUROVA_RECALL_FUSION_V2_CANARY", "on")
    monkeypatch.setenv("NEUROVA_RECALL_CANARY_BASELINE_SUCCESS", "0.8")
    monkeypatch.setattr(recall_canary, "canaryEligible", lambda _t, _a: {"eligible": True})
    recall_canary.resetCanaryGuard()

    assert fusionMode("tenant-a", "agent-1") == "on"
    for index in range(30):
        recall_canary.recordCanaryOutcome(
            "tenant-a", "agent-1", success=index < 20
        )
    assert fusionMode("tenant-a", "agent-1") == "off"
