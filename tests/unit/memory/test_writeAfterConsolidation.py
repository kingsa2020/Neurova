# -*- coding: utf-8 -*-
"""HS-26 写后自动巩固批窗红灯/守卫测试。

契约：
1. 默认 off：开关未设/假值零行为、零步骤、零账本条目；
2. 每 N 轮触发一次批窗：轮次计数按作用域隔离，触发后执行轻量巩固
   （常驻答案刷新 + 同作用域近重复对账）并记 HS-17 consolidate 操作账本与 stats；
3. 成本/频率门：候选源上限（预算门）、冷却时间、每小时次数上限；
4. 源存活校验：失效候选源计数跳过；观察态产物含死源证据时不做对账并如实标记；
5. post_chat 写后步骤：默认关跳过；开启后按轮计数触发并回传 stats。
"""
from __future__ import annotations

import asyncio

import pytest

from neurova.cognitive_layers.memory_layer import write_after_consolidation as wa
from neurova.cognitive_layers.memory_layer.dependency_graph import (
    EntityNode,
    get_dependency_graph,
    reset_dependency_graph,
)
from neurova.cognitive_layers.memory_layer.manager import MemoryManager

pytestmark = pytest.mark.timeout(300)

SCOPE = ("agent-wa", "tenant-wa", "user-wa", "direct")
NEAR_A = "每次发布失败后必须立即回滚到上一个稳定版本并记录失败原因操作人以及发生时间"
NEAR_B = "每次发布失败后必须立即回滚到上一个稳定版本并记录失败原因操作人以及发生时段"


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    from neurova.cognitive_layers.memory_layer import standing_answers as sa
    from neurova.cognitive_layers.memory_layer.memory_operation_log import (
        resetMemoryOperationLogStore,
    )

    reset_dependency_graph()
    resetMemoryOperationLogStore()
    wa.resetWriteAfterConsolidationState()
    monkeypatch.setenv("NEUROVA_MEMORY_OPLOG_DB", str(tmp_path / "ops.db"))
    monkeypatch.delenv(wa.WRITE_AFTER_ENV, raising=False)
    monkeypatch.delenv(wa.WRITE_AFTER_EVERY_N_ENV, raising=False)
    monkeypatch.delenv(wa.WRITE_AFTER_COOLDOWN_ENV, raising=False)
    monkeypatch.delenv(wa.WRITE_AFTER_MAX_RUNS_PER_HOUR_ENV, raising=False)
    monkeypatch.delenv("NEUROVA_MEMORY_RECONCILE", raising=False)
    monkeypatch.delenv("NEUROVA_MEMORY_RECONCILE_LLM", raising=False)
    sa.setStandingGate(True)
    sa.setSynthesisGate(False)
    yield
    sa.setStandingGate(None)
    sa.setSynthesisGate(None)
    reset_dependency_graph()
    resetMemoryOperationLogStore()
    wa.resetWriteAfterConsolidationState()


def _mgr(tmp_path, name="wa.db"):
    return MemoryManager(db_path=str(tmp_path / name), agent_id=SCOPE[0], enable_buffer=False)


def _observation(obs_id, pattern, evidence, scope=SCOPE):
    from neurova.cognitive_layers.memory_layer.observation_contract import (
        contractObservationMetadata,
    )

    return EntityNode(
        id=obs_id,
        name=f"产物-{obs_id}",
        entity_type="core_schema",
        agent_id=scope[0],
        neuser_id=scope[1],
        user_id=scope[2],
        chat_scope=scope[3],
        metadata=contractObservationMetadata(
            {
                "pattern": pattern,
                "evidence": list(evidence),
                "scope": list(scope[:3]),
                "induced_at": "2026-12-20T00:00:00+00:00",
                "name": f"产物-{obs_id}",
            },
            scope=scope,
        ),
    )


