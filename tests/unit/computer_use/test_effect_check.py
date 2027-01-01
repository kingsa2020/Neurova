# -*- coding: utf-8 -*-
"""A5 · 动作后验证与诚实反馈：effect_check + 快批接入 + 未核实账本清账。

契约：
- 像素动作原 unverifiable + 前后帧：区域差分 True → partial + screenshot_diff；
  False → suspected_noop（无 evidence，retry=reobserve，勿重放提示）；
  None（缺帧/坏帧/不可比）→ 保持 unverifiable（不把 None 当 False）；
- 已有语义证据（UIA value_readback / window_change / remote delivery_ack）保持
  confirmed；自动语义佐证探针命中时按契约组合为 confirmed；
- 非像素动作（element/UIA/remote）保持现有证据，不强行加 diff；
- 快批每步走 checkStepEffect，结果 batch_effect/completion 取最弱档；
  未核实账本每步写一条最终档（带稳定 action_id），computer_verify(resolves) 可清。
"""
from __future__ import annotations

import asyncio
import base64
import io
from types import SimpleNamespace

import pytest
from PIL import Image

from neurova.computer_use import action_result as ar
from neurova.computer_use import desktop_authorizer as da
from neurova.computer_use import effect_check as ec
from neurova.computer_use import fast_batch as fb
from neurova.computer_use import frame_cache as fc
from neurova.computer_use import mode_resolver as mr
from neurova.computer_use import step_executor as se
from neurova.computer_use import verification_ledger


def _png(color=(255, 255, 255), size=(500, 500), box=None, boxColor=(255, 0, 0)) -> bytes:
    img = Image.new("RGB", size, color)
    if box is not None:
        left, top, width, height = box
        for x in range(left, min(left + width, size[0])):
            for y in range(top, min(top + height, size[1])):
                img.putpixel((x, y), boxColor)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _step(action="click", params=None, tool="computer_click", cls="pointer"):
    return fb.FastStep(
        index=0, role="anchor", action=action, tool=tool,
        params=dict(params or {}), action_class=cls, requires_frame=False,
    )


def _unverifiable(route="global_input", delivery="foreground"):
    return ar.build(route, "unverifiable", delivery=delivery, retry="reobserve")


