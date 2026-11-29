# -*- coding: utf-8 -*-
"""B1-a（reference_ag 加固批）：WS/summary 出口敏感值打码。

验收（计划 §3 B1-a）：`computer_action` 事件把工具 params 全量透传给前端面板，
summary 含命令前 60 字——SSH 命令行内联凭据（sshpass -p / --password=）与
params 敏感键值（password/token/key_text/passphrase）会进面板与日志。打码只在
**WS/日志出口**做（不碰执行路径：模型原文参数照常执行）；非敏感键原样保留；
不修改调用方原 dict（出口拷贝）。
"""

import pytest


class TestMaskSensitiveParams:
    def test_masks_sensitive_keys(self):
        from neurova.security.emit_masking import maskSensitiveParams

        out = maskSensitiveParams({
            "host": "h", "password": "s3cret", "token": "tkn",
            "key_text": "-----BEGIN", "command": "ls -la",
        })
        assert out["host"] == "h" and out["command"] == "ls -la"
        assert out["password"] == "***" and out["token"] == "***"
        assert out["key_text"] == "***"

    def test_case_insensitive_keys(self):
        from neurova.security.emit_masking import maskSensitiveParams

        out = maskSensitiveParams({"Password": "x", "API_KEY": "k"})
        assert out["Password"] == "***" and out["API_KEY"] == "***"

    def test_nested_structures_masked(self):
        from neurova.security.emit_masking import maskSensitiveParams

        out = maskSensitiveParams({
            "region": {"x": 1, "password": "deep"},
            "items": [{"token": "t"}, "plain"],
        })
        assert out["region"]["password"] == "***"
        assert out["items"][0]["token"] == "***"
        assert out["items"][1] == "plain"

    def test_original_dict_untouched(self):
        from neurova.security.emit_masking import maskSensitiveParams

        src = {"password": "orig"}
        maskSensitiveParams(src)
        assert src["password"] == "orig"

    def test_non_dict_passthrough(self):
        from neurova.security.emit_masking import maskSensitiveParams

        assert maskSensitiveParams(None) == {}
        assert maskSensitiveParams("x") == {}


class TestMaskSensitiveText:
    def test_sshpass_inline(self):
        from neurova.security.emit_masking import maskSensitiveText

        out = maskSensitiveText("sshpass -p s3cret ssh root@h ls")
        assert "s3cret" not in out and "sshpass -p ***" in out

    def test_long_option_forms(self):
        from neurova.security.emit_masking import maskSensitiveText

        assert "--password=s3cret" not in maskSensitiveText("tool --password=s3cret")
        assert "--password s3cret" not in maskSensitiveText("tool --password s3cret")
        assert maskSensitiveText("tool --password=s3cret").endswith("***")

    def test_plain_command_unchanged(self):
        from neurova.security.emit_masking import maskSensitiveText

        cmd = "ls -la /tmp && systemctl status relay"
        assert maskSensitiveText(cmd) == cmd


class TestEmitIntegration:
    """出口集成：_emit_computer_event 的 params/summary 打码（真 Agent 装置）。"""

    @pytest.fixture(scope="class")
    def executor(self):
        import os
        from unittest.mock import patch

        from tests.manual._liveVerifyIsolation import isolatedDataRoot

        root = isolatedDataRoot(prefix="nvmask-")
        from neurova.agent_core import Agent, AgentConfig

        with patch.object(Agent, "_load_identity"), \
             patch.object(Agent, "_init_memory_modules"), \
             patch.object(Agent, "_init_cognitive_graph"):
            config = AgentConfig(
                agent_id="mask_t", name="MaskT",
                workspace_path=os.path.join(root, "ws_mask"),
                enable_memory=False, enable_tts=False, enable_asr=False,
                enable_evolution=False, enable_experience_summary=False,
                enable_cognitive_capabilities=False,
            )
            agent = Agent(config=config)
        # session_id 不在此设置：fixture 级 ContextVar 会被 Agent 构造链内的
        # asyncio.run context 快照恢复丢掉（实测 None）——测试方法内、
        # asyncio.run 之前的调用线程设置才生效
        return agent.tool_executor

    def test_emit_payload_masked(self, executor, monkeypatch):
        import asyncio

        from neurova.core.turn_context import set_turn_identity
        from neurova.sync import session_sync_manager as ssm

        captured = {}

        class _FakeManager:
            """替身工厂：patch get_session_sync_manager 函数（实例替换受单例
            时序影响，直调实证已证打码生效，此处钉出口契约）。"""

            def register_or_create_session(self, **kwargs):
                return None

            async def broadcast_event(self, session_id, event):
                captured["payload"] = event.payload

        monkeypatch.setattr(ssm, "get_session_sync_manager", lambda: _FakeManager())
        params = {
            "host": "h", "command": "sshpass -p s3cret ls",
            "password": "pw1",
        }
        set_turn_identity("", session_id="mask-session")
        asyncio.run(executor._emit_computer_event(
            "computer_ssh_exec", params, {"success": False, "error": "x"}))
        payload = captured.get("payload") or {}
        assert payload.get("params", {}).get("password") == "***", payload
        assert payload.get("params", {}).get("command") == "sshpass -p *** ls"
        assert "s3cret" not in payload.get("summary", ""), payload.get("summary")
        assert payload.get("summary").startswith("SSH")
