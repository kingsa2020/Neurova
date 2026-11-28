"""OPT-04：验证码读取/限流/写账故障不得折算成无码、不限流或可继续发码。"""

from __future__ import annotations

import sqlite3

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api.endpoints import auth as authEndpoints
from neurova.auth.user_model import UserModel
from neurova.auth.verification_code import VerificationCodeModel, VerificationType


def test_corruptMetadataIsNotSilentlyDroppedBeforeConsumption(tmp_path):
    model = VerificationCodeModel(str(tmp_path / "metadata.db"))
    model.create_code("user@example.com", VerificationType.BIND_CHANNEL)
    model._conn.execute(
        "UPDATE verification_codes SET metadata = ? WHERE target = ?",
        ("not-a-python-literal", "user@example.com"),
    )
    model._conn.commit()

    with pytest.raises(ValueError, match="metadata 损坏"):
        model.get_code_info("user@example.com", VerificationType.BIND_CHANNEL)


@pytest.fixture
def closedModel(tmp_path):
    model = VerificationCodeModel(str(tmp_path / "verification.db"))
    model._conn.close()
    yield model
    model._conn = None


@pytest.mark.parametrize("method,args", [
    ("get_code_info", ("user@example.com", VerificationType.REGISTER)),
    ("get_attempts", ("user@example.com", VerificationType.REGISTER)),
    ("verify_code", ("user@example.com", "123456", VerificationType.REGISTER)),
    ("check_register_rate_limit", ("127.0.0.1",)),
    ("record_register_attempt", ("127.0.0.1", False)),
    ("can_send_code", ("user@example.com", VerificationType.REGISTER)),
    ("cleanup_expired_codes", ()),
    ("get_statistics", ()),
])
def test_storageFailurePropagatesInsteadOfFabricatedVerdict(closedModel, method, args):
    with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
        getattr(closedModel, method)(*args)


@pytest.fixture
def authClient(closedModel, monkeypatch, tmp_path):
    monkeypatch.setenv("NEUROVA_HOST", "127.0.0.1")
    monkeypatch.setenv("NEUROVA_JWT_SECRET_KEY", "test_secret_key_for_opt04_auth")
    monkeypatch.setattr(authEndpoints, "_get_verification_code_model", lambda: closedModel)
    userModel = UserModel(str(tmp_path / "users.db"))
    monkeypatch.setattr(authEndpoints, "_get_user_model", lambda: userModel)
    app = FastAPI()
    app.include_router(authEndpoints.router, prefix="/api/v1/auth")
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


def test_sendCodeStorageFailureReturns500WithoutCode(authClient):
    response = authClient.post("/api/v1/auth/register/send-code",
                               params={"email": "user@example.com"})

    assert response.status_code == 500, response.text
    assert "dev_code" not in response.text


def test_registerRateLimitStorageFailurePreventsUserCreation(authClient, tmp_path):
    response = authClient.post("/api/v1/auth/register", json={
        "username": "must-not-exist", "password": "strong-password",
        "email": "user@example.com", "verification_code": "123456",
    })

    assert response.status_code == 500, response.text
    usersDb = tmp_path / "users.db"
    assert usersDb.exists()
    connection = sqlite3.connect(usersDb)
    try:
        count = connection.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    finally:
        connection.close()
    assert count == 0
