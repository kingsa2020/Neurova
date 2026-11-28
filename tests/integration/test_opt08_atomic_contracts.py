# -*- coding: utf-8 -*-
"""OPT-08：真实 SQLite/文件链上的事务与原子写契约。

红灯判据分别咬住：单源原子写的 fsync/失败保留、跨实例写竞争、店铺属主
覆盖、journal 半行尾部、摄取文件+任务行半提交、跨实例 claim 与启动补偿。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import neurova.core.atomic_io as atomic_module
import neurova.collaboration.outbox_handler as outbox_module
from neurova.collaboration.neurflow.models import StoreConnection
from neurova.collaboration.neurflow.storage import NeurflowStorage
from neurova.collaboration.outbox_handler import (
    EventStatus,
    OutboxHandler,
    OutboxPersistenceError,
    reset_outbox_handler,
)
from neurova.knowledge.ingest_queue import KnowledgeIngressQueue
from neurova.workflow.scripted.journal import WorkflowJournal


def test_atomic_write_fsync_failure_keeps_previous_file(tmp_path, monkeypatch):
    target = tmp_path / "store.json"
    target.write_text('{"version": 1}', encoding="utf-8")

    def refuseFsync(fd):
        raise OSError("模拟钉盘失败")

    monkeypatch.setattr(atomic_module.os, "fsync", refuseFsync)
    with pytest.raises(OSError, match="钉盘失败"):
        atomic_module.atomic_write_text(target, '{"version": 2}')

    assert target.read_text(encoding="utf-8") == '{"version": 1}'
    assert list(tmp_path.glob("*.tmp")) == []


def test_atomic_write_serializes_same_path_across_threads(tmp_path):
    target = tmp_path / "shared.json"
    atomic_module.atomic_write_text(target, '{"value": -1}')

    def write(value):
        atomic_module.atomic_write_text(target, json.dumps({"value": value}))

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(write, range(80)))

    assert json.loads(target.read_text(encoding="utf-8"))["value"] in range(80)
    assert list(tmp_path.glob("*.tmp")) == []


def test_store_upsert_cannot_replace_another_owners_row(tmp_path):
    storage = NeurflowStorage(str(tmp_path / "neurflow.db"))
    try:
        original = StoreConnection(
            store_id="store_shared", platform="jd", store_name="甲店", user_id="owner-a",
            created_at=1.0, updated_at=1.0,
        )
        assert storage.save_store_connection(original) is True
        attacker = StoreConnection(
            store_id="store_shared", platform="pdd", store_name="乙店", user_id="owner-b",
            created_at=2.0, updated_at=2.0,
        )
        with pytest.raises(PermissionError, match="其他用户"):
            storage.save_store_connection(attacker)
        loaded = storage.get_store_connection("store_shared", "owner-a")
        assert loaded is not None and loaded.store_name == "甲店"
        assert storage.get_store_connection("store_shared", "owner-b") is None
    finally:
        storage.close()


def test_outbox_concurrent_status_writes_do_not_share_temp_file(tmp_path):
    reset_outbox_handler()
    first = OutboxHandler(data_dir=str(tmp_path))
    event = first.publish("agent_created", "agent-a", {"n": 1})
    reset_outbox_handler()
    second = OutboxHandler(data_dir=str(tmp_path))
    realAtomicWrite = outbox_module.atomic_write_text
    firstWrite = threading.Event()
    secondWrite = threading.Event()
    writes = 0
    writesLock = threading.Lock()

    def coordinatedWrite(path, text):
        nonlocal writes
        with writesLock:
            writes += 1
            ordinal = writes
        if ordinal == 1:
            firstWrite.set()
            assert secondWrite.wait(3), "第二次状态写没有进入原子写阶段"
        else:
            secondWrite.set()
        return realAtomicWrite(path, text)

    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(outbox_module, "atomic_write_text", coordinatedWrite)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: first.saveEvent(event), range(2)))
        assert results == [True, True]
        saved = json.loads((tmp_path / "events" / f"{event.event_id}.json").read_text(encoding="utf-8"))
        assert saved["event_id"] == event.event_id
        assert list((tmp_path / "events").glob("*.tmp")) == []
    finally:
        monkeypatch.undo()
        reset_outbox_handler()


def test_outbox_delivery_persistence_failure_is_not_reported_as_success(tmp_path, monkeypatch):
    reset_outbox_handler()
    handler = OutboxHandler(data_dir=str(tmp_path))
    try:
        handler.register_handler("t", lambda event: True)
        event = handler.publish("t", "agent-a", {})
        monkeypatch.setattr(handler, "_save_event", lambda current: False)
        with pytest.raises(OutboxPersistenceError):
            handler.process_pending_events()
        onDisk = json.loads((tmp_path / "events" / f"{event.event_id}.json").read_text(encoding="utf-8"))
        assert onDisk["status"] == EventStatus.PENDING.value
    finally:
        reset_outbox_handler()


def test_outbox_dead_letter_failure_propagates_and_keeps_pending(tmp_path, monkeypatch):
    reset_outbox_handler()
    handler = OutboxHandler(data_dir=str(tmp_path))
    try:
        handler.register_handler("t", lambda event: False)
        event = handler.publish("t", "agent-a", {})
        event.max_retries = 0
        realReplace = atomic_module.os.replace
        refused = False

        def refuseDeadLetterOnce(source, target):
            nonlocal refused
            if "dead-letter" in Path(target).parts and not refused:
                refused = True
                raise OSError("模拟死信落盘失败")
            return realReplace(source, target)

        monkeypatch.setattr(atomic_module.os, "replace", refuseDeadLetterOnce)
        with pytest.raises(OutboxPersistenceError, match="死信"):
            handler.process_pending_events()
        assert (tmp_path / "events" / f"{event.event_id}.json").exists()
        assert event.status == EventStatus.PENDING, "死信失败必须把内存状态补偿回可重试"
        handler.process_pending_events()
        assert not (tmp_path / "events" / f"{event.event_id}.json").exists()
        assert (tmp_path / "dead-letter" / f"{event.event_id}.json").is_file()
    finally:
        reset_outbox_handler()


def test_journal_append_after_partial_tail_preserves_next_complete_row(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path))
    journal = WorkflowJournal("partial-tail")
    journal.path.parent.mkdir(parents=True, exist_ok=True)
    journal.path.write_text('{"seq": 1, "kind": "log", "message": "完整行"}\n{"seq": 2', encoding="utf-8")

    journal.append({"seq": 3, "kind": "log", "message": "崩溃后新行"})

    assert journal.readRows() == [
        {"seq": 1, "kind": "log", "message": "完整行"},
        {"seq": 3, "kind": "log", "message": "崩溃后新行"},
    ]


def test_journal_write_failure_is_not_swallowed(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path))
    journal = WorkflowJournal("blocked")
    blocked = tmp_path / "blocked"
    blocked.write_text("目录位置被文件占用", encoding="utf-8")
    journal.path = blocked / "run.jsonl"
    with pytest.raises(OSError):
        journal.append({"seq": 1, "kind": "log", "message": "必须诚实失败"})


def test_journal_concurrent_instances_preserve_every_row(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path))
    first = WorkflowJournal("shared")
    second = WorkflowJournal("shared")

    def append(journal, start):
        for seq in range(start, start + 40):
            journal.append({"seq": seq, "kind": "log", "message": str(seq)})

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(append, first, 0), pool.submit(append, second, 100)]
        for future in futures:
            future.result()

    rows = first.readRows()
    assert len(rows) == 80
    assert {row["seq"] for row in rows} == set(range(40)) | set(range(100, 140))


def test_ingest_insert_failure_leaves_no_orphan_upload(tmp_path):
    queue = KnowledgeIngressQueue(tmp_path / "ingress.db", files_dir=tmp_path / "files")
    try:
        with sqlite3.connect(tmp_path / "ingress.db") as conn:
            conn.execute(
                "CREATE TRIGGER reject_ingress BEFORE INSERT ON knowledge_ingress_events "
                "BEGIN SELECT RAISE(ABORT, '模拟任务行写入失败'); END"
            )
        with pytest.raises(sqlite3.IntegrityError, match="任务行写入失败"):
            queue.enqueue_upload("a.txt", b"content", "default", "u1")
        assert list((tmp_path / "files").iterdir()) == []
    finally:
        queue.close()


def test_ingress_claim_is_exclusive_across_queue_instances(tmp_path):
    dbPath = tmp_path / "ingress.db"
    first = KnowledgeIngressQueue(dbPath, files_dir=tmp_path / "files", lease_seconds=60)
    second = KnowledgeIngressQueue(dbPath, files_dir=tmp_path / "files", lease_seconds=60)
    try:
        for index in range(20):
            first.enqueue_upload(f"{index}.txt", f"content-{index}".encode(), "default", "u1")
        start = threading.Barrier(2)

        def drain(queue, worker):
            start.wait()
            return [queue.claim(worker) for _ in range(20)]

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(drain, first, "worker-a"), pool.submit(drain, second, "worker-b")]
            claimed = [row for future in futures for row in future.result() if row is not None]
        taskIds = [row["task_id"] for row in claimed]
        assert len(taskIds) == len(set(taskIds)), "两个队列实例并发 claim 不得交付同一任务"
        assert all(row["attempt"] == 1 for row in claimed)
    finally:
        first.close()
        second.close()


def test_ingress_startup_removes_staging_row_and_file(tmp_path):
    queue = KnowledgeIngressQueue(tmp_path / "ingress.db", files_dir=tmp_path / "files")
    try:
        taskId = "kin_staging"
        stored = tmp_path / "files" / f"{taskId}__a.txt"
        stored.write_bytes(b"uncommitted content")
        with sqlite3.connect(tmp_path / "ingress.db") as conn:
            conn.execute(
                "INSERT INTO knowledge_ingress_events (task_id, dedupe_key, source, filename,"
                " storage_path, agent_id, user_id, tenant_id, status, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,'staging',?,?)",
                (taskId, "up:staging", "upload", "a.txt", str(stored), "default", "u1",
                 "default", "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"),
            )
        assert queue.reconcile_at_startup() == []
        assert queue.get(taskId) is None
        assert not stored.exists()
    finally:
        queue.close()


def test_ingest_duplicate_upload_completes_existing_staging_intent(tmp_path):
    queue = KnowledgeIngressQueue(tmp_path / "ingress.db", files_dir=tmp_path / "files")
    try:
        payload = b"same payload"
        digest = hashlib.sha256(payload).hexdigest()
        taskId = "kin_existing_staging"
        stored = tmp_path / "files" / f"{taskId}__a.txt"
        with sqlite3.connect(tmp_path / "ingress.db") as conn:
            conn.execute(
                "INSERT INTO knowledge_ingress_events (task_id, dedupe_key, source, filename,"
                " storage_path, agent_id, user_id, tenant_id, status, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,'staging',?,?)",
                (taskId, f"up:{digest}:default:default:u", "upload", "a.txt", str(stored),
                 "default", "u", "default", "2026-01-01T00:00:00+00:00",
                 "2026-01-01T00:00:00+00:00"),
            )
        replayed = queue.enqueue_upload("a.txt", payload, "default", "u")
        assert replayed["task_id"] == taskId and replayed["replayed"] is True
        assert replayed["status"] == "pending"
        assert stored.read_bytes() == payload
    finally:
        queue.close()


def test_ingress_startup_removes_legacy_orphan_upload(tmp_path):
    queue = KnowledgeIngressQueue(tmp_path / "ingress.db", files_dir=tmp_path / "files")
    try:
        orphan = tmp_path / "files" / "kin_legacy__a.txt"
        orphan.write_bytes(b"file committed before task row")
        queue.reconcile_at_startup()
        assert not orphan.exists(), "旧半提交留下的无任务行文件必须由启动对账清理"
    finally:
        queue.close()
