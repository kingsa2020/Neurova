"""世代链管理通道（GET /api/v1/memory/management/{id}/lineage）

根因（2026-12-01 实测）：记忆管理页列表对 admin 是 agent 全量口径
（crud 列表端点 agent_wide=True），但详情与世代链端点只有请求作用域读法——
admin 从列表点开一条**不属于自己用户域**的记忆，lineage 与详情同样 404
（`记忆不存在: mem_000029`）。列表可见、读面 404 的割裂根因＝管理通道缺席。
对照先例：crud 详情已有 /management/{id} 显式管理通道（role 门 + agent_wide），
lineage 缺同一半。

红→绿契约：
- admin 经 /management/{id}/lineage 可读 agent 内跨用户域的世代链（200）；
- 非 admin 一律 403（管理通道不外溢成普通读权限）；
- 常规 /{id}/lineage 对跨用户域行仍 404（fail-closed 不变，不因新通道放宽）。
"""
import os
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api.error_handlers import register_error_handlers
from neurova.api.endpoints.memory import router as memory_router
from neurova.api.endpoints.memory import lineage as lineage_ep
from tests.auth_headers import bearerHeaders


class _StubManager:
    """只提供 lineage 读取所需读法的桩（行即 dict）。

    get_memory 按真实语义分支：agent_wide=False 时他人域行视同不存在
    （manager.get_memory 的 isOwnedByRequestScope fail-closed 同款）。
    """

    def __init__(self, rows):
        self._rows = {str(r["id"]): r for r in rows}

    def get_memory(self, memory_id, agent_wide=False):
        row = self._rows.get(str(memory_id))
        if row is None:
            return None
        if not agent_wide and row.get("user_id") != "u1":
            return None
        return row

    def get_all_memories(self, scoped=False):
        return list(self._rows.values())


def _rows():
    return [
        {
            "id": "m_old",
            "content": "他人域的旧代",
            "lifecycle_stage": "forgotten",
            "created_at": "2026-11-17T00:00:00",
            "user_id": "other",
            "neuser_id": "other",
            "metadata": {
                "memoryDiscipline": {
                    "status": "superseded",
                    "supersededBy": "m_new",
                    "supersededBasis": "依据X",
                }
            },
        },
        {
            "id": "m_new",
            "content": "他人域的新代",
            "lifecycle_stage": "active",
            "created_at": "2026-11-18T00:00:00",
            "user_id": "other",
            "neuser_id": "other",
            "metadata": {},
        },
    ]


def _client(role):
    from neurova.api.auth import (
        get_current_user,
        get_current_user_or_default,
        requireIdentityForMemoryFace,
    )

    identity = {
        "user_id": "u1",
        "neuser_id": "n1",
        "role": role,
        "username": "u1",
    }
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(memory_router, prefix="/api/v1/memory")
    # deps.require_role 的门是 auth.get_current_user（即 deps.strictIdentityGate），
    # 与本端点常规门 requireIdentityForMemoryFace 是两个对象，须分别 override
    app.dependency_overrides[requireIdentityForMemoryFace] = lambda: identity
    app.dependency_overrides[get_current_user] = lambda: identity
    app.dependency_overrides[get_current_user_or_default] = lambda: identity
    return TestClient(app)


def test_management_lineage_readable_by_admin():
    """admin 经管理通道读 agent 内跨用户域的世代链（红：通道不存在 404）。"""
    client = _client("admin")
    with patch.object(
        lineage_ep, "get_memory_manager", return_value=_StubManager(_rows())
    ):
        resp = client.get("/api/v1/memory/management/m_new/lineage")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["data"]["root_id"] == "m_new"
    edges = [(e["from"], e["to"], e["relation"]) for e in body["data"]["edges"]]
    assert ("m_old", "m_new", "superseded_by") in edges


def test_management_lineage_forbidden_for_non_admin():
    """非 admin 一律 403（管理通道不外溢成普通读权限，红：通道不存在先 404）。"""
    client = _client("user")
    with patch.object(
        lineage_ep, "get_memory_manager", return_value=_StubManager(_rows())
    ):
        resp = client.get("/api/v1/memory/management/m_new/lineage")
    assert resp.status_code == 403, resp.text


def test_regular_lineage_still_denied_for_other_user_row():
    """常规端点对跨用户域行保持 404——新通道不放宽 fail-closed。"""
    client = _client("admin")
    with patch.object(
        lineage_ep, "get_memory_manager", return_value=_StubManager(_rows())
    ):
        resp = client.get("/api/v1/memory/m_new/lineage")
    assert resp.status_code == 404, resp.text