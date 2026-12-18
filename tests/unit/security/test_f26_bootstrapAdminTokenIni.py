# -*- coding: utf-8 -*-
"""F-26：bootstrap_admin.ini token-only 文件不得被 consume 删除；服务端部署首账号 token 通道可用。"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from neurova.api import bootstrap_user
from neurova.api.endpoints import auth as authEndpoint


def _write_ini(tmp_path, text: str):
    ini = tmp_path / "bootstrap_admin.ini"
    ini.write_text(text, encoding="utf-8")
    return ini


def testTokenOnlyIniSurvivesConsumeAndResolvesToken(tmp_path, monkeypatch):
    ini = _write_ini(tmp_path, "[bootstrap]\ntoken=tok-f26\n")
    monkeypatch.setattr(bootstrap_user, "BOOTSTRAP_ADMIN_FILE", str(ini))
    monkeypatch.delenv("NEUROVA_BOOTSTRAP_ADMIN_TOKEN", raising=False)

    assert bootstrap_user.consume_bootstrap_admin_file(ini_path=str(ini)) == 0
    assert ini.exists(), "仅含 token 的 bootstrap_admin.ini 被 consume 无条件删除"

    assert authEndpoint._resolve_bootstrap_admin_token() == "tok-f26"


def testPasswordIniDeletedOnlyAfterSuccessfulConsume(tmp_path):
    ini = _write_ini(tmp_path, "[bootstrap]\nusername=admin\npassword=Passw0rd!123\n")
    created = []

    class FakeModel:
        def list_users(self):
            return []

        def create_user(self, **kwargs):
            created.append(kwargs)
            return SimpleNamespace(id=1)

    assert bootstrap_user.consume_bootstrap_admin_file(ini_path=str(ini), user_model=FakeModel()) == 1
    assert len(created) == 1
    assert not ini.exists(), "成功消费 username/password 后凭据文件未删除"


def testPasswordIniKeptWhenConsumeFails(tmp_path):
    ini = _write_ini(tmp_path, "[bootstrap]\nusername=admin\npassword=Passw0rd!123\n")

    class BrokenModel:
        def list_users(self):
            return []

        def create_user(self, **kwargs):
            raise RuntimeError("db temporarily unavailable")

    assert bootstrap_user.consume_bootstrap_admin_file(ini_path=str(ini), user_model=BrokenModel()) == 0
    assert ini.exists(), "消费失败时不应删除凭据文件"


def testServerFacingFirstAccountRegisterAcceptsIniToken(tmp_path, monkeypatch):
    from tests.auth_headers import pinJwtSecret

    pinJwtSecret()
    ini = _write_ini(tmp_path, "[bootstrap]\ntoken=tok-f26-register\n")
    monkeypatch.setattr(bootstrap_user, "BOOTSTRAP_ADMIN_FILE", str(ini))
    monkeypatch.delenv("NEUROVA_BOOTSTRAP_ADMIN_TOKEN", raising=False)
    bootstrap_user.consume_bootstrap_admin_file(ini_path=str(ini))

    class FakeUserModel:
        def count_users(self):
            return 0

        def get_user_by_username(self, username):
            return None

        def get_user_by_email(self, email):
            return None

        def createUserWithBootstrapRole(self, **kwargs):
            return SimpleNamespace(id=1, username=kwargs["username"], role="admin", auth_version=1)

    class FakeVerificationModel:
        def check_register_rate_limit(self, ip):
            return {}

        def record_register_attempt(self, ip, success=True):
            return None

    monkeypatch.setattr(authEndpoint, "_user_model", FakeUserModel())
    monkeypatch.setattr(authEndpoint, "_verification_code_model", FakeVerificationModel())
    monkeypatch.setattr(authEndpoint, "_isServerFacingDeployment", lambda: True)
    monkeypatch.setattr(authEndpoint, "_serverBindHost", lambda: "0.0.0.0")

    request = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"),
                              state=SimpleNamespace(request_id="rid-f26"))
    body = authEndpoint.RegisterRequest(
        username="admin", password="Passw0rd!123", bootstrap_token="tok-f26-register",
    )
    result = asyncio.run(authEndpoint.register(request, body))

    assert result["code"] == 0
    assert result["data"]["username"] == "admin"
