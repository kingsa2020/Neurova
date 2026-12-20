# -*- coding: utf-8 -*-
"""HS-08 巩固策略配置面与作用域上限（升级计划 波 2 首卡）。

钉住的契约：
- 配置单源：``consolidationPolicy{mission?, maxSchemasPerCycle?, maxCandidates?,
  tokenBudget?}`` 落既有治理设置通道（``consolidation_policies``，按四元作用域 key），
  缺省字段回退 ``sleep_induction`` 既有具名常量（不复制第二份默认值）；清空即回退默认；
- 执行：``runSleepInduction`` / ``selectInductionCandidates`` 按作用域读取策略——
  maxSchemasPerCycle 上限、maxCandidates 选材上限、tokenBudget 提示词预算顺延、
  mission 仅注入本作用域归纳提示词；stats 记录各作用域实际生效值；
- 读/写 API：``GET/PUT/DELETE /api/v1/memory/consolidation-policy`` 作用域门
  （身份+agent_id+chat_scope，用户只能读写自己的作用域），非法配置 400，写/清落审计；
- 无配置行为与旧默认逐项一致（默认 8 schema / 400 候选 / 无 token 上限 / 无 mission）。
"""
from __future__ import annotations

import json
import os

import pytest

from neurova.cognitive_layers.memory_layer.dependency_graph import (
    DependencyGraph,
    reset_dependency_graph,
)

pytestmark = pytest.mark.timeout(300)

_AUDIT_CALLS: list = []


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    reset_dependency_graph()
    monkeypatch.setenv(
        "NEUROVA_GOVERNANCE_SETTINGS",
        str(tmp_path / "governance_settings.json"),
    )
    monkeypatch.delenv("NEUROVA_SLEEP_INDUCTION", raising=False)

    import neurova.security.audit_logger as audit

    _AUDIT_CALLS.clear()

    def _fakeLog(*args, **kwargs):
        _AUDIT_CALLS.append({"args": args, "kwargs": kwargs})
        return True

    monkeypatch.setattr(audit, "log_audit", _fakeLog)
    yield
    reset_dependency_graph()


class _FakeManager:
    def __init__(self, rows):
        self._rows = rows

    def get_all_memories(self, scoped=False):
        return list(self._rows)


def _row(rid, content, embedding, *, scope=("a1", "n1", "u1"), temperature=50.0):
    agent_id, neuser_id, user_id = scope
    return {
        "id": rid,
        "content": content,
        "embedding": embedding,
        "lifecycle_stage": "active",
        "memory_type": "semantic",
        "category": "general",
        "agent_id": agent_id,
        "neuser_id": neuser_id,
        "user_id": user_id,
        "temperature": temperature,
    }


def _independentClusterRows(count, scope=("a1", "n1", "u1")):
    """count 个互不相邻的簇（每簇两条近邻事实）。"""
    rows = []
    for idx in range(count):
        base = [1.0 if j == idx else 0.0 for j in range(count)]
        near = list(base)
        near[0] = 0.1 if idx != 0 else near[0]
        near[idx] = 0.99
        rows.append(_row(f"c{idx}a", f"独立事实{idx}甲", base, scope=scope))
        rows.append(_row(f"c{idx}b", f"独立事实{idx}乙", near, scope=scope))
    return rows


def _numberedLlm(calls=None):
    seen = {"n": 0}

    def _llm(prompt):
        if calls is not None:
            calls.append(prompt)
        seen["n"] += 1
        return json.dumps({
            "name": f"模式{seen['n']}",
            "pattern": f"规律{seen['n']}",
        }, ensure_ascii=False)

    return _llm


