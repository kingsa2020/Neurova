"""产品能力宣告段：让模型知道「本仓内置无限画布工作流」。

根因（2026-12-15）：普通聊天里 `canvas_*` / `workflow_*` / `schedule_task`
被 tool_search 目录压缩隐藏，系统提示又没有产品能力段。模型遇到
「设计一个工作流」时只看到 `web_search` / `run_code` / `file_write`，
于是产出独立 Python 包，而不走本仓无限画布——凯的亚马逊广告需求即此形态
（`data/agent/3/kai/sessions/session_e68005f2_2026-12-14.json`）。

本模块是能力宣告与意图识别的**单一事实源**：
- 系统提示段（`workflowCapabilitySection`）：双路径共用，见
  `neurova/context/processor_pipeline.py` 与 `orchestrator_prompt.py`；
- 工具直连面扩展（`workflowCanvasDirectTools`）：工作流意图回合把画布/定时
  工具提升为直连，见 `neurova/context/orchestrator_tools.py`。

边界：本模块只负责「把能力摆到模型面前」，不执行画布、不写工作流，也不
替用户拍板；是否需要画布仍由模型按用户目标判断。
"""
from __future__ import annotations

import re
from typing import Optional, Tuple

__all__ = [
    "detectWorkflowIntent",
    "workflowCapabilitySection",
    "workflowCanvasDirectTools",
]

#: 强意图词：出现即认定用户在谈本仓工作流/画布。
_STRONG_INTENT = re.compile(
    r"(工作流|画布|流程编排|编排|定时任务|自动化流程|流程自动化"
    r"|\bworkflow\b|\bcanvas\b)",
    re.IGNORECASE,
)

#: 弱意图：只有「动作动词 + 流程」或「平台 + 自动化/监控/调优 + 流程」
#: 同时出现才算——避免把「这个流程怎么走」这类普通问句也当成搭工作流。
_WEAK_INTENT = re.compile(
    r"((搭|搭建|设计|构建|创建|做|实现|开发|自动化|编排|监控|调优)"
    r"[^。！？\n]{0,16}流程)"
    r"|(流程[^。！？\n]{0,12}(搭建|设计|构建|创建|自动化|编排|监控|调优))"
    r"|((广告|店铺|电商|listing)[^。！？\n]{0,16}"
    r"(自动化|监控|调优|投放)[^。！？\n]{0,10}(流程|系统|任务))",
    re.IGNORECASE,
)

#: 工作流意图回合提升为直连的工具名。
#: 只收「从零搭一张画布并让它跑起来」所需的最小集；逐节点 add/connect 等
#: 仍留在隐藏目录，模型需要时经 tool_search 取（`canvas_apply_batch` 已覆盖
#: 批量建图）。`schedule_task` 是 7×24 运行入口，必须直连。
_WORKFLOW_CANVAS_DIRECT_TOOLS: Tuple[str, ...] = (
    "canvas_list_nodes",
    "node_schema",
    "canvas_create",
    "canvas_apply_batch",
    "canvas_read",
    "canvas_run",
    "sync_nodes",
    "schedule_task",
)


def detectWorkflowIntent(text: Optional[str]) -> bool:
    """判断本轮用户输入是否在谈「搭/设计本仓工作流」。

    只做词面识别，不做语义模型调用：宁可少命中（漏了能力段也只是回到旧行为）
    也不要把普通流程问答误判成搭建请求。
    """
    value = str(text or "").strip()
    if not value:
        return False
    return bool(_STRONG_INTENT.search(value) or _WEAK_INTENT.search(value))


def workflowCanvasDirectTools() -> Tuple[str, ...]:
    """工作流意图回合要提升为直连的画布/定时工具名（稳定顺序）。"""
    return _WORKFLOW_CANVAS_DIRECT_TOOLS


def workflowCapabilitySection(text: Optional[str] = "") -> str:
    """构造「无限画布工作流」能力段；非工作流意图返回空串（零注入）。

    文本里的直连工具名必须来自 `workflowCanvasDirectTools()`；不在直连面的
    逐节点工具必须明确教模型先 `tool_search`——否则模型会照着段里的字面量
    直接调用而拿到"未知工具"，反而把画布路径打断。测试
    `tests/unit/context/test_product_capability.py` 逐名核对。
    """
    if not detectWorkflowIntent(text):
        return ""
    return (
        "## 本产品能力：无限画布工作流\n"
        "本仓内置「无限画布工作流」（Neurflow）：画布是可编辑形态，工作流定义是"
        "执行内核；节点库含工具/技能/MCP/LLM/条件/循环/审批/电商等节点，电商节点"
        "已覆盖 Amazon 店铺授权、广告监控、广告策略与广告投放（真实写入需 "
        "profileId 与 NEUROVA_AMAZON_ADS_CLIENT_ID/"
        "NEUROVA_AMAZON_ADS_CLIENT_SECRET，写操作受预算/出价闸门与审计约束）。\n"
        "画布可定时执行：`schedule_task` 支持画布 ID + cron/间隔，到点按"
        "当时画布版本编译运行。\n"
        "用户要求「设计/搭建/做一个工作流、自动化流程、画布、24 小时监控/定时"
        "任务」时，优先在画布上落地，不要只交付独立 Python/文档：\n"
        "1. 用 `canvas_list_nodes` / `node_schema` 查现有节点，能复用就复用；\n"
        "2. 用 `canvas_create` 建画布，用 `canvas_apply_batch` 批量搭节点与"
        "连线；需要逐条操作时先用 `tool_search` 检索 `canvas_add_node` / "
        "`canvas_connect` / `canvas_set_config`；\n"
        "3. 用 `canvas_run` 验证跑通；需要周期执行时用 `schedule_task` 绑定"
        "画布 ID；\n"
        "4. 现有节点表达不了的核心逻辑，放进 `tool:run_code` 节点或自定义节点"
        "（自定义节点只在 `/build` 构建会话内经审批可用），不要另起一套脱离"
        "画布的运行时；\n"
        "5. 目标/凭据/节点不明确时，提示用户在聊天里输入 `/build` 进入构建就绪"
        "门（问答 → 批准 → 搭建）。\n"
        "只有用户明确要求「独立程序/代码库/离线部署」时，才交付文件代码，并在"
        "交付说明里写明为什么不用画布。"
    )