class TestDefaultOffAndGates:
    def testDefaultOffZeroBehaviorAndNoOperationRecord(self, tmp_path, monkeypatch):
        manager = _mgr(tmp_path)
        monkeypatch.delenv(wa.WRITE_AFTER_ENV, raising=False)
        assert wa.writeAfterConsolidationEnabled() is False
        with manager.request_scope(neuser_id=SCOPE[1], user_id=SCOPE[2]):
            manager.remember("用户偏好使用暗色主题且开启夜间模式", memory_type="episodic")
            result = wa.noteWriteAfterTurn(manager, SCOPE)
        assert result["enabled"] is False and result["triggered"] is False
        stats = wa.writeAfterConsolidationStats()
        assert stats["runs"] == 0 and stats["triggers"] == 0 and stats["turns"] == 0
        from neurova.cognitive_layers.memory_layer.memory_operation_log import (
            getMemoryOperationLogStore,
        )

        entries = getMemoryOperationLogStore().listEntries(scope=SCOPE, limit=20)
        assert not [e for e in entries if e.get("operation") == "consolidate"]

        monkeypatch.setenv(wa.WRITE_AFTER_ENV, "off")
        assert wa.writeAfterConsolidationEnabled() is False
        monkeypatch.setenv(wa.WRITE_AFTER_ENV, "1")
        assert wa.writeAfterConsolidationEnabled() is True

    def testInvalidEnvFallsBackToDefaults(self, monkeypatch):
        monkeypatch.setenv(wa.WRITE_AFTER_EVERY_N_ENV, "0")
        monkeypatch.setenv(wa.WRITE_AFTER_COOLDOWN_ENV, "bad")
        monkeypatch.setenv(wa.WRITE_AFTER_MAX_RUNS_PER_HOUR_ENV, "-3")
        assert wa.writeAfterConsolidationEveryN() == wa.DEFAULT_EVERY_N_TURNS
        assert wa.writeAfterConsolidationCooldownS() == wa.DEFAULT_COOLDOWN_S
        assert wa.writeAfterConsolidationMaxRunsPerHour() == wa.DEFAULT_MAX_RUNS_PER_HOUR


class TestTurnWindowLightweightConsolidation:
    def testEveryNTurnsTriggersStandingRefreshAndReconcile(self, tmp_path, monkeypatch):
        from neurova.cognitive_layers.memory_layer import standing_answers as sa
        from neurova.cognitive_layers.memory_layer.memory_operation_log import (
            getMemoryOperationLogStore,
        )

        manager = _mgr(tmp_path)
        graph = get_dependency_graph()
        with manager.request_scope(neuser_id=SCOPE[1], user_id=SCOPE[2]):
            m1 = manager.remember("用户偏好使用暗色主题且开启夜间模式", memory_type="episodic")
            m2 = manager.remember("用户偏好使用暗色主题且开启护眼模式", memory_type="episodic")
            assert graph.add_entity(_observation("core_schema:wa:1", NEAR_A, [m1]))
            assert graph.add_entity(_observation("core_schema:wa:2", NEAR_B, [m2]))

            monkeypatch.setenv(wa.WRITE_AFTER_ENV, "1")
            monkeypatch.setenv(wa.WRITE_AFTER_EVERY_N_ENV, "2")
            monkeypatch.setenv(wa.WRITE_AFTER_COOLDOWN_ENV, "0")
            monkeypatch.setenv(wa.WRITE_AFTER_MAX_RUNS_PER_HOUR_ENV, "10")

            first = wa.noteWriteAfterTurn(manager, SCOPE, now=1000.0)
            assert first["enabled"] is True and first["triggered"] is False
            assert first["turns"] == 1 and first["needed"] == 2
            second = wa.noteWriteAfterTurn(manager, SCOPE, now=1001.0)
            assert second["triggered"] is True
            assert second["stats"]["runs"] == 1
            assert second["stats"]["standingRefreshed"] >= 1
            assert second["stats"]["reconcileMerged"] >= 1
            hit = sa.lookupStandingAnswer(manager, "我的暗色主题偏好是什么")
            assert hit is not None and "暗色主题" in str(hit.get("answer") or "")
            loser = graph.get_entity("core_schema:wa:2", scope=SCOPE)
            assert loser is not None and (loser.metadata or {}).get("supersededBy")
            stats = wa.writeAfterConsolidationStats()
            assert stats["triggers"] == 1 and stats["runs"] == 1 and stats["turns"] == 2
            entries = getMemoryOperationLogStore().listEntries(
                scope=SCOPE, operation="consolidate", limit=10,
            )
            assert entries and entries[0]["outcome"] == "ok"
            assert "write_after" in entries[0]["reason"]

    def testTurnCountersArePerScope(self, tmp_path, monkeypatch):
        manager = _mgr(tmp_path)
        scopeB = ("agent-wa", "tenant-wa", "user-b", "direct")
        monkeypatch.setenv(wa.WRITE_AFTER_ENV, "1")
        monkeypatch.setenv(wa.WRITE_AFTER_EVERY_N_ENV, "2")
        monkeypatch.setenv(wa.WRITE_AFTER_COOLDOWN_ENV, "0")
        with manager.request_scope(neuser_id=SCOPE[1], user_id=SCOPE[2]):
            a1 = wa.noteWriteAfterTurn(manager, SCOPE, now=1000.0)
        with manager.request_scope(neuser_id=scopeB[1], user_id=scopeB[2]):
            b1 = wa.noteWriteAfterTurn(manager, scopeB, now=1000.0)
        assert a1["triggered"] is False and b1["triggered"] is False
        assert a1["turns"] == 1 and b1["turns"] == 1
        with manager.request_scope(neuser_id=SCOPE[1], user_id=SCOPE[2]):
            a2 = wa.noteWriteAfterTurn(manager, SCOPE, now=1001.0)
        assert a2["triggered"] is True
        assert wa.writeAfterConsolidationStats()["triggers"] == 1


