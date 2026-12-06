# -*- coding: utf-8 -*-
"""S3（凭据池方案 §7）：管理员发布全局共用、他租户只读选用。

契约：
- ProviderConfig.shared_globally / shared_models 发布位（默认关）
- mergedProvidersForScope：私有优先 + 已发布叠加；未发布不可见
- 选用方对发布项的写动词在端点层被拒（403），读面带 shared 标记
- 私有同名优先于发布项（自己的账自己管）
"""
from __future__ import annotations

import pytest

from neurova.llm.provider_manager import LLMProviderManager, mergedProvidersForScope


@pytest.fixture()
def managers(tmp_path):
    admin = LLMProviderManager(config={"config_path": str(tmp_path / "providers.admin.json")})
    alice = LLMProviderManager(config={"config_path": str(tmp_path / "providers.user-alice.json")})
    return admin, alice


def _seed(admin: LLMProviderManager, alice: LLMProviderManager):
    shared = admin.add_provider(name="shared-svc", provider="openai",
                                base_url="https://example.invalid/v1", api_key="sk-shared",
                                models=["m-shared", "m-private"], default_model="m-shared")
    admin.update_provider(shared.id, shared_globally=True, shared_models=["m-shared"])
    return shared


class TestMergedProviders:
    def test_published_visible_to_other_tenant(self, managers):
        admin, alice = managers
        shared = _seed(admin, alice)
        merged = mergedProvidersForScope(alice, admin)
        ids = [p.id for p in merged]
        assert shared.id in ids
        hit = next(p for p in merged if p.id == shared.id)
        assert hit.shared_globally is True
        assert hit.models == ["m-shared"]  # 模型级发布只见开放清单

    def test_unpublished_invisible(self, managers):
        admin, alice = managers
        priv = admin.add_provider(name="admin-only", provider="openai",
                                  base_url="https://example.invalid/v1", api_key="sk-x",
                                  models=["m1"])
        merged = mergedProvidersForScope(alice, admin)
        assert priv.id not in [p.id for p in merged]

    def test_private_same_id_wins(self, managers):
        admin, alice = managers
        shared = _seed(admin, alice)
        # 他租户建同名私有条目（同 id 模拟：直接塞同 id 配置）
        own = alice.add_provider(name="shared-svc", provider="openai",
                                 base_url="https://own.invalid/v1", api_key="sk-own",
                                 models=["m-own"])
        own.id = shared.id
        alice._providers[shared.id] = own
        merged = mergedProvidersForScope(alice, admin)
        hits = [p for p in merged if p.id == shared.id]
        assert len(hits) == 1
        assert hits[0].base_url == "https://own.invalid/v1"


class TestSharedWriteGate:
    def test_shared_fields_default_off(self, managers):
        admin, _ = managers
        p = admin.add_provider(name="plain", provider="openai",
                               base_url="https://example.invalid/v1", api_key="sk-1",
                               models=["m1"])
        assert p.shared_globally is False
        assert p.shared_models == []
        assert p.owner_scope == "admin"
