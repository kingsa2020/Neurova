# -*- coding: utf-8 -*-
"""sourceWeights 多源调度治理读面：GET /rsi/candidates/weighted。

钉住：读面经 ``GenerationOrchestrator.weightedPendingCandidates`` 出三臂
加权顺序；策略权重来自最新台账；世代管线未装配按真因 503，不静默 200。
"""

from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.auth_headers import overrideIdentity

PREFIX = "/api/v1/governance/rsi/candidates/weighted"


class _Proposal:
    def __init__(self, proposalId: str, proposalType):
        self.proposal_id = proposalId
        self.proposal_type = proposalType
        self.target = "skills/demo.md"
        self.risk_level = "medium"
        self.created_at = "2026-12-11T10:00:00+00:00"


class _Proposer:
    def list_pending_proposals(self):
        from neurova.evolution.rsi.self_improvement_proposer import ProposalType

        return [
            _Proposal("pr-1", ProposalType.PR_PATCH),
            _Proposal("skill-1", ProposalType.SKILL_MANIFEST),
        ]


class _StubRsi:
    """RSI 编排器边界桩：测试只经过收集器读取的三处接口。"""

    agent_id = "agentWeightedApi"

    def __init__(self, *, withPipeline: bool):
        from neurova.evolution.rsi.generation_ledger import GenerationLedger
        from neurova.evolution.rsi.generation_orchestrator import (
            GenerationOrchestrator,
        )
        from neurova.evolution.rsi.target_registry import EvolutionTargetRegistry

        self.self_improvement_proposer = _Proposer()
        self.generationOrchestrator = None
        if withPipeline:
            self.generationOrchestrator = GenerationOrchestrator(
                rsiOrchestrator=self,
                ledger=GenerationLedger(),
                registry=EvolutionTargetRegistry(),
            )

    def pendingManualOptimizations(self):
        return [
            {
                "optimization_id": "opt-r1-1",
                "system": "tool_memory",
                "parameter": "tool_memory.success_bonus",
                "application_state": "pending",
            }
        ]


@contextmanager
def _client(rsi):
    from neurova.api.endpoints.governance import router

    app = FastAPI()
    app.include_router(router, prefix="/api/v1/governance")
    overrideIdentity(app, {"user_id": "admin1", "role": "admin"})
    with patch(
        "neurova.api.endpoints.governance._get_rsi_orchestrator",
        return_value=rsi,
    ):
        yield TestClient(app)


def testWeightedCandidatesEndpointUsesPolicyWeights(monkeypatch):
    from neurova.evolution.eval.service import SkillEvolutionService
    from neurova.evolution.rsi import policy_runtime

    monkeypatch.setattr(
        policy_runtime,
        "activeSourceWeights",
        lambda: {"rsi": 0.7, "eval": 0.2, "external": 0.1},
    )
    monkeypatch.setattr(
        SkillEvolutionService,
        "list_proposals",
        lambda self, status=None: [
            {"proposal_id": "eval-1", "skill_id": "demo", "status": "pending"}
        ],
    )
    rsi = _StubRsi(withPipeline=True)
    with _client(rsi) as client:
        response = client.get(PREFIX)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["agent_id"] == "agentWeightedApi"
    assert data["configuredWeights"] == {"rsi": 0.7, "eval": 0.2, "external": 0.1}
    assert data["totalAvailable"] == 4
    assert data["available"] == {"rsi": 1, "eval": 2, "external": 1}
    assert data["order"][0]["source"] == "rsi"
    ids = {item["candidateId"] for item in data["order"]}
    assert ids == {"opt-r1-1", "eval-1", "skill-1", "pr-1"}
    prItem = next(item for item in data["order"] if item["candidateId"] == "pr-1")
    assert prItem["source"] == "external"
    assert prItem["kind"] == "patch"


def testWeightedCandidatesEndpoint503WithoutPipeline():
    rsi = _StubRsi(withPipeline=False)
    with _client(rsi) as client:
        response = client.get(PREFIX)
    assert response.status_code == 503
    assert "世代管线未装配" in response.json()["detail"]
