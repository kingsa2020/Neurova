"""工具执行后反馈工具族。"""
from typing import Any, Dict, Optional

from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = ["ToolFeedbackMixin"]


class ToolFeedbackMixin:
    def on_tool_executed(
        self,
        tool_name: str,
        params: Dict[str, Any],
        user_input: str,
        success: bool,
        tool_source: str = "",
        execution_time: float = 0.0,
        result: Optional[Dict[str, Any]] = None,
    ):
        """工具执行后钩子 — 闭环学习关键入口

        作为公开接口被 agent_core._on_skill_post_execute 调用，
        将工具执行事件转发到 tool_memory (肌肉记忆) 和 tool_lifecycle (生命周期)。

        H3 修复: 新增 result 参数，传播工具执行结果到记忆/生命周期层。
        record_tool_usage 签名含 **kwargs，result 会被安全接收。

        Args:
            tool_name: 工具名称
            params: 工具参数 (不是执行结果)
            user_input: 触发工具的用户输入 (作为 problem_text)
            success: 是否成功
            tool_source: 工具来源 (skill_system / builtin / mcp 等)
            execution_time: 执行耗时 (秒)
            result: 工具执行结果 dict (H3，可 None)
        """
        # 闭环审计断点 B：策略性拒绝（治理拦截/待审批）≠ 真实故障，
        # 三处统计（metrics/肌肉记忆/生命周期）跳过失败计数；拒绝留痕由
        # _audit_governance 承担。判定单源：security.governance.is_policy_denial。
        try:
            from neurova.security.governance import is_policy_denial

            policy_denial = is_policy_denial(result)
        except Exception:
            policy_denial = False

        # 断点 A 修复（闭环审计）：真实执行反馈 → 自适应权重。失败 ×0.95 降
        # adaptive_multiplier → check_tool_memory 动态阈值联动升高 → 更难自动执行
        # （齿轮已存在，此前缺传动轴）。策略拒绝不更新（决策≠故障，与断点 B 同口径）；
        # evolution/tool_weights 缺失时 no-op（可选增强，不阻断主流程）。
        if not policy_denial:
            try:
                evolution = getattr(self._agent, "evolution", None)
                weights = getattr(evolution, "tool_weights", None) if evolution else None
                if weights is not None and hasattr(weights, "update_weight"):
                    weights.update_weight(tool_name, success, float(execution_time or 0.0))
            except Exception:
                logger.debug("tool weight 反馈跳过", exc_info=True)

        # V3 自模型：工具事件写统一台账（洞察编译器数据源；与权重活表同咽喉同口径）。
        # 策略拒绝不记（决策≠故障），台账故障不阻断钩子主流程。
        if not policy_denial:
            try:
                from neurova.cognitive_layers.meta_cognition_layer.self_model import get_self_model_engine

                _user_id, _agent_id = self._agent_identity()
                engine = get_self_model_engine(str(_agent_id or "default"))
                engine.record_tool_event(
                    tool_name=tool_name,
                    success=bool(success),
                    duration_ms=float(execution_time or 0.0) * 1000.0,
                    source=tool_source or "",
                    context={
                        "has_code_block": "```" in (user_input or ""),
                        "has_url": "http://" in (user_input or "") or "https://" in (user_input or ""),
                    },
                )
            except Exception:
                logger.debug("工具事件落台账跳过", exc_info=True)

        # P2-4：Prometheus 仪表（失败不影响钩子主流程）
        if not policy_denial:
            try:
                from neurova.core.metrics import get_metrics

                get_metrics().record_tool_execution(
                    tool_name=tool_name,
                    source=tool_source or "unknown",
                    success=success,
                    duration_s=execution_time or 0.0,
                )
            except Exception:
                logger.debug("tool metrics 埋点跳过", exc_info=True)

        # S2 生产点（T-03）：成败判据就是上面这个 `success`（客观回执，来自
        # `_result_is_success`）。策略拒绝不算缺口（决策 ≠ 故障，与断点 B 同口径）。
        # 阈值判定在 `capability_gap.recordCapabilityGap` 一处，此处不重写。
        if not policy_denial:
            try:
                from neurova.agent.capability_gap import (
                    GAP_REPEATED_TOOL_FAILURE,
                    noteToolSuccess,
                    recordCapabilityGap,
                )

                if success:
                    noteToolSuccess()
                else:
                    recordCapabilityGap(
                        GAP_REPEATED_TOOL_FAILURE,
                        {"tool": tool_name, "tool_source": tool_source or ""},
                    )
            except Exception:
                logger.debug("能力缺口 S2 投递跳过", exc_info=True)

        # 记录工具使用统计 → 传播到肌肉记忆 L1/L2/L3
        if self.tool_memory and not policy_denial:
            try:
                self.tool_memory.record_tool_usage(
                    tool_name=tool_name,
                    success=success,
                    execution_time=execution_time,
                    problem_text=user_input,
                    tool_source=tool_source,
                    tool_params=params,
                    result=result,
                )
            except Exception:
                # H11: 不静默吞错，记录异常堆栈
                logger.exception("工具记忆记录失败: %s", tool_name)

        # 更新工具生命周期 (真实方法是 touch, 不是 update_usage)
        # 自我模型侧不在此记账：实测能力画像是 tool_memory 逐次记录的派生视图
        # （单一事实源，见 SelfModelModule.promptSection 的 usage_records 入参）。
        if self.tool_lifecycle and not policy_denial:
            try:
                self.tool_lifecycle.touch(tool_name, success)
            except Exception:
                logger.exception("工具生命周期更新失败: %s", tool_name)

        # 五段流水线 result 观察者门面（neurova/agent/tool_pipeline）：
        # 默认无观察者注册时 no-op，行为与未接入完全一致（零回归面）。
        try:
            from neurova.agent.tool_pipeline import notify_tool_result

            notify_tool_result(
                tool_name=tool_name,
                success=success,
                result=result if isinstance(result, dict) else None,
                execution_time=execution_time or 0.0,
                tool_source=tool_source,
                user_input=user_input,
            )
        except Exception:
            logger.debug("pipeline result 通知失败（忽略）", exc_info=True)