class TestBudgetFrequencyAndSourceAlive:
    def testCooldownAndHourlyFrequencyGates(self, tmp_path, monkeypatch):
        manager = _mgr(tmp_path)
        monkeypatch.setenv(wa.WRITE_AFTER_ENV, "1")
        monkeypatch.setenv(wa.WRITE_AFTER_EVERY_N_ENV, "1")
        monkeypatch.setenv(wa.WRITE_AFTER_COOLDOWN_ENV, "60")
        monkeypatch.setenv(wa.WRITE_AFTER_MAX_RUNS_PER_HOUR_ENV, "10")
        with manager.request_scope(neuser_id=SCOPE[1], user_id=SCOPE[2]):
            r1 = wa.noteWriteAfterTurn(manager, SCOPE, now=1000.0)
            r2 = wa.noteWriteAfterTurn(manager, SCOPE, now=1010.0)
            r3 = wa.noteWriteAfterTurn(manager, SCOPE, now=1061.0)
        assert r1["triggered"] is True
        assert r2["triggered"] is False and r2.get("skipped") == "cooldown"
        assert r3["triggered"] is True
        assert wa.writeAfterConsolidationStats()["skippedCooldown"] == 1

        wa.resetWriteAfterConsolidationState()
        monkeypatch.setenv(wa.WRITE_AFTER_COOLDOWN_ENV, "0")
        monkeypatch.setenv(wa.WRITE_AFTER_MAX_RUNS_PER_HOUR_ENV, "2")
        with manager.request_scope(neuser_id=SCOPE[1], user_id=SCOPE[2]):
            f1 = wa.noteWriteAfterTurn(manager, SCOPE, now=2000.0)
            f2 = wa.noteWriteAfterTurn(manager, SCOPE, now=2100.0)
            f3 = wa.noteWriteAfterTurn(manager, SCOPE, now=2200.0)
        assert f1["triggered"] is True and f2["triggered"] is True
        assert f3["triggered"] is False and f3.get("skipped") == "frequency"
        stats = wa.writeAfterConsolidationStats()
        assert stats["skippedFrequency"] == 1 and stats["runs"] == 2

    def testCandidateBudgetCapAndDeadSourceFiltering(self, tmp_path, monkeypatch):
        from neurova.cognitive_layers.memory_layer import standing_answers as sa

        sa.setStandingGate(False)
        manager = _mgr(tmp_path)
        monkeypatch.setenv(wa.WRITE_AFTER_ENV, "1")
        monkeypatch.setenv(wa.WRITE_AFTER_EVERY_N_ENV, "1")
        monkeypatch.setenv(wa.WRITE_AFTER_COOLDOWN_ENV, "0")
        with manager.request_scope(neuser_id=SCOPE[1], user_id=SCOPE[2]):
            ids = [
                manager.remember(
                    f"项目约定第{index}条：发布前必须检查配置并记录验证结果与负责人",
                    memory_type="episodic",
                )
                for index in range(25)
            ]
            deadId = ids[0]
            assert manager.forget(deadId, soft=True)
            result = wa.noteWriteAfterTurn(manager, SCOPE, now=1000.0)
        assert result["triggered"] is True
        stats = wa.writeAfterConsolidationStats()
        assert stats["sourcesChecked"] == wa.MAX_CANDIDATE_SOURCES
        assert stats["candidateSourcesCapped"] == 5
        assert stats["sourcesDeadSkipped"] >= 1
        assert stats["sourcesAlive"] == stats["sourcesChecked"] - stats["sourcesDeadSkipped"]

    def testDeadObservationSourceSkipsReconcileHonestly(self, tmp_path, monkeypatch):
        manager = _mgr(tmp_path)
        graph = get_dependency_graph()
        with manager.request_scope(neuser_id=SCOPE[1], user_id=SCOPE[2]):
            alive = manager.remember("用户偏好使用暗色主题且开启夜间模式", memory_type="episodic")
            graph.add_entity(_observation("core_schema:wa:dead1", NEAR_A, [alive]))
            graph.add_entity(_observation("core_schema:wa:dead2", NEAR_B, ["missing-dead-source"]))
            monkeypatch.setenv(wa.WRITE_AFTER_ENV, "1")
            monkeypatch.setenv(wa.WRITE_AFTER_EVERY_N_ENV, "1")
            monkeypatch.setenv(wa.WRITE_AFTER_COOLDOWN_ENV, "0")
            result = wa.noteWriteAfterTurn(manager, SCOPE, now=1000.0)
        assert result["triggered"] is True
        assert result["stats"]["reconcileMerged"] == 0
        assert result["stats"]["reconcileSkipped"] == "dead_sources"
        assert wa.writeAfterConsolidationStats()["observationDeadSources"] >= 1
        assert (graph.get_entity("core_schema:wa:dead2", scope=SCOPE).metadata or {}).get("supersededBy") is None


