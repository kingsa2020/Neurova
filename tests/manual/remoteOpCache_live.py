# -*- coding: utf-8 -*-
"""A2（reference_ag 加固批）live-verify：真 Agent 执行链验证操作幂等缓存。

真链路（计划 §2 A2）：真 Agent 工具执行器 → computer_shell 真执行 echo →
同 operation_id 同参重入返回缓存结果（cached=true，真实执行体只跑一次）→
换 operation_id 照常执行。tenantId 由接入点现取（currentUserTenantId 单源）。
运行：
    PYTHONIOENCODING=utf-8 PYTHONPATH=. .venv/Scripts/python.exe tests/manual/remoteOpCache_live.py
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from tests.manual._liveVerifyIsolation import isolatedDataRoot  # noqa: E402

isolatedDataRoot()

_ok = 0
_fail = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    global _ok, _fail
    if condition:
        _ok += 1
        print(f"PASS {name}")
    else:
        _fail += 1
        print(f"FAIL {name} {detail}")


async def _run() -> None:
    from unittest.mock import patch

    from neurova.agent_core import Agent, AgentConfig
    from neurova.core.turn_context import set_turn_tool_call_id

    with patch.object(Agent, "_load_identity"), \
         patch.object(Agent, "_init_memory_modules"), \
         patch.object(Agent, "_init_cognitive_graph"):
        config = AgentConfig(
            agent_id="live_a2", name="LiveA2",
            workspace_path=os.path.join(os.environ["NEUROVA_DATA_DIR"], "ws_live_a2"),
            enable_memory=False, enable_tts=False, enable_asr=False,
            enable_evolution=False, enable_experience_summary=False,
            enable_cognitive_capabilities=False,
        )
        agent = Agent(config=config)
    executor = agent.tool_executor
    check("真 Agent + 真执行器装配", executor is not None)

    # 真治理面可能拦截 shell（凭据/护栏/审批）——live 只聚焦幂等面，
    # 环境变量作用域限定在本进程（guardrail off 不泄漏：脚本进程独立）
    os.environ["NEUROVA_CUA_GUARDRAIL"] = "off"

    async def one(callId: str, operationId: str, command: str):
        set_turn_tool_call_id(callId)
        out = await executor.execute(
            "computer_shell", {"command": command, "operation_id": operationId})
        set_turn_tool_call_id(None)
        return out

    first = await one("a2-1", "op-live-1", "echo a2live")
    print("first:", {k: v for k, v in first.items() if k in ("success", "stdout", "cached", "error")})
    check("首次执行成功且无 cached 标记",
          first.get("success") is True and first.get("stdout", "").strip() == "a2live"
          and "cached" not in first, str(first)[:140])

    second = await one("a2-2", "op-live-1", "echo a2live")
    print("second:", {k: v for k, v in second.items() if k in ("success", "stdout", "cached", "error")})
    check("同 ID 同参重入返回缓存（cached=true，不再执行）",
          second.get("cached") is True and second.get("stdout", "").strip() == "a2live",
          str(second)[:140])

    third = await one("a2-3", "op-live-2", "echo a2live")
    check("换 operation_id 照常执行（无 cached）",
          third.get("success") is True and "cached" not in third, str(third)[:140])

    conflict = await one("a2-4", "op-live-1", "echo DIFFERENT")
    print("conflict:", {k: v for k, v in conflict.items() if k in ("success", "refusal_code", "retry", "error")})
    check("同 ID 异参拒绝 operation_conflict（retry=never）",
          conflict.get("refusal_code") == "operation_conflict"
          and conflict.get("retry") == "never", str(conflict)[:140])
    ar = conflict.get("action_result") or {}
    check("冲突拒绝挂完整 ActionResult 契约",
          ar.get("refusal_code") == "operation_conflict" and ar.get("retry") == "never",
          str(ar)[:140])

    # 不携带 operation_id 的调用走原路径（存量零变化）
    set_turn_tool_call_id("a2-5")
    plain = await executor.execute("computer_shell", {"command": "echo plain"})
    set_turn_tool_call_id(None)
    check("不携带 operation_id 存量行为不变",
          plain.get("success") is True and "cached" not in plain, str(plain)[:140])


def main() -> int:
    asyncio.run(_run())
    print(f"\n==== live-verify 结果: PASS {_ok} / FAIL {_fail} ====")
    return 0 if _fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
