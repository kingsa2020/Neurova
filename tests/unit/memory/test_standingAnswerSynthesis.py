# -*- coding: utf-8 -*-
"""M3：常驻答案离线合成（证据约束 + used_ids 校验 + 反撤回）。

红灯先行：实现前 `setSynthesisGate`/`standingSynthesisEnabled` 不存在，
本文件应 collection error；实现后全绿。
"""
import sqlite3
import threading
from types import SimpleNamespace

import pytest

from neurova.cognitive_layers.memory_layer import standing_answers as sa
from neurova.cognitive_layers.memory_layer.manager_storage import (
    _migrateStandingAnswers,
    _migrateStandingStructured,
)

TOPIC = sa._topicOf("偏好：用户喜欢深色主题")

SCOPE_A = {"agent_id": "agent-a", "neuser_id": "tenant-a", "user_id": "user-a"}


def _memory(memoryId, content, *, scope=None, stage="active"):
    scope = scope or SCOPE_A
    return SimpleNamespace(
        id=memoryId,
        content=content,
        metadata={"chat_scope": "direct", "_triage": {"kind": "change_or_new"}},
        agent_id=scope["agent_id"],
        neuser_id=scope["neuser_id"],
        user_id=scope["user_id"],
        lifecycle_stage=stage,
    )


class _FakeManager:
    def __init__(self, memories):
        self._agent_id = SCOPE_A["agent_id"]
        self._eff_neuser_id = lambda: SCOPE_A["neuser_id"]
        self._eff_user_id = lambda: SCOPE_A["user_id"]
        self._memories = {mem.id: mem for mem in memories}
        self._persist_conn = sqlite3.connect(":memory:")
        self._persist_conn.row_factory = sqlite3.Row
        _migrateStandingAnswers(self._persist_conn)
        _migrateStandingStructured(self._persist_conn)
        self._persist_db_lock = threading.RLock()


@pytest.fixture(autouse=True)
def _gates():
    sa.setStandingGate(True)
    sa.setSynthesisGate(False)
    yield
    sa.setStandingGate(None)
    sa.setSynthesisGate(None)


def _evidenceManager():
    return _FakeManager([
        _memory("m1", TOPIC),
        _memory("m2", "偏好：用户喜欢深色主题与模式"),
    ])


def test_synthesisGateDefaultsOff(monkeypatch):
    monkeypatch.delenv(sa.SYNTH_GATE_ENV, raising=False)
    sa.setSynthesisGate(None)
    assert sa.standingSynthesisEnabled() is False


def test_gateOffKeepsDeterministicAnswerAndSkipsLlm():
    manager = _evidenceManager()

    def _mustNotCall(_prompt):
        raise AssertionError("synthesis gate off must not call llm")

    written = sa.refreshStandingAnswers(manager, llmFn=_mustNotCall)
    assert len(written) == 1
    hit = sa.lookupStandingAnswer(manager, TOPIC)
    assert hit is not None
    assert "；" in hit["answer"]
    assert "用户喜欢深色主题" in hit["answer"]


def test_validSynthesisReplacesAnswerAndKeepsEvidence():
    manager = _evidenceManager()
    sa.setSynthesisGate(True)

    def _llm(_prompt):
        return '{"answer": "用户偏好深色主题与深色模式。", "used_ids": ["m1", "m2"]}'

    written = sa.refreshStandingAnswers(manager, llmFn=_llm)
    assert len(written) == 1
    hit = sa.lookupStandingAnswer(manager, TOPIC)
    assert hit is not None
    assert hit["answer"] == "用户偏好深色主题与深色模式。"
    assert hit["based_on"] == ["m1", "m2"]


def test_usedIdsOutsideScopeIsRejected():
    manager = _evidenceManager()
    sa.setSynthesisGate(True)

    def _llm(_prompt):
        return '{"answer": "用户偏好深色主题。", "used_ids": ["m1", "m-other"]}'

    sa.refreshStandingAnswers(manager, llmFn=_llm)
    hit = sa.lookupStandingAnswer(manager, TOPIC)
    assert hit is not None
    assert "；" in hit["answer"]  # 确定性基线保留，未被幻觉答案覆盖
    assert sa.synthesisCounters()["rejected"] >= 1


def test_answerWithDeicticIsRejected():
    manager = _evidenceManager()
    sa.setSynthesisGate(True)

    def _llm(_prompt):
        return '{"answer": "他偏好深色主题。", "used_ids": ["m1", "m2"]}'

    sa.refreshStandingAnswers(manager, llmFn=_llm)
    hit = sa.lookupStandingAnswer(manager, TOPIC)
    assert hit is not None
    assert "；" in hit["answer"]
    assert sa.synthesisCounters()["rejected"] >= 1


def test_llmFailureFallsBackToDeterministic():
    manager = _evidenceManager()
    sa.setSynthesisGate(True)

    def _llm(_prompt):
        raise RuntimeError("provider down")

    sa.refreshStandingAnswers(manager, llmFn=_llm)
    hit = sa.lookupStandingAnswer(manager, TOPIC)
    assert hit is not None
    assert "；" in hit["answer"]
    assert sa.synthesisCounters()["failed"] >= 1


def test_crossScopeEvidenceNeverEntersPrompt():
    foreign = _memory(
        "foreign-1",
        "偏好：用户喜欢极简界面",
        scope={"agent_id": "agent-b", "neuser_id": "tenant-b", "user_id": "user-b"},
    )
    manager = _FakeManager([
        _memory("m1", TOPIC),
        _memory("m2", "偏好：用户喜欢深色主题与模式"),
        foreign,
    ])
    sa.setSynthesisGate(True)
    seen = {}

    def _llm(prompt):
        seen["prompt"] = prompt
        return '{"answer": "用户偏好深色主题与深色模式。", "used_ids": ["m1", "m2"]}'

    sa.refreshStandingAnswers(manager, llmFn=_llm)
    assert "极简界面" not in seen["prompt"]


def test_retractionSuffixStillWorksAfterForget():
    manager = _evidenceManager()
    sa.setSynthesisGate(True)

    def _llm(_prompt):
        return '{"answer": "用户偏好深色主题与深色模式。", "used_ids": ["m1", "m2"]}'

    sa.refreshStandingAnswers(manager, llmFn=_llm)
    manager._memories["m1"].lifecycle_stage = "forgotten"
    health = sa.standingAnswerHealth(manager, TOPIC)
    assert health is not None
    assert health["retracted"][0]["id"] == "m1"
    assert "已被取代或遗忘" in sa._retractionSuffix(health["retracted"])


def test_resolveSynthesisLlmFnGateOffReturnsNone():
    sa.setSynthesisGate(False)
    assert sa.resolveSynthesisLlmFn(lambda: object()) is None


def test_resolveSynthesisLlmFnBridgesProvider():
    sa.setSynthesisGate(True)

    class _Client:
        async def generate(self, prompt):
            return '{"answer": "ok", "used_ids": []}'

    llmFn = sa.resolveSynthesisLlmFn(lambda: _Client())
    assert callable(llmFn)
    assert "answer" in llmFn("prompt")
