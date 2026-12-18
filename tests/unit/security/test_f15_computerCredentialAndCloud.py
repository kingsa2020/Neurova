# -*- coding: utf-8 -*-
"""F-15：daemon 凭据禁止摘要直通（pass-the-hash），/computers/cloud 按属主+company_id 过滤。"""

from __future__ import annotations

import hashlib

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api.endpoints import computer_api
from neurova.collaboration.computer_manager import ComputerManager
from neurova.models.computer import ComputerEngine, ComputerKind

ALICE = {"user_id": "alice", "username": "alice", "role": "user"}
BOB = {"user_id": "bob", "username": "bob", "role": "user"}
ADMIN = {"user_id": "admin", "username": "admin", "role": "admin"}
BASE = "/api/v1/computers"


@pytest.fixture()
def computerEnv(tmp_path, monkeypatch):
    manager = ComputerManager(data_dir=str(tmp_path / "computers"))
    monkeypatch.setattr(computer_api, "get_computer_manager_singleton", lambda: manager)
    holder = {"user": dict(ALICE)}
    app = FastAPI()
    app.include_router(computer_api.router, prefix="/api/v1")
    app.dependency_overrides[computer_api.get_current_user] = lambda: holder["user"]
    with TestClient(app) as client:
        yield client, manager, holder


def _create(manager, owner, *, name="device", kind=ComputerKind.LOCAL, company_id=""):
    computer = manager.create_computer(
        name=name,
        owner_user_id=owner,
        kind=kind,
        engine=ComputerEngine.CLAUDE_CODE,
        company_id=company_id,
    )
    assert computer is not None
    return computer


def _pair(client, computer_id):
    ticket = client.post(f"{BASE}/{computer_id}/pair-token").json()["pair_token"]
    paired = client.post(f"{BASE}/{computer_id}/pair", json={
        "pair_token": ticket,
        "host_name": "host.local",
        "available_engines": ["claude"],
        "daemon_version": "1.0.0",
    })
    assert paired.status_code == 200, paired.text
    return paired.json()["daemon_token"]


class TestDaemonCredentialNoPassTheHash:
    def testStoredDigestIsNotAcceptedAsBearerToken(self, computerEnv):
        client, manager, _ = computerEnv
        computer = _create(manager, ALICE["user_id"])
        secret = _pair(client, computer.computer_id)
        storedDigest = hashlib.sha256(secret.encode("utf-8")).hexdigest()
        assert computer.daemon_token == storedDigest

        byDigestHeader = client.post(
            f"{BASE}/{computer.computer_id}/heartbeat",
            headers={"Authorization": f"Bearer {storedDigest}"},
        )
        assert byDigestHeader.status_code == 401, "存储摘要被当作 Bearer 放行（pass-the-hash）"
        byDigestQuery = client.post(
            f"{BASE}/{computer.computer_id}/heartbeat",
            params={"token": storedDigest},
        )
        assert byDigestQuery.status_code == 401, "存储摘要经 query 被当作令牌放行"

        bySecret = client.post(
            f"{BASE}/{computer.computer_id}/heartbeat",
            headers={"Authorization": f"Bearer {secret}"},
        )
        assert bySecret.status_code == 200, bySecret.text


class TestCloudComputerOwnership:
    def testCloudIsOwnerScopedAndHonorsCompanyId(self, computerEnv):
        client, manager, holder = computerEnv
        aliceCloud = _create(manager, ALICE["user_id"], name="alice-cloud",
                             kind=ComputerKind.CLOUD, company_id="org-1")

        holder["user"] = dict(ALICE)
        own = client.get(f"{BASE}/cloud", params={"company_id": "org-1"})
        assert own.status_code == 200 and own.json()["computer_id"] == aliceCloud.computer_id
        wrongCompany = client.get(f"{BASE}/cloud", params={"company_id": "org-2"})
        assert wrongCompany.status_code == 404, "company_id 参数被忽略，仍返回别家公司实例"

        holder["user"] = dict(BOB)
        foreign = client.get(f"{BASE}/cloud")
        assert foreign.status_code == 404, "非属主读取了他人 Cloud Computer"
        assert manager.get_cloud_computer(user_id=BOB["user_id"]) is None
        assert manager.get_cloud_computer(user_id=BOB["user_id"], company_id="org-1") is None

    def testCloudReturnsRequesterOwnNotFirstGlobal(self, computerEnv):
        client, manager, holder = computerEnv
        bobCloud = _create(manager, BOB["user_id"], name="bob-cloud",
                           kind=ComputerKind.CLOUD, company_id="org-b")
        aliceCloud = _create(manager, ALICE["user_id"], name="alice-cloud",
                             kind=ComputerKind.CLOUD, company_id="org-a")
        holder["user"] = dict(ALICE)
        r = client.get(f"{BASE}/cloud")
        assert r.status_code == 200, r.text
        assert r.json()["computer_id"] == aliceCloud.computer_id, (
            f"返回了全局首个 cloud（{bobCloud.computer_id}），不是请求者自己的")
