"""OPT-06：请求默认与测试辅助池不得跨调用共享。"""
from __future__ import annotations

import inspect
import shutil
from types import SimpleNamespace
from typing import get_type_hints

import pytest
from fastapi import FastAPI
from fastapi.params import Body as BodyParameter
from fastapi.testclient import TestClient

from neurova.api.auth import get_current_user
from neurova.api.endpoints import constitution_router, personality_router
from neurova.api.endpoints.constitution_persistence import (
    ConstitutionRuleCreate,
    ConstitutionRuleUpdate,
)
from neurova.api.endpoints.personality_persistence import PersonalityUpdate
from tests.unit.cognitive.test_reflection_effectiveness_loop import _make_glog


def _resolvedDefault(endpoint, parameter: str):
    """按端点真实默认机制取值。"""
    default = inspect.signature(endpoint).parameters[parameter].default
    if isinstance(default, BodyParameter):
        assert callable(default.default_factory), "请求体必须每次调用工厂，不能复用模型实例"
        return default.default_factory()
    return default


def test_constitution_create_default_cannot_retain_previous_content():
    endpoint = constitution_router.add_constitution_rule
    first = _resolvedDefault(endpoint, "body")
    original = first.content
    try:
        first.content = "跨请求残留"
        assert _resolvedDefault(endpoint, "body").content == ""
    finally:
        first.content = original


def test_constitution_update_default_cannot_retain_previous_fields():
    endpoint = constitution_router.update_constitution_rule
    first = _resolvedDefault(endpoint, "body")
    original = first.priority
    try:
        first.priority = 99
        assert _resolvedDefault(endpoint, "body").priority is None
    finally:
        first.priority = original


def test_personality_update_default_cannot_retain_previous_fields():
    endpoint = personality_router.update_personality
    first = _resolvedDefault(endpoint, "body")
    original = first.communication_style
    try:
        first.communication_style = "跨请求残留"
        assert _resolvedDefault(endpoint, "body").communication_style is None
    finally:
        first.communication_style = original


def test_personality_evolve_default_mapping_is_not_shared():
    endpoint = personality_router.evolve_personality
    first = _resolvedDefault(endpoint, "learning_data")
    try:
        first["residual"] = True
        assert _resolvedDefault(endpoint, "learning_data") == {}
    finally:
        first.pop("residual", None)


def test_reflection_helper_default_pool_does_not_accumulate(monkeypatch):
    created = []
    makeTemporaryDirectory = __import__("tempfile").mkdtemp

    def trackedDirectory(*args, **kwargs):
        path = makeTemporaryDirectory(*args, **kwargs)
        created.append(path)
        return path

    monkeypatch.setattr("tempfile.mkdtemp", trackedDirectory)
    poolDefault = inspect.signature(_make_glog).parameters["tmp_pool"].default
    before = len(poolDefault) if isinstance(poolDefault, list) else None
    try:
        _make_glog()
        _make_glog()
        after = len(poolDefault) if isinstance(poolDefault, list) else None
        assert after == before, "不传 tmp_pool 时，目录仍累积进函数签名共享列表"
        assert poolDefault is None, "辅助函数必须用 None 哨兵，在函数内创建私有列表"
    finally:
        for path in created:
            shutil.rmtree(path, ignore_errors=True)


@pytest.fixture()
def growthClient(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_AGENT_WORKSPACES_DIR", str(tmp_path))
    monkeypatch.setattr(
        "neurova.api.endpoints.constitution_persistence.CONSTITUTION_DIR",
        str(tmp_path / "constitution"),
    )
    monkeypatch.setattr(
        "neurova.api.endpoints.get_agent_instance",
        lambda agent_id="default", *args, **kwargs: SimpleNamespace(),
    )
    app = FastAPI()
    app.include_router(constitution_router.router, prefix="/api/v1/growth")
    app.include_router(personality_router.router, prefix="/api/v1/growth")
    app.dependency_overrides[get_current_user] = lambda: {
        "user_id": "u1", "username": "u1", "role": "admin",
    }
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


def test_openapi_defaults_stay_compatible(growthClient):
    paths = growthClient.app.openapi()["paths"]
    assert paths["/api/v1/growth/constitution/rules"]["post"]["requestBody"] == {
        "content": {
            "application/json": {
                "schema": {
                    "$ref": "#/components/schemas/ConstitutionRuleCreate",
                    "default": {"rule_type": "behavior", "content": "", "priority": 0},
                }
            }
        }
    }
    assert paths["/api/v1/growth/constitution/rules/{rule_id}"]["put"]["requestBody"] == {
        "content": {
            "application/json": {
                "schema": {
                    "$ref": "#/components/schemas/ConstitutionRuleUpdate",
                    "default": {},
                }
            }
        }
    }
    assert paths["/api/v1/growth/personality"]["put"]["requestBody"] == {
        "content": {
            "application/json": {
                "schema": {"$ref": "#/components/schemas/PersonalityUpdate", "default": {}}
            }
        }
    }
    assert paths["/api/v1/growth/personality/evolve"]["post"]["requestBody"] == {
        "content": {
            "application/json": {
                "schema": {
                    "additionalProperties": True,
                    "default": {},
                    "title": "Learning Data",
                    "type": "object",
                }
            }
        }
    }


@pytest.mark.parametrize(
    "endpoint,parameter,expectedType",
    [
        (constitution_router.add_constitution_rule, "body", ConstitutionRuleCreate),
        (constitution_router.update_constitution_rule, "body", ConstitutionRuleUpdate),
        (personality_router.update_personality, "body", PersonalityUpdate),
        (personality_router.evolve_personality, "learning_data", dict),
    ],
)
def test_request_annotations_do_not_widen_to_optional(endpoint, parameter, expectedType):
    """不得用 Optional 吞掉缺省请求体。"""
    assert get_type_hints(endpoint)[parameter] is expectedType
