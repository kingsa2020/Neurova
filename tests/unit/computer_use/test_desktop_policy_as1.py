# -*- coding: utf-8 -*-
"""AS-1 声明式桌面策略门红灯契约：11 个拒绝原因 + 清理/观察绕过 + 授权入口接线。"""
from __future__ import annotations

import json
from types import SimpleNamespace

from neurova.computer_use import desktop_policy as dp


def _click(**kw):
    params = {"x": 10, "y": 10}
    params.update(kw)
    return ("computer_click", params)


class TestPolicyReasons:
    def testInvalidPolicyFailsClosed(self):
        verdict = dp.evaluateDesktopPolicy(
            "computer_click", {"x": 1, "y": 2}, policy={"only_apps": "not-a-list"},
            foregroundTitle="Notepad",
        )
        assert verdict and verdict["reason"] == "invalid_policy"

    def testAppBlocked(self):
        verdict = dp.evaluateDesktopPolicy(
            "computer_type", {"text": "x"},
            policy={"blocked_apps": ["notepad"]}, foregroundTitle="无标题 - Notepad",
        )
        assert verdict and verdict["reason"] == "app_blocked"

    def testPrivateAppsAliasBlocks(self):
        verdict = dp.evaluateDesktopPolicy(
            "computer_type", {"text": "x"},
            policy={"private_apps": ["keepass"]}, foregroundTitle="KeePassXC",
        )
        assert verdict and verdict["reason"] == "app_blocked"

    def testOnlyAppsRejectsUnlisted(self):
        verdict = dp.evaluateDesktopPolicy(
            "computer_type", {"text": "x"},
            policy={"only_apps": ["calc"]}, foregroundTitle="无标题 - Notepad",
        )
        assert verdict and verdict["reason"] == "app_not_allowed"

    def testOnlyAppsAllowsListed(self):
        assert dp.evaluateDesktopPolicy(
            "computer_type", {"text": "x"},
            policy={"only_apps": ["notepad"]}, foregroundTitle="无标题 - Notepad",
        ) is None

    def testAppIdentityUnverifiableFailsClosed(self):
        verdict = dp.evaluateDesktopPolicy(
            "computer_type", {"text": "x"},
            policy={"only_apps": ["notepad"]}, foregroundTitle=None,
        )
        assert verdict and verdict["reason"] == "app_unverifiable"

    def testActionBlocked(self):
        verdict = dp.evaluateDesktopPolicy(
            "computer_paste", {"text": "x"},
            policy={"blocked_actions": ["paste"]}, foregroundTitle="Notepad",
        )
        assert verdict and verdict["reason"] == "action_blocked"

    def testBlockedRegionBlocksPoint(self):
        verdict = dp.evaluateDesktopPolicy(
            "computer_click", {"x": 50, "y": 50},
            policy={"blocked_regions": [[0, 0, 100, 100]]}, foregroundTitle="Notepad",
        )
        assert verdict and verdict["reason"] == "region_blocked"

    def testBlockedRegionAllowsOutsidePoint(self):
        assert dp.evaluateDesktopPolicy(
            "computer_click", {"x": 500, "y": 500},
            policy={"blocked_regions": [[0, 0, 100, 100]]}, foregroundTitle="Notepad",
        ) is None

    def testBlockedRegionUnverifiableWithoutGeometry(self):
        verdict = dp.evaluateDesktopPolicy(
            "computer_scroll", {"scroll_x": 0, "scroll_y": -3},
            policy={"blocked_regions": [[0, 0, 100, 100]]}, foregroundTitle="Notepad",
        )
        assert verdict and verdict["reason"] == "region_unverifiable"

    def testUrlHostBlocked(self):
        verdict = dp.evaluateDesktopPolicy(
            "browser_navigate", {"url": "https://evil.example/x"},
            policy={"open_url_hosts": ["example.com"]},
        )
        assert verdict and verdict["reason"] == "url_host_blocked"

    def testUrlHostAllowedAndSubdomain(self):
        policy = {"open_url_hosts": ["example.com"]}
        assert dp.evaluateDesktopPolicy(
            "browser_navigate", {"url": "https://docs.example.com/a"}, policy=policy
        ) is None

    def testUrlHostUnverifiable(self):
        verdict = dp.evaluateDesktopPolicy(
            "browser_navigate", {}, policy={"open_url_hosts": ["example.com"]}
        )
        assert verdict and verdict["reason"] == "url_host_unverifiable"

    def testPasswordManagerProtected(self):
        verdict = dp.evaluateDesktopPolicy(
            "computer_type", {"text": "x"},
            policy={"password_manager_protection": True}, foregroundTitle="KeePassXC",
        )
        assert verdict and verdict["reason"] == "password_manager_protected"

    def testPolicyChangedWhenExpectedVersionDiffers(self):
        verdict = dp.evaluateDesktopPolicy(
            "computer_click", {"x": 1, "y": 2}, policy={}, expectedVersion="not-current"
        )
        assert verdict and verdict["reason"] == "policy_changed"

    def testAllElevenReasonsCovered(self):
        assert len(dp.POLICY_REASONS) == 11
        assert dp.POLICY_REASONS >= {
            "invalid_policy", "app_blocked", "app_not_allowed", "app_unverifiable",
            "action_blocked", "region_blocked", "region_unverifiable",
            "url_host_blocked", "url_host_unverifiable", "password_manager_protected",
            "policy_changed",
        }


