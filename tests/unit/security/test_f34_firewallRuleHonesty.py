# -*- coding: utf-8 -*-
"""F-34：firewall 规则 CRUD 对不支持/不存在规则显式 4xx；GET 合成规则时间戳稳定。"""
from __future__ import annotations

import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api.auth import get_current_user
from neurova.api.endpoints import firewall as FW
from neurova.core import firewall as FIRE

MOCK_USER = {"user_id": "u1", "username": "u1", "role": "admin"}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_FIREWALL_PATH", str(tmp_path / "firewall.json"))
    FIRE.reset_firewall()
    app = FastAPI()
    app.include_router(FW.router, prefix="/api/v1/firewall")
    app.dependency_overrides[get_current_user] = lambda: dict(MOCK_USER)
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    app.dependency_overrides.clear()
    FIRE.reset_firewall()


def _create(c, **overrides):
    body = {
        "name": "rule", "rule_type": "ip", "action": "block", "value": "1.2.3.4",
    }
    body.update(overrides)
    return c.post("/api/v1/firewall/rules", json=body)


def testCreateRejectsUnsupportedTypeAndPathAllow(client):
    r1 = _create(client, rule_type="bogus", action="block", value="x")
    assert r1.status_code == 400, f"未知 rule_type 仍回成功: {r1.text}"
    r2 = _create(client, rule_type="path", action="allow", value="/tmp/x")
    assert r2.status_code == 400, f"path+allow 不支持的组合仍回成功: {r2.text}"


def testUpdateMissingRuleReturns404(client):
    r = client.put("/api/v1/firewall/rules/ip_block_9.9.9.9", json={
        "name": "r", "rule_type": "ip", "action": "block", "value": "8.8.8.8",
    })
    assert r.status_code == 404, f"不存在的 old_value 仍回成功: {r.text}"


def testUpdateUnknownTypeOrActionReturns4xx(client):
    r1 = client.put("/api/v1/firewall/rules/bogus_block_x", json={
        "name": "r", "rule_type": "bogus", "action": "block", "value": "y",
    })
    assert r1.status_code == 400, r1.text
    r2 = client.put("/api/v1/firewall/rules/path_allow_/tmp/x", json={
        "name": "r", "rule_type": "path", "action": "allow", "value": "/tmp/y",
    })
    assert r2.status_code in (400, 404), r2.text


def testDeleteMissingRuleReturns404(client):
    r = client.delete("/api/v1/firewall/rules/ip_block_9.9.9.9")
    assert r.status_code == 404, f"删除不存在规则仍谎报 deleted: {r.text}"


def testGetRuleTimestampsAreStableAcrossCalls(client):
    first = client.get("/api/v1/firewall/rules").json()
    time.sleep(0.05)
    second = client.get("/api/v1/firewall/rules").json()
    firstById = {x["rule_id"]: x for x in first}
    secondById = {x["rule_id"]: x for x in second}
    assert firstById.keys() == secondById.keys()
    for rule_id, rule in firstById.items():
        other = secondById[rule_id]
        assert rule["created_at"] == other["created_at"], f"{rule_id} created_at 每次 GET 变化"
        assert rule["updated_at"] == other["updated_at"], f"{rule_id} updated_at 每次 GET 变化"


def testCreatedRuleTimestampsMatchReadBack(client):
    r = _create(client)
    assert r.status_code == 200, r.text
    created = r.json()
    rules = client.get("/api/v1/firewall/rules").json()
    stored = next(x for x in rules if x["rule_id"] == "ip_block_1.2.3.4")
    assert stored["created_at"] == created["created_at"]
    assert stored["updated_at"] == created["updated_at"]
