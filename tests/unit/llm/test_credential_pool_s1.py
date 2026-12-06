# -*- coding: utf-8 -*-
"""S1（凭据池方案 §4）：同服务商多 API Key 数据面。

契约：
- ProviderConfig.credentials 列表；存量单 api_key 加载折叠为首条凭据（key-1）
- add/update/remove_credential 增删改；至少保留一条启用的凭据（删最后一条启用拒绝）
- 落盘只存密文，明文不落 JSON；重新加载两条凭据均可达
- _get_provider_instance(provider_id, credential_id) 按凭据取实例，
  两条凭据实例互不相同且各自带正确 Key
- 存量 provider.api_key 读面 = 首条启用凭据（零回归兼容）
"""
from __future__ import annotations

import pytest

from neurova.llm.provider_manager import LLMProviderManager, ProviderConfig


@pytest.fixture()
def pm(tmp_path):
    return LLMProviderManager(config={"config_path": str(tmp_path / "providers.json")})


def _add(pm: LLMProviderManager, key: str = "sk-one") -> ProviderConfig:
    return pm.add_provider(
        name="pool-demo", provider="openai", base_url="https://example.invalid/v1",
        api_key=key, models=["m1"], default_model="m1",
    )


class TestLegacyFold:
    def test_single_key_folds_to_first_credential(self, pm):
        p = _add(pm, "sk-legacy")
        assert [c.credential_id for c in p.credentials] == ["key-1"]
        assert p.credentials[0].api_key == "sk-legacy"
        # 存量读面不变
        assert p.api_key == "sk-legacy"

    def test_from_dict_legacy_encrypted_folds(self):
        from neurova.llm.providers.secret_store_clean import encrypt_api_key

        data = {
            "id": "legacy1", "name": "Legacy", "provider": "openai",
            "base_url": "https://example.invalid/v1",
            "encrypted_api_key": encrypt_api_key("sk-old"), "api_key": None,
            "models": ["m1"],
        }
        p = ProviderConfig.from_dict(data, decrypt=True)
        assert p.credentials and p.credentials[0].api_key == "sk-old"
        assert p.api_key == "sk-old"


class TestCredentialCrud:
    def test_add_second_credential_and_persist(self, pm, tmp_path):
        p = _add(pm, "sk-one")
        cred = pm.add_credential(p.id, api_key="sk-two", label="备用号")
        assert cred.credential_id == "key-2"
        assert [c.api_key for c in pm.get_provider(p.id).credentials] == ["sk-one", "sk-two"]

        # 落盘密文：文件中不应出现明文 Key
        raw = (tmp_path / "providers.json").read_text(encoding="utf-8")
        assert "sk-one" not in raw and "sk-two" not in raw

        # 重新加载：两条凭据均可达
        pm2 = LLMProviderManager(config={"config_path": str(tmp_path / "providers.json")})
        keys = [c.api_key for c in pm2.get_provider(p.id).credentials]
        assert keys == ["sk-one", "sk-two"]

    def test_update_and_disable_credential(self, pm):
        p = _add(pm, "sk-one")
        pm.add_credential(p.id, api_key="sk-two")
        assert pm.update_credential(p.id, "key-2", api_key="sk-two-b", label="新标签")
        cred = pm.get_provider(p.id).credentials[1]
        assert cred.api_key == "sk-two-b" and cred.label == "新标签"
        # 存量 api_key 读面跟随首条启用凭据
        assert pm.get_provider(p.id).api_key == "sk-one"
        assert pm.update_credential(p.id, "key-1", enabled=False)
        assert pm.get_provider(p.id).api_key == "sk-two-b"

    def test_remove_last_enabled_refused(self, pm):
        p = _add(pm, "sk-one")
        assert pm.remove_credential(p.id, "key-1") is False
        assert len(pm.get_provider(p.id).credentials) == 1

    def test_remove_disabled_credential_ok(self, pm):
        p = _add(pm, "sk-one")
        pm.add_credential(p.id, api_key="sk-two")
        assert pm.update_credential(p.id, "key-2", enabled=False)
        assert pm.remove_credential(p.id, "key-2") is True
        assert [c.credential_id for c in pm.get_provider(p.id).credentials] == ["key-1"]


class TestPerCredentialInstance:
    def test_instances_differ_by_credential(self, pm):
        p = _add(pm, "sk-one")
        pm.add_credential(p.id, api_key="sk-two")
        i1 = pm._get_provider_instance(p.id, "key-1")
        i2 = pm._get_provider_instance(p.id, "key-2")
        assert i1 is not None and i2 is not None
        assert i1 is not i2
        assert getattr(i1, "api_key", None) == "sk-one"
        assert getattr(i2, "api_key", None) == "sk-two"
        # 同凭据重复取返回缓存实例
        assert pm._get_provider_instance(p.id, "key-1") is i1

    def test_default_instance_is_first_enabled(self, pm):
        p = _add(pm, "sk-one")
        inst = pm._get_provider_instance(p.id)
        assert getattr(inst, "api_key", None) == "sk-one"
