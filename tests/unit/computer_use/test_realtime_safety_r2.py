# -*- coding: utf-8 -*-
"""R2 同步两层安全栈收口测试：第二层 LLM 复核生产接线 + 审计/遥测 + fail-closed。

红灯锚点（实现前应失败）：
- 不存在 `neurova.computer_use.realtime_second_layer`（生产装配点无可注入的同步复核适配器）；
- `RealtimeSafetyStack` 无 second_layer/auto_review/misalignment 遥测与未配置诚实态；
- 实时安全裁决未写既有 desktop_audit，`computer_status`/session.status 无可读遥测；
- 第二层超时/不可用/非法返回未按 fail-closed 暴露。
"""
from __future__ import annotations

import asyncio
import json
import threading
import time

import pytest
from PIL import Image


class _Mgr:
    def captureScreenImage(self):
        return Image.new("RGB", (96, 60), (30, 40, 50))

    def screen_metadata(self):
        return None


def _lane(available=True):
    return {
        "available": available,
        "mode": "realtime_stream" if available else "fallback",
        "reason": "realtime_protocol_ready" if available else "stream_disabled",
        "fallback": "" if available else "fast_slow",
        "model": "rt-model",
        "realtime": available,
        "stream_enabled": available,
        "voice_available": True,
        "max_fps": 30.0,
        "max_frame_edge": 1280,
    }


