# -*- coding: utf-8 -*-
"""C1：增量巩固确定性 triage（超越计划批次三）。

问题：睡眠归纳（sleep_induction）的选材池没有「值不值得归纳」的分级——
chatter（寒暄/超短句）与 restates（既有行的重述）也进聚簇候选，夜间批
做无效功；对照批（reference_ag）的 triage 用决策模型省钱，本仓的超越点
是**确定性分级**（复用内容门归一化命中与 judgeClauseConflict 单源，零模
型调用——比对方的 0.8B 判决器更省更稳）。

判据复用（教义 6 单源）：restates=同作用域内容门归一化命中既有行；
change-or-new=judgeClauseConflict 命中（冲突=新语义）或无既有命中；
chatter=超短/寒暄词表（triage 领域资产，非第二份相似度）。

隔离：triage 只在**同一三元组作用域内**比对（先收窄候选再判）；跨作用域
记忆永不互判（对方 shared scope 全局合并语义不学）。

消费方：sleep_induction 选材过滤（只吃 change-or-new 篮子）——把「值不
值得归纳」的判断从夜间批挪到写入瞬间（增量巩固的确定性形态）。
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from neurova.cognitive_layers.memory_layer.manager import MemoryManager

pytestmark = pytest.mark.timeout(300)

NOW = datetime(2026, 11, 30, 8, 0, 0, tzinfo=timezone.utc)


def _mgr(tmp_path, agent_id="c1"):
    m = MemoryManager(db_path=str(tmp_path / "c1.db"), agent_id=agent_id, enable_buffer=False)
    m._hit_writeback = False
    return m


def test_chatterClassified(tmp_path):
    """寒暄/超短句 → chatter（不进归纳篮子）。"""
    m = _mgr(tmp_path)
    from neurova.cognitive_layers.memory_layer.consolidation_triage import triageMemory

    for content in ("好的", "嗯嗯", "哈哈", "ok", "收到", "谢谢啦"):
        mem_id = m.remember(content=content, memory_type="episodic")
        mem = m._memories.get(mem_id) or m.get_memory(mem_id)
        verdict = triageMemory(m, mem)
        assert verdict.kind == "chatter", f"「{content}」应判 chatter，得 {verdict.kind}"


def test_restatesClassified(tmp_path):
    """重述的架构表达=内容门合并（同键只一行）；restates 判据防御既有漏网。

    本仓内容门保证同作用域同键只一行——重述写入事件合并到首行（second==
    first），首行的 triage 是 change_or_new（它当时是新内容）。restates 类
    防御「index 命中他人 id」的漏网形态（历史行/跨路写入）。
    """
    m = _mgr(tmp_path)
    from neurova.cognitive_layers.memory_layer.consolidation_triage import triageMemory

    first = m.remember(content="项目部署采用蓝绿发布策略", memory_type="episodic")
    first_verdict = triageMemory(m, m._memories.get(first))
    assert first_verdict.kind == "change_or_new"
    # 同作用域再写同内容：内容门命中既有行返回同一 id（合并语义）
    second = m.remember(content="项目部署采用蓝绿发布策略", memory_type="episodic")
    assert second == first
    # restates 的防御分支：手工构造 index 命中他人 id 的行（漏网形态）
    other = m._memories.get(first)
    m._content_index[m._content_gate_key(other)] = "another-row-id"
    verdict = triageMemory(m, other)
    assert verdict.kind == "restates", f"命中他人 id 应判 restates，得 {verdict.kind}"


def test_changeOrNewClassified(tmp_path):
    """冲突内容（judgeClauseConflict 命中）与全新内容 → change_or_new。"""
    m = _mgr(tmp_path)
    from neurova.cognitive_layers.memory_layer.consolidation_triage import triageMemory

    m.remember(content="数据库部署在阿里云上海区", memory_type="episodic")
    # 冲突行（同对象取值互斥）
    conflict = m.remember(content="数据库部署在阿里云北京区", memory_type="episodic")
    v1 = triageMemory(m, m._memories.get(conflict))
    assert v1.kind == "change_or_new"
    # 全新内容
    fresh = m.remember(content="客服热线改为 400-900-5678", memory_type="episodic")
    v2 = triageMemory(m, m._memories.get(fresh))
    assert v2.kind == "change_or_new"


def test_triageScopeIsolation(tmp_path):
    """隔离：跨 agent 作用域的同内容不互判 restate（B 库首写仍是 change_or_new）。"""
    from neurova.cognitive_layers.memory_layer.consolidation_triage import triageMemory

    a = _mgr(tmp_path, agent_id="c1a")
    b = _mgr(tmp_path / "b", agent_id="c1b")
    a.remember(content="发货地址是深圳仓", memory_type="episodic")
    b_id = b.remember(content="发货地址是深圳仓", memory_type="episodic")
    verdict = triageMemory(b, b._memories.get(b_id))
    assert verdict.kind == "change_or_new", (
        "跨作用域的同内容不得互判 restates（对方 shared scope 全局合并语义不学）"
    )


def test_triageCallsSharedConflictJudgeOnlyWithinExactScope(tmp_path, monkeypatch):
    from neurova.cognitive_layers.memory_layer import conflict
    from neurova.cognitive_layers.memory_layer.consolidation_triage import triageMemory

    manager = _mgr(tmp_path)
    manager.remember("数据库部署在阿里云上海区", memory_type="episodic", metadata={"chat_scope": "direct"})
    room_id = manager.remember(
        "数据库部署在阿里云北京区", memory_type="episodic", metadata={"chat_scope": "room:r"},
    )
    calls = []

    def judge(left, right):
        calls.append((left, right))
        return ("attribute_conflict", left, right, "测试冲突")

    monkeypatch.setattr(conflict, "judgeClauseConflict", judge)
    verdict = triageMemory(manager, manager._memories[room_id])
    assert calls == [], "direct 记忆不得参与 room 候选的冲突判定"
    assert verdict.kind == "change_or_new"
    assert verdict.reason == "no_prior_candidate"

    direct_id = manager.remember("数据库部署在阿里云北京区", memory_type="episodic")
    calls.clear()
    verdict = triageMemory(manager, manager._memories[direct_id])
    assert len(calls) == 1
    assert "上海区" in calls[0][0] and "北京区" in calls[0][1]
    assert verdict.reason.startswith("conflict:")


def test_triageResultRecordedInMetadata(tmp_path):
    """triage 结果落 metadata._triage（读方可审计，不留只算不记的隐式判断）。"""
    m = _mgr(tmp_path)
    from neurova.cognitive_layers.memory_layer.consolidation_triage import (
        recordTriage,
        triageMemory,
    )

    mem_id = m.remember(content="每周五下午同步发布节奏", memory_type="episodic")
    mem = m._memories.get(mem_id)
    verdict = triageMemory(m, mem)
    recordTriage(m, mem, verdict)
    meta = m._memories.get(mem_id).metadata
    assert meta.get("_triage", {}).get("kind") == verdict.kind


def test_sleepInductionFiltersChatter(tmp_path):
    """消费面闭环：sleep_induction 选材跳过 chatter 行（只吃 change_or_new）。"""
    from neurova.cognitive_layers.memory_layer import sleep_induction
    from neurova.cognitive_layers.memory_layer.consolidation_triage import (
        recordTriage,
        triageMemory,
    )

    m = _mgr(tmp_path)
    chatter_id = m.remember(content="好的", memory_type="episodic")
    useful_id = m.remember(
        content="用户偏好在周二上午处理代码评审", memory_type="episodic"
    )
    for mid in (chatter_id, useful_id):
        mem = m._memories.get(mid)
        recordTriage(m, mem, triageMemory(m, mem))
    candidates = sleep_induction.filterTriaged(m._memories.values())
    kinds = {c.id: getattr(c, "id", None) for c in candidates}
    assert chatter_id not in [c.id for c in candidates], "chatter 行不得进归纳篮子"
    assert useful_id in [c.id for c in candidates], "change_or_new 行应保留"
