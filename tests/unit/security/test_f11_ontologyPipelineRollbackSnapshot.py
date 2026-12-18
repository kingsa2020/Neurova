# -*- coding: utf-8 -*-
"""知识 F-11：checkGate 不提交调用方事务；rollback 失败可回执且整体事务化。"""
from __future__ import annotations

import pytest

from neurova.knowledge.foundation.admission import (
    AdmissionRequest,
    productionAdmissionGate,
)
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.pipeline import OntologyPipeline, checkGate
from neurova.knowledge.ontology.rule_engine import ForwardChainingEngine
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry


def _pipeline(tmp_path):
    store = KnowledgeFactStore(str(tmp_path / "kb.db"))
    registry = OntologyTermRegistry(store)
    engine = ForwardChainingEngine(store, gateFactory=lambda st: productionAdmissionGate(st))
    return store, OntologyPipeline(store, registry=registry, engine=engine), registry, engine


def testCheckGateDoesNotCommitCallerTransaction(tmp_path):
    store = KnowledgeFactStore(str(tmp_path / "kb.db"))
    try:
        registry = OntologyTermRegistry(store)
        registry.register("located_in", "relation", label="位于")
        store._conn.execute("BEGIN IMMEDIATE")
        assert store._conn.in_transaction
        out = checkGate(store, "default", "default", factCandidates=[
            {"subjectLabel": "客户:甲", "predicateTermId": "located_in",
             "objectTerm": "shanghai"}])
        assert out["gate"] == "pass"
        assert store._conn.in_transaction, "checkGate 提交了调用方尚未提交的事务"
        store._conn.rollback()
    finally:
        store.close()


def testRollbackRecordsDropTermFailure(tmp_path, monkeypatch):
    store, pipeline, registry, _engine = _pipeline(tmp_path)
    try:
        registry.register("keep_me", "concept")
        baseline = pipeline.run(agentId="default", tenantId="default",
                                termUpserts=[], ruleRegistrations=[],
                                factCandidates=[], reason="base")["baselineId"]
        registry.register("stuck_term", "concept")
        original = registry.dropTerm

        def blockedDrop(termId, *args, **kwargs):
            if termId == "stuck_term":
                raise ValueError("被引用阻止删除")
            return original(termId, *args, **kwargs)

        monkeypatch.setattr(registry, "dropTerm", blockedDrop)
        out = pipeline.rollback(toBaselineId=baseline, tenantId="default", actor="test")
        failures = out.get("failures") or []
        assert any(f.get("kind") == "term" and f.get("id") == "stuck_term" for f in failures), (
            f"dropTerm 失败被静默吞掉：{out}"
        )
    finally:
        store.close()


def testRollbackIsTransactionalOnUnexpectedFailure(tmp_path, monkeypatch):
    store, pipeline, registry, engine = _pipeline(tmp_path)
    try:
        registry.register("keep_me", "concept")
        baseline = pipeline.run(agentId="default", tenantId="default",
                                termUpserts=[], ruleRegistrations=[],
                                factCandidates=[], reason="base")["baselineId"]
        registry.dropTerm("keep_me")
        registry.register("extra_term", "concept")

        def boom(*args, **kwargs):
            raise RuntimeError("fireAll boom")

        monkeypatch.setattr(engine, "fireAll", boom)
        with pytest.raises(RuntimeError, match="fireAll boom"):
            pipeline.rollback(toBaselineId=baseline, tenantId="default", actor="test")
        assert registry.term("keep_me") is None, "回滚中途失败不得留下半恢复状态"
        assert registry.term("extra_term") is not None, "回滚中途失败不得留下半删除状态"
    finally:
        store.close()