class TestPostChatWriteAfterStep:
    def testStepDisabledSkipsAndEnabledTriggers(self, tmp_path, monkeypatch):
        from neurova.post_chat_pipeline import PostChatPipeline
        from neurova.post_chat_contracts import StepStatus

        manager = _mgr(tmp_path)
        pipeline = PostChatPipeline.__new__(PostChatPipeline)
        pipeline._step_results_store = []
        pipeline._memory_manager = manager
        pipeline._agent = type("Agent", (), {})()
        monkeypatch.delenv(wa.WRITE_AFTER_ENV, raising=False)
        with manager.request_scope(neuser_id=SCOPE[1], user_id=SCOPE[2]):
            disabled = asyncio.run(pipeline._step_write_after_consolidation({}, "sess-1"))
        assert disabled is None
        assert pipeline._step_results[-1].step_name == "write_after_consolidation"
        assert pipeline._step_results[-1].status == StepStatus.SKIPPED

        monkeypatch.setenv(wa.WRITE_AFTER_ENV, "1")
        monkeypatch.setenv(wa.WRITE_AFTER_EVERY_N_ENV, "2")
        monkeypatch.setenv(wa.WRITE_AFTER_COOLDOWN_ENV, "0")
        pipeline._step_results_store = []
        with manager.request_scope(neuser_id=SCOPE[1], user_id=SCOPE[2]):
            manager.remember("用户偏好使用暗色主题且开启夜间模式", memory_type="episodic")
            first = asyncio.run(pipeline._step_write_after_consolidation({}, "sess-1"))
            second = asyncio.run(pipeline._step_write_after_consolidation({}, "sess-2"))
        assert first["triggered"] is False
        assert second["triggered"] is True
        assert pipeline._step_results[-1].status == StepStatus.EXECUTED
        assert pipeline._step_results[-1].data["triggered"] is True
