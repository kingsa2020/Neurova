# -*- coding: utf-8 -*-
"""QClaw app_secret 加密失败关闭（审计 C8）。

缺陷实形：cryptography 缺失或无密钥/加密异常时回退 Base64（可逆编码）；
解密异常再退 Base64，把编码值当明文返回。凭据落库形同明文。
"""

import pytest

from neurova.auth import qclaw_binding_model as mod


def _model(tmp_path, monkeypatch, key=None):
    monkeypatch.setattr(mod, "_resolve_default_encryption_key", lambda: key)
    model = mod.QClawBindingModel(db_path=str(tmp_path / "qclaw.db"))
    model._init_db()
    return model


def test_encrypt_without_key_fails_closed(tmp_path, monkeypatch):
    model = _model(tmp_path, monkeypatch, key=None)
    with pytest.raises(RuntimeError, match="加密"):
        model._encrypt_secret("PLAINTEXT-APP-SECRET")


def test_encrypt_error_does_not_fall_back_to_base64(tmp_path, monkeypatch):
    model = _model(tmp_path, monkeypatch, key="k" * 32)

    class BrokenFernet:
        def __init__(self, *_args, **_kwargs):
            raise RuntimeError("crypto backend broken")

    monkeypatch.setattr(mod.cryptography.fernet, "Fernet", BrokenFernet)
    with pytest.raises(RuntimeError, match="加密"):
        model._encrypt_secret("PLAINTEXT-APP-SECRET")


def test_decrypt_corrupt_ciphertext_fails_closed(tmp_path, monkeypatch):
    model = _model(tmp_path, monkeypatch, key="k" * 32)
    with pytest.raises(RuntimeError, match="解密"):
        model._decrypt_secret("not-a-valid-fernet-token")