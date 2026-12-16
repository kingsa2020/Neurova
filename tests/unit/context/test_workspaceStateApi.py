# -*- coding: utf-8 -*-
"""P2-A workspace 读面：按身份取已登记池，返回只读稳定投影。"""
from __future__ import annotations

import asyncio

from neurova.api.endpoints import context as context_endpoint
from neurova.api.endpoints.context import get_workspace_state
from tests.unit.context.test_workspaceState import _pool


def testWorkspaceEndpointReturnsView(monkeypatch):
    pool = _pool()
    monkeypatch.setattr(context_endpoint, "_get_context_builder", lambda **_kw: pool)

    result = asyncio.run(get_workspace_state(
        agent_id="a1", session_id="s1", limit=50,
        current_user={"user_id": "u1", "role": "admin"},
    ))

    assert result["code"] == 0
    data = result["data"]
    assert data["readonly"] is True
    assert any(row["key"] == "order:1" for row in data["stable"])
    assert len(data["conflicts"]) == 1


def testWorkspaceEndpointWithoutPoolReturnsEmpty(monkeypatch):
    monkeypatch.setattr(context_endpoint, "_get_context_builder", lambda **_kw: None)

    result = asyncio.run(get_workspace_state(
        agent_id="a1", session_id="", limit=50,
        current_user={"user_id": "u1", "role": "admin"},
    ))

    assert result["code"] == 0
    assert result["data"]["entries"] == []
    assert result["data"]["readonly"] is True
