# -*- coding: utf-8 -*-
"""Core F-45：负一屏 auth_code 密文落盘、原子写、读面默认脱敏。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest


def _manager(tmp_path):
    from neurova.notifications.negative_screen import NegativeScreenConfigManager

    return NegativeScreenConfigManager(data_dir=str(tmp_path / "ns"))


def testAuthCodeEncryptedAtRestAndDecryptedOnRead(tmp_path):
    from neurova.notifications.negative_screen import NegativeScreenConfig

    manager = _manager(tmp_path)
    cfg = NegativeScreenConfig(user_id="alice", auth_code="secret-auth-123", enabled=True)
    assert manager.save_config(cfg) is True

    raw = json.loads((tmp_path / "ns" / "alice.json").read_text(encoding="utf-8"))
    assert raw["auth_code"] != "secret-auth-123", "auth_code 仍以明文落盘"
    assert raw["auth_code"].startswith("enc:v1:"), raw["auth_code"]
    assert "secret-auth-123" not in (tmp_path / "ns" / "alice.json").read_text(encoding="utf-8")

    got = manager.get_config("alice")
    assert got is not None and got.auth_code == "secret-auth-123"
    assert got.user_id == "alice"


def testToDictAndListConfigsDefaultRedactSecret(tmp_path):
    from neurova.notifications.negative_screen import NegativeScreenConfig

    cfg = NegativeScreenConfig(user_id="alice", auth_code="2PFMVcODezYn", enabled=True)
    masked = cfg.to_dict()
    assert masked["auth_code"] == "2PFM***"
    assert "2PFMVcODezYn" not in json.dumps(masked, ensure_ascii=False)
    assert cfg.to_dict(include_secret=True)["auth_code"] == "2PFMVcODezYn"

    manager = _manager(tmp_path)
    manager.save_config(cfg)
    listed = manager.list_configs()
    assert len(listed) == 1
    assert listed[0].auth_code != "2PFMVcODezYn"
    assert "2PFMVcODezYn" not in json.dumps(listed[0].to_dict(), ensure_ascii=False)


def testSaveUsesAtomicWriteAndLegacyPlaintextStillLoads(tmp_path, monkeypatch):
    from neurova.notifications import negative_screen as ns

    calls = []
    realWrite = ns.atomic_write_text

    def spy(path, text, *args, **kwargs):
        calls.append(Path(path))
        return realWrite(path, text, *args, **kwargs)

    monkeypatch.setattr(ns, "atomic_write_text", spy)
    manager = _manager(tmp_path)
    cfg = ns.NegativeScreenConfig(user_id="bob", auth_code="plain-old", enabled=True)
    assert manager.save_config(cfg) is True
    assert calls and calls[0].name == "bob.json"

    # 存量明文文件仍可读（兼容），再次保存后转密文
    legacy = tmp_path / "ns" / "carol.json"
    legacy.write_text(json.dumps({"user_id": "carol", "auth_code": "legacy-plain", "enabled": True}), encoding="utf-8")
    got = manager.get_config("carol")
    assert got is not None and got.auth_code == "legacy-plain"


def testCorruptCiphertextDoesNotReturnGarbage(tmp_path):
    from neurova.notifications.negative_screen import NegativeScreenConfig

    manager = _manager(tmp_path)
    bad = {"user_id": "dave", "auth_code": "enc:v1:not-a-valid-token", "enabled": True}
    (tmp_path / "ns" / "dave.json").write_text(json.dumps(bad), encoding="utf-8")
    assert manager.get_config("dave") is None, "坏密文不得当明文/假配置返回"
