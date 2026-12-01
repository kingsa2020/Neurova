# -*- coding: utf-8 -*-
"""W1：LLM 抽取档三档门控+event_time 维度（超越计划批次四）。

问题：蒸馏器是二态开关（NEUROVA_MEMORY_DISTILL=1 全量抽取）——成本面
没有「稀疏档」；候选没有事件时间维度（T1 occurred_at 的抽取补全接口缺
上游）。W1：三档 off/sparse/full（=1 旧值向后兼容映射 sparse；sparse 档
窗口/候选预算减半=成本一档）；prompt 加 event_time 字段、解析进候选、
distillTurnMemory 返回读数带 event_time 计数。

不变式（红线，逐条钉死）：抽取产物走 pending 候选队列（S7+S16 同闸），
绝不直写 memories；off 档零行为；fail-soft 不阻断主对话。

边界已接通：pending v6 持久化 event_time，确认后写入主记忆 occurred_at。
"""
from __future__ import annotations

import asyncio
import json

import pytest

from neurova.memory import distiller

pytestmark = pytest.mark.timeout(300)


def test_modeParsingTableDriven(monkeypatch):
    """三档解析：未设→sparse；off/0→off；1/sparse→sparse；full→full。"""
    for env_value, expected in [
        ("", "sparse"), ("off", "off"), ("0", "off"),
        ("1", "sparse"), ("sparse", "sparse"), ("SPARSE", "sparse"),
        ("full", "full"), ("FULL", "full"),
    ]:
        if env_value == "":
            monkeypatch.delenv(distiller.DISTILL_ENV, raising=False)
        else:
            monkeypatch.setenv(distiller.DISTILL_ENV, env_value)
        assert distiller.distillMode() == expected, f"env={env_value!r}"


def test_sparseBudgetHalved(monkeypatch):
    """sparse 档 token 窗口/输出与候选预算减半；full 全额。"""
    monkeypatch.setenv(distiller.DISTILL_ENV, "sparse")
    assert distiller._windowTokens() == distiller._WINDOW_TOKENS // 2
    assert distiller._maxOutputTokens() == distiller._MAX_OUTPUT_TOKENS // 2
    assert distiller._maxCandidates() == distiller._MAX_CANDIDATES // 2
    monkeypatch.setenv(distiller.DISTILL_ENV, "full")
    assert distiller._windowTokens() == distiller._WINDOW_TOKENS
    assert distiller._maxOutputTokens() == distiller._MAX_OUTPUT_TOKENS
    assert distiller._maxCandidates() == distiller._MAX_CANDIDATES


def test_candidatesCarryEventTime():
    text = json.dumps(
        [
            {"content": "用户下周五要去上海出差", "category": "project",
             "memory_type": "episodic", "event_time": "2026-12-11"},
            {"content": "报销需要双签", "category": "constraint", "memory_type": "semantic"},
        ],
        ensure_ascii=False,
    )
    candidates = distiller._parseCandidates(text)
    assert len(candidates) == 2
    assert candidates[0]["event_time"] == "2026-12-11"
    assert candidates[1]["event_time"] == ""


def test_candidatesCarryEntitiesAndEventTime():
    text = json.dumps(
        [{"content": "张三下周五去上海出差", "category": "project",
          "memory_type": "episodic", "event_time": "2026-12-11",
          "entities": ["张三", "上海"]}],
        ensure_ascii=False,
    )
    candidates = distiller._parseCandidates(text)
    assert candidates[0]["entities"] == ["张三", "上海"]


def test_entityPromptEvalCaseRedGreen():
    from neurova.benchmark.suite_eval import EvalCase, assertCaseRedGreen

    def check(answer):
        try:
            rows = json.loads(answer)
        except (TypeError, ValueError):
            return False, 0.0, {"reason": "not_json"}
        passed = bool(rows and rows[0].get("entities") == ["张三", "上海"])
        return passed, 1.0 if passed else 0.0, {"entities": rows[0].get("entities") if rows else []}

    case = EvalCase(
        case_id="w1-entities-prompt-001", suite_id="memory-distill-v1",
        prompt=distiller._buildPrompt("用户：张三下周五去上海出差\n助手：好的。"),
        check=check, subject_id="memory.distiller.prompt",
        source={"kind": "review", "ref": "2026-11-30-memory-eval-second-review-W1"},
        cost_hint={"model": "deterministic", "est_tokens": 0},
    )
    old_answer = json.dumps([{"content": "张三下周五去上海出差"}], ensure_ascii=False)
    new_answer = json.dumps([{
        "content": "张三下周五去上海出差", "entities": ["张三", "上海"],
    }], ensure_ascii=False)
    assertCaseRedGreen(case, lambda _: old_answer, lambda _: new_answer)
    assert '"entities"' in distiller._buildPrompt("张三下周五去上海出差")


