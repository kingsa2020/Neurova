# -*- coding: utf-8 -*-
"""P1-4 红灯：Provider 密钥加密必须使用 NEUROVA_MASTER_KEY（禁止空口令固定密钥）。

审计事实（2026-12-29 P1-4）：
- `ProviderConfig.to_dict(encrypt=True)` / `ProviderCredential.to_dict(encrypt=True)`
  调用 `encrypt_api_key(self.api_key)` 不传主密钥，`from_dict(decrypt=True)` 与
  `_decryptProviderConfigs` 同样按空口令派生密钥；
- 配了 `NEUROVA_MASTER_KEY` 时密钥库单例用它，但 providers.json 的
  encrypted_api_key / credentials 仍由空口令加密——拿到文件即可用固定空口令解密。

本文件钉住：
1. 配置主密钥后写入的密文：主密钥可解、空口令不可解（顶层与凭据池两处）；
2. 主密钥配置下加载/保存往返一致；
3. 存量空口令密文在配置主密钥后于启动加载时自动迁移重写；
4. 主密钥不匹配（轮换）时不静默改写配置、恢复旧密钥可读；
5. 未配置主密钥时启动自检给出点名告警，存量空口令路径仍兼容。
"""
from __future__ import annotations

import json

import pytest

from neurova.llm.provider_manager import (
    LLMProviderManager,
    ProviderConfig,
    ProviderCredential,
)
from neurova.llm.providers.secret_store_clean import decrypt_api_key, encrypt_api_key


@pytest.fixture(autouse=True)
def _isolateMasterKey(monkeypatch):
    monkeypatch.delenv("NEUROVA_MASTER_KEY", raising=False)


def _manager(tmp_path) -> LLMProviderManager:
    return LLMProviderManager(config={"config_path": str(tmp_path / "providers.json")})


def _readRaw(tmp_path):
    return json.loads((tmp_path / "providers.json").read_text(encoding="utf-8"))


def _providerRaw(data, provider_id):
    return next(p for p in data["providers"] if p["id"] == provider_id)


class TestWritesUseConfiguredMasterKey:
    def testSavedCiphertextRequiresMasterKeyAndRejectsEmptyPassphrase(self, tmp_path, monkeypatch):
        masterKey = "provider-master-key-2026-abc"
        monkeypatch.setenv("NEUROVA_MASTER_KEY", masterKey)
        mgr = _manager(tmp_path)
        added = mgr.add_provider(
            name="Master Key Gateway",
            provider="openai",
            base_url="https://mk.example/v1",
            api_key="sk-top-secret",
        )
        mgr.add_credential(added.id, api_key="sk-pool-secret", label="pool")

        raw = _providerRaw(_readRaw(tmp_path), added.id)
        topCipher = raw["encrypted_api_key"]
        assert topCipher.startswith("enc:v2:")
        assert decrypt_api_key(topCipher, master_key=masterKey) == "sk-top-secret"
        with pytest.raises(Exception):
            decrypt_api_key(topCipher)  # 空口令固定密钥不得再解开

        creds = raw["credentials"]
        assert creds and all(c.get("encrypted_api_key", "").startswith("enc:v2:") for c in creds)
        credCiphers = [c["encrypted_api_key"] for c in creds]
        plaintexts = {decrypt_api_key(c, master_key=masterKey) for c in credCiphers}
        assert plaintexts == {"sk-top-secret", "sk-pool-secret"}
        for cipher in credCiphers:
            with pytest.raises(Exception):
                decrypt_api_key(cipher)

    def testReloadWithMasterKeyRestoresProviderAndPoolKeys(self, tmp_path, monkeypatch):
        masterKey = "provider-master-key-reload"
        monkeypatch.setenv("NEUROVA_MASTER_KEY", masterKey)
        first = _manager(tmp_path)
        added = first.add_provider(
            name="Reload Gateway",
            provider="openai",
            base_url="https://reload.example/v1",
            api_key="sk-reload",
        )
        first.add_credential(added.id, api_key="sk-reload-pool")

        second = LLMProviderManager(config={"config_path": str(tmp_path / "providers.json")})
        provider = second.get_provider(added.id)
        assert provider is not None
        assert provider.api_key == "sk-reload"
        assert "sk-reload-pool" in [c.api_key for c in provider.credentials]

    def testDirectConfigAndCredentialDictUseMasterKey(self, monkeypatch):
        masterKey = "direct-master-key"
        monkeypatch.setenv("NEUROVA_MASTER_KEY", masterKey)

        provider = ProviderConfig(
            id="p-direct", name="Direct", provider="openai",
            base_url="https://direct.example/v1", api_key="sk-direct",
        )
        data = provider.to_dict(encrypt=True)
        assert decrypt_api_key(data["encrypted_api_key"], master_key=masterKey) == "sk-direct"
        with pytest.raises(Exception):
            decrypt_api_key(data["encrypted_api_key"])
        reloaded = ProviderConfig.from_dict(data, decrypt=True)
        assert reloaded.api_key == "sk-direct"

        cred = ProviderCredential(credential_id="key-1", api_key="sk-cred")
        credData = cred.to_dict(encrypt=True)
        assert decrypt_api_key(credData["encrypted_api_key"], master_key=masterKey) == "sk-cred"
        with pytest.raises(Exception):
            decrypt_api_key(credData["encrypted_api_key"])
        assert ProviderCredential.from_dict(credData, decrypt=True).api_key == "sk-cred"


