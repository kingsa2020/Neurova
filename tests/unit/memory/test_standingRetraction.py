# -*- coding: utf-8 -*-
"""C4：反撤回诚实形态（超越计划批次三）。

问题：常驻答案的 basedOn 引用行被 superseded/forget 后，注入仍以原答案
口径静默输出——引用失效证据却不声明（对方 RetractedGrounding 的同款场景）。
C4：lookup/注入时校验 basedOn 行现状态，失效引用显式标记（「[引用已失效：
该记忆已被取代/遗忘]」）——诚实形态教义：不静默丢引用。

隔离：失效判定只查当前请求作用域内的 basedOn 行状态（scopedMemoryObjects
同款仲裁面），不因反撤回新增跨作用域读取。
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from neurova.cognitive_layers.memory_layer.manager import MemoryManager

pytestmark = pytest.mark.timeout(300)

NOW = datetime(2026, 11, 30, 8, 0, 0, tzinfo=timezone.utc)


def _mgr(tmp_path):
    m = MemoryManager(db_path=str(tmp_path / "c4.db"), agent_id="c4", enable_buffer=False)
    m._hit_writeback = False
    return m


def test_retractedBasedOnFlagged(tmp_path):
    """basedOn 行被 forget 后：health 报 retracted（行不存在/已遗忘两形态）。"""
    from neurova.cognitive_layers.memory_layer import standing_answers as sa

    m = _mgr(tmp_path)
    sa.setStandingGate(True)
    src = m.remember(content="报销流程旧口径：纸质单", memory_type="episodic")
    sa.upsertStandingAnswer(m, "报销流程", "纸质单", [src], now=NOW)
    # 行被遗忘（软删）
    assert m.forget(src) is not False
    health = sa.standingAnswerHealth(m, "报销流程")
    sa.setStandingGate(False)
    assert health is not None
    assert health["retracted"] and health["retracted"][0]["id"] == src
    assert health["valid"] == []


def test_supersededBasedOnFlagged(tmp_path):
    """basedOn 行被世代失效（superseded）后：health 报 retracted 并带原因。"""
    from neurova.cognitive_layers.memory_layer import standing_answers as sa

    m = _mgr(tmp_path)
    sa.setStandingGate(True)
    src = m.remember(content="客服热线是 400-800-1234", memory_type="episodic")
    sa.upsertStandingAnswer(m, "客服热线", "400-800-1234", [src], now=NOW)
    # 模拟 S16 世代失效：lifecycle=forgotten + memoryDiscipline.status=superseded
    mem = m._memories.get(src)
    mem.lifecycle_stage = __import__(
        "neurova.cognitive_layers.memory_layer.models", fromlist=["LifecycleStage"]
    ).LifecycleStage.FORGOTTEN
    mem.metadata["memoryDiscipline"] = {"status": "superseded"}
    m._persist_memory(mem)
    health = sa.standingAnswerHealth(m, "客服热线")
    sa.setStandingGate(False)
    assert health["retracted"], "superseded 行应报失效"
    assert "superseded" in health["retracted"][0]["reason"]


def test_validBasedOnStaysValid(tmp_path):
    """健康引用：basedOn 行在库且未失效 → health.valid 命中，无 retracted。"""
    from neurova.cognitive_layers.memory_layer import standing_answers as sa

    m = _mgr(tmp_path)
    sa.setStandingGate(True)
    src = m.remember(content="会议室 booking 用飞书日历", memory_type="episodic")
    sa.upsertStandingAnswer(m, "会议室预订", "飞书日历", [src], now=NOW)
    health = sa.standingAnswerHealth(m, "会议室预订")
    sa.setStandingGate(False)
    assert health["valid"] == [src]
    assert health["retracted"] == []


def test_injectorMarksRetraction(tmp_path, monkeypatch):
    """注入形态：存在失效引用时，注入 content 带显式失效标记（不静默）。"""
    from neurova.cognitive_layers.memory_layer import standing_answers as sa
    from neurova.context.injector import UnifiedContextInjector

    m = _mgr(tmp_path)
    src = m.remember(content="报销旧口径", memory_type="episodic")
    sa.upsertStandingAnswer(m, "报销流程", "纸质单", [src], now=NOW)
    m.forget(src)
    sa.setStandingGate(True)
    try:
        injector = UnifiedContextInjector.__new__(UnifiedContextInjector)
        injector._memory_manager = m
        injector._logger = __import__("logging").getLogger("c4-test")
        rows = injector.retrieve_memories("报销流程", limit=5)
        assert rows and rows[0].get("metadata", {}).get("standing_answer")
        text = rows[0].get("content", "")
        assert "引用已失效" in text, f"失效引用必须显式标记，实际：{text}"
        assert "纸质单" in text  # 原答案仍在，只是带失效声明
    finally:
        sa.setStandingGate(False)


def test_noRetractionKeepsCleanContent(tmp_path):
    """无失效引用时注入不带标记（零污染）。"""
    from neurova.cognitive_layers.memory_layer import standing_answers as sa
    from neurova.context.injector import UnifiedContextInjector

    m = _mgr(tmp_path)
    src = m.remember(content="正常引用行", memory_type="episodic")
    sa.upsertStandingAnswer(m, "正常口径", "正常答案", [src], now=NOW)
    sa.setStandingGate(True)
    try:
        injector = UnifiedContextInjector.__new__(UnifiedContextInjector)
        injector._memory_manager = m
        injector._logger = __import__("logging").getLogger("c4-test")
        rows = injector.retrieve_memories("正常口径", limit=5)
        assert rows and "引用已失效" not in rows[0].get("content", "")
    finally:
        sa.setStandingGate(False)