def test_sparseSkipsNonEpisodicTurn(monkeypatch):
    monkeypatch.delenv(distiller.DISTILL_ENV, raising=False)

    class NoLlm:
        async def chat(self, *args, **kwargs):
            raise AssertionError("非 episodic 轮不得调用 LLM")

    agent = type("Agent", (), {"llm_client": NoLlm()})()
    result = asyncio.run(distiller.distillTurnMemory(
        agent, user_input="请记住这是一条规则", reply="好的", memory_type="semantic",
    ))
    assert result["skipped"] == "non_episodic"


def test_tokenBudgetAndMaxTokensReachLlm(monkeypatch):
    from neurova.context.token_estimator import estimate_tokens

    captured = {}

    class Llm:
        async def chat(self, messages, temperature=0.0, **kwargs):
            captured["prompt"] = messages[0]["content"]
            captured["kwargs"] = kwargs
            return type("Response", (), {"content": "[]"})()

    agent = type("Agent", (), {"llm_client": Llm()})()
    monkeypatch.setenv(distiller.DISTILL_ENV, "sparse")
    asyncio.run(distiller.distillTurnMemory(
        agent, user_input="记忆" * 5000, reply="确认" * 1000,
    ))
    prompt = captured["prompt"]
    window = prompt.split("对话片段：", 1)[-1].strip()
    assert estimate_tokens(window) <= distiller._windowTokens()
    assert captured["kwargs"]["max_tokens"] == distiller._maxOutputTokens()


def test_sparseWindowTruncated(monkeypatch):
    """sparse 档按 token 预算截断，不再以字符数充当成本口径。"""
    from neurova.context.token_estimator import estimate_tokens

    monkeypatch.setattr(distiller, "_buildWindow", lambda u, r: "x" * 5000)
    captured = {}

    class _LLM:
        async def chat(self, messages, temperature=0.0, **kwargs):
            captured["prompt"] = str(messages[0].get("content", ""))
            captured["kwargs"] = kwargs

            class _R:
                content = "[]"

            return _R()

    class _Agent:
        llm_client = _LLM()

    monkeypatch.setenv(distiller.DISTILL_ENV, "sparse")
    asyncio.run(
        distiller.distillTurnMemory(_Agent(), user_input="问", reply="答", session_id="s")
    )
    window_part = captured["prompt"].split("对话片段：", 1)[-1].strip()
    assert estimate_tokens(window_part) <= distiller._windowTokens()
    assert captured["kwargs"]["max_tokens"] == distiller._maxOutputTokens()


def test_eventTimePersistedAcrossPendingRestart(tmp_path, monkeypatch):
    """LLM 抽取的事件日期必须落 pending，并在重开后保留。"""
    from types import SimpleNamespace
    from neurova.memory import pending_memory as pm
    from neurova.memory.pending_memory import PendingMemoryStore

    db_path = str(tmp_path / "event-time.db")
    store = PendingMemoryStore(db_path=db_path)
    monkeypatch.setattr(pm, "get_pending_memory_store", lambda: store)
    monkeypatch.setattr(distiller, "get_pending_memory_store", lambda: store)
    monkeypatch.setenv(distiller.DISTILL_ENV, "full")

    class Llm:
        async def chat(self, messages, temperature=0.0, **kwargs):
            return SimpleNamespace(content=json.dumps([{
                "content": "用户将在下周五前往上海出差", "category": "project",
                "memory_type": "episodic", "event_time": "2026-12-11",
            }], ensure_ascii=False))

    agent = SimpleNamespace(llm_client=Llm(), config=SimpleNamespace(agent_id="w1"))
    out = asyncio.run(distiller.distillTurnMemory(
        agent, user_input="请记住我下周五前往上海出差的事情", reply="好的，我会记住这个安排。",
        scope=("w1", "tenant-a", "alice", "direct"),
    ))
    assert out["submitted"] == 1
    assert store.list_pending()[0]["event_time"] == "2026-12-11"
    store.close()
    reopened = PendingMemoryStore(db_path=db_path)
    try:
        assert reopened.list_pending()[0]["event_time"] == "2026-12-11"
    finally:
        reopened.close()