def test_defaultsFollowNamedConstantsAndNoConfigBehavesLikeOld(monkeypatch):
    from neurova.cognitive_layers.memory_layer import sleep_induction as si
    from neurova.cognitive_layers.memory_layer.consolidation_policy import (
        effectiveConsolidationPolicy,
        scopePolicyKey,
    )

    scope = ("a1", "n1", "u1", "direct")
    effective = effectiveConsolidationPolicy(scope)
    assert effective["maxSchemasPerCycle"] == si.INDUCTION_MAX_SCHEMAS_PER_CYCLE
    assert effective["maxCandidates"] == si.INDUCTION_MAX_CANDIDATES
    assert effective["tokenBudget"] is None
    assert not effective.get("mission")
    assert effective["overridden"] is False

    monkeypatch.setenv("NEUROVA_SLEEP_INDUCTION", "1")
    rows = _independentClusterRows(10)
    stats = si.runSleepInduction(_FakeManager(rows), _numberedLlm(), graph=DependencyGraph())
    assert stats["schemas"] == si.INDUCTION_MAX_SCHEMAS_PER_CYCLE
    assert stats["deferred"] == 10 - si.INDUCTION_MAX_SCHEMAS_PER_CYCLE
    assert stats["max_schemas"] == si.INDUCTION_MAX_SCHEMAS_PER_CYCLE
    key = scopePolicyKey(scope)
    assert stats["policies"][key]["source"] == "default"
    assert stats["policies"][key]["maxSchemasPerCycle"] == si.INDUCTION_MAX_SCHEMAS_PER_CYCLE


def test_defaultsReadNamedConstantsSingleSource(monkeypatch):
    from neurova.cognitive_layers.memory_layer import sleep_induction as si
    from neurova.cognitive_layers.memory_layer.consolidation_policy import (
        effectiveConsolidationPolicy,
    )

    scope = ("a1", "n1", "u1", "direct")
    monkeypatch.setattr(si, "INDUCTION_MAX_SCHEMAS_PER_CYCLE", 5)
    monkeypatch.setattr(si, "INDUCTION_MAX_CANDIDATES", 7)
    fresh = effectiveConsolidationPolicy(scope)
    assert fresh["maxSchemasPerCycle"] == 5, "默认值必须现读具名常量（单源）"
    assert fresh["maxCandidates"] == 7


def test_policyCapsSchemasPerScope(monkeypatch):
    from neurova.cognitive_layers.memory_layer import sleep_induction as si
    from neurova.cognitive_layers.memory_layer.consolidation_policy import (
        effectiveConsolidationPolicy,
        scopePolicyKey,
        setConsolidationPolicy,
    )

    scope = ("a1", "n1", "u1", "direct")
    effective = setConsolidationPolicy(scope, {"maxSchemasPerCycle": 2}, actor="tester")
    assert effective["maxSchemasPerCycle"] == 2
    assert effective["overridden"] is True
    assert effectiveConsolidationPolicy(scope)["maxSchemasPerCycle"] == 2

    monkeypatch.setenv("NEUROVA_SLEEP_INDUCTION", "1")
    calls = []
    rows = _independentClusterRows(10)
    stats = si.runSleepInduction(
        _FakeManager(rows), _numberedLlm(calls), graph=DependencyGraph(),
    )
    assert stats["schemas"] == 2
    assert stats["deferred"] == 8
    assert len(calls) == 2
    assert stats["max_schemas"] == 2
    key = scopePolicyKey(scope)
    assert stats["policies"][key]["source"] == "override"
    assert stats["policies"][key]["maxSchemasPerCycle"] == 2

    monkeypatch.setenv("NEUROVA_SLEEP_INDUCTION", "1")
    otherScope = ("a2", "n2", "u2", "direct")
    otherStats = si.runSleepInduction(
        _FakeManager(_independentClusterRows(10, scope=("a2", "n2", "u2"))),
        _numberedLlm(),
        graph=DependencyGraph(),
    )
    assert otherStats["schemas"] == si.INDUCTION_MAX_SCHEMAS_PER_CYCLE
    assert otherStats["policies"][scopePolicyKey(otherScope)]["source"] == "default"


def test_maxCandidatesCapsSelectionPerScope(monkeypatch):
    from neurova.cognitive_layers.memory_layer import sleep_induction as si
    from neurova.cognitive_layers.memory_layer.consolidation_policy import (
        scopePolicyKey,
        setConsolidationPolicy,
    )

    scope = ("a1", "n1", "u1", "direct")
    setConsolidationPolicy(scope, {"maxCandidates": 2}, actor="tester")
    rows = [
        _row(f"m{i}", f"候选事实{i}", [1.0, 0.01 * i])
        for i in range(5)
    ]
    buckets = si.selectInductionCandidates(_FakeManager(rows), graph=DependencyGraph())
    assert len(buckets[scope]) == 2

    monkeypatch.setenv("NEUROVA_SLEEP_INDUCTION", "1")
    stats = si.runSleepInduction(_FakeManager(rows), _numberedLlm(), graph=DependencyGraph())
    assert stats["candidates"] == 2
    assert stats["schemas"] == 1
    assert stats["policies"][scopePolicyKey(scope)]["maxCandidates"] == 2