class TestCheckStepEffectPixel:
    def test_changedRegionBecomesPartialWithScreenshotDiff(self):
        step = _step("click", {"x": 250, "y": 250})
        before = _png()
        after = _png(box=(230, 230, 60, 60))
        out = ec.checkStepEffect(step, before, after, _unverifiable(), (250, 250, 60, 60) and None)
        assert out["effect"] == "partial"
        assert out["evidence"] == ["screenshot_diff"]
        assert out["route"] == "global_input" and out["delivery"] == "foreground"

    def test_unchangedRegionBecomesSuspectedNoopWithoutEvidence(self):
        step = _step("click", {"x": 250, "y": 250})
        same = _png()
        out = ec.checkStepEffect(step, same, same, _unverifiable(), (100, 100, 100, 100))
        assert out["effect"] == "suspected_noop"
        assert "evidence" not in out
        assert out["retry"] == "reobserve"
        assert "重新观察" in ec.NO_CHANGE_HINT and "勿重放" in ec.NO_CHANGE_HINT

    def test_noneFramesKeepUnverifiable(self):
        step = _step("click", {"x": 250, "y": 250})
        bad = b"not-a-png"
        assert ec.checkStepEffect(step, None, _png(), _unverifiable(), None)["effect"] == "unverifiable"
        assert ec.checkStepEffect(step, _png(), None, _unverifiable(), None)["effect"] == "unverifiable"
        assert ec.checkStepEffect(step, bad, bad, _unverifiable(), None)["effect"] == "unverifiable"

    def test_existingSemanticConfirmedNotDowngraded(self):
        step = _step("type", {"text": "hi"}, tool="computer_type", cls="typing")
        confirmed = ar.build("uia", "confirmed", delivery="background",
                             evidence=["value_readback"])
        same = _png()
        out = ec.checkStepEffect(step, same, same, confirmed, None)
        assert out["effect"] == "confirmed"
        assert out["evidence"] == ["value_readback"]

    def test_semanticProbeCorroboratesUnverifiableToConfirmed(self):
        step = _step("type", {"text": "hello"}, tool="computer_type", cls="typing")
        before = _png()
        after = _png(box=(100, 100, 80, 80))
        calls = []

        def probe(s, base):
            calls.append(s.action)
            return ["value_readback"]

        out = ec.checkStepEffect(step, before, after, _unverifiable(), None, semanticProbe=probe)
        assert calls == ["type"]
        assert out["effect"] == "confirmed"
        assert "value_readback" in out["evidence"]
        assert "screenshot_diff" in out["evidence"]

    def test_semanticProbeConfirmedWithoutDiff(self):
        step = _step("type", {"text": "hello"}, tool="computer_type", cls="typing")
        same = _png()
        out = ec.checkStepEffect(
            step, same, same, _unverifiable(), None,
            semanticProbe=lambda s, b: ["value_readback"],
        )
        assert out["effect"] == "confirmed"
        assert out["evidence"] == ["value_readback"]

    def test_nonPixelStepNotForcedDiff(self):
        step = _step("click_element", {"index": 1}, tool="computer_click_element", cls="pointer")
        changed = _png(box=(0, 0, 100, 100))
        out = ec.checkStepEffect(step, _png(), changed, _unverifiable("uia", "background"), None)
        assert out["effect"] == "unverifiable"

    def test_refusedAndUnknownPreserved(self):
        step = _step("click", {"x": 1, "y": 1})
        refused = ar.refused("global_input", "stale_frame")
        assert ec.checkStepEffect(step, None, None, refused, None) == refused
        unknown = ar.build("global_input", "outcome_unknown", delivery="foreground")
        assert ec.checkStepEffect(step, None, None, unknown, None) == unknown


class TestTargetRegion:
    def test_clickPointUses300Window(self):
        region = ec.targetRegionForStep(_step("click", {"x": 100, "y": 100}))
        assert region == (0, 0, 250, 250) or region[2] == 300 and region[3] == 300

    def test_changeOutsideCoordRegionIsNoopButInsideIsPartial(self):
        step = _step("click", {"x": 100, "y": 100})
        region = ec.targetRegionForStep(step)
        assert region is not None
        # 变化在区域外（右下角）→ suspected_noop
        outside = _png(box=(420, 420, 60, 60))
        out_outside = ec.checkStepEffect(step, _png(), outside, _unverifiable(), region)
        assert out_outside["effect"] == "suspected_noop"
        # 区域内大块变化 → partial
        inside = _png(box=(60, 60, 60, 60))
        out_inside = ec.checkStepEffect(step, _png(), inside, _unverifiable(), region)
        assert out_inside["effect"] == "partial"

    def test_explicitRegionOverrides(self):
        step = _step("type", {"text": "x"}, tool="computer_type", cls="typing")
        changed_outside = _png(box=(300, 300, 120, 120))
        out = ec.checkStepEffect(step, _png(), changed_outside, _unverifiable(), (0, 0, 120, 120))
        assert out["effect"] == "suspected_noop"


class _FakeExec:
    _builtin_dispatch = {"computer_click": "_execute_computer_click"}

    def __init__(self, action_result_dict, calls=None):
        self._ar = action_result_dict
        self.calls = calls or []

    def _somSessionKey(self):
        return "s1"

    async def _execute_computer_click(self, params):
        self.calls.append(("click", dict(params)))
        return {"success": True, "action_result": dict(self._ar)}


def _decision():
    return mr.ComputerUseModeDecision(
        mode="fast", eligible=True, reason="fast_vision_ready", requested="auto",
        profile={"model": "m-text", "vision": False}, fast_actions=("click",),
        max_followups=7, allow_coords=True,
    )


