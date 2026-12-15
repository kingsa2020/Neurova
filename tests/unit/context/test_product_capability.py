"""产品能力宣告段测试（2026-12-15 工作流发现性根修）。

根因：普通聊天里 canvas_* / workflow_* / schedule_task 被 tool_search
目录压缩隐藏，系统提示又没有产品能力段；模型遇到「设计一个工作流」时
只看到 web_search / run_code / file_write，于是产出独立 Python 包而不走
本仓无限画布。本测试钉住四件事：

1. 工作流意图识别覆盖真实用户句（凯的亚马逊广告需求）与 /build 占位句；
2. 能力段只在意图命中时注入，且点名画布工具与定时工具；
3. 工具面扩展清单是稳定 tuple（供 ToolExecutor 直连面扩展消费）；
4. 能力段点名的工具真实注册，隐藏画布工具必须带 tool_search 提示
   （否则模型照着段里的字面量直调，会拿到"未知工具"而中断画布路径）。
"""
from __future__ import annotations

import re

from neurova.context.product_capability import (
    detectWorkflowIntent,
    workflowCanvasDirectTools,
    workflowCapabilitySection,
)


class TestWorkflowIntentDetection:
    def test_detects_kai_amazon_workflow_request(self):
        text = (
            "凯，我现在有个需求，我想做一个亚马逊店铺……能否为我设计一个能24小时"
            "不断监控广告投放效果，并能根据广告效果ROI自动调整关键词、商品listing、"
            "广告投放策略等内容的一个工作流？"
        )
        assert detectWorkflowIntent(text)

    def test_detects_build_panel_placeholder(self):
        """/build 面板占位句没有「工作流」三字，也必须命中。"""
        assert detectWorkflowIntent("帮我搭一条亚马逊广告监控与调优流程")

    def test_detects_english_workflow_and_canvas(self):
        assert detectWorkflowIntent("build me a workflow for amazon ads")
        assert detectWorkflowIntent("use the canvas to orchestrate this")

    def test_ignores_unrelated_chat(self):
        assert not detectWorkflowIntent("今天天气怎么样")
        assert not detectWorkflowIntent("帮我写一首诗")

    def test_empty_input_is_not_intent(self):
        assert not detectWorkflowIntent("")
        assert not detectWorkflowIntent(None)


class TestCapabilitySection:
    def test_section_names_canvas_tools_and_schedule(self):
        section = workflowCapabilitySection("帮我设计一个广告监控工作流")
        assert "无限画布工作流" in section
        for name in (
            "canvas_create",
            "canvas_apply_batch",
            "canvas_list_nodes",
            "canvas_run",
            "schedule_task",
        ):
            assert name in section
        assert "/build" in section

    def test_section_empty_without_intent(self):
        assert workflowCapabilitySection("今天天气怎么样") == ""
        assert workflowCapabilitySection("") == ""
        assert workflowCapabilitySection(None) == ""

    def test_direct_tools_are_a_stable_tuple(self):
        names = workflowCanvasDirectTools()
        assert isinstance(names, tuple)
        assert "canvas_create" in names
        assert "canvas_apply_batch" in names
        assert "schedule_task" in names

    def test_direct_tools_are_registered_builtins(self):
        """直连清单必须是真实注册的工具名——写错一个，模型照着调就会失败。"""
        from neurova.builtin_tools import get_registered_tool_names

        registered = set(get_registered_tool_names())
        missing = [name for name in workflowCanvasDirectTools() if name not in registered]
        assert not missing, f"直连清单含未注册工具: {missing}"

    def test_section_mentions_registered_tools_or_control_tools(self):
        """能力段点名的工具必须真实存在；控制工具（tool_search 族）额外放行。"""
        from neurova.builtin_tools import get_registered_tool_names
        from neurova.context.tool_search import CONTROL_TOOL_NAMES

        text = workflowCapabilitySection("帮我搭一个工作流")
        mentioned = set(re.findall(
            r"(?<![\w.])([a-z][a-z0-9]*(?:_[a-z0-9]+)+)(?![\w])", text
        ))
        allowed = set(get_registered_tool_names()) | set(CONTROL_TOOL_NAMES)
        unknown = sorted(name for name in mentioned if name not in allowed)
        assert not unknown, f"能力段提及了未注册的工具名: {unknown}"

    def test_orchestrator_helper_reads_turn_input(self):
        """编排器单源 helper 必须从轮级输入取意图（build_system_prompt 路径）。"""
        from neurova.context.orchestrator import ContextOrchestrator
        from neurova.core.turn_context import set_turn_user_input

        orch = ContextOrchestrator.__new__(ContextOrchestrator)
        set_turn_user_input("帮我搭一个亚马逊广告监控与调优工作流")
        try:
            section = orch._product_capability_section()
        finally:
            set_turn_user_input(None)
        assert "无限画布工作流" in section

    def test_hidden_canvas_tool_mentions_carry_search_hint(self):
        """能力段提到的画布工具若不在直连面，必须明确教模型先 tool_search。

        反例（本判据的红灯来源）：段里写了「canvas_apply_batch（或
        canvas_add_node / canvas_connect / canvas_set_config）」，但这三个
        逐节点工具并不在直连清单里——模型直接调用会得到未知工具，反而
        把画布路径打断。
        """
        section = workflowCapabilitySection("帮我搭一个工作流")
        mentioned_canvas = set(re.findall(
            r"(?<![\w.])(canvas_[a-z0-9_]+)(?![\w])", section
        ))
        hidden = mentioned_canvas - set(workflowCanvasDirectTools())
        if hidden:
            assert "tool_search" in section, (
                f"能力段提到隐藏画布工具 {sorted(hidden)} 却未教模型先 tool_search"
            )
