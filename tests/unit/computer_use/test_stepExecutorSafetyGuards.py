# -*- coding: utf-8 -*-
"""step_executor 安全控制失败可见性（审计第 3 条）：安全护栏 fail-closed。

缺陷实形：`_preStepStop` 读取取消令牌 / 暂停位 / 接管探测失败时 `except: pass`
并继续执行桌面动作；审计账本、状态护栏、断路器记账与 settle 等待失败也静默
`pass`。修复契约：
- 取消/暂停/接管任一座护栏不可判定时，拒绝执行任何剩余步骤（fail-closed），
  给出显式 stop_reason 并留 WARNING；不得当作“未触发”放行；
- 审计账本、任务状态护栏、断路器记账失败留 WARNING，不改变已执行的步骤结果；
- settle 等待失败留 DEBUG 并继续核验。
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..")))

from neurova.computer_use import action_result as ar
from neurova.computer_use import desktop_authorizer as da
from neurova.computer_use import desktop_pause
from neurova.computer_use import effect_check
from neurova.computer_use import fast_batch as fb
from neurova.computer_use import frame_cache as fc
from neurova.computer_use import mode_resolver as mr
from neurova.computer_use import step_executor as se
from neurova.computer_use import task_state
from neurova.computer_use import verification_ledger


class _FakeExec:
    _builtin_dispatch = {
        "computer_click": "_execute_computer_click",
        "computer_type": "_execute_computer_type",
    }

    def __init__(self):
        self.calls = []

    async def _execute_computer_click(self, params):
        self.calls.append(("click", dict(params)))
        return {
            "success": True,
            "action_result": ar.build(
                "global_input", "unverifiable", delivery="foreground", retry="reobserve"
            ),
        }

    async def _execute_computer_type(self, params):
        self.calls.append(("type", dict(params)))
        return {
            "success": True,
            "action_result": ar.build(
                "uia", "unverifiable", delivery="background", retry="reobserve"
            ),
        }


def _decision():
    return mr.ComputerUseModeDecision(
        mode="fast", eligible=True, reason="fast_vision_ready", requested="auto",
        profile={"model": "m-text", "vision": False}, fast_actions=("click",),
        max_followups=7, allow_coords=True,
    )


def _plan():
    return fb.validateFastPlan(
        {"anchor": {"action": "type", "text": "hi"}, "followups": []},
        frame_id_checker=lambda s, f: (True, ""),
        sessionKey="s1",
        maxFollowups=7,
    )


def _pixelPlan():
    return fb.validateFastPlan(
        {"anchor": {"action": "click", "x": 10, "y": 10}, "frame_id": "f-1", "followups": []},
        frame_id_checker=lambda s, f: (True, ""),
        sessionKey="s1",
        maxFollowups=7,
    )


def _bindAuth(plan):
    auth, refusal = da.authorizePlan(plan, da.AuthorizationContext(
        runtime_mode="full", tenant_id="t1", session_key="s1",
    ))
    assert refusal is None and auth is not None
    return da.bindPlanAuthorization(auth)


def _warnings(caplog, keyword):
    return [
        r for r in caplog.records
        if r.levelno >= logging.WARNING and keyword in r.getMessage()
    ]


@pytest.fixture()
def safetyEnv(monkeypatch):
    monkeypatch.setenv("NEUROVA_CU_EFFECT_CHECK", "off")
    monkeypatch.setenv("NEUROVA_CU_USER_PRESENCE", "off")
    monkeypatch.setattr("neurova.auth.user_group_model.currentUserTenantId", lambda: "t1")
    monkeypatch.setattr("neurova.computer_use.runtime_policy.get_runtime_mode", lambda: "full")
    monkeypatch.setattr("neurova.computer_use.get_active_remote_desktop", lambda: None)
    from neurova.computer_use import delivery_policy, user_activity
    from neurova.core import cancel_token

    monkeypatch.setattr(user_activity, "lastInputAgeSeconds", lambda **kw: 999.0)
    monkeypatch.setattr(user_activity, "foregroundWindowTitle", lambda: "Idle")
    monkeypatch.setattr(cancel_token, "getTurnCancelToken", lambda: None)
    monkeypatch.setattr(desktop_pause, "checkPaused", lambda *a, **k: False)
    monkeypatch.setattr(
        delivery_policy, "checkForegroundForTarget", lambda *a, **k: {"allowed": True}
    )
    da.resetIssuedForTest()
    verification_ledger.resetForTest()
    mr.resetCircuitForTest()
    yield
    da.resetIssuedForTest()
    verification_ledger.resetForTest()
    mr.resetCircuitForTest()


def _run(plan, executor):
    tok = _bindAuth(plan)
    try:
        return asyncio.run(se.runFastPlan(
            executor, plan, decision=_decision(), tenantId="t1", sessionKey="s1"
        ))
    finally:
        da.resetPlanAuthorization(tok)


def testCancelGuardFailureRefusesBeforeAnyAction(monkeypatch, safetyEnv, caplog):
    from neurova.core import cancel_token

    monkeypatch.setattr(
        cancel_token, "getTurnCancelToken",
        lambda: (_ for _ in ()).throw(RuntimeError("cancel store boom")),
    )
    ex = _FakeExec()
    with caplog.at_level(logging.WARNING, logger="neurova.computer_use.step_executor"):
        out = _run(_plan(), ex)

    assert ex.calls == [], f"取消令牌不可读时仍执行了桌面动作：{ex.calls}"
    assert out["stop_reason"] == "cancel_guard_error", out.get("stop_reason")
    assert out["success"] is False and out.get("executed_steps") == 0, out
    assert _warnings(caplog, "取消令牌"), "取消令牌读取失败无 WARNING"
    assert "拒绝" in out["next_hint"] or "停止" in out["next_hint"]


def testPauseGuardFailureRefusesBeforeAnyAction(monkeypatch, safetyEnv, caplog):
    monkeypatch.setattr(
        desktop_pause, "checkPaused",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("pause store boom")),
    )
    ex = _FakeExec()
    with caplog.at_level(logging.WARNING, logger="neurova.computer_use.step_executor"):
        out = _run(_plan(), ex)

    assert ex.calls == [], f"暂停位不可读时仍执行了桌面动作：{ex.calls}"
    assert out["stop_reason"] == "pause_guard_error", out.get("stop_reason")
    assert out["success"] is False and out.get("executed_steps") == 0, out
    assert _warnings(caplog, "暂停"), "暂停位读取失败无 WARNING"


def testTakeoverGuardFailureRefusesBeforeAnyAction(monkeypatch, safetyEnv, caplog):
    from neurova.computer_use import delivery_policy

    monkeypatch.setattr(
        delivery_policy, "checkForegroundForTarget",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("foreground boom")),
    )
    ex = _FakeExec()
    with caplog.at_level(logging.WARNING, logger="neurova.computer_use.step_executor"):
        out = _run(_plan(), ex)

    assert ex.calls == [], f"接管探测失败时仍执行了桌面动作：{ex.calls}"
    assert out["stop_reason"] == "user_control_guard_error", out.get("stop_reason")
    assert out["success"] is False and out.get("executed_steps") == 0, out
    assert _warnings(caplog, "接管"), "接管探测失败无 WARNING"


def testLedgerWriteFailureWarnsAndExecutionContinues(monkeypatch, safetyEnv, caplog):
    monkeypatch.setattr(
        verification_ledger, "record",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("ledger boom")),
    )
    ex = _FakeExec()
    with caplog.at_level(logging.WARNING, logger="neurova.computer_use.step_executor"):
        out = _run(_plan(), ex)

    assert len(ex.calls) == 1, "审计账本失败不得阻断已授权步骤执行"
    assert _warnings(caplog, "审计账本"), "审计账本写入失败被静默吞没，无 WARNING"
    assert out.get("stopped_at") is None


def testTaskStateFailureWarnsAndEnvelopeReturned(monkeypatch, safetyEnv, caplog):
    async def _boom(**kwargs):
        raise RuntimeError("state boom")

    monkeypatch.setattr(task_state, "attachTaskState", _boom)
    ex = _FakeExec()
    with caplog.at_level(logging.WARNING, logger="neurova.computer_use.step_executor"):
        out = _run(_plan(), ex)

    assert len(ex.calls) == 1
    assert out is not None and "anchor" in out
    assert _warnings(caplog, "状态护栏"), "状态护栏失败被静默吞没，无 WARNING"


def testBreakerFailureWarnsAndEnvelopeReturned(monkeypatch, safetyEnv, caplog):
    monkeypatch.setattr(
        mr, "recordFastOutcome",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("breaker boom")),
    )
    ex = _FakeExec()
    with caplog.at_level(logging.WARNING, logger="neurova.computer_use.step_executor"):
        out = _run(_plan(), ex)

    assert len(ex.calls) == 1
    assert out is not None and "anchor" in out
    assert _warnings(caplog, "断路器"), "断路器记账失败被静默吞没，无 WARNING"


def testSettleFailureLogsDebugAndContinues(monkeypatch, safetyEnv, caplog):
    monkeypatch.setenv("NEUROVA_CU_EFFECT_CHECK", "on")
    monkeypatch.setenv("NEUROVA_CU_FAST_FRAMES", "on")
    monkeypatch.setattr(fc, "settleSeconds", lambda: 0.0)
    monkeypatch.setattr(
        fc, "settleSeconds",
        lambda: (_ for _ in ()).throw(RuntimeError("settle boom")),
    )
    monkeypatch.setattr(fc, "captureFrame", lambda *a, **k: None)
    ex = _FakeExec()
    with caplog.at_level(logging.DEBUG, logger="neurova.computer_use.step_executor"):
        out = _run(_pixelPlan(), ex)

    assert len(ex.calls) == 1, "settle 等待失败不得阻断后续步骤"
    assert any(
        r.levelno <= logging.DEBUG and "settle" in r.getMessage()
        for r in caplog.records
    ), "settle 等待失败未留下 DEBUG 日志"
    assert out is not None and "anchor" in out