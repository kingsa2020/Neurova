# -*- coding: utf-8 -*-
"""S2（凭据池方案 §5/§6）：持久化封禁表 + 选号 + 同模型换凭据。

契约：
- markBlocked 落 SQLite；新连接（模拟重启/多 worker）读到封禁
- longest-wins 合并：短截止不缩短已存的长截止
- 作用域：模型级封禁不挡同凭据其他模型；账号级挡全部
- selectCredential：粘性优先、跳过封禁/停用、按优先级
- 配额耗尽后 chat 同模型换凭据成功（双 Key 服务商，首号配额错误）
"""
from __future__ import annotations

import pytest

from neurova.llm.credentials.blocks import CredentialBlockStore
from neurova.llm.credentials.pool import selectCredential


@pytest.fixture()
def store(tmp_path):
    return CredentialBlockStore(str(tmp_path / "blocks.db"))


FUTURE_MS = 9_999_999_999_999  # 远未来（毫秒量级，2286 年）


class TestBlockStore:
    def test_mark_and_read_persists_across_instances(self, tmp_path):
        db = str(tmp_path / "blocks.db")
        s1 = CredentialBlockStore(db)
        s1.markBlocked("p1", "key-1", "", blocked_until_ms=FUTURE_MS, timed=True, reason="quota_exhausted")
        s2 = CredentialBlockStore(db)  # 模拟另一 worker / 重启
        assert s2.blockedUntilMs("p1", "key-1", "") is not None
        assert s2.isBlocked("p1", "key-1", "", model_id="any-model") is True

    def test_longest_wins_no_shrink(self, store):
        now = 1_700_000_000_000
        store.markBlocked("p1", "key-1", "", blocked_until_ms=now + 600_000, timed=True)
        store.markBlocked("p1", "key-1", "", blocked_until_ms=now + 60_000, timed=False)
        got = store.blockedUntilMs("p1", "key-1", "")
        assert got is not None and got >= now + 600_000

    def test_model_scope_does_not_block_other_models(self, store):
        future = FUTURE_MS
        store.markBlocked("p1", "key-1", "model:m1", blocked_until_ms=future, timed=True)
        assert store.isBlocked("p1", "key-1", "", model_id="m1") is True
        assert store.isBlocked("p1", "key-1", "", model_id="m2") is False

    def test_expired_block_is_free(self, store):
        store.markBlocked("p1", "key-1", "", blocked_until_ms=1, timed=True)
        assert store.isBlocked("p1", "key-1", "", model_id="m1") is False


class _Cred:
    def __init__(self, cid, enabled=True, priority=0, weight=1.0):
        self.credential_id = cid
        self.enabled = enabled
        self.priority = priority
        self.weight = weight
        self.api_key = f"sk-{cid}"


class TestSelectCredential:
    def test_skips_blocked_and_disabled(self, store):
        store.markBlocked("p1", "key-1", "", blocked_until_ms=FUTURE_MS, timed=True)
        creds = [_Cred("key-1"), _Cred("key-2"), _Cred("key-3", enabled=False)]
        picked = selectCredential("p1", creds, store, model_id="m1")
        assert picked.credential_id == "key-2"

    def test_sticky_wins_when_free(self, store):
        creds = [_Cred("key-1", priority=99), _Cred("key-2")]
        picked = selectCredential("p1", creds, store, model_id="m1", sticky_id="key-2")
        assert picked.credential_id == "key-2"

    def test_sticky_blocked_falls_to_next(self, store):
        store.markBlocked("p1", "key-2", "", blocked_until_ms=FUTURE_MS, timed=True)
        creds = [_Cred("key-1"), _Cred("key-2")]
        picked = selectCredential("p1", creds, store, model_id="m1", sticky_id="key-2")
        assert picked.credential_id == "key-1"

    def test_all_blocked_returns_none(self, store):
        store.markBlocked("p1", "key-1", "", blocked_until_ms=FUTURE_MS, timed=True)
        assert selectCredential("p1", [_Cred("key-1")], store, model_id="m1") is None


# ── 同模型换凭据端到端（chat 非流式）──
import asyncio
from unittest.mock import patch

from neurova.llm.multi_model_client import ModelClient, MultiModelLLMClient
from neurova.llm_client import LLMResponse


class _QuotaInner:
    def __init__(self, script):
        self.script = list(script)
        self.calls = 0

    def chat(self, messages, **kwargs):
        self.calls += 1
        behavior = self.script.pop(0)
        if isinstance(behavior, Exception):
            raise behavior
        return behavior


def _pool_provider_pm(tmp_path):
    from neurova.llm.provider_manager import LLMProviderManager

    pm = LLMProviderManager(config={"config_path": str(tmp_path / "providers.json")})
    p = pm.add_provider(name="pool-svc", provider="openai",
                        base_url="https://example.invalid/v1", api_key="sk-one",
                        models=["stub-model"], default_model="stub-model")
    pm.add_credential(p.id, api_key="sk-two", label="备用号")
    return pm, p.id


class TestSameModelCredentialRotate:
    def test_chat_rotates_credential_on_quota_error(self, tmp_path, monkeypatch):
        """首凭据配额耗尽 → 封号 → 同模型第二凭据成功（不跨模型）。"""
        from neurova.llm.credentials import blocks as blocks_mod

        store = CredentialBlockStore(str(tmp_path / "blocks-rotate.db"))
        monkeypatch.setattr(blocks_mod, "get_shared_block_store", lambda: store)

        pm, pid = _pool_provider_pm(tmp_path)
        quota_err = RuntimeError("Error code: 429 - You have reached your account daily quota")
        inners = {
            "sk-one": _QuotaInner([quota_err]),
            "sk-two": _QuotaInner([LLMResponse(content="second-key-ok")]),
        }

        def fake_create(self, provider, model, credential_id=""):
            prov = self._provider_manager.get_provider(provider.id)
            cred = next((c for c in prov.credentials
                         if c.credential_id == credential_id), None) or prov.credentials[0]
            mc = ModelClient(inners[cred.api_key], prov, model,
                             credential_id=cred.credential_id)
            self._clients[f"{prov.id}/{model}#{cred.credential_id}"] = mc
            return mc

        with patch.object(MultiModelLLMClient, "_create_model_client", fake_create):
            mmc = MultiModelLLMClient(provider_manager=pm)
            result = asyncio.run(mmc.chat([{"role": "user", "content": "hi"}],
                                          model="stub-model", provider_id=pid))

        assert result.get("success") is True, result
        assert getattr(result.get("response"), "content", None) == "second-key-ok"
        assert store.isBlocked(pid, "key-1", "", model_id="stub-model") is True
        assert inners["sk-one"].calls == 1 and inners["sk-two"].calls == 1
