# -*- coding: utf-8 -*-
"""W1：LLM 抽取档三档门控+event_time 维度（超越计划批次四）。

问题：蒸馏器是二态开关（NEUROVA_MEMORY_DISTILL=1 全量抽取）——成本面
没有「稀疏档」；候选没有事件时间维度（T1 occurred_at 的抽取补全接口缺
上游）。W1：三档 off/sparse/full（=1 旧值向后兼容映射 sparse；sparse 档
窗口/候选预算减半=成本一档）；prompt 加 event_time 字段、解析进候选、
distillTurnMemory 返回读数带 event_time 计数。

不变式（红线，逐条钉死）：抽取产物走 pending 候选队列（S7+S16 同闸），
绝不直写 memories；off 档零行为；fail-soft 不阻断主对话。

边界（诚实登记）：pending→memories 转正链路的 event_time 落列需 pending
schema 迁移（影响审阅面），独立小卡清偿——本卡只到候选层。
"""
from __future__ import annotations

import json

import pytest

from neurova.memory import distiller

pytestmark = pytest.mark.timeout(300)


def test_modeParsingTableDriven(monkeypatch):
    """三档解析：off/未设→off；1/sparse→sparse；full→full（向后兼容）。"""
    for env_value, expected in [
        ("", "off"), ("off", "off"), ("0", "off"),
        ("1", "sparse"), ("sparse", "sparse"), ("SPARSE", "sparse"),
        ("full", "full"), ("FULL", "full"),
    ]:
        monkeypatch.setenv(distiller.DISTILL_ENV, env_value)
        assert distiller.distillMode() == expected, f"env={env_value!r}"


def test_sparseBudgetHalved(monkeypatch):
    """sparse 档窗口/候选预算减半（成本一档）；full 全额。"""
    monkeypatch.setenv(distiller.DISTILL_ENV, "sparse")
    assert distiller._windowChars() == distiller._WINDOW_CHARS // 2
    assert distiller._maxCandidates() == distiller._MAX_CANDIDATES // 2
    monkeypatch.setenv(distiller.DISTILL_ENV, "full")
    assert distiller._windowChars() == distiller._WINDOW_CHARS
    assert distiller._maxCandidates() == distiller._MAX_CANDIDATES


def test_candidatesCarryEventTime():
    """LLM 输出 event_time 字段解析进候选（T1 occurred_at 的抽取上游）。"""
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
    assert candidates[1]["event_time"] == ""  # 缺省空串（诚实：没提就不编）


def test_sparseWindowTruncated(monkeypatch):
    """sparse 档取材窗口截半（成本一档）：full 下 5000 字全窗，sparse 只取前 3000。"""
    monkeypatch.setattr(distiller, "_buildWindow", lambda u, r: "x" * 5000)
    captured = {}

    class _LLM:
        async def chat(self, messages, temperature=0.0):
            captured["prompt"] = str(messages[0].get("content", ""))

            class _R:
                content = "[]"

            return _R()

    class _Agent:
        llm_client = _LLM()

    import asyncio

    monkeypatch.setenv(distiller.DISTILL_ENV, "sparse")
    asyncio.run(
        distiller.distillTurnMemory(_Agent(), user_input="问", reply="答", session_id="s")
    )
    # 取材段（prompt 尾部的窗口内容）不超过 sparse 预算 3000
    prompt = captured["prompt"]
    window_part = prompt.split("对话片段：", 1)[-1]
    assert len(window_part.strip()) <= 3000, (
        f"sparse 档窗口未截半：{len(window_part.strip())}"
    )


def test_gateOffZeroBehavior(monkeypatch):
    """off 档零行为（不调 LLM、不产候选）。"""
    monkeypatch.setenv(distiller.DISTILL_ENV, "off")

    class _LLM:
        def __init__(self):
            self.calls = 0

        async def chat(self, messages, temperature=0.0):
            self.calls += 1
            raise AssertionError("off 档不得调 LLM")

    class _Agent:
        llm_client = _LLM()

    import asyncio

    result = asyncio.run(
        distiller.distillTurnMemory(_Agent(), user_input="问", reply="答", session_id="s")
    )
    assert result.get("skipped") == "disabled"
