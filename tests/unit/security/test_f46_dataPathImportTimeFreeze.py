# -*- coding: utf-8 -*-
"""Core F-46：import 后切换 NEUROVA_DATA_DIR，各模块默认落点必须随调用期解析。"""
from __future__ import annotations

import importlib
from pathlib import Path


def testDefaultsFollowDataRootAfterImport(tmp_path, monkeypatch):
    from neurova.core.data_root import dataPath

    first = tmp_path / "first"
    second = tmp_path / "second"
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(first))
    monkeypatch.delenv("NEUROVA_NOTIFICATIONS_PATH", raising=False)
    monkeypatch.delenv("NEUROVA_HOOKS_CONFIG", raising=False)

    pushStore = importlib.import_module("neurova.notifications.push_store")
    pushSender = importlib.import_module("neurova.notifications.push_sender")
    managerMod = importlib.import_module("neurova.notifications.manager")
    grants = importlib.import_module("neurova.security.mcp_grants")
    profile = importlib.import_module("neurova.security.profile_grant")
    hooks = importlib.import_module("neurova.core.hooks_engine")

    monkeypatch.setenv("NEUROVA_DATA_DIR", str(second))
    expected = dataPath("mobile_push.db")
    assert str(pushStore.db_path()) == expected, (
        "push_store 默认 DB 落点在 import 期被钉死，未随数据根切换"
    )
    assert pushStore._dbPath() == Path(expected)
    assert pushSender._credentialFilePath() == Path(dataPath("push_credentials.json"))
    nm = managerMod.NotificationManager()
    assert str(nm._storage_path) == dataPath("notifications.json")
    assert str(grants.ToolGrantStore()._path) == dataPath("security/mcp_tool_grants.json")
    assert str(profile.ProfileGrantStore()._path) == dataPath("security/profile_grants.json")
    assert str(hooks.HookEngine().config_file) == dataPath("hooks.json")
