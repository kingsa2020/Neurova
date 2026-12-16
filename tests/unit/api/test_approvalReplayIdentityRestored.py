# -*- coding: utf-8 -*-
"""A05-02 红灯：带外审批重放必须恢复发起者身份。

根因：governance.approve_and_execute 的批准重放直接
`ToolExecutor(agent)._execute_single_tool(..., skip_governance=True)`，
本文件没有任何 set_request_user_id；审批默认等待 0s 时由端点消费
（consumer != waiter），工具执行期 get_request_user_id() 为空 → 技能租户、
SSH 凭据桶、MCP per-user 规则全部按 default 判定。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest


def testApprovalReplayRestoresInitiatorIdentity(monkeypatch):
    from neurova.api.endpoints import governance as gov
    from neurova.core.identity_context import (
        clear_request_user_id,
        get_request_user_id,
        set_request_user_id,
    )

    clear_request_user_id()
    req = SimpleNamespace(
        request_id="req-a0502",
        agent_id="agt-1",
        user_id="initiator-7",
        status="pending",
        execution_consumer=None,
        metadata={"tool_name": "exec_command", "params": {"command": "echo hi"}},
    )

    class _AM:
        def get_request(self, rid):
            return req

        def approve_request(self, *a, **k):
            return True

        def get_execution_consumer(self, rid):
            return None

        def _record_execution_result(self, rid, consumer, result):
            return None

    seen = []

    class _Exec:
        def __init__(self, agent):
            pass

        def _result_is_success(self, result):
            return bool(isinstance(result, dict) and result.get("success"))

        async def _execute_single_tool(self, name, params, skip_governance=False):
            seen.append(get_request_user_id())
            return {"success": True}

    monkeypatch.setattr(gov, "_get_approvals", lambda: _AM())
    monkeypatch.setattr(gov, "_get_agent", lambda aid: object())
    monkeypatch.setattr("neurova.tool_executor.ToolExecutor", _Exec)
    monkeypatch.setattr(gov, "reserveExecutionConsumer", lambda rid: "endpoint")

    out = asyncio.run(
        gov.approve_and_execute(
            SimpleNamespace(),
            req.request_id,
            gov.ApprovalActionRequest(approved_by="approver"),
            {"user_id": "approver", "role": "admin"},
        )
    )
    assert out["data"]["executed"] is True
    assert seen == ["initiator-7"], f"重放期身份未恢复为发起者：{seen}"
    assert get_request_user_id() is None, "重放结束必须还原身份通道，不得泄漏到后续调用"

    # 已有请求边界身份时不得被审批重放覆盖后丢失
    set_request_user_id("outer-context")
    try:
        req2 = SimpleNamespace(
            request_id="req-a0502-2",
            agent_id="agt-1",
            user_id="initiator-7",
            status="pending",
            execution_consumer=None,
            metadata={"tool_name": "exec_command", "params": {"command": "echo hi"}},
        )
        monkeypatch.setattr(req, "request_id", req.request_id)  # no-op clarity
        seen.clear()
        # 复用同一 req 对象但重置状态供第二次重放
        req.status = "pending"
        req.execution_consumer = None
        asyncio.run(
            gov.approve_and_execute(
                SimpleNamespace(),
                req.request_id,
                gov.ApprovalActionRequest(approved_by="approver"),
                {"user_id": "approver", "role": "admin"},
            )
        )
        assert seen == ["initiator-7"]
        assert get_request_user_id() == "outer-context", "重放后未还原调用方原有身份"
    finally:
        clear_request_user_id()
