# -*- coding: utf-8 -*-
"""评测端点租户收窄（AH-1）：基线只读本租户，跨租户 run 不比较。"""

from __future__ import annotations

import types

import pytest


class _FakeBench:
    def __init__(self):
        self.baselineCalls = []
        self.runByIdCalls = []

    def baseline(self, tenantId="default", agentId=""):
        self.baselineCalls.append((tenantId, agentId))
        return None

    def caseCount(self, tenantId=None, agentId=None):
        return 0

    def runById(self, runId, tenantId=None, agentId=None):
        self.runByIdCalls.append((runId, tenantId, agentId))
        return None

    def compareVariants(self, runA, runB, minCases=30):
        if str(runA.get("tenant_id")) != str(runB.get("tenant_id")) \
                or str(runA.get("agent_id")) != str(runB.get("agent_id")):
            raise ValueError("评测 run 跨租户/跨 agent，拒绝比较")
        return {"verdict": "inconclusive"}


@pytest.fixture()
def fakeBench(monkeypatch):
    fake = _FakeBench()
    monkeypatch.setattr(
        "neurova.knowledge.evaluation.get_retrieval_benchmark", lambda: fake
    )
    monkeypatch.setattr(
        "neurova.knowledge.evaluation.retrieval_benchmark.get_retrieval_benchmark",
        lambda: fake,
    )
    return fake


@pytest.mark.asyncio
async def test_baselinePassesTenantAndAgentToBench(fakeBench):
    from neurova.api.endpoints import knowledge_core as core

    request = types.SimpleNamespace(query_params={"agent_id": "agent_1"})
    payload = await core.get_evaluation_baseline(
        request, {"tenant_id": "tenant_a", "role": "admin"}
    )

    assert payload["measure_state"] == "unevidenced"
    assert fakeBench.baselineCalls == [("tenant_a", "agent_1")]


@pytest.mark.asyncio
async def test_compareRejectsCrossAgentRuns(fakeBench):
    from fastapi import HTTPException

    from neurova.api.endpoints import knowledge_core as core

    fakeBench.runById = lambda runId, tenantId=None, agentId=None: {
        "run_id": runId, "tenant_id": tenantId or "tenant_a",
        "agent_id": "agent_1" if runId == "a" else "agent_2",
        "case_count": 10,
    }
    request = types.SimpleNamespace(query_params={})
    body = types.SimpleNamespace(run_a="a", run_b="b", min_cases=1)

    with pytest.raises(HTTPException) as exc:
        await core.compare_evaluation_runs(
            request, body, {"tenant_id": "tenant_a", "role": "admin"}
        )

    assert exc.value.status_code == 400
