# -*- coding: utf-8 -*-
"""P0-3 冲突合并/旧件保护/工作类型/待审闭环测试（先红后绿）。"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from neurova.cognitive_layers.memory_layer.manager import MemoryManager
from neurova.llm_client import LLMResponse
from neurova.memory.conflict_merge import (
    MERGE_PROMPT_VERSION,
    applyConflictMergeDecisions,
    buildConflictMergePrompt,
    isOlderEvent,
    normalizeWorkType,
    parseConflictMergeDecisions,
    supersedeMergedTargets,
)
from neurova.memory.pending_memory import PendingMemoryStore


def testNormalizeWorkTypeMapsToExistingClosedEnums():
    assert normalizeWorkType("work_fact", "fact") == ("semantic", "knowledge", "work_fact")
    assert normalizeWorkType("work_task", "fact") == ("episodic", "experience", "work_task")
    assert normalizeWorkType("work_method", "fact") == ("procedural", "experience", "work_method")
    assert normalizeWorkType("work_artifact", "fact") == ("semantic", "tool_usage", "work_artifact")
    # 非 work 类型原样保留；显式 subtype 优先
    assert normalizeWorkType("semantic", "fact") == ("semantic", "fact", "")
    assert normalizeWorkType("semantic", "fact", "work_method") == ("procedural", "experience", "work_method")
    assert normalizeWorkType("bogus", "") == ("semantic", "fact", "")


def testOlderEventProtectionComparesIsoDates():
    assert isOlderEvent("2025-01-01", {"occurred_at": "2026-01-01T00:00:00+00:00"}) is True
    assert isOlderEvent("2026-02-01", {"occurred_at": "2026-01-01T00:00:00+00:00"}) is False
    assert isOlderEvent("", {"occurred_at": "2026-01-01T00:00:00+00:00"}) is False
    assert isOlderEvent("2025-01-01", {}) is False
    assert isOlderEvent("2025-01-01", {"created_at": "2026-01-01T00:00:00+00:00"}) is True


def testParseAndApplyMergeDecisionsWithOldGuard():
    candidates = [
        {"content": "新候选一", "category": "fact", "memory_type": "semantic",
         "event_time": "2026-02-01", "entities": ["项目"]},
        {"content": "重复候选", "category": "fact", "memory_type": "semantic"},
        {"content": "旧事重提", "category": "fact", "memory_type": "semantic",
         "event_time": "2025-01-01", "entities": ["项目"]},
    ]
    pool = [
        {"id": "m_old", "content": "既有事实", "category": "fact", "memory_type": "semantic",
         "occurred_at": "2026-01-01T00:00:00+00:00"},
    ]
    prompt = buildConflictMergePrompt(candidates, pool)
    assert MERGE_PROMPT_VERSION in prompt
    assert "m_old" in prompt and "新候选一" in prompt
    assert "store" in prompt and "skip" in prompt and "merge" in prompt and "update" in prompt
    assert "旧" in prompt and "禁止" in prompt or "不得" in prompt

    decisionsText = json.dumps([
        {"index": 0, "action": "update", "target_ids": ["m_old"],
         "content": "合并后的新事实", "category": "knowledge", "memory_type": "semantic",
         "subtype": "work_fact"},
        {"index": 1, "action": "skip", "target_ids": []},
        {"index": 2, "action": "update", "target_ids": ["m_old"], "content": "不该覆盖新事实"},
    ], ensure_ascii=False)
    decisions = parseConflictMergeDecisions(decisionsText, len(candidates))
    merged = applyConflictMergeDecisions(candidates, pool, decisions, promptText=prompt)
    # 0：merge/update 生效，附 provenance 与 subtype 映射
    assert merged[0]["content"] == "合并后的新事实"
    assert merged[0]["proposed_action"] == "update"
    assert merged[0]["target_ids"] == ["m_old"]
    assert merged[0]["subtype"] == "work_fact"
    assert merged[0]["memory_type"] == "semantic" and merged[0]["category"] == "knowledge"
    prov = merged[0]["distill_metadata"]["distill_provenance"]
    assert prov["merge_prompt_version"] == MERGE_PROMPT_VERSION
    assert prov["action"] == "update" and prov["targets"] == ["m_old"]
    assert len(prov["merge_prompt_sha256"]) >= 16
    # 2：旧事件时间禁止 update 覆盖较新目标 → 降级为独立 store
    assert merged[2]["proposed_action"] == "store"
    assert merged[2]["target_ids"] == []
    assert "旧事重提" in merged[2]["content"]
    # skip 项由调用方过滤（返回 keep=False 标记）
    assert merged[1].get("proposed_action") == "skip"


def testParseDecisionsFallsBackOnMalformedText():
    with pytest.raises(ValueError):
        parseConflictMergeDecisions("not json", 2)
    decisions = parseConflictMergeDecisions('[{"index": 0, "action": "bogus"}]', 2)
    assert decisions[0]["action"] == "store"
    assert decisions[1]["action"] == "store"


def testPendingStoreStoresMergeFieldsAndValidatesAction(tmp_path):
    store = PendingMemoryStore(str(tmp_path / "pending.db"))
    rec = store.propose(
        "合并后的内容", category="knowledge", memory_type="semantic",
        proposed_by="distiller", proposed_action="merge", target_memory_id="m_old",
        merged_from=["m_old", "m_old2"], metadata={"work_subtype": "work_fact"},
        scope=("agent-a", "alice", "alice", "direct"),
    )
    assert rec["proposed_action"] == "merge"
    assert rec["target_memory_id"] == "m_old"
    assert rec["merged_from"] == ["m_old", "m_old2"]
    assert rec["metadata"]["work_subtype"] == "work_fact"

    reloaded = PendingMemoryStore(str(tmp_path / "pending.db")).get(rec["id"])
    assert reloaded["merged_from"] == ["m_old", "m_old2"]
    assert reloaded["metadata"]["work_subtype"] == "work_fact"

    with pytest.raises(ValueError):
        store.propose("x", proposed_by="distiller", proposed_action="bogus",
                      scope=("agent-a", "alice", "alice", "direct"))
    with pytest.raises(ValueError):
        store.propose("x", proposed_by="distiller", proposed_action="merge",
                      merged_from=[], scope=("agent-a", "alice", "alice", "direct"))


def testSupersedeMergedTargetsWritesLineageAndForgetsOldRows(tmp_path):
    manager = MemoryManager(db_path=str(tmp_path / "mem.db"), agent_id="agt")
    with manager.request_scope(neuser_id="alice", user_id="alice"):
        old1 = manager.remember("旧事实一", category="knowledge", memory_type="semantic")
        old2 = manager.remember("旧事实二", category="knowledge", memory_type="semantic")
        newId = manager.remember("合并后的新事实", category="knowledge", memory_type="semantic")
        done = supersedeMergedTargets(manager, [old1, old2], newId, basis="llm_merge")
        assert sorted(done) == sorted([old1, old2])
        row1 = manager.get_memory(old1)
        assert row1["lifecycle_stage"] == "forgotten"
        disc = (row1.get("metadata") or {}).get("memoryDiscipline") or {}
        assert disc.get("status") == "superseded" and disc.get("supersededBy") == newId
        assert disc.get("supersededBasis") == "llm_merge"


class _ScriptedLlm:
    def __init__(self, responses):
        self._responses = list(responses)
        self.prompts = []

    async def chat(self, messages, **kwargs):
        prompt = messages[-1]["content"]
        self.prompts.append(prompt)
        text = self._responses.pop(0) if self._responses else "[]"
        return {"success": True, "response": LLMResponse(
            content=text, model="fake-llm", usage={"prompt_tokens": 1, "completion_tokens": 1},
        )}


def _seedExisting(manager):
    with manager.request_scope(neuser_id="alice", user_id="alice"):
        return manager.remember(
            "项目约定先读档再开工", category="conversation", memory_type="episodic",
            occurred_at="2026-01-01T00:00:00+00:00",
        )


@pytest.mark.asyncio
async def testDistillerMergesAgainstExistingWithProvenance(tmp_path, monkeypatch):
    from neurova.memory import distiller

    store = PendingMemoryStore(str(tmp_path / "pending.db"))
    monkeypatch.setattr(distiller, "get_pending_memory_store", lambda: store)
    manager = MemoryManager(db_path=str(tmp_path / "mem.db"), agent_id="agt")
    existingId = _seedExisting(manager)
    llm = _ScriptedLlm([
        json.dumps([{
            "content": "项目约定先读档再开工后写代码", "category": "fact",
            "memory_type": "work_method", "event_time": "2026-02-01",
            "entities": ["项目"],
        }], ensure_ascii=False),
        json.dumps([{
            "index": 0, "action": "update", "target_ids": [existingId],
            "content": "项目约定先读档，再开工写代码", "category": "experience",
            "memory_type": "procedural", "subtype": "work_method",
        }], ensure_ascii=False),
    ])
    agent = SimpleNamespace(
        config=SimpleNamespace(agent_id="agt"), memory_manager=manager, llm_client=llm,
    )
    result = await distiller.distillTurnMemory(
        agent, user_input="项目约定先读档再开工后写代码", reply="已记下项目约定",
        session_id="s1", scope=("agt", "alice", "alice", "direct"),
    )
    assert result.get("candidates") == 1 and result.get("submitted") == 1, result
    assert len(llm.prompts) == 2, llm.prompts
    pending = store.list_pending(proposed_by="distiller", scope=("agt", "alice", "alice", "direct"))
    assert len(pending) == 1
    rec = pending[0]
    assert rec["proposed_action"] == "update"
    assert rec["target_memory_id"] == existingId
    assert rec["merged_from"] == [existingId]
    assert rec["content"] == "项目约定先读档，再开工写代码"
    assert rec["memory_type"] == "procedural" and rec["category"] == "experience"
    assert rec["metadata"]["work_subtype"] == "work_method"
    prov = rec["metadata"]["distill_provenance"]
    assert prov["merge_prompt_version"] == MERGE_PROMPT_VERSION
    assert prov["action"] == "update" and prov["targets"] == [existingId]


@pytest.mark.asyncio
async def testDistillerOldEventUpdateDowngradedToStore(tmp_path, monkeypatch):
    from neurova.memory import distiller

    store = PendingMemoryStore(str(tmp_path / "pending.db"))
    monkeypatch.setattr(distiller, "get_pending_memory_store", lambda: store)
    manager = MemoryManager(db_path=str(tmp_path / "mem.db"), agent_id="agt")
    existingId = _seedExisting(manager)
    llm = _ScriptedLlm([
        json.dumps([{
            "content": "项目更早先读档约定", "category": "fact",
            "memory_type": "semantic", "event_time": "2025-01-01", "entities": ["项目"],
        }], ensure_ascii=False),
        json.dumps([{
            "index": 0, "action": "update", "target_ids": [existingId],
            "content": "项目更早先读档约定", "category": "fact", "memory_type": "semantic",
        }], ensure_ascii=False),
    ])
    agent = SimpleNamespace(
        config=SimpleNamespace(agent_id="agt"), memory_manager=manager, llm_client=llm,
    )
    await distiller.distillTurnMemory(
        agent, user_input="项目更早先读档约定的补充说明文字", reply="收到并记住该约定",
        session_id="s2", scope=("agt", "alice", "alice", "direct"),
    )
    pending = store.list_pending(proposed_by="distiller", scope=("agt", "alice", "alice", "direct"))
    assert len(pending) == 1
    assert pending[0]["proposed_action"] == "store"
    assert pending[0]["target_memory_id"] == ""
    assert pending[0]["merged_from"] == []
