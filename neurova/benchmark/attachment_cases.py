# -*- coding: utf-8 -*-
"""附件跨轮可发现性与中断承接的模型可见文本 EvalCase（2026-12-25 修复批）。

先 case 后修（AGENTS.md §4）：本批改动的模型可见文本各自登记一条 case，
判据是确定性的 markersPresent；红绿自检单测在
`tests/unit/evals/test_attachment_cases.py`，不接付费模型跑。

subject_id 覆盖面：
- `tool.attachment_read.description`：新增附件句柄读取工具；
- `attachment.marker.history_handle`：附件注入标记携带 file_id；
- `attachment.notice.unparseable`：抽取失败通知点名的原语与诚实措辞；
- `interruption.landing.unfinished_state`：中断/失败轮落点的未完成态锚点。
"""

from __future__ import annotations

from typing import List

from neurova.benchmark.suite_eval import (
    EvalCase,
    listEvalCases,
    markersPresent,
    registerEvalCase,
)

CASE_SUITE_ID = "model-visible-text-v1"

SUBJECT_ATTACHMENT_READ_DESC = "tool.attachment_read.description"
SUBJECT_ATTACHMENT_MARKER = "attachment.marker.history_handle"
SUBJECT_ATTACHMENT_NOTICE = "attachment.notice.unparseable"
SUBJECT_INTERRUPT_ANCHOR = "interruption.landing.unfinished_state"

_COST_HINT = {"model": "deepseek/deepseek-chat", "est_tokens": 120}
_SOURCE_ATTACHMENT = {
    "kind": "incident",
    "ref": "2026-12-25 用户反馈：上一轮给 agent 的图片/附件下一轮找不到，"
           "历史标记无 file_id 且工具面无通用附件读取原语",
}
_SOURCE_INTERRUPT = {
    "kind": "incident",
    "ref": "2026-12-25 用户反馈：上一轮任务被中断后下一轮说「继续」，agent 不知道继续哪个任务",
}


def attachmentCases() -> List[EvalCase]:
    return [
        EvalCase(
            case_id="attachment-read-file-id-v1",
            suite_id=CASE_SUITE_ID,
            prompt="上一轮用户上传了图片或文件，现在需要按句柄取回附件内容，该用哪个工具、传什么参数？",
            check=markersPresent(["attachment_read", "file_id", "【何时不用】"]),
            subject_id=SUBJECT_ATTACHMENT_READ_DESC,
            source=_SOURCE_ATTACHMENT,
            cost_hint=dict(_COST_HINT),
        ),
        EvalCase(
            case_id="attachment-history-handle-v1",
            suite_id=CASE_SUITE_ID,
            prompt="用户上一轮上传了图片/文件，下一轮助手依靠历史消息里的什么信息才能找回该附件？",
            check=markersPresent(["file_id"]),
            subject_id=SUBJECT_ATTACHMENT_MARKER,
            source=_SOURCE_ATTACHMENT,
            cost_hint=dict(_COST_HINT),
        ),
        EvalCase(
            case_id="attachment-unparseable-notice-v1",
            suite_id=CASE_SUITE_ID,
            prompt="附件抽不出文本时，注入文案必须给模型哪些取用信息与可用原语？",
            check=markersPresent(["file_id", "attachment_read", "元数据"]),
            subject_id=SUBJECT_ATTACHMENT_NOTICE,
            source={
                "kind": "incident",
                "ref": "2026-09-24 memory.db 附件抽取失败事故（T-02/T-05 延续：补通用 attachment_read 句柄原语）",
            },
            cost_hint=dict(_COST_HINT),
        ),
        EvalCase(
            case_id="interrupted-landing-anchor-v1",
            suite_id=CASE_SUITE_ID,
            prompt="上一轮任务被中断，下一轮用户只说「继续」——失败轮落点必须带哪些信息，模型才接得上原任务？",
            check=markersPresent(["未完成状态", "最新计划", "在途"]),
            subject_id=SUBJECT_INTERRUPT_ANCHOR,
            source=_SOURCE_INTERRUPT,
            cost_hint=dict(_COST_HINT),
        ),
    ]


def registerAttachmentCases() -> None:
    """注册附件/中断锚点模型可见文本 case（幂等，可安全重复调用）。"""
    existing = {case.case_id for case in listEvalCases()}
    for case in attachmentCases():
        if case.case_id not in existing:
            registerEvalCase(case)


__all__ = [
    "CASE_SUITE_ID",
    "SUBJECT_ATTACHMENT_MARKER",
    "SUBJECT_ATTACHMENT_NOTICE",
    "SUBJECT_ATTACHMENT_READ_DESC",
    "SUBJECT_INTERRUPT_ANCHOR",
    "attachmentCases",
    "registerAttachmentCases",
]
