# -*- coding: utf-8 -*-
"""F-23：groups_api remove_group_member 返回 agent_migration；create/update 不再丢弃 request_id。"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from neurova.api.endpoints import groups_api


def _request():
    return SimpleNamespace(state=SimpleNamespace(request_id="rid-f23"))


def _group():
    return SimpleNamespace(
        group_id="g1",
        name="部门A",
        description="",
        members=["u1"],
        allowed_modules=[],
        is_system=False,
        created_at=0.0,
        updated_at=0.0,
        parent_group_id=None,
        allowed_categories=[],
        default_category=None,
    )


def testRemoveMemberReturnsAgentMigration(monkeypatch):
    removed = {"called": []}
    manager = SimpleNamespace(
        get_group=lambda groupId: _group(),
        remove_user_from_group=lambda username, groupId: removed["called"].append((username, groupId)) or True,
    )
    migration = {"username": "u1", "new_group_id": "g2", "migrated": ["a1"], "skipped": []}
    monkeypatch.setattr(groups_api, "_require_manager", lambda: manager)
    import neurova.api.agent_access as agentAccess
    monkeypatch.setattr(agentAccess, "migrateUserAgentsToDept", lambda username, manager=None: migration)

    result = asyncio.run(groups_api.remove_group_member(_request(), "g1", "u1", admin={"user_id": "admin"}))

    assert result["code"] == 0
    assert result["data"]["agent_migration"] == migration
    assert result["data"]["group_id"] == "g1" and result["data"]["username"] == "u1"
    assert removed["called"] == [("u1", "g1")]


def testRemoveMemberSurfacesMigrationFailure(monkeypatch):
    manager = SimpleNamespace(
        get_group=lambda groupId: _group(),
        remove_user_from_group=lambda username, groupId: True,
    )
    monkeypatch.setattr(groups_api, "_require_manager", lambda: manager)
    import neurova.api.agent_access as agentAccess

    def _boom(username, manager=None):
        raise RuntimeError("migration exploded")

    monkeypatch.setattr(agentAccess, "migrateUserAgentsToDept", _boom)

    result = asyncio.run(groups_api.remove_group_member(_request(), "g1", "u1", admin={"user_id": "admin"}))

    assert result["code"] == 0
    assert "migration exploded" in result["data"]["agent_migration"]["error"]


def testCreateAndUpdateDoNotDiscardRequestId(monkeypatch):
    manager = SimpleNamespace(
        create_group=lambda **kwargs: _group(),
        get_group=lambda groupId: _group(),
        update_group=lambda groupId, **kwargs: _group(),
    )
    monkeypatch.setattr(groups_api, "_require_manager", lambda: manager)

    def _unexpected(request):
        raise AssertionError("create/update 不应调用后被丢弃的 _get_request_id")

    monkeypatch.setattr(groups_api, "_get_request_id", _unexpected)

    created = asyncio.run(groups_api.create_group(
        _request(), groups_api.GroupCreate(name="部门A"), admin={"user_id": "admin"},
    ))
    updated = asyncio.run(groups_api.update_group(
        _request(), "g1", groups_api.GroupUpdate(name="部门B"), admin={"user_id": "admin"},
    ))
    assert created.group_id == "g1" and updated.group_id == "g1"
