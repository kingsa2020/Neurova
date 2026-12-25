# -*- coding: utf-8 -*-
"""Provider 启动解密并发化回归判据（启动性能 2026-12-25）。

根因：providers.json 中每个 provider 的 encrypted_api_key 都走独立 salt 的
PBKDF2-SHA256（20 万次迭代）AES-GCM 解密；实测 25 个密文串行 1.76s，是启动
核心装配的显著单项。本档用 Barrier 钉住「确实是并行解密」：串行路径第一个
解密就永远等不到第二个，Barrier 超时后全部失败，延迟/凭据缺失。
"""
from __future__ import annotations

import json
import threading

import pytest


def _providerConfig(payload):
    return {
        "providers": payload,
        "default_provider_id": None,
    }


class TestProviderDecryptParallel:
    def testProviderAndCredentialKeysDecryptConcurrently(self, tmp_path, monkeypatch):
        import neurova.llm.provider_manager as pm

        payload = [
            {
                "id": "p1", "name": "P1", "provider": "openai",
                "base_url": "https://example.invalid/v1",
                "encrypted_api_key": "enc-p1", "models": ["m1"],
            },
            {
                "id": "p2", "name": "P2", "provider": "openai",
                "base_url": "https://example.invalid/v1",
                "models": ["m2"],
                "credentials": [
                    {"credential_id": "key-1", "encrypted_api_key": "enc-c1"},
                    {"credential_id": "key-2", "encrypted_api_key": "enc-c2"},
                ],
            },
        ]
        plain = {"enc-p1": "sk-p1", "enc-c1": "sk-c1", "enc-c2": "sk-c2"}
        barrier = threading.Barrier(len(plain), timeout=3.0)

        def _fakeDecrypt(cipher, master_key=""):
            # 串行：第一个调用等不到另外两个，超时抛 BrokenBarrierError；
            # 并行：三个工作线程同时到场即放行。
            barrier.wait()
            return plain[cipher]

        monkeypatch.setattr(pm, "decrypt_api_key", _fakeDecrypt)
        path = tmp_path / "providers.json"
        path.write_text(json.dumps(_providerConfig(payload)), encoding="utf-8")

        manager = pm.LLMProviderManager(config={"config_path": str(path)})

        p1 = manager.get_provider("p1")
        p2 = manager.get_provider("p2")
        assert p1 is not None and p1.api_key == "sk-p1"
        assert p2 is not None
        assert [c.api_key for c in p2.credentials] == ["sk-c1", "sk-c2"]

    def testDecryptFailureStillLogsErrorAndKeepsProvider(self, tmp_path, monkeypatch, caplog):
        import neurova.llm.provider_manager as pm

        payload = [
            {
                "id": "bad", "name": "BadProvider", "provider": "openai",
                "base_url": "https://example.invalid/v1",
                "encrypted_api_key": "enc-bad", "models": ["m1"],
            },
            {
                "id": "good", "name": "GoodProvider", "provider": "openai",
                "base_url": "https://example.invalid/v1",
                "encrypted_api_key": "enc-good", "models": ["m2"],
            },
        ]

        def _fakeDecrypt(cipher, master_key=""):
            if cipher == "enc-bad":
                raise RuntimeError("bad cipher")
            return "sk-good"

        monkeypatch.setattr(pm, "decrypt_api_key", _fakeDecrypt)
        path = tmp_path / "providers.json"
        path.write_text(json.dumps(_providerConfig(payload)), encoding="utf-8")

        with caplog.at_level("ERROR", logger="neurova.llm.provider_manager"):
            manager = pm.LLMProviderManager(config={"config_path": str(path)})

        bad = manager.get_provider("bad")
        good = manager.get_provider("good")
        assert bad is not None and bad.api_key is None
        assert good is not None and good.api_key == "sk-good"
        assert "Failed to decrypt API key for provider BadProvider" in caplog.text