# -*- coding: utf-8 -*-
"""C11 剩余：run_server 丢参/重装配与多进程状态回退。

根因（2026-12-17 审计 C11 / F-19/F-29）：
- run_server 先 create_app(host,port,debug) 却丢弃返回值，再让 uvicorn 以
  "neurova.api.app:create_app" 无参 factory 创建；workers>1/reload 子进程重新
  import 后 create_app() 回退默认 127.0.0.1:9527（配置的 host/port/debug 全丢）；
- run_server 入口未按 AGENTS §0 清理宿主代理变量。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest


def testSingleProcessRunServerPassesCreatedApp(monkeypatch):
    from neurova.api import app as app_module

    seen = {}
    sentinel_app = SimpleNamespace(name="created-app")

    monkeypatch.setattr(app_module.config, "loadEnvFile", lambda *a, **k: True)
    monkeypatch.setattr(app_module.config, "clearProxyEnv", lambda: [])
    monkeypatch.setattr("neurova.core.server_bootstrap.bootstrapRuntimeServices", lambda: None)
    monkeypatch.setattr("neurova.core.port_guard.preflightPortAvailable", lambda h, p: None)
    monkeypatch.setattr(app_module, "create_app", lambda **kw: sentinel_app)

    def fakeRun(*args, **kwargs):
        seen["args"] = args
        seen["kwargs"] = kwargs

    monkeypatch.setattr(app_module.uvicorn, "run", fakeRun)

    app_module.run_server(host="127.0.0.1", port=19527, debug=False)

    assert seen["args"] and seen["args"][0] is sentinel_app, (
        f"单进程启动未复用已创建的 app 对象（又按 import string 重装配）：{seen['args']}")
    assert seen["kwargs"]["host"] == "127.0.0.1" and seen["kwargs"]["port"] == 19527
    assert "proxy_headers" in seen["kwargs"] and "forwarded_allow_ips" in seen["kwargs"]


def testMultiWorkerUsesEnvAwareFactory(monkeypatch):
    from neurova.api import app as app_module

    seen = {}
    created = {}

    def fakeCreateApp(**kwargs):
        created.update(kwargs)
        return SimpleNamespace(name="env-app")

    monkeypatch.setattr(app_module.config, "loadEnvFile", lambda *a, **k: True)
    monkeypatch.setattr(app_module.config, "clearProxyEnv", lambda: [])
    monkeypatch.setattr("neurova.core.server_bootstrap.bootstrapRuntimeServices", lambda: None)
    monkeypatch.setattr("neurova.core.port_guard.preflightPortAvailable", lambda h, p: None)
    monkeypatch.setattr(app_module, "create_app", fakeCreateApp)

    def fakeRun(*args, **kwargs):
        seen["args"] = args
        seen["kwargs"] = kwargs

    monkeypatch.setattr(app_module.uvicorn, "run", fakeRun)

    app_module.run_server(host="0.0.0.0", port=19600, debug=True, workers=2)

    assert seen["args"][0] == "neurova.api.app:_createAppFromEnv", (
        f"多进程未使用环境感知 factory：{seen['args']}")
    assert seen["kwargs"].get("factory") is True
    assert seen["kwargs"].get("workers") == 2
    assert "proxy_headers" in seen["kwargs"] or "forwarded_allow_ips" in seen["kwargs"], (
        f"多进程启动丢了单源代理参数：{seen['kwargs']}")

    # 子进程 factory 经环境变量恢复配置的 host/port/debug
    monkeypatch.setenv("NEUROVA_HOST", "0.0.0.0")
    monkeypatch.setenv("NEUROVA_PORT", "19600")
    monkeypatch.setenv("NEUROVA_DEBUG", "1")
    app_module._createAppFromEnv()
    assert created.get("host") == "0.0.0.0"
    assert created.get("port") == 19600
    assert created.get("debug") is True


def testRunServerClearsProxyEnv(monkeypatch):
    from neurova.api import app as app_module

    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1,127.0.0.0/8,[::1],::1")
    monkeypatch.setattr(app_module.config, "loadEnvFile", lambda *a, **k: True)
    monkeypatch.setattr("neurova.core.server_bootstrap.bootstrapRuntimeServices", lambda: None)
    monkeypatch.setattr("neurova.core.port_guard.preflightPortAvailable", lambda h, p: None)
    monkeypatch.setattr(app_module, "create_app", lambda **kw: SimpleNamespace())
    monkeypatch.setattr(app_module.uvicorn, "run", lambda *a, **k: None)

    app_module.run_server(host="127.0.0.1", port=19527, debug=False)

    import os

    assert "HTTP_PROXY" not in os.environ and "http_proxy" not in os.environ
    assert "NO_PROXY" not in os.environ and "no_proxy" not in os.environ
