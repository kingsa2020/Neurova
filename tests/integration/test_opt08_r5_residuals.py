# -*- coding: utf-8 -*-
"""OPT-08 R5 残余：真实文件、SQLite 与子进程链路，不模拟业务对象。"""
from __future__ import annotations

import asyncio
import inspect
import json
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from neurova.channels.base import ChannelMessage
from neurova.channels.channel_ingress_queue import ChannelIngressQueue
from neurova.collaboration.neurflow.storage import NeurflowStorage
from neurova.collaboration.neurflow.store_connections import StoreConnectionManager
from neurova.collaboration.outbox_delivery import sweepUndeliveredEvents
from neurova.collaboration.outbox_handler import EventStatus, OutboxHandler, OutboxPersistenceError
from neurova.knowledge.ingest_queue import KnowledgeIngressQueue
from neurova.llm.providers.secret_store_clean import SecretStore
from neurova.memory.pending_memory import PendingMemoryStore
from neurova.workflow.scripted.engine import runScriptedWorkflowSubprocess
from neurova.workflow.scripted.journal import WorkflowJournal


def _message(message_id: str) -> ChannelMessage:
    return ChannelMessage(
        channel_type="feishu", message_id=message_id, sender_id="u1",
        sender_name="用户", content="hello", chat_id="chat-1",
    )


def test_outbox_confirmation_persistence_failure_rolls_back_memory(tmp_path, monkeypatch):
    outbox = OutboxHandler(data_dir=str(tmp_path / "outbox"))
    event = outbox.publish("agent_created", "agent-1", {})
    event.mark_sent()
    event.mark_delivered()
    monkeypatch.setattr(
        "neurova.collaboration.outbox_delivery.notificationFaceHasEvent", lambda current: True
    )
    monkeypatch.setattr(outbox, "saveEvent", lambda current: False)

    with pytest.raises(OutboxPersistenceError):
        sweepUndeliveredEvents(outbox)

    assert "sweep_confirmed_at" not in event.metadata
    persisted = json.loads((tmp_path / "outbox" / "events" / f"{event.event_id}.json").read_text())
    assert "sweep_confirmed_at" not in persisted["metadata"]


def _store(tmp_path):
    storage = NeurflowStorage(str(tmp_path / "neurflow.db"))
    secrets = SecretStore(master_key="opt08-test-key", storage_path=str(tmp_path / "secrets.json"))
    return storage, secrets, StoreConnectionManager(storage, secrets)


class _DeleteFailsOnce:
    def __init__(self, inner):
        self.inner = inner
        self.failed = False

    def get(self, key):
        return self.inner.get(key)

    def set(self, key, value):
        return self.inner.set(key, value)

    def delete(self, key):
        if key.endswith("REFRESH_TOKEN") and not self.failed:
            self.failed = True
            raise OSError("模拟单个槽位删除失败")
        return self.inner.delete(key)


def test_store_delete_partial_failure_restores_every_deleted_slot(tmp_path):
    storage, secrets, manager = _store(tmp_path)
    try:
        conn = manager.create_store(
            "taobao", "店", credentials={
                "app_key": "aaaa1111", "app_secret": "bbbb2222",
                "access_token": "cccc3333", "refresh_token": "dddd4444",
            },
        )
        failing = StoreConnectionManager(storage, _DeleteFailsOnce(secrets))
        result = failing.delete_store(conn.store_id)
        assert not result.ok and result.credentialErrors == ["REFRESH_TOKEN"]
        assert manager.get_store(conn.store_id) is not None
        assert secrets.get(f"STORE_{conn.store_id}_APP_KEY") == "aaaa1111"
        assert secrets.get(f"STORE_{conn.store_id}_APP_SECRET") == "bbbb2222"
        assert secrets.get(f"STORE_{conn.store_id}_ACCESS_TOKEN") == "cccc3333"
        assert secrets.get(f"STORE_{conn.store_id}_REFRESH_TOKEN") == "dddd4444"
    finally:
        storage.close()


def test_store_refresh_row_failure_restores_previous_access_token(tmp_path):
    storage, secrets, manager = _store(tmp_path)
    try:
        conn = manager.create_store(
            "taobao", "店", credentials={"access_token": "old-token", "refresh_token": "refresh"}
        )

        async def refreshThenCloseRowStore(platform, creds):
            storage.close()
            return "new-token"

        manager._platform_refresh = refreshThenCloseRowStore
        with pytest.raises(Exception):
            asyncio.run(manager.refresh_token(conn.store_id))
        assert secrets.get(f"STORE_{conn.store_id}_ACCESS_TOKEN") == "old-token"
    finally:
        storage.close()


