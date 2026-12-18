# -*- coding: utf-8 -*-
"""F-50：ontology_simulate 默认参数可用 + ontology_act 未落账 simulation_id 参数移除。

根因：
- `ontology_simulate` 签名 `hypotheses_json: str = "[]"`，但解析后要求 dict，
  默认调用/空串调用必返回 `{"rejected": True}`；
- `ontology_act` 的 `simulation_id` 只被塞回回执、不写任何台账（先演后决互链
  未持久化）；设计中的互链落点是 `ontology_decision_record` 的 metadata
  （simulation_id/action_id），act 侧参数形同假承诺，按审计允许的「明确从 API
  移除并文档化」收口。
"""
from __future__ import annotations

import inspect
from types import SimpleNamespace

import pytest


def _ctx():
    request = SimpleNamespace(state=SimpleNamespace(neurova_user={
        "user_id": "u1", "username": "alice", "role": "admin", "tenant_id": "default",
    }))
    return SimpleNamespace(request_context=SimpleNamespace(request=request))


@pytest.mark.asyncio
async def testOntologySimulateCallableWithDefaults(monkeypatch):
    import neurova.knowledge.ontology.simulation as simulation
    import neurova.mcp_ontology_server as srv

    captured = {}

    def fakeRun(store, scope, hypotheses, **kwargs):
        captured.update(scope=scope, hypotheses=hypotheses, kwargs=kwargs)
        return {"simulation_id": "sim_default"}

    monkeypatch.setattr(srv, "_store", lambda: object())
    monkeypatch.setattr(simulation, "runSimulation", fakeRun)

    result = await srv.ontology_simulate(_ctx())
    assert result == {"simulation_id": "sim_default"}, f"默认调用被拒: {result}"
    assert captured["hypotheses"] == {}, "默认 hypotheses 应为空对象"
    assert captured["scope"] == {}
    assert captured["kwargs"]["trustedIdentity"] == {
        "agentId": "default", "tenantId": "default",
    }


@pytest.mark.asyncio
async def testOntologySimulateEmptyHypothesesStringParsesAsObject(monkeypatch):
    import neurova.knowledge.ontology.simulation as simulation
    import neurova.mcp_ontology_server as srv

    captured = {}

    def fakeRun(store, scope, hypotheses, **kwargs):
        captured["hypotheses"] = hypotheses
        return {"simulation_id": "sim_empty"}

    monkeypatch.setattr(srv, "_store", lambda: object())
    monkeypatch.setattr(simulation, "runSimulation", fakeRun)

    result = await srv.ontology_simulate(_ctx(), hypotheses_json="")
    assert result == {"simulation_id": "sim_empty"}, result
    assert captured["hypotheses"] == {}


def testOntologyActNoLongerAcceptsUnpersistedSimulationId():
    """先演后决互链走 ontology_decision_record.metadata；act 不再留只回显参数。"""
    import neurova.mcp_ontology_server as srv

    assert "simulation_id" not in inspect.signature(srv.ontology_act).parameters, (
        "ontology_act 仍接受 simulation_id 但只回显不落账——假承诺未移除"
    )
    # 设计落点（decision metadata）仍在
    assert "simulation_id" in inspect.signature(srv.ontology_decision_record).parameters
