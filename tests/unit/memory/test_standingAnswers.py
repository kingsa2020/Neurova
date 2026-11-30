# -*- coding: utf-8 -*-
"""C3：常驻答案读面（standing answer，超越计划批次三——隔离最高风险卡）。

问题：injector 每轮上下文都靠实时检索注入——对稳定问题（用户偏好/项目
约定/固定口径）重复检索浪费且答案漂移；对方 mental model 的经济学=
「一次合成、之后读库」（读取=DB read 零 LLM 零检索）。C3 落常驻表与
消费面：四元组作用域主键、写入/读取/刷新三个读面、injector 命中短路。

隔离（本卡最高风险，逐条钉死）：
- 表主键 =（agent_id, neuser_id, user_id, question_signature）四元组——
  无作用域列即建表失败；
- lookup fail-closed：作用域不全即不命中；管理员/属主的常驻答案**不自动
  共享**给其他用户（无 shared 列，行级隔离）；
- 刷新按作用域分桶重建，桶间不互引；
- 门控：NEUROVA_STANDING_ANSWERS 未开时 lookup 直通 None（零行为变化；
  写入面不受门控——先落行开门即生效）。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

import pytest

from neurova.cognitive_layers.memory_layer.manager import MemoryManager

pytestmark = pytest.mark.timeout(300)

NOW = datetime(2026, 11, 30, 8, 0, 0, tzinfo=timezone.utc)


def _mgr(tmp_path, agent_id="c3", name="c3.db"):
    return MemoryManager(db_path=str(tmp_path / name), agent_id=agent_id, enable_buffer=False)


def test_tableHasScopePrimaryKey(tmp_path):
    """表结构：四元组主键（缺任一作用域列即建表失败）。"""
    m = _mgr(tmp_path)
    conn = sqlite3.connect(str(m._persist_db_path))
    ddl = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='standing_answers'"
    ).fetchone()
    conn.close()
    assert ddl is not None, "standing_answers 表未建"
    sql = ddl[0]
    for col in ("agent_id", "neuser_id", "user_id", "question_signature"):
        assert col in sql, f"主键缺作用域列 {col}"
    assert "PRIMARY KEY" in sql


def test_upsertAndLookupSameScope(tmp_path):
    """同作用域写入后命中（读=纯 DB read：answer/basedOn/refreshedAt 回带）。"""
    from neurova.cognitive_layers.memory_layer import standing_answers as sa

    m = _mgr(tmp_path)
    sa.setStandingGate(True)
    try:
        sa.upsertStandingAnswer(
            m,
            question="用户的报销审批流程是什么",
            answer="直属上级与财务双签，超过五千元加分管副总",
            based_on=["mem-1", "mem-2"],
            now=NOW,
        )
        hit = sa.lookupStandingAnswer(m, "用户的报销审批流程是什么")
        assert hit is not None
        assert hit["answer"].startswith("直属上级与财务双签")
        assert hit["based_on"] == ["mem-1", "mem-2"]
        assert hit["refreshed_at"] == NOW.isoformat()
        # 二次 upsert 覆盖（同签名不新增行）
        sa.upsertStandingAnswer(m, "用户的报销审批流程是什么", "更新后的流程", ["mem-3"], now=NOW)
        conn = sqlite3.connect(str(m._persist_db_path))
        count = conn.execute("SELECT COUNT(*) FROM standing_answers").fetchone()[0]
        conn.close()
        assert count == 1
    finally:
        sa.setStandingGate(False)


def test_lookupFailClosedOnPartialScope(tmp_path):
    """fail-closed：manager 作用域三元组任一为空即不命中。"""
    from neurova.cognitive_layers.memory_layer import standing_answers as sa

    m = _mgr(tmp_path)
    sa.setStandingGate(True)
    try:
        sa.upsertStandingAnswer(m, "固定口径问题", "固定答案", [], now=NOW)
        assert sa.lookupStandingAnswer(m, "固定口径问题") is not None
        # 作用域残缺（agent_id 清空）→ 不命中
        m._agent_id = ""
        assert sa.lookupStandingAnswer(m, "固定口径问题") is None
    finally:
        sa.setStandingGate(False)


def test_crossUserNoLeak(tmp_path):
    """隔离：A 用户写入的常驻答案，B 用户查询不命中（管理员不自动共享）。"""
    from neurova.cognitive_layers.memory_layer import standing_answers as sa

    a = _mgr(tmp_path, agent_id="c3", name="c3a.db")
    a._neuser_id = "alice"
    sa.setStandingGate(True)
    try:
        sa.upsertStandingAnswer(a, "项目代号是什么", "星轨", [], now=NOW)
        assert sa.lookupStandingAnswer(a, "项目代号是什么") is not None
        b = _mgr(tmp_path, agent_id="c3", name="c3b.db")
        b._neuser_id = "bob"
        assert sa.lookupStandingAnswer(b, "项目代号是什么") is None
    finally:
        sa.setStandingGate(False)


def test_defaultGateOffMeansNoHit(tmp_path):
    """门控：NEUROVA_STANDING_ANSWERS 未开时 lookup 直通 None（零行为变化）。"""
    from neurova.cognitive_layers.memory_layer import standing_answers as sa

    m = _mgr(tmp_path)
    sa.upsertStandingAnswer(m, "问题", "答案", [], now=NOW)
    # 门默认 off：lookup 直通 None（写入面不受门控——先落行，开门即生效）
    assert sa.lookupStandingAnswer(m, "问题") is None
    sa.setStandingGate(True)
    try:
        assert sa.lookupStandingAnswer(m, "问题") is not None
    finally:
        sa.setStandingGate(False)


def test_refreshRebuildsFromMemories(tmp_path):
    """刷新：从 change_or_new 记忆重建常驻答案，basedOn 指向源行，桶间不互引。"""
    from neurova.cognitive_layers.memory_layer import standing_answers as sa

    m = _mgr(tmp_path)
    m.remember(content="用户偏好在周二上午处理代码评审", memory_type="episodic")
    m.remember(content="用户偏好用暗色主题", memory_type="episodic")
    sa.setStandingGate(True)
    try:
        questions = sa.refreshStandingAnswers(m, now=NOW)
        assert questions, "刷新应写下常驻答案"
        hit = sa.lookupStandingAnswer(m, questions[0])
        assert hit is not None
        assert all(
            bid in {mem.id for mem in m._memories.values()} for bid in hit["based_on"]
        ), f"basedOn 必须指向本作用域真实源行：{hit['based_on']}"
    finally:
        sa.setStandingGate(False)


def test_injectorShortCircuitOnHit(tmp_path, monkeypatch):
    """消费面：injector 命中常驻表时零检索调用（打点断言）。"""
    from neurova.cognitive_layers.memory_layer import standing_answers as sa

    m = _mgr(tmp_path)
    sa.setStandingGate(True)
    try:
        sa.upsertStandingAnswer(m, "报销审批流程", "双签", ["mem-1"], now=NOW)
        from neurova.context.injector import UnifiedContextInjector

        injector = UnifiedContextInjector.__new__(UnifiedContextInjector)
        injector._memory_manager = m
        injector._logger = __import__("logging").getLogger("t3-test")
        calls = {"recall": 0}
        original_recall = m.recall

        def counting_recall(*args, **kwargs):
            calls["recall"] += 1
            return original_recall(*args, **kwargs)

        monkeypatch.setattr(m, "recall", counting_recall)
        rows = injector.retrieve_memories("报销审批流程", limit=5)
        assert calls["recall"] == 0, f"命中常驻表不得触发检索（{calls['recall']} 次）"
        assert rows and any("双签" in str(r.get("content", "")) for r in rows)
    finally:
        sa.setStandingGate(False)
