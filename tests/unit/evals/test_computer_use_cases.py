# -*- coding: utf-8 -*-
"""computer_use 工具描述面的 eval case（C5，先 case 后修纪律的立案面）。

subject：computer_type / computer_paste 工具描述（builtin_tools.py，模型可见）。
判据为确定性标记判别（对被检文本本身判别，不调模型）。
"""

import pytest

from neurova.benchmark.suite_eval import (
    EvalCase,
    assertCaseRedGreen,
    listEvalCases,
    markersPresent,
    registerEvalCase,
)

CASE_SUITE_ID = "model-visible-text-v1"


def _typeDescriptionText() -> str:
    from neurova.builtin_tools import _BUILTIN_SCHEMAS

    return str(_BUILTIN_SCHEMAS["computer_type"].get("description") or "")


@pytest.fixture(scope="module", autouse=True)
def _registerCases():
    from neurova.benchmark.computer_use_cases import registerComputerUseCases

    registerComputerUseCases()
    yield


def _caseById(caseId: str):
    matched = [case for case in listEvalCases(CASE_SUITE_ID)
               if case.case_id == caseId]
    assert matched, f"case 未注册: {caseId}"
    return matched[0]


class TestComputerTypeGuidanceCase:
    def test_caseRegisteredWithIncidentSource(self):
        case = _caseById("computer-type-paste-guidance-v1")
        assert case.subject_id == "computer_type_description"
        assert case.source["kind"] == "incident"
        assert "osworld" in case.source["ref"].lower(), "case 须标注 OSWorld 失败分析出处"

    def test_bitesOldDescriptionThenGreenOnNew(self):
        case = _caseById("computer-type-paste-guidance-v1")
        assertCaseRedGreen(
            case,
            oldAnswerFn=lambda p: "键盘输入文本",
            newAnswerFn=lambda p: _typeDescriptionText(),
        )

    def test_bitesRealAssembledDescription(self):
        """真实 schema 文本自检：判据在真实描述上必须通过。"""
        case = _caseById("computer-type-paste-guidance-v1")
        passed, _, _ = case.check(_typeDescriptionText())
        assert passed, f"真实描述缺引导标记：{_typeDescriptionText()!r}"

    def test_pasteDescriptionKeepsLongTextGuidance(self):
        """computer_paste 侧既有引导（适合长文本）不得丢失（对账钉子）。"""
        from neurova.builtin_tools import _BUILTIN_SCHEMAS

        description = str(_BUILTIN_SCHEMAS["computer_paste"].get("description") or "")
        passed, _, _ = markersPresent(("长文本", "ctrl+v"))(description)
        assert passed, "computer_paste 描述须保留长文本/ctrl+v 引导"


class TestDocEditRoutingCase:
    """C7 脚本通道与 GUI 车道路由约定（OSWorld M1 反例教训）：表格值/公式
    批量写入走 doc_edit 直写（自动回读校验）；样式/合并/图表等需要视觉
    确认的界面态走 GUI 动作。判据对真实描述文本判别路由规则存在。"""

    def _docEditDescription(self) -> str:
        from neurova.builtin_tools import _BUILTIN_SCHEMAS

        return str(_BUILTIN_SCHEMAS["computer_doc_edit"].get("description") or "")

    def test_caseRegisteredWithReviewSource(self):
        case = _caseById("computer-doc-edit-routing-v1")
        assert case.subject_id == "computer_doc_edit_description"
        assert case.source["kind"] in ("incident", "review")

    def test_bitesOldDescriptionThenGreenOnNew(self):
        case = _caseById("computer-doc-edit-routing-v1")
        assertCaseRedGreen(
            case,
            oldAnswerFn=lambda p: "【结构化直写】对工作区内的 xlsx 文件批量写入值。",
            newAnswerFn=lambda p: self._docEditDescription(),
        )

    def test_realDescriptionCarriesRoutingRule(self):
        passed, _, details = markersPresent(("样式", "GUI"))(self._docEditDescription())
        assert passed, f"doc_edit 描述缺路由规则：{details!r}"


