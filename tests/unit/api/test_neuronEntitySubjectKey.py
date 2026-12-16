# -*- coding: utf-8 -*-
"""V15：NEURON API 接受并可按 subject_key 读回显式实体映射。"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api import auth as authModule
from neurova.api.endpoints import neuron as neuronModule

BASE = "/api/neuron"
USER = {"user_id": "u-1", "username": "u1", "role": "user", "neuser_id": "u-1"}


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(
        "neurova.api.agent_access.agentOwnerById", lambda agent_id: "u-1"
    )
    app = FastAPI()
    app.include_router(neuronModule.router, prefix="/api")
    app.dependency_overrides[authModule.get_current_user] = lambda: dict(USER)
    neuronModule.reset_shared_graph()
    with TestClient(app) as c:
        yield c
    neuronModule.reset_shared_graph()


def testEntitySubjectKeyIsWritableAndFilterable(client):
    created = client.post(f"{BASE}/entities", json={
        "name": "订单", "entity_type": "concept",
        "subject_key": "tenant:subject-1",
    })
    assert created.status_code == 200, created.text
    assert created.json()["data"]["subject_key"] == "tenant:subject-1"

    client.post(f"{BASE}/entities", json={
        "name": "发票", "entity_type": "concept",
        "subject_key": "tenant:subject-2",
    })

    filtered = client.get(
        f"{BASE}/entities", params={"subject_key": "tenant:subject-1"}
    ).json()
    assert filtered["total"] == 1
    assert [row["name"] for row in filtered["data"]] == ["订单"]
