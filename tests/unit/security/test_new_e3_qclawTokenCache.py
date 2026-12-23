# -*- coding: utf-8 -*-
"""NEW-E-3：QClaw token 缓存加锁与认证单次请求。"""
from __future__ import annotations

import threading
import time

from neurova.channels import qclaw as qclaw_mod
from neurova.channels import qclaw_service as service_mod


class _FakeService:
    def __init__(self):
        self.calls = []

    def verify_credentials(self, app_id, app_secret):
        self.calls.append("verify")
        return {"valid": True, "qclaw_user_id": "q1", "error": None}

    def get_access_token(self, app_id, app_secret):
        self.calls.append("token")
        return "tok"


def testAuthenticateUsesSingleTokenRequest(monkeypatch):
    fake = _FakeService()
    monkeypatch.setattr(qclaw_mod, "get_qclaw_service", lambda: fake)
    config = type("Cfg", (), {"app_id": "app1", "app_secret": "sec1"})()
    adapter = qclaw_mod.QClawAdapter(config)

    assert adapter.authenticate() is True
    assert fake.calls == ["token"], (
        "authenticate 不应再先 verify_credentials 再 get_access_token 两次认证请求: %r"
        % fake.calls
    )


def testTokenCacheConcurrentFetchCoalesces(monkeypatch):
    monkeypatch.setattr(service_mod, "QClawBindingModel", lambda *a, **k: object())
    svc = service_mod.QClawService(api_base="http://qclaw.invalid", token_endpoint="/api/v1/token")

    calls = []
    calls_lock = threading.Lock()

    class _Resp:
        status_code = 200

        def json(self):
            return {"common": {"code": 0}, "data": {"access_token": "tok", "expires_in": 7200}}

    def fakePost(*args, **kwargs):
        with calls_lock:
            calls.append(1)
        time.sleep(0.05)
        return _Resp()

    monkeypatch.setattr(service_mod.requests, "post", fakePost)

    results = []
    barrier = threading.Barrier(4)

    def worker():
        barrier.wait()
        results.append(svc.get_access_token("app-concurrent", "secret"))

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert results == ["tok"] * 4, results
    assert len(calls) == 1, (
        "并发首取同一 app_id 的 token 应合并为一次网关调用，实际 %d 次" % len(calls)
    )
