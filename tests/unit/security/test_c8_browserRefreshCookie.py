# -*- coding: utf-8 -*-
"""C8-B：浏览器续签凭据迁 HttpOnly Cookie（localStorage 不再存 token）。

浏览器请求带 `X-Neurova-Client: web`：
- 登录/注册/刷新响应体不再回传 refresh_token，而由 HttpOnly Cookie 承载；
- `/auth/refresh` 可只靠 Cookie 轮换续签，旧 Cookie 重放 401；
- `/auth/logout` 撤销 Cookie 中 refresh 并清除 Cookie；
- 非浏览器客户端（安卓/鸿蒙/旧接口）保持 JSON refresh_token 契约不变。
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api import auth as auth_mod
from neurova.api.endpoints import auth as AUTH
from neurova.auth.user_model import UserModel
from tests.auth_headers import pinJwtSecret

USERNAME = "browser-user"
PASSWORD = "Browser-Pw-123456"
COOKIE_NAME = "neurova_refresh_token"
WEB_HEADERS = {"X-Neurova-Client": "web"}


@pytest.fixture()
def browser_env(tmp_path, monkeypatch):
    pinJwtSecret()
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path))
    model = UserModel(db_path=str(tmp_path / "users.db"))
    monkeypatch.setattr(AUTH, "_user_model", model)
    monkeypatch.setattr(auth_mod, "_BLACKLIST_DB_PATH", str(tmp_path / "auth_blacklist.db"))
    model.create_user(
        username=USERNAME, password_hash=auth_mod.hash_password(PASSWORD), role="user"
    )
    app = FastAPI()
    app.include_router(AUTH.router, prefix="/api/v1/auth")
    with TestClient(app, raise_server_exceptions=False) as client:
        yield {"client": client, "model": model, "app": app}


def _login(env, *, browser=True, headers=None, username=USERNAME, password=PASSWORD):
    h = dict(WEB_HEADERS if browser else {})
    if headers:
        h.update(headers)
    resp = env["client"].post(
        "/api/v1/auth/login", json={"username": username, "password": password}, headers=h
    )
    assert resp.status_code == 200, resp.text
    return resp


def _cookieValue(resp) -> str:
    value = resp.cookies.get(COOKIE_NAME)
    if value:
        return value
    raw = resp.headers.get("set-cookie", "")
    for part in raw.split(";"):
        if part.strip().startswith(COOKIE_NAME + "="):
            return part.strip().split("=", 1)[1]
    raise AssertionError(f"响应未设置 {COOKIE_NAME}: {raw}")


class TestBrowserLoginCookie:
    def testBrowserLoginSetsHttpOnlyCookieAndOmitsRefreshToken(self, browser_env):
        resp = _login(browser_env)
        body = resp.json()
        assert body.get("access_token")
        assert body.get("refresh_token") == "", "浏览器响应体不得回传 refresh_token"
        raw = resp.headers.get("set-cookie", "").lower()
        assert COOKIE_NAME + "=" in raw
        assert "httponly" in raw
        assert "samesite=lax" in raw
        assert "path=/api/v1/auth" in raw

    def testNonBrowserLoginKeepsJsonRefreshToken(self, browser_env):
        resp = _login(browser_env, browser=False)
        body = resp.json()
        assert body.get("refresh_token"), "非浏览器客户端仍应拿到 JSON refresh_token"
        assert COOKIE_NAME not in resp.headers.get("set-cookie", "")

    def testTauriCrossSiteOriginGetsSameSiteNoneSecure(self, browser_env):
        resp = _login(browser_env, headers={"Origin": "http://tauri.localhost"})
        raw = resp.headers.get("set-cookie", "").lower()
        assert "samesite=none" in raw and "secure" in raw


class TestBrowserRefreshCookie:
    def testBrowserRefreshUsesCookieAndRotatesIt(self, browser_env):
        login = _login(browser_env)
        old_cookie = _cookieValue(login)
        refreshed = browser_env["client"].post(
            "/api/v1/auth/refresh", json={}, headers=WEB_HEADERS
        )
        assert refreshed.status_code == 200, refreshed.text
        body = refreshed.json()
        assert body.get("access_token")
        assert body.get("refresh_token") == ""
        new_cookie = _cookieValue(refreshed)
        assert new_cookie != old_cookie

        # 旧 Cookie 已轮换，重放必须 401（不带测试客户端 jar，手工带旧值）
        app = browser_env["app"]
        with TestClient(app) as fresh:
            replay = fresh.post(
                "/api/v1/auth/refresh",
                json={},
                headers={**WEB_HEADERS, "Cookie": f"{COOKIE_NAME}={old_cookie}"},
            )
            assert replay.status_code == 401

    def testCookieNotUsedWithoutBrowserHeader(self, browser_env):
        _login(browser_env)
        resp = browser_env["client"].post("/api/v1/auth/refresh", json={})
        assert resp.status_code == 401

    def testBrowserRefreshWithLegacyBodyTokenMigratesToCookie(self, browser_env):
        legacy = _login(browser_env, browser=False)
        legacy_refresh = legacy.json()["refresh_token"]
        # 浏览器带着旧 localStorage 里的 refresh_token 来续签：成功后只给 Cookie
        migrated = browser_env["client"].post(
            "/api/v1/auth/refresh",
            json={"refresh_token": legacy_refresh},
            headers=WEB_HEADERS,
        )
        assert migrated.status_code == 200, migrated.text
        assert migrated.json().get("refresh_token") == ""
        assert _cookieValue(migrated)

    def testBrowserLogoutRevokesCookieRefreshAndClearsCookie(self, browser_env):
        login = _login(browser_env)
        access = login.json()["access_token"]
        refresh_cookie = _cookieValue(login)
        logout = browser_env["client"].post(
            "/api/v1/auth/logout",
            headers={**WEB_HEADERS, "Authorization": f"Bearer {access}"},
        )
        assert logout.status_code == 200, logout.text
        raw = logout.headers.get("set-cookie", "").lower()
        assert COOKIE_NAME + "=" in raw and ("max-age=0" in raw or "expires=" in raw)

        app = browser_env["app"]
        with TestClient(app) as fresh:
            replay = fresh.post(
                "/api/v1/auth/refresh",
                json={},
                headers={**WEB_HEADERS, "Cookie": f"{COOKIE_NAME}={refresh_cookie}"},
            )
            assert replay.status_code == 401, "登出必须撤销 Cookie 中 refresh"


class TestBrowserClientCorsPreflight:
    def testPreflightAllowsBrowserClientHeader(self):
        from neurova.api import middleware as cors_middleware

        app = FastAPI()
        cors_middleware.setup_middleware(app)

        @app.post("/api/v1/auth/login")
        async def _login():  # pragma: no cover - 预检不会到达路由
            return {"ok": True}

        resp = TestClient(app).options(
            "/api/v1/auth/login",
            headers={
                "Origin": "http://localhost:8100",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type,x-neurova-client",
            },
        )
        assert resp.status_code == 200, resp.text
        assert resp.headers.get("access-control-allow-origin") == "http://localhost:8100"


class TestBrowserRegisterCookie:
    def testFirstSetupRegisterSetsCookieAndOmitsRefreshToken(self, tmp_path, monkeypatch):
        pinJwtSecret()
        monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path))
        monkeypatch.delenv("NEUROVA_HOST", raising=False)
        monkeypatch.delenv("NEUROVA_BOOTSTRAP_ADMIN_TOKEN", raising=False)
        model = UserModel(db_path=str(tmp_path / "users.db"))
        monkeypatch.setattr(AUTH, "_user_model", model)
        monkeypatch.setattr(auth_mod, "_BLACKLIST_DB_PATH", str(tmp_path / "auth_blacklist.db"))
        app = FastAPI()
        app.include_router(AUTH.router, prefix="/api/v1/auth")
        with TestClient(app, raise_server_exceptions=False) as client:
            resp = client.post(
                "/api/v1/auth/register",
                json={"username": "first-admin", "password": "First-Pw-123456"},
                headers=WEB_HEADERS,
            )
            assert resp.status_code == 200, resp.text
            data = resp.json()["data"]
            assert data.get("access_token")
            assert data.get("refresh_token") == ""
            assert _cookieValue(resp)


class TestBrowserTwoFactorCookie:
    def testTwoFactorVerifySetsCookieAndOmitsRefreshToken(self, tmp_path, monkeypatch):
        import base64
        import time

        from neurova.api.endpoints import auth_2fa as AUTH2
        from neurova.security import totp as TOTP

        pinJwtSecret()
        monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path))
        model = UserModel(db_path=str(tmp_path / "users.db"))
        monkeypatch.setattr(AUTH, "_user_model", model)
        monkeypatch.setattr(auth_mod, "_BLACKLIST_DB_PATH", str(tmp_path / "auth_blacklist.db"))
        model.create_user(
            username="totp-user", password_hash=auth_mod.hash_password(PASSWORD), role="user"
        )
        app = FastAPI()
        app.include_router(AUTH.router, prefix="/api/v1/auth")
        app.include_router(AUTH2.router, prefix="/api/v1/auth/2fa")

        def codeFor(secret: str) -> str:
            key = base64.b32decode(secret + "=" * (-len(secret) % 8))
            return TOTP.totpAt(key, time.time())

        with TestClient(app, raise_server_exceptions=False) as client:
            login = client.post(
                "/api/v1/auth/login", json={"username": "totp-user", "password": PASSWORD}
            )
            assert login.status_code == 200, login.text
            headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
            setup = client.post("/api/v1/auth/2fa/setup", headers=headers)
            assert setup.status_code == 200, setup.text
            secret = setup.json()["secret"]
            enabled = client.post(
                "/api/v1/auth/2fa/enable", json={"code": codeFor(secret)}, headers=headers
            )
            assert enabled.status_code == 200, enabled.text

            challenged = client.post(
                "/api/v1/auth/login",
                json={"username": "totp-user", "password": PASSWORD},
                headers=WEB_HEADERS,
            )
            assert challenged.status_code == 200, challenged.text
            challenge = challenged.json()["challenge_token"]
            verified = client.post(
                "/api/v1/auth/2fa/verify",
                json={"challenge_token": challenge, "code": codeFor(secret)},
                headers=WEB_HEADERS,
            )
            assert verified.status_code == 200, verified.text
            body = verified.json()
            assert body.get("access_token")
            assert body.get("refresh_token") == ""
            assert _cookieValue(verified)
