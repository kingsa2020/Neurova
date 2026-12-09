# -*- coding: utf-8 -*-
"""M1/M3 模型可见文本 case-first 自检（suite memory-compilation-v1）。"""
import pytest

from neurova.benchmark import memory_compilation_cases as cases
from neurova.benchmark.suite_eval import (
    assertCaseRedGreen,
    clearEvalCases,
    listEvalCases,
    validateCaseFirst,
)


@pytest.fixture(autouse=True)
def _clearCaseRegistry():
    clearEvalCases()
    yield
    clearEvalCases()


def test_registersTwoCases():
    cases.register()
    registered = {case.case_id for case in listEvalCases(cases.CASE_SUITE_ID)}
    assert registered == {
        "memory-distill-self-containment",
        "standing-answer-synthesis",
    }


def test_subjectsCoveredByCases():
    cases.register()
    result = validateCaseFirst(
        [cases.DISTILL_SUBJECT_ID, cases.STANDING_SUBJECT_ID],
        [cases.CASE_SUITE_ID],
    )
    assert result["missing"] == []
    assert result["covered"] == sorted(
        [cases.DISTILL_SUBJECT_ID, cases.STANDING_SUBJECT_ID]
    )


def test_distillCaseRedGreen():
    cases.register()
    assertCaseRedGreen(
        cases.DISTILL_CASE,
        lambda _prompt: "他很喜欢这个方案",
        lambda _prompt: "张三喜欢方案X",
    )


def test_standingCaseRedGreen():
    cases.register()
    assertCaseRedGreen(
        cases.STANDING_CASE,
        lambda _prompt: "偏好：用户喜欢深色主题；偏好：用户喜欢深色模式",
        lambda _prompt: "用户偏好深色主题与深色模式。",
    )