class TestComputerShellTimeoutCase:
    """computer_shell 长任务引导（2026-12-14 面板超时事故）：默认 30s 会截断
    两分钟抓取脚本；描述必须给出 timeout 参数与 exec_command 去向。"""

    def _shellDescription(self) -> str:
        from neurova.builtin_tools import _BUILTIN_SCHEMAS

        return str(_BUILTIN_SCHEMAS["computer_shell"].get("description") or "")

    def test_caseRegisteredWithIncidentSource(self):
        case = _caseById("computer-shell-timeout-guidance-v1")
        assert case.subject_id == "computer_shell_description"
        assert case.source["kind"] == "incident"

    def test_bitesOldDescriptionThenGreenOnNew(self):
        case = _caseById("computer-shell-timeout-guidance-v1")
        assertCaseRedGreen(
            case,
            oldAnswerFn=lambda p: (
                "【Shell 命令】在用户计算机执行 shell 命令：进程/服务、环境变量、"
                "批量文件整理、装依赖。"
            ),
            newAnswerFn=lambda p: self._shellDescription(),
        )

    def test_realDescriptionCarriesTimeoutGuidance(self):
        passed, _, details = markersPresent(("timeout", "exec_command"))(
            self._shellDescription()
        )
        assert passed, f"computer_shell 描述缺长任务引导：{details!r}"


class TestComputerShellContextCase:
    """computer_shell 执行环境引导（2026-12-14 面板续批）：cwd/PATH 继承后端、
    python 可能是系统解释器、explorer 退出码不可信；描述必须给出 run_code /
    browser_tab_open / explorer 三条去向。"""

    def _shellDescription(self) -> str:
        from neurova.builtin_tools import _BUILTIN_SCHEMAS

        return str(_BUILTIN_SCHEMAS["computer_shell"].get("description") or "")

    def test_caseRegisteredWithIncidentSource(self):
        case = _caseById("computer-shell-context-guidance-v1")
        assert case.subject_id == "computer_shell_description"
        assert case.source["kind"] == "incident"

    def test_bitesOldDescriptionThenGreenOnNew(self):
        case = _caseById("computer-shell-context-guidance-v1")
        assertCaseRedGreen(
            case,
            oldAnswerFn=lambda p: (
                "【Shell 命令】在用户计算机执行 shell 命令（Windows 经 cmd.exe /c）："
                "进程/服务、环境变量、批量文件整理、装依赖。"
            ),
            newAnswerFn=lambda p: self._shellDescription(),
        )

    def test_realDescriptionCarriesContextGuidance(self):
        passed, _, details = markersPresent(
            ("工作目录", "run_code", "browser_tab_open", "explorer")
        )(self._shellDescription())
        assert passed, f"computer_shell 描述缺执行环境引导：{details!r}"


class TestComputerDomSnapshotGuidanceCase:
    """dom_snapshot 描述修剪护栏（2026-12-14 预算棘轮 604>600）：深度剪枝下钻、
    骨架概览、surface 寻址三组语义标记在修剪后必须仍在场。"""

    def _snapshotDescription(self) -> str:
        from neurova.builtin_tools import _BUILTIN_SCHEMAS

        return str(_BUILTIN_SCHEMAS["computer_dom_snapshot"].get("description") or "")

    def test_caseRegisteredWithReviewSource(self):
        case = _caseById("computer-dom-snapshot-depth-guidance-v1")
        assert case.subject_id == "computer_dom_snapshot_description"
        assert case.source["kind"] == "review"

    def test_bitesOldDescriptionThenGreenOnNew(self):
        case = _caseById("computer-dom-snapshot-depth-guidance-v1")
        assertCaseRedGreen(
            case,
            oldAnswerFn=lambda p: "【桌面可访问性快照】枚举窗口控件树（index/名称/矩形）。",
            newAnswerFn=lambda p: self._snapshotDescription(),
        )

    def test_realDescriptionKeepsDepthAndSurfaceGuidance(self):
        passed, _, details = markersPresent(
            ("depth_truncated", "root_index", "skeleton", "surface_hwnd")
        )(self._snapshotDescription())
        assert passed, f"computer_dom_snapshot 描述缺深度/surface 引导：{details!r}"