def test_providerEnvelopeAndUsageAreConsumed(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from neurova.memory import pending_memory as pm
    from neurova.memory.pending_memory import PendingMemoryStore

    store = PendingMemoryStore(str(tmp_path / "envelope.db"))
    monkeypatch.setattr(pm, "get_pending_memory_store", lambda: store)
    monkeypatch.setattr(distiller, "get_pending_memory_store", lambda: store)
    monkeypatch.setenv(distiller.DISTILL_ENV, "full")

    class Llm:
        async def chat(self, messages, temperature=0.0, **kwargs):
            return {"success": True, "response": SimpleNamespace(
                content=json.dumps([{
                    "content": "张三偏好使用深色主题", "category": "preference",
                    "memory_type": "semantic", "entities": ["张三"],
                }], ensure_ascii=False),
                usage=SimpleNamespace(prompt_tokens=321, completion_tokens=45),
            )}

    agent = SimpleNamespace(llm_client=Llm(), config=SimpleNamespace(agent_id="w1-envelope"))
    try:
        out = asyncio.run(distiller.distillTurnMemory(
            agent, user_input="张三偏好使用深色主题", reply="好的，我会记住。",
            scope=("w1-envelope", "tenant-a", "alice", "direct"),
        ))
        assert out["submitted"] == 1
        assert out["usage"]["prompt_tokens"] == 321
        assert out["usage"]["completion_tokens"] == 45
        assert store.list_pending()[0]["entities"] == ["张三"]
    finally:
        store.close()


def test_providerEnvelopeWithStringResponseIsConsumed(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from neurova.memory import pending_memory as pm
    from neurova.memory.pending_memory import PendingMemoryStore

    store = PendingMemoryStore(str(tmp_path / "string-envelope.db"))
    monkeypatch.setattr(pm, "get_pending_memory_store", lambda: store)
    monkeypatch.setattr(distiller, "get_pending_memory_store", lambda: store)
    monkeypatch.setenv(distiller.DISTILL_ENV, "full")

    class Llm:
        async def chat(self, messages, temperature=0.0, **kwargs):
            return {"success": True, "response": json.dumps([{
                "content": "张三偏好使用深色主题", "category": "preference",
                "memory_type": "semantic", "entities": ["张三"],
            }], ensure_ascii=False)}

    agent = SimpleNamespace(llm_client=Llm(), config=SimpleNamespace(agent_id="w1-string-envelope"))
    try:
        out = asyncio.run(distiller.distillTurnMemory(
            agent, user_input="张三偏好使用深色主题", reply="好的，我会记住。",
            scope=("w1-string-envelope", "tenant-a", "alice", "direct"),
        ))
        assert out["submitted"] == 1, out
        assert out["usage"]["prompt_tokens"] == 0
        assert out["usage"]["max_tokens"] == 1200
        assert store.list_pending()[0]["entities"] == ["张三"]
    finally:
        store.close()


def test_gateOffZeroBehavior(monkeypatch):
    """off 档零行为（不调 LLM、不产候选）。"""
    monkeypatch.setenv(distiller.DISTILL_ENV, "off")

    class _LLM:
        def __init__(self):
            self.calls = 0

        async def chat(self, messages, temperature=0.0, **kwargs):
            self.calls += 1
            raise AssertionError("off 档不得调 LLM")

    class _Agent:
        llm_client = _LLM()

    import asyncio

    result = asyncio.run(
        distiller.distillTurnMemory(_Agent(), user_input="问", reply="答", session_id="s")
    )
    assert result.get("skipped") == "disabled"
