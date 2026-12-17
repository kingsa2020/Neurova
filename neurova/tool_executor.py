# -*- coding: utf-8 -*-
"""neurova.tool_executor —— 公共 façade。

实现已下沉到 neurova.tool_layers.tool_executor_impl；
保持 `ToolExecutor`、`_builtin_dispatch`、`_execute_*`、
`_result_is_success` 与 `neurova.tool_executor.X` 旧导入路径不变。
"""
from neurova.tool_layers import tool_executor_impl as _impl
from neurova.tool_layers.tool_executor_impl import *  # noqa: F401,F403
from neurova.builtin_tools import get_builtin_tool_params
from neurova.collaboration.canvas_ops import get_canvas_op_service
from neurova.collaboration.neurflow.execution_engine import get_workflow_executor

ToolExecutor = _impl.ToolExecutor


def __getattr__(name):
    return getattr(_impl, name)
