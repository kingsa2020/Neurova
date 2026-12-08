# -*- coding: utf-8 -*-
"""A1（reference_ag 加固批）live-verify：真 Agent 执行链验证 REMOTE_NOT_EXECUTED
载荷携带 side_effect_possible 结构化字段。

真链路两路（计划 docs/04-plans/2026-11-30-reference-ag-remote-tool-hardening-plan.md §2 A1）：
- 直连路径：未登记端点 → run_ssh_command 真连接（127.0.0.1 无人监听端口，真实
  socket 拒连）→ RemoteNotExecutedError(phase=connect) → _sshNotExecutedPayload；
- 漏斗路径：登记进 remote_exec 注册表 → dispatchRemoteCall 离线 hold
  （NEUROVA_REMOTE_HOLD_MS=0 缩窗口）耗尽 → 统一信封 → _sshNotExecutedEnvelope。

executed="unknown" 档的字段由单元测试直调单源构造器覆盖（test_remote_side_effect_flag.py）；
本脚本证明新字段在真执行链贯通、既有键不回归。
运行：
    PYTHONIOENCODING=utf-8 PYTHONPATH=. .venv/Scripts/python.exe tests/manual/remoteSideEffectFlag_live.py
"""
from __future__ import annotations

import asyncio
import os
import socket
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from tests.manual._liveVerifyIsolation import isolatedDataRoot  # noqa: E402

#: 数据根隔离必须在任何 neurova 导入之前（agentMigration/liveLlm 先例同款纪律）
isolatedDataRoot()

# 治理面灰度开关改在 main() 入口内设置（模块级改写 os.environ 会被 pytest
# 收集导入即带进整个跑测进程——tests/manual 环境改写棘轮）。

_ok = 0
_fail = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    global _ok, _fail
    if condition:
        _ok += 1
        print(f"PASS {name}")
    else:
        _fail += 1
        # 不打印 detail：它可能携带接口回显的凭据/令牌原文（CodeQL
        # py/clear-text-logging-sensitive-data）。失败项按名字定位，原文看接口日志。
        print(f"FAIL {name}")


