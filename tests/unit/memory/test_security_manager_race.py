# -*- coding: utf-8 -*-
"""遗忘端点不得把请求 manager 存入进程单例，避免并发请求互相覆盖删除后端。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import threading
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api.auth import get_current_user
from neurova.api.endpoints import memory_enhancement
from neurova.cognitive_layers.memory_layer.manager import MemoryManager
from neurova.cognitive_layers.memory_layer.security import (
    MemorySecurity,
    reset_memory_security,
)

BASE = "/v1/memory-enhancement"
SHARED_USER = {"user_id": "owner", "username": "owner", "role": "user", "neuser_id": "ne-owner"}


def test_concurrent_forget_uses_each_requests_own_manager(tmp_path, monkeypatch):
    reset_memory_security()
    aliceManager = MemoryManager(
        db_path=str(tmp_path / "alice.db"), agent_id="agent-a",
        neuser_id="ne-owner", user_id="owner", enable_buffer=False,
    )
    bobManager = MemoryManager(
        db_path=str(tmp_path / "bob.db"), agent_id="agent-b",
        neuser_id="ne-owner", user_id="owner", enable_buffer=False,
    )
    aliceMemoryId = aliceManager.remember("Alice 的待遗忘记忆", auto_analyze_emotion=False)
    bobMemoryId = bobManager.remember("Bob 的待遗忘记忆", auto_analyze_emotion=False)
    assert aliceMemoryId == bobMemoryId, "本用例必须覆盖不同 agent 库中的同 id 行"

    class Agent:
        def __init__(self, manager, owner):
            self.memory_manager = manager
            self.config = SimpleNamespace(owner_user_id=owner)

    class State:
        agents = {
            "agent-a": Agent(aliceManager, "owner"),
            "agent-b": Agent(bobManager, "owner"),
        }

        def get_agent(self, agent_id=None):
            return self.agents.get(agent_id or "agent-a")

    import neurova.api.app as app_module

    monkeypatch.setattr(app_module, "get_app_state", lambda: State())

    def makeClient(identity):
        app = FastAPI()
        app.include_router(memory_enhancement.router, prefix=BASE)
        app.dependency_overrides[get_current_user] = lambda: identity
        return TestClient(app)

    aliceClient = makeClient(SHARED_USER)
    bobClient = makeClient(SHARED_USER)
    barrier = threading.Barrier(2)
    originalForget = MemorySecurity.forget_memory

    def synchronizedForget(self, memoryId, permanent=False, manager=None):
        # 两边都到达真实删除入口后再放行，最大化旧单例互相覆盖的竞争窗口。
        barrier.wait(timeout=10)
        if manager is None:
            return originalForget(self, memoryId, permanent=permanent)
        return originalForget(self, memoryId, permanent=permanent, manager=manager)

    monkeypatch.setattr(MemorySecurity, "forget_memory", synchronizedForget)

    def forget(testClient, agentId, memoryId):
        response = testClient.post(
            f"{BASE}/{memoryId}/forget", params={"agent_id": agentId}, json={"reason": "本人遗忘"},
        )
        assert response.status_code == 200, response.text

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(forget, aliceClient, "agent-a", aliceMemoryId)
            second = pool.submit(forget, bobClient, "agent-b", bobMemoryId)
            first.result(timeout=30)
            second.result(timeout=30)

        aliceAfter = aliceManager.get_memory(aliceMemoryId)
        bobAfter = bobManager.get_memory(bobMemoryId)
        assert aliceAfter["lifecycle_stage"] == "forgotten", "agent-a 的遗忘被 agent-b 请求覆盖"
        assert bobAfter["lifecycle_stage"] == "forgotten", "agent-b 的遗忘被 agent-a 请求覆盖"
    finally:
        aliceClient.close()
        bobClient.close()
        aliceManager.close()
        bobManager.close()
        reset_memory_security()
