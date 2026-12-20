# -*- coding: utf-8 -*-
"""NEW-UI-1：AIGC 产物文件短时单文件 ticket 鉴权（web 媒体 URL 不再携带登录 JWT）。"""
from __future__ import annotations

import datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api import auth as auth_mod
from neurova.api.endpoints import generation as gen_ep
from neurova.llm.generators import task_ledger as ledger_mod
from neurova.llm.generators.task_ledger import GenerationTaskLedger, TaskRecord

pytestmark = pytest.mark.timeout(60)


@pytest.fixture()
def ticket_client(tmp_path, monkeypatch):
    app = FastAPI()
    app.include_router(gen_ep.router, prefix="/api/v1/generation")
    monkeypatch.setattr(gen_ep, "GENERATION_OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(gen_ep, "_GENERATION_OUTPUT_DIR", str(tmp_path))
    led = GenerationTaskLedger(path=str(tmp_path / "t.json"))
    monkeypatch.setattr(ledger_mod, "_ledger", led)
    art = tmp_path / "art.png"
    art.write_bytes(b"PNG")
    led.add(TaskRecord(kind="image", status="succeeded", local_path=str(art),
                       owner_user_id="u1"))
    payload = {"sub": "u1"}
    monkeypatch.setattr(auth_mod, "verify_access_token",
                        lambda tok: payload if tok == "good" else None)
    monkeypatch.setattr(auth_mod, "_user_identity",
                        lambda p: {"user_id": "u1", "username": "u1",
                                   "role": "user", "neuser_id": "u1"})
    return TestClient(app), led, tmp_path


class TestFileTicket:
    def testTicketEndpointRequiresAuth(self, ticket_client):
        client, _, _ = ticket_client
        resp = client.get("/api/v1/generation/files/art.png/ticket")
        assert resp.status_code == 401

    def testTicketServesSingleFileWithoutLoginJwtInUrl(self, ticket_client):
        client, _, _ = ticket_client
        issued = client.get(
            "/api/v1/generation/files/art.png/ticket",
            headers={"Authorization": "Bearer good"},
        )
        assert issued.status_code == 200, issued.text
        ticket = issued.json()["data"]["ticket"]
        assert ticket and ticket != "good"
        assert "access_token=" not in ticket

        served = client.get(f"/api/v1/generation/files/art.png?ticket={ticket}")
        assert served.status_code == 200
        assert served.content == b"PNG"

        other = client.get(f"/api/v1/generation/files/other.png?ticket={ticket}")
        assert other.status_code == 401

    def testTicketEndpointChecksOwner(self, ticket_client, monkeypatch):
        client, led, tmp = ticket_client
        priv = tmp / "priv.png"
        priv.write_bytes(b"X")
        led.add(TaskRecord(kind="image", status="succeeded", local_path=str(priv),
                           owner_user_id="someone-else"))
        resp = client.get(
            "/api/v1/generation/files/priv.png/ticket",
            headers={"Authorization": "Bearer good"},
        )
        assert resp.status_code == 403

    def testExpiredTicketRejected(self, ticket_client):
        client, _, _ = ticket_client
        expired = auth_mod.create_file_ticket(
            "art.png", {"user_id": "u1", "role": "user"},
            expires_delta=datetime.timedelta(seconds=-1),
        )
        resp = client.get(f"/api/v1/generation/files/art.png?ticket={expired}")
        assert resp.status_code == 401

    def testLegacyAccessTokenQueryRejected(self, ticket_client):
        client, _, _ = ticket_client
        resp = client.get("/api/v1/generation/files/art.png?access_token=good")
        assert resp.status_code == 401
        byHeader = client.get(
            "/api/v1/generation/files/art.png",
            headers={"Authorization": "Bearer good"},
        )
        assert byHeader.status_code == 200
