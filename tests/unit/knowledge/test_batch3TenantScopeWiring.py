# -*- coding: utf-8 -*-
"""Batch 3 知识域租户数据层收口（specs/2026-12-31 §7 Batch 3）。

红灯判据（现状）：
- `KnowledgeFactRepository` 不存在，知识事实读取仍可缺租户/传他租户；
- `ScopedKnowledgeRepository` 不存在，条目仓储无构造期 TenantScope 绑定；
- FTS 搜索仍用 legacy `tenant_sql_where` 拼接，不经过共享审计连接；
- `agent_runs.tenant_id` 空值无回填迁移，表仍标 PENDING 而非 SCOPED。
"""

from __future__ import annotations

import ast
import inspect
import json
import sqlite3
from pathlib import Path

import pytest

from neurova.core.ast_scan import parseSource
from neurova.core.tenant_scope import TenantScope, TenantScopeError
from neurova.core.tenant_registry import TableTenancy, getTableSpec

REPO = Path(__file__).resolve().parents[3]


def _classDef(rel: str, className: str) -> ast.ClassDef:
    tree = parseSource((REPO / rel).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == className:
            return node
    raise AssertionError("找不到类 %s @ %s" % (className, rel))


def test_knowledgeFactRepositoryConstructorRequiresKeywordOnlyScope():
    from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactRepository

    cls = _classDef("neurova/knowledge/foundation/knowledge_facts.py", "KnowledgeFactRepository")
    init = next(item for item in cls.body if isinstance(item, ast.FunctionDef) and item.name == "__init__")
    kwonly = {arg.arg: arg for arg in init.args.kwonlyargs}
    assert "scope" in kwonly, "KnowledgeFactRepository.__init__ 必须含 keyword-only scope"
    assert ast.unparse(kwonly["scope"].annotation) == "TenantScope"
    idx = [a.arg for a in init.args.kwonlyargs].index("scope")
    assert init.args.kw_defaults[idx] is None, "scope 不允许有默认值"

    from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore

    store = KnowledgeFactStore(":memory:")
    try:
        with pytest.raises(TypeError):
            KnowledgeFactRepository(store)  # type: ignore[call-arg]
        with pytest.raises(TypeError):
            KnowledgeFactRepository(store, scope="t1")  # type: ignore[arg-type]
        repo = KnowledgeFactRepository(store, scope=TenantScope("t1"))
        assert repo.scope.tenantId == "t1"
    finally:
        store.close()


def test_knowledgeFactRepositoryScopesReadsAndRejectsTenantOverride():
    from neurova.knowledge.foundation.knowledge_facts import (
        KnowledgeFactRepository,
        KnowledgeFactStore,
    )
    from neurova.core.tenant_repository import TenantScopeMismatch

    store = KnowledgeFactStore(":memory:")
    try:
        repo = KnowledgeFactRepository(store, scope=TenantScope("t1"))
        sk1 = repo.upsertSubject("a1", "Alpha")
        sk2 = store.upsertSubject("a1", "Beta", tenantId="t2")
        f1 = repo.upsertFact(
            "a1", sk1, "pred.budget", "100万元", "预算 100 万元", contentKey="ck:100"
        )
        f2 = store.upsertFact(
            "a1", sk2, "pred.budget", "200万元", "预算 200 万元",
            contentKey="ck:200", tenantId="t2",
        )
        assert [r["fact_id"] for r in repo.searchableFacts("a1")] == [f1]
        assert repo.searchableFacts("a1")[0]["tenant_id"] == "t1"
        with pytest.raises(TenantScopeMismatch):
            repo.searchableFacts("a1", tenantId="t2")
        with pytest.raises(TenantScopeMismatch):
            repo.upsertSubject("a1", "Gamma", tenantId="t2")

        assert repo.fact(f1) is not None
        assert repo.fact(f2) is None, "跨租户 fact_id 不得经 scoped repo 读出"
        assert [r["fact_id"] for r in repo.factsByIds([f1, f2])] == [f1]

        with pytest.raises(TenantScopeError):
            repo.queryReadOnly("SELECT fact_id FROM knowledge_facts", {})
        rows = repo.queryReadOnly(
            "SELECT fact_id FROM knowledge_facts WHERE tenant_id = :__tenantScope", {}
        )
        assert [r["fact_id"] for r in rows] == [f1]
        with pytest.raises(TenantScopeError):
            repo.queryReadOnly(
                "SELECT fact_id FROM knowledge_facts WHERE tenant_id = :__tenantScope",
                {"__tenantScope": "t2"},
            )
    finally:
        store.close()


def test_scopedKnowledgeRepositoryRequiresScopeAndBindsTenant(tmp_path):
    from neurova.knowledge.repository import (
        KnowledgeRepository,
        ScopedKnowledgeRepository,
    )
    from neurova.core.tenant_repository import TenantScopeMismatch

    repo = KnowledgeRepository(tmp_path)
    t1 = repo.create_knowledge(
        "a1", title="T1 条目", content="alpha", owner_user_id="1", tenant_id="t1",
        visibility="public",
    )
    repo.create_knowledge(
        "a1", title="T2 条目", content="beta", owner_user_id="2", tenant_id="t2",
        visibility="public",
    )
    with pytest.raises(TypeError):
        ScopedKnowledgeRepository(repo)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        ScopedKnowledgeRepository(repo, scope="t1")  # type: ignore[arg-type]

    scoped = ScopedKnowledgeRepository(repo, scope=TenantScope("t1"))
    assert [i["knowledge_id"] for i in scoped.visible_items()] == [t1["knowledge_id"]]
    with pytest.raises(TenantScopeMismatch):
        scoped.visible_items({"user_id": "2", "tenant_id": "t2"})
    with pytest.raises(TenantScopeMismatch):
        scoped.create_knowledge("a1", "跨租户", "x", tenant_id="t2")
    created = scoped.create_knowledge(
        "a1", "T1 新条目", "gamma", owner_user_id="1", visibility="public"
    )
    assert created["tenant_id"] == "t1"
    assert [i["knowledge_id"] for i in scoped.visible_items()] == [
        t1["knowledge_id"], created["knowledge_id"]
    ]


def test_ftsSearchUsesSharedTenantReadClauseAndAuditedConnection(tmp_path):
    from neurova.knowledge.fts_index import KnowledgeFtsIndex
    from neurova.knowledge.share_segment import tenantSegment

    source = inspect.getsource(KnowledgeFtsIndex.search)
    assert "tenantSqlReadClause" in source, "FTS 搜索必须复用共享租户只读子句"
    assert "TenantConnection" in source, "FTS 搜索必须走 TenantConnection 审计/绑定"
    assert "tenant_sql_where" not in source, "不得继续使用 legacy tenant_sql_where"

    index = KnowledgeFtsIndex(str(tmp_path / "fts.db"))
    try:
        index.reconcile({"a1": [
            {"knowledge_id": "k1", "title": "alpha t1", "content": "alpha body",
             "tenant_id": "t1", "visibility": "public", "owner_user_id": "1",
             "lifecycle_status": "active", "updated_at": 1},
            {"knowledge_id": "k2", "title": "alpha t2", "content": "alpha body",
             "tenant_id": "t2", "visibility": "public", "owner_user_id": "2",
             "lifecycle_status": "active", "updated_at": 1},
            {"knowledge_id": "k3", "title": "alpha shared", "content": "alpha shared",
             "tenant_id": "t2", "visibility": "private", "owner_user_id": "2",
             "shared_with": [tenantSegment("t1")],
             "lifecycle_status": "active", "updated_at": 1},
        ]})
        user = {"user_id": "1", "role": "user", "tenant_id": "t1"}
        ids = {row["knowledge_id"] for row in index.search("alpha", user, limit=10)}
        assert ids == {"k1", "k3"}, "本租户 + tenant 段分享可见，他租户普通条目不可见"
        ids_public = {row["knowledge_id"] for row in index.search("alpha", user, scope="public", limit=10)}
        assert ids_public == {"k1"}, "分享条目 private 不进 public scope"
    finally:
        index.close()


def test_knowledgeReadEndpointsUseScopedRepository():
    from neurova.api.endpoints import knowledge_core

    for fn in (
        knowledge_core.get_knowledge,
        knowledge_core.search_knowledge,
        knowledge_core.get_knowledge_page,
        knowledge_core.get_retrieval_metrics_snapshot,
        knowledge_core.list_knowledge_geo,
        knowledge_core.post_conflict_metrics,
        knowledge_core.get_conflict_metrics,
        knowledge_core.get_knowledge_item,
        knowledge_core.update_knowledge,
        knowledge_core.delete_knowledge,
        knowledge_core.create_knowledge,
    ):
        source = inspect.getsource(fn)
        assert "_scopedRepository(" in source, "%s 未走 ScopedKnowledgeRepository" % fn.__name__


def test_factGovernanceEndpointsUseScopedFactRepository():
    from neurova.api.endpoints import knowledge_core

    helperSource = inspect.getsource(knowledge_core._scopedFactRepository)
    assert "KnowledgeFactRepository" in inspect.getsource(knowledge_core._scopedFactRepo)
    assert "_scopedFactRepo(" in helperSource
    subjectEndpoints = {
        knowledge_core.list_subject_source_ids,
        knowledge_core.add_subject_source_ids,
        knowledge_core.remove_subject_source_id,
    }
    for fn in (
        knowledge_core.record_fact_adoption,
        knowledge_core.get_fact_history,
        knowledge_core.rollback_fact,
        knowledge_core.list_fact_baselines,
        knowledge_core.create_fact_baseline,
        knowledge_core.run_foundation_expiry,
        knowledge_core.list_identity_reviews,
        knowledge_core.scan_identity_reviews,
        knowledge_core.resolve_identity_review,
        *subjectEndpoints,
    ):
        source = inspect.getsource(fn)
        if fn in subjectEndpoints:
            assert "_subjectForTenant(" in source, "%s 未经主体 scoped 门" % fn.__name__
        else:
            assert "_scopedFactRepo(" in source or "_scopedFactRepository(" in source, (
                "%s 未走 KnowledgeFactRepository" % fn.__name__
            )
    assert "_scopedFactRepo(" in inspect.getsource(knowledge_core._subjectForTenant)


def test_knowledgeCoreRawRepositoryCallsFrozenToGlobalOps():
    """knowledge_core 裸 `get_repository()` 只允许无租户参数的整库/运维读数，
    所有租户读写端点必须走 `_scopedRepository`；新增裸调用即红。
    """
    source = (REPO / "neurova/api/endpoints/knowledge_core.py").read_text(encoding="utf-8")
    tree = parseSource(source)
    calls = set()
    stack = []

    def visit(node: ast.AST) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            stack.append(node.name)
            for child in ast.iter_child_nodes(node):
                visit(child)
            stack.pop()
            return
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "get_repository":
            calls.add(stack[-1] if stack else "<module>")
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(tree)
    assert calls <= {
        "_scopedRepository",
        "get_redundancy_audit",
        "get_knowledge_index_health",
        "get_entry_feedback_audit",
    }, "knowledge_core 新增裸 get_repository() 调用：%r" % sorted(
        calls - {
            "_scopedRepository",
            "get_redundancy_audit",
            "get_knowledge_index_health",
            "get_entry_feedback_audit",
        }
    )


def test_agentRunsEmptyTenantBackfilledAndRegistryScoped(tmp_path):
    from neurova.core import agent_run_store as ars

    spec = getTableSpec("agent_runs")
    assert spec is not None
    assert spec.tenancy is TableTenancy.SCOPED
    assert spec.legacyEmptyTenant is True

    db = tmp_path / "runs.db"
    store = ars.AgentRunStore(db_path=db)
    try:
        run_id = store.intake("sess-empty", user_id="u1", agent_id="a1", message="m")
        row = store._conn.execute(
            "SELECT tenant_id FROM agent_runs WHERE run_id=?", (run_id,)
        ).fetchone()
        assert row["tenant_id"] == ""
        store._conn.execute("PRAGMA user_version=6")
        store._conn.commit()
    finally:
        store.close()

    reopened = ars.AgentRunStore(db_path=db)
    try:
        row = reopened._conn.execute(
            "SELECT tenant_id FROM agent_runs WHERE run_id=?", (run_id,)
        ).fetchone()
        assert row["tenant_id"] == "default", "v7 迁移必须把 legacy 空租户回填为 default"
        audit = reopened.list_runs_for_audit(tenant_id="default")
        assert any(r["run_id"] == run_id for r in audit), "回填后 default 审计面能读到该行"
    finally:
        reopened.close()
