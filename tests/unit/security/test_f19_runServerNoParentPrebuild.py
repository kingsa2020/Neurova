# -*- coding: utf-8 -*-
"""F-19 残余：run_server 的 reload/workers 分支不得在父进程预装配 create_app（副作用重复）。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest


def _patchRunServer(monkeypatch):
    from neurova.api import app as app_module

    created = []
    seen = {}

    monkeypatch.setattr(app_module.config, "loadEnvFile", lambda *a, **k: True)
    monkeypatch.setattr(app_module.config, "clearProxyEnv", lambda: [])
    monkeypatch.setattr("neurova.core.server_bootstrap.bootstrapRuntimeServices", lambda: None)
    monkeypatch.setattr("neurova.core.port_guard.preflightPortAvailable", lambda h, p: None)

    def fakeCreateApp(**kwargs):
        created.append(kwargs)
        return SimpleNamespace(name="created-app")

    def fakeRun(*args, **kwargs):
        seen["args"] = args
        seen["kwargs"] = kwargs

    monkeypatch.setattr(app_module, "create_app", fakeCreateApp)
    monkeypatch.setattr(app_module.uvicorn, "run", fakeRun)
    return app_module, created, seen


@pytest.mark.parametrize("reloadFlag,workers", [(True, 1), (False, 2)])
def testReloadOrWorkersDoesNotPrebuildAppInParent(monkeypatch, reloadFlag, workers):
    app_module, created, seen = _patchRunServer(monkeypatch)

    app_module.run_server(host="0.0.0.0", port=19600, debug=True,
                          reload=reloadFlag, workers=workers)

    assert created == [], f"reload/workers 父进程仍预装配 create_app: {created}"
    assert seen["args"][0] == "neurova.api.app:_createAppFromEnv"
    assert seen["kwargs"].get("factory") is True


def testSingleProcessStillCreatesAppOnce(monkeypatch):
    app_module, created, seen = _patchRunServer(monkeypatch)

    app_module.run_server(host="127.0.0.1", port=19527, debug=False)

    assert len(created) == 1
    assert seen["args"][0] is not None
