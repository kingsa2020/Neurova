# -*- coding: utf-8 -*-
"""HS-19 预留键退役红灯：三组无消费方参数不得再静默接受读写。

契约：
1. `PARAM_SCHEMAS` / `get_all()` / `get_schema()` 不含退役键；
2. 读退役键显式抛 `DeprecatedSettingError`；`GET /settings/{退役分组}` 返回 410；
3. 写面（update/update_and_save/reset/API PUT/import）显式拒绝（400 / 异常），
   混合请求整批拒绝、不落盘；
4. 存量 `memory_settings.json` 中的退役键加载时告警并丢弃，保存后不再回写；
5. `/enhanced-memory-search/settings` 的 `decay.half_life_days` 不再映射已退役
   `auto_context.compression_threshold_days`（保留 UI 偏好回读）。
"""
from __future__ import annotations

import json

import pytest

RETIRED_KEYS = (
    "auto_context.update_interval",
    "auto_context.compression_threshold_days",
    "auto_context.temperature_decay_rate",
    "activation.decay_rate",
    "activation.weight_context",
    "activation.weight_semantic",
    "activation.weight_emotional",
    "activation.weight_temporal",
    "activation.weight_frequency",
    "activation.weight_spread",
    "graph.time_decay",
    "vector_search.max_features",
    "vector_search.min_df",
    "vector_search.max_df",
)
RETIRED_SECTIONS = ("auto_context", "activation")


@pytest.fixture
def cfg(tmp_path):
    from neurova.cognitive_layers.memory_layer.settings_config import (
        MemorySettingsConfig,
        get_memory_settings,
    )

    MemorySettingsConfig.reset_instance()
    instance = get_memory_settings(str(tmp_path))
    yield instance
    MemorySettingsConfig.reset_instance()


def test_retiredKeysAbsentFromSchemaActiveSurfaceAndRegistry(cfg):
    from neurova.cognitive_layers.memory_layer.settings_config import (
        DEPRECATED_SETTING_KEYS,
        PARAM_SCHEMAS,
    )

    assert set(RETIRED_KEYS) <= set(DEPRECATED_SETTING_KEYS), (
        "退役键未登记进 DEPRECATED_SETTING_KEYS 单源"
    )
    schemaKeys = {schema.key for schema in PARAM_SCHEMAS}
    assert schemaKeys.isdisjoint(RETIRED_KEYS), (
        f"PARAM_SCHEMAS 仍保留无消费方退役键: {sorted(schemaKeys & set(RETIRED_KEYS))}"
    )
    assert set(cfg.get_all()).isdisjoint(RETIRED_KEYS)
    assert {entry["key"] for entry in cfg.get_schema()}.isdisjoint(RETIRED_KEYS)


@pytest.mark.parametrize("key", RETIRED_KEYS)
def test_readingRetiredKeyRaisesExplicitly(cfg, key):
    from neurova.cognitive_layers.memory_layer.settings_config import (
        DeprecatedSettingError,
    )

    with pytest.raises(DeprecatedSettingError) as raised:
        cfg.get(key)
    assert "退役" in str(raised.value), f"错误文案未点名退役: {raised.value}"


@pytest.mark.parametrize("key", RETIRED_KEYS)
def test_writingRetiredKeyIsRejectedAtomically(cfg, key):
    from neurova.cognitive_layers.memory_layer.settings_config import (
        DeprecatedSettingError,
    )

    with pytest.raises(DeprecatedSettingError):
        cfg.update({key: 1})
    with pytest.raises(DeprecatedSettingError):
        cfg.update_and_save({"temperature.decay_rate": 0.2, key: 1})
    assert cfg.get("temperature.decay_rate") == 0.1, (
        "混合写入含退役键时必须整批拒绝，不得部分落值"
    )


@pytest.mark.parametrize("key", RETIRED_KEYS)
def test_resettingRetiredKeyIsRejected(cfg, key):
    from neurova.cognitive_layers.memory_layer.settings_config import (
        DeprecatedSettingError,
    )

    with pytest.raises(DeprecatedSettingError):
        cfg.reset([key])


def test_retiredSectionsReadRaises(cfg):
    from neurova.cognitive_layers.memory_layer.settings_config import (
        DeprecatedSettingError,
    )

    for section in RETIRED_SECTIONS:
        with pytest.raises(DeprecatedSettingError) as raised:
            cfg.get_section(section)
        assert "退役" in str(raised.value)


