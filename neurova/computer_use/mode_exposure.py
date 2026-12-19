# -*- coding: utf-8 -*-
"""电脑操控快慢模式工具面曝光（A2）——工具面管道的薄委托实现。

- `applyComputerModeGate`：A1 判定非 fast eligible 时从 LLM 工具面移除
  `computer_fast`；慢模 41 个 `computer_*` 一项不动；
- `modeDirectTools`：tool_search 压缩开启时把 `computer_fast` 纳入动态直连集
  （不硬改 `NEUROVA_TOOL_SEARCH_DIRECT`），防止快入口被目录压缩吞掉；
- `fastExecutionRefusal`：执行体侧再校验同一模式判定（防绕过工具面直调），
  非 eligible 返回结构化拒绝（既有拒绝码 `unsupported_method`，retry=never）。

判定与 A1 共用 `mode_resolver.resolveComputerUseMode` 单一来源，不读第二份能力事实。
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple

from neurova.computer_use.fast_tool_manifest import FAST_TOOL_NAME

__all__ = [
    "applyComputerModeGate",
    "modeDirectTools",
    "fastExecutionRefusal",
    "isFastEligible",
]


def _resolveDecision(
    *, decision: Optional[Any] = None, agent: Any = None, tenantId: str = ""
) -> Any:
    if decision is not None:
        return decision
    from neurova.computer_use import mode_resolver

    if not tenantId:
        try:
            from neurova.auth.user_group_model import currentUserTenantId

            tenantId = str(currentUserTenantId() or "")
        except Exception:  # noqa: BLE001 - 身份读不到按空租户（判定本身仍按模型能力）
            tenantId = ""
    return mode_resolver.resolveComputerUseMode(agent=agent, tenantId=tenantId)


def isFastEligible(decision: Any) -> bool:
    return bool(
        decision is not None
        and getattr(decision, "mode", "") == "fast"
        and getattr(decision, "eligible", False) is True
    )


def applyComputerModeGate(
    tools: Optional[List[Dict]],
    *,
    decision: Optional[Any] = None,
    agent: Any = None,
    tenantId: str = "",
) -> Optional[List[Dict]]:
    """按模式判定裁剪工具面：非 eligible 移除 `computer_fast`，其余原样。"""
    if not tools:
        return tools
    resolved = _resolveDecision(decision=decision, agent=agent, tenantId=tenantId)
    result = tools if isFastEligible(resolved) else [
        tool
        for tool in tools
        if ((tool.get("function") or {}).get("name") if isinstance(tool, dict) else None)
        != FAST_TOOL_NAME
    ]
    # B3：computer_probe 回滚开关——关闭时从模型工具面隐藏（执行体同时拒绝）
    from neurova.computer_use.probe import PROBE_TOOL_NAME, probeEnabled

    if not probeEnabled():
        result = [
            tool
            for tool in result
            if ((tool.get("function") or {}).get("name") if isinstance(tool, dict) else None)
            != PROBE_TOOL_NAME
        ]
    return result


def modeDirectTools(
    *,
    decision: Optional[Any] = None,
    agent: Any = None,
    tenantId: str = "",
) -> Tuple[str, ...]:
    """tool_search 动态直连口：fast eligible 时纳入快入口，否则不增。"""
    resolved = _resolveDecision(decision=decision, agent=agent, tenantId=tenantId)
    return (FAST_TOOL_NAME,) if isFastEligible(resolved) else ()


def fastExecutionRefusal(
    *,
    decision: Optional[Any] = None,
    agent: Any = None,
    tenantId: str = "",
) -> Optional[Dict[str, Any]]:
    """执行体侧模式门：非 eligible → 结构化拒绝（含 action_result，不抛不吞）。"""
    resolved = _resolveDecision(decision=decision, agent=agent, tenantId=tenantId)
    if isFastEligible(resolved):
        return None
    from neurova.computer_use import action_result as _ar

    reason = str(getattr(resolved, "reason", "") or "mode_not_fast")
    out: Dict[str, Any] = {
        "success": False,
        "error": (
            f"当前模型/环境未启用快模（mode_resolver 判定 {reason}）；"
            "请改用逐个 computer_* 工具"
        ),
        "code": "unsupported_method",
        "mode_reason": reason,
        "computer_use_mode": resolved.asDict() if hasattr(resolved, "asDict") else {},
    }
    _ar.attach(out, _ar.refused("global_input", "unsupported_method"))
    return out
