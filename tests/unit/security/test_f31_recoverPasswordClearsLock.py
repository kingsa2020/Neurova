# -*- coding: utf-8 -*-
"""F-31：recover-password 清锁定状态；authenticate_user 返回 failed_attempts 契约键。"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from neurova.api.endpoints import auth as authEndpoint
from neurova.auth.user_model import UserModel


def _hash(pw: str) -> str:
    import bcrypt
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()


def _model(tmp_path):
    model = UserModel(db_path=str(tmp_path / "users.db"))
    model._init_db()
    return model


def testUpdateUserPersistsLockFields(tmp_path):
    model = _model(tmp_path)
    user = model.create_user("alice", _hash("old-pass"), role="admin")
    model.increment_failed_attempts(user.id, max_attempts=1)
    assert model.get_user_by_id(user.id).locked_until

    assert model.update_user(user.id, failed_attempts=0, locked_until=None) is True

    reloaded = model.get_user_by_id(user.id)
    assert reloaded.failed_attempts == 0
    assert reloaded.locked_until is None


def testAuthenticateUserReturnsFailedAttemptsKey(tmp_path):
    model = _model(tmp_path)
    user = model.create_user("alice", _hash("right-pass"), role="admin")

    result = model.authenticate_user("alice", "right-pass")

    assert result is not None
    assert "failed_attempts" in result
    assert result["failed_attempts"] == 0


def testRecoverPasswordClearsLockAndAllowsLogin(tmp_path, monkeypatch):
    model = _model(tmp_path)
    user = model.create_user("admin1", _hash("old-pass"), role="admin")
    model.increment_failed_attempts(user.id, max_attempts=1)
    locked = model.get_user_by_id(user.id)
    assert locked.locked_until and locked.failed_attempts >= 1
    assert model.authenticate_user("admin1", "old-pass") is None

    monkeypatch.setattr(authEndpoint, "_user_model", model)
    monkeypatch.setenv("NEUROVA_MASTER_RECOVERY_PASSWORD", "master-f31-secret")
    monkeypatch.setattr(authEndpoint, "_alertRecoveryHit", lambda username, ip: None)
    monkeypatch.setattr(authEndpoint, "_recover_attempts", {})

    request = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"),
                              state=SimpleNamespace(request_id="rid-f31"))
    body = authEndpoint.RecoverPasswordRequest(
        username="admin1",
        master_password="master-f31-secret",
        new_password="new-pass-1",
        confirm_password="new-pass-1",
    )

    result = asyncio.run(authEndpoint.recover_password(request, body))

    assert result["code"] == 0
    reloaded = model.get_user_by_id(user.id)
    assert reloaded.failed_attempts == 0
    assert reloaded.locked_until is None
    assert model.authenticate_user("admin1", "new-pass-1") is not None
