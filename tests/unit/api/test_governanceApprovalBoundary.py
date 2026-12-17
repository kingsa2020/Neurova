"""C12：审批归属取服务端身份、属主自批限 desktop_review、铸造失败不静默成功。

根因：
- approve/reject 把 body.approved_by 直接写进审批记录与授权铸造，可伪造审计归属；
- 属主自批放宽按代码对所有 kind 生效，未限制在 desktop_review；
- profile_grant 铸造异常仅 warning，仍返回批准成功；
- 前端勾选白名单先写 prefix（命令首词）再批准，且 JSON 参数下抽到 `{`。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api.endpoints import governance as gov
from tests.auth_headers import overrideIdentity


def _request(metadata=None, user_id="alice"):
    return SimpleNamespace(
        request_id="req-c12",
        agent_id="ag-1",
        user_id=user_id,
        command="cat a.txt",
        status="pending",
        execution_consumer=None,
        metadata=metadata or {},
        approved_by=None,
        note=None,
    )


class _AM:
    def __init__(self, req):
        self.req = req
        self.approveCalls = []
        self.rejectCalls = []

    def get_request(self, rid):
        return self.req if rid == self.req.request_id else None

    def approve_request(self, request_id, approved_by="", note="", remember=None):
        self.approveCalls.append((request_id, approved_by, note, remember))
        self.req.status = "approved"
        return True

    def reject_request(self, request_id, rejected_by="", note=""):
        self.rejectCalls.append((request_id, rejected_by, note))
        self.req.status = "rejected"
        return True

    def get_execution_consumer(self, rid):
        return None

    def _record_execution_result(self, *a, **k):
        return None


def _client(monkeypatch, req, identity, am=None):
    am = am or _AM(req)
    monkeypatch.setattr(gov, "_get_approvals", lambda: am)
    monkeypatch.setattr(gov, "_pending_status", lambda: "pending")
    monkeypatch.setattr(gov, "reserveExecutionConsumer", lambda rid: "endpoint")
    app = FastAPI()
    app.include_router(gov.router, prefix="/v1/governance")
    overrideIdentity(app, identity)
    return TestClient(app), am


class TestApprovalAttributionUsesServerIdentity:
    def testApproveIgnoresForgedBodyApprovedBy(self, monkeypatch):
        req = _request()
        client, am = _client(
            monkeypatch, req,
            {"user_id": "real-1", "username": "real-name", "role": "admin"},
        )

        resp = client.post(
            "/v1/governance/approvals/req-c12/approve",
            json={"approved_by": "forged-approver", "note": "ok"},
        )

        assert resp.status_code == 200, resp.text
        assert am.approveCalls and am.approveCalls[0][1] == "real-name", (
            f"审计归属仍取自请求体: {am.approveCalls}"
        )

    def testRejectIgnoresForgedBodyApprovedBy(self, monkeypatch):
        req = _request()
        client, am = _client(
            monkeypatch, req,
            {"user_id": "real-1", "username": "real-name", "role": "admin"},
        )

        resp = client.post(
            "/v1/governance/approvals/req-c12/reject",
            json={"approved_by": "forged-approver", "note": "no"},
        )

        assert resp.status_code == 200, resp.text
        assert am.rejectCalls and am.rejectCalls[0][1] == "real-name", (
            f"拒绝归属仍取自请求体: {am.rejectCalls}"
        )

    def testProfileGrantMintsWithServerIdentity(self, monkeypatch):
        captured = {}

        def _fakeMint(metadata, approved_by=""):
            captured["approved_by"] = approved_by
            return True

        monkeypatch.setattr(
            "neurova.security.profile_grant.mint_from_approval", _fakeMint)
        req = _request(metadata={
            "kind": "profile_grant", "user_id": "alice", "profile": "p1",
        })
        client, _ = _client(
            monkeypatch, req,
            {"user_id": "real-1", "username": "real-name", "role": "admin"},
        )

        resp = client.post(
            "/v1/governance/approvals/req-c12/approve",
            json={"approved_by": "forged-approver"},
        )

        assert resp.status_code == 200, resp.text
        assert captured["approved_by"] == "real-name", captured
        assert resp.json()["data"].get("profile_grant_minted") is True


class TestOwnerSelfApprovalLimitedToDesktopReview:
    def testOwnerCannotSelfApproveOtherKinds(self, monkeypatch):
        for metadata in (
            {"kind": "sandbox_escalation", "tool_name": None},
            {"tool_name": None},
            {"kind": "profile_grant", "user_id": "alice", "profile": "p1"},
        ):
            req = _request(metadata=metadata, user_id="alice")
            client, am = _client(
                monkeypatch, req,
                {"user_id": "alice", "username": "alice", "role": "user"},
            )
            resp = client.post(
                "/v1/governance/approvals/req-c12/approve", json={}
            )
            assert resp.status_code == 403, (
                f"非 desktop_review 的属主自批未强制 admin: {metadata} -> {resp.status_code}"
            )
            assert am.approveCalls == []

    def testOwnerCanSelfApproveDesktopReview(self, monkeypatch):
        req = _request(
            metadata={"kind": "desktop_review", "tool_name": None}, user_id="alice"
        )
        client, am = _client(
            monkeypatch, req,
            {"user_id": "alice", "username": "alice", "role": "user"},
        )
        resp = client.post(
            "/v1/governance/approvals/req-c12/approve", json={}
        )
        assert resp.status_code == 200, resp.text
        assert len(am.approveCalls) == 1


class TestProfileGrantMintFailureIsHonest:
    def testMintFalseReturns5xxNotSuccess(self, monkeypatch):
        monkeypatch.setattr(
            "neurova.security.profile_grant.mint_from_approval",
            lambda metadata, approved_by="": False,
        )
        req = _request(metadata={
            "kind": "profile_grant", "user_id": "alice", "profile": "p1",
        })
        client, _ = _client(
            monkeypatch, req,
            {"user_id": "real-1", "username": "real-name", "role": "admin"},
        )
        resp = client.post(
            "/v1/governance/approvals/req-c12/approve", json={}
        )
        assert resp.status_code >= 500, (
            f"profile_grant 铸造失败仍回成功: {resp.status_code} {resp.text}"
        )
        assert "铸造失败" in resp.text or "profile" in resp.text

    def testMintExceptionReturns5xxNotSuccess(self, monkeypatch):
        def _boom(metadata, approved_by=""):
            raise RuntimeError("grant store down")

        monkeypatch.setattr(
            "neurova.security.profile_grant.mint_from_approval", _boom)
        req = _request(metadata={
            "kind": "profile_grant", "user_id": "alice", "profile": "p1",
        })
        client, _ = _client(
            monkeypatch, req,
            {"user_id": "real-1", "username": "real-name", "role": "admin"},
        )
        resp = client.post(
            "/v1/governance/approvals/req-c12/approve", json={}
        )
        assert resp.status_code >= 500, resp.text
        assert "grant store down" in resp.text or "铸造失败" in resp.text