class TestPolicyBypass:
    def testObservationAndCleanupBypassPolicy(self):
        strict = {
            "only_apps": ["notepad"],
            "blocked_actions": ["pointer", "typing", "cleanup"],
            "blocked_regions": [[0, 0, 10, 10]],
        }
        assert dp.evaluateDesktopPolicy("computer_screenshot", {}, policy=strict) is None
        assert dp.evaluateDesktopPolicy("computer_remote_clear", {}, policy=strict) is None
        assert dp.evaluateDesktopPolicy("computer_remote_close", {}, policy=strict) is None
        assert dp.evaluateDesktopPolicy("computer_point_at", {}, policy=strict) is None


class TestPolicyConfig:
    def testEnvOverrideAndFingerprint(self, monkeypatch):
        raw = json.dumps({"blocked_actions": ["paste"]})
        monkeypatch.setenv(dp.POLICY_ENV, raw)
        policy = dp.loadPolicy()
        assert policy["blocked_actions"] == ["paste"]
        version = dp.policyFingerprint(policy)
        assert version and version == dp.policyFingerprint({"blocked_actions": ["paste"]})
        assert version != dp.policyFingerprint({"blocked_actions": ["click"]})

    def testPolicyConfigDefaultsToPasswordManagerProtection(self):
        from neurova.core.app_settings import ADVANCED_DEFAULTS

        policy = ADVANCED_DEFAULTS["computer_use_policy"]
        assert policy["password_manager_protection"] is True

    def testMalformedEnvPolicyInvalid(self, monkeypatch):
        monkeypatch.setenv(dp.POLICY_ENV, "{bad json")
        verdict = dp.evaluateDesktopPolicy("computer_click", {"x": 1, "y": 2})
        assert verdict and verdict["reason"] == "invalid_policy"


class TestPolicyAuthorizerWiring:
    def testAuthorizeSingleRefusesPolicyWithClosedContract(self, monkeypatch):
        from neurova.computer_use import desktop_authorizer as da
        from neurova.tool_executor import ToolExecutor

        monkeypatch.setenv(dp.POLICY_ENV, json.dumps({"blocked_actions": ["typing"]}))
        monkeypatch.setattr(
            "neurova.computer_use.user_activity.foregroundWindowTitle", lambda: "Notepad"
        )
        inst = ToolExecutor.__new__(ToolExecutor)
        out = da.authorizeSingle(inst, "computer_type", {"text": "x"})
        assert out is not None
        assert out["gate_refusal"] is True
        assert out["action_result"]["refusal_code"] == "policy_blocked"
        assert out["policy"]["reason"] == "action_blocked"

    def testAuthorizeSingleStillAllowsReadOnlyUnderStrictPolicy(self, monkeypatch):
        from neurova.computer_use import desktop_authorizer as da
        from neurova.tool_executor import ToolExecutor

        monkeypatch.setenv(dp.POLICY_ENV, json.dumps({
            "only_apps": ["notepad"], "blocked_actions": ["typing"],
        }))
        inst = ToolExecutor.__new__(ToolExecutor)
        assert da.authorizeSingle(inst, "computer_screenshot", {}) is None
