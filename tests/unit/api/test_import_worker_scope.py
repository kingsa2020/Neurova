# -*- coding: utf-8 -*-
"""异步导入 worker 必须按落盘作业作用域写入，不能继承请求线程的 ContextVar。"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api.auth import get_current_user
from neurova.api.endpoints import memory_enhancement
from neurova.cognitive_layers.memory_layer.manager import MemoryManager
from neurova.evolution.job_queue import reset_evolution_job_queue
from neurova.memory_jobs import (
    drainMemoryJobsAsync,
    handleMemoryJob,
    resetMemoryJobHandlers,
)

BASE = "/v1/memory-enhancement"
ALICE = {"user_id": "alice", "username": "alice", "role": "user", "neuser_id": "ne-alice"}
BOB = {"user_id": "bob", "username": "bob", "role": "user", "neuser_id": "ne-bob"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    reset_evolution_job_queue()
    resetMemoryJobHandlers()
    monkeypatch.setenv("NEUROVA_EVOLUTION_JOBS_DB", str(tmp_path / "jobs.db"))
    manager = MemoryManager(
        db_path=str(tmp_path / "mem.db"),
        agent_id="agent-under-test",
        neuser_id="default",
        user_id="default",
        enable_buffer=False,
    )

    class Agent:
        memory_manager = manager

    class State:
        agents = {"agent-under-test": Agent()}

        def get_agent(self, agent_id=None):
            return self.agents.get(agent_id or "agent-under-test")

    import neurova.api.app as app_module

    monkeypatch.setattr(app_module, "get_app_state", lambda: State())
    def makeClient(identity):
        app = FastAPI()
        app.include_router(memory_enhancement.router, prefix=BASE)
        app.dependency_overrides[get_current_user] = lambda: identity
        return TestClient(app)

    aliceClient = makeClient(ALICE)
    bobClient = makeClient(BOB)
    yield aliceClient, bobClient, manager
    aliceClient.close()
    bobClient.close()
    manager.close()
    reset_evolution_job_queue()
    resetMemoryJobHandlers()


def test_concurrent_import_claims_write_only_to_each_request_scope(client, monkeypatch):
    """两个请求入队后由常驻 worker 竞争领取；写入必须严格归属各自落盘作用域。"""
    aliceClient, bobClient, manager = client

    async def leavePending(*args, **kwargs):
        return 0

    async def pendingRecord(*args, **kwargs):
        return {"status": "pending"}

    # 补丁必须在本用例建立一次：两个线程各自建 context 时，后退出者会把
    # 前一个补丁当成"原值"恢复，drainMemoryJobsAsync 会泄漏给后续用例。
    monkeypatch.setattr("neurova.memory_jobs.drainMemoryJobsAsync", leavePending)
    monkeypatch.setattr("neurova.memory_jobs.waitForMemoryJob", pendingRecord)

    def importAs(testClient, content):
        response = testClient.post(BASE + "/import", json={"memories": [{"content": content}]})
        assert response.status_code == 503, response.text

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(importAs, aliceClient, "Alice 的并发导入记忆")
        second = pool.submit(importAs, bobClient, "Bob 的并发导入记忆")
        first.result(timeout=30)
        second.result(timeout=30)

    asyncio.run(drainMemoryJobsAsync(handleMemoryJob, maxJobs=10))

    # worker 按作用域取独立 manager 实例；回读持久库，不能依赖请求实例的内存视图。
    reader = MemoryManager(
        db_path=str(manager._db_path), agent_id="agent-under-test", enable_buffer=False,
    )
    with reader.request_scope(neuser_id="ne-alice", user_id="alice"):
        aliceContents = [row["content"] for row in reader.get_memories(limit=100)]
    with reader.request_scope(neuser_id="ne-bob", user_id="bob"):
        bobContents = [row["content"] for row in reader.get_memories(limit=100)]
    with reader.request_scope(neuser_id="default", user_id="default"):
        defaultContents = [row["content"] for row in reader.get_memories(limit=100)]
    reader.close()

    assert aliceContents == ["Alice 的并发导入记忆"]
    assert bobContents == ["Bob 的并发导入记忆"]
    assert defaultContents == [], "worker 丢失请求作用域，把导入写进了 default/default"
