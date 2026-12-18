# -*- coding: utf-8 -*-
"""E-08：LLMRouter 运行期 provider/model 变更刷新（管理域与用户域）。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from neurova.llm import llm_router
from neurova.llm.llm_router import RequestType, select_model_for_request


def _ids(scope="admin"):
    return {p["provider_id"] for p in llm_router.get_llm_router().list_providers(scope=scope)}


@pytest.fixture
def isolatedRouter(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path / "data"))
    from neurova.llm import provider_manager as pm

    pm.reset_provider_manager()
    llm_router.LLMRouter._instance = None
    oldSynced = set(llm_router._synced_scopes)
    llm_router._synced_scopes.clear()
    yield pm
    pm.reset_provider_manager()
    llm_router.LLMRouter._instance = None
    llm_router._synced_scopes.clear()
    llm_router._synced_scopes.update(oldSynced)


def testAdminMutationRefreshesRouterImmediately(isolatedRouter):
    pm = isolatedRouter
    mgr = pm.get_provider_manager()
    existing = mgr.add_provider(
        name="Existing", provider="openai", base_url="https://example.test/v1",
        api_key="sk-test-1234567890", models=["existing-model"],
        model_metadata={"existing-model": {"capabilities": ["text"]}},
    )
    llm_router.sync_llm_router()
    assert existing.id in _ids()

    created = mgr.add_provider(
        name="RuntimeVision", provider="openai", base_url="https://example.test/v1",
        api_key="sk-test-1234567890", models=["runtime-vision"],
        model_metadata={"runtime-vision": {"capabilities": ["text", "vision"]}},
        priority=1,
    )
    assert created.id in _ids(), "运行期新增 provider 后 LLMRouter 必须立即可见"
    picked = llm_router.get_llm_router().select_model(RequestType.IMAGE_UNDERSTANDING)
    assert picked is not None and picked.model == "runtime-vision"

    assert mgr.update_provider(created.id, priority=9) is True
    rows = [p for p in llm_router.get_llm_router().list_providers("admin")
            if p["provider_id"] == created.id]
    assert rows and rows[0]["models"][0]["priority"] == 9, "优先级改动必须刷进路由表"

    assert mgr.set_model_capabilities(created.id, "runtime-vision", ["text", "vision"]) is True
    assert llm_router.get_llm_router().select_model(RequestType.IMAGE_UNDERSTANDING) is not None

    assert mgr.remove_provider(created.id) is True
    assert created.id not in _ids(), "运行期删除 provider 后旧路由条目必须移除"


def testScopedRouterRefreshesAfterFirstSync(isolatedRouter):
    pm = isolatedRouter
    userMgr = pm.get_provider_manager(scope="user:alice")
    created = userMgr.add_provider(
        name="Alice", provider="openai", base_url="https://example.test/v1",
        api_key="sk-test-1234567890", models=["u-old"],
        model_metadata={"u-old": {"capabilities": ["text"]}},
        priority=100,
    )
    first = select_model_for_request(RequestType.CHAT, scope="user:alice")
    assert first is not None and first.model == "u-old"

    assert userMgr.update_provider(created.id, models=["u-new"]) is True
    second = select_model_for_request(RequestType.CHAT, scope="user:alice")
    assert second is not None and second.model == "u-new", (
        "用户域首次同步后运行期改模型也必须刷新，不得冻结在启动快照"
    )
    models = {
        m["name"]
        for p in llm_router.get_llm_router().list_providers("user:alice")
        if p["provider_id"] == created.id
        for m in p["models"]
    }
    assert models == {"u-new"}
    assert created.id in _ids("user:alice")


def testInvalidateRouterScopeReSyncsOnNextSelect(monkeypatch):
    adminMgr = SimpleNamespace(_providers={})
    userMgr = SimpleNamespace(_providers={
        "p1": SimpleNamespace(
            id="p1", name="UserProv", models=["old-model"],
            model_metadata={"old-model": {"capabilities": ["text"]}}, enabled=True,
        )
    })
    monkeypatch.setattr(
        "neurova.llm.provider_manager.get_provider_manager",
        lambda scope=None, config_path=None: userMgr if scope and scope.startswith("user:") else adminMgr,
    )
    router = llm_router.get_llm_router()
    with router._instanceLock:
        router._providers.clear()
    oldSynced = set(llm_router._synced_scopes)
    llm_router._synced_scopes.clear()
    try:
        got = select_model_for_request(RequestType.CHAT, scope="user:bob")
        assert got is not None and got.model == "old-model"
        userMgr._providers["p1"].models = ["new-model"]
        userMgr._providers["p1"].model_metadata = {"new-model": {"capabilities": ["text"]}}
        assert callable(getattr(llm_router, "invalidate_router_scope", None))
        llm_router.invalidate_router_scope("user:bob")
        got2 = select_model_for_request(RequestType.CHAT, scope="user:bob")
        assert got2 is not None and got2.model == "new-model"
    finally:
        llm_router._synced_scopes.clear()
        llm_router._synced_scopes.update(oldSynced)
