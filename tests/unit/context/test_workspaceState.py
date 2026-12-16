# -*- coding: utf-8 -*-
"""P2-A WorkspaceState v1：池条目只读投影、稳定段、同键冲突。"""
from __future__ import annotations

from neurova.context.pool_models import ContextInput, ContextSource
from neurova.context.workspace_state import (
    buildWorkspaceView,
    detectWorkspaceConflicts,
    stableWorkspaceLines,
)
from neurova.context_pool import ContextPool


def _pool():
    pool = ContextPool(
        user_id="u1", agent_id="a1", session_id="s1",
        ttl_seconds=0, max_tokens=10000,
    )
    pool.add_context(ContextInput(
        source=ContextSource.MEMORY,
        content="订单已发货",
        metadata={
            "workspace_key": "order:1",
            "confidence": 0.9,
            "evidence_state": "evidenced",
            "valid_at": "2026-12-14T00:00:00+00:00",
        },
    ))
    pool.add_context(ContextInput(
        source=ContextSource.CONVERSATION,
        content="用户可能想改地址",
        metadata={
            "workspace_key": "intent:address",
            "confidence": 0.3,
            "evidence_state": "unevidenced",
        },
    ))
    pool.add_context(ContextInput(
        source=ContextSource.MEMORY,
        content="订单已退回",
        metadata={
            "workspace_key": "order:1",
            "confidence": 0.8,
            "evidence_state": "evidenced",
            "valid_at": "2026-12-14T01:00:00+00:00",
        },
    ))
    return pool


def testWorkspaceViewProjectsStableAndProvisional():
    pool = _pool()

    view = buildWorkspaceView(pool, sessionId="s1")

    assert view["readonly"] is True
    assert view["source"] == "context_pool"
    stableKeys = [row["key"] for row in view["stable"]]
    provisionalKeys = [row["key"] for row in view["provisional"]]
    assert "order:1" in stableKeys
    assert "intent:address" in provisionalKeys
    orderRow = next(row for row in view["stable"] if row["content"] == "订单已发货")
    assert orderRow["confidence"] == 0.9
    assert orderRow["evidenceState"] == "evidenced"
    assert orderRow["validAt"] == "2026-12-14T00:00:00+00:00"
    assert orderRow["stability"] == "stable"


def testWorkspaceViewIsReadOnly():
    pool = _pool()
    before = len(pool._collector._contexts)

    buildWorkspaceView(pool, sessionId="s1")

    assert len(pool._collector._contexts) == before


def testSameKeyDifferentContentIsConflict():
    pool = _pool()

    view = buildWorkspaceView(pool, sessionId="s1")

    assert len(view["conflicts"]) == 1
    conflict = view["conflicts"][0]
    assert conflict["key"] == "order:1"
    assert {row["content"] for row in conflict["contents"]} == {"订单已发货", "订单已退回"}


def testEntriesWithoutExplicitKeyDoNotConflict():
    entries = [
        type("Entry", (), {"key": "a", "content": "x", "source": "memory", "hash": "a"})(),
        type("Entry", (), {"key": "b", "content": "x", "source": "memory", "hash": "b"})(),
    ]

    assert detectWorkspaceConflicts(entries) == []


def testStableWorkspaceLinesInjectOnlyNonDuplicateEntries():
    view = buildWorkspaceView(_pool(), sessionId="s1")

    lines = stableWorkspaceLines(view)
    assert any(line.startswith("[工作区]") for line in lines)
    assert any("订单已发货" in line for line in lines)

    firstHash = view["stable"][0]["hash"]
    filtered = stableWorkspaceLines(view, excludeHashes=[firstHash])
    assert len(filtered) == len(lines) - 1
    assert all("订单已发货" not in line for line in filtered
               if view["stable"][0]["content"] == "订单已发货")


def testWorkspaceConflictsAreRecordedOnceWithoutRawContent(tmp_path):
    from neurova.context.workspace_conflicts import (
        loadWorkspaceConflicts,
        recordWorkspaceConflicts,
    )

    path = tmp_path / "workspace_conflicts.jsonl"
    view = buildWorkspaceView(_pool(), sessionId="s1")

    first = recordWorkspaceConflicts(
        view["conflicts"], sessionId="s1", path=path
    )
    second = recordWorkspaceConflicts(
        view["conflicts"], sessionId="s1", path=path
    )

    assert len(first) == 1
    assert second == []
    rows = loadWorkspaceConflicts(path=path, sessionId="s1")
    assert len(rows) == 1
    assert rows[0]["key"] == "order:1"
    assert rows[0]["contentHashes"]
    assert "content" not in rows[0]
    assert "contents" not in rows[0]


def testWorkspaceConflictsAreScopedPerSession(tmp_path):
    from neurova.context.workspace_conflicts import (
        loadWorkspaceConflicts,
        recordWorkspaceConflicts,
    )

    path = tmp_path / "workspace_conflicts.jsonl"
    view = buildWorkspaceView(_pool(), sessionId="s1")

    recordWorkspaceConflicts(view["conflicts"], sessionId="s1", path=path)
    recordWorkspaceConflicts(view["conflicts"], sessionId="s2", path=path)

    assert len(loadWorkspaceConflicts(path=path, sessionId="s1")) == 1
    assert len(loadWorkspaceConflicts(path=path, sessionId="s2")) == 1
    assert len(loadWorkspaceConflicts(path=path)) == 2


def testWorkspaceConflictLedgerEndpointReadsRecordedRows(tmp_path, monkeypatch):
    import asyncio

    from neurova.api.endpoints import context as contextApi
    from neurova.context import workspace_conflicts

    path = tmp_path / "workspace_conflicts.jsonl"
    monkeypatch.setattr(workspace_conflicts, "_defaultPath", lambda: str(path))
    view = buildWorkspaceView(_pool(), sessionId="s1")
    workspace_conflicts.recordWorkspaceConflicts(
        view["conflicts"], sessionId="s1", path=path
    )

    result = asyncio.run(contextApi.get_workspace_conflicts(
        session_id="s1", limit=10,
        current_user={"role": "admin", "user_id": "u1"},
    ))

    assert result["data"]["count"] == 1
    assert result["data"]["items"][0]["key"] == "order:1"
