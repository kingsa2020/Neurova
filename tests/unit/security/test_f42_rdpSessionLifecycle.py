# -*- coding: utf-8 -*-
"""Core F-42：RDP 会话 id 唯一、构造失败回收、池满先 reap idle。"""
from __future__ import annotations

import pytest

from neurova.computer_use import remote_sessions
from neurova.computer_use.rdp_provider import RdpDirectProvider
from neurova.computer_use.session_pool import DesktopSession, DesktopSessionPool


class _Provider:
    def __init__(self, fixed_id=None):
        self.counter = 0
        self.destroyed = []
        self.fixed_id = fixed_id

    def create(self, user_id):
        self.counter += 1
        sid = self.fixed_id or f"sess-{self.counter}"
        return DesktopSession(session_id=sid, base_url=f"http://guest/{sid}", token="t", user_id=user_id)

    def destroy(self, session):
        self.destroyed.append(session.session_id)


def testRdpProviderGeneratesUniqueSessionIds():
    prov = RdpDirectProvider(endpoint_resolver=lambda u: {"host": "10.0.0.5", "port": 8765, "token": "tk"})
    s1 = prov.create("u1")
    s2 = prov.create("u1")
    assert s1.session_id != s2.session_id, "同 user/host 重复打开仍复用了同一 session_id"


def testPoolClaimReapsIdleBeforeRejectingFull():
    provider = _Provider()
    pool = DesktopSessionPool(provider, max_sessions=1, idle_ttl=0.0)
    first = pool.claim("alice")
    pool.release(first.session_id)
    first.last_used = 0.0
    second = pool.claim("bob")
    assert second.user_id == "bob"
    assert provider.destroyed == [first.session_id], "池满时应先回收过期 idle 会话再判满"


def testOpenSessionFailureDiscardsClaimedSession(monkeypatch):
    provider = _Provider()
    pool = DesktopSessionPool(provider, max_sessions=2)
    monkeypatch.setattr("neurova.computer_use.session_pool.get_default_desktop_pool", lambda: pool)
    remote_sessions.resetForTest()

    def boom(*args, **kwargs):
        raise RuntimeError("guest client down")

    monkeypatch.setattr("neurova.guest_agent.client.GuestAgentClient", boom)
    with pytest.raises(Exception):
        remote_sessions.openSession("alice")
    assert pool.stats()["total"] == 0, "构造失败后会话仍留在池中占容量"
    assert provider.destroyed == ["sess-1"], "构造失败应销毁该会话而不是仅 release 回 idle"
    remote_sessions.resetForTest()


def testOpenSessionDuplicateIdClosesOldClientAndConflicts(monkeypatch):
    provider = _Provider(fixed_id="dup-1")
    pool = DesktopSessionPool(provider, max_sessions=4)
    monkeypatch.setattr("neurova.computer_use.session_pool.get_default_desktop_pool", lambda: pool)
    remote_sessions.resetForTest()

    class FakeClient:
        def __init__(self, *args, **kwargs):
            self.closed = False

        def close(self):
            self.closed = True

    monkeypatch.setattr("neurova.guest_agent.client.GuestAgentClient", FakeClient)
    first = remote_sessions.openSession("alice")
    oldRecord = remote_sessions.getSession(first["session_id"], "alice")
    with pytest.raises(remote_sessions.RemoteSessionError) as exc:
        remote_sessions.openSession("alice")
    assert exc.value.code == "session_conflict"
    assert oldRecord["client"].closed is True, "冲突时旧 client 未关闭"
    remote_sessions.resetForTest()
