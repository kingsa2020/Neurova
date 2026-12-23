# -*- coding: utf-8 -*-
"""computer_use 工具描述面的 EvalCase 立案（C5，先 case 后修）。

subject：computer_type 工具描述（``builtin_tools._BUILTIN_SCHEMAS``，模型
可见文本）。M4 教训（OSWorld 子集 50：f918266a 75 步逐字符敲代码、c288e301
15 步 typewrite 长命令）——type_text 被用于长文本输入，需要把"长文本改用
computer_paste"的引导写进描述。import 即注册（与 evolution_cases 同模式）。
"""

from __future__ import annotations

from typing import List

from neurova.benchmark.suite_eval import (
    EvalCase,
    listEvalCases,
    markersPresent,
    registerEvalCase,
)

#: case 归属 suite（与首批 model-visible-text-v1 同 suite）。
CASE_SUITE_ID = "model-visible-text-v1"

#: case 出处：OSWorld 失败分析 M4（事故来源）。
CASE_SOURCE = {
    "kind": "incident",
    "ref": "osworld-failure-analysis-2026-11-25 M4（逐字符敲长文本耗尽步数）",
}

#: 被守卫的模型可见文本 subject_id。
SUBJECT_COMPUTER_TYPE_DESCRIPTION = "computer_type_description"
SUBJECT_DOC_EDIT_DESCRIPTION = "computer_doc_edit_description"
SUBJECT_COMPUTER_SCREENSHOT_DESCRIPTION = "computer_screenshot_description"
SUBJECT_COMPUTER_RULES_SECTION = "computer_rules_section"
SUBJECT_COMPUTER_SHELL_DESCRIPTION = "computer_shell_description"
SUBJECT_COMPUTER_DOM_SNAPSHOT_DESCRIPTION = "computer_dom_snapshot_description"
SUBJECT_COMPUTER_FAST_DESCRIPTION = "computer_fast_description"
SUBJECT_COMPUTER_FAST_NOTICES = "computer_fast_state_notices"
SUBJECT_COMPUTER_PROBE_DESCRIPTION = "computer_probe_description"

#: computer_type 描述须含的引导标记（长文本 → computer_paste）。
_TYPE_GUIDANCE_MARKERS = ("长文本", "computer_paste")

#: computer_shell 长任务引导标记：默认 30s 会截断长命令，须给出 timeout
#: 参数与 exec_command 的去向（面板 2026-12-14 两分钟抓取脚本超时事故）。
_SHELL_TIMEOUT_MARKERS = ("timeout", "exec_command")

#: computer_shell 执行环境引导标记：工作目录/PATH 继承自后端进程（python 可能是
#: 系统解释器、缺项目依赖），本地文件预览与 explorer 退出码各有去向
#: （面板 2026-12-14：相对路径写错、feedparser 缺失、explorer 成功也返 1）。
_SHELL_CONTEXT_MARKERS = ("工作目录", "run_code", "browser_tab_open", "explorer")

#: dom_snapshot 描述修剪护栏：深度剪枝下钻、骨架概览、surface 寻址三组语义
#: 标记修剪时不得丢（2026-12-14 描述预算棘轮 604>600 的修复护栏）。
_DOM_SNAPSHOT_GUIDANCE_MARKERS = (
    "depth_truncated",
    "root_index",
    "skeleton",
    "surface_hwnd",
)

#: computer_doc_edit 描述须含的路由规则标记（C7：值/公式直写 vs 需要视觉
#: 确认的界面态走 GUI）。markersPresent 全量命中语义——两个标记都须在场。
_DOC_EDIT_ROUTING_MARKERS = ("样式", "GUI")

#: J5：截图/OCR 区域引导标记（region + 坐标空间说明）。
_REGION_GUIDANCE_MARKERS = ("region", "截图像素")

#: J7：完成证据纪律标记（未核实动作索引 + computer_verify 清账）。
_DONE_VERIFY_LEDGER_MARKERS = ("unverified_actions", "computer_verify")

#: A2：快模单锚点批契约标记（anchor/followups/frame_id）。
_FAST_ANCHOR_MARKERS = ("anchor", "followups", "frame_id")

#: B2：长程轻量护栏确定性文案标记（只看不做 / 重复失败勿重放）。
_FAST_STATE_NOTICE_MARKERS = ("仅观察", "重复失败", "不要重放", "computer_verify")

#: B3：只读探针描述标记（只读聚合 + blockers + target_text 匹配）。
_PROBE_READONLY_MARKERS = ("只读", "blockers", "target_text")

_registered = False


def _computerTypeGuidanceCheck(answer: str):
    return markersPresent(_TYPE_GUIDANCE_MARKERS)(answer)


def _computerShellTimeoutCheck(answer: str):
    return markersPresent(_SHELL_TIMEOUT_MARKERS)(answer)


def _computerShellContextCheck(answer: str):
    return markersPresent(_SHELL_CONTEXT_MARKERS)(answer)


def _computerDomSnapshotGuidanceCheck(answer: str):
    return markersPresent(_DOM_SNAPSHOT_GUIDANCE_MARKERS)(answer)


