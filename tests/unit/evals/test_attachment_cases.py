# -*- coding: utf-8 -*-
"""附件跨轮/中断承接模型可见文本的「先 case 后修」红绿自检。"""

from __future__ import annotations

import base64

import pytest

from neurova.benchmark.attachment_cases import (
    SUBJECT_ATTACHMENT_MARKER,
    SUBJECT_ATTACHMENT_NOTICE,
    SUBJECT_ATTACHMENT_READ_DESC,
    SUBJECT_INTERRUPT_ANCHOR,
    attachmentCases,
    registerAttachmentCases,
)
from neurova.benchmark.suite_eval import assertCaseRedGreen, clearEvalCases, validateCaseFirst

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


@pytest.fixture(autouse=True)
def _clearCaseRegistry():
    clearEvalCases()
    yield
    clearEvalCases()


def _case(subjectId: str):
    case = next(c for c in attachmentCases() if c.subject_id == subjectId)
    assert case.source.get("kind") in ("issue", "incident", "review")
    assert str(case.source.get("ref") or "").strip()
    assert case.cost_hint and case.cost_hint.get("model") and case.cost_hint.get("est_tokens")
    return case


def testCasesRegisteredAndCoverSubjects():
    registerAttachmentCases()
    registerAttachmentCases()  # 幂等
    report = validateCaseFirst([
        SUBJECT_ATTACHMENT_READ_DESC,
        SUBJECT_ATTACHMENT_MARKER,
        SUBJECT_ATTACHMENT_NOTICE,
        SUBJECT_INTERRUPT_ANCHOR,
    ])
    assert report["missing"] == [], report


def testAttachmentReadDescriptionRedGreen():
    from neurova.builtin_tools import _BUILTIN_SCHEMAS

    case = _case(SUBJECT_ATTACHMENT_READ_DESC)
    oldAnswer = (
        "当前无可用抽取原语：现有工具面没有任何原语可以按 file_id 读取这类附件。"
    )
    newAnswer = "attachment_read: " + str(_BUILTIN_SCHEMAS["attachment_read"]["description"])
    assertCaseRedGreen(case, lambda _p: oldAnswer, lambda _p: newAnswer)


def testAttachmentMarkerRedGreen():
    from neurova.agent.chat_pipeline import ChatPipeline

    case = _case(SUBJECT_ATTACHMENT_MARKER)
    oldAnswer = "这是上一轮的图片\n\n[用户上传了图片: pic.png（图片已随本轮请求附上）]"

    pipeline = object.__new__(ChatPipeline)
    pipeline._read_attachment_bytes = lambda file_id: _PNG
    newAnswer, _parts = pipeline._inject_attachments_into_input(
        "这是上一轮的图片",
        [{
            "file_id": "file_attach_1",
            "filename": "pic.png",
            "file_type": "image",
            "mime_type": "image/png",
            "size": len(_PNG),
        }],
    )
    assertCaseRedGreen(case, lambda _p: oldAnswer, lambda _p: newAnswer)


def testUnparseableNoticeRedGreen():
    from neurova.agent.chat_attachments import composeUnparseableAttachmentNotice

    case = _case(SUBJECT_ATTACHMENT_NOTICE)
    oldAnswer = (
        "[用户上传了文件 archive.zip（file），未能抽取文本内容] 原因: unsupported_format "
        "附件句柄 file_id=file_x（服务端路径不对外，取用一律凭该句柄） "
        "当前无可用抽取原语：现有工具面没有任何原语可以按 file_id 读取这类附件。"
    )
    newAnswer = composeUnparseableAttachmentNotice(
        filename="archive.zip",
        file_type="file",
        status="unsupported_format",
        file_id="file_x",
        primitive=None,
    )
    assertCaseRedGreen(case, lambda _p: oldAnswer, lambda _p: newAnswer)


def testInterruptAnchorRedGreen():
    from neurova.agent.failed_turn_landing import _renderUnfinishedAnchor
    from neurova.core import turn_context as tc

    case = _case(SUBJECT_INTERRUPT_ANCHOR)
    oldAnswer = "⚠️ 本轮被中止（未生成回复）：cancelled"

    tc.resetTurnExecutionAnchor()
    try:
        tc.set_turn_goal({"statement": "整理项目文件并产出清单"})
        tc.setTurnPlanState([{"step": "汇总清单", "status": "in_progress"}])
        tc.setTurnPendingToolCalls([
            {"tool_name": "file_read", "arguments": '{"file_path":"README.md"}'}
        ])
        newAnswer = _renderUnfinishedAnchor()
    finally:
        tc.resetTurnExecutionAnchor()
    assertCaseRedGreen(case, lambda _p: oldAnswer, lambda _p: newAnswer)
