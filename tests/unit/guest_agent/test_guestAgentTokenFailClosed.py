# -*- coding: utf-8 -*-
"""guest_agent 无 token 拒绝启动 + 常量时间比较（审计 C2 / 原 Core F-01）。"""

from fastapi.testclient import TestClient
import pytest

from neurova.guest_agent.server import create_app


class _UiaStub:
    def list_windows(self, limit=50):
        return []


def test_create_app_without_token_refuses_start():
    with pytest.raises(RuntimeError, match="token"):
        create_app(manager=object(), uia_manager=_UiaStub(), token=None)


def test_explicit_unauthenticated_test_bypass_still_possible():
    app = create_app(manager=object(), uia_manager=_UiaStub(), token=None,
                     allowUnauthenticated=True)
    client = TestClient(app)
    resp = client.post("/action", json={"kind": "list_windows", "params": {}})
    assert resp.status_code == 200


def test_missing_or_wrong_token_is_401():
    app = create_app(manager=object(), uia_manager=_UiaStub(), token="s3cr3t")
    client = TestClient(app)
    for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "s3cr3t"}):
        resp = client.post("/action", json={"kind": "list_windows", "params": {}}, headers=headers)
        assert resp.status_code == 401, headers


def test_correct_token_is_accepted():
    app = create_app(manager=object(), uia_manager=_UiaStub(), token="s3cr3t")
    client = TestClient(app)
    resp = client.post(
        "/action",
        json={"kind": "list_windows", "params": {}},
        headers={"Authorization": "Bearer s3cr3t"},
    )
    assert resp.status_code == 200
