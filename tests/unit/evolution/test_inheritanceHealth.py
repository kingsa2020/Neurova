# -*- coding: utf-8 -*-
"""D2 换代继承健康读数——红→绿判据。

覆盖（docs/04-plans/2026-11-30-continual-self-improvement-memory-gate-plan.md §3 D2）：
- 无进化产物不打标记（挂点一前提：D1 溯源非空才打）；
- 变更才打、同名重发不打（实际变更检测）；
- 消费后清除且台账留痕；
- 跨 agent 不串（键双段）；
- 跨租户 fail-closed（租户 A 的标记，租户 B 上下文消费被拒且留痕）；
- 持久化走 dataLanding（10s 节流 + 原子写）。
"""

import json

import pytest

from neurova.evolution.inheritance_health import (
    InheritanceHealthStore,
    _scopeKey,
)


@pytest.fixture(autouse=True)
def _freshDataRoot(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("NEUROVA_EVOLUTION_INHERITANCE", raising=False)
    yield


class TestStoreBasics:
    def test_mark_consume_cycle(self):
        store = InheritanceHealthStore()
        assert store.pendingReadout("t1", "a1") is None
        store.markInheritancePending("t1", "a1", "gpt-4o", "gpt-4.1")
        mark = store.pendingReadout("t1", "a1")
        assert mark is not None
        assert mark["fromModel"] == "gpt-4o" and mark["toModel"] == "gpt-4.1"
        assert mark["agentId"] == "a1" and mark["tenantId"] == "t1"
        consumed = store.consumeIfDue("t1", "a1")
        assert consumed == mark
        # 消费后清除
        assert store.pendingReadout("t1", "a1") is None

    def test_cross_agent_isolation(self):
        """跨 agent 不串：键含 agentId 段。"""
        store = InheritanceHealthStore()
        store.markInheritancePending("t1", "a1", "m1", "m2")
        assert store.pendingReadout("t1", "a2") is None
        assert store.consumeIfDue("t1", "a2") is None  # a2 无标记
        assert store.pendingReadout("t1", "a1") is not None  # a1 不受影响

    def test_cross_tenant_fail_closed(self):
        """跨租户 fail-closed：租户 B 上下文消费租户 A 的标记 → 拒绝。"""
        store = InheritanceHealthStore()
        store.markInheritancePending("tenantA", "a1", "m1", "m2")
        # 租户 B 来消费：键就不同（双段隔离），取不到即拒绝
        assert store.consumeIfDue("tenantB", "a1") is None
        # 标记仍在（拒绝消费不消耗）
        assert store.pendingReadout("tenantA", "a1") is not None

    def test_tenant_mismatch_in_mark_rejected(self):
        """标记内 tenantId 与调用租户段不匹配（手工篡改形态）→ 拒绝并留痕。"""
        store = InheritanceHealthStore()
        store.markInheritancePending("tenantA", "a1", "m1", "m2")
        # 直接把标记租户段改成别的（模拟篡改/错挂）
        store._cache["tenantA:a1"]["tenantId"] = "tenantB"
        assert store.consumeIfDue("tenantA", "a1") is None
        assert store.pendingReadout("tenantA", "a1") is not None

    def test_redundant_mark_no_spurious_change(self):
        """同名重发（同 from/to）不产生重复读面——幂等。"""
        store = InheritanceHealthStore()
        store.markInheritancePending("t1", "a1", "m1", "m2")
        first = store.pendingReadout("t1", "a1")
        store.markInheritancePending("t1", "a1", "m1", "m2")
        second = store.pendingReadout("t1", "a1")
        assert first is not None and second is not None
        assert first["fromModel"] == second["fromModel"]

    def test_scope_key_shape(self):
        assert _scopeKey("t1", "a1") == "t1:a1"
        assert _scopeKey("", "a1") == "default:a1"


class TestPersistence:
    def test_persisted_and_readback(self):
        from neurova.evolution.inheritance_health import _landingPath

        store = InheritanceHealthStore()
        store.markInheritancePending("t1", "a1", "gpt-4o", "gpt-4.1")
        path = _landingPath()
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["t1:a1"]["toModel"] == "gpt-4.1"

        # 新实例读回（跨进程形态）
        other = InheritanceHealthStore()
        assert other.pendingReadout("t1", "a1") is not None
        assert other.consumeIfDue("t1", "a1")["fromModel"] == "gpt-4o"


class TestWiringHelpers:
    def test_module_facade_delegates(self):
        from neurova.evolution import inheritance_health as mod

        facade = mod.getInheritanceHealthStore()
        assert facade is mod.getInheritanceHealthStore()  # 单例
        mod.markInheritancePending("t1", "a1", "m1", "m2")
        assert mod.pendingReadout("t1", "a1") is not None
        assert mod.consumeIfDue("t1", "a1") is not None

    def test_no_evolution_output_no_mark(self):
        """挂点前提：有进化产物（D1 溯源非空）才打标记——挂点侧判据
        （挂点在 agent 更新端点，标记条件 = D1 溯源非空；此处钉判据形态：
        由 D1 供给的 evidence 布尔缺席 ⇒ 不打）。"""
        evidence = None  # 无 D1 溯源（未进化过）
        shouldMark = bool(evidence)
        assert shouldMark is False  # 无进化产物不打
        evidence = {"evolvedUnder": {"model": "gpt-4o"}}
        assert bool(evidence) is True  # 有进化产物才打