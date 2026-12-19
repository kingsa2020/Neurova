# -*- coding: utf-8 -*-
"""快模入口执行体 `computer_fast`（A2 装配 / A3 执行核心委托）。

薄 mixin 只保留装配与返回信封；校验/授权/执行核心分别在
`fast_batch.py` / `desktop_authorizer.py` / `step_executor.py`（A3）。
本文件不重写任何点击/输入/UIA 实现——全部经既有 `_execute_computer_*` 执行体。
"""
from __future__ import annotations

from typing import Any, Dict

__all__ = ["ComputerFastToolsMixin"]


def _fastTenantId() -> str:
    try:
        from neurova.auth.user_group_model import currentUserTenantId

        return str(currentUserTenantId() or "")
    except Exception:  # noqa: BLE001 - 身份读不到按空租户（判定本身仍按模型能力）
        return ""


class ComputerFastToolsMixin:
    async def _execute_computer_fast(self, params: Dict) -> Dict:
        """快模入口：模式门 → 整批校验 → 授权 → 逐步执行（细节见 fast_batch/step_executor）。"""
        from neurova.computer_use import action_result as _ar, fast_batch, mode_exposure, mode_resolver
        from neurova.computer_use.fast_batch import FastPlanError, validateFastPlan

        tenantId = _fastTenantId()
        decision = mode_resolver.resolveComputerUseMode(
            agent=self._agent, tenantId=tenantId
        )
        refusal = mode_exposure.fastExecutionRefusal(
            decision=decision, agent=self._agent, tenantId=tenantId
        )
        if refusal is not None:
            await self._emit_computer_event("computer_fast", params, refusal)
            return refusal

        sessionKey = self._somSessionKey()
        try:
            plan = validateFastPlan(
                params, sessionKey=sessionKey, maxFollowups=decision.max_followups
            )
        except FastPlanError as exc:
            result: Dict[str, Any] = {
                "success": False,
                "error": str(exc),
                "code": exc.refusal_code,
                "step_index": exc.step_index,
                "anchor": exc.anchor,
                "followup_index": exc.followup_index,
                "mode": decision.mode,
                "mode_reason": decision.reason,
            }
            _ar.attach(result, _ar.refused("global_input", exc.refusal_code))
            await self._emit_computer_event("computer_fast", params, result)
            return result

        runner = getattr(fast_batch, "executeFastPlan", None)
        if runner is None:
            result = {
                "success": False,
                "error": "快模执行核心尚未装配（A3）",
                "code": "not_initialized",
                "mode": decision.mode,
                "mode_reason": decision.reason,
            }
            _ar.attach(result, _ar.refused("global_input", "not_initialized"))
            await self._emit_computer_event("computer_fast", params, result)
            return result
        result = await runner(self, plan, decision=decision, tenantId=tenantId,
                              sessionKey=sessionKey)
        if isinstance(result, dict) and result.get("success"):
            await self._emit_action_refreshed_screenshot("computer_fast", params, result)
        return result
