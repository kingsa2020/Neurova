# -*- coding: utf-8 -*-
"""B9 + F-16：/api/v1/health/* 复用健康访问策略，且全量检查走 TTL 缓存 + singleflight。"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api.auth import get_current_user
from neurova.api.endpoints.health import router as health_router
from neurova.core.health_checker import HealthChecker


def _app(monkeypatch):
    from neurova.api.endpoints import health as healthMod

    checker = HealthChecker()
    monkeypatch.setattr(healthMod, "_get_health_checker", lambda: checker)
    app = FastAPI()
    app.include_router(health_router, prefix="/api/v1/health")
    app.dependency_overrides[get_current_user] = lambda: {
        "user_id": "admin", "username": "admin", "role": "admin", "neuser_id": "admin",
    }
    return app, checker


def _client(app, host):
    return TestClient(app, client=(host, 50000))


class TestHealthAccessPolicy:
    def testRemoteClientRejectedOnAllHealthEndpoints(self, monkeypatch):
        app, checker = _app(monkeypatch)
        checker.register("db", lambda: (True, "OK"))
        remote = _client(app, "203.0.113.9")

        assert remote.get("/api/v1/health").status_code == 403
        assert remote.get("/api/v1/health/checks").status_code == 403
        assert remote.get("/api/v1/health/checks/db").status_code == 403
        assert remote.get("/api/v1/health/report").status_code == 403
        assert remote.post("/api/v1/health/recover").status_code == 403
        assert remote.post("/api/v1/health/checks/db/run").status_code == 403

    def testLoopbackAllowedByDefault(self, monkeypatch):
        app, checker = _app(monkeypatch)
        checker.register("db", lambda: (True, "OK"))
        local = _client(app, "127.0.0.1")

        assert local.get("/api/v1/health").status_code == 200
        assert local.get("/api/v1/health/checks").status_code == 200
        assert local.get("/api/v1/health/report").status_code == 200

    def testTokenAndPublicModesMatchDetailedPolicy(self, monkeypatch):
        monkeypatch.setenv("NEUROVA_HEALTH_ACCESS", "token")
        monkeypatch.setenv("NEUROVA_HEALTH_TOKEN", "s3cret")
        app, checker = _app(monkeypatch)
        checker.register("db", lambda: (True, "OK"))
        remote = _client(app, "203.0.113.9")

        assert remote.get("/api/v1/health").status_code == 403
        ok = remote.get("/api/v1/health", headers={"x-health-token": "s3cret"})
        assert ok.status_code == 200, ok.text

        monkeypatch.setenv("NEUROVA_HEALTH_ACCESS", "public")
        assert remote.get("/api/v1/health/report").status_code == 200


class TestHealthRefreshCache:
    def testHealthAndReportShareTtlCache(self, monkeypatch):
        from neurova.api.endpoints import health as healthMod

        monkeypatch.setattr(healthMod, "HEALTH_REFRESH_TTL_SECONDS", 30.0)
        app, checker = _app(monkeypatch)
        calls = []
        checker.register("probe", lambda: (calls.append(1) or True, "OK"))
        local = _client(app, "127.0.0.1")

        assert local.get("/api/v1/health").status_code == 200
        assert local.get("/api/v1/health/report").status_code == 200
        assert local.get("/api/v1/health").status_code == 200
        assert len(calls) == 1, f"TTL 内重复触发全量检查：{len(calls)} 次"

    def testColdStartConcurrentRequestsCoalesceToOneRefresh(self, monkeypatch):
        from neurova.api.endpoints import health as healthMod

        monkeypatch.setattr(healthMod, "HEALTH_REFRESH_TTL_SECONDS", 30.0)
        app, checker = _app(monkeypatch)
        calls = []

        def slowProbe():
            time.sleep(0.15)
            calls.append(1)
            return True, "OK"

        checker.register("slow", slowProbe)

        def hit(_):
            with _client(app, "127.0.0.1") as client:
                return client.get("/api/v1/health").status_code

        with ThreadPoolExecutor(max_workers=5) as pool:
            statuses = list(pool.map(hit, range(5)))
        assert statuses == [200] * 5, statuses
        assert len(calls) == 1, f"并发冷启动未合并为一次刷新：{len(calls)} 次"

    def testChecksReadsCacheWithoutTriggeringRefresh(self, monkeypatch):
        app, checker = _app(monkeypatch)
        calls = []
        checker.register("probe", lambda: (calls.append(1) or True, "OK"))
        local = _client(app, "127.0.0.1")

        assert local.get("/api/v1/health/checks").status_code == 200
        assert calls == []
