# -*- coding: utf-8 -*-
"""M-06 + N-16-02：元认知台账端点属主门与预测账严格登录门。

根因（改前实证）：metacognition_api 全量端点为裸 router + get_current_user_or_default，
匿名回落 default 用户、任意登录用户均可读/写任意 agent 的元认知台账（且写满会
按 per-agent 上限把真实记录挤出）；predictions 三个 admin 端点用 or_default 在
函数体内自检 admin，匿名身份与依赖口径不一致。
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.cognitive_layers.meta_cognition_layer.ledger import (
    get_meta_ledger,
    reset_meta_ledger,
)
from neurova.cognitive_layers.meta_cognition_layer.self_model import reset_self_model_engine
from tests.auth_headers import bearerHeaders

VICTIM = "victim-agent"
PREFIX = "/api/v1/metacognition"


@pytest.fixture
def app(monkeypatch, tmp_path):
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path / "data"))
    reset_meta_ledger()
    reset_self_model_engine()
    monkeypatch.setattr(
        "neurova.api.agent_access.agentOwnerById",
        lambda agentId: "owner-1" if agentId == VICTIM else None,
    )
    from neurova.api.endpoints import metacognition_api

    app = FastAPI()
    app.include_router(metacognition_api.router, prefix=PREFIX)
    yield app
    reset_meta_ledger()
    reset_self_model_engine()


class TestMetacognitionOwnershipGate:
    def testAnonymousRejected401(self, app):
        client = TestClient(app)
        assert client.get(f"{PREFIX}/{VICTIM}/metacognition").status_code == 401
        assert client.post(
            f"{PREFIX}/{VICTIM}/metacognition", json={"content": "伪造"}
        ).status_code == 401
        assert client.post(f"{PREFIX}/{VICTIM}/metacognition/reflect").status_code == 401
        for suffix in ("stats", "state", "lessons", "history"):
            assert client.get(f"{PREFIX}/{VICTIM}/metacognition/{suffix}").status_code == 401

    def testNonOwnerRejected403(self, app):
        client = TestClient(app, headers=bearerHeaders("intruder"))
        assert client.post(
            f"{PREFIX}/{VICTIM}/metacognition", json={"content": "伪造"}
        ).status_code == 403
        assert client.get(f"{PREFIX}/{VICTIM}/metacognition").status_code == 403
        assert client.get(f"{PREFIX}/{VICTIM}/metacognition/stats").status_code == 403
        assert client.post(f"{PREFIX}/{VICTIM}/metacognition/reflect").status_code == 403
        stored = get_meta_ledger(VICTIM).list_records(
            agent_id=VICTIM, page=1, size=50, kind="thought"
        )
        assert stored["items"] == [], "非属主写入不得落库"

    def testOwnerAllowedAndLedgerWritable(self, app):
        client = TestClient(app, headers=bearerHeaders("owner-1"))
        created = client.post(
            f"{PREFIX}/{VICTIM}/metacognition",
            json={"type": "strategy", "content": "属主写入", "confidence": 0.8},
        )
        assert created.status_code == 200, created.text
        listing = client.get(f"{PREFIX}/{VICTIM}/metacognition")
        assert listing.status_code == 200
        assert listing.json()["data"]["total"] == 1
        for suffix in ("stats", "state", "lessons", "history"):
            assert client.get(f"{PREFIX}/{VICTIM}/metacognition/{suffix}").status_code == 200
        asserted = client.post(f"{PREFIX}/{VICTIM}/metacognition/reflect")
        assert asserted.status_code == 200, asserted.text


class TestPredictionAdminStrictGate:
    @pytest.mark.parametrize("suffix", [
        "predictions",
        "predictions/journal",
        "predictions/selftrace",
    ])
    def testAnonymous401AndNonAdmin403AndAdmin200(self, app, suffix):
        anonymous = TestClient(app)
        assert anonymous.get(f"{PREFIX}/{VICTIM}/metacognition/{suffix}").status_code == 401

        user = TestClient(app, headers=bearerHeaders("ordinary"))
        assert user.get(f"{PREFIX}/{VICTIM}/metacognition/{suffix}").status_code == 403

        admin = TestClient(app, headers=bearerHeaders("root", role="admin"))
        resp = admin.get(f"{PREFIX}/{VICTIM}/metacognition/{suffix}")
        assert resp.status_code == 200, resp.text
