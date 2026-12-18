# -*- coding: utf-8 -*-
"""Core F-46 残余：剩余 import 期数据根常量也必须随 NEUROVA_DATA_DIR 调用期解析。"""
from __future__ import annotations

import importlib
from pathlib import Path


_ENV_KEYS = (
    "NEUROVA_RULES_PATH",
    "NEUROVA_WORKLOGS_PATH",
    "NEUROVA_TASKS_PATH",
    "NEUROVA_TEAMS_PATH",
    "NEUROVA_MEDIA_INDEX_PATH",
    "NEUROVA_MEDIA_CONFIG_PATH",
    "NEUROVA_SHARE_GROUPS_PATH",
    "NEUROVA_SECRETS_PATH",
)


def testResidualSitesFollowDataRootAfterImport(tmp_path, monkeypatch):
    first = tmp_path / "first"
    second = tmp_path / "second"
    second.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(first))
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)

    modules = {
        "quota": importlib.import_module("neurova.admin.resource_quota_manager"),
        "auth": importlib.import_module("neurova.api.auth"),
        "bootstrap": importlib.import_module("neurova.api.bootstrap_user"),
        "comm": importlib.import_module("neurova.api.endpoints.agent_communication_api"),
        "sharing": importlib.import_module("neurova.api.endpoints.channel_sharing"),
        "constitution": importlib.import_module("neurova.api.endpoints.constitution_persistence"),
        "memorySearch": importlib.import_module("neurova.api.endpoints.enhanced_memory_search_api"),
        "logs": importlib.import_module("neurova.api.endpoints.logs_api"),
        "media": importlib.import_module("neurova.api.endpoints.media"),
        "shareGroups": importlib.import_module("neurova.api.endpoints.memory_share_groups"),
        "rules": importlib.import_module("neurova.api.endpoints.rules_api"),
        "tasks": importlib.import_module("neurova.api.endpoints.tasks_api"),
        "teams": importlib.import_module("neurova.api.endpoints.teams_api"),
        "webhooks": importlib.import_module("neurova.api.endpoints.webhooks"),
        "knowledgeStorage": importlib.import_module("neurova.knowledge.storage"),
        "prober": importlib.import_module("neurova.llm.providers.multimodal_prober"),
        "secretStore": importlib.import_module("neurova.llm.providers.secret_store_clean"),
        "canvas": importlib.import_module("neurova.collaboration.canvas_store"),
    }

    monkeypatch.setenv("NEUROVA_DATA_DIR", str(second))

    def underSecond(value) -> bool:
        return Path(value).resolve().is_relative_to(second.resolve())

    assert underSecond(modules["quota"]._defaultDir())
    assert underSecond(modules["auth"]._blacklistDbPath())
    assert underSecond(modules["bootstrap"].bootstrapAdminFile())
    assert underSecond(modules["comm"]._externalStateFile())
    assert underSecond(modules["sharing"]._storeFile())
    assert underSecond(modules["constitution"].constitution_path("a1"))
    assert underSecond(modules["memorySearch"]._uiFile())
    assert underSecond(modules["logs"]._storeFile())
    assert underSecond(modules["media"]._indexFile())
    assert underSecond(modules["media"]._configFile())
    assert underSecond(modules["shareGroups"]._storePath())
    assert underSecond(modules["rules"]._storeFile())
    assert underSecond(modules["tasks"]._storeFile())
    assert underSecond(modules["teams"]._storeFile())
    assert underSecond(modules["webhooks"]._storeFile())
    assert underSecond(modules["knowledgeStorage"]._defaultDir())
    assert underSecond(modules["prober"]._defaultDir())
    assert underSecond(modules["secretStore"]._defaultSecretsPath())
    assert underSecond(modules["canvas"]._defaultCanvasBaseDir())
