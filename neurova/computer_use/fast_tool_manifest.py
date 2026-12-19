# -*- coding: utf-8 -*-
"""快模工具声明单源（A2）——`computer_fast` 的 schema/参数白名单/分派/声明位。

## 为什么是 manifest 而不是五处手抄（R6 / R5）

新增工具原先要在五处并行登记（`BUILTIN_SCHEMAS` / `COMPUTER_USE_TOOLS` /
`_COMPUTER_TOOL_PARAM_KEYS` / `_builtin_dispatch` / `FOREGROUND_DESKTOP_TOOLS` /
`_NON_REPRODUCIBLE_TOOLS` / `skills/permissions.py` 系统面），漏一处即静默断链或
守卫红。本模块是 `computer_fast` 的**唯一声明源**；其余容器一律调用本模块投影
（一行合并），不再手抄第二份名字。动作→既有工具名的映射来自 `fast_batch.FAST_ACTIONS`
（唯一映射表），本模块只从它派生 schema。

## 描述预算中性

`tools_description` 棘轮只降不升：`computer_fast` 的描述写短（≤140 字符），
同批对既有 `computer_*` 描述做等量冗余词清理，实测 `tools_description ≤ 基线末条`；
模型可见文本先立 `EvalCase`（`benchmark/computer_use_cases.py`）。
"""
from __future__ import annotations

from typing import Any, Dict, FrozenSet, Tuple

from neurova.computer_use.fast_batch import FAST_ACTIONS
from neurova.computer_use.mode_resolver import FAST_ACTION_ORDER

__all__ = [
    "FAST_TOOL_NAME",
    "FAST_TOOL_SPEC",
    "FAST_TOOL_DESCRIPTION",
    "fastToolSchema",
    "fastToolSchemas",
    "fastToolNames",
    "fastToolParamWhitelist",
    "fastToolParamKeys",
    "fastToolDispatch",
    "fastForegroundTools",
    "fastRefreshTools",
    "fastNonReproducibleTools",
    "fastSystemPermissionTools",
    "manifestProjection",
]

FAST_TOOL_NAME = "computer_fast"

FAST_TOOL_DESCRIPTION = (
    "快模批量：单锚点 anchor + 键盘尾链 followups；坐标锚点带 frame_id，"
    "整批先校验，失败即停不重试；复杂/多窗口用 computer_* 工具。"
)


def _actionParamSchema() -> Dict[str, Any]:
    """anchor/followup 的单动作对象 schema（action 枚举 + 各动作参数并集）。"""
    props: Dict[str, Any] = {
        "action": {
            "type": "string",
            "enum": list(FAST_ACTION_ORDER),
            "description": "动作名（对应既有 computer_* 动作）",
        },
    }
    numberParams = {
        "x", "y", "start_x", "start_y", "end_x", "end_y", "duration", "interval",
    }
    integerParams = {
        "scroll_x", "scroll_y", "index", "repeat", "stable_ms", "timeout_ms",
        "poll_interval_ms", "generation", "surface_hwnd", "match_index",
    }
    booleanParams = {"exact", "ignore_case"}
    for action in FAST_ACTION_ORDER:
        for param in FAST_ACTIONS[action]["params"]:
            if param in props:
                continue
            if param in numberParams:
                props[param] = {"type": "number"}
            elif param in integerParams:
                props[param] = {"type": "integer"}
            elif param in booleanParams:
                props[param] = {"type": "boolean"}
            elif param == "args":
                props[param] = {"type": "array", "items": {"type": "string"}}
            elif param == "region":
                props[param] = {"type": "object"}
            else:
                props[param] = {"type": "string"}
    return {
        "type": "object",
        "description": "单个动作对象：action 指定动作名，其余为对应动作参数",
        "properties": props,
        "required": ["action"],
        "additionalProperties": False,
    }


