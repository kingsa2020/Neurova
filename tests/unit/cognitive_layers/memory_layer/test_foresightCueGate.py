# -*- coding: utf-8 -*-
"""M3：foresight 线索必须“先验证、后进索引”。

红线：
- 未验证（hit/miss 均为 0）的 foresight 不得进 `cueRowsForIndex` / `cueTextsByMemory`；
- hypernym/situation 不受影响；
- 验证命中率 < 阈值后重新被挡；
- 验证写 hit/miss 与 verified_at，零验证标 unevidenced。
"""
from __future__ import annotations

import os

import pytest

from neurova.cognitive_layers.memory_layer.association_cues import (
    deriveForesightCues,
)
from neurova.cognitive_layers.memory_layer.manager import MemoryManager


@pytest.fixture
def manager(tmp_path):
    instance = MemoryManager(
        db_path=os.path.join(str(tmp_path), "foresight.db"),
        agent_id="foresight_gate",
        enable_buffer=False,
    )
    yield instance
    instance.close()


def _insert(manager, memoryId, scope, **cue):
    payload = {
        "cue_text": "下周二傍晚可能没空",
        "cue_kind": "foresight",
        "cue_source": "rule",
        "confidence": 0.4,
        "norm_key": "foresight_gate_key",
        "predicted_for": "下周二",
    }
    payload.update(cue)
    manager._associationCues.replaceForMemory(
        memoryId, [payload], scope=scope, createdAt="2026-12-13T00:00:00+00:00"
    )


def testForesightRuleDerivesFromScheduledEvent():
    cues = deriveForesightCues("下周二游泳训练")

    assert len(cues) == 1
    assert cues[0]["cue_kind"] == "foresight"
    assert cues[0]["predicted_for"] == "下周二"
    assert "下周二" in cues[0]["cue_text"]


def testForesightRuleIgnoresCasualContent():
    assert deriveForesightCues("今天天气不错") == []


def testRememberAttachesUnverifiedForesightCue(manager):
    memoryId = manager.remember(content="下周二游泳训练", memory_type="episodic")

    listed = manager.get_associationCues(memoryId)
    foresight = [cue for cue in listed if cue["cue_kind"] == "foresight"]

    assert foresight, "计划类记忆应派生 foresight 线索"
    assert foresight[0]["verification_state"] == "unevidenced"


def testLaterTurnVerifiesPriorForesight(manager):
    planId = manager.remember(content="下周二游泳训练", memory_type="episodic")
    scope = (
        manager._memories[planId].neuser_id,
        manager._memories[planId].user_id,
    )
    cue = next(
        item for item in manager.get_associationCues(planId)
        if item["cue_kind"] == "foresight"
    )
    assert cue["verification_state"] == "unevidenced"

    manager.remember(content="下周二临时有事，可能没空", memory_type="episodic")

    verified = next(
        item for item in manager.get_associationCues(planId)
        if item["norm_key"] == cue["norm_key"]
    )
    assert verified["verification_state"] == "verified"
    assert verified["hit_count"] == 1
    rows = manager._associationCues.cueRowsForIndex(scope, 100)
    assert any(row["cue_kind"] == "foresight" for row in rows)


def testUnverifiedForesightIsNotIndexed(manager):
    memoryId = manager.remember(content="下周二游泳训练", memory_type="episodic")
    memory = manager._memories[memoryId]
    scope = (memory.neuser_id, memory.user_id)
    _insert(manager, memoryId, scope)

    rows = manager._associationCues.cueRowsForIndex(scope, 100)
    texts = manager._associationCues.cueTextsByMemory(scope)

    assert all(row["cue_kind"] != "foresight" for row in rows)
    assert "下周二傍晚可能没空" not in texts.get(memoryId, [])


def testVerifiedForesightEntersIndexAndMissesDropIt(manager):
    memoryId = manager.remember(content="下周二游泳训练", memory_type="episodic")
    memory = manager._memories[memoryId]
    scope = (memory.neuser_id, memory.user_id)
    _insert(manager, memoryId, scope)
    cueId = f"cue_foresight_gate_key_{memoryId}"

    assert manager._associationCues.verifyForesight(
        cueId, hit=True, verifiedAt="2026-12-13T01:00:00+00:00", scope=scope
    )
    rows = manager._associationCues.cueRowsForIndex(scope, 100)
    assert any(row["cue_kind"] == "foresight" for row in rows)

    assert manager._associationCues.verifyForesight(
        cueId, hit=False, verifiedAt="2026-12-13T02:00:00+00:00", scope=scope
    )
    rows = manager._associationCues.cueRowsForIndex(scope, 100)
    assert all(row["cue_kind"] != "foresight" for row in rows)


def testStaleForesightExpiresToMissAndLeavesIndex(manager):
    memoryId = manager.remember(content="下周二游泳训练", memory_type="episodic")
    memory = manager._memories[memoryId]
    scope = (memory.neuser_id, memory.user_id)
    cue = next(
        item for item in manager.get_associationCues(memoryId)
        if item["cue_kind"] == "foresight"
    )

    from datetime import datetime, timedelta, timezone

    future = (datetime.now(timezone.utc) + timedelta(days=15)).isoformat()
    expired = manager._associationCues.expireStaleForesightCues(
        scope, now=future, maxAgeDays=14,
    )

    assert expired == 1
    listed = next(
        item for item in manager.get_associationCues(memoryId)
        if item["norm_key"] == cue["norm_key"]
    )
    assert listed["miss_count"] == 1
    assert listed["verification_state"] == "verified"
    rows = manager._associationCues.cueRowsForIndex(scope, 100)
    assert all(row["cue_kind"] != "foresight" for row in rows)


def testHypernymCueIsNeverFiltered(manager):
    memoryId = manager.remember(content="下周二游泳训练", memory_type="episodic")
    memory = manager._memories[memoryId]
    scope = (memory.neuser_id, memory.user_id)
    _insert(
        manager,
        memoryId,
        scope,
        cue_text="经历",
        cue_kind="hypernym",
        norm_key="hypernym_gate_key",
        predicted_for="",
    )

    rows = manager._associationCues.cueRowsForIndex(scope, 100)

    assert any(row["cue_text"] == "经历" for row in rows)


def testListReportsUnevidencedThenVerificationCounts(manager):
    memoryId = manager.remember(content="下周二游泳训练", memory_type="episodic")
    memory = manager._memories[memoryId]
    scope = (memory.neuser_id, memory.user_id)
    _insert(manager, memoryId, scope)

    listed = manager.get_associationCues(memoryId)
    foresight = next(cue for cue in listed if cue["cue_kind"] == "foresight")
    assert foresight["verification_state"] == "unevidenced"

    cueId = f"cue_foresight_gate_key_{memoryId}"
    manager._associationCues.verifyForesight(
        cueId, hit=True, verifiedAt="2026-12-13T01:00:00+00:00", scope=scope
    )
    listed = manager.get_associationCues(memoryId)
    foresight = next(cue for cue in listed if cue["cue_kind"] == "foresight")
    assert foresight["verification_state"] == "verified"
    assert foresight["hit_count"] == 1