def test_script_intent_is_durable_before_tool_side_effect(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path))
    journal = WorkflowJournal("intent-before-effect")
    observed = []

    async def callTool(name, params):
        observed.append([row["kind"] for row in journal.readRows()])
        return {"success": True}

    script = "async def main(ctx):\n    await ctx.callTool('file_write', {'path': 'x'})\n"
    result = asyncio.run(runScriptedWorkflowSubprocess(script, callTool, journal))
    assert result["success"] is True, result
    assert observed == [["callIntent"]]


def test_script_resume_refuses_unknown_inflight_side_effect(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path))
    journal = WorkflowJournal("unknown-inflight")
    journal.append({
        "seq": 1, "kind": "callIntent", "name": "file_write", "params": {"path": "x"},
    })
    invoked = []

    async def callTool(name, params):
        invoked.append(name)
        return {"success": True}

    script = "async def main(ctx):\n    await ctx.callTool('file_write', {'path': 'x'})\n"
    result = asyncio.run(
        runScriptedWorkflowSubprocess(script, callTool, journal, resumeRows=journal.readRows())
    )
    assert result["success"] is False
    assert result["status"] == "interrupted"
    assert invoked == []


def test_channel_cross_instance_claims_are_serialized(tmp_path):
    db_path = tmp_path / "ingress.db"
    first = ChannelIngressQueue(db_path)
    second = ChannelIngressQueue(db_path)
    try:
        first.enqueue(_message("one"))
        first.enqueue(_message("two"))
        blocker = sqlite3.connect(db_path)
        blocker.execute("BEGIN IMMEDIATE")
        gate = threading.Barrier(3)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(claimAfterGate, queue, gate) for queue in (first, second)]
            gate.wait()
            time.sleep(0.15)
            blocker.rollback()
            blocker.close()
            claimed = [future.result(timeout=5) for future in futures]
        assert {event.message.message_id for event in claimed} == {"one", "two"}
    finally:
        first.close()
        second.close()


def claimAfterGate(queue, gate):
    gate.wait()
    event = queue.claim(worker="worker")
    assert event is not None
    return event


def test_channel_stale_worker_cannot_ack_new_workers_claim(tmp_path):
    queue = ChannelIngressQueue(tmp_path / "ingress.db", lease_seconds=0)
    try:
        queue.enqueue(_message("one"))
        old = queue.claim("old")
        queue.lease_seconds = -1
        current = queue.claim("new")
        assert current is not None
        queue.ack(old.event_id)
        row = sqlite3.connect(queue.db_path).execute(
            "SELECT status, claimed_by FROM channel_ingress_events WHERE id=?", (old.event_id,)
        ).fetchone()
        assert row == ("processing", "new")
    finally:
        queue.close()


def test_pending_memory_cross_instance_claim_is_one_write_transaction(tmp_path):
    db_path = tmp_path / "pending.db"
    first = PendingMemoryStore(str(db_path))
    second = PendingMemoryStore(str(db_path))
    gate = threading.Barrier(2)
    sourceLines, firstLine = inspect.getsourcelines(PendingMemoryStore.claim)
    lookupLine = firstLine + next(
        index for index, line in enumerate(sourceLines) if "if row is not None:" in line
    )

    def pauseAfterLookup(frame, event, arg):
        if (frame.f_code is PendingMemoryStore.claim.__code__
                and event == "line" and frame.f_lineno == lookupLine):
            try:
                gate.wait(timeout=0.5)
            except threading.BrokenBarrierError:
                pass
        return pauseAfterLookup
    threading.settrace(pauseAfterLookup)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(claimPendingAfterGate, store, gate) for store in (first, second)]
            results = [future.result(timeout=5) for future in futures]
        assert sum(result["claimed"] for result in results) == 1
        assert sorted(result["reason"] for result in results if not result["claimed"]) == ["lease_held"]
    finally:
        threading.settrace(None)
        first.close()
        second.close()


def claimPendingAfterGate(store, gate):
    return store.claim("同一事实", holder="worker")


@pytest.mark.parametrize("transition", ["ack", "nack", "dead"])
def test_ingest_stale_worker_cannot_overwrite_new_claim_or_delete_file(tmp_path, transition):
    queue = KnowledgeIngressQueue(tmp_path / "ingress.db", tmp_path / "files", lease_seconds=0)
    try:
        task = queue.enqueue_upload("a.txt", b"payload", "agent", "user")
        old = queue.claim("old")
        queue.lease_seconds = -1
        current = queue.claim("new")
        assert current is not None
        if transition == "ack":
            queue.ack(task["task_id"], ["old-result"])
        elif transition == "nack":
            queue.nack(task["task_id"], "old-error")
        else:
            queue.dead(task["task_id"], "old-error")
        row = queue.get(task["task_id"])
        assert row["status"] == "processing"
        assert row["claimed_by"] == "new"
        assert row["result_ids"] == "[]"
        assert current["claim_token"] != old["claim_token"]
        assert Path(task["storage_path"]).exists()
    finally:
        queue.close()
