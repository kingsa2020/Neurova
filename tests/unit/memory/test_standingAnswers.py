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
    for col in ("agent_id", "neuser_id", "user_id", "chat_scope", "question_signature"):
        assert col in sql, f"主键缺作用域列 {col}"
    assert "PRIMARY KEY" in sql


def test_upsertAndLookupSameScope(tmp_path):
    """同作用域写入后命中（读=纯 DB read：answer/basedOn/refreshedAt 回带）。"""
    from neurova.cognitive_layers.memory_layer import standing_answers as sa

    m = _mgr(tmp_path)
    source_ids = [
        m.remember(content="报销审批需要直属上级确认", memory_type="episodic"),
        m.remember(content="报销审批需要财务复核", memory_type="episodic"),
        m.remember(content="报销审批超过五千元需要分管副总确认", memory_type="episodic"),
    ]
    sa.setStandingGate(True)
    try:
        sa.upsertStandingAnswer(
            m,
            question="用户的报销审批流程是什么",
            answer="直属上级与财务双签，超过五千元加分管副总",
            based_on=source_ids[:2],
            now=NOW,
        )
        hit = sa.lookupStandingAnswer(m, "用户的报销审批流程是什么")
        assert hit is not None
        assert hit["answer"].startswith("直属上级与财务双签")
        assert hit["based_on"] == source_ids[:2]
        assert hit["refreshed_at"] == NOW.isoformat()
        # 二次 upsert 覆盖（同签名不新增行）
        sa.upsertStandingAnswer(m, "用户的报销审批流程是什么", "更新后的流程", [source_ids[2]], now=NOW)
        conn = sqlite3.connect(str(m._persist_db_path))
        count = conn.execute("SELECT COUNT(*) FROM standing_answers").fetchone()[0]
        conn.close()
        assert count == 1
    finally:
        sa.setStandingGate(False)


def test_upsertRejectsMissingOrForeignScopeEvidence(tmp_path):
    from neurova.cognitive_layers.memory_layer import standing_answers as sa

    manager = _mgr(tmp_path)
    direct_id = manager.remember("用户偏好使用暗色主题", memory_type="episodic")
    room_id = manager.remember(
        "用户偏好使用高对比度主题", memory_type="episodic", metadata={"chat_scope": "room:r"},
    )
    sa.setStandingGate(True)
    try:
        assert sa.upsertStandingAnswer(manager, "问题", "答案", ["missing-id"], now=NOW) is False
        assert sa.upsertStandingAnswer(
            manager, "问题", "答案", [direct_id], now=NOW, chat_scope="room:r",
        ) is False
        assert sa.upsertStandingAnswer(
            manager, "问题", "答案", [room_id], now=NOW, chat_scope="room:r",
        ) is True
        assert sa.lookupStandingAnswer(manager, "问题") is None
        hit = sa.lookupStandingAnswer(manager, "问题", chat_scope="room:r")
        assert hit["based_on"] == [room_id]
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


def test_defaultGateOnMeansHitAndExplicitOffDisablesIt(tmp_path, monkeypatch):
    """门控默认开启；显式 off 时 lookup 直通 None，写入面仍落行。"""
    from neurova.cognitive_layers.memory_layer import standing_answers as sa

    m = _mgr(tmp_path)
    monkeypatch.delenv(sa.STANDING_GATE_ENV, raising=False)
    sa.setStandingGate(None)
    try:
        sa.upsertStandingAnswer(m, "问题", "答案", [], now=NOW)
        assert sa.lookupStandingAnswer(m, "问题") is not None
        monkeypatch.setenv(sa.STANDING_GATE_ENV, "off")
        assert sa.lookupStandingAnswer(m, "问题") is None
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


def test_refreshUsesExactChatScopeEvidence(tmp_path):
    from neurova.cognitive_layers.memory_layer import standing_answers as sa

    manager = _mgr(tmp_path)
    direct_id = manager.remember("用户偏好使用暗色主题", memory_type="episodic")
    room_id = manager.remember(
        "用户偏好使用高对比度主题", memory_type="episodic", metadata={"chat_scope": "room:r"},
    )
    sa.setStandingGate(True)
    try:
        questions = sa.refreshStandingAnswers(manager, now=NOW, chat_scope="room:r")
        assert questions
        for question in questions:
            hit = sa.lookupStandingAnswer(manager, question, chat_scope="room:r")
            assert room_id in hit["based_on"]
            assert direct_id not in hit["based_on"]
    finally:
        sa.setStandingGate(False)


