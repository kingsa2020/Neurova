# -*- coding: utf-8 -*-
"""§3.3 残余修复批：TTL 自动清理 / 在场开关单源 / 审计保留接线 /
remote_sessions 回收 / RDP provider 命名诚实化。
"""
from __future__ import annotations

import asyncio
import time

import pytest


class TestForegroundLeaseTtl:
    def setup_method(self):
        from neurova.computer_use import foreground_lease

        foreground_lease.resetForTest()
        foreground_lease._setClockForTest(lambda: 0.0)

    def teardown_method(self):
        from neurova.computer_use import foreground_lease

        foreground_lease.resetForTest()

    def test_expired_lease_is_auto_released(self):
        from neurova.computer_use import foreground_lease as fl

        assert fl.acquireForegroundLease("s1", ttlSeconds=60) == "s1"
        fl._setClockForTest(lambda: 61.0)
        assert fl.currentOwner() is None
        assert fl.acquireForegroundLease("s2") == "s2", "过期租约不得永久占用"

    def test_default_ttl_is_bounded_and_reentry_renews(self):
        from neurova.computer_use import foreground_lease as fl

        assert fl.LEASE_TTL_SECONDS > 0
        assert fl.acquireForegroundLease("s1") == "s1"
        fl._setClockForTest(lambda: fl.LEASE_TTL_SECONDS - 1)
        assert fl.acquireForegroundLease("s1") == "s1", "同 owner 重入即滑动续期"
        fl._setClockForTest(lambda: fl.LEASE_TTL_SECONDS + 2)
        assert fl.currentOwner() == "s1", "续期后旧期限前有效"
        fl._setClockForTest(lambda: fl.LEASE_TTL_SECONDS * 2 + 3)
        assert fl.currentOwner() is None

    def test_zero_ttl_is_persistent_for_explicit_manual_hold(self):
        from neurova.computer_use import foreground_lease as fl

        assert fl.acquireForegroundLease("manual:u1", ttlSeconds=0) == "manual:u1"
        fl._setClockForTest(lambda: 10 ** 9)
        assert fl.currentOwner() == "manual:u1"

    def test_force_release_and_cross_owner_still_hold(self):
        from neurova.computer_use import foreground_lease as fl

        fl.acquireForegroundLease("s1", ttlSeconds=3600)
        assert fl.acquireForegroundLease("s2") is None
        assert fl.forceRelease() == "s1"


class TestDesktopPauseTtl:
    def setup_method(self):
        from neurova.computer_use import desktop_pause

        desktop_pause.resetForTest()
        desktop_pause._setClockForTest(lambda: 0.0)

    def teardown_method(self):
        from neurova.computer_use import desktop_pause

        desktop_pause.resetForTest()

    def test_pause_expires_after_configured_ttl(self):
        from neurova.computer_use import desktop_pause as dp

        assert dp.pauseSession("t1", "sess-1", "alice", ttlSeconds=60) is True
        assert dp.checkPaused("t1", "sess-1") is True
        dp._setClockForTest(lambda: 61.0)
        assert dp.checkPaused("t1", "sess-1") is False
        assert dp.pausedOwner("t1", "sess-1") is None
        assert dp.pausedDetail("t1", "sess-1") is None

    def test_default_pause_ttl_is_finite_but_long(self):
        from neurova.computer_use import desktop_pause as dp

        assert dp.PAUSE_DEFAULT_TTL_SECONDS >= 3600
        dp.pauseSession("t1", "sess-1", "alice")
        dp._setClockForTest(lambda: dp.PAUSE_DEFAULT_TTL_SECONDS + 5)
        assert dp.checkPaused("t1", "sess-1") is False

    def test_zero_ttl_pause_persists_until_resume(self):
        from neurova.computer_use import desktop_pause as dp

        dp.pauseSession("t1", "sess-1", "alice", ttlSeconds=0)
        dp._setClockForTest(lambda: 10 ** 12)
        assert dp.checkPaused("t1", "sess-1") is True

    def test_pause_all_ttl_applies_to_every_session(self):
        from neurova.computer_use import desktop_pause as dp

        dp.pauseAll("t1", "admin", ttlSeconds=10)
        dp._setClockForTest(lambda: 11.0)
        assert dp.checkPaused("t1", "any") is False


