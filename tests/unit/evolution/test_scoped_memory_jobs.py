from __future__ import annotations

import asyncio
import json
import time

import pytest

from neurova.evolution.job_queue import EvolutionJobQueue, reset_evolution_job_queue
from neurova.memory_jobs import (
    drainMemoryJobs,
    drainMemoryJobsAsync,
    enqueueMemoryJob,
    getMemoryJob,
    handleMemoryJob,
    recoverMemoryJobs,
)


SCOPE_A = ("agent-a", "tenant-a", "user-a", "direct")
SCOPE_B = ("agent-a", "tenant-a", "user-b", "direct")


@pytest.fixture
def queue(tmp_path, monkeypatch):
    from neurova.memory_jobs import resetMemoryJobHandlers

    reset_evolution_job_queue()
    resetMemoryJobHandlers()
    monkeypatch.setenv("NEUROVA_EVOLUTION_JOBS_DB", str(tmp_path / "jobs.db"))
    yield EvolutionJobQueue(db_path=tmp_path / "jobs.db")
    reset_evolution_job_queue()
    resetMemoryJobHandlers()


def test_scoped_claim_never_takes_another_owners_job(queue):
    enqueueMemoryJob("memory_distill", {"text": "A"}, SCOPE_A, idempotencyKey="a")
    enqueueMemoryJob("memory_distill", {"text": "B"}, SCOPE_B, idempotencyKey="b")
    job = queue.claim("worker", scope=SCOPE_A, kind="memory_distill")
    assert job is not None
    assert job["payload"]["text"] == "A"
    assert job["scope"] == SCOPE_A


def test_import_batch_resumes_after_committed_checkpoint(queue):
    from neurova.api.endpoints.memory_enhancement import _importMemoryBatch

    class FakeManager:
        def __init__(self):
            self.contents = []

        def remember(self, **payload):
            self.contents.append(payload["content"])
            return f"m{len(self.contents)}"

        def get_memory(self, memory_id, **kwargs):
            return None

    manager = FakeManager()
    job = {
        "id": "job-import",
        "lease_token": "lease-import",
        "payload": {"checkpoint": {"completed": [0]}},
    }
    result = _importMemoryBatch(
        manager, [{"content": "第一条"}, {"content": "第二条"}], "skip", job=job,
    )
    assert manager.contents == ["第二条"]
    assert result["imported"] == 1


def test_idle_consolidation_is_persisted_before_execution(queue, monkeypatch):
    from neurova.core.idle_tracker import IdleTimeTracker
    import neurova.memory_jobs as memoryJobs

    class FakeManager:
        _agent_id = "agent-a"

        def memoryScope(self):
            return "tenant-a", "user-a"

        def request_scope(self, neuser_id=None, user_id=None):
            import contextlib

            @contextlib.contextmanager
            def scoped():
                yield self

            return scoped()

        def run_promotion_cycle(self, **kwargs):
            return 0

        def get_all_memories(self, scoped=False):
            return []

    class FakeConsolidation:
        def get_settings(self):
            return {}

    tracker = IdleTimeTracker()
    tracker.set_memory_manager(FakeManager())
    tracker.set_sleep_consolidation(FakeConsolidation())
    tracker.record_activity()
    seen = []
    realEnqueue = memoryJobs.enqueueMemoryJob

    def capture(kind, payload, scope, *, idempotencyKey=None):
        job = realEnqueue(kind, payload, scope, idempotencyKey=idempotencyKey)
        seen.append((kind, scope, job["job_id"]))
        return job

    monkeypatch.setattr(memoryJobs, "enqueueMemoryJob", capture)
    tracker.trigger_consolidation()
    assert seen and seen[0][0:2] == ("memory_consolidate", SCOPE_A)
    assert getMemoryJob(seen[0][2])["status"] == "done"


