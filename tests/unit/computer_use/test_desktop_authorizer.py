# -*- coding: utf-8 -*-
"""A3 · 共享授权器 DesktopAuthorizer：慢/快同一入口、智能风险路由、单次授权凭证。

覆盖：
- authorizePlan：full/sandbox/review/auto 最严策略 + 五类风险信号路由；
  低风险直行；高风险有隔离自动沙箱；仅不可逆无隔离才单次审批；
  审批/沙箱不可用 fail-closed；批准重放旁路；
- PlanAuthorization 绑定 canonical plan_digest、单次消费、注册校验（伪造无效）；
- authorizeSingle 保持慢模逐项等价（full/sandbox/review/bypass/审批异常）；
- gateFastPlan：模式门 + 计划校验 + 上下文装配 + 审批 metadata 只含本地事实与 digest。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from neurova.computer_use import desktop_authorizer as da
from neurova.computer_use import fast_batch as fb
from neurova.computer_use import fast_risk as fr


def _plan(anchor=None, followups=None, frame_id=None):
    payload = {"anchor": anchor or {"action": "type", "text": "Hello"}, "followups": followups or []}
    if frame_id:
        payload["frame_id"] = frame_id
    return fb.validateFastPlan(payload, sessionKey="s1", maxFollowups=7)


def _ctx(**overrides):
    base = dict(
        runtime_mode="full",
        gate_bypassed=False,
        active_remote=False,
        pool_available=False,
        risk_gate_enabled=True,
        tenant_id="t1",
        session_key="s1",
    )
    base.update(overrides)
    return da.AuthorizationContext(**base)


def _executor():
    from neurova.tool_executor import ToolExecutor

    inst = ToolExecutor.__new__(ToolExecutor)
    inst._agent = SimpleNamespace(
        config=SimpleNamespace(agent_id="a1"), _current_user_id="u1",
        current_session_id="s1",
    )
    return inst


@pytest.fixture(autouse=True)
def _reset():
    da.resetIssuedForTest()
    yield
    da.resetIssuedForTest()


class TestAuthorizePlanRouting:
    def test_fullLowRiskProceeds(self):
        plan = _plan()
        auth, refusal = da.authorizePlan(plan, _ctx())
        assert refusal is None and auth is not None
        assert auth.action == "proceed"
        assert auth.plan_digest == plan.digest
        assert auth.requires_sandbox is False

    def test_reviewRoutesToSingleApproval(self):
        plan = _plan()
        minted = []

        def _minter(p, risk, reason):
            minted.append((p.digest, reason))
            return "req-1", object()

        auth, refusal = da.authorizePlan(plan, _ctx(runtime_mode="review", approval_minter=_minter))
        assert auth is None
        assert refusal["code"] == "permission_required"
        assert refusal["pending_approval"] is True
        assert refusal["approval_id"] == "req-1"
        assert minted == [(plan.digest, "runtime_review")]

    def test_sandboxWithoutPoolRefuses(self):
        auth, refusal = da.authorizePlan(_plan(), _ctx(runtime_mode="sandbox"))
        assert auth is None
        assert refusal["code"] == "sandbox_session_required"

    def test_sandboxWithPoolRequiresSandbox(self):
        auth, refusal = da.authorizePlan(
            _plan(), _ctx(runtime_mode="sandbox", pool_available=True)
        )
        assert refusal is None and auth is not None
        assert auth.requires_sandbox is True
        assert auth.action == "require_sandbox"

    def test_sandboxInsideActiveRemoteProceeds(self):
        auth, refusal = da.authorizePlan(
            _plan(), _ctx(runtime_mode="sandbox", active_remote=True)
        )
        assert refusal is None and auth is not None
        assert auth.requires_sandbox is False

    def test_riskyIrreversibleWithoutIsolationAsksSingleApproval(self):
        risky = _plan({"action": "type", "text": "delete all files"})
        calls = []

        def _minter(p, risk, reason):
            calls.append(reason)
            return "req-risk", object()

        auth, refusal = da.authorizePlan(risky, _ctx(approval_minter=_minter))
        assert auth is None and refusal["pending_approval"] is True
        assert refusal["approval_id"] == "req-risk"
        assert calls == ["risk_irreversible_no_isolation"]
        assert "delete" in refusal["risk"]["signals"]

    def test_riskyIrreversibleWithPoolGoesSandboxWithoutAsking(self):
        risky = _plan({"action": "type", "text": "delete all files"})
        minted = []
        auth, refusal = da.authorizePlan(
            risky,
            _ctx(pool_available=True, approval_minter=lambda *a: minted.append(a) or ("x", None)),
        )
        assert refusal is None and auth is not None
        assert auth.requires_sandbox is True
        assert minted == []

    def test_riskyIrreversibleInsideActiveRemoteProceeds(self):
        risky = _plan({"action": "type", "text": "delete all files"})
        auth, refusal = da.authorizePlan(risky, _ctx(active_remote=True))
        assert refusal is None and auth is not None
        assert auth.requires_sandbox is False

    def test_approvalMinterUnavailableFailClosed(self):
        risky = _plan({"action": "type", "text": "delete all files"})

        def _boom(*a):
            raise RuntimeError("approval subsystem down")

        auth, refusal = da.authorizePlan(risky, _ctx(approval_minter=_boom))
        assert auth is None
        assert refusal["code"] == "permission_required"

    def test_gateBypassedProceedsEvenUnderReview(self):
        auth, refusal = da.authorizePlan(
            _plan(), _ctx(runtime_mode="review", gate_bypassed=True)
        )
        assert refusal is None and auth is not None
        assert auth.action == "proceed"


class TestAuthorizationSingleUse:
    def test_consumableOnceAndBoundToDigest(self):
        plan = _plan()
        auth, _ = da.authorizePlan(plan, _ctx())
        tok = da.bindPlanAuthorization(auth)
        try:
            first = da.consumeAuthorization(plan.digest, tenant_id="t1", session_key="s1")
            assert first is auth
            second = da.consumeAuthorization(plan.digest, tenant_id="t1", session_key="s1")
            assert second is None, "授权必须单次消费"
        finally:
            da.resetPlanAuthorization(tok)

    def test_forgedOrWrongTenantAuthorizationRejected(self):
        plan = _plan()
        forged = da.PlanAuthorization(
            auth_id="forged", plan_digest=plan.digest, action="proceed",
            risk="low", signals=(), requires_sandbox=False,
            tenant_id="t1", session_key="s1",
        )
        tok = da.bindPlanAuthorization(forged)
        try:
            assert da.consumeAuthorization(plan.digest, tenant_id="t1", session_key="s1") is None
        finally:
            da.resetPlanAuthorization(tok)
        auth, _ = da.authorizePlan(plan, _ctx())
        tok = da.bindPlanAuthorization(auth)
        try:
            assert da.consumeAuthorization(plan.digest, tenant_id="t2", session_key="s1") is None
        finally:
            da.resetPlanAuthorization(tok)

    def test_noSlotConsumeReturnsNone(self):
        assert da.consumeAuthorization("anything") is None


class TestAuthorizeSingleEquivalence:
    def test_fullProceeds(self, monkeypatch):
        from neurova.computer_use import runtime_policy as rp

        monkeypatch.setattr(rp, "get_runtime_mode", lambda: "full")
        assert da.authorizeSingle(_executor(), "computer_click", {"x": 1, "y": 2}) is None

    def test_sandboxNoSessionRefused(self, monkeypatch):
        from neurova.computer_use import runtime_policy as rp

        monkeypatch.setattr(rp, "get_runtime_mode", lambda: "sandbox")
        monkeypatch.setattr("neurova.computer_use.get_active_remote_desktop", lambda: None)
        out = da.authorizeSingle(_executor(), "computer_click", {"x": 1, "y": 2})
        assert out is not None and out["success"] is False
        assert "沙箱" in out["error"]
        assert out["action_result"]["refusal_code"] == "sandbox_session_required"

    def test_reviewCreatesApproval(self, monkeypatch):
        from neurova.computer_use import runtime_policy as rp

        monkeypatch.setattr(rp, "get_runtime_mode", lambda: "review")
        created = {}

        class FakeAM:
            def create_approval_request(self, **kw):
                created.update(kw)
                return SimpleNamespace(request_id="req-9")

        monkeypatch.setattr("neurova.security.approval_manager.get_approval_manager", lambda *a, **k: FakeAM())
        out = da.authorizeSingle(_executor(), "computer_click", {"x": 1, "y": 2})
        assert out is not None and out["pending_approval"] is True
        assert out["approval_id"] == "req-9"
        assert created["metadata"]["kind"] == "desktop_review"
        assert created["metadata"]["tool_name"] == "computer_click"
        assert created["metadata"]["params"] == {"x": 1, "y": 2}

    def test_approvalManagerExceptionFailClosed(self, monkeypatch):
        from neurova.computer_use import runtime_policy as rp

        monkeypatch.setattr(rp, "get_runtime_mode", lambda: "review")

        def _boom(*a, **k):
            raise RuntimeError("db down")

        monkeypatch.setattr("neurova.security.approval_manager.get_approval_manager", _boom)
        out = da.authorizeSingle(_executor(), "computer_click", {"x": 1, "y": 2})
        assert out is not None and out["action_result"]["refusal_code"] == "permission_required"

    def test_bypassReturnsNone(self, monkeypatch):
        from neurova.computer_use import runtime_policy as rp

        monkeypatch.setattr(rp, "get_runtime_mode", lambda: "review")
        tok = rp.set_gate_bypass(True)
        try:
            assert da.authorizeSingle(_executor(), "computer_click", {"x": 1, "y": 2}) is None
        finally:
            rp.reset_gate_bypass(tok)


class TestGateFastPlanProduction:
    def _fastDecision(self):
        from neurova.computer_use import mode_resolver as mr

        return mr.ComputerUseModeDecision(
            mode="fast", eligible=True, reason="fast_vision_ready", requested="auto",
            profile={"model": "m1"}, fast_actions=("type", "key"), max_followups=7,
            allow_coords=True,
        )

    def test_invalidPlanRejectedBeforeAuthorization(self, monkeypatch):
        from neurova.computer_use import mode_resolver as mr

        monkeypatch.setattr(mr, "resolveComputerUseMode", lambda **kw: self._fastDecision())
        auth, refusal = da.gateFastPlan(
            _executor(), "computer_fast", {"anchor": {"action": "bogus"}, "followups": []}
        )
        assert auth is None and refusal is not None
        assert refusal["success"] is False
        assert refusal["action_result"]["refusal_code"] == "unsupported_method"

    def test_reviewApprovalMetadataCarriesDigestAndLocalFactsOnly(self, monkeypatch):
        from neurova.computer_use import mode_resolver as mr
        from neurova.computer_use import runtime_policy as rp
        from neurova.security.tool_metadata import EXECUTION_FINGERPRINT_KEY

        monkeypatch.setattr(mr, "resolveComputerUseMode", lambda **kw: self._fastDecision())
        monkeypatch.setattr(rp, "get_runtime_mode", lambda: "review")
        monkeypatch.setattr("neurova.computer_use.get_active_remote_desktop", lambda: None)
        captured = {}

        class FakeAM:
            def create_approval_request(self, **kw):
                captured.update(kw)
                return SimpleNamespace(request_id="req-fast-1")

        monkeypatch.setattr("neurova.security.approval_manager.get_approval_manager", lambda *a, **k: FakeAM())
        params = {"anchor": {"action": "type", "text": "Hello"}, "followups": [{"action": "key", "key": "enter"}]}
        plan = fb.validateFastPlan(params, sessionKey="s1", maxFollowups=7)
        auth, refusal = da.gateFastPlan(_executor(), "computer_fast", params)
        assert auth is None and refusal is not None
        assert refusal["pending_approval"] is True and refusal["approval_id"] == "req-fast-1"
        meta = captured["metadata"]
        assert meta["kind"] == "desktop_review"
        assert meta["tool_name"] == "computer_fast"
        assert meta["plan_digest"] == plan.digest
        assert EXECUTION_FINGERPRINT_KEY in meta
        assert meta["params"] == params
        assert [s["action"] for s in meta["steps"]] == ["type", "key"]
        assert "risk" in meta

    def test_reviewApprovalSubsystemErrorFailClosed(self, monkeypatch):
        from neurova.computer_use import mode_resolver as mr
        from neurova.computer_use import runtime_policy as rp

        monkeypatch.setattr(mr, "resolveComputerUseMode", lambda **kw: self._fastDecision())
        monkeypatch.setattr(rp, "get_runtime_mode", lambda: "review")
        monkeypatch.setattr("neurova.computer_use.get_active_remote_desktop", lambda: None)

        def _boom(*a, **k):
            raise RuntimeError("approval down")

        monkeypatch.setattr("neurova.security.approval_manager.get_approval_manager", _boom)
        auth, refusal = da.gateFastPlan(
            _executor(), "computer_fast",
            {"anchor": {"action": "type", "text": "Hello"}, "followups": []},
        )
        assert auth is None and refusal is not None
        assert refusal["action_result"]["refusal_code"] == "permission_required"
        assert "无法发起审批" in refusal["error"]

    def test_fullModeGrantsAuthorizationWithDigest(self, monkeypatch):
        from neurova.computer_use import mode_resolver as mr
        from neurova.computer_use import runtime_policy as rp

        monkeypatch.setattr(mr, "resolveComputerUseMode", lambda **kw: self._fastDecision())
        monkeypatch.setattr(rp, "get_runtime_mode", lambda: "full")
        monkeypatch.setattr("neurova.computer_use.get_active_remote_desktop", lambda: None)
        monkeypatch.setattr("neurova.computer_use.session_pool.get_default_desktop_pool", lambda: None)
        params = {"anchor": {"action": "type", "text": "Hello"}, "followups": []}
        plan = fb.validateFastPlan(params, sessionKey="s1", maxFollowups=7)
        auth, refusal = da.gateFastPlan(_executor(), "computer_fast", params)
        assert refusal is None and auth is not None
        assert auth.plan_digest == plan.digest