class TestLaneMutexStaleCleanup:
    def test_stale_held_lane_is_reclaimed(self):
        from neurova.computer_use.lane_mutex import LaneMutex, LaneRefusal

        lm = LaneMutex()
        lm._clockFn = lambda: 0.0
        # 模拟异常路径未释放：直接置持有表（等价于 finally 丢失）
        with lm._lock:
            lm._held["desktop"] = "leaked-owner"
            lm._heldAt["desktop"] = 0.0
        lm._clockFn = lambda: lm.LANE_STALE_SECONDS + 1
        with lm.hold("desktop"):
            pass  # 过期后被回收，不永久卡死

    def test_fresh_hold_still_blocks(self):
        from neurova.computer_use.lane_mutex import LaneMutex, LaneRefusal

        lm = LaneMutex()
        with lm.hold("desktop"):
            with pytest.raises(LaneRefusal):
                with lm.hold("desktop"):
                    pass

    def test_stale_unknown_marker_expires(self):
        from neurova.computer_use.lane_mutex import LaneMutex

        lm = LaneMutex()
        lm._clockFn = lambda: 0.0
        lm.markUnknown("desktop")
        assert lm.isUnknown("desktop") is True
        lm._clockFn = lambda: lm.LANE_STALE_SECONDS + 1
        assert lm.isUnknown("desktop") is False
        with lm.hold("browser:s1"):
            pass


class TestPresenceSingleSource:
    def test_both_switches_share_one_default_and_one_env(self, monkeypatch):
        from neurova.computer_use import delivery_policy as dp

        monkeypatch.delenv(dp.PRESENCE_ENV, raising=False)
        assert dp.userPresenceEnabled() is False
        assert dp.fastTargetPresenceEnabled() is False
        assert dp.userPresenceEnabled() == dp.fastTargetPresenceEnabled()
        monkeypatch.setenv(dp.PRESENCE_ENV, "1")
        assert dp.userPresenceEnabled() is True
        assert dp.fastTargetPresenceEnabled() is True
        monkeypatch.setenv(dp.PRESENCE_ENV, "off")
        assert dp.userPresenceEnabled() is False
        assert dp.fastTargetPresenceEnabled() is False

    def test_fast_target_default_off_returns_presence_disabled(self, monkeypatch):
        from neurova.computer_use import delivery_policy as dp

        monkeypatch.delenv(dp.PRESENCE_ENV, raising=False)
        out = dp.checkForegroundForTarget(
            "t1", "s1", targetWindowTitle="Notepad",
            idleSeconds=1.0, foregroundTitle="Notepad",
        )
        assert out["allowed"] is True and out["reason"] == "presence_disabled"


class TestAuditRetentionWiring:
    def test_old_rows_auto_purged_on_write_or_init(self, tmp_path, monkeypatch):
        from neurova.security import desktop_audit as da

        monkeypatch.setenv(da.RETENTION_DAYS_ENV, "1")
        store = da.DesktopAuditStore(db_path=str(tmp_path / "audit.db"))
        store.record_computer_action("computer_click", {}, {"success": True}, 1.0)
        store._conn.execute(
            "UPDATE desktop_action_audit SET ts=?", (time.time() - 2 * 86400,))
        store._conn.commit()
        assert len(store.query_actions()) == 1
        # 写入新记录时触发节流自动清理（不依赖外部定时器）
        store._lastPurgeAt = 0.0
        store.record_computer_action("computer_click", {}, {"success": True}, 1.0)
        rows = store.query_actions()
        assert len(rows) == 1 and rows[0]["ts"] > time.time() - 3600

    def test_retention_can_be_disabled_or_zero(self, tmp_path, monkeypatch):
        from neurova.security import desktop_audit as da

        monkeypatch.setenv(da.RETENTION_DAYS_ENV, "0")
        store = da.DesktopAuditStore(db_path=str(tmp_path / "audit2.db"))
        store.record_computer_action("computer_click", {}, {"success": True}, 1.0)
        store._conn.execute(
            "UPDATE desktop_action_audit SET ts=?", (time.time() - 999 * 86400,))
        store._conn.commit()
        store._lastPurgeAt = 0.0
        store.record_computer_action("computer_click", {}, {"success": True}, 1.0)
        assert len(store.query_actions()) == 2

    def test_maybe_purge_returns_count_and_respects_days(self, tmp_path, monkeypatch):
        from neurova.security import desktop_audit as da

        monkeypatch.delenv(da.RETENTION_DAYS_ENV, raising=False)
        store = da.DesktopAuditStore(db_path=str(tmp_path / "audit3.db"))
        store.record_computer_action("computer_click", {}, {"success": True}, 1.0)
        store._conn.execute(
            "UPDATE desktop_action_audit SET ts=?", (time.time() - 40 * 86400,))
        store._conn.commit()
        assert store.maybePurge(days=90, force=True) == 0
        assert store.maybePurge(days=30, force=True) == 1