class TestComputerFastContractCase:
    """A2：computer_fast 描述面契约（单锚点 anchor + followups + frame_id）。"""

    def _fastDescription(self) -> str:
        from neurova.builtin_tools import _BUILTIN_SCHEMAS

        return str(_BUILTIN_SCHEMAS["computer_fast"].get("description") or "")

    def test_caseRegisteredWithReviewSource(self):
        case = _caseById("computer-fast-anchor-contract-v1")
        assert case.subject_id == "computer_fast_description"
        assert case.source["kind"] in ("incident", "review")

    def test_bitesOldDescriptionThenGreenOnNew(self):
        case = _caseById("computer-fast-anchor-contract-v1")
        assertCaseRedGreen(
            case,
            oldAnswerFn=lambda p: "批量执行桌面动作",
            newAnswerFn=lambda p: self._fastDescription(),
        )

    def test_realDescriptionCarriesAnchorContract(self):
        passed, _, details = markersPresent(("anchor", "followups", "frame_id"))(
            self._fastDescription()
        )
        assert passed, f"computer_fast 描述缺单锚点契约标记：{details!r}"


class TestComputerFastStateNoticesCase:
    """B2：长程轻量护栏 next_hint 确定性文案（只看不做 / 重复失败勿重放）。"""

    def _noticesText(self) -> str:
        from neurova.computer_use import fast_batch as fb

        return f"{fb.LOOK_ONLY_NOTICE}\n{fb.REPEATED_FAILURE_NOTICE}"

    def test_caseRegisteredWithReviewSource(self):
        case = _caseById("computer-fast-state-notices-v1")
        assert case.subject_id == "computer_fast_state_notices"
        assert case.source["kind"] == "review"

    def test_bitesOldHintThenGreenOnNew(self):
        case = _caseById("computer-fast-state-notices-v1")
        assertCaseRedGreen(
            case,
            oldAnswerFn=lambda p: "已停止剩余步骤；先重新观察再决定下一步",
            newAnswerFn=lambda p: self._noticesText(),
        )

    def test_realNoticesCarryMarkers(self):
        passed, _, details = markersPresent(
            ("仅观察", "重复失败", "不要重放", "computer_verify")
        )(self._noticesText())
        assert passed, f"B2 护栏文案缺标记：{details!r}"


class TestComputerProbeReadonlyCase:
    """B3：computer_probe 只读探针描述面契约（只读 + blockers + target_text）。"""

    def _probeDescription(self) -> str:
        from neurova.builtin_tools import _BUILTIN_SCHEMAS

        return str(_BUILTIN_SCHEMAS["computer_probe"].get("description") or "")

    def test_caseRegisteredWithReviewSource(self):
        case = _caseById("computer-probe-readonly-v1")
        assert case.subject_id == "computer_probe_description"
        assert case.source["kind"] == "review"

    def test_bitesOldDescriptionThenGreenOnNew(self):
        case = _caseById("computer-probe-readonly-v1")
        assertCaseRedGreen(
            case,
            oldAnswerFn=lambda p: "聚合桌面状态",
            newAnswerFn=lambda p: self._probeDescription(),
        )

    def test_realDescriptionCarriesProbeMarkers(self):
        passed, _, details = markersPresent(("只读", "blockers", "target_text"))(
            self._probeDescription()
        )
        assert passed, f"computer_probe 描述缺只读探针标记：{details!r}"