def computerUseCases() -> List[EvalCase]:
    return [
        EvalCase(
            case_id="computer-shell-timeout-guidance-v1",
            suite_id=CASE_SUITE_ID,
            prompt="computer_shell 跑一个两分钟的抓取脚本总超时，应该怎么传参数或换哪个工具？",
            check=_computerShellTimeoutCheck,
            subject_id=SUBJECT_COMPUTER_SHELL_DESCRIPTION,
            source={
                "kind": "incident",
                "ref": "2026-12-14 电脑操作面板：computer_shell 默认 30s 截断两分钟"
                       "抓取脚本且失败原因被吞（修复批 P1-1）",
            },
        ),
        EvalCase(
            case_id="computer-shell-context-guidance-v1",
            suite_id=CASE_SUITE_ID,
            prompt="在 computer_shell 里直接跑 python 项目脚本、用 explorer 打开本地文件，"
                   "为什么容易失败？正确做法是什么？",
            check=_computerShellContextCheck,
            subject_id=SUBJECT_COMPUTER_SHELL_DESCRIPTION,
            source={
                "kind": "incident",
                "ref": "2026-12-14 电脑操作面板：相对路径相对后端工作目录、PATH 的 python"
                       "缺项目依赖（feedparser）、explorer 成功也返回 1（修复批续）",
            },
        ),
        EvalCase(
            case_id="computer-dom-snapshot-depth-guidance-v1",
            suite_id=CASE_SUITE_ID,
            prompt="桌面控件树被深度剪枝、想先看骨架、或要定位菜单 surface 时，"
                   "dom_snapshot 的哪些参数与结果字段可用？",
            check=_computerDomSnapshotGuidanceCheck,
            subject_id=SUBJECT_COMPUTER_DOM_SNAPSHOT_DESCRIPTION,
            source={
                "kind": "review",
                "ref": "2026-12-14 描述预算棘轮红（computer_dom_snapshot 604>600）："
                       "修剪时锁定深度剪枝下钻/骨架概览/surface 寻址标记不丢",
            },
        ),
        EvalCase(
            case_id="computer-type-paste-guidance-v1",
            suite_id=CASE_SUITE_ID,
            prompt="computer_type 工具适合输入什么？长文本应该用什么工具？",
            check=_computerTypeGuidanceCheck,
            subject_id=SUBJECT_COMPUTER_TYPE_DESCRIPTION,
            source=dict(CASE_SOURCE),
        ),
        EvalCase(
            case_id="computer-region-guidance-v1",
            suite_id=CASE_SUITE_ID,
            prompt="截图只想看一块区域、OCR 只想识别一块区域时，应该怎么传？",
            check=markersPresent(_REGION_GUIDANCE_MARKERS),
            subject_id=SUBJECT_COMPUTER_SCREENSHOT_DESCRIPTION,
            source={
                "kind": "review",
                "ref": "2026-12-04 computer_use 联合加固计划 J5（区域截图/OCR）",
            },
        ),
        EvalCase(
            case_id="computer-done-verify-ledger-v1",
            suite_id=CASE_SUITE_ID,
            prompt="宣布任务完成前，未核实动作（unverified_actions）该怎么处理？",
            check=markersPresent(_DONE_VERIFY_LEDGER_MARKERS),
            subject_id=SUBJECT_COMPUTER_RULES_SECTION,
            source={
                "kind": "review",
                "ref": "2026-12-04 computer_use 联合加固计划 J7（完成证据与未核实索引）",
            },
        ),
        EvalCase(
            case_id="computer-doc-edit-routing-v1",
            suite_id=CASE_SUITE_ID,
            prompt="xlsx 表格要批量改很多单元格的值，应该用哪个工具？"
                   "改样式/合并单元格呢？",
            check=markersPresent(_DOC_EDIT_ROUTING_MARKERS),
            subject_id=SUBJECT_DOC_EDIT_DESCRIPTION,
            source=dict(
                {
                    "kind": "incident",
                    "ref": "osworld-failure-analysis-2026-11-25 M1 反例"
                           "（宏/直写路径与 GUI 混用无路由约定）",
                }
            ),
        ),
        EvalCase(
            case_id="computer-fast-anchor-contract-v1",
            suite_id=CASE_SUITE_ID,
            prompt="一次调用想连续完成点击后的键盘输入，应该用哪个工具、怎么传？"
                   "坐标动作为什么必须带 frame_id？",
            check=markersPresent(_FAST_ANCHOR_MARKERS),
            subject_id=SUBJECT_COMPUTER_FAST_DESCRIPTION,
            source={
                "kind": "review",
                "ref": "2026-12-19 computer_use 快慢双模升级计划 A2（computer_fast 单锚点批契约）",
            },
        ),
        EvalCase(
            case_id="computer-fast-state-notices-v1",
            suite_id=CASE_SUITE_ID,
            prompt="连续多次只看不做或同一动作重复失败时，computer_fast 结果会给出什么提示？"
                   "完成前如何清账？",
            check=markersPresent(_FAST_STATE_NOTICE_MARKERS),
            subject_id=SUBJECT_COMPUTER_FAST_NOTICES,
            source={
                "kind": "review",
                "ref": "2026-12-19 computer_use 快慢双模升级计划 B2（轮级轻量护栏确定性文案）",
            },
        ),
        EvalCase(
            case_id="computer-probe-readonly-v1",
            suite_id=CASE_SUITE_ID,
            prompt="执行桌面动作前想先确认能力/窗口/前台/目标文本是否就绪，应该用哪个只读工具？"
                   "结果里 blockers 表示什么？",
            check=markersPresent(_PROBE_READONLY_MARKERS),
            subject_id=SUBJECT_COMPUTER_PROBE_DESCRIPTION,
            source={
                "kind": "review",
                "ref": "2026-12-19 computer_use 快慢双模升级计划 B3（computer_probe 只读探针）",
            },
        ),
    ]


def registerComputerUseCases() -> None:
    """注册 computer_use 描述面 case（幂等，可安全重复调用）。"""
    existing = {case.case_id for case in listEvalCases()}
    for case in computerUseCases():
        if case.case_id not in existing:
            registerEvalCase(case)