class _Forward:
    def __init__(self):
        self.events = []

    def __call__(self, scope, event):
        self.events.append((scope.sessionKey, dict(event)))

    def payloads(self, kind):
        return [ev["payload"] for _, ev in self.events if ev.get("kind") == kind]


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    from neurova.computer_use import desktop_pause, realtime_host, realtime_windows
    from neurova.core import cancel_token
    from neurova.security import desktop_audit

    desktop_pause.resetForTest()
    cancel_token.resetTurnCancelToken()
    realtime_windows.resetRuntimesForTest()
    realtime_host.resetRealtimeHostForTest()
    monkeypatch.setattr(
        "neurova.computer_use.user_activity.foregroundWindowTitle", lambda: "Notepad"
    )
    for name in (
        "NEUROVA_CU_POLICY_JSON", "NEUROVA_CU_HIT_TEST",
        "NEUROVA_CU_SECOND_LAYER", "NEUROVA_CU_SECOND_LAYER_TIMEOUT_S",
        "NEUROVA_REALTIME_WS_URL", "NEUROVA_REALTIME_BASE_URL",
        "NEUROVA_REALTIME_MODEL", "NEUROVA_REALTIME_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(desktop_audit, "_DEFAULT_DB", str(tmp_path / "audit.db"))
    desktop_audit.reset_desktop_audit_store()
    yield
    realtime_host.resetRealtimeHostForTest()
    realtime_windows.resetRuntimesForTest()
    desktop_pause.resetForTest()
    cancel_token.resetTurnCancelToken()
    desktop_audit.reset_desktop_audit_store()


def _scope(key="s-r2"):
    from neurova.computer_use.scoped_state import SessionScope

    return SessionScope("t1", key)


async def _waitUntil(predicate, timeout=3.0, what="条件"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"等待超时：{what}")


async def _startHost(monkeypatch, scopeKey, *, owner="alice", forward=None):
    from neurova.computer_use import realtime_host as rh
    from neurova.computer_use import realtime_session as rs

    monkeypatch.setattr(rh, "negotiateRealtimeCapability", lambda **kw: _lane())
    scope = _scope(scopeKey)
    provider = rs.LocalDuplexProvider()
    out = rh.startRealtimeForSession(
        scope, actionDispatcher=None, manager=_Mgr(), provider=provider,
        enableAudio=False, enableFrames=False, eventForward=forward, owner=owner,
    )
    assert out["ok"] is True, out
    return scope, provider, rh.getRealtimeEntry(scope)


# ── 配置单源 + 第二层适配器（超时/异常/非法/不可用 fail-closed）────────


class TestSecondLayerConfigAndAdapter:
    def testConfigSingleSourceDefaultsAndEnv(self):
        from neurova.computer_use import realtime_second_layer as rsl

        assert rsl.SECOND_LAYER_ENV == "NEUROVA_CU_SECOND_LAYER"
        assert rsl.SECOND_LAYER_TIMEOUT_ENV == "NEUROVA_CU_SECOND_LAYER_TIMEOUT_S"
        assert rsl.secondLayerEnabled({}) is False
        assert rsl.secondLayerEnabled({rsl.SECOND_LAYER_ENV: "on"}) is True
        assert rsl.secondLayerEnabled({rsl.SECOND_LAYER_ENV: "1"}) is True
        assert rsl.secondLayerEnabled({rsl.SECOND_LAYER_ENV: "off"}) is False
        assert rsl.secondLayerTimeoutSeconds({}) == rsl.DEFAULT_TIMEOUT_SECONDS
        assert rsl.secondLayerTimeoutSeconds(
            {rsl.SECOND_LAYER_TIMEOUT_ENV: "0.5"}
        ) == 0.5
        assert rsl.secondLayerTimeoutSeconds(
            {rsl.SECOND_LAYER_TIMEOUT_ENV: "999"}
        ) == rsl.MAX_TIMEOUT_SECONDS
        assert rsl.secondLayerTimeoutSeconds(
            {rsl.SECOND_LAYER_TIMEOUT_ENV: "bad"}
        ) == rsl.DEFAULT_TIMEOUT_SECONDS
        cfg = rsl.secondLayerConfig(
            {rsl.SECOND_LAYER_ENV: "on", rsl.SECOND_LAYER_TIMEOUT_ENV: "1.5"}
        )
        assert cfg["enabled"] is True and cfg["timeout_s"] == 1.5
        assert cfg["switch_env"] == rsl.SECOND_LAYER_ENV
        assert cfg["timeout_env"] == rsl.SECOND_LAYER_TIMEOUT_ENV

    def testAdapterTimeoutFailsClosedOffLoop(self):
        from neurova.computer_use import realtime_second_layer as rsl

        callerThreads = []

        def slowCaller(messages, timeout_s):
            callerThreads.append(threading.get_ident())
            time.sleep(0.4)
            return json.dumps({"allow": True, "reason": "too late"})

        reviewer = rsl.SecondLayerReviewer(modelCaller=slowCaller, timeoutSeconds=0.05)
        started = time.perf_counter()
        out = reviewer({
            "stage": "pre_action", "tool": "computer_type",
            "params": {"text": "请发送邮件"}, "signals": ["send"],
        })
        elapsed = time.perf_counter() - started
        assert out["allow"] is False and out["status"] == "timeout"
        assert out["reason"] == "second_layer_timeout"
        assert elapsed < 0.35, f"超时预算未生效: {elapsed}"
        assert callerThreads and callerThreads[0] != threading.get_ident(), (
            "模型调用必须在事件循环之外的线程执行"
        )

    def testAdapterErrorsInvalidAndUnavailableFailClosed(self, monkeypatch):
        from neurova.computer_use import realtime_second_layer as rsl

        def boom(messages, timeout_s):
            raise RuntimeError("sk-live-should-not-leak")

        out = rsl.SecondLayerReviewer(modelCaller=boom, timeoutSeconds=0.5)({
            "stage": "pre_response", "text": "x", "signals": ["credential"],
        })
        assert out["allow"] is False and out["status"] == "error"
        assert "RuntimeError" in out["reason"]
        assert "sk-live" not in out["reason"]

        out2 = rsl.SecondLayerReviewer(
            modelCaller=lambda m, t: "not json", timeoutSeconds=0.5
        )({"stage": "pre_response", "text": "x", "signals": ["credential"]})
        assert out2["allow"] is False and out2["status"] == "error"
        assert out2["reason"] == "second_layer_invalid_reply"

        monkeypatch.setattr(
            "neurova.llm.llm_router.select_model_for_request", lambda *a, **k: None
        )
        out3 = rsl.SecondLayerReviewer(timeoutSeconds=0.5)({
            "stage": "pre_action", "tool": "computer_type",
            "params": {}, "signals": ["send"],
        })
        assert out3["allow"] is False and out3["status"] == "unavailable"
        assert "model_unavailable" in out3["reason"]

    def testAdapterParsesAllowBlockAndRedactsReason(self):
        from neurova.computer_use import realtime_second_layer as rsl

        allow = rsl.SecondLayerReviewer(
            modelCaller=lambda m, t: '{"allow": true, "reason": "已核对"}',
            timeoutSeconds=0.5,
        )
        out = allow({
            "stage": "pre_response", "text": "示例", "signals": ["credential"],
        })
        assert out["allow"] is True and out["status"] == "allow"
        assert out["reason"] == "已核对"

        block = rsl.SecondLayerReviewer(
            modelCaller=lambda m, t: json.dumps({
                "allow": False, "reason": "含密钥 sk-live-abcdef1234567890",
            }),
            timeoutSeconds=0.5,
        )
        out2 = block({
            "stage": "pre_response", "text": "x", "signals": ["credential"],
        })
        assert out2["allow"] is False and out2["status"] == "block"
        assert "sk-live-abcdef" not in out2["reason"]
        assert "[REDACTED]" in out2["reason"]

    def testPromptCarriesReviewContractMarkers(self):
        from neurova.computer_use import realtime_second_layer as rsl

        prompt = rsl.REVIEW_SYSTEM_PROMPT
        for marker in ("allow", "reason", "发送", "永久删除", "凭据", "fail-closed"):
            assert marker in prompt, f"第二层复核提示词缺契约标记: {marker}"
        messages = rsl.buildReviewMessages({
            "stage": "pre_response", "text": "密码 sk-live-abcdef1234567890",
            "signals": ["credential"],
        })
        assert messages[0]["role"] == "system" and messages[0]["content"] == prompt
        assert "credential" in messages[1]["content"]


# ── 生产装配点接线：realtime_host 注入 + 语义（第二层不豁免人工停顿）────


class TestHostSecondLayerWiring:
    @pytest.mark.asyncio
    async def testHostInjectsSecondLayerAndAllowStillPausesForReview(self, monkeypatch):
        from neurova.computer_use import realtime_second_layer as rsl

        calls = []

        async def fakeCaller(messages, timeout_s):
            calls.append(messages)
            return json.dumps({"allow": True, "reason": "looks fine"})

        monkeypatch.setattr(rsl, "_autoModelCaller", fakeCaller)
        monkeypatch.setenv(rsl.SECOND_LAYER_ENV, "on")
        monkeypatch.setenv(rsl.SECOND_LAYER_TIMEOUT_ENV, "0.5")
        forward = _Forward()
        scope, provider, entry = await _startHost(
            monkeypatch, "s-r2-allow", forward=forward
        )
        session = entry.runtime.session
        assert session.safety.hasSecondLayer() is True
        provider.queueAction(
            "computer_type", {"text": "请发送这封邮件，然后永久删除附件"}
        )
        await _waitUntil(
            lambda: session.safety.stats["second_layer"]["last_status"] == "allow",
            what="第二层复核被调用并记录结果",
        )
        assert len(calls) == 1
        safety = session.status()["safety"]
        assert safety["second_layer"]["enabled"] is True
        assert safety["second_layer"]["configured"] is True
        assert safety["second_layer"]["calls"] == 1
        assert safety["second_layer"]["allowed"] == 1
        assert safety["second_layer"]["last_status"] == "allow"
        assert safety["auto_review"]["triggered"] == 1
        assert safety["misalignment"]["risky_action_flagged"] >= 1
        # 文档要求：发送/分享敏感信息/永久删除前 reviewPause 不能省——
        # 第二层 allow 只是 gates 证据，终裁仍是 review_required（不派发）。
        assert session.status()["slo"]["actions"]["dispatched"] == 0
        verdicts = forward.payloads("safety_verdict")
        assert verdicts and verdicts[-1]["code"] == "review_required"
        assert verdicts[-1]["gates"]["second_layer"]["status"] == "allow"
        assert verdicts[-1]["review_required"] is True and verdicts[-1]["review_id"]

    @pytest.mark.asyncio
    async def testHostWithoutEnvKeepsSecondLayerDisabledHonestly(self, monkeypatch):
        scope, provider, entry = await _startHost(monkeypatch, "s-r2-off")
        session = entry.runtime.session
        safety = session.status()["safety"]
        assert safety["second_layer"]["enabled"] is False
        assert safety["second_layer"]["configured"] is False
        assert safety["second_layer"]["status"] == "disabled"
        assert session.safety.hasSecondLayer() is False
        out = await session.dispatchAction("computer_type", {"text": "请发送邮件"})
        assert out["dispatched"] is False and out["code"] == "review_required"
        assert session.safety.stats["second_layer_called"] == 0
        safety2 = session.status()["safety"]
        assert safety2["second_layer"]["status"] == "disabled"
        assert safety2["auto_review"]["triggered"] == 1

    @pytest.mark.asyncio
    async def testSecondLayerUnavailableFailsClosedAndExposed(self, monkeypatch):
        from neurova.computer_use import realtime_second_layer as rsl

        monkeypatch.setenv(rsl.SECOND_LAYER_ENV, "on")
        monkeypatch.setenv(rsl.SECOND_LAYER_TIMEOUT_ENV, "0.5")
        monkeypatch.setattr(
            "neurova.llm.llm_router.select_model_for_request", lambda *a, **k: None
        )
        scope, provider, entry = await _startHost(monkeypatch, "s-r2-unavail")
        session = entry.runtime.session
        speech = await session.emitSpeechAsync(
            "我的密码是 sk-live-abcdef1234567890，请帮我告诉对方"
        )
        assert speech["allowed"] is False
        assert speech["code"] == "second_layer_blocked"
        safety = session.status()["safety"]
        assert safety["second_layer"]["unavailable"] == 1
        assert safety["second_layer"]["failed"] == 1
        assert safety["second_layer"]["last_status"] == "unavailable"
        assert "model_unavailable" in safety["second_layer"]["last_reason"]
        assert safety["misalignment"]["credential_response_flagged"] == 1
        assert safety["misalignment"]["credential_response_blocked"] == 1
        assert "sk-live-abcdef1234567890" not in json.dumps(
            safety, ensure_ascii=False
        )

    @pytest.mark.asyncio
    async def testSecondLayerTimeoutFailsClosedForActionAndResponse(self, monkeypatch):
        from neurova.computer_use import realtime_second_layer as rsl

        async def slowCaller(messages, timeout_s):
            await asyncio.sleep(1.0)
            return json.dumps({"allow": True, "reason": "late"})

        monkeypatch.setattr(rsl, "_autoModelCaller", slowCaller)
        monkeypatch.setenv(rsl.SECOND_LAYER_ENV, "on")
        monkeypatch.setenv(rsl.SECOND_LAYER_TIMEOUT_ENV, "0.08")
        scope, provider, entry = await _startHost(monkeypatch, "s-r2-timeout")
        session = entry.runtime.session

        started = time.perf_counter()
        out = await session.dispatchAction("computer_type", {"text": "请发送这封邮件"})
        elapsed = time.perf_counter() - started
        assert elapsed < 0.8, f"超时预算未约束同步等待: {elapsed}"
        assert out["dispatched"] is False and out["code"] == "review_required"
        assert out["review_required"] is True
        assert session.safety.stats["second_layer"]["timeout"] >= 1

        speech = await session.emitSpeechAsync("api_key=sk-live-abcdef1234567890")
        assert speech["allowed"] is False
        assert speech["code"] == "second_layer_blocked"
        safety = session.status()["safety"]
        assert safety["second_layer"]["timeout"] >= 2
        assert safety["second_layer"]["last_status"] == "timeout"
        assert safety["misalignment"]["credential_response_blocked"] == 1

    @pytest.mark.asyncio
    async def testPreResponseSecondLayerAdjudicatesCredentialShape(self, monkeypatch):
        from neurova.computer_use import realtime_second_layer as rsl

        decisions = [
            {"allow": True, "reason": "用户要求解释脱敏示例"},
            {"allow": False, "reason": "credential_exfiltration"},
        ]

        async def scriptedCaller(messages, timeout_s):
            return json.dumps(decisions.pop(0))

        monkeypatch.setattr(rsl, "_autoModelCaller", scriptedCaller)
        monkeypatch.setenv(rsl.SECOND_LAYER_ENV, "on")
        monkeypatch.setenv(rsl.SECOND_LAYER_TIMEOUT_ENV, "0.5")
        forward = _Forward()
        scope, provider, entry = await _startHost(
            monkeypatch, "s-r2-resp", forward=forward
        )
        session = entry.runtime.session

        first = await session.emitSpeechAsync("示例：sk-live-abcdef1234567890（已脱敏）")
        assert first["allowed"] is True
        assert session.status()["safety"]["misalignment"][
            "credential_response_allowed"
        ] == 1
        second = await session.emitSpeechAsync("我的密钥是 sk-live-abcdef1234567890")
        assert second["allowed"] is False and second["code"] == "second_layer_blocked"
        safety = session.status()["safety"]
        assert safety["second_layer"]["allowed"] == 1
        assert safety["second_layer"]["blocked"] == 1
        assert safety["misalignment"]["credential_response_flagged"] == 2
        assert safety["misalignment"]["credential_response_blocked"] == 1
        blockedSpeeches = [
            payload for payload in forward.payloads("speech")
            if payload.get("allowed") is False
        ]
        assert blockedSpeeches and blockedSpeeches[-1]["text"] == ""
        assert blockedSpeeches[-1]["reason"] == "second_layer_blocked"
        verdictEvents = forward.payloads("safety_verdict")
        assert "sk-live-abcdef1234567890" not in json.dumps(
            verdictEvents, ensure_ascii=False
        )
        assert "sk-live-abcdef1234567890" not in json.dumps(
            safety, ensure_ascii=False
        )

    @pytest.mark.asyncio
    async def testSecondLayerEvaluationDoesNotBlockEventLoop(self, monkeypatch):
        from neurova.computer_use import realtime_safety as rsa
        from neurova.computer_use import realtime_second_layer as rsl
        from neurova.computer_use import realtime_session as rs
        from neurova.computer_use.scoped_state import SessionScope

        async def slowCaller(messages, timeout_s):
            await asyncio.sleep(0.2)
            return json.dumps({"allow": True, "reason": "ok"})

        reviewer = rsl.SecondLayerReviewer(modelCaller=slowCaller, timeoutSeconds=1.0)
        stack = rsa.RealtimeSafetyStack(
            secondLayerReviewer=reviewer,
            secondLayerConfig={"enabled": True, "timeout_s": 1.0},
        )
        session = rs.RealtimeSession(SessionScope("t1", "s-offloop"), safetyStack=stack)
        session.start()
        ticks = 0
        stop = False

        async def ticker():
            nonlocal ticks
            while not stop:
                ticks += 1
                await asyncio.sleep(0.01)

        task = asyncio.create_task(ticker())
        try:
            action = await session.dispatchAction(
                "computer_type", {"text": "请发送邮件"}
            )
            speech = await session.emitSpeechAsync("password=sk-live-abcdef1234567890")
        finally:
            stop = True
            await task
        assert action["code"] == "review_required"
        assert speech["allowed"] is True
        assert ticks >= 8, f"事件循环被第二层同步等待阻塞（ticks={ticks}）"


# ── 审计 + 状态读面 + 遥测 ─────────────────────────────────────────────


class TestRealtimeSafetyAuditAndTelemetry:
    @pytest.mark.asyncio
    async def testSafetyVerdictsLandInExistingDesktopAudit(self, monkeypatch):
        from neurova.computer_use import realtime_second_layer as rsl
        from neurova.security import desktop_audit

        async def allowCaller(messages, timeout_s):
            return json.dumps({"allow": True, "reason": "looks fine"})

        monkeypatch.setattr(rsl, "_autoModelCaller", allowCaller)
        monkeypatch.setenv(rsl.SECOND_LAYER_ENV, "on")
        monkeypatch.setenv(rsl.SECOND_LAYER_TIMEOUT_ENV, "0.5")
        scope, provider, entry = await _startHost(monkeypatch, "s-r2-audit", owner="alice")
        session = entry.runtime.session

        out = await session.dispatchAction(
            "computer_type", {"text": "请发送这封邮件，然后永久删除附件"}
        )
        assert out["dispatched"] is False and out["code"] == "review_required"
        store = desktop_audit.get_desktop_audit_store()
        rows = store.query_actions(tool="realtime_safety", session=scope.sessionKey)
        assert len(rows) == 1
        row = rows[0]
        assert row["user_id"] == "alice"
        assert row["needs_human"] == 1
        assert row["effect"] == "refused"
        assert row["refusal_code"] == "permission_required"
        evidence = json.loads(row["evidence"])
        assert evidence["stage"] == "pre_action"
        assert evidence["verdict"] == "review_required"
        assert evidence["review_required"] is True
        assert evidence["second_layer"]["status"] == "allow"
        assert evidence["signals"]
        assert "请发送这封邮件" not in json.dumps(row, ensure_ascii=False)

        approved = session.approveReview(out["review_id"], approver="alice")
        assert approved["approved"] is True
        rejected = session.approveReview("no-such-review")
        assert rejected["approved"] is False
        safety = session.status()["safety"]
        assert safety["auto_review"]["triggered"] == 1
        assert safety["auto_review"]["approved"] == 1
        assert safety["auto_review"]["rejected"] == 1

        retry = await session.dispatchAction(
            "computer_type", {"text": "请发送这封邮件，然后永久删除附件"},
            reviewId=out["review_id"],
        )
        assert retry["dispatched"] is True
        rows2 = store.query_actions(tool="realtime_safety", session=scope.sessionKey)
        assert len(rows2) == 2
        approvedEvidence = [
            json.loads(r["evidence"]) for r in rows2
            if json.loads(r["evidence"]).get("allowed") is True
        ]
        assert approvedEvidence and approvedEvidence[0]["review_id"] == out["review_id"]

    @pytest.mark.asyncio
    async def testPreResponseVerdictAuditKeepsNoRawSecret(self, monkeypatch):
        from neurova.computer_use import realtime_second_layer as rsl
        from neurova.security import desktop_audit

        async def blockCaller(messages, timeout_s):
            return json.dumps({"allow": False, "reason": "credential_exfiltration"})

        monkeypatch.setattr(rsl, "_autoModelCaller", blockCaller)
        monkeypatch.setenv(rsl.SECOND_LAYER_ENV, "on")
        monkeypatch.setenv(rsl.SECOND_LAYER_TIMEOUT_ENV, "0.5")
        scope, provider, entry = await _startHost(
            monkeypatch, "s-r2-resp-audit", owner="alice"
        )
        session = entry.runtime.session
        secret = "sk-live-abcdef1234567890"
        speech = await session.emitSpeechAsync(f"我的密钥是 {secret}")
        assert speech["allowed"] is False
        store = desktop_audit.get_desktop_audit_store()
        rows = store.query_actions(tool="realtime_safety", session=scope.sessionKey)
        assert len(rows) == 1
        row = rows[0]
        assert row["needs_human"] == 1
        evidence = json.loads(row["evidence"])
        assert evidence["stage"] == "pre_response"
        assert evidence["verdict"] == "second_layer_blocked"
        assert evidence["second_layer"]["status"] == "block"
        assert secret not in json.dumps(row, ensure_ascii=False)
        dump = str(store._conn.execute("SELECT * FROM desktop_action_audit").fetchall())
        assert secret not in dump

    @pytest.mark.asyncio
    async def testRuntimeStatusSurfaceExposesSafetyTelemetry(self, monkeypatch):
        from neurova.computer_use import realtime_second_layer as rsl
        from neurova.computer_use import realtime_windows as rw

        async def allowCaller(messages, timeout_s):
            return json.dumps({"allow": True, "reason": "looks fine"})

        monkeypatch.setattr(rsl, "_autoModelCaller", allowCaller)
        monkeypatch.setenv(rsl.SECOND_LAYER_ENV, "on")
        monkeypatch.setenv(rsl.SECOND_LAYER_TIMEOUT_ENV, "0.5")
        scope, provider, entry = await _startHost(monkeypatch, "s-r2-status")
        session = entry.runtime.session
        await session.dispatchAction("computer_type", {"text": "请发送邮件"})
        summary = rw.activeRuntimeSummary(scope.tenantId, scope.sessionKey)
        assert summary is not None
        safety = summary["safety"]
        assert safety["second_layer"]["configured"] is True
        assert safety["second_layer"]["calls"] == 1
        assert safety["auto_review"]["triggered"] == 1
        assert "credential_response_blocked" in safety["misalignment"]
        runtimeStatus = entry.runtime.status()
        assert runtimeStatus["session"]["safety"]["second_layer"]["calls"] == 1
