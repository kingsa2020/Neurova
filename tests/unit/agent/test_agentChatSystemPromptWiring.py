# -*- coding: utf-8 -*-
"""A09-02 红灯：AIGC / neurflow 调 `Agent.chat(system_prompt=...)` 恒 TypeError。

根因：`Agent.chat` 真签名没有 `system_prompt`（也没有 `temperature`/`max_tokens`），
而 aigc_studio.llm.call_llm、neurflow llm_bridge / commerce_nodes / builtin 的
LLM 节点全部这样调用 → 每次必抛 TypeError，定妆提示词/短剧/电商链路恒失败。
另：agent.chat 返回 {"text": ...} dict，多处 `str(response)` 拍平成 Python repr。
"""

from __future__ import annotations

import asyncio
import inspect

import pytest


def testAgentChatSignatureAcceptsSystemPrompt():
    from neurova.agent_core import Agent

    params = inspect.signature(Agent.chat).parameters
    assert "system_prompt" in params, "Agent.chat 真签名缺 system_prompt，调用方恒 TypeError"


def testAgentChatPassesSystemPromptIntoContext(tmp_path, monkeypatch):
    from neurova.agent_core import Agent, AgentConfig

    agent = Agent(config=AgentConfig(workspace_path=str(tmp_path), enable_memory=False))
    captured = {}

    async def fakeExecute(ctx):
        captured["ctx"] = ctx
        return {"text": "ok"}

    monkeypatch.setattr(agent.chat_pipeline, "execute", fakeExecute)
    out = asyncio.run(agent.chat("hi", system_prompt="你是短剧编剧", metadata={"history": []}))
    assert out.get("text") == "ok"
    assert getattr(captured["ctx"], "system_prompt", None) == "你是短剧编剧"


def testApplyExtraSystemPromptMergesFirstSystemMessage():
    from neurova.agent.chat_retrieval import applyExtraSystemPrompt

    ctx = [{"role": "system", "content": "基础段"}, {"role": "user", "content": "hi"}]
    applyExtraSystemPrompt(ctx, "你是短剧编剧")
    assert ctx[0]["role"] == "system"
    assert ctx[0]["content"] == "你是短剧编剧\n\n基础段"

    ctx2 = [{"role": "user", "content": "hi"}]
    applyExtraSystemPrompt(ctx2, "你是编剧")
    assert ctx2[0] == {"role": "system", "content": "你是编剧"}


def testAigcCallLlmPassesSystemPromptAndExtractsText(monkeypatch):
    from neurova.aigc_studio.llm import call_llm
    from neurova.api import endpoints as endpoints_mod

    seen = {}

    class _Agent:
        async def chat(self, prompt, system_prompt=None, metadata=None):
            seen["prompt"] = prompt
            seen["system_prompt"] = system_prompt
            seen["metadata"] = metadata
            return {"text": '{"ok": true}', "session_id": "s1"}

    monkeypatch.setattr(endpoints_mod, "defaultAgentId", lambda: "default")
    monkeypatch.setattr(endpoints_mod, "get_agent_instance", lambda aid: _Agent())

    out = asyncio.run(call_llm("写剧本", system_prompt="你是短剧编剧", model="m1"))
    assert seen["system_prompt"] == "你是短剧编剧"
    assert seen["metadata"].get("model") == "m1"
    assert out == '{"ok": true}', f"dict 响应被 str 拍平：{out!r}"


def testNeurflowCallAgentPassesSystemPromptAndExtractsText():
    from neurova.collaboration.neurflow.llm_bridge import call_agent

    seen = {}

    class _Agent:
        async def chat(self, prompt, system_prompt=None, metadata=None):
            seen["system_prompt"] = system_prompt
            return {"text": "正文内容"}

    out = asyncio.run(call_agent("p", "你是分镜师", agent_getter=lambda: _Agent()))
    assert seen["system_prompt"] == "你是分镜师"
    assert out == "正文内容", f"dict 响应被 str 拍平：{out!r}"


@pytest.mark.asyncio
async def testBuiltinLlmFallbackUsesSupportedAgentChatSignature(monkeypatch):
    from neurova.collaboration.neurflow import builtin

    seen = {}

    class _Agent:
        async def chat(self, prompt, system_prompt=None, metadata=None):
            seen["system_prompt"] = system_prompt
            return {"text": "模型答复"}

    monkeypatch.setattr(builtin, "_get_agent", lambda: _Agent())
    # 无显式 provider/model → 走 Agent.chat 回退路径
    result = await builtin.exec_llm(
        {"prompt": "你好", "system_prompt": "你是助手", "temperature": 0.5, "max_tokens": 1024},
        {"user_id": "u1"},
    )
    assert result["status"] == "success", result
    assert seen["system_prompt"] == "你是助手"
    assert result["output"]["text"] == "模型答复", result
