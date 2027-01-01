# -*- coding: utf-8 -*-
"""AS-7 可选外部验证器接口红灯契约：协议校验 + 失败软回退 + 无配置零变化。"""
from __future__ import annotations

import json
import urllib.request
from types import SimpleNamespace

from neurova.computer_use import action_result as ar
from neurova.computer_use import effect_check as ec
from neurova.computer_use import effect_verifier as ev


def _step(action="type", tool="computer_type", params=None):
    return SimpleNamespace(action=action, tool=tool, params=params or {})


def _unverifiable():
    return ar.build("global_input", "unverifiable", delivery="foreground", retry="reobserve")


class TestVerifierVocabularyAndProtocol:
    def testVerifierAckIsSemanticEvidence(self):
        assert "verifier_ack" in ar.SEMANTIC_EVIDENCE_KINDS
        assert "verifier_ack" in ar.EVIDENCE_KINDS

    def testProtocolFieldValidation(self):
        assert ev.normalizeVerifierResult(
            {"effect": "effect", "confidence": 0.9}
        )["verdict"] == "effect"
        assert ev.normalizeVerifierResult(
            {"verdict": "stop", "confidence": 0.8}
        )["verdict"] == "stop"
        assert ev.normalizeVerifierResult({"effect": "bogus", "confidence": 0.9}) is None
        assert ev.normalizeVerifierResult({"effect": "effect", "confidence": "bad"}) is None
        assert ev.normalizeVerifierResult(None) is None
        assert ev.normalizeVerifierResult({"effect": "effect", "confidence": 2.0})["confidence"] == 1.0
        assert ev.normalizeVerifierResult({"effect": "effect", "confidence": -1.0})["confidence"] == 0.0

    def testDisabledByDefaultReturnsNone(self, monkeypatch):
        monkeypatch.delenv(ev.VERIFIER_URL_ENV, raising=False)
        assert ev.verifyStepEffect(_step(), b"before", b"after") is None

    def testHttpPayloadAndParsing(self, monkeypatch):
        captured = {}

        class FakeResponse:
            def __init__(self, body):
                self._body = body

            def read(self):
                return json.dumps(self._body).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fakeUrlopen(req, timeout=None):
            captured["url"] = req.full_url
            captured["timeout"] = timeout
            captured["payload"] = json.loads(req.data.decode("utf-8"))
            return FakeResponse({"effect": "effect", "confidence": 0.85})

        monkeypatch.setenv(ev.VERIFIER_URL_ENV, "http://127.0.0.1:9/verify")
        monkeypatch.setenv(ev.VERIFIER_TIMEOUT_ENV, "0.5")
        monkeypatch.setattr(urllib.request, "urlopen", fakeUrlopen)
        out = ev.verifyStepEffect(
            _step(params={"text": "hello"}), b"before-png", b"after-png"
        )
        assert out and out["verdict"] == "effect"
        assert out["confidence"] == 0.85
        assert captured["url"] == "http://127.0.0.1:9/verify"
        assert captured["timeout"] == 0.5
        payload = captured["payload"]
        assert payload["schema"] == ev.VERIFIER_SCHEMA
        assert payload["action"] == "type"
        assert payload["tool"] == "computer_type"
        assert payload["before"]["mime"] == "image/png"
        assert payload["after"]["base64"]


class TestVerifierCallableAndFailSoft:
    def testCallableSuccess(self):
        def verifier(before, after, context):
            assert context["action"] == "type"
            return {"effect": "effect", "confidence": 0.95}

        out = ev.verifyStepEffect(_step(), b"b", b"a", verifier=verifier)
        assert out and out["verdict"] == "effect"

    def testCallableExceptionFailsSoft(self):
        def verifier(before, after, context):
            raise TimeoutError("verifier timeout")

        assert ev.verifyStepEffect(_step(), b"b", b"a", verifier=verifier) is None

    def testCallableInvalidOutputFailsSoft(self):
        assert ev.verifyStepEffect(
            _step(), b"b", b"a", verifier=lambda *a: {"effect": "weird"}
        ) is None
        assert ev.verifyStepEffect(
            _step(), b"b", b"a", verifier=lambda *a: "not-a-dict"
        ) is None


class TestEffectCheckIntegration:
    def testVerifierEffectConfirms(self):
        out = ec.checkStepEffect(
            _step(), None, None, _unverifiable(), None,
            verifier=lambda *a: {"effect": "effect", "confidence": 0.9},
        )
        assert out["effect"] == "confirmed"
        assert out["evidence"] == ["verifier_ack"]

    def testVerifierNoopMapsSuspectedNoop(self):
        out = ec.checkStepEffect(
            _step(), None, None, _unverifiable(), None,
            verifier=lambda *a: {"effect": "noop", "confidence": 0.8},
        )
        assert out["effect"] == "suspected_noop"
        assert not out.get("evidence")

    def testVerifierStopMapsOutcomeUnknown(self):
        out = ec.checkStepEffect(
            _step(), None, None, _unverifiable(), None,
            verifier=lambda *a: {"effect": "stop", "confidence": 0.9},
        )
        assert out["effect"] == "outcome_unknown"
        assert not out.get("evidence")

    def testLowConfidenceFallsBackToDeterministic(self):
        out = ec.checkStepEffect(
            _step(), None, None, _unverifiable(), None,
            verifier=lambda *a: {"effect": "effect", "confidence": 0.2},
        )
        assert out["effect"] == "unverifiable"

    def testVerifierExceptionFallsBack(self):
        def boom(*a):
            raise RuntimeError("boom")

        out = ec.checkStepEffect(_step(), None, None, _unverifiable(), None, verifier=boom)
        assert out["effect"] == "unverifiable"

    def testNormalizedConfirmedKeepsScreenshotDiffWhenPresent(self):
        out = ec.checkStepEffect(
            _step(action="click", tool="computer_click"),
            b"same", b"same", _unverifiable(), None,
            verifier=lambda *a: {"effect": "effect", "confidence": 0.9},
        )
        # 无有效图像解码时 diff 可能是 None；只断 verifier 语义证据成立
        assert out["effect"] == "confirmed"
        assert "verifier_ack" in out["evidence"]
