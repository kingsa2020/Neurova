# -*- coding: utf-8 -*-
"""API F-36 残余：密码哈希实现单源（PasswordHasher 与 api.auth 共用同一实现）。"""
from __future__ import annotations


def testCanonicalPasswordHasherFunctionsAndDelegation(monkeypatch):
    from neurova.auth import password_hasher as ph
    from neurova.api import auth as apiAuth

    assert callable(getattr(ph, "hashPassword", None))
    assert callable(getattr(ph, "verifyPassword", None))

    calls = []
    monkeypatch.setattr(ph, "hashPassword", lambda pw, rounds=12: calls.append(("hash", pw, rounds)) or "HASHED")
    monkeypatch.setattr(ph, "verifyPassword", lambda pw, hashed: calls.append(("verify", pw, hashed)) or True)

    assert apiAuth.hash_password("pw-1") == "HASHED"
    assert apiAuth.verify_password("pw-1", "HASHED") is True
    assert calls == [("hash", "pw-1", 12), ("verify", "pw-1", "HASHED")]

    hasher = ph.PasswordHasher(rounds=10)
    assert hasher.hash_password("pw-2") == "HASHED"
    assert hasher.verify_password("pw-2", "HASHED") is True
    assert calls[-2:] == [("hash", "pw-2", 10), ("verify", "pw-2", "HASHED")]


def testEmptyPasswordSemanticsPreserved():
    import pytest

    from neurova.api import auth as apiAuth
    from neurova.auth.password_hasher import PasswordHasher

    with pytest.raises(ValueError):
        PasswordHasher().verify_password("", "x")
    with pytest.raises(ValueError):
        PasswordHasher().hash_password("")
    assert apiAuth.verify_password("pw", "") is False
    assert apiAuth.verify_password("pw", "invalid_format") is False
    assert apiAuth.hash_password("pw")


def testRoundTripThroughApiAuth():
    from neurova.api import auth as apiAuth

    hashed = apiAuth.hash_password("Str0ng!Pass#2026")
    assert apiAuth.verify_password("Str0ng!Pass#2026", hashed) is True
    assert apiAuth.verify_password("wrong", hashed) is False
