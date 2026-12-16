# -*- coding: utf-8 -*-
"""A04-09：ToolExecutionManager.execute 不得吞掉 asyncio.CancelledError。

根因（改前实证）：execute 的 except asyncio.CancelledError 只落 CANCELLED 状态后
不重新抛出；用户点停止/客户端断连时取消不传播，上层回合可能继续推进。
"""

from __future__ import annotations

import asyncio

import pytest

from neurova.agent.tool_execution_manager import (
    ExecutionStatus,
    TimeoutStrategy,
    ToolExecutionManager,
)


class _CancelledExecutor:
    async def execute_tool(self, tool_name, params, user_input):
        raise asyncio.CancelledError()


@pytest.mark.asyncio
async def testCancelledErrorPropagatesAndStatusRecorded():
    manager = ToolExecutionManager()
    statuses = []

    def onStatus(event):
        statuses.append(event.new_status)

    with pytest.raises(asyncio.CancelledError):
        await manager.execute(
            tool_name="cancel_tool",
            params={},
            user_input="stop",
            executor=_CancelledExecutor(),
            timeout=5.0,
            strategy=TimeoutStrategy.STRICT,
            callback=onStatus,
        )
    assert ExecutionStatus.CANCELLED in statuses, (
        f"取消未落 CANCELLED 状态：{statuses}"
    )
    # 终态上下文仍带失败判据（取消不是成功）
    ctxs = manager.get_all_contexts()
    assert ctxs and ctxs[-1].status == ExecutionStatus.CANCELLED
    assert ctxs[-1].result and ctxs[-1].result.get("success") is False
