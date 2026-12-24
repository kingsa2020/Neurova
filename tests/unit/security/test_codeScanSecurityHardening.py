# -*- coding: utf-8 -*-
"""CodeQL 告警修复的回归判据（2026-12-25）。

覆盖：fast_commands 类型命令正则线性化、工具状态块/注入/社区刷新错误不
回显异常原文、逐结果反馈异常只回稳定码不回异常文本。
"""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from neurova.computer_use import fast_commands as fc
from neurova.computer_use import mode_resolver
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.pipeline import OntologyPipeline
from neurova.knowledge.result_feedback import applyResultFeedback


class TestFastCommandLinearParsing:
    def testLongWhitespaceRunIsLinearAndMatches(self):
        text = "type" + "\t" * 20000 + "x"
        started = time.monotonic()
        out = fc.parseFastCommand(text)
        elapsed = time.monotonic() - started
        assert out == {
            "anchor": {"action": "type", "text": "x"},
            "followups": [],
        }
        assert elapsed < 2.0, f"类型命令解析出现多项式回溯：{elapsed:.2f}s"


class TestExceptionTextDoesNotLeak:
    def testCommunityRefreshFailureReturnsTypeOnly(self, tmp_path, monkeypatch):
        from neurova.knowledge.community_graph import CommunityGraphBuilder

        def _boom(self, *args, **kwargs):
            raise RuntimeError("内部路径 /srv/secret/community.db 炸了")

        monkeypatch.setattr(CommunityGraphBuilder, "rebuildIfDrifted", _boom)
        store = KnowledgeFactStore(str(tmp_path / "community.db"))
        try:
            pipeline = OntologyPipeline(store)
            report = pipeline._refreshCommunities("default", "default")
            assert report["refreshed"] is False
            assert report["error"] == "RuntimeError"
            assert "secret" not in json.dumps(report, ensure_ascii=False)
        finally:
            store.close()

    def testComputerStatusModeFailureReturnsStableReason(self, monkeypatch):
        from neurova.tool_layers.tool_executor_impl import ToolExecutor

        inst = ToolExecutor.__new__(ToolExecutor)
        monkeypatch.setattr(
            ToolExecutor, "_agent_identity", lambda self: ("alice", "agent1")
        )
        monkeypatch.setattr(
            "neurova.auth.user_group_model.currentUserTenantId", lambda: "t1"
        )
        monkeypatch.setattr(
            mode_resolver, "statusBlock",
            lambda **kwargs: (_ for _ in ()).throw(RuntimeError("secret token path")),
        )
        out = asyncio.run(inst._execute_computer_status({}))
        block = out["computer_use_mode"]
        assert block["mode"] == "unknown"
        assert block["reason"] == "mode_resolver_error"
        assert block["error_type"] == "RuntimeError"
        assert "secret" not in json.dumps(out, ensure_ascii=False)

    def testResultFeedbackWriteFailureReturnsStableCode(self, tmp_path):
        store = KnowledgeFactStore(str(tmp_path / "facts.db"))
        try:
            subject = store.upsertSubject("default", "客户")
            fact_id = store.upsertFact("default", subject, "status", "paid", "已支付")
            store.recordAdoption = lambda *args, **kwargs: (_ for _ in ()).throw(
                ValueError("/srv/secret/facts.db 写入失败")
            )
            data = applyResultFeedback(
                {"user_id": "u1", "role": "admin", "tenant_id": "default"},
                results=[{"layer": "fact", "id": fact_id, "outcome": "success"}],
                store=store, repo=SimpleNamespace(),
            )
            row = data["results"][0]
            assert row["recorded"] is False
            assert row["error"] == "write_failed:ValueError"
            assert "secret" not in json.dumps(data, ensure_ascii=False)
        finally:
            store.close()
