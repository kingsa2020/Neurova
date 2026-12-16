# -*- coding: utf-8 -*-
"""A07-02：hooks 引擎在 async 链路必须下沉线程池，不得冻结事件循环。

根因（改前实证）：HookEngine._run_one 用同步 subprocess.run 等待（最长 600s），
tool_executor_impl 的 Pre/PostToolUse、chat_preflight 的 UserPromptSubmit、
chat_lifecycle 的 SessionStart、tool_governance 的 PermissionRequest 都在
async 路径直接调用；只有 Stop 经 asyncio.to_thread。慢 hook 会冻结同进程全部
SSE/WS 请求。
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from types import SimpleNamespace

from neurova.core import hooks_engine as he
from neurova.core.hooks_engine import reset_hook_engine


def _slowHookConfig(tmp_path, event="UserPromptSubmit", delay=0.25, body='print(json.dumps({}))'):
    cmd = subprocess.list2cmdline([
        sys.executable, "-c",
        f"import time,json;time.sleep({delay});{body}",
    ])
    cfg = tmp_path / "hooks.json"
    cfg.write_text(json.dumps({"hooks": {event: [{"command": cmd}]}}), encoding="utf-8")
    return cfg


def _pipeline():
    from neurova.agent.chat_pipeline import ChatPipeline
    from neurova.context.orchestrator import ContextOrchestrator

    orch = ContextOrchestrator.__new__(ContextOrchestrator)
    orch._context_health = orch._emptyContextHealth()
    pipeline = ChatPipeline.__new__(ChatPipeline)
    pipeline._agent = SimpleNamespace(
        conversation_history=[],
        context_orchestrator=orch,
        config=SimpleNamespace(agent_id="a-hooks-loop"),
    )
    return pipeline


def testUserPromptHookDoesNotBlockEventLoop(monkeypatch, tmp_path):
    cfg = _slowHookConfig(tmp_path, "UserPromptSubmit", 0.25)
    monkeypatch.setenv("NEUROVA_HOOKS_CONFIG", str(cfg))
    monkeypatch.setenv("NEUROVA_USER_PROMPT_HOOKS", "1")
    monkeypatch.delenv("NEUROVA_HOOKS", raising=False)
    reset_hook_engine()
    try:
        pipeline = _pipeline()
        ctx = SimpleNamespace(session_id="s-loop", user_input="hi", metadata=None)

        async def run():
            ticks = 0
            done = False

            async def ticker():
                nonlocal ticks
                while not done:
                    await asyncio.sleep(0.01)
                    ticks += 1

            task = asyncio.create_task(ticker())
            await pipeline._check_user_prompt_hooks(ctx)
            observed = ticks
            done = True
            await task
            return observed

        observed = asyncio.run(run())
        assert observed >= 5, (
            f"同步 hook 阻塞事件循环：0.25s 内 ticker 仅前进 {observed} 次"
        )
    finally:
        reset_hook_engine()
