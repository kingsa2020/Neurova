# -*- coding: utf-8 -*-
"""图谱抽取角色字段 eval case 判据（N-04：案例注册了却零消费的执行证据）。

出处：``neurova/benchmark/graph_extraction_cases.py``（2026-12-06 D24
语义参与者精度评审）。案例口径是输出契约：每个实体必须带
role ∈ {actor, location, other}，且至少一个 actor。

钉住三件事：
1. 立案面：两条 case 已注册，subject/source/成本口径齐全；
2. 判据咬合：旧回答（无 role）必红、新回答（带 role）必绿；
3. 畸形输出（非 JSON、无实体、非法角色、无 actor）逐类必红。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from neurova.benchmark.suite_eval import (  # noqa: E402
    assertCaseRedGreen,
    clearEvalCases,
    listEvalCases,
    validateCaseFirst,
)
from neurova.benchmark.graph_extraction_cases import (  # noqa: E402
    COST_HINT,
    SOURCE,
    SUBJECT_V1,
    SUBJECT_V2,
    SUITE_ID,
    buildGraphExtractionRoleCases,
    registerGraphExtractionRoleCases,
)


@pytest.fixture(autouse=True)
def _graphExtractionCaseRegistry():
    """eval case 注册表是模块级全局：每例前清空并重装，保证互不串扰。"""
    clearEvalCases()
    registerGraphExtractionRoleCases()
    yield
    clearEvalCases()


def _caseBySubject(subjectId: str):
    matched = [case for case in listEvalCases(SUITE_ID)
               if case.subject_id == subjectId]
    assert len(matched) == 1, f"subject 案例未唯一注册: {subjectId}"
    return matched[0]


def testCasesRegisteredWithSourceAndCost():
    cases = listEvalCases(SUITE_ID)
    assert len(cases) == 2
    for case in cases:
        assert case.source == SOURCE
        assert case.source["kind"] in ("issue", "incident", "review")
        assert case.source["ref"].strip()
        assert case.prompt.strip()
        assert callable(case.check)
        assert case.cost_hint == COST_HINT, "案例须带成本口径标注"
    assert {case.subject_id for case in cases} == {SUBJECT_V1, SUBJECT_V2}


def testCaseFirstCoversBothPromptSubjects():
    report = validateCaseFirst([SUBJECT_V1, SUBJECT_V2])
    assert report["missing"] == []
    assert report["covered"] == [SUBJECT_V1, SUBJECT_V2]


def testOldAnswerWithoutRoleIsRedThenGreen():
    """旧文本（实体无 role 字段）必 FAIL；新文本（role 齐备且有 actor）必 PASS。"""
    oldAnswer = json.dumps({"entities": [
        {"label": "Alice", "type": "person"},
        {"label": "bank", "type": "place"},
    ]})
    newAnswer = json.dumps({"entities": [
        {"label": "Alice", "type": "person", "role": "actor"},
        {"label": "bank", "type": "place", "role": "location"},
        {"label": "book", "type": "object", "role": "other"},
    ]})
    for subjectId in (SUBJECT_V1, SUBJECT_V2):
        case = _caseBySubject(subjectId)
        assertCaseRedGreen(
            case,
            oldAnswerFn=lambda prompt, answer=oldAnswer: answer,
            newAnswerFn=lambda prompt, answer=newAnswer: answer,
        )


def testMalformedAnswersAreRejected():
    case = _caseBySubject(SUBJECT_V1)
    malformed = {
        "not_json": "这不是 JSON",
        "no_entities": json.dumps({"entities": []}),
        "invalid_role": json.dumps({"entities": [
            {"label": "Alice", "role": "person"},
        ]}),
        "no_actor": json.dumps({"entities": [
            {"label": "bank", "role": "location"},
        ]}),
    }
    for label, answer in malformed.items():
        passed, score, details = case.check(answer)
        assert not passed, f"{label} 不应通过: {details}"
        assert score == 0.0


def testBuilderProducesDeterministicSuiteShape():
    cases = buildGraphExtractionRoleCases()
    assert [case.case_id for case in cases] == ["graph-role-v1-001", "graph-role-v2-001"]
    assert all(case.suite_id == SUITE_ID for case in cases)