def _bindAuth(plan):
    auth, refusal = da.authorizePlan(plan, da.AuthorizationContext(
        runtime_mode="full", tenant_id="t1", session_key="s1",
    ))
    assert refusal is None and auth is not None
    return da.bindPlanAuthorization(auth)


class TestFastBatchEffectIntegration:
    def _setup(self, monkeypatch, frames):
        from neurova.computer_use import user_activity

        monkeypatch.setenv("NEUROVA_CU_FAST_FRAMES", "on")
        monkeypatch.setenv("NEUROVA_CU_USER_PRESENCE", "off")
        monkeypatch.setattr("neurova.auth.user_group_model.currentUserTenantId", lambda: "t1")
        monkeypatch.setattr(user_activity, "lastInputAgeSeconds", lambda **kw: 999.0)
        monkeypatch.setattr(user_activity, "foregroundWindowTitle", lambda: "Idle")
        monkeypatch.setattr(fc, "settleSeconds", lambda: 0.0)
        seq = list(frames)

        def fakeCapture(scope, manager, *, source="", issue=False, screen_metadata=None, cache=True):
            png = seq.pop(0)
            return fc.putFrame(scope, png, source=source)

        monkeypatch.setattr(fc, "captureFrame", fakeCapture)
        da.resetIssuedForTest()
        verification_ledger.resetForTest()

    def test_changedFramesYieldPartialAndCompletionPartial(self, monkeypatch):
        self._setup(monkeypatch, [_png(), _png(box=(220, 220, 80, 80))])
        plan = fb.validateFastPlan(
            {"anchor": {"action": "click", "x": 100, "y": 100}, "frame_id": "f-1", "followups": []},
            frame_id_checker=lambda s, f: (True, ""), sessionKey="s1", maxFollowups=7,
        )
        tok = _bindAuth(plan)
        try:
            ex = _FakeExec(_unverifiable())
            out = asyncio.run(se.runFastPlan(
                ex, plan, decision=_decision(), tenantId="t1", sessionKey="s1"
            ))
        finally:
            da.resetPlanAuthorization(tok)
        assert out["success"] is True
        assert out["anchor"]["action_result"]["effect"] == "partial"
        assert out["anchor"]["action_result"]["evidence"] == ["screenshot_diff"]
        assert out["batch_effect"] == "partial"
        assert out["completion"] == "partial"
        assert out["needs_observation"] is True
        assert ex.calls == [("click", {"x": 100.0, "y": 100.0})]
        assert verification_ledger.count("t1", "s1") == 0, "partial 不应进未核实账本"

    def test_unchangedFramesYieldSuspectedNoopAndLedgerResolvable(self, monkeypatch):
        same = _png()
        self._setup(monkeypatch, [same, same])
        plan = fb.validateFastPlan(
            {"anchor": {"action": "click", "x": 100, "y": 100}, "frame_id": "f-1",
             "followups": [{"action": "wait", "condition": "changed"}]},
            frame_id_checker=lambda s, f: (True, ""), sessionKey="s1", maxFollowups=7,
        )
        tok = _bindAuth(plan)
        try:
            ex = _FakeExec(_unverifiable())
            out = asyncio.run(se.runFastPlan(
                ex, plan, decision=_decision(), tenantId="t1", sessionKey="s1"
            ))
        finally:
            da.resetPlanAuthorization(tok)
        assert out["success"] is False
        assert out["anchor"]["action_result"]["effect"] == "suspected_noop"
        assert "evidence" not in out["anchor"]["action_result"]
        assert out["stopped_at"] == 0
        assert out["stop_reason"] == "suspected_noop"
        assert out["followups"] == []
        assert len(ex.calls) == 1
        assert "重新观察" in out["next_hint"]
        entries = verification_ledger.listEntries("t1", "s1")
        assert len(entries) == 1
        assert entries[0]["effect"] == "suspected_noop"
        action_id = entries[0]["action_id"]
        assert action_id == f"{plan.digest[:12]}-0"
        assert verification_ledger.resolveActions("t1", "s1", [action_id]) == [action_id]
        assert verification_ledger.count("t1", "s1") == 0