def _closedLocalPort() -> int:
    """取一个当前无人监听的本地端口（真实 socket 拒连，非桩）。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


async def _run() -> None:
    from unittest.mock import patch

    from neurova.agent_core import Agent, AgentConfig

    with patch.object(Agent, "_load_identity"), \
         patch.object(Agent, "_init_memory_modules"), \
         patch.object(Agent, "_init_cognitive_graph"):
        config = AgentConfig(
            agent_id="live_a1", name="LiveA1",
            workspace_path=os.path.join(os.environ["NEUROVA_DATA_DIR"], "ws_live_a1"),
            enable_memory=False, enable_tts=False, enable_asr=False,
            enable_evolution=False, enable_experience_summary=False,
            enable_cognitive_capabilities=False,
        )
        agent = Agent(config=config)
    executor = agent.tool_executor
    check("真 Agent + 真执行器装配", executor is not None)

    user_id, agent_id = executor._agent_identity()
    print(f"执行身份: user_id={user_id!r} agent_id={agent_id!r}")

    # 预置真凭据桶（真实 UserCredentialStore，按执行身份落桶），
    # 避免走 needs_credential 卡等待（那会轮询 90s）
    from neurova.web_reach.credentials import UserCredentialStore

    host = "127.0.0.1"
    port = _closedLocalPort()
    store = UserCredentialStore()
    store.set_ssh_host(user_id, host, user="live", port=port, password="unused")
    creds = store.get_ssh_host(user_id, host)
    check("凭据桶预置（真存储）", bool(creds.get("user")), str(creds)[:60])

    # 预置 U1 信任锚（真 ssh_host_store，同 mark_confirmed 写入口）：
    # 否则 ssh_host_first_seen/L1 动态干预必问（治理链活体已另行自证），
    # 本脚本聚焦 A1 载荷字段贯通面。
    from neurova.security.ssh_host_store import get_ssh_host_store

    get_ssh_host_store().mark_confirmed(
        str(agent_id or ""), host, port,
        key_fingerprint="SHA256:liveverify0000000000000000000000000000000",
        confirmed_via="user_card")
    anchor = get_ssh_host_store().lookup(str(agent_id or ""), host, port)
    check("U1 信任锚预置（真确认库）", anchor is not None)

    # 两次调用 command 不同：避开 U11 失败分级账本的同参指纹（两次是独立调用，
    # 非"同一操作重试"——重试语义属 A2 卡的范围）
    direct_params = {"host": host, "port": port, "command": "echo direct"}
    funnel_params = {"host": host, "port": port, "command": "echo funnel"}

    # ── 1) 直连路径：未登记端点，真实 socket 拒连 ──
    from neurova.core.turn_context import set_turn_tool_call_id
    from neurova.remote_exec.registry import getRemoteEndpointRegistry

    reg = getRemoteEndpointRegistry()
    set_turn_tool_call_id("live-a1-direct")
    direct = await executor.execute("computer_ssh_exec", dict(direct_params))
    set_turn_tool_call_id(None)
    print(f"直连载荷: { {k: v for k, v in direct.items() if k != 'error'} }")
    check("直连路径 error_code=REMOTE_NOT_EXECUTED",
          direct.get("error_code") == "REMOTE_NOT_EXECUTED", str(direct)[:120])
    check("直连路径 phase=connect（真实拒连）", direct.get("phase") == "connect",
          str(direct.get("phase")))
    check("直连路径 executed=False + side_effect_possible=False",
          direct.get("executed") is False and direct.get("side_effect_possible") is False,
          f"executed={direct.get('executed')!r} flag={direct.get('side_effect_possible')!r}")
    check("直连路径 retryable=True（确认未执行可重试）", direct.get("retryable") is True)

    # ── 2) 漏斗路径：登记端点（同身份同租户）→ hold 窗口 0ms 即耗尽 ──
    from neurova.auth.user_group_model import currentUserTenantId
    from neurova.remote_exec.registry import KIND_SSH, RemoteEndpoint

    reg.registerEndpoint(RemoteEndpoint(
        endpointId="",
        kind=KIND_SSH,
        name=f"ssh:{host}:{port}",
        ownerId=str(agent_id or user_id),
        tenantId=currentUserTenantId(),
        capabilities={"exec": True},
        connectionRef=f"ssh-bucket:{user_id}:{host}",
    ))
    set_turn_tool_call_id("live-a1-funnel")
    funnel = await executor.execute("computer_ssh_exec", dict(funnel_params))
    set_turn_tool_call_id(None)
    print(f"漏斗载荷: { {k: v for k, v in funnel.items() if k != 'error'} }")
    check("漏斗路径 error_code=REMOTE_NOT_EXECUTED",
          funnel.get("error_code") == "REMOTE_NOT_EXECUTED", str(funnel)[:120])
    check("漏斗路径 hold 窗口 0ms 直达耗尽（holdAttempts 不为正，既有 0 窗口语义）",
          funnel.get("holdAttempts") in (None, 0), f"holdAttempts={funnel.get('holdAttempts')!r}")
    check("漏斗路径 side_effect_possible=False + executed=False",
          funnel.get("executed") is False and funnel.get("side_effect_possible") is False,
          f"executed={funnel.get('executed')!r} flag={funnel.get('side_effect_possible')!r}")
    check("漏斗路径不携带 retry=never（未执行档由 retryable 表达）",
          "retry" not in funnel, str(funnel.get("retry")))

    # ── 3) 单源构造 unknown 档（真构造器直调，单元覆盖的端上复证） ──
    unknown_payload = executor._sshNotExecutedEnvelope(
        phase="exec", retryable=False, executed="unknown",
        error="已获部分输出后中断", host=host, command="echo direct")
    check("unknown 档 side_effect_possible=True + retry=never",
          unknown_payload.get("side_effect_possible") is True
          and unknown_payload.get("retry") == "never",
          str(unknown_payload.get("side_effect_possible")))
    print(f"unknown 档载荷: {unknown_payload}")


def main() -> int:
    # 治理面灰度开关在**入口函数内**设置：模块级改写 os.environ 会被 pytest
    # 收集导入即带进整个跑测进程（tests/manual 环境改写棘轮）。
    os.environ["NEUROVA_CUA_GUARDRAIL"] = "off"
    os.environ["NEUROVA_REMOTE_HOLD_MS"] = "0"
    asyncio.run(_run())
    print(f"\n==== live-verify 结果: PASS {_ok} / FAIL {_fail} ====")
    return 0 if _fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