def test_tokenBudgetDefersAndRecordsUsage(monkeypatch):
    from neurova.cognitive_layers.memory_layer import sleep_induction as si
    from neurova.cognitive_layers.memory_layer.consolidation_policy import (
        scopePolicyKey,
        setConsolidationPolicy,
    )

    scope = ("a1", "n1", "u1", "direct")
    monkeypatch.setenv("NEUROVA_SLEEP_INDUCTION", "1")
    rows = [
        _row("m1", "部署失败后回滚到上一版本", [1.0, 0.0]),
        _row("m2", "发布出错时回滚上一版本", [0.99, 0.1]),
    ]
    key = scopePolicyKey(scope)

    setConsolidationPolicy(scope, {"tokenBudget": 1}, actor="tester")
    calls = []
    stats = si.runSleepInduction(
        _FakeManager(rows), _numberedLlm(calls), graph=DependencyGraph(),
    )
    assert calls == [], "预算不足不得调用 LLM"
    assert stats["schemas"] == 0
    assert stats["token_deferred"] == 1
    assert stats["token_used"].get(key, 0) == 0
    assert stats["policies"][key]["tokenBudget"] == 1

    setConsolidationPolicy(scope, {"tokenBudget": 10000}, actor="tester")
    stats2 = si.runSleepInduction(
        _FakeManager(rows), _numberedLlm(), graph=DependencyGraph(),
    )
    assert stats2["schemas"] == 1
    assert stats2["token_deferred"] == 0
    assert stats2["token_used"][key] > 0
    assert stats2["policies"][key]["tokenBudget"] == 10000


def test_missionOnlyInjectedIntoOwnScopePrompt(monkeypatch):
    from neurova.cognitive_layers.memory_layer import sleep_induction as si
    from neurova.cognitive_layers.memory_layer.consolidation_policy import (
        scopePolicyKey,
        setConsolidationPolicy,
    )

    scopeA = ("a1", "n1", "u1", "direct")
    scopeB = ("a1", "n2", "u2", "direct")
    setConsolidationPolicy(scopeA, {"mission": "只归纳部署规范"}, actor="tester")
    rows = [
        _row("a1", "部署规范甲", [1.0, 0.0], scope=("a1", "n1", "u1")),
        _row("a2", "部署规范乙", [0.99, 0.1], scope=("a1", "n1", "u1")),
        _row("b1", "饮食偏好甲", [0.0, 1.0], scope=("a1", "n2", "u2")),
        _row("b2", "饮食偏好乙", [0.1, 0.99], scope=("a1", "n2", "u2")),
    ]
    prompts = []
    monkeypatch.setenv("NEUROVA_SLEEP_INDUCTION", "1")
    stats = si.runSleepInduction(
        _FakeManager(rows), _numberedLlm(prompts), graph=DependencyGraph(),
    )
    assert len(prompts) == 2
    aPrompt = next(p for p in prompts if "部署规范甲" in p)
    bPrompt = next(p for p in prompts if "饮食偏好甲" in p)
    assert "只归纳部署规范" in aPrompt
    assert "只归纳部署规范" not in bPrompt
    assert stats["policies"][scopePolicyKey(scopeA)]["missionSet"] is True
    assert stats["policies"][scopePolicyKey(scopeB)]["missionSet"] is False


def test_invalidPolicyRejectedAndClearRevertsDefaults():
    from neurova.cognitive_layers.memory_layer import sleep_induction as si
    from neurova.cognitive_layers.memory_layer.consolidation_policy import (
        ConsolidationPolicyError,
        clearConsolidationPolicy,
        effectiveConsolidationPolicy,
        setConsolidationPolicy,
    )

    scope = ("a1", "n1", "u1", "direct")
    badPolicies = [
        {"maxSchemasPerCycle": 0},
        {"maxSchemasPerCycle": True},
        {"maxSchemasPerCycle": "2"},
        {"maxSchemasPerCycle": 10_000},
        {"maxCandidates": -1},
        {"tokenBudget": 0},
        {"mission": 123},
        {"mission": "x" * 501},
        {"unknownField": 1},
    ]
    for bad in badPolicies:
        with pytest.raises(ConsolidationPolicyError):
            setConsolidationPolicy(scope, bad, actor="tester")

    assert effectiveConsolidationPolicy(scope)["overridden"] is False
    setConsolidationPolicy(scope, {"maxSchemasPerCycle": 3, "mission": "目标"}, actor="tester")
    cleared = clearConsolidationPolicy(scope, actor="tester")
    assert cleared["overridden"] is False
    assert cleared["maxSchemasPerCycle"] == si.INDUCTION_MAX_SCHEMAS_PER_CYCLE
    assert not cleared.get("mission")


