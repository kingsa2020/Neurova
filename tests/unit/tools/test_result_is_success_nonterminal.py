# -*- coding: utf-8 -*-
"""A9：后台/暂停信封不是成功结果——成败判据须显式识别非终态。

缺陷实形：`ToolExecutor._result_is_success` 仅把 `error` 与 `success is False`
判失败，`{"parked": True, ...}` 与 `{"status": "background"}` / `"pending"`
信封会被判成功，污染审计、肌肉记忆晋升与重试账本。

判据：
- 非终态信封（parked 键 truthy；status 属于 background/pending/parked）
  返回 False；
- `{"error": ...}` 与 `success is False` 仍返回 False；
- 正常结果返回 True（反向控制，避免整条臂判红）。
"""
from __future__ import annotations

import pytest

from neurova.tool_executor import ToolExecutor


class TestResultIsSuccessNonTerminal:
    @pytest.mark.parametrize(
        "envelope",
        [
            {"parked": True, "park_id": "park_1", "status": "parked"},
            {"parked": True},
            {"status": "background", "task_id": "bg_1"},
            {"status": "pending", "task_id": "task_1"},
            {"status": "parked", "park_id": "park_2"},
            {"status": " Background "},
            {"status": "PENDING"},
        ],
    )
    def test_non_terminal_envelopes_are_not_success(self, envelope):
        assert ToolExecutor._result_is_success(envelope) is False, (
            f"非终态信封被判成功：{envelope}"
        )

    def test_failure_shapes_still_fail(self):
        assert ToolExecutor._result_is_success({"error": "boom"}) is False
        assert ToolExecutor._result_is_success({"success": False, "result": "x"}) is False

    @pytest.mark.parametrize(
        "result",
        [
            {"result": "ok"},
            {"success": True, "data": 1},
            {"status": "completed", "output": "done"},
            {"status": "success"},
            {"parked": False, "result": "ok"},
            "plain text",
            None,
            [1, 2, 3],
        ],
    )
    def test_normal_results_remain_success(self, result):
        assert ToolExecutor._result_is_success(result) is True, (
            f"正常结果被误判失败：{result!r}"
        )
