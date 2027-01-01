# -*- coding: utf-8 -*-
"""AS-2 受保护输入框（ProtectedEntry）红灯契约：原生证据门 + 记忆清除语义 + 审批旁路。"""
from __future__ import annotations

from neurova.computer_use import protected_entry as pe


class _FakeBackend:
    def __init__(self, evidence=None):
        self.evidence = evidence
        self.calls = 0

    def getFocusedEntry(self):
        self.calls += 1
        return self.evidence


def _protectedBackend():
    return _FakeBackend({"protected": True, "role": "edit", "name": "Password"})


class TestProtectedInputGate:
    def testProtectedFocusedControlBlocksTypePasteKey(self):
        backend = _protectedBackend()
        for tool, params in (
            ("computer_type", {"text": "pw"}),
            ("computer_paste", {"text": "pw"}),
            ("computer_key", {"key": "enter"}),
            ("computer_set_value", {"index": 1, "value": "pw"}),
        ):
            out = pe.checkProtectedEntry(
                tool, params, tenantId="t1", sessionKey="s1",
                backend=backend, now=1.0,
            )
            assert out and out["code"] == "protected_entry", (tool, out)

    def testObservationAllowedUnderProtectedFocus(self):
        backend = _protectedBackend()
        for tool in ("computer_screenshot", "computer_dom_snapshot", "computer_point_at"):
            assert pe.checkProtectedEntry(
                tool, {}, tenantId="t1", sessionKey="s1",
                backend=backend, now=1.0,
            ) is None

    def testRememberedProtectionSurvivesUnknownEvidence(self):
        tenant, session = "t1", "s2"
        pe.resetForTest()
        protected = _protectedBackend()
        assert pe.checkProtectedEntry(
            "computer_type", {"text": "x"}, tenantId=tenant, sessionKey=session,
            backend=protected, now=1.0,
        ) is not None
        unknown = _FakeBackend(None)
        assert pe.checkProtectedEntry(
            "computer_type", {"text": "x"}, tenantId=tenant, sessionKey=session,
            backend=unknown, now=2.0,
        ) is not None, "未知证据不得清除已记住的保护"

    def testFreshClearEvidenceUnlocks(self):
        tenant, session = "t1", "s3"
        pe.resetForTest()
        assert pe.checkProtectedEntry(
            "computer_type", {"text": "x"}, tenantId=tenant, sessionKey=session,
            backend=_protectedBackend(), now=1.0,
        ) is not None
        clear = _FakeBackend({"protected": False, "role": "edit", "name": "Search"})
        assert pe.checkProtectedEntry(
            "computer_type", {"text": "x"}, tenantId=tenant, sessionKey=session,
            backend=clear, now=2.0,
        ) is None
        assert pe.checkProtectedEntry(
            "computer_type", {"text": "x"}, tenantId=tenant, sessionKey=session,
            backend=_FakeBackend(None), now=3.0,
        ) is None, "更新 Clear 后保护应已解除"

    def testStaleClearEvidenceDoesNotUnlock(self):
        previous = {"protected": True, "observedAt": 10.0, "role": "edit", "name": "Password"}
        stale = {"protected": False, "observedAt": 5.0, "role": "edit", "name": "Search"}
        state = pe.resolveProtection(previous, stale, now=11.0)
        assert state and state.get("protected") is True

    def testExplicitApprovedReplayBypassesProtectedGate(self, monkeypatch):
        monkeypatch.setattr(
            "neurova.computer_use.runtime_policy.is_gate_bypassed", lambda: True
        )
        out = pe.checkProtectedEntry(
            "computer_type", {"text": "approved"}, tenantId="t1", sessionKey="s4",
            backend=_protectedBackend(), now=1.0,
        )
        assert out is None

    def testNonWindowsMissingEvidenceIsHonestGap(self):
        pe.resetForTest()
        out = pe.checkProtectedEntry(
            "computer_type", {"text": "x"}, tenantId="t1", sessionKey="s5",
            backend=_FakeBackend(None), now=1.0,
        )
        assert out is None, "无原生证据且未记住保护时不误拒"

    def testDeniedResultCarriesNonSecretEvidence(self):
        out = pe.checkProtectedEntry(
            "computer_type", {"text": "x"}, tenantId="t1", sessionKey="s6",
            backend=_protectedBackend(), now=1.0,
        )
        assert out["entry"]["role"] == "edit"
        assert "Password" in out["entry"]["name"]
        assert "text" not in out["entry"]
        assert out["message"]