def test_apiPutGetDeleteScopeGateInvalid400AndAudit():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from neurova.api.endpoints.memory import consolidation_policy as cp_api
    from neurova.cognitive_layers.memory_layer import sleep_induction as si
    from neurova.cognitive_layers.memory_layer.consolidation_policy import scopePolicyKey
    from tests.auth_headers import bearerHeaders

    app = FastAPI()
    app.include_router(cp_api.router, prefix="/api/v1/memory")
    scopeA = ("agentA", "alice", "alice", "direct")
    key = scopePolicyKey(scopeA)

    with TestClient(app) as client:
        put = client.put(
            "/api/v1/memory/consolidation-policy",
            params={"agent_id": "agentA", "chat_scope": "direct"},
            json={
                "mission": "只归纳部署规范",
                "maxSchemasPerCycle": 2,
                "maxCandidates": 50,
                "tokenBudget": 1000,
            },
            headers=bearerHeaders("alice"),
        )
        assert put.status_code == 200, put.text
        policy = (put.json().get("data") or {}).get("policy") or {}
        assert policy["mission"] == "只归纳部署规范"
        assert policy["maxSchemasPerCycle"] == 2
        assert policy["maxCandidates"] == 50
        assert policy["tokenBudget"] == 1000
        assert policy["overridden"] is True

        getAlice = client.get(
            "/api/v1/memory/consolidation-policy",
            params={"agent_id": "agentA", "chat_scope": "direct"},
            headers=bearerHeaders("alice"),
        )
        assert getAlice.status_code == 200, getAlice.text
        aliceData = getAlice.json().get("data") or {}
        assert aliceData["policy"]["maxSchemasPerCycle"] == 2
        assert aliceData["override"]["mission"] == "只归纳部署规范"

        getBob = client.get(
            "/api/v1/memory/consolidation-policy",
            params={"agent_id": "agentA", "chat_scope": "direct"},
            headers=bearerHeaders("bob"),
        )
        assert getBob.status_code == 200, getBob.text
        bobData = getBob.json().get("data") or {}
        assert bobData["policy"]["overridden"] is False
        assert bobData["policy"]["maxSchemasPerCycle"] == si.INDUCTION_MAX_SCHEMAS_PER_CYCLE
        assert not bobData["policy"].get("mission")

        for bad in (
            {"maxSchemasPerCycle": 0},
            {"maxSchemasPerCycle": "2"},
            {"mission": 123},
            {"unknownField": 1},
        ):
            resp = client.put(
                "/api/v1/memory/consolidation-policy",
                params={"agent_id": "agentA", "chat_scope": "direct"},
                json=bad,
                headers=bearerHeaders("alice"),
            )
            assert resp.status_code == 400, f"{bad}: {resp.status_code} {resp.text}"

        badScope = client.get(
            "/api/v1/memory/consolidation-policy",
            params={"agent_id": "agentA", "chat_scope": "bad"},
            headers=bearerHeaders("alice"),
        )
        assert badScope.status_code == 422, badScope.text

        delete = client.delete(
            "/api/v1/memory/consolidation-policy",
            params={"agent_id": "agentA", "chat_scope": "direct"},
            headers=bearerHeaders("alice"),
        )
        assert delete.status_code == 200, delete.text
        afterDelete = (delete.json().get("data") or {}).get("policy") or {}
        assert afterDelete["overridden"] is False
        assert afterDelete["maxSchemasPerCycle"] == si.INDUCTION_MAX_SCHEMAS_PER_CYCLE

    actions = [entry["kwargs"].get("action") for entry in _AUDIT_CALLS]
    assert "consolidation_policy_set" in actions
    assert "consolidation_policy_clear" in actions
    setCall = next(
        entry for entry in _AUDIT_CALLS
        if entry["kwargs"].get("action") == "consolidation_policy_set"
    )
    details = setCall["kwargs"].get("details") or {}
    assert details.get("scope") == list(scopeA)
    assert details.get("scope_key") == key
    assert details.get("policy", {}).get("maxSchemasPerCycle") == 2
