# -*- coding: utf-8 -*-
"""Agent F-17：SkillRegistry/ToolRouter/mcp_bootstrap 并发热点共用锁与公开摘除口。"""
from __future__ import annotations

import threading

from neurova.skills.models import Skill
from neurova.skills.runtime import SkillRegistry
from neurova.tool_layers import mcp_bootstrap
from neurova.tool_layers.tool_router import ToolRouter


def testSkillRegistrySnapshotAndMutationLocks():
    registry = SkillRegistry()
    skill = Skill(name="a", description="d")
    registry.register(skill)

    snapshot = registry.skills
    snapshot["injected"] = Skill(name="injected", description="x")
    assert "injected" not in registry.skills, "skills property 返回活字典（外部可改注册表）"

    done = threading.Event()
    registry._registration_lock.acquire()
    try:
        t = threading.Thread(target=lambda: (registry.set_skill_enabled("a", False), done.set()))
        t.start()
        assert not done.wait(0.1), "set_skill_enabled 未持 _registration_lock"
    finally:
        registry._registration_lock.release()
    assert done.wait(2.0)

    done2 = threading.Event()
    registry._registration_lock.acquire()
    try:
        t2 = threading.Thread(target=lambda: (registry.unregister("a"), done2.set()))
        t2.start()
        assert not done2.wait(0.1), "unregister 未持 _registration_lock"
    finally:
        registry._registration_lock.release()
    assert done2.wait(2.0)


def testToolRouterRegistryLockAndPublicDetach():
    router = ToolRouter()
    lock = getattr(router, "_registryLock", None)
    assert lock is not None, "ToolRouter 缺少注册表锁"
    assert callable(getattr(router, "detach_mcp_client", None)), "ToolRouter 缺少公开 detach_mcp_client"

    client = object()
    done = threading.Event()
    lock.acquire()
    try:
        t = threading.Thread(target=lambda: (router.register_mcp_client("s1", client), done.set()))
        t.start()
        assert not done.wait(0.1), "register_mcp_client 未持注册表锁"
    finally:
        lock.release()
    assert done.wait(2.0)

    assert router.detach_mcp_client("s1") is True
    assert "s1" not in router._mcp_clients


def testMcpBootstrapRegistryLockProtectsClients():
    mcp_bootstrap.reset_bootstrap()
    lock = getattr(mcp_bootstrap, "_registryLock", None)
    assert lock is not None, "mcp_bootstrap 缺少注册表锁"
    done = threading.Event()
    lock.acquire()
    try:
        t = threading.Thread(target=lambda: (mcp_bootstrap.register_client("srv", object()), done.set()))
        t.start()
        assert not done.wait(0.1), "register_client 未持注册表锁"
    finally:
        lock.release()
    assert done.wait(2.0)
    try:
        assert mcp_bootstrap.get_server_owner("srv") == ""
        mcp_bootstrap.unregister_client("srv")
        assert "srv" not in mcp_bootstrap.get_bootstrapped_clients()
    finally:
        mcp_bootstrap.reset_bootstrap()