def test_stalePersistedRetiredKeysAreWarnedAndDropped(tmp_path, caplog):
    from neurova.cognitive_layers.memory_layer.settings_config import (
        MemorySettingsConfig,
        get_memory_settings,
    )

    path = tmp_path / "memory_settings.json"
    path.write_text(
        json.dumps({
            "temperature.decay_rate": 0.3,
            "auto_context.update_interval": 3600,
            "activation.weight_context": 1.0,
            "graph.time_decay": 0.8,
        }),
        encoding="utf-8",
    )
    MemorySettingsConfig.reset_instance()
    with caplog.at_level("WARNING", logger="neurova.cognitive_layers.memory_layer.settings_config"):
        instance = get_memory_settings(str(tmp_path))
    try:
        assert instance.get("temperature.decay_rate") == 0.3
        assert set(instance.get_all()).isdisjoint(RETIRED_KEYS)
        assert any("退役" in rec.getMessage() for rec in caplog.records), (
            "加载含退役键的存量配置时未告警"
        )
        instance.save()
        saved = json.loads(path.read_text(encoding="utf-8"))
        assert set(saved).isdisjoint(RETIRED_KEYS), (
            f"保存后仍回写退役键: {sorted(set(saved) & set(RETIRED_KEYS))}"
        )
        assert saved.get("temperature.decay_rate") == 0.3
    finally:
        MemorySettingsConfig.reset_instance()


def test_httpRetiredReadAndWriteSurfacesAreExplicit(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from neurova.api.endpoints import memory_settings_api
    from neurova.cognitive_layers.memory_layer.settings_config import (
        MemorySettingsConfig,
        get_memory_settings,
    )
    from tests.auth_headers import overrideIdentity

    MemorySettingsConfig.reset_instance()
    get_memory_settings(str(tmp_path))
    app = FastAPI()
    app.include_router(memory_settings_api.router, prefix="/api/v1/memory-settings")
    overrideIdentity(app, lambda: {"user_id": "admin1", "username": "admin", "role": "admin"})
    base = "/api/v1/memory-settings/settings"
    try:
        with TestClient(app) as client:
            for section in RETIRED_SECTIONS:
                resp = client.get(f"{base}/{section}")
                assert resp.status_code == 410, (
                    f"GET 退役分组 {section} 未显式报错: {resp.status_code} {resp.text}"
                )
                assert "退役" in resp.text

            schemaResp = client.get(f"{base}/schema")
            assert schemaResp.status_code == 200
            schemaKeys = {entry["key"] for entry in schemaResp.json()["data"]}
            assert schemaKeys.isdisjoint(RETIRED_KEYS)

            putResp = client.put(f"{base}", json={"settings": {"auto_context.update_interval": 120}})
            assert putResp.status_code == 400, f"{putResp.status_code} {putResp.text}"
            assert "退役" in putResp.text

            importResp = client.put(
                f"{base}/import",
                json={"settings": {"activation.weight_context": 1.0}},
            )
            assert importResp.status_code == 400, f"{importResp.status_code} {importResp.text}"

            resetResp = client.put(
                f"{base}/reset",
                json={"keys": ["graph.time_decay"]},
            )
            assert resetResp.status_code == 400, f"{resetResp.status_code} {resetResp.text}"

            activeResp = client.get(f"{base}/temperature")
            assert activeResp.status_code == 200, activeResp.text
    finally:
        MemorySettingsConfig.reset_instance()


def test_enhancedSearchHalfLifeDoesNotTouchRetiredSetting(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from neurova.api.deps import get_current_user
    from neurova.api.endpoints import enhanced_memory_search_api as EMS
    from neurova.cognitive_layers.memory_layer.settings_config import (
        DeprecatedSettingError,
        MemorySettingsConfig,
        get_memory_settings,
    )
    from tests.auth_headers import overrideIdentity

    MemorySettingsConfig.reset_instance()
    get_memory_settings(str(tmp_path))
    monkeypatch.setattr(EMS, "_UI_FILE", str(tmp_path / "memory_search_ui_settings.json"))
    app = FastAPI()
    app.include_router(EMS.router, prefix="/api/v1/enhanced-memory-search")
    overrideIdentity(app, lambda: {"user_id": "a1", "username": "admin1", "role": "admin"})
    try:
        with TestClient(app) as client:
            getResp = client.get("/api/v1/enhanced-memory-search/settings")
            assert getResp.status_code == 200, getResp.text
            assert getResp.json()["data"]["decay"]["half_life_days"] == 30

            putResp = client.put(
                "/api/v1/enhanced-memory-search/settings",
                json={"decay": {"half_life_days": 45}},
            )
            assert putResp.status_code == 200, putResp.text
            after = client.get("/api/v1/enhanced-memory-search/settings").json()["data"]
            assert after["decay"]["half_life_days"] == 45

        from neurova.cognitive_layers.memory_layer.settings_config import get_memory_settings as _get

        instance = _get()
        with pytest.raises(DeprecatedSettingError):
            instance.get("auto_context.compression_threshold_days")
    finally:
        MemorySettingsConfig.reset_instance()