def _buildSchema() -> Dict[str, Any]:
    actionSchema = _actionParamSchema()
    return {
        "capability": {
            "readOnly": False,
            "concurrentSafe": False,
            "writeScopes": ("shared",),
        },
        "interactive_desktop": True,
        "description": FAST_TOOL_DESCRIPTION,
        "parameters": {
            "type": "object",
            "properties": {
                "frame_id": {
                    "type": "string",
                    "description": "坐标锚点必填：最近一次 computer_screenshot / computer_som_snapshot 返回的帧 id（新鲜度校验）",
                },
                "anchor": actionSchema,
                "followups": {
                    "type": "array",
                    "description": "同一焦点键盘尾链：仅 type/key/paste/wait；上限按上下文自动缩放",
                    "items": actionSchema,
                },
            },
            "required": ["anchor"],
            "additionalProperties": False,
        },
        "runtime": {
            "default_timeout_ms": 60000,
            "timeout_ms_clamp": [1000, 800000],
            "serializable": True,
            "ordered_group": False,
            "idempotent": False,
        },
    }


#: 唯一声明源（name/schema/参数白名单/分派/风险与语义声明）。
FAST_TOOL_SPEC: Dict[str, Any] = {
    "name": FAST_TOOL_NAME,
    "schema": _buildSchema(),
    "params": ("frame_id", "anchor", "followups"),
    "dispatch": "_execute_computer_fast",
    "foreground_desktop": True,
    "refresh": True,
    "non_reproducible": True,
    "system_permission": True,
    "risk": {
        "arbitrary_command": False,
        "remote_execution": False,
        "sandbox_required": False,
    },
}


def fastToolSchema() -> Dict[str, Any]:
    """返回取用副本（调用方改写不污染单源 schema 对象）。"""
    schema = FAST_TOOL_SPEC["schema"]
    return {
        **schema,
        "parameters": {
            **schema["parameters"],
            "properties": {
                k: (dict(v) if isinstance(v, dict) else v)
                for k, v in schema["parameters"]["properties"].items()
            },
        },
    }


def fastToolSchemas() -> Dict[str, Any]:
    """供 `builtin_tool_schema_catalog` 合并的 schema 片段。"""
    return {FAST_TOOL_NAME: fastToolSchema()}


def fastToolNames() -> Tuple[str, ...]:
    return (FAST_TOOL_NAME,)


def fastToolParamWhitelist() -> FrozenSet[str]:
    return frozenset(FAST_TOOL_SPEC["params"])


def fastToolParamKeys() -> Dict[str, FrozenSet[str]]:
    return {FAST_TOOL_NAME: fastToolParamWhitelist()}


def fastToolDispatch() -> Dict[str, str]:
    return {FAST_TOOL_NAME: str(FAST_TOOL_SPEC["dispatch"])}


def fastForegroundTools() -> FrozenSet[str]:
    return frozenset({FAST_TOOL_NAME}) if FAST_TOOL_SPEC.get("foreground_desktop") else frozenset()


def fastRefreshTools() -> FrozenSet[str]:
    return frozenset({FAST_TOOL_NAME}) if FAST_TOOL_SPEC.get("refresh") else frozenset()


def fastNonReproducibleTools() -> FrozenSet[str]:
    return frozenset({FAST_TOOL_NAME}) if FAST_TOOL_SPEC.get("non_reproducible") else frozenset()


def fastSystemPermissionTools() -> FrozenSet[str]:
    return frozenset({FAST_TOOL_NAME}) if FAST_TOOL_SPEC.get("system_permission") else frozenset()


def manifestProjection() -> Dict[str, Any]:
    """投影视图（守卫测试从 manifest 反推期望集，不手抄第二份名）。"""
    return {
        "schemas": fastToolSchemas(),
        "param_keys": fastToolParamKeys(),
        "dispatch": fastToolDispatch(),
        "foreground": fastForegroundTools(),
        "refresh": fastRefreshTools(),
        "non_reproducible": fastNonReproducibleTools(),
        "system_permission": fastSystemPermissionTools(),
    }
