# -*- coding: utf-8 -*-
"""P0-3 模型可见文本先 case 后修守卫：蒸馏 v2 / 合并 v1。"""

from __future__ import annotations

import json

from neurova.benchmark.memory_distill_cases import (
    SUBJECT_DISTILL_V2,
    SUBJECT_MERGE_V1,
    buildMemoryDistillCases,
    registerMemoryDistillCases,
)
from neurova.benchmark.suite_eval import assertCaseRedGreen, validateCaseFirst
from neurova.memory import distiller
from neurova.memory.conflict_merge import buildConflictMergePrompt


def testCasesRegisteredAndCoverBothSubjects():
    registerMemoryDistillCases()  # 其他 eval 测试可能清空全局注册表，按需幂等补登
    report = validateCaseFirst([SUBJECT_DISTILL_V2, SUBJECT_MERGE_V1], suiteIds=["memory-distill-v1"])
    assert report["missing"] == [], report


def testDistillV2CaseRedGreen():
    case = next(c for c in buildMemoryDistillCases() if c.subject_id == SUBJECT_DISTILL_V2)
    oldAnswer = json.dumps([{"content": "项目约定先读档", "category": "fact",
                             "memory_type": "semantic", "entities": ["项目"]}], ensure_ascii=False)
    newAnswer = json.dumps([{"content": "项目约定先读档", "category": "experience",
                             "memory_type": "semantic", "subtype": "work_fact",
                             "entities": ["项目"]}], ensure_ascii=False)
    assertCaseRedGreen(case, lambda _p: oldAnswer, lambda _p: newAnswer)


def testMergeV1CaseRedGreen():
    case = next(c for c in buildMemoryDistillCases() if c.subject_id == SUBJECT_MERGE_V1)
    oldAnswer = json.dumps([{"index": 0, "action": "update"}], ensure_ascii=False)
    newAnswer = json.dumps([{
        "index": 0, "action": "update", "target_ids": ["m1"],
        "content": "合并后内容", "category": "fact", "memory_type": "semantic",
    }], ensure_ascii=False)
    assertCaseRedGreen(case, lambda _p: oldAnswer, lambda _p: newAnswer)


def testActualPromptTextsCarryGuardMarkers():
    distillPrompt = distiller._buildPrompt("用户：项目约定先读档再开工\n助手：收到")
    assert "subtype" in distillPrompt
    mergePrompt = buildConflictMergePrompt(
        [{"content": "新事实", "category": "fact", "memory_type": "semantic"}],
        [{"id": "m1", "content": "旧事实", "occurred_at": "2026-01-01"}],
    )
    assert "subtype" in mergePrompt and "target_ids" in mergePrompt
