# -*- coding: utf-8 -*-
"""neurova.agent 包门面延迟导入回归判据（启动性能 2026-12-25）。

根因：包 __init__ 顶层急切导入 chat_pipeline/loop_manager/tool_execution_manager/
tool_executor/mem_core，导致任意 `from neurova.agent.turn_coordinator import ...`
（chat/console 端点、agent_run_ledger 等启动期路径）都把整套对话/工具栈拉起来。
本档钉住两件事：
- 导入子模块不再连带加载重栈（新子进程实测 sys.modules）；
- 经包门面取用既有公开名仍可解析且对象一致（延迟导入不破坏契约面）。
"""
from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]

_HEAVY_AGENT_MODULES = (
    "neurova.agent.chat_pipeline",
    "neurova.agent.loop_manager",
    "neurova.agent.tool_execution_manager",
    "neurova.mem_core",
    "neurova.tool_executor",
)

_LAZY_EXPORTS = {
    "Agent": ("neurova.agent_core", "Agent"),
    "AgentConfig": ("neurova.agent_core", "AgentConfig"),
    "AgentLLMClient": ("neurova.agent_core", "AgentLLMClient"),
    "MemCore": ("neurova.mem_core", "MemCore"),
    "ToolExecutor": ("neurova.tool_executor", "ToolExecutor"),
    "ChatPipeline": ("neurova.agent.chat_pipeline", "ChatPipeline"),
    "ChatContext": ("neurova.agent.chat_pipeline", "ChatContext"),
    "LoopManager": ("neurova.agent.loop_manager", "LoopManager"),
    "LoopState": ("neurova.agent.loop_manager", "LoopState"),
    "LoopEvent": ("neurova.agent.loop_manager", "LoopEvent"),
    "ToolExecutionManager": ("neurova.agent.tool_execution_manager", "ToolExecutionManager"),
    "ToolExecutionContext": ("neurova.agent.tool_execution_manager", "ToolExecutionContext"),
    "TimeoutStrategy": ("neurova.agent.tool_execution_manager", "TimeoutStrategy"),
    "ExecutionStatus": ("neurova.agent.tool_execution_manager", "ExecutionStatus"),
    "ExecutionEvent": ("neurova.agent.tool_execution_manager", "ExecutionEvent"),
    "InitializationManager": ("neurova.agent.initialization_manager", "InitializationManager"),
    "create_initialization_manager": (
        "neurova.agent.initialization_manager", "create_initialization_manager",
    ),
    "get_initialization_manager": (
        "neurova.agent.initialization_manager", "get_initialization_manager",
    ),
    "reset_initialization_manager": (
        "neurova.agent.initialization_manager", "reset_initialization_manager",
    ),
    "register_loop": ("neurova.agent.loops.registry", "register_loop"),
    "find_agent_loop": ("neurova.agent.loops.registry", "find_agent_loop"),
}


def _runPython(code: str) -> str:
    env = os.environ.copy()
    for key in list(env):
        if key.lower() in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
            env.pop(key, None)
    with tempfile.TemporaryDirectory(prefix="agent_lazy_probe_") as tmp:
        env["NEUROVA_DATA_DIR"] = tmp
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(PROJECT_ROOT),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
    assert result.returncode == 0, f"探针进程失败: {result.stderr}"
    return result.stdout.strip()


class TestAgentPackageIsLazy:
    def testImportingSubmoduleDoesNotLoadHeavyAgentStack(self):
        code = (
            "import json, sys;"
            "import neurova.agent.turn_coordinator;"
            "print(json.dumps(sorted({m for m in sys.modules if m.startswith('neurova.')})))"
        )
        loaded = set(json.loads(_runPython(code)))
        leaked = sorted(loaded.intersection(_HEAVY_AGENT_MODULES))
        assert leaked == [], (
            "仅导入 neurova.agent.turn_coordinator 就拉起了重栈（启动路由注册被拖慢）：%s"
            % leaked
        )

    def testLazyExportsStillResolveToCanonicalObjects(self):
        import neurova.agent as agentPackage

        for name, (modulePath, attr) in _LAZY_EXPORTS.items():
            module = importlib.import_module(modulePath)
            assert getattr(agentPackage, name) is getattr(module, attr), (
                "延迟导出 %s 未指回规范实现 %s.%s" % (name, modulePath, attr)
            )

    def testRetiredFacadeNamesRemainAbsent(self):
        import neurova.agent as agentPackage

        for name in ("ContextBuilder", "LLMClient"):
            assert not hasattr(agentPackage, name), "%s 不应重新挂回 neurova.agent" % name