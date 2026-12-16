# -*- coding: utf-8 -*-
"""AJ-5（主文档 §5.5，P2）：规则外推缺口挖掘（只读报告，选项 A）。

判据（先红后绿）：
- 从声明的关系公理（transitive/inverse/symmetric）对 active facts 做独立外推，
  挖出「应可推导但缺事实」的缺口；已有事实/已满足不误报；
- 缺口带 rule/confidence/evidence，按置信降序稳定排序，limit 截断；
- 严格只读（事实/术语/规则/审计账/候选队列行数不变）；
- 租户与 agent 隔离；
- 端点 GET /ontology/gap-mining 仅管理员、只读回执。
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api import auth as knowledge_auth
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

ADMIN = {"user_id": "9", "username": "admin", "role": "admin", "tenant_id": "default"}
PREFIX = "/v1/knowledge"


@pytest.fixture
def store(tmp_path, monkeypatch):
    s = KnowledgeFactStore(str(tmp_path / "kb.db"))
    monkeypatch.setattr(
        "neurova.knowledge.foundation.get_knowledge_fact_store", lambda: s
    )
    yield s
    s.close()


def _seedGaps(store, tenant: str = "default", agent: str = "default"):
    registry = OntologyTermRegistry(store)
    registry.register("knows", "relation", label="认识", transitive=True,
                      tenantId=tenant)
    registry.register("child_of", "relation", label="子女关系", tenantId=tenant)
    registry.register("parent_of", "relation", label="父母关系",
                      inverseOf="child_of", tenantId=tenant)
    registry.register("related_to", "relation", label="相关", symmetric=True,
                      tenantId=tenant)
    registry.register("linked", "relation", label="链接", transitive=True,
                      tenantId=tenant)
    keys = {}
    for label in ("甲", "乙", "丙", "丁", "戊"):
        keys[label] = store.upsertSubject(agent, label, tenantId=tenant)
    def fact(s, p, o):
        store.upsertFact(agent, keys[s], p, o, "%s %s %s" % (s, p, o),
                         tenantId=tenant)
    fact("甲", "knows", "乙")
    fact("乙", "knows", "丙")            # 缺 甲 knows 丙（传递缺口）
    fact("丙", "linked", "丁")
    fact("丁", "linked", "戊")
    fact("丙", "linked", "戊")            # 已补全，不得误报
    fact("甲", "parent_of", "乙")        # 缺 乙 child_of 甲（逆关系缺口）
    fact("丁", "parent_of", "戊")
    fact("戊", "child_of", "丁")         # 已满足，不得误报
    fact("甲", "related_to", "乙")       # 缺 乙 related_to 甲（对称缺口）
    return keys


def _counts(store):
    tables = ("knowledge_facts", "ontology_terms", "ontology_rules",
              "ontology_change_log", "ontology_relation_candidates",
              "knowledge_subjects")
    return {t: int(store.queryReadOnly("SELECT COUNT(*) AS n FROM %s" % t)[0]["n"])
            for t in tables}


class TestGapMining:
    def testFindsDeclaredAxiomGapsWithoutFalsePositives(self, store):
        from neurova.knowledge.ontology.gap_mining import mineOntologyGaps

        _seedGaps(store)
        out = mineOntologyGaps(store, tenantId="default", agentId="default")
        assert out["readOnly"] is True
        assert out["tenantId"] == "default" and out["agentId"] == "default"
        gaps = out["gaps"]
        assert out["summary"]["gapCount"] == len(gaps) > 0
        byKey = {(g["gapType"], g["predicate"], g["subjectLabel"], g["objectLabel"])
                 for g in gaps}
        assert ("transitive_missing", "knows", "甲", "丙") in byKey, gaps
        assert ("inverse_missing", "child_of", "乙", "甲") in byKey, gaps
        assert ("symmetric_missing", "related_to", "乙", "甲") in byKey, gaps
        # 已补全/已满足的不误报
        assert not any(g["predicate"] == "linked" and g["gapType"] == "transitive_missing"
                       for g in gaps), gaps
        assert ("inverse_missing", "child_of", "戊", "丁") not in byKey
        assert ("inverse_missing", "parent_of", "丁", "戊") not in byKey
        assert ("symmetric_missing", "related_to", "乙", "甲") in byKey
        for gap in gaps:
            assert 0.0 < float(gap["confidence"]) <= 1.0
            assert gap.get("rule") in ("transitive", "inverse", "symmetric")
            assert "evidence" in gap
        # 按置信降序且稳定排序
        scores = [float(g["confidence"]) for g in gaps]
        assert scores == sorted(scores, reverse=True)
        # 重复调用同结果（确定性）
        again = mineOntologyGaps(store, tenantId="default", agentId="default")
        assert again["gaps"] == gaps

    def testStrictlyReadOnly(self, store):
        from neurova.knowledge.ontology.gap_mining import mineOntologyGaps

        _seedGaps(store)
        before = _counts(store)
        mineOntologyGaps(store, tenantId="default", agentId="default")
        assert _counts(store) == before, "缺口挖掘必须零写入"

    def testTenantAndAgentIsolation(self, store):
        from neurova.knowledge.ontology.gap_mining import mineOntologyGaps

        _seedGaps(store, tenant="tenant_b", agent="agent_b")
        outDefault = mineOntologyGaps(store, tenantId="default", agentId="default")
        assert outDefault["summary"]["gapCount"] == 0, "默认租户/agent 不得看到 tenant_b 缺口"
        outOther = mineOntologyGaps(store, tenantId="tenant_b", agentId="agent_b")
        keys = {(g["gapType"], g["predicate"], g["subjectLabel"], g["objectLabel"])
                for g in outOther["gaps"]}
        assert ("transitive_missing", "knows", "甲", "丙") in keys
        # 同租户但不同 agent 也不得串读
        outWrongAgent = mineOntologyGaps(store, tenantId="tenant_b", agentId="default")
        assert outWrongAgent["summary"]["gapCount"] == 0

    def testLimitTruncatesDeterministically(self, store):
        from neurova.knowledge.ontology.gap_mining import mineOntologyGaps

        _seedGaps(store)
        full = mineOntologyGaps(store, tenantId="default", agentId="default", limit=500)
        limited = mineOntologyGaps(store, tenantId="default", agentId="default", limit=1)
        assert len(limited["gaps"]) == 1
        assert limited["summary"]["gapCount"] == len(full["gaps"])
        assert limited["gaps"][0] == full["gaps"][0]
        with pytest.raises(ValueError, match="limit"):
            mineOntologyGaps(store, tenantId="default", agentId="default", limit=0)


class TestGapMiningEndpoint:
    @pytest.fixture
    def client(self, store):
        from neurova.api.endpoints import knowledge_ontology

        app = FastAPI()
        app.include_router(knowledge_ontology.router, prefix=PREFIX)
        app.dependency_overrides[knowledge_auth.get_current_user_or_service] = (
            lambda: dict(ADMIN)
        )
        return TestClient(app)

    def testEndpointReadOnlyReceipt(self, client, store):
        _seedGaps(store)
        before = _counts(store)
        resp = client.get(PREFIX + "/ontology/gap-mining", params={"limit": 10})
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["readOnly"] is True
        assert any(g["gapType"] == "transitive_missing" for g in data["gaps"])
        assert _counts(store) == before, "端点只读零写入"

    def testEndpointAdminOnly(self, client, store):
        _seedGaps(store)
        from neurova.api.endpoints import knowledge_ontology

        app = FastAPI()
        app.include_router(knowledge_ontology.router, prefix=PREFIX)
        app.dependency_overrides[knowledge_auth.get_current_user_or_service] = (
            lambda: {"user_id": "1", "username": "alice", "role": "user",
                     "tenant_id": "default"}
        )
        resp = TestClient(app).get(PREFIX + "/ontology/gap-mining")
        assert resp.status_code == 403, resp.text