class TestRemoteSessionsTtl:
    def test_expired_remote_session_reaped_and_released(self, monkeypatch):
        from neurova.computer_use import remote_sessions
        from neurova.computer_use.session_pool import DesktopSession

        released = []
        closed = []

        class _Pool:
            def claim(self, owner):
                return DesktopSession(session_id="sess-t1", base_url="http://guest", token="tok", user_id=owner)

            def release(self, sid):
                released.append(sid)

            def discard(self, sid):
                pass

        class _Client:
            def close(self):
                closed.append(True)

        monkeypatch.setattr(
            "neurova.computer_use.session_pool.get_default_desktop_pool", lambda: _Pool())
        monkeypatch.setattr("neurova.guest_agent.client.GuestAgentClient", lambda *a, **k: _Client())
        monkeypatch.setattr(
            "neurova.computer_use.remote_backend.RemoteComputerUseManager",
            lambda client, session_id="": type("M", (), {"session_id": session_id})(),
        )
        remote_sessions.resetForTest()
        remote_sessions._setClockForTest(lambda: 0.0)
        try:
            remote_sessions.openSession("alice")
            remote_sessions._setClockForTest(lambda: remote_sessions.REMOTE_SESSION_TTL_SECONDS + 1)
            assert remote_sessions.listSessions("alice") == []
            assert closed == [True] and released == ["sess-t1"]
        finally:
            remote_sessions.resetForTest()
            remote_sessions._setClockForTest(None)

    def test_active_binding_cleared_when_expired(self, monkeypatch):
        from neurova.computer_use import remote_sessions
        from neurova.computer_use.session_pool import DesktopSession

        class _Pool:
            def claim(self, owner):
                return DesktopSession(session_id="sess-t2", base_url="http://guest", token="tok", user_id=owner)

            def release(self, sid):
                pass

            def discard(self, sid):
                pass

        class _Client:
            def close(self):
                pass

        monkeypatch.setattr(
            "neurova.computer_use.session_pool.get_default_desktop_pool", lambda: _Pool())
        monkeypatch.setattr("neurova.guest_agent.client.GuestAgentClient", lambda *a, **k: _Client())
        monkeypatch.setattr(
            "neurova.computer_use.remote_backend.RemoteComputerUseManager",
            lambda client, session_id="": type("M", (), {"session_id": session_id})(),
        )
        remote_sessions.resetForTest()
        remote_sessions._setClockForTest(lambda: 0.0)
        try:
            remote_sessions.openSession("alice")
            remote_sessions.selectSession("sess-t2", "alice")
            from neurova.computer_use import get_active_remote_desktop

            assert get_active_remote_desktop() is not None
            remote_sessions._setClockForTest(lambda: remote_sessions.REMOTE_SESSION_TTL_SECONDS + 1)
            remote_sessions.listSessions("alice")
            assert get_active_remote_desktop() is None
        finally:
            remote_sessions.resetForTest()
            remote_sessions._setClockForTest(None)
            remote_sessions.clearBinding()

    def test_select_refreshes_last_used(self, monkeypatch):
        from neurova.computer_use import remote_sessions
        from neurova.computer_use.session_pool import DesktopSession

        class _Pool:
            def claim(self, owner):
                return DesktopSession(session_id="sess-t3", base_url="http://guest", token="tok", user_id=owner)

            def release(self, sid):
                pass

            def discard(self, sid):
                pass

        class _Client:
            def close(self):
                pass

        monkeypatch.setattr(
            "neurova.computer_use.session_pool.get_default_desktop_pool", lambda: _Pool())
        monkeypatch.setattr("neurova.guest_agent.client.GuestAgentClient", lambda *a, **k: _Client())
        monkeypatch.setattr(
            "neurova.computer_use.remote_backend.RemoteComputerUseManager",
            lambda client, session_id="": type("M", (), {"session_id": session_id})(),
        )
        remote_sessions.resetForTest()
        clock = {"t": 0.0}
        remote_sessions._setClockForTest(lambda: clock["t"])
        try:
            remote_sessions.openSession("alice")
            clock["t"] = remote_sessions.REMOTE_SESSION_TTL_SECONDS - 1
            remote_sessions.selectSession("sess-t3", "alice")
            clock["t"] = remote_sessions.REMOTE_SESSION_TTL_SECONDS + 1
            assert len(remote_sessions.listSessions("alice")) == 1
        finally:
            remote_sessions.resetForTest()
            remote_sessions._setClockForTest(None)
            remote_sessions.clearBinding()


class TestRdpProviderNamingHonest:
    def test_honest_provider_class_and_aliases(self, monkeypatch):
        from neurova.computer_use import rdp_provider
        from neurova.computer_use.session_pool import build_provider

        assert hasattr(rdp_provider, "GuestAgentDirectProvider")
        assert rdp_provider.RdpDirectProvider is rdp_provider.GuestAgentDirectProvider
        prov = build_provider("rdp")
        assert isinstance(prov, rdp_provider.GuestAgentDirectProvider)
        assert isinstance(build_provider("guest-agent"), rdp_provider.GuestAgentDirectProvider)
        doc = rdp_provider.GuestAgentDirectProvider.__doc__ or ""
        assert "RDP 协议" in doc or "HTTP" in doc
        assert "不" in doc or "非" in doc
