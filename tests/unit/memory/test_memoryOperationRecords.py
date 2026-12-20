# -*- coding: utf-8 -*-
"""HS-17 记忆操作记录与 dry-run 预览红灯/守卫测试。

覆盖：
1. memory_operations 独立迁移域建表/列/索引与封闭枚举校验；
2. 操作记录 typed outcome（ok/skipped/fallback/failed）、作用域过滤、聚合、
   reason 脱敏（不存原文）、failed/fallback 审计同源；
3. 写入 dry-run 复用 decideMemoryWrite：与真实写入动作一致、零状态变更、不存原文；
4. 刷新 dry-run 零状态变更，真实 refresh 与记录闭环；
5. 真实写/召回/刷新入口写入操作账本；
6. HTTP dry-run（admission/refresh）与 GET /operations 作用域门/422/关闭开关。
"""
from __future__ import annotations

import json
import sqlite3

import pytest

SCOPE_A = ("agent-a", "tenant-a", "alice", "direct")
SCOPE_B = ("agent-b", "tenant-b", "bob", "direct")


@pytest.fixture(autouse=True)
def _isolateOps(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_MEMORY_OPLOG_DB", str(tmp_path / "operations.db"))
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("NEUROVA_MEMORY_SECURITY_WRITE_ACTION", "redact")
    monkeypatch.delenv("NEUROVA_MEMORY_OPLOG", raising=False)
    monkeypatch.delenv("NEUROVA_MEMORY_DRYRUN", raising=False)
    monkeypatch.delenv("NEUROVA_MEMORY_ADMISSION", raising=False)
    from neurova.cognitive_layers.memory_layer.memory_operation_log import (
        resetMemoryOperationLogStore,
    )
    from neurova.cognitive_layers.memory_layer.security import reset_memory_security
    from neurova.memory_admission import setMemoryAdmissionPolicy

    resetMemoryOperationLogStore()
    reset_memory_security()
    setMemoryAdmissionPolicy("enforce")
    yield
    resetMemoryOperationLogStore()
    reset_memory_security()
    setMemoryAdmissionPolicy("enforce")


class TestOperationLogSchemaAndStore:
    def testMigrationCreatesTableColumnsAndIndexes(self, tmp_path):
        from neurova.cognitive_layers.memory_layer.memory_operation_log import (
            MemoryOperationLogStore,
        )

        store = MemoryOperationLogStore(str(tmp_path / "ops.db"))
        try:
            conn = sqlite3.connect(str(tmp_path / "ops.db"))
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            assert "memory_operations" in tables
            cols = {r[1] for r in conn.execute("PRAGMA table_info(memory_operations)")}
            assert {
                "operation_id", "operation", "outcome", "reason", "duration_ms",
                "agent_id", "neuser_id", "user_id", "chat_scope", "created_at",
            } <= cols
            indexes = {r[1] for r in conn.execute("PRAGMA index_list(memory_operations)")}
            assert "idx_mem_ops_scope_created" in indexes
            conn.close()
        finally:
            store.close()

    def testInvalidEnumsRejectedExplicitly(self, tmp_path):
        from neurova.cognitive_layers.memory_layer.memory_operation_log import (
            MemoryOperationLogStore,
        )

        store = MemoryOperationLogStore(str(tmp_path / "ops.db"))
        try:
            with pytest.raises(ValueError):
                store.record("unknown_op", "ok")
            with pytest.raises(ValueError):
                store.record("write", "unknown_outcome")
        finally:
            store.close()

    def testOutcomeClassificationScopeFilterAggregationAndSanitizedReason(self):
        from neurova.cognitive_layers.memory_layer.memory_operation_log import (
            MemoryOperationLogStore,
            OPERATION_RECALL,
            OPERATION_WRITE,
            OUTCOME_FAILED,
            OUTCOME_FALLBACK,
            OUTCOME_OK,
            OUTCOME_SKIPPED,
        )

        store = MemoryOperationLogStore()
        try:
            secret = "sk-test-1234567890abcdef"
            store.record(OPERATION_WRITE, OUTCOME_OK, reason="stored", durationMs=12.0, scope=SCOPE_A, now=100.0)
            store.record(OPERATION_WRITE, OUTCOME_SKIPPED, reason="MemoryAdmissionPending", durationMs=2.0, scope=SCOPE_A, now=101.0)
            store.record(OPERATION_WRITE, OUTCOME_FAILED, reason=f"error token={secret}", durationMs=5.0, scope=SCOPE_A, now=102.0)
            store.record(OPERATION_RECALL, OUTCOME_OK, reason="results=3", durationMs=8.0, scope=SCOPE_A, now=103.0)
            store.record(OPERATION_RECALL, OUTCOME_FALLBACK, reason="reranker_failed", durationMs=4.0, scope=SCOPE_A, now=104.0)
            store.record(OPERATION_WRITE, OUTCOME_OK, reason="stored", durationMs=1.0, scope=SCOPE_B, now=105.0)

            entriesA = store.listEntries(scope=SCOPE_A, limit=20)
            assert len(entriesA) == 5
            assert all(entry["scope"] == list(SCOPE_A) for entry in entriesA)
            entriesB = store.listEntries(scope=SCOPE_B, limit=20)
            assert len(entriesB) == 1
            assert entriesB[0]["scope"] == list(SCOPE_B)

            failedEntries = store.listEntries(scope=SCOPE_A, outcome=OUTCOME_FAILED)
            assert len(failedEntries) == 1
            assert secret not in failedEntries[0]["reason"], "reason 泄漏原始凭据"
            assert "***" in failedEntries[0]["reason"]

            summaryA = store.aggregate(scope=SCOPE_A)
            assert summaryA["total"] == 5
            assert summaryA["by_operation"][OPERATION_WRITE]["calls"] == 3
            assert summaryA["by_operation"][OPERATION_WRITE]["failed"] == 1
            assert summaryA["by_operation"][OPERATION_WRITE]["skipped"] == 1
            assert summaryA["by_operation"][OPERATION_RECALL]["fallback"] == 1
            assert summaryA["by_operation"][OPERATION_RECALL]["ok"] == 1
            summaryB = store.aggregate(scope=SCOPE_B)
            assert summaryB["total"] == 1
        finally:
            store.close()

    def testFailedAndFallbackAuditedWithoutRawText(self, monkeypatch):
        from neurova.cognitive_layers.memory_layer.memory_operation_log import (
            OPERATION_RECALL,
            OUTCOME_FAILED,
            OUTCOME_FALLBACK,
            OUTCOME_OK,
            recordMemoryOperation,
            OPERATION_WRITE,
        )

        audits = []

        def fakeLog(*args, **kwargs):
            audits.append({"args": args, "kwargs": kwargs})
            return True

        monkeypatch.setattr("neurova.security.audit_logger.log_audit", fakeLog)
        secret = "sk-live-audit-1234567890"
        assert recordMemoryOperation(
            OPERATION_WRITE, OUTCOME_FAILED, reason=f"failed token={secret}",
            durationMs=9.0, scope=SCOPE_A,
        ) is True
        assert recordMemoryOperation(
            OPERATION_RECALL, OUTCOME_FALLBACK, reason="reranker_failed",
            durationMs=4.0, scope=SCOPE_A,
        ) is True
        assert recordMemoryOperation(
            OPERATION_WRITE, OUTCOME_OK, reason="stored",
            durationMs=1.0, scope=SCOPE_A,
        ) is True
        assert len(audits) == 2, f"仅 failed/fallback 审计，实得 {len(audits)}"
        actions = [entry["kwargs"].get("action") for entry in audits]
        assert "memory_operation.failed" in actions and "memory_operation.fallback" in actions
        dumped = json.dumps(audits, ensure_ascii=False, default=str)
        assert secret not in dumped, "审计载荷泄漏原文"
        details = audits[0]["kwargs"].get("details") or {}
        assert details.get("operation") == OPERATION_WRITE
        assert details.get("outcome") == OUTCOME_FAILED
        assert details.get("scope") == list(SCOPE_A)


class TestDryRunPreview:
    def testDryRunMatchesDecideAndRealWrite(self, tmp_path, monkeypatch):
        from neurova.cognitive_layers.memory_layer.manager import MemoryManager
        from neurova.cognitive_layers.memory_layer.memory_operation_log import (
            getMemoryOperationLogStore,
        )
        from neurova.cognitive_layers.memory_layer.operation_dry_run import (
            dryRunEnabled,
            previewWriteAdmission,
        )
        from neurova.memory.pending_memory import PendingMemoryStore
        from neurova.memory_admission import decideMemoryWrite

        assert dryRunEnabled() is True
        pendingStore = PendingMemoryStore(str(tmp_path / "pending.db"))
        monkeypatch.setattr("neurova.memory.pending_memory.get_pending_memory_store", lambda: pendingStore)
        manager = MemoryManager(
            db_path=str(tmp_path / "mem.db"), agent_id="agent-a",
            neuser_id="tenant-a", user_id="alice", enable_buffer=False,
        )
        try:
            cases = (
                ("用户偏好：周会安排在上午", "allow"),
                ("联系人邮箱 alice@example.com", "redact"),
                ("部署凭据 AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "redact"),
                ("用户手机号 13800138000", "pending"),
                ("-----BEGIN RSA PRIVATE KEY-----\nMIIEow\n-----END RSA PRIVATE KEY-----", "block"),
            )
            opsStore = getMemoryOperationLogStore()
            beforeOps = len(opsStore.listEntries(limit=100))
            beforeAudit = []
            captured = []
            monkeypatch.setattr(
                "neurova.security.audit_logger.log_audit",
                lambda *a, **k: captured.append((a, k)) or True,
            )
            monkeypatch.setattr("neurova.memory_admission.log_audit", lambda *a, **k: captured.append((a, k)) or True)
            for text, expectedAction in cases:
                preview = previewWriteAdmission(text, scope=SCOPE_A)
                decision = decideMemoryWrite(text, scope=SCOPE_A)
                assert preview["dry_run"] is True
                assert preview["action"] == expectedAction == decision.action, (
                    f"dry-run 与单源决策不一致: {text!r} → {preview} vs {decision.action}"
                )
                assert text not in json.dumps(preview, ensure_ascii=False)
                assert "13800138000" not in json.dumps(preview, ensure_ascii=False)
            # dry-run 零状态变更：无操作记录、无 pending 入队、无记忆写入、无审计
            assert len(opsStore.listEntries(limit=100)) == beforeOps
            assert pendingStore.list_pending() == []
            assert manager.get_stats()["total_memories"] == 0
            assert captured == beforeAudit

            # 真写与 dry-run 动作一致
            memoryId = manager.remember("联系人邮箱 alice@example.com")
            stored = manager.get_memory(memoryId)["content"]
            assert "alice@example.com" not in stored
            with pytest.raises(Exception, match="记忆准入待审"):
                manager.remember("用户手机号 13800138000")
            with pytest.raises(Exception, match="记忆准入拒收"):
                manager.remember("-----BEGIN RSA PRIVATE KEY-----\nMIIEow\n-----END RSA PRIVATE KEY-----")
            assert manager.get_stats()["total_memories"] == 1
            assert len(pendingStore.list_pending()) == 1
        finally:
            manager.close()
            pendingStore.close()

    def testRefreshDryRunZeroStateThenRealRefreshRecords(self, tmp_path):
        from neurova.cognitive_layers.memory_layer.manager import MemoryManager
        from neurova.cognitive_layers.memory_layer.memory_operation_log import (
            getMemoryOperationLogStore,
            OPERATION_REFRESH,
            OUTCOME_OK,
        )
        from neurova.cognitive_layers.memory_layer.operation_dry_run import (
            previewStandingRefresh,
        )
        from neurova.cognitive_layers.memory_layer.standing_answers import refreshStandingAnswers

        manager = MemoryManager(
            db_path=str(tmp_path / "mem.db"), agent_id="agent-a",
            neuser_id="tenant-a", user_id="alice", enable_buffer=False,
        )
        try:
            manager.remember("用户偏好：会议安排在上午，尽量不排到下午", metadata={"chat_scope": "direct"})
            opsStore = getMemoryOperationLogStore()
            opsBefore = len(opsStore.listEntries(limit=200))
            conn = manager._persist_conn
            beforeRows = conn.execute("SELECT COUNT(*) FROM standing_answers").fetchone()[0]

            preview = previewStandingRefresh(manager, chat_scope="direct")
            assert preview["operation"] == "refresh" and preview["dry_run"] is True
            assert preview["scope"] == list(SCOPE_A)
            assert preview["would_write"], f"应预测有刷新写入: {preview}"
            afterRows = conn.execute("SELECT COUNT(*) FROM standing_answers").fetchone()[0]
            assert afterRows == beforeRows == 0, "refresh dry-run 写入了 standing_answers"
            assert len(opsStore.listEntries(limit=200)) == opsBefore, "dry-run 写了操作记录"

            written = refreshStandingAnswers(manager, chat_scope="direct")
            assert written, "真实刷新应写入常驻答案"
            rows = conn.execute("SELECT COUNT(*) FROM standing_answers").fetchone()[0]
            assert rows >= 1
            refreshOps = opsStore.listEntries(operation=OPERATION_REFRESH, outcome=OUTCOME_OK)
            assert len(refreshOps) == 1
            assert refreshOps[0]["scope"] == list(SCOPE_A)
            assert refreshOps[0]["reason"] == "refreshed"
        finally:
            manager.close()


class TestOperationWiringAndHttp:
    def testWriteAndRecallRecordOperations(self, tmp_path):
        from neurova.cognitive_layers.memory_layer.manager import MemoryManager
        from neurova.cognitive_layers.memory_layer.memory_operation_log import (
            getMemoryOperationLogStore,
            OPERATION_RECALL,
            OPERATION_WRITE,
            OUTCOME_OK,
        )

        manager = MemoryManager(
            db_path=str(tmp_path / "mem.db"), agent_id="agent-a",
            neuser_id="tenant-a", user_id="alice", enable_buffer=False,
        )
        try:
            mid = manager.remember("用户偏好：报表在周五上午发送", metadata={"chat_scope": "direct"})
            assert mid
            results = manager.recall(query="报表", limit=5)
            assert results
            store = getMemoryOperationLogStore()
            entries = store.listEntries(scope=SCOPE_A, limit=50)
            ops = {(e["operation"], e["outcome"]) for e in entries}
            assert (OPERATION_WRITE, OUTCOME_OK) in ops
            assert (OPERATION_RECALL, OUTCOME_OK) in ops
            assert all(e["duration_ms"] >= 0.0 for e in entries)
        finally:
            manager.close()

    def testRecallFlatRecordsRecallOperationWithoutStartTimeWarning(self, tmp_path, caplog):
        """HS-17 回归：NeurovaRecallEngine.recall_flat 也必须写 recall/ok 操作记录（无 start_time 未定义告警）。"""
        import logging

        from neurova.cognitive_layers.memory_layer.manager import MemoryManager
        from neurova.cognitive_layers.memory_layer.memory_operation_log import (
            getMemoryOperationLogStore,
            OPERATION_RECALL,
            OUTCOME_OK,
        )
        from neurova.cognitive_layers.memory_layer.neurova_recall import NeurovaRecallEngine

        manager = MemoryManager(
            db_path=str(tmp_path / "mem-flat.db"), agent_id="agent-a",
            neuser_id="tenant-a", user_id="alice", enable_buffer=False,
        )
        try:
            manager.remember("用户偏好：报表在周五上午发送", metadata={"chat_scope": "direct"})
            engine = NeurovaRecallEngine(memory_manager=manager, use_plugins=False)
            store = getMemoryOperationLogStore()
            before = len(store.listEntries(scope=SCOPE_A, operation=OPERATION_RECALL, limit=50))
            with caplog.at_level(
                logging.WARNING,
                logger="neurova.cognitive_layers.memory_layer.neurova_recall",
            ):
                results = engine.recall_flat("用户偏好报表", limit=5)
            entries = store.listEntries(
                scope=SCOPE_A, operation=OPERATION_RECALL, outcome=OUTCOME_OK, limit=50,
            )
            assert results
            assert len(entries) == before + 1
            assert entries[0]["reason"].startswith("results=")
            assert "start_time" not in caplog.text
        finally:
            manager.close()

    def testHttpDryRunAndOperationsScopeGate(self, tmp_path, monkeypatch):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from neurova.api.endpoints.memory import operations as opsApi
        from neurova.cognitive_layers.memory_layer.manager import MemoryManager
        from neurova.cognitive_layers.memory_layer.memory_operation_log import (
            getMemoryOperationLogStore,
            OPERATION_WRITE,
            OUTCOME_OK,
        )
        from tests.auth_headers import bearerHeaders

        app = FastAPI()
        app.include_router(opsApi.router, prefix="/api/v1/memory")
        aliceHeaders = bearerHeaders("alice", neuser_id="tenant-a", user_id="alice", role="admin")
        bobHeaders = bearerHeaders("bob", neuser_id="tenant-b", user_id="bob", role="admin")
        with TestClient(app, raise_server_exceptions=False) as client:
            dry = client.post(
                "/api/v1/memory/admission/dry-run?agent_id=agent-a&chat_scope=direct",
                json={"content": "用户手机号 13800138000"},
                headers=aliceHeaders,
            )
            assert dry.status_code == 200, dry.text
            data = dry.json().get("data") or {}
            assert data["dry_run"] is True and data["action"] == "pending"
            assert "13800138000" not in json.dumps(data, ensure_ascii=False)
            assert getMemoryOperationLogStore().listEntries(limit=50) == [], "dry-run 不得落操作记录"

            # 刷新的 dry-run 走 manager 只读预览
            manager = MemoryManager(
                db_path=str(tmp_path / "api_mem.db"), agent_id="agent-a",
                neuser_id="tenant-a", user_id="alice", enable_buffer=False,
            )
            try:
                manager.remember("用户偏好：审批流先直属上级再财务", metadata={"chat_scope": "direct"})
                monkeypatch.setattr(opsApi, "get_memory_manager", lambda *a, **k: manager)
                refreshDry = client.post(
                    "/api/v1/memory/refresh/dry-run?agent_id=agent-a&chat_scope=direct",
                    headers=aliceHeaders,
                )
                assert refreshDry.status_code == 200, refreshDry.text
                refreshData = refreshDry.json().get("data") or {}
                assert refreshData["dry_run"] is True and refreshData["operation"] == "refresh"
                assert refreshData["would_write"]
                conn = manager._persist_conn
                assert conn.execute("SELECT COUNT(*) FROM standing_answers").fetchone()[0] == 0
            finally:
                manager.close()

            store = getMemoryOperationLogStore()
            store.record(
                OPERATION_WRITE, OUTCOME_OK, reason="stored", durationMs=3.0,
                scope=("agent-b", "tenant-a", "alice", "direct"), now=200.0,
            )
            listed = client.get(
                "/api/v1/memory/operations?agent_id=agent-b&chat_scope=direct",
                headers=aliceHeaders,
            )
            assert listed.status_code == 200, listed.text
            bodyData = listed.json().get("data") or {}
            assert bodyData["count"] == 1 and bodyData["entries"][0]["operation"] == OPERATION_WRITE
            assert bodyData["summary"]["total"] == 1

            bobListed = client.get(
                "/api/v1/memory/operations?agent_id=agent-b&chat_scope=direct",
                headers=bobHeaders,
            )
            assert bobListed.status_code == 200, bobListed.text
            assert (bobListed.json().get("data") or {}).get("count") == 0, "跨作用域可见操作记录"

            assert client.get(
                "/api/v1/memory/operations?chat_scope=bad_scope", headers=aliceHeaders
            ).status_code == 422
            assert client.get(
                "/api/v1/memory/operations?operation=bad_op", headers=aliceHeaders
            ).status_code == 422
            assert client.get(
                "/api/v1/memory/operations?outcome=bad_outcome", headers=aliceHeaders
            ).status_code == 422
            assert client.post(
                "/api/v1/memory/admission/dry-run?chat_scope=bad_scope",
                json={"content": "hello"}, headers=aliceHeaders,
            ).status_code == 422

            monkeypatch.setenv("NEUROVA_MEMORY_DRYRUN", "off")
            assert client.post(
                "/api/v1/memory/admission/dry-run",
                json={"content": "hello"}, headers=aliceHeaders,
            ).status_code == 503