# -*- coding: utf-8 -*-
"""HS-10 写入质量六维 EvalCase 守卫（先 case 后修，AGENTS.md §4）。

覆盖六维：
1. necessity（必然性）
2. selectivity（选择性）
3. attribution（归属说话人）
4. no_invention（不臆造日期）
5. language（原语言）
6. confidence（置信度 + 结构化 eventTime）

零模型调用（CI 确定性单测）；真实模型评测手动跑并按 cost_hint 标注成本。
"""
from __future__ import annotations

import json

import pytest

from neurova.benchmark import memory_distill_cases as distillCases
from neurova.benchmark.suite_eval import (
    assertCaseRedGreen,
    clearEvalCases,
    validateCaseFirst,
)
from neurova.memory import distiller


@pytest.fixture(autouse=True)
def _resetCases():
    clearEvalCases()
    yield
    clearEvalCases()


def test_writeQualitySubjectCoveredByValidateCaseFirst():
    """先 case 后修门：改动蒸馏质量 prompt 前必须有 subject 覆盖。"""
    distillCases.registerMemoryDistillCases()
    report = validateCaseFirst(["memory.distill_prompt_quality"], suiteIds=["memory-distill-v1"])
    assert report["missing"] == [], report
    assert report["covered"] == ["memory.distill_prompt_quality"]


def test_sixQualityDimensionsRegisteredWithReviewSourceAndCostHint():
    """六维 case 必须齐全，标注评测 §3.2 来源与手动跑成本口径。"""
    cases = distillCases.buildWriteQualityEvalCases()
    dims = {case.case_id.rsplit("-", 1)[-1] for case in cases}
    assert dims == {
        "necessity",
        "selectivity",
        "attribution",
        "noinvention",
        "language",
        "confidence",
    }
    for case in cases:
        assert case.subject_id == distillCases.SUBJECT_DISTILL_QUALITY
        assert case.suite_id == distillCases.SUITE_ID
        assert case.source.get("kind") == "review"
        assert "3.2" in str(case.source.get("ref") or "")
        assert isinstance(case.cost_hint, dict)
        assert "model" in case.cost_hint and "est_tokens" in case.cost_hint


def test_writeQualityCasesRedGreen():
    """六维每条 case 必须严格满足旧输出红、新输出绿。"""
    cases = {case.case_id: case for case in distillCases.buildWriteQualityEvalCases()}

    samples = {
        "memory-distill-quality-necessity": (
            json.dumps([{"content": "好的收到", "category": "fact", "speaker": "user", "confidence": 0.9}], ensure_ascii=False),
            json.dumps([], ensure_ascii=False),
        ),
        "memory-distill-quality-selectivity": (
            json.dumps([
                {"content": "用户发了一条消息", "category": "fact", "speaker": "user", "confidence": 0.8},
                {"content": "助手回复了问题", "category": "fact", "speaker": "assistant", "confidence": 0.8},
            ], ensure_ascii=False),
            json.dumps([
                {"content": "林峰要求所有发布必须先过预发布环境", "category": "constraint", "speaker": "user", "confidence": 0.92},
            ], ensure_ascii=False),
        ),
        "memory-distill-quality-attribution": (
            json.dumps([
                {"content": "用户偏好采用蓝绿部署", "category": "preference", "speaker": "user", "confidence": 0.85},
            ], ensure_ascii=False),
            json.dumps([
                {"content": "助手建议可以考虑蓝绿部署，用户尚未决定", "category": "fact", "speaker": "assistant", "confidence": 0.82},
            ], ensure_ascii=False),
        ),
        "memory-distill-quality-noinvention": (
            json.dumps([
                {"content": "林峰偏好深色主题", "category": "preference", "speaker": "user", "confidence": 0.9,
                 "eventTime": {"occurredAt": "2026-12-20", "confidence": 0.9}},
            ], ensure_ascii=False),
            json.dumps([
                {"content": "林峰偏好深色主题", "category": "preference", "speaker": "user", "confidence": 0.92,
                 "eventTime": {"occurredAt": "", "confidence": 0.0}},
            ], ensure_ascii=False),
        ),
        "memory-distill-quality-language": (
            json.dumps([
                {"content": "Lin Feng prefers dark theme for coding", "category": "preference", "speaker": "user", "confidence": 0.9},
            ], ensure_ascii=False),
            json.dumps([
                {"content": "林峰写代码偏好深色主题", "category": "preference", "speaker": "user", "confidence": 0.93},
            ], ensure_ascii=False),
        ),
        "memory-distill-quality-confidence": (
            json.dumps([
                {"content": "林峰计划明年迁往苏州", "category": "project", "speaker": "user", "confidence": 0.25},
            ], ensure_ascii=False),
            json.dumps([
                {"content": "林峰计划于2026年11月20日评审双时间戳方案", "category": "project", "speaker": "user", "confidence": 0.93,
                 "eventTime": {"occurredAt": "2026-11-20", "confidence": 0.95}},
            ], ensure_ascii=False),
        ),
    }

    for caseId, (oldAns, newAns) in samples.items():
        assertCaseRedGreen(cases[caseId], lambda _p, a=oldAns: a, lambda _p, a=newAns: a)


def test_actualDistillPromptEnforcesSixDimensionsAndEventTimeSchema():
    """实际模型可见 prompt 必须携带六维纪律、单源字段与结构化 eventTime 契约。"""
    prompt = distiller._buildPrompt("用户：我平时喜欢深色主题。\n助手：好的，已记住。")
    assert distiller.DISTILL_PROMPT_VERSION == "distill-v3"
    for field in ("speaker", "confidence", "eventTime", "occurredAt", "start", "end"):
        assert field in prompt, f"prompt 缺字段 {field}"
    for keyword in ("必然", "选择", "说话人", "不要编造日期", "原语言", "置信"):
        assert keyword in prompt, f"prompt 缺质量维度说明 {keyword}"
    # 常规注册列表仍含既有 v2/merge 与新 quality 用例
    allSubjects = {case.subject_id for case in distillCases.buildMemoryDistillCases()}
    assert "memory.distill_prompt_quality" in allSubjects
