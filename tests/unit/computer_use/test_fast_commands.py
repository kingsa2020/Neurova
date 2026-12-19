# -*- coding: utf-8 -*-
"""B1 · 本地零模型电脑命令：白名单文法 / 输入边界自动拦截 / 共享 FastPlan 链。

契约：
- `parseFastCommand` 只产出 A2 单锚点形态 `{"anchor": ..., "followups": []}`，
  覆盖 scroll/tab/zoom/方向翻页键/press/type/wait（中英）；click/open/坐标/越界/
  歧义/注入一律 None；所有非 None 输出经 `validateFastPlan` 通过；
- 用户输入边界（ChatPreflightMixin `_check_local_computer_command`）命中即零模型
  执行并 `command_dispatched` 短路 LLM；未命中不改原路径；
- `computer_fast` 模型工具 schema 不含 `command` 字段（攻击面隔离）；
- `NEUROVA_CU_LOCAL_COMMANDS=off` / `NEUROVA_CU_MODE=off` 回退不拦截。
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from neurova.agent.chat_context import ChatContext
from neurova.agent.chat_preflight import ChatPreflightMixin
from neurova.computer_use import fast_batch as fb
from neurova.computer_use import fast_commands as fc
from neurova.computer_use import mode_resolver as mr
from neurova.computer_use import normalizeKeyChord
from neurova.computer_use.fast_tool_manifest import fastToolSchema


class _FakeExec:
    def __init__(self, result=None, exc=None):
        self.calls = []
        self.result = result if result is not None else {
            "success": True,
            "mode": "fast",
            "mode_reason": "local_command",
            "anchor": {
                "action": "scroll",
                "action_result": {
                    "route": "global_input", "effect": "unverifiable",
                    "delivery": "foreground", "action_sent": True, "retry": "reobserve",
                },
            },
            "followups": [],
            "batch_effect": "unverifiable",
            "completion": "unverifiable",
            "next_hint": "结果未核实已记入 unverified_actions",
        }
        self.exc = exc

    async def execute(self, toolName, params):
        self.calls.append((toolName, params, mr.inLocalCommandScope()))
        if self.exc is not None:
            raise self.exc
        return dict(self.result)


class _Pipe(ChatPreflightMixin):
    def __init__(self, executor):
        self._agent = SimpleNamespace(tool_executor=executor)
        self.config = SimpleNamespace(agent_id="a1")


class TestParseWhitelist:
    @pytest.mark.parametrize("text,anchor", [
        ("scroll down", {"action": "scroll", "scroll_y": -3}),
        ("scroll up", {"action": "scroll", "scroll_y": 3}),
        ("scroll down 5", {"action": "scroll", "scroll_y": -5}),
        ("scroll up a bit", {"action": "scroll", "scroll_y": 1}),
        ("scroll down a little", {"action": "scroll", "scroll_y": -1}),
        ("向下滚动", {"action": "scroll", "scroll_y": -3}),
        ("向上滚动 2", {"action": "scroll", "scroll_y": 2}),
        ("向下滚动一点", {"action": "scroll", "scroll_y": -1}),
        ("next tab", {"action": "key", "key": "ctrl+tab"}),
        ("previous tab", {"action": "key", "key": "ctrl+shift+tab"}),
        ("下一个标签页", {"action": "key", "key": "ctrl+tab"}),
        ("上一个标签", {"action": "key", "key": "ctrl+shift+tab"}),
        ("zoom in", {"action": "key", "key": "ctrl+="}),
        ("zoom out", {"action": "key", "key": "ctrl+-"}),
        ("zoom reset", {"action": "key", "key": "ctrl+0"}),
        ("放大", {"action": "key", "key": "ctrl+="}),
        ("缩小", {"action": "key", "key": "ctrl+-"}),
        ("重置缩放", {"action": "key", "key": "ctrl+0"}),
        ("up", {"action": "key", "key": "up"}),
        ("page down", {"action": "key", "key": "pagedown"}),
        ("向下翻页", {"action": "key", "key": "pagedown"}),
        ("press ctrl+s", {"action": "key", "key": "ctrl+s"}),
        ("press CMD+SHIFT+S", {"action": "key", "key": "win+shift+s"}),
        ("按 alt+f4", {"action": "key", "key": "alt+f4"}),
        ("type hello world", {"action": "type", "text": "hello world"}),
        ("Type Hello", {"action": "type", "text": "Hello"}),
        ("输入 你好世界", {"action": "type", "text": "你好世界"}),
        ("wait", {"action": "wait", "condition": "stable"}),
        ("等待", {"action": "wait", "condition": "stable"}),
    ])
    def test_positiveCommands(self, text, anchor):
        out = fc.parseFastCommand(text)
        assert out == {"anchor": anchor, "followups": []}

    @pytest.mark.parametrize("text", [
        None,
        "",
        "   ",
        "scroll",
        "scroll sideways",
        "scroll down 0",
        "scroll down -1",
        "scroll down 999",
        "scroll down 2.5",
        "scroll down a lot",
        "open notepad",
        "click 10 20",
        "type",
        "type   ",
        "press",
        "press ctrl+no_such_key",
        "press ctrl+s; rm -rf /",
        "press $(whoami)",
        "scroll down; shutdown",
        "scroll down?",
        "zoom",
        "next",
        "wait 5",
        "输入 ",
        "type " + "x" * 5001,
    ])
    def test_negativeOrAmbiguousReturnsNone(self, text):
        assert fc.parseFastCommand(text) is None

    def test_typeLiteralKeepsPayloadAndNeverEmbedsShell(self):
        out = fc.parseFastCommand("type rm -rf / && echo hi")
        assert out == {
            "anchor": {"action": "type", "text": "rm -rf / && echo hi"},
            "followups": [],
        }

    def test_allOutputsPassValidateFastPlanWithoutFrame(self):
        samples = [
            "scroll down", "scroll up 7", "向下滚动", "next tab", "zoom out",
            "press ctrl+s", "up", "type hello", "输入 你好", "wait",
        ]
        for text in samples:
            parsed = fc.parseFastCommand(text)
            assert parsed is not None, text
            plan = fb.validateFastPlan(parsed, sessionKey="s1", maxFollowups=0)
            assert plan.followups == ()
            assert plan.anchor.tool in {
                "computer_scroll", "computer_key", "computer_type", "computer_wait",
            }

    def test_modelSchemaHasNoCommandField(self):
        schema = fastToolSchema()
        dumped = json.dumps(schema, ensure_ascii=False)

        def walk(node):
            if isinstance(node, dict):
                for key, value in node.items():
                    assert key != "command", f"schema 不得暴露 command 字段: {node}"
                    walk(value)
            elif isinstance(node, list):
                for item in node:
                    walk(item)

        walk(schema)
        assert "command" not in dumped

    def test_normalizeKeyChordSingleSource(self):
        assert normalizeKeyChord("cmd+shift+s") == ["win", "shift", "s"]
        assert normalizeKeyChord("esc") == ["escape"]
        assert normalizeKeyChord("ctrl+") is None
        assert normalizeKeyChord("ctrl+no_such_key") is None
        assert normalizeKeyChord("") is None


class TestExecuteLocalCommand:
    @pytest.mark.asyncio
    async def test_hitRunsInLocalScopeAndTagsSource(self, monkeypatch):
        monkeypatch.delenv("NEUROVA_CU_LOCAL_COMMANDS", raising=False)
        monkeypatch.delenv("NEUROVA_CU_MODE", raising=False)
        ex = _FakeExec()
        out = await fc.executeLocalCommand(ex, "scroll down", source="chat")
        assert out["success"] is True
        assert out["local_command_source"] == "chat"
        assert ex.calls == [(
            "computer_fast", {"anchor": {"action": "scroll", "scroll_y": -3}, "followups": []}, True
        )]
        assert mr.inLocalCommandScope() is False, "作用域必须复位"

    @pytest.mark.asyncio
    async def test_missReturnsNoneAndNeverCallsExecutor(self, monkeypatch):
        monkeypatch.delenv("NEUROVA_CU_LOCAL_COMMANDS", raising=False)
        ex = _FakeExec()
        out = await fc.executeLocalCommand(ex, "帮我整理一下桌面", source="chat")
        assert out is None
        assert ex.calls == []

    @pytest.mark.asyncio
    async def test_envOffDisablesAndModeOffDisables(self, monkeypatch):
        ex = _FakeExec()
        monkeypatch.setenv("NEUROVA_CU_LOCAL_COMMANDS", "off")
        assert await fc.executeLocalCommand(ex, "scroll down") is None
        monkeypatch.delenv("NEUROVA_CU_LOCAL_COMMANDS", raising=False)
        monkeypatch.setenv("NEUROVA_CU_MODE", "off")
        assert await fc.executeLocalCommand(ex, "scroll down") is None
        assert ex.calls == []

    @pytest.mark.asyncio
    async def test_executorExceptionBecomesHonestRefusal(self, monkeypatch):
        monkeypatch.delenv("NEUROVA_CU_LOCAL_COMMANDS", raising=False)
        ex = _FakeExec(exc=RuntimeError("boom"))
        out = await fc.executeLocalCommand(ex, "scroll down")
        assert out["success"] is False
        assert out["code"] == "backend_error"
        assert out["action_result"]["effect"] == "refused"
        assert out["action_result"]["refusal_code"] == "backend_error"

    @pytest.mark.asyncio
    async def test_validateFailureReturnsStructuredRefusal(self, monkeypatch):
        monkeypatch.delenv("NEUROVA_CU_LOCAL_COMMANDS", raising=False)
        ex = _FakeExec()
        monkeypatch.setattr(
            "neurova.computer_use.fast_batch.validateFastPlan",
            lambda *a, **k: (_ for _ in ()).throw(
                fb.FastPlanError("bad", refusal_code="missing_params")
            ),
        )
        out = await fc.executeLocalCommand(ex, "scroll down")
        assert out["success"] is False and out["code"] == "missing_params"
        assert out["action_result"]["effect"] == "refused"
        assert ex.calls == []

    def test_formatReplyDeterministic(self):
        result = {
            "success": False,
            "completion": "suspected_noop",
            "stop_reason": "suspected_noop",
            "next_hint": "未见变化，勿重放",
            "anchor": {"action_result": {
                "route": "global_input", "effect": "suspected_noop",
                "delivery": "foreground", "retry": "reobserve",
                "action_sent": True,
            }},
        }
        text = fc.formatLocalCommandReply(result, "scroll down")
        assert "本地命令" in text and "零模型" in text
        assert "suspected_noop" in text and "未见变化，勿重放" in text


class TestChatBoundaryHook:
    @pytest.mark.asyncio
    async def test_hitDispatchesZeroModelAndEmitsReply(self, monkeypatch):
        monkeypatch.delenv("NEUROVA_CU_LOCAL_COMMANDS", raising=False)
        monkeypatch.delenv("NEUROVA_CU_MODE", raising=False)
        ex = _FakeExec()
        pipe = _Pipe(ex)
        emitted = []
        ctx = ChatContext(user_input="scroll down", metadata={
            "source_channel": "console",
            "event_emitter": lambda kind, data: emitted.append((kind, data)),
        })
        ctx.session_id = "s1"
        await pipe._check_local_computer_command(ctx)
        assert ex.calls == [(
            "computer_fast", {"anchor": {"action": "scroll", "scroll_y": -3}, "followups": []}, True
        )]
        assert ctx.metadata.get("command_dispatched") is True
        info = ctx.metadata.get("local_computer_command") or {}
        assert info["source"] == "console"
        assert info["action_result"]["effect"] == "unverifiable"
        assert "本地命令" in ctx.reply and "零模型" in ctx.reply
        assert any(kind == "content" for kind, _ in emitted)

    @pytest.mark.asyncio
    async def test_missLeavesOriginalPathUntouched(self, monkeypatch):
        monkeypatch.delenv("NEUROVA_CU_LOCAL_COMMANDS", raising=False)
        ex = _FakeExec()
        pipe = _Pipe(ex)
        ctx = ChatContext(user_input="帮我把会议纪要总结一下")
        ctx.session_id = "s1"
        await pipe._check_local_computer_command(ctx)
        assert ex.calls == []
        assert not (ctx.metadata or {}).get("command_dispatched")
        assert ctx.reply is None

    @pytest.mark.asyncio
    async def test_rollbackEnvAndKillSwitchBypassIntercept(self, monkeypatch):
        ex = _FakeExec()
        pipe = _Pipe(ex)
        ctx = ChatContext(user_input="scroll down")
        ctx.session_id = "s1"
        monkeypatch.setenv("NEUROVA_CU_LOCAL_COMMANDS", "off")
        await pipe._check_local_computer_command(ctx)
        assert ex.calls == [] and not (ctx.metadata or {}).get("command_dispatched")
        monkeypatch.delenv("NEUROVA_CU_LOCAL_COMMANDS", raising=False)
        monkeypatch.setenv("NEUROVA_CU_MODE", "off")
        await pipe._check_local_computer_command(ctx)
        assert ex.calls == [] and not (ctx.metadata or {}).get("command_dispatched")

    @pytest.mark.asyncio
    async def test_blockedOrAlreadyDispatchedSkipped(self, monkeypatch):
        monkeypatch.delenv("NEUROVA_CU_LOCAL_COMMANDS", raising=False)
        ex = _FakeExec()
        pipe = _Pipe(ex)
        for meta in ({"user_prompt_blocked": True}, {"command_dispatched": True}):
            ctx = ChatContext(user_input="scroll down", metadata=meta)
            ctx.session_id = "s1"
            await pipe._check_local_computer_command(ctx)
        assert ex.calls == []
