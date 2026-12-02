# -*- coding: utf-8 -*-
"""C1-1（reference_ag 加固批）：桌面会话暂停位——暂停只停 Agent 控制、监看继续。

验收（计划 §3 C1-1）：
- `desktop_pause.pauseSession(tenantId, sessionKey, ownerKey)` 后，agent 桌面
  动作的统一咽喉 `_holdDesktopLane` 抛 LaneRefusal(code="desktop_paused")，
  resume 后恢复；
- 查位在 guardrail 直通**之前**——护栏关闭（NEUROVA_CUA_GUARDRAIL=off）时
  暂停语义不失效；
- 观察类不受影响：暂停位只挂在 agent 变更动作的车道咽喉上，browser 车道与
  REST 手动面（owner=rest-manual）不查位——暂停是停 Agent 控制不是停人；
- 租户边界：T1 暂停不影响 T2 会话的 hold；
- 词表：desktop_paused 进 REFUSAL_CODES 且 retry=never（词表守卫咬合）。
"""

import pytest

from neurova.computer_use import action_result as ar
from neurova.computer_use import desktop_pause as dp
from neurova.computer_use.actions import _holdDesktopLane
from neurova.computer_use.lane_mutex import LaneRefusal


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    dp.resetForTest()
    # 当前请求租户/会话上下文钉死（模拟一个 agent 会话在执行）
    monkeypatch.setattr(
        "neurova.auth.user_group_model.currentUserTenantId", lambda: "t1"
    )
    from neurova.core.turn_context import set_turn_identity

    set_turn_identity("", session_id="sess-agent-1")
    yield
    dp.resetForTest()
    set_turn_identity("", session_id=None)


class TestVocabulary:
    def test_desktop_paused_registered_with_never(self):
        assert "desktop_paused" in ar.REFUSAL_CODES
        assert ar.REFUSAL_RETRY_ADVICE["desktop_paused"] == "never"
        assert ar.refused("global_input", "desktop_paused")["retry"] == "never"


class TestPauseGate:
    def test_paused_session_rejects_agent_lane(self):
        dp.pauseSession("t1", "sess-agent-1", ownerKey="user-alice")
        with pytest.raises(LaneRefusal) as exc:
            _holdDesktopLane("computer_click")
        assert exc.value.code == "desktop_paused"
        assert exc.value.lane == "desktop"
        assert "暂停" in exc.value.message

    def test_resume_restores(self):
        dp.pauseSession("t1", "sess-agent-1", ownerKey="user-alice")
        dp.resumeSession("t1", "sess-agent-1")
        # 不抛即恢复
        with _holdDesktopLane("computer_click"):
            pass

    def test_pause_survives_guardrail_off(self, monkeypatch):
        """护栏关闭时暂停语义不失效（查位在 guardrail 直通之前）。"""
        monkeypatch.setenv("NEUROVA_CUA_GUARDRAIL", "off")
        dp.pauseSession("t1", "sess-agent-1", ownerKey="user-alice")
        with pytest.raises(LaneRefusal) as exc:
            _holdDesktopLane("computer_click")
        assert exc.value.code == "desktop_paused"

    def test_other_session_unaffected(self):
        """租户边界（跨会话）：只暂停被点名的会话。"""
        dp.pauseSession("t1", "sess-agent-1", ownerKey="user-alice")
        from neurova.core.turn_context import set_turn_identity

        set_turn_identity("", session_id="sess-other")
        try:
            with _holdDesktopLane("computer_click"):
                pass
        finally:
            set_turn_identity("", session_id="sess-agent-1")

    def test_cross_tenant_no_leak(self, monkeypatch):
        """租户边界（跨租户）：T1 的暂停对 T2 会话不可见。"""
        dp.pauseSession("t1", "sess-agent-1", ownerKey="user-alice")
        monkeypatch.setattr(
            "neurova.auth.user_group_model.currentUserTenantId", lambda: "t2"
        )
        with _holdDesktopLane("computer_click"):
            pass

    def test_tenant_emergency_stop_blocks_every_session(self):
        """P2：租户全域紧急停止复用同一咽喉，所有会话变更动作被拒。"""
        assert dp.pauseAll("t1", ownerKey="admin") is True
        from neurova.core.turn_context import set_turn_identity

        set_turn_identity("", session_id="another-session")
        try:
            with pytest.raises(LaneRefusal) as exc:
                _holdDesktopLane("computer_click")
            assert exc.value.code == "desktop_paused"
            assert dp.pausedDetail("t1", "another-session")["scope"] == "tenant"
        finally:
            set_turn_identity("", session_id="sess-agent-1")
        assert dp.resumeAll("t1") is True
        with _holdDesktopLane("computer_click"):
            pass

    def test_global_stop_is_tenant_scoped(self, monkeypatch):
        dp.pauseAll("t1", ownerKey="admin")
        monkeypatch.setattr(
            "neurova.auth.user_group_model.currentUserTenantId", lambda: "t2"
        )
        with _holdDesktopLane("computer_click"):
            pass

    def test_repeated_pause_is_idempotent(self):
        assert dp.pauseSession("t1", "sess-agent-1", ownerKey="user-alice") is True
        assert dp.pauseSession("t1", "sess-agent-1", ownerKey="user-alice") is True
        # 已被 alice 暂停，别人再暂停仍是同一位 owner（不覆盖他人标志的语义由
        # REST 层属主校验把守；模块层只记录首次）
        assert dp.pausedOwner("t1", "sess-agent-1") == "user-alice"
