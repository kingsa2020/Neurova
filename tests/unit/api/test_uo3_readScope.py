# -*- coding: utf-8 -*-
"""UO-3：REST 事实读面来源权限继承（部门分类白名单 + Agent 属主门）。"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api import auth as knowledge_auth
from neurova.knowledge.foundation.admission import (
    AdmissionRequest,
    productionAdmissionGate,
)
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore

TENANT = "tenantA"
PREFIX = "/v1/knowledge"
USER_U1 = {"user_id": "u1", "username": "alice", "role": "user", "tenant_id": TENANT}
USER_ADMIN = {"user_id": "admin", "username": "root", "role": "admin", "tenant_id": TENANT}


@pytest.fixture
def store(tmp_path, monkeypatch):
    s = KnowledgeFactStore(str(tmp_path / "knowledge_facts.db"))
    monkeypatch.setattr(
        "neurova.knowledge.foundation.get_knowledge_fact_store", lambda: s)
    yield s
    s.close()


@pytest.fixture
def client(store):
    from neurova.api.endpoints import knowledge_access_facade, knowledge_core

    app = FastAPI()
    app.include_router(knowledge_access_facade.router, prefix=PREFIX)
    app.include_router(knowledge_core.router, prefix=PREFIX)
    app.state_identity = dict(USER_U1)
    app.dependency_overrides[knowledge_auth.get_current_user_or_service] = \
        lambda: dict(app.state_identity)
    return TestClient(app)


@pytest.fixture
def scopedAcl(monkeypatch):
    from neurova.api import agent_access

    monkeypatch.setattr(
        agent_access, "agentOwnerById",
        lambda agentId: {"agent-a": "u1", "agent-b": "u2"}.get(agentId))
    monkeypatch.setattr(
        "neurova.auth.user_group_model.resolveUserDepartment",
        lambda username: {"restricted": True, "allowed_categories": ["finance"]})


def _admitFact(store, agentId, subject, category):
    content = "%s is_a Order" % subject
    return productionAdmissionGate(store).admit(AdmissionRequest(
        agentId=agentId, tenantId=TENANT, subjectLabel=subject,
        predicateTermId="is_a", objectTerm="Order", content=content,
        category=category,
        validFrom="2026-01-01", validUntil="2026-12-31",
        assertions=[{"actorType": "pipeline", "actorId": "unit",
                     "mediumRef": "unit:%s" % subject, "statementText": content}],
    )).factId


def _subjectKeys(client, path, agent_id):
    resp = client.post(
        path, params={"agent_id": agent_id},
        json={"query": "订单", "asOf": "2026-06-01", "knownAt": "2026-12-31"},
    )
    if resp.status_code != 200:
        return resp
    return {str((item.get("metadata") or {}).get("subject_key") or "")
            for item in resp.json()}


class TestFactReadScope:
    def testSearchFiltersByDepartmentCategoryAndAgentOwner(self, client, store, scopedAcl):
        _admitFact(store, "agent-a", "财务订单", "finance")
        _admitFact(store, "agent-a", "人事订单", "hr")
        _admitFact(store, "agent-b", "他人订单", "finance")
        finance_key = store.resolveSubjectKey("agent-a", "财务订单", tenantId=TENANT)
        other_key = store.resolveSubjectKey("agent-b", "他人订单", tenantId=TENANT)

        client.app.state_identity = dict(USER_U1)
        keys = _subjectKeys(client, PREFIX + "/search", "agent-a")
        assert keys == {finance_key}, keys

        denied = _subjectKeys(client, PREFIX + "/search", "agent-b")
        assert denied.status_code == 403, denied.text

        client.app.state_identity = dict(USER_ADMIN)
        admin_keys = _subjectKeys(client, PREFIX + "/search", "agent-b")
        assert admin_keys == {other_key}, admin_keys

    def testFacadeQueryMatchesDirectSearchScope(self, client, store, scopedAcl):
        _admitFact(store, "agent-a", "财务订单", "finance")
        _admitFact(store, "agent-a", "人事订单", "hr")
        finance_key = store.resolveSubjectKey("agent-a", "财务订单", tenantId=TENANT)

        client.app.state_identity = dict(USER_U1)
        direct = _subjectKeys(client, PREFIX + "/search", "agent-a")
        via_facade = _subjectKeys(client, PREFIX + "/access/query", "agent-a")
        assert direct == {finance_key}
        assert via_facade == direct
