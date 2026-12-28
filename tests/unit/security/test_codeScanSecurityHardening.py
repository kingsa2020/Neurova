# -*- coding: utf-8 -*-
"""CodeQL 告警修复的回归判据（2026-12-25 / 2026-12-28）。

覆盖：fast_commands 类型命令正则线性化、工具状态块/注入/社区刷新错误不
回显异常原文、逐结果反馈异常只回稳定码不回异常文本；企微密文提取线性化、
会话注入根 agent_id 白名单、RDP 凭据端点不落日志、guest /action 与 shell
异常原文不回显。
"""
from __future__ import annotations

import asyncio
import json
import logging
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


class TestWecomEncryptLinearExtraction:
    """CodeQL #793 py/polynomial-redos：`<Encrypt>` 密文提取必须线性。"""

    def testRepeatedOpenerDoesNotBacktrack(self):
        from neurova.api.endpoints.channels import _wecomEncryptOf

        text = "<Encrypt>" + "<Encrypt>a" * 8000
        started = time.monotonic()
        out = _wecomEncryptOf(text)
        elapsed = time.monotonic() - started
        assert out == ""
        assert elapsed < 0.5, f"密文提取出现多项式回溯：{elapsed:.2f}s"

    def testExtractsPayloadAcrossLines(self):
        from neurova.api.endpoints.channels import _wecomEncryptOf

        assert _wecomEncryptOf("<xml><Encrypt>ab\ncd==</Encrypt></xml>") == "ab\ncd=="
        assert _wecomEncryptOf("<Encrypt>abc") == ""
        assert _wecomEncryptOf("no-tag") == ""
        assert _wecomEncryptOf("</Encrypt><Encrypt>xyz</Encrypt>") == "xyz"


class TestSessionAgentIdTraversalRejected:
    """CodeQL #792 py/path-injection：注入根也要过 agent_id 白名单。"""

    def testInjectedSessionsDirRejectsTraversalAndReservedIds(self, tmp_path):
        from neurova.session_manager import SessionManager

        root = tmp_path / "injected"
        manager = SessionManager(sessions_dir=str(root), singleton=False)
        for bad in ("../escape", "..\\escape", "a/b", "knowledge"):
            with pytest.raises(ValueError):
                manager.save_message(bad, "s1", "user", "hi", user_id="u1")
            with pytest.raises(ValueError):
                manager.get_history(bad, "s1")
        assert not (tmp_path / "escape").exists()
        assert not (root / "knowledge").exists()
        assert manager.save_message("ghost", "s1", "user", "hi", user_id="u1") is True


class TestRdpEndpointLogRedaction:
    """CodeQL #791 py/clear-text-logging-sensitive-data：凭据端点不进日志。"""

    def testCredentialHostAndTokenNotLogged(self, caplog):
        from neurova.computer_use.rdp_provider import GuestAgentDirectProvider

        prov = GuestAgentDirectProvider(
            endpoint_resolver=lambda u: {
                "host": "10.0.0.5", "port": 8765, "token": "s3cr3t-token",
            }
        )
        with caplog.at_level(logging.DEBUG):
            session = prov.create("alice")
            prov.destroy(session)
        joined = "\n".join(record.getMessage() for record in caplog.records)
        assert "10.0.0.5" not in joined
        assert "s3cr3t-token" not in joined
        assert session.base_url == "http://10.0.0.5:8765"


class TestGuestActionExceptionNotLeaked:
    """CodeQL #789/#790 py/stack-trace-exposure：guest /action 不回异常原文。"""

    def testActionOuterExceptionReturnsStableCode(self, caplog):
        from fastapi.testclient import TestClient
        from neurova.guest_agent.server import create_app

        class BoomManager:
            def click_screenshot_point(self, x, y, button="left"):
                raise RuntimeError("secret /srv/path 崩了")

            def screenshot(self, region=None):
                return b""

        client = TestClient(create_app(manager=BoomManager(), allowUnauthenticated=True))
        with caplog.at_level(logging.WARNING):
            out = client.post(
                "/action", json={"kind": "click", "params": {"x": 1, "y": 2}}
            ).json()
        assert out["success"] is False
        assert out["code"] == "backend_error"
        assert "RuntimeError" in out["error"]
        body = json.dumps(out, ensure_ascii=False)
        assert "secret" not in body and "/srv/path" not in body
        assert any("secret" in record.getMessage() for record in caplog.records)

    def testShellExceptionTextNotInResponse(self, monkeypatch):
        from fastapi.testclient import TestClient
        from neurova.computer_use import ComputerUseManager
        import neurova.execution_layers as execution_layers
        from neurova.guest_agent.server import create_app

        class BoomExecutor:
            def __init__(self, *args, **kwargs):
                pass

            async def start(self):
                raise RuntimeError("secret /srv/path 启动失败")

        monkeypatch.setattr(execution_layers, "LocalExecutor", BoomExecutor)
        manager = object.__new__(ComputerUseManager)
        client = TestClient(create_app(manager=manager, allowUnauthenticated=True))
        out = client.post(
            "/action", json={"kind": "shell", "params": {"command": "echo hi"}}
        ).json()
        assert out["success"] is False
        assert out["returncode"] == -1
        assert "RuntimeError" in out["error"]
        body = json.dumps(out, ensure_ascii=False)
        assert "secret" not in body and "/srv/path" not in body

    def testLocalExecutorProvidesTypeOnlyError(self, monkeypatch):
        from neurova.execution_layers import LocalExecutor
        import neurova.execution_layers as execution_layers

        async def _boom(*args, **kwargs):
            raise RuntimeError("secret /srv/path 执行失败")

        monkeypatch.setattr(execution_layers, "_spawnProcess", _boom)
        result = asyncio.run(LocalExecutor(runtime_id="t").exec("noop"))
        assert result.success is False
        assert result.error == "RuntimeError"
        assert "secret" not in (result.error or "")

    def testShellExecutionExceptionReturnsStructuredFailure(self, monkeypatch):
        from neurova.computer_use import ComputerUseManager
        import neurova.execution_layers as execution_layers

        async def _boom(*args, **kwargs):
            raise RuntimeError("secret /srv/path 执行失败")

        monkeypatch.setattr(execution_layers, "_spawnProcess", _boom)
        manager = object.__new__(ComputerUseManager)
        out = asyncio.run(manager.shell("echo hi"))
        assert out["returncode"] == -1
        assert out["error"] == "RuntimeError"
        assert "secret" not in json.dumps(out, ensure_ascii=False)
