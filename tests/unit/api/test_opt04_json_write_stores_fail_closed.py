"""OPT-04：所有 loadJsonStore 业务写存储都不得用损坏空表覆盖现场。"""

from __future__ import annotations

import importlib

import pytest

MODULES = [
    "neurova.api.endpoints.channel_sharing",
    "neurova.api.endpoints.logs_api",
    "neurova.api.endpoints.rules_api",
    "neurova.api.endpoints.tasks_api",
    "neurova.api.endpoints.teams_api",
    "neurova.api.endpoints.webhooks",
]


@pytest.mark.parametrize("moduleName", MODULES)
def test_businessWriteStoreRejectsCorruptFileWithoutOverwrite(tmp_path, monkeypatch, moduleName):
    module = importlib.import_module(moduleName)
    storePath = tmp_path / "store.json"
    storePath.write_text('{"broken":', encoding="utf-8")
    original = storePath.read_bytes()
    monkeypatch.setattr(module, "_STORE_FILE", storePath)

    with pytest.raises(ValueError, match="store.json"):
        module._load_store()

    assert storePath.read_bytes() == original