def test_sync_job_restores_turn_chat_scope(monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace

    from neurova.core.turn_context import get_turn_chat_scope, set_turn_chat_scope
    from neurova.memory_job_handlers import handleMemoryJobSync
    import neurova.api.endpoints as endpoints

    seen = {}

    class FakeManager:
        @contextmanager
        def request_scope(self, neuser_id=None, user_id=None):
            seen["memory_scope"] = (neuser_id, user_id)
            yield self

    class FakeTracker:
        def run_consolidation_cycle(self, phase, *, chat_scope):
            seen["chat_scope"] = get_turn_chat_scope()
            seen["argument"] = chat_scope
            return {"ok": True}

    agent = SimpleNamespace(
        memory_manager=FakeManager(), idle_tracker=FakeTracker(),
    )
    monkeypatch.setattr(endpoints, "get_agent_instance", lambda _agent_id: agent)
    set_turn_chat_scope("run:previous")
    try:
        result = handleMemoryJobSync({
            "kind": "memory_consolidate",
            "scope": ("agent-a", "tenant-a", "user-a", "room:r"),
            "payload": {"phase": "sleep"},
        })
        assert result == {"ok": True}
        assert seen == {
            "memory_scope": ("tenant-a", "user-a"),
            "chat_scope": "room:r",
            "argument": "room:r",
        }
        assert get_turn_chat_scope() == "run:previous"
    finally:
        set_turn_chat_scope(None)


def test_turn_distillation_is_recoverable_and_restores_request_identity(queue, monkeypatch):
    from types import SimpleNamespace

    from neurova.core.identity_context import get_request_user_id, set_request_user_id
    from neurova.memory import distiller

    seen = {}

    async def fakeDistill(agent, *, user_input, reply, session_id="", scope, memory_type="episodic"):
        seen.update(
            user=get_request_user_id(), user_input=user_input, reply=reply,
            session_id=session_id, scope=scope, memory_type=memory_type,
        )
        return {"submitted": 0}

    monkeypatch.setattr(distiller, "distillEnabled", lambda: True)
    monkeypatch.setattr(distiller, "distillTurnMemory", fakeDistill)
    import neurova.api.endpoints as endpoints
    agent = SimpleNamespace(config=SimpleNamespace(agent_id="agent-a", neuser_id="tenant-a"))
    monkeypatch.setattr(endpoints, "get_agent_instance", lambda agent_id: agent)
    set_request_user_id("user-a")
    try:
        job = distiller.scheduleTurnMemory(
            agent, user_input="用户输入", reply="助手回复", session_id="session-a",
        )
        assert job["scope"] == SCOPE_A
        asyncio.run(drainMemoryJobsAsync(handleMemoryJob, scope=SCOPE_A, maxJobs=1))
        assert getMemoryJob(job["job_id"])["status"] == "done"
    finally:
        set_request_user_id(None)
    assert seen == {
        "user": "user-a", "user_input": "用户输入", "reply": "助手回复",
        "session_id": "session-a", "scope": SCOPE_A, "memory_type": "episodic",
    }


def test_turn_distillation_scheduler_uses_turn_metadata_scope(queue, monkeypatch):
    from types import SimpleNamespace

    from neurova.memory import distiller

    monkeypatch.setattr(distiller, "distillEnabled", lambda: True)
    agent = SimpleNamespace(config=SimpleNamespace(
        agent_id="agent-a", neuser_id="tenant-a", user_id="user-a", chat_scope="direct",
    ))
    job = distiller.scheduleTurnMemory(
        agent, user_input="房间输入", reply="房间回复", session_id="project_r",
        metadata={"turn_origin": "collaboration", "chat_scope": "room:r"},
    )
    assert job["scope"] == ("agent-a", "tenant-a", "user-a", "room:r")


def test_post_chat_distill_step_accepts_property_agent(queue, monkeypatch):
    """真实 pipeline 的 _agt 是 property；step 不得把它当函数调用（生产 45 条 TypeError）。"""
    from types import SimpleNamespace

    from neurova.memory import distiller
    from neurova.post_chat_memory import PostChatMemoryMixin

    agent = SimpleNamespace(agent_id="agent-a")
    seen = {}

    def fakeSchedule(agentObj, *, user_input, reply, session_id="", metadata=None, memory_type="episodic"):
        seen["agent"] = agentObj
        return {}

    monkeypatch.setattr(distiller, "scheduleTurnMemory", fakeSchedule)

    class _Pipeline(PostChatMemoryMixin):
        @property
        def _agt(self):
            return agent

    asyncio.run(_Pipeline()._step_memory_distill("输入", "回复", "s1"))
    assert seen["agent"] is agent


def test_post_chat_distill_step_forwards_turn_metadata(queue, monkeypatch):
    from types import SimpleNamespace

    from neurova.memory import distiller
    from neurova.post_chat_memory import PostChatMemoryMixin

    seen = {}

    def fakeSchedule(agent, *, user_input, reply, session_id="", metadata=None, memory_type="episodic"):
        seen["metadata"] = metadata
        seen["memory_type"] = memory_type
        return {"scope": ("agent-a", "tenant-a", "user-a", "room:r")}

    async def fakeDrain(handler, *, scope, maxJobs):
        seen["scope"] = scope
        return 1

    monkeypatch.setattr(distiller, "scheduleTurnMemory", fakeSchedule)
    monkeypatch.setattr("neurova.memory_jobs.drainMemoryJobsAsync", fakeDrain)
    pipeline = PostChatMemoryMixin()
    pipeline._agt = lambda: SimpleNamespace()
    metadata = {"turn_origin": "collaboration", "chat_scope": "room:r", "memory_type": "semantic"}
    asyncio.run(pipeline._step_memory_distill(
        "房间输入", "房间回复", "project_r", metadata=metadata,
    ))
    assert seen == {
        "metadata": metadata, "memory_type": "semantic",
        "scope": ("agent-a", "tenant-a", "user-a", "room:r"),
    }


def test_memory_skill_and_workflow_use_turn_chat_scope(queue, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from neurova.core import turn_context
    from neurova.memory.pending_memory import PendingMemoryStore
    from neurova.skills.builtin.memory_executor import MemorySkillExecutor

    store = PendingMemoryStore(str(tmp_path / "pending.db"))
    manager = SimpleNamespace(_agent_id="agent-a", memoryScope=lambda: ("tenant-a", "user-a"))
    executor = MemorySkillExecutor(manager, pending_store=store)
    try:
        turn_context.set_turn_chat_scope("room:r")
        result = executor.execute({"action": "store", "content": "技能房间候选"})
        assert result.success is True
        rows = store.list_pending(scope=("agent-a", "tenant-a", "user-a", "room:r"))
        assert len(rows) == 1

        from neurova.collaboration.neurflow import builtin

        monkeypatch.setattr(builtin, "_get_memory_manager", lambda: manager)
        monkeypatch.setattr("neurova.memory.pending_memory.get_pending_memory_store", lambda: store)
        outcome = asyncio.run(builtin.exec_memory_save(
            {"content": "工作流房间候选"}, {"user_id": "user-a"},
        ))
        assert outcome["output"]["pending"] is True
        rows = store.list_pending(scope=("agent-a", "tenant-a", "user-a", "room:r"))
        assert len(rows) == 2
    finally:
        turn_context.set_turn_chat_scope(None)
        store.close()


def test_turn_distillation_uses_persisted_full_scope(queue, monkeypatch):
    """恢复执行必须使用落盘四元作用域，不能从 Agent 默认配置重猜租户/chat_scope。"""
    from types import SimpleNamespace

    from neurova.memory import distiller

    seen = {}

    async def fakeDistill(agent, *, user_input, reply, session_id="", scope, memory_type="episodic"):
        seen["scope"] = scope
        seen["memory_type"] = memory_type
        return {"submitted": 0}

    monkeypatch.setattr(distiller, "distillTurnMemory", fakeDistill)
    import neurova.api.endpoints as endpoints
    agent = SimpleNamespace(config=SimpleNamespace(
        agent_id="agent-a", neuser_id="tenant-a", user_id="user-a", chat_scope="direct",
    ))
    monkeypatch.setattr(endpoints, "get_agent_instance", lambda agent_id: agent)
    job = enqueueMemoryJob(
        "memory_distill",
        {"target": "turn", "user_input": "输入", "reply": "回复", "session_id": "s", "memory_type": "semantic"},
        ("agent-a", "tenant-b", "user-b", "room:r1"),
    )
    asyncio.run(drainMemoryJobsAsync(
        handleMemoryJob, scope=("agent-a", "tenant-b", "user-b", "room:r1"), maxJobs=1,
    ))
    assert getMemoryJob(job["job_id"])["status"] == "done"
    assert seen["scope"] == ("agent-a", "tenant-b", "user-b", "room:r1")
    assert seen["memory_type"] == "semantic"


def test_backoff_is_capped_at_1800_seconds(tmp_path, monkeypatch):
    import neurova.evolution.job_queue as jobQueueModule

    localQueue = EvolutionJobQueue(db_path=tmp_path / "capped.db", max_attempts=20)
    now = 1000.0
    monkeypatch.setattr(jobQueueModule.time, "time", lambda: now)
    localQueue.enqueue("memory_distill", {"text": "A"}, "a", scope=SCOPE_A)
    try:
        for attempt in range(1, 11):
            job = localQueue.claim("worker", scope=SCOPE_A, kind="memory_distill")
            assert job is not None
            assert localQueue.fail(job["id"], job["lease_token"], "boom")
            expected = min(1800.0, 5.0 * 2 ** (attempt - 1))
            assert localQueue.get(job["id"])["next_run_at"] == now + expected
            now += expected
    finally:
        localQueue.close()


def test_wait_for_job_allows_other_worker_to_finish(queue):
    from neurova.memory_jobs import waitForMemoryJob

    job = enqueueMemoryJob("memory_import", {"memories": []}, SCOPE_A)
    claimed = queue.claim("other-worker", scope=SCOPE_A, kind="memory_import")

    async def run():
        waiter = asyncio.create_task(waitForMemoryJob(job["job_id"], timeout=1.0))
        await asyncio.sleep(0.02)
        queue.complete(claimed["id"], claimed["lease_token"], {"imported": 0})
        return await waiter

    record = asyncio.run(run())
    assert record["status"] == "done"
    assert record["result"] == {"imported": 0}


def test_startup_worker_recovers_and_executes_inflight_job(queue):
    from neurova.memory_jobs import registerMemoryJobHandler, runMemoryJobWorker

    job = enqueueMemoryJob("memory_consolidate", {"phase": "deep_sleep"}, SCOPE_A)
    claimed = queue.claim("dead-worker", scope=SCOPE_A, kind="memory_consolidate")
    assert queue.get(claimed["id"])["status"] == "running"
    seen = []
    registerMemoryJobHandler(
        "memory_consolidate", SCOPE_A,
        lambda current: seen.append(current["payload"]["phase"]) or {"ok": True},
    )

    async def run():
        worker = asyncio.create_task(runMemoryJobWorker(pollInterval=0.2))
        try:
            for _ in range(100):
                record = getMemoryJob(job["job_id"])
                if record["status"] == "done":
                    break
                await asyncio.sleep(0.02)
            assert record["status"] == "done"
            assert record["attempts"] == 2
        finally:
            worker.cancel()
            try:
                await worker
            except asyncio.CancelledError:
                pass

    asyncio.run(run())
    assert seen == ["deep_sleep"]


def test_recover_memory_jobs_does_not_touch_evolution_job(queue):
    evolution = queue.enqueue("skill_evolve", {"x": 1}, "evolution")
    queue.claim("evolution-worker")
    memory = enqueueMemoryJob("memory_import", {"memories": []}, SCOPE_A)
    queue.claim("dead-memory-worker", scope=SCOPE_A, kind="memory_import")
    assert recoverMemoryJobs() == 1
    assert queue.get(evolution["job_id"])["status"] == "running"
    assert queue.get(memory["job_id"])["status"] == "pending"


def test_unscoped_consumer_cannot_claim_scoped_memory_job(queue):
    enqueueMemoryJob("memory_distill", {"text": "A"}, SCOPE_A, idempotencyKey="a")
    assert queue.claim("evolution-worker") is None


def test_restart_recovers_inflight_without_incrementing_attempts(queue, tmp_path):
    enqueueMemoryJob("memory_distill", {"text": "A"}, SCOPE_A, idempotencyKey="a")
    first = queue.claim("worker", scope=SCOPE_A, kind="memory_distill")
    assert first["attempts"] == 1
    assert queue.checkpoint(first["id"], first["lease_token"], "step", "committed")

    restarted = EvolutionJobQueue(db_path=tmp_path / "jobs.db")
    try:
        assert restarted.recover_inflight(scope=SCOPE_A, kind="memory_distill") == 1
        assert restarted.get(first["id"])["attempts"] == 1
        second = restarted.claim("worker-2", scope=SCOPE_A, kind="memory_distill")
        assert second["attempts"] == 2
        assert second["payload"]["checkpoint"] == {"step": "committed"}
    finally:
        restarted.close()


def test_retry_uses_five_second_exponential_backoff(queue):
    enqueueMemoryJob("memory_distill", {"text": "A"}, SCOPE_A, idempotencyKey="a")
    job = queue.claim("worker", scope=SCOPE_A, kind="memory_distill")
    assert queue.fail(job["id"], job["lease_token"], "boom") is True
    failed = getMemoryJob(job["id"])
    assert failed["status"] == "failed_retryable"
    assert failed["next_run_at"] >= time.time() + 4
    assert queue.claim("worker", scope=SCOPE_A, kind="memory_distill") is None


def test_checkpoint_prevents_replaying_committed_step(queue, monkeypatch):
    import neurova.evolution.job_queue as jobQueueModule

    enqueueMemoryJob("memory_distill", {"text": "A"}, SCOPE_A, idempotencyKey="a")
    calls = []
    now = time.time()
    monkeypatch.setattr(jobQueueModule.time, "time", lambda: now)

    def handler(job):
        checkpoint = job["payload"].get("checkpoint", {})
        if checkpoint.get("step") == "committed":
            calls.append("skipped")
            return
        calls.append("step")
        queue.checkpoint(job["id"], job["lease_token"], "step", "committed")
        raise RuntimeError("retry")

    drainMemoryJobs(handler, scope=SCOPE_A, maxJobs=1)
    monkeypatch.setattr(jobQueueModule.time, "time", lambda: now + 6)
    drainMemoryJobs(handler, scope=SCOPE_A, maxJobs=1)
    assert calls == ["step", "skipped"]


def test_recover_and_drain_are_scope_isolated(queue):
    jobA = enqueueMemoryJob("memory_distill", {"text": "A"}, SCOPE_A, idempotencyKey="a")
    jobB = enqueueMemoryJob("memory_distill", {"text": "B"}, SCOPE_B, idempotencyKey="b")
    seen = []
    recoverMemoryJobs()
    drainMemoryJobs(lambda job: seen.append(job["payload"]["text"]), scope=SCOPE_A)
    assert seen == ["A"]
    assert getMemoryJob(jobA["job_id"])["status"] == "done"
    assert getMemoryJob(jobB["job_id"])["status"] == "pending"


def test_idempotency_key_is_partitioned_by_full_scope(queue):
    first = enqueueMemoryJob("memory_distill", {"text": "A"}, SCOPE_A, idempotencyKey="same")
    second = enqueueMemoryJob("memory_distill", {"text": "B"}, SCOPE_B, idempotencyKey="same")
    assert first["created"] is True
    assert second["created"] is True
    assert first["job_id"] != second["job_id"]


def test_turn_distill_job_never_persists_raw_secret_or_pii(queue, monkeypatch):
    from types import SimpleNamespace

    from neurova.cognitive_layers.memory_layer import security as securityModule
    from neurova.memory import distiller

    monkeypatch.setenv("NEUROVA_MEMORY_SECURITY_WRITE_ACTION", "redact")
    securityModule.reset_memory_security()
    monkeypatch.setattr(distiller, "distillEnabled", lambda: True)
    agent = SimpleNamespace(config=SimpleNamespace(agent_id="agent-a", neuser_id="tenant-a"))
    secret = "sk-test-1234567890abcdef"
    job = distiller.scheduleTurnMemory(
        agent, user_input=f"密钥 {secret}", reply="普通回复", session_id="session-a",
    )
    payload = json.dumps(getMemoryJob(job["job_id"])["payload"], ensure_ascii=False)
    assert secret not in payload
    assert "[REDACTED:" in payload

    piiJob = distiller.scheduleTurnMemory(
        agent, user_input="联系人 alice@example.com", reply="普通回复", session_id="session-b",
    )
    assert piiJob == {}
    securityModule.reset_memory_security()


def test_document_distill_job_never_persists_raw_secret_or_pii(queue, monkeypatch):
    from types import SimpleNamespace

    from neurova.cognitive_layers.memory_layer import security as securityModule
    from neurova.knowledge.document_pipeline import ParsedDocument
    from neurova.memory import distiller

    monkeypatch.setenv("NEUROVA_MEMORY_SECURITY_WRITE_ACTION", "redact")
    securityModule.reset_memory_security()
    monkeypatch.setattr(distiller, "distillEnabled", lambda: True)
    import neurova.api.endpoints as endpoints
    agent = SimpleNamespace(config=SimpleNamespace(agent_id="agent-a", neuser_id="tenant-a"))
    monkeypatch.setattr(endpoints, "get_agent_instance", lambda agent_id: agent)
    secret = "sk-test-1234567890abcdef"
    document = ParsedDocument(
        doc_id="doc-a", source_type="md", source_path="a.md", ingest_time="2026-11-30",
        content=f"文档密钥 {secret}", metadata={"note": f"密钥 {secret}"},
        chunks=[{"content": f"块密钥 {secret}"}],
    )

    async def run():
        job = distiller.scheduleDocumentMemory(
            "agent-a", document, {"neuser_id": "tenant-a", "user_id": "user-a"},
            source_id="doc-a",
        )
        await job["task"]
        return job

    job = asyncio.run(run())
    payload = json.dumps(getMemoryJob(job["job_id"])["payload"], ensure_ascii=False)
    assert secret not in payload
    assert "[REDACTED:" in payload
    securityModule.reset_memory_security()


def test_consolidation_recovery_reads_only_job_owner_scope(queue, monkeypatch):
    import contextlib
    from types import SimpleNamespace

    import neurova.api.endpoints as endpoints
    from neurova.core.idle_tracker import IdleTimeTracker
    from neurova.memory_job_handlers import _consolidate

    class ScopedManager:
        _agent_id = "agent-a"

        def __init__(self):
            self.scope = None
            self.reads = []
            self.promotionCalls = []

        @contextlib.contextmanager
        def request_scope(self, neuser_id=None, user_id=None):
            previous = self.scope
            self.scope = (neuser_id, user_id)
            try:
                yield self
            finally:
                self.scope = previous

        def memoryScope(self):
            return self.scope or ("tenant-a", "user-a")

        def run_promotion_cycle(self, **kwargs):
            self.promotionCalls.append(kwargs)
            return 0

        def get_all_memories(self, scoped=False):
            self.reads.append((scoped, self.scope))
            rows = [
                {"id": "a", "neuser_id": "tenant-a", "user_id": "user-a"},
                {"id": "b", "neuser_id": "tenant-a", "user_id": "user-b"},
            ]
            if scoped:
                return [row for row in rows if (row["neuser_id"], row["user_id"]) == self.scope]
            return rows

    class Consolidation:
        def __init__(self):
            self.inductionScopes = []

        def get_settings(self):
            return {}

        def run_sleep_cycle(self, rows, phase=None):
            return {"rows": [getattr(row, "id") for row in rows]}

        def run_induction_cycle(self, scope=None):
            self.inductionScopes.append(scope)
            return {}

    manager = ScopedManager()
    tracker = IdleTimeTracker()
    consolidation = Consolidation()
    tracker.set_memory_manager(manager)
    tracker.set_sleep_consolidation(consolidation)
    agent = SimpleNamespace(idle_tracker=tracker, memory_manager=manager)
    monkeypatch.setattr(endpoints, "get_agent_instance", lambda agent_id: agent)

    result = _consolidate({"scope": SCOPE_A, "payload": {"phase": "light_sleep"}})
    assert result["rows"] == ["a"]
    assert manager.reads == [(True, ("tenant-a", "user-a"))]
    assert manager.promotionCalls[0]["scoped"] is True
    tracker._run_sleep_induction(SCOPE_A)
    assert consolidation.inductionScopes == [SCOPE_A]


def test_idle_monitor_uses_recorded_full_scope_without_request_context(queue, monkeypatch, tmp_path):
    """请求身份在线程中缺席，也必须按请求边界记录的完整四元作用域分桶执行。"""
    import threading
    from types import SimpleNamespace

    from neurova.cognitive_layers.memory_layer.manager import MemoryManager
    from neurova.cognitive_layers.memory_layer.sleep import SleepConsolidation
    from neurova.core.idle_tracker import IdleTimeTracker
    from neurova.core.identity_context import set_request_user_id
    from neurova.core.turn_context import get_turn_chat_scope, set_turn_chat_scope

    manager = MemoryManager(
        db_path=str(tmp_path / "idle.db"), agent_id="agent-a",
        neuser_id="tenant-default", user_id="user-default", enable_buffer=False,
    )
    tracker = IdleTimeTracker()
    sleep = SleepConsolidation(memory_manager=manager)
    tracker.set_memory_manager(manager)
    tracker.set_sleep_consolidation(sleep)
    seen = []
    originalGetAll = manager.get_all_memories

    def observedGetAll(*args, **kwargs):
        seen.append((manager.memoryScope(), get_turn_chat_scope()))
        return originalGetAll(*args, **kwargs)

    monkeypatch.setattr(manager, "get_all_memories", observedGetAll)
    for scope, suffix in ((SCOPE_A, "a"), (("agent-a", "tenant-a", "user-b", "room:r"), "b")):
        with manager.request_scope(neuser_id=scope[1], user_id=scope[2]):
            set_turn_chat_scope(scope[3])
            try:
                manager.remember(f"咖啡偏好 {suffix}", id=suffix,
                                 metadata={"chat_scope": scope[3]})
            finally:
                set_turn_chat_scope(None)
        with manager.request_scope(neuser_id=scope[1], user_id=scope[2]):
            set_request_user_id(scope[2])
            set_turn_chat_scope(scope[3])
            try:
                tracker.record_activity()
            finally:
                set_request_user_id(None)
                set_turn_chat_scope(None)

    failures = []

    def runMonitor():
        try:
            tracker._trigger_consolidation("light_sleep")
        except Exception as exc:  # 线程异常必须回到主断言，不能静默漏跑
            failures.append(exc)

    thread = threading.Thread(target=runMonitor)
    thread.start()
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert not failures
    assert set(seen) == {(("tenant-a", "user-a"), "direct"),
                         (("tenant-a", "user-b"), "room:r")}
    assert {tuple(row["memories_involved"]) for row in sleep.get_dream_logs(limit=10)} == {
        ("a",), ("b",),
    }

