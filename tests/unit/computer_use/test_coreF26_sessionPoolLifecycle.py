# -*- coding: utf-8 -*-
"""Core F-26：会话池 TTL 回收、默认池锁与旧池销毁、RDP 重复打开唯一 id。"""
from __future__ import annotations

import time

import pytest

from neurova.computer_use.rdp_provider import RdpDirectProvider
from neurova.computer_use.session_pool import DesktopSession, DesktopSessionPool


class _Provider:
    def __init__(self):
        self.counter = 0
        self.destroyed = []

    def create(self, userId):
        self.counter += 1
        return DesktopSession(session_id=f"s-{self.counter}", base_url="http://x", token="t", user_id=userId)

    def destroy(self, session):
        self.destroyed.append(session.session_id)


def testClaimReapsExpiredIdleEvenBelowCapacity():
    provider = _Provider()
    pool = DesktopSessionPool(provider, max_sessions=8, idle_ttl=10)
    first = pool.claim("alice")
    pool.release(first.session_id)
    first.last_used = 0.0
    second = pool.claim("bob")
    assert second.user_id == "bob"
    assert provider.destroyed == [first.session_id], "空闲 TTL 到期会话应被回收，不占容量"


def testShutdownDestroysAllSessionsAndClears():
    provider = _Provider()
    pool = DesktopSessionPool(provider, max_sessions=4)
    a = pool.claim("alice")
    b = pool.claim("bob")
    pool.release(b.session_id)
    pool.shutdown()
    assert sorted(provider.destroyed) == sorted([a.session_id, b.session_id])
    assert pool.stats() == {"total": 0, "idle": 0, "busy": 0}


def testRdpDuplicateOpenGetsUniqueId():
    provider = RdpDirectProvider(endpoint_resolver=lambda uid: {"host": "10.0.0.5", "port": 8765, "token": "t"})
    first = provider.create("alice")
    second = provider.create("alice")
    assert first.session_id != second.session_id


def testDefaultPoolRebuildDestroysOldSessions(monkeypatch, tmp_path):
    from neurova.computer_use import session_pool as sp
    from neurova.core import app_settings as settings

    monkeypatch.setattr(settings, "_settings_path", lambda path=None: path or (tmp_path / "settings.json"))
    monkeypatch.delenv("NEUROVA_DESKTOP_PROVIDER", raising=False)

    created = []

    class FakeProvider:
        def __init__(self, tag):
            self.tag = tag
            self.destroyed = []

        def create(self, userId):
            s = DesktopSession(session_id=f"{self.tag}-{len(created)}", base_url="http://x", token="t", user_id=userId)
            created.append(s)
            return s

        def destroy(self, session):
            self.destroyed.append(session.session_id)

    providers = {}

    def fakeBuild(name):
        provider = providers.setdefault(name, FakeProvider(name))
        return provider

    monkeypatch.setattr(sp, "build_provider", fakeBuild)
    settings.save_app_settings("advanced", {"desktop_provider": "rdp"})
    poolA = sp.get_default_desktop_pool()
    assert poolA is not None
    s = poolA.claim("alice")
    settings.save_app_settings("advanced", {"desktop_provider": "sandbox"})
    poolB = sp.get_default_desktop_pool()
    assert poolB is not None and poolB is not poolA
    assert s.session_id in providers["rdp"].destroyed, "提供方热换必须销毁旧池会话"


def testDefaultPoolResetDestroysOldSessions(monkeypatch, tmp_path):
    from neurova.computer_use import session_pool as sp
    from neurova.core import app_settings as settings

    monkeypatch.setattr(settings, "_settings_path", lambda path=None: path or (tmp_path / "settings.json"))
    monkeypatch.delenv("NEUROVA_DESKTOP_PROVIDER", raising=False)
    holder = {}

    class FakeProvider:
        def __init__(self):
            self.destroyed = []

        def create(self, userId):
            s = DesktopSession(session_id="s-1", base_url="http://x", token="t", user_id=userId)
            holder["session"] = s
            return s

        def destroy(self, session):
            self.destroyed.append(session.session_id)

    provider = FakeProvider()
    monkeypatch.setattr(sp, "build_provider", lambda name: provider)
    settings.save_app_settings("advanced", {"desktop_provider": "rdp"})
    pool = sp.get_default_desktop_pool()
    assert pool is not None
    pool.claim("alice")
    sp.reset_default_desktop_pool()
    assert provider.destroyed == ["s-1"]
