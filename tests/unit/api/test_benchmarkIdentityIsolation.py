# -*- coding: utf-8 -*-
"""P1-1：benchmark 运行归属必须取认证身份，禁止 request.state 匿名回落与跨用户读取。"""
from fastapi import FastAPI
from fastapi.testclient import TestClient

import pytest

from neurova.api.endpoints import benchmark as benchmark_api


@pytest.fixture(autouse=True)
def _isolatedBenchmarkState(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path))
    savedRuns = dict(benchmark_api._RUNS_STORE)
    savedUserRuns = {k: list(v) for k, v in benchmark_api._USER_RUNS.items()}
    savedMultiRuns = dict(benchmark_api._MULTI_RUNS_STORE)
    benchmark_api._RUNS_STORE.clear()
    benchmark_api._USER_RUNS.clear()
    benchmark_api._MULTI_RUNS_STORE.clear()
    yield
    benchmark_api._RUNS_STORE.clear()
    benchmark_api._RUNS_STORE.update(savedRuns)
    benchmark_api._USER_RUNS.clear()
    benchmark_api._USER_RUNS.update(savedUserRuns)
    benchmark_api._MULTI_RUNS_STORE.clear()
    benchmark_api._MULTI_RUNS_STORE.update(savedMultiRuns)


def _clientFor(userId: str) -> TestClient:
    app = FastAPI()
    app.include_router(benchmark_api.router, prefix="/api/v1/benchmark")
    from neurova.api.auth import get_current_user as _gcu

    app.dependency_overrides[_gcu] = lambda: {
        "user_id": userId,
        "username": userId,
        "role": "admin",
        "neuser_id": userId,
    }
    return TestClient(app)


def _startSimulatedRun(client: TestClient, agent_id: str = "agent-identity") -> dict:
    resp = client.post(
        "/api/v1/benchmark/run",
        json={
            "suite_id": "reasoning-v1",
            "agent_id": agent_id,
            "config": {"simulated": True},
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def testRunUsesAuthenticatedUserIdAndIsolationAcrossUsers():
    alice = _clientFor("alice")
    created = _startSimulatedRun(alice)
    assert created["user_id"] == "alice"
    runId = created["run_id"]

    aliceList = alice.get("/api/v1/benchmark/runs").json()["data"]
    assert [row["run_id"] for row in aliceList["items"]] == [runId]

    bob = _clientFor("bob")
    bobList = bob.get("/api/v1/benchmark/runs").json()["data"]
    assert bobList["items"] == []
    bobResults = bob.get("/api/v1/benchmark/results").json()["data"]
    assert bobResults["items"] == []
    assert bob.get(f"/api/v1/benchmark/runs/{runId}").status_code == 403
    bobAgent = bob.get("/api/v1/benchmark/agents/agent-identity").json()["data"]
    assert bobAgent["total"] == 0
    bobCompare = bob.post(
        "/api/v1/benchmark/compare", json={"agent_ids": ["agent-identity", "agent-other"]}
    ).json()["data"]["comparison"]
    assert bobCompare["agent-identity"]["runs"] == 0


def testLegacyAnonymousRunSealedFromAuthenticatedUsers():
    from neurova.benchmark.suite_run_store import saveSuiteRun

    saveSuiteRun({
        "run_id": "r-legacy-anonymous",
        "user_id": "anonymous",
        "status": "completed",
        "started_at": "2026-12-01T00:00:00+00:00",
    })

    alice = _clientFor("alice")
    listed = alice.get("/api/v1/benchmark/runs").json()["data"]
    assert listed["items"] == []
    assert alice.get("/api/v1/benchmark/runs/r-legacy-anonymous").status_code == 403


def testMultiAgentRunAttributedToAuthenticatedAdmin(monkeypatch):
    monkeypatch.setattr(benchmark_api, "_executeMultiAgentRun", lambda *args, **kwargs: None)
    alice = _clientFor("alice")
    resp = alice.post(
        "/api/v1/benchmark/multi-agent/run",
        json={"agent_id": "agent-identity", "modes": ["solo"], "task_ids": []},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["user_id"] == "alice"