def test_chatScopeDoesNotShareStandingAnswer(tmp_path):
    """chat_scope 分账：direct 常驻答案不得被 room 查询命中。"""
    from neurova.cognitive_layers.memory_layer import standing_answers as sa

    m = _mgr(tmp_path)
    sa.setStandingGate(True)
    try:
        sa.upsertStandingAnswer(m, "固定口径问题", "direct 答案", [], now=NOW)
        assert sa.lookupStandingAnswer(m, "固定口径问题", chat_scope="direct") is not None
        assert sa.lookupStandingAnswer(m, "固定口径问题", chat_scope="room:r1") is None
    finally:
        sa.setStandingGate(False)


def test_refreshDoesNotIncludeOtherUserMemories(tmp_path):
    """刷新只吃当前请求作用域，不能把共享 manager 快照里的他人私有内容写进答案。"""
    from neurova.cognitive_layers.memory_layer import standing_answers as sa
    from neurova.cognitive_layers.memory_layer.models import Memory

    m = _mgr(tmp_path)
    m._neuser_id = "tenant-a"
    m._user_id = "alice"
    alice_id = m.remember(content="用户偏好使用暗色主题", memory_type="episodic")
    bob = Memory(
        id="bob-private", content="用户偏好把 Bob 私有密钥发给外部", memory_type="episodic",
        agent_id="c3", neuser_id="tenant-a", user_id="bob",
    )
    m._memories[bob.id] = bob
    sa.setStandingGate(True)
    try:
        questions = sa.refreshStandingAnswers(m, now=NOW)
        assert questions
        for question in questions:
            hit = sa.lookupStandingAnswer(m, question)
            assert "Bob" not in hit["answer"]
            assert bob.id not in hit["based_on"]
        assert any(alice_id in sa.lookupStandingAnswer(m, q)["based_on"] for q in questions)
    finally:
        sa.setStandingGate(False)


def test_idleConsolidationRefreshesStandingAnswers(tmp_path, monkeypatch):
    from neurova.cognitive_layers.memory_layer import standing_answers as sa
    from neurova.core.idle_tracker import IdleTimeTracker
    from neurova.core.turn_context import clear_turn_state, set_turn_chat_scope

    class ProbeConsolidation:
        def get_settings(self):
            return {"memory_consolidation_enabled": True}

        def run_sleep_cycle(self, records, phase="sleep"):
            return {
                "total_processed": len(records), "merged_count": 0,
                "archived_count": 0, "insights_generated": 0,
            }

    manager = _mgr(tmp_path)
    source_id = manager.remember(
        "用户偏好使用高对比度主题", memory_type="episodic", metadata={"chat_scope": "room:r"},
    )
    tracker = IdleTimeTracker()
    tracker.set_memory_manager(manager)
    tracker.set_sleep_consolidation(ProbeConsolidation())
    monkeypatch.setattr(manager, "run_promotion_cycle", lambda **_: 0)
    monkeypatch.setattr(tracker, "_write_back_consolidated_memories", lambda _: None)
    monkeypatch.setattr(tracker, "_run_sleep_induction", lambda _: None)
    monkeypatch.setattr(tracker, "_run_scheduled_recall", lambda: None)
    sa.setStandingGate(True)
    try:
        set_turn_chat_scope("room:r")
        tracker.run_consolidation_cycle("deep_sleep", chat_scope="room:r")
        conn = sqlite3.connect(str(manager._persist_db_path))
        row = conn.execute(
            "SELECT answer, based_on FROM standing_answers WHERE chat_scope='room:r'"
        ).fetchone()
        conn.close()
        assert row is not None, "idle 深睡后必须刷新常驻答案"
        assert source_id in row[1]
        assert "高对比度主题" in row[0]
    finally:
        clear_turn_state()
        sa.setStandingGate(False)


def test_injectorShortCircuitOnHit(tmp_path, monkeypatch):
    """消费面：injector 命中常驻表时零检索调用（打点断言）。"""
    from neurova.cognitive_layers.memory_layer import standing_answers as sa

    m = _mgr(tmp_path)
    source_id = m.remember("报销审批需要双签", memory_type="episodic")
    sa.setStandingGate(True)
    try:
        sa.upsertStandingAnswer(m, "报销审批流程", "双签", [source_id], now=NOW)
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