class TestLegacyCiphertextMigration:
    def testLegacyEmptyKeyCiphertextIsMigratedOnStartup(self, tmp_path, monkeypatch):
        # 先在未配置主密钥的旧环境写出一份“空口令密文”
        legacy = _manager(tmp_path)
        added = legacy.add_provider(
            name="Legacy Gateway",
            provider="openai",
            base_url="https://legacy.example/v1",
            api_key="sk-legacy-top",
        )
        legacy.add_credential(added.id, api_key="sk-legacy-pool")
        beforeRaw = _providerRaw(_readRaw(tmp_path), added.id)
        oldTopCipher = beforeRaw["encrypted_api_key"]
        assert decrypt_api_key(oldTopCipher) == "sk-legacy-top", "前置：旧文件确实是空口令密文"

        # 配置主密钥后启动：读回明文并自动重写为配置主密钥密文
        masterKey = "migrated-master-key-2026"
        monkeypatch.setenv("NEUROVA_MASTER_KEY", masterKey)
        migrated = LLMProviderManager(config={"config_path": str(tmp_path / "providers.json")})
        provider = migrated.get_provider(added.id)
        assert provider is not None
        assert provider.api_key == "sk-legacy-top"
        assert "sk-legacy-pool" in [c.api_key for c in provider.credentials]

        afterRaw = _providerRaw(_readRaw(tmp_path), added.id)
        newTopCipher = afterRaw["encrypted_api_key"]
        assert newTopCipher != oldTopCipher, "启动加载未重写旧密文（迁移缺失）"
        assert decrypt_api_key(newTopCipher, master_key=masterKey) == "sk-legacy-top"
        with pytest.raises(Exception):
            decrypt_api_key(newTopCipher)
        creds = afterRaw["credentials"]
        for cred in creds:
            plain = decrypt_api_key(cred["encrypted_api_key"], master_key=masterKey)
            assert plain in {"sk-legacy-top", "sk-legacy-pool"}
            with pytest.raises(Exception):
                decrypt_api_key(cred["encrypted_api_key"])

    def testLegacyCiphertextStillReadableWithoutMasterKey(self, tmp_path):
        # 未配置主密钥的存量部署保持兼容
        first = _manager(tmp_path)
        added = first.add_provider(
            name="Compat Gateway",
            provider="openai",
            base_url="https://compat.example/v1",
            api_key="sk-compat",
        )
        second = LLMProviderManager(config={"config_path": str(tmp_path / "providers.json")})
        assert second.get_provider(added.id).api_key == "sk-compat"

    def testWrongMasterKeyDoesNotRewriteConfigAndLogsError(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setenv("NEUROVA_MASTER_KEY", "master-key-old")
        first = _manager(tmp_path)
        added = first.add_provider(
            name="Rotate Gateway",
            provider="openai",
            base_url="https://rotate.example/v1",
            api_key="sk-rotate",
        )
        path = tmp_path / "providers.json"
        beforeBytes = path.read_bytes()

        monkeypatch.setenv("NEUROVA_MASTER_KEY", "master-key-new")
        with caplog.at_level("ERROR", logger="neurova.llm.provider_manager"):
            wrong = LLMProviderManager(config={"config_path": str(path)})
        provider = wrong.get_provider(added.id)
        assert provider is not None and provider.api_key is None
        assert "Failed to decrypt API key" in caplog.text
        assert path.read_bytes() == beforeBytes, "解密失败不得改写原配置（旧密钥仍可恢复）"

        # 恢复旧主密钥后仍可读回
        monkeypatch.setenv("NEUROVA_MASTER_KEY", "master-key-old")
        recovered = LLMProviderManager(config={"config_path": str(path)})
        assert recovered.get_provider(added.id).api_key == "sk-rotate"


class TestStartupSelfCheck:
    def testWarnsWhenMasterKeyUnsetButEncryptedSecretsExist(self, tmp_path, caplog):
        path = tmp_path / "providers.json"
        path.write_text(
            json.dumps(
                {
                    "providers": [
                        {
                            "id": "p1",
                            "name": "Plain Legacy",
                            "provider": "openai",
                            "base_url": "https://legacy.example/v1",
                            "encrypted_api_key": encrypt_api_key("sk-legacy-empty"),
                            "models": [],
                        }
                    ],
                    "default_provider_id": None,
                }
            ),
            encoding="utf-8",
        )
        with caplog.at_level("WARNING", logger="neurova.llm.provider_manager"):
            mgr = LLMProviderManager(config={"config_path": str(path)})
        assert mgr.get_provider("p1").api_key == "sk-legacy-empty"
        assert "NEUROVA_MASTER_KEY" in caplog.text, "未配置主密钥使用空口令时必须有启动自检告警"
