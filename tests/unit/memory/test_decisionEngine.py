# -*- coding: utf-8 -*-
"""HS-24 类型化微判决接口红灯/守卫测试。

覆盖：
1. askChoice/askScore/askBool 三类输出 type-safe 与确定性默认；
2. LLM adapter 走既有 llm_fn 并记 HS-16 账本（purpose=decision，默认不存原文）；
3. 超时/异常/畸形输出回落确定性默认并写审计（问题只记短哈希，不存原文）；
4. NeuJudge 特征模型 adapter（score/bool；choice 诚实回落）；
5. 按作用域缓存判决结果（跨作用域不串缓存、可清理）；
6. 默认 deterministic 灰度开关与非法模式回落。
"""
from __future__ import annotations

import json
import time

import pytest

SCOPE_A = ("agent-a", "tenant-a", "alice", "direct")
SCOPE_B = ("agent-b", "tenant-b", "bob", "direct")


@pytest.fixture(autouse=True)
def _isolateDecisionEnv(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_LLM_LEDGER_DB", str(tmp_path / "llm_ledger.db"))
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("NEUROVA_MEMORY_DECISION_ENGINE", raising=False)
    monkeypatch.delenv("NEUROVA_MEMORY_DECISION_TIMEOUT_MS", raising=False)
    monkeypatch.delenv("NEUROVA_MEMORY_DECISION_CACHE", raising=False)
    monkeypatch.delenv("NEUROVA_LLM_LEDGER", raising=False)
    monkeypatch.delenv("NEUROVA_LLM_LEDGER_FULL", raising=False)
    from neurova.cognitive_layers.memory_layer.decision_engine import clearDecisionCache
    from neurova.cognitive_layers.memory_layer.llm_request_ledger import (
        resetLlmRequestLedgerStore,
    )

    clearDecisionCache()
    resetLlmRequestLedgerStore()
    yield
    clearDecisionCache()
    resetLlmRequestLedgerStore()


@pytest.fixture
def captureAudit(monkeypatch):
    calls = []

    def fakeLog(*args, **kwargs):
        calls.append({"args": args, "kwargs": kwargs})
        return True

    monkeypatch.setattr("neurova.security.audit_logger.log_audit", fakeLog)
    return calls


class TestTypeSafeOutputsAndDeterministicPath:
    def testAskTypesAreSafeAndDeterministicIsDefault(self):
        from neurova.cognitive_layers.memory_layer.decision_engine import (
            askBool,
            askChoice,
            askScore,
            decisionEngineMode,
        )

        assert decisionEngineMode() == "deterministic"
        llmCalled = {"n": 0}

        def _llm(prompt):
            llmCalled["n"] += 1
            raise AssertionError("默认 deterministic 不应调用 llm_fn")

        choice = askChoice("选一个", ["A", "B"], scope=SCOPE_A, default="A", llmFn=_llm)
        assert isinstance(choice["value"], str) and choice["value"] == "A"
        assert choice["kind"] == "choice" and choice["adapter"] == "deterministic"
        assert choice["fallback"] is False

        score = askScore(
            "给分", scope=SCOPE_A, default=0.25, minValue=0.0, maxValue=1.0,
            deterministic=lambda: 0.8, llmFn=_llm,
        )
        assert isinstance(score["value"], float) and score["value"] == pytest.approx(0.8)
        assert score["kind"] == "score"

        boolean = askBool("是吗", scope=SCOPE_A, default=True, deterministic=lambda: False, llmFn=_llm)
        assert boolean["value"] is False and isinstance(boolean["value"], bool)
        assert boolean["kind"] == "bool"
        assert llmCalled["n"] == 0

    def testInvalidInputsRaiseAndDeterministicInvalidFallbacks(self):
        from neurova.cognitive_layers.memory_layer.decision_engine import (
            askBool,
            askChoice,
            askScore,
        )

        with pytest.raises(ValueError):
            askChoice("q", [], scope=SCOPE_A, default="A")
        with pytest.raises(ValueError):
            askChoice("q", ["A", "A"], scope=SCOPE_A, default="A")
        with pytest.raises(ValueError):
            askChoice("q", ["A", "B"], scope=SCOPE_A, default="C")
        with pytest.raises(ValueError):
            askScore("q", scope=SCOPE_A, default=2.0, minValue=0.0, maxValue=1.0)
        with pytest.raises(ValueError):
            askScore("q", scope=SCOPE_A, default=0.5, minValue=2.0, maxValue=1.0)
        with pytest.raises(ValueError):
            askBool("q", scope=SCOPE_A, default="yes")  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            askBool("q", scope=SCOPE_A, default=True, adapterMode="bogus")

        badChoice = askChoice(
            "q", ["A", "B"], scope=SCOPE_A, default="A", deterministic=lambda: "C",
        )
        assert badChoice["value"] == "A" and badChoice["fallback"] is False
        assert badChoice["reason"] == "deterministic_invalid"
        badScore = askScore(
            "q", scope=SCOPE_A, default=0.3, deterministic=lambda: 5.0,
        )
        assert badScore["value"] == pytest.approx(0.3)
        badBool = askBool(
            "q", scope=SCOPE_A, default=False, deterministic=lambda: "true",  # type: ignore[return-value]
        )
        assert badBool["value"] is False


class TestLlmAdapterAndLedger:
    def testLlmAdapterSuccessRecordsLedgerWithoutRawPromptByDefault(self, captureAudit):
        from neurova.cognitive_layers.memory_layer.decision_engine import (
            askBool,
            askChoice,
            askScore,
        )
        from neurova.cognitive_layers.memory_layer.llm_request_ledger import (
            getLlmRequestLedgerStore,
        )

        question = "SECRET_QUESTION_LLM_SUCCESS_8841"

        def fakeLlm(prompt):
            if "choose" in prompt:
                return json.dumps({"choice": "B", "reason": "ok"})
            if "score" in prompt:
                return json.dumps({"score": 0.75, "reason": "ok"})
            return json.dumps({"answer": True, "reason": "ok"})

        choice = askChoice(
            question + " choose", ["A", "B"], scope=SCOPE_A, default="A",
            adapterMode="llm", llmFn=lambda p: '{"choice": "B"}', useCache=False,
        )
        assert choice["value"] == "B" and choice["adapter"] == "llm"
        assert choice["fallback"] is False and choice["kind"] == "choice"

        score = askScore(
            question + " score", scope=SCOPE_A, default=0.2,
            adapterMode="llm", llmFn=lambda p: '{"score": 0.75}', useCache=False,
        )
        assert score["value"] == pytest.approx(0.75) and isinstance(score["value"], float)

        boolean = askBool(
            question + " bool", scope=SCOPE_A, default=False,
            adapterMode="llm", llmFn=lambda p: '{"answer": true}', useCache=False,
        )
        assert boolean["value"] is True and boolean["adapter"] == "llm"

        entries = getLlmRequestLedgerStore().listEntries(scope=SCOPE_A, limit=50)
        decisionEntries = [e for e in entries if e.get("purpose") == "decision"]
        assert len(decisionEntries) >= 3
        assert all(e.get("status") == "ok" for e in decisionEntries[:3])
        dumped = json.dumps(decisionEntries, ensure_ascii=False, default=str)
        assert question not in dumped, "默认账本不得保存原始提示词/问题原文"

    def testTimeoutFallbackAuditAndLedger(self, monkeypatch):
        from neurova.cognitive_layers.memory_layer.decision_engine import askBool
        from neurova.cognitive_layers.memory_layer.llm_request_ledger import (
            getLlmRequestLedgerStore,
        )

        audits = []
        monkeypatch.setattr(
            "neurova.security.audit_logger.log_audit",
            lambda *a, **k: audits.append((a, k)) or True,
        )
        question = "SECRET_QUESTION_TIMEOUT_5521"

        def slowLlm(prompt):
            time.sleep(0.3)
            return '{"answer": true}'

        started = time.perf_counter()
        outcome = askBool(
            question, scope=SCOPE_A, default=False, adapterMode="llm",
            llmFn=slowLlm, timeoutMs=25, useCache=False,
        )
        elapsed = time.perf_counter() - started
        assert outcome["value"] is False and outcome["fallback"] is True
        assert outcome["reason"] == "timeout"
        assert elapsed < 0.25, f"超时回落耗时过长: {elapsed}"
        assert audits and audits[0][1].get("action") == "memory_decision.fallback"
        details = audits[0][1].get("details") or {}
        assert details.get("reason") == "timeout" and details.get("kind") == "bool"
        dumpedAudit = json.dumps(audits, ensure_ascii=False, default=str)
        assert question not in dumpedAudit and "SECRET_QUESTION_TIMEOUT" not in dumpedAudit
        entries = getLlmRequestLedgerStore().listEntries(scope=SCOPE_A, limit=20)
        decisionEntries = [e for e in entries if e.get("purpose") == "decision"]
        assert decisionEntries and decisionEntries[0].get("status") == "failed"
        assert decisionEntries[0].get("error_kind") == "timeout"

    def testMalformedAndExceptionFallbackReasons(self, monkeypatch):
        from neurova.cognitive_layers.memory_layer.decision_engine import (
            askBool,
            askChoice,
            askScore,
        )

        audits = []
        monkeypatch.setattr(
            "neurova.security.audit_logger.log_audit",
            lambda *a, **k: audits.append((a, k)) or True,
        )
        invalidBool = askBool(
            "q", scope=SCOPE_A, default=False, adapterMode="llm",
            llmFn=lambda p: '{"answer": "yes"}', useCache=False,
        )
        assert invalidBool["fallback"] is True and invalidBool["reason"] == "invalid_bool"
        invalidScore = askScore(
            "q", scope=SCOPE_A, default=0.1, adapterMode="llm",
            llmFn=lambda p: '{"score": 9.0}', useCache=False,
        )
        assert invalidScore["fallback"] is True and invalidScore["reason"] == "invalid_score"
        invalidChoice = askChoice(
            "q", ["A", "B"], scope=SCOPE_A, default="A", adapterMode="llm",
            llmFn=lambda p: '{"choice": "Z"}', useCache=False,
        )
        assert invalidChoice["fallback"] is True and invalidChoice["reason"] == "invalid_choice"
        malformed = askBool(
            "q", scope=SCOPE_A, default=True, adapterMode="llm",
            llmFn=lambda p: "not-json", useCache=False,
        )
        assert malformed["fallback"] is True and malformed["reason"] == "invalid_json"

        def boom(prompt):
            raise RuntimeError("provider down")

        errored = askBool(
            "q", scope=SCOPE_A, default=True, adapterMode="llm",
            llmFn=boom, useCache=False,
        )
        assert errored["fallback"] is True and errored["reason"].startswith("llm_error:")
        actions = [kw.get("action") for _, kw in audits]
        assert actions.count("memory_decision.fallback") >= 5


class TestNeuJudgeAdapter:
    def testNeuJudgeScoreAndBoolAndChoiceFallback(self, monkeypatch):
        from neurova.collaboration.neu_judge import NeuJudge
        from neurova.cognitive_layers.memory_layer.decision_engine import (
            askBool,
            askChoice,
            askScore,
        )

        class _StubJudge:
            modelVersion = "stub-0.1"

            def score(self, features):
                return 0.82 if float(features.get("humanEventDistance", 0.0)) >= 0.5 else 0.12

        monkeypatch.setattr(NeuJudge, "loadDefault", classmethod(lambda cls: _StubJudge()))
        featuresHigh = {key: 0.0 for key in (
            "humanEventDistance", "humanTimeDistanceSec", "agentStreakLength",
            "maxRepeatCount", "maxSimilarity", "messageRatePerMin", "userCount",
            "assistantCount", "meanAssistantLength", "maxAssistantLength",
            "questionRatio", "deliverableMarkerRatio", "decisionRequestRatio",
            "riskMarkerRatio", "contentDiversityRatio",
        )}
        featuresHigh["humanEventDistance"] = 0.9
        score = askScore(
            "给分", scope=SCOPE_A, default=0.0, adapterMode="neujudge",
            features=featuresHigh, useCache=False,
        )
        assert score["adapter"] == "neujudge" and score["fallback"] is False
        assert isinstance(score["value"], float) and score["value"] == pytest.approx(0.82)
        boolean = askBool(
            "值得响应吗", scope=SCOPE_A, default=False, adapterMode="neujudge",
            features=featuresHigh, useCache=False,
        )
        assert boolean["adapter"] == "neujudge" and boolean["value"] is True
        featuresLow = dict(featuresHigh)
        featuresLow["humanEventDistance"] = 0.1
        scoreLow = askScore(
            "给分", scope=SCOPE_A, default=0.0, adapterMode="neujudge",
            features=featuresLow,
        )
        assert scoreLow["cached"] is False and scoreLow["value"] == pytest.approx(0.12), (
            "特征不同不得命中同一判决缓存"
        )
        choice = askChoice(
            "选一个", ["A", "B"], scope=SCOPE_A, default="A", adapterMode="neujudge",
            useCache=False,
        )
        assert choice["fallback"] is True and choice["value"] == "A"
        assert choice["reason"] == "neujudge_unsupported_choice"

    def testNeuJudgeUnavailableFallsBackDeterministic(self, monkeypatch):
        from neurova.collaboration.neu_judge import NeuJudge, NeuJudgeUnavailable
        from neurova.cognitive_layers.memory_layer.decision_engine import askScore

        audits = []
        monkeypatch.setattr(
            "neurova.security.audit_logger.log_audit",
            lambda *a, **k: audits.append((a, k)) or True,
        )

        def _fail(cls):
            raise NeuJudgeUnavailable("model missing")

        monkeypatch.setattr(NeuJudge, "loadDefault", classmethod(_fail))
        outcome = askScore(
            "给分", scope=SCOPE_A, default=0.4, adapterMode="neujudge",
            features={}, useCache=False,
        )
        assert outcome["fallback"] is True and outcome["value"] == pytest.approx(0.4)
        assert outcome["reason"] == "neujudge_unavailable"
        assert any(kw.get("action") == "memory_decision.fallback" for _, kw in audits)


class TestScopeCacheAndGraySwitch:
    def testCacheIsPerScopeAndClearable(self):
        from neurova.cognitive_layers.memory_layer.decision_engine import (
            askBool,
            clearDecisionCache,
        )

        calls = {"n": 0}

        def fakeLlm(prompt):
            calls["n"] += 1
            return json.dumps({"answer": calls["n"] % 2 == 1})

        firstA = askBool(
            "共享问题", scope=SCOPE_A, default=False, adapterMode="llm", llmFn=fakeLlm,
        )
        secondA = askBool(
            "共享问题", scope=SCOPE_A, default=False, adapterMode="llm", llmFn=fakeLlm,
        )
        firstB = askBool(
            "共享问题", scope=SCOPE_B, default=False, adapterMode="llm", llmFn=fakeLlm,
        )
        assert firstA["cached"] is False and secondA["cached"] is True
        assert firstA["value"] == secondA["value"] is True
        assert firstB["cached"] is False and calls["n"] == 2, "跨作用域不得命中缓存"
        assert firstB["value"] is False
        clearDecisionCache()
        thirdA = askBool(
            "共享问题", scope=SCOPE_A, default=False, adapterMode="llm", llmFn=fakeLlm,
        )
        assert thirdA["cached"] is False and calls["n"] == 3

    def testGraySwitchDefaultAndInvalidMode(self, monkeypatch):
        from neurova.cognitive_layers.memory_layer.decision_engine import (
            askBool,
            decisionCacheEnabled,
            decisionEngineMode,
            decisionTimeoutMs,
        )

        assert decisionEngineMode() == "deterministic"
        assert decisionTimeoutMs() == 3000.0
        assert decisionCacheEnabled() is True
        monkeypatch.setenv("NEUROVA_MEMORY_DECISION_ENGINE", "not-a-mode")
        assert decisionEngineMode() == "deterministic"
        monkeypatch.setenv("NEUROVA_MEMORY_DECISION_TIMEOUT_MS", "bad")
        assert decisionTimeoutMs() == 3000.0
        monkeypatch.setenv("NEUROVA_MEMORY_DECISION_CACHE", "off")
        assert decisionCacheEnabled() is False

        # 显式模式切 llm 才调用 llmFn；非法模式回落 deterministic 不调 llmFn
        monkeypatch.setenv("NEUROVA_MEMORY_DECISION_ENGINE", "llm")
        called = {"n": 0}

        def fakeLlm(prompt):
            called["n"] += 1
            return '{"answer": true}'

        out = askBool(
            "灰度开关", scope=SCOPE_A, default=False, llmFn=fakeLlm, useCache=False,
        )
        assert out["adapter"] == "llm" and out["value"] is True and called["n"] == 1
        monkeypatch.setenv("NEUROVA_MEMORY_DECISION_ENGINE", "bad")
        fallback = askBool(
            "灰度开关2", scope=SCOPE_A, default=False, llmFn=fakeLlm, useCache=False,
        )
        assert fallback["adapter"] == "deterministic" and called["n"] == 1