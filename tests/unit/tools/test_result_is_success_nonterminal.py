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
        "envelope",
        [
            {"session_id": 1, "status": "completed", "exit_code": 3, "output": "boom"},
            {"status": "completed", "exit_code": -1, "output": ""},
            {"success": True, "stdout": "x", "returncode": 2},
            {"returncode": 1, "stderr": "找不到文件"},
        ],
    )
    def test_nonzero_exit_code_is_not_success(self, envelope):
        """完成信封没有显式 success 时，非零 exit_code/returncode 是客观失败。

        exec_command / write_stdin 的结果只有 status+exit_code+output；原判据
        只看 error/success is False/非终态，非零退出被判成成功（假成功票）。
        """
        assert ToolExecutor._result_is_success(envelope) is False, envelope

    @pytest.mark.parametrize(
        "envelope",
        [
            {"status": "completed", "exit_code": 0, "output": "ok"},
            {"status": "running", "exit_code": None, "output": "starting"},
            {"returncode": 0, "stdout": "ok"},
        ],
    )
    def test_zero_or_absent_exit_code_stays_success(self, envelope):
        assert ToolExecutor._result_is_success(envelope) is True, envelope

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
