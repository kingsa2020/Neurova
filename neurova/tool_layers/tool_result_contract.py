# -*- coding: utf-8 -*-
"""工具结果成败判据（B/A9 单源）。

从 `tool_executor_impl` 下沉：超大类尺寸棘轮只降不升，新增判据不得回填主实现。
判据本体只此一处：`error` 非空 / `success is False` / 非终态信封（后台/暂停）/
非零 `exit_code`/`returncode` 均视为失败；其余按成功。
"""
from __future__ import annotations

from typing import Any

#: 工具结果中的非终态词（后台/暂停信封）：本轮未完成，不得判定为成功。
TOOL_RESULT_NON_TERMINAL_STATUSES = frozenset({"background", "pending", "parked"})


def toolResultIsSuccess(result: Any) -> bool:
    """依据结果内容判定执行成败。

    - `error` 非空或 `success is False`：失败；
    - `parked` truthy 或 `status` 为非终态（background/pending/parked）：失败
      （A9：后台/暂停信封不是本轮成功）；
    - `exit_code`/`returncode` 为非零整数：失败（`exec_command`/`write_stdin`
      等完成信封只有 status+exit_code+output，没有显式 success 键——非零退出
      原判据会误判成功，交出假成功票）；
    - 其余（含非 dict）按成功。
    """
    if isinstance(result, dict):
        if result.get("error"):
            return False
        if result.get("success") is False:
            return False
        if result.get("parked"):
            return False
        status = result.get("status")
        if (
            status is not None
            and str(status).strip().lower() in TOOL_RESULT_NON_TERMINAL_STATUSES
        ):
            return False
        for codeKey in ("exit_code", "returncode"):
            code = result.get(codeKey)
            if isinstance(code, int) and not isinstance(code, bool) and code != 0:
                return False
    return True