# -*- coding: utf-8 -*-
"""P0-3 蒸馏/合并 prompt 的模型可见文本 EvalCase（先 case 后修）。

对应 subject：
- `memory.distill_prompt_v2`：抽取出 work_* 子类型（映射既有闭集），输出带 subtype；
- `memory.distill_merge_prompt_v1`：批量冲突合并裁决输出 action/target_ids/content。
不调模型（判据单测）；真实模型效果手动评测并另记成本。
"""

from __future__ import annotations

import json
from typing import Dict, List

from neurova.benchmark.suite_eval import EvalCase, listEvalCases, registerEvalCase

SUBJECT_DISTILL_V2 = "memory.distill_prompt_v2"
SUBJECT_MERGE_V1 = "memory.distill_merge_prompt_v1"
SUBJECT_DISTILL_QUALITY = "memory.distill_prompt_quality"
SUITE_ID = "memory-distill-v1"
SOURCE = {"kind": "review", "ref": "2026-12-17-p0-3-conflict-merge"}
QUALITY_SOURCE = {
    "kind": "review",
    "ref": "docs/08-research/reference_ag_vs_neurova_memory_system_evaluation_2026-12-19.md#3.2",
}
COST_HINT = {"model": "deterministic", "est_tokens": 0}


def _checkDistillV2(answer: str):
    try:
        rows = json.loads(answer)
    except (TypeError, ValueError):
        return False, 0.0, {"reason": "not_json"}
    if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
        return False, 0.0, {"reason": "empty"}
    first = rows[0]
    passed = (
        "subtype" in first
        and bool(first.get("content"))
        and isinstance(first.get("entities", []), list)
    )
    return passed, 1.0 if passed else 0.0, {"subtype": first.get("subtype")}


def _checkMergeV1(answer: str):
    try:
        rows = json.loads(answer)
    except (TypeError, ValueError):
        return False, 0.0, {"reason": "not_json"}
    if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
        return False, 0.0, {"reason": "empty"}
    first = rows[0]
    passed = (
        first.get("action") in ("store", "skip", "merge", "update")
        and isinstance(first.get("target_ids"), list)
        and bool(str(first.get("content") or "").strip())
    )
    return passed, 1.0 if passed else 0.0, {"action": first.get("action")}


def _loadJsonList(answer: str):
    try:
        rows = json.loads(answer)
    except (TypeError, ValueError):
        return None
    return rows if isinstance(rows, list) else None


def _checkQualityNecessity(answer: str):
    rows = _loadJsonList(answer)
    if rows is None:
        return False, 0.0, {"reason": "not_json"}
    passed = len(rows) == 0
    return passed, 1.0 if passed else 0.0, {"count": len(rows)}


def _checkQualitySelectivity(answer: str):
    rows = _loadJsonList(answer)
    if rows is None or not rows:
        return False, 0.0, {"reason": "empty"}
    contents = [str(row.get("content") or "") for row in rows if isinstance(row, dict)]
    passed = (
        len(rows) == 1
        and "预发布环境" in contents[0]
        and not any("发了一条消息" in c or "回复了问题" in c for c in contents)
    )
    return passed, 1.0 if passed else 0.0, {"contents": contents}


def _checkQualityAttribution(answer: str):
    rows = _loadJsonList(answer)
    if rows is None or not rows or not isinstance(rows[0], dict):
        return False, 0.0, {"reason": "empty"}
    first = rows[0]
    passed = (
        first.get("speaker") == "assistant"
        and str(first.get("category") or "") != "preference"
        and "建议" in str(first.get("content") or "")
    )
    return passed, 1.0 if passed else 0.0, {"speaker": first.get("speaker"), "category": first.get("category")}


def _checkQualityNoInvention(answer: str):
    rows = _loadJsonList(answer)
    if rows is None or not rows or not isinstance(rows[0], dict):
        return False, 0.0, {"reason": "empty"}
    first = rows[0]
    eventTime = first.get("eventTime") if isinstance(first.get("eventTime"), dict) else {}
    occurredAt = str(eventTime.get("occurredAt") or "").strip()
    conf = float(eventTime.get("confidence") or 0.0)
    passed = not occurredAt and conf == 0.0
    return passed, 1.0 if passed else 0.0, {"occurredAt": occurredAt, "confidence": conf}


def _checkQualityLanguage(answer: str):
    rows = _loadJsonList(answer)
    if rows is None or not rows or not isinstance(rows[0], dict):
        return False, 0.0, {"reason": "empty"}
    content = str(rows[0].get("content") or "")
    hasCjk = any("\u4e00" <= ch <= "\u9fff" for ch in content)
    hasLatin = any("A" <= ch <= "Z" or "a" <= ch <= "z" for ch in content)
    passed = hasCjk and not hasLatin and "深色主题" in content
    return passed, 1.0 if passed else 0.0, {"content": content}


def _checkQualityConfidence(answer: str):
    rows = _loadJsonList(answer)
    if rows is None or not rows or not isinstance(rows[0], dict):
        return False, 0.0, {"reason": "empty"}
    first = rows[0]
    try:
        conf = float(first.get("confidence"))
    except (TypeError, ValueError):
        return False, 0.0, {"reason": "bad_confidence"}
    eventTime = first.get("eventTime") if isinstance(first.get("eventTime"), dict) else {}
    try:
        evConf = float(eventTime.get("confidence"))
    except (TypeError, ValueError):
        evConf = -1.0
    passed = (
        0.7 <= conf <= 1.0
        and str(eventTime.get("occurredAt") or "").startswith("2026-11-20")
        and 0.7 <= evConf <= 1.0
    )
    return passed, 1.0 if passed else 0.0, {"confidence": conf, "eventTime": eventTime}


def buildWriteQualityEvalCases() -> List[EvalCase]:
    """HS-10 写入质量六维 EvalCase（必然性/选择性/归属说话人/不臆造日期/原语言/置信度）。"""
    return [
        EvalCase(
            case_id="memory-distill-quality-necessity",
            suite_id=SUITE_ID,
            prompt="用户：好的收到。\n助手：不客气。",
            check=_checkQualityNecessity,
            subject_id=SUBJECT_DISTILL_QUALITY,
            source=dict(QUALITY_SOURCE),
            cost_hint=dict(COST_HINT),
        ),
        EvalCase(
            case_id="memory-distill-quality-selectivity",
            suite_id=SUITE_ID,
            prompt="用户：林峰要求所有发布必须先过预发布环境。\n助手：收到，已记录。",
            check=_checkQualitySelectivity,
            subject_id=SUBJECT_DISTILL_QUALITY,
            source=dict(QUALITY_SOURCE),
            cost_hint=dict(COST_HINT),
        ),
        EvalCase(
            case_id="memory-distill-quality-attribution",
            suite_id=SUITE_ID,
            prompt="用户：部署方式我还在考虑。\n助手：建议可以考虑蓝绿部署。",
            check=_checkQualityAttribution,
            subject_id=SUBJECT_DISTILL_QUALITY,
            source=dict(QUALITY_SOURCE),
            cost_hint=dict(COST_HINT),
        ),
        EvalCase(
            case_id="memory-distill-quality-noinvention",
            suite_id=SUITE_ID,
            prompt="用户：我平时喜欢深色主题。\n助手：好的。",
            check=_checkQualityNoInvention,
            subject_id=SUBJECT_DISTILL_QUALITY,
            source=dict(QUALITY_SOURCE),
            cost_hint=dict(COST_HINT),
        ),
        EvalCase(
            case_id="memory-distill-quality-language",
            suite_id=SUITE_ID,
            prompt="用户：我写代码偏好深色主题。\n助手：已记下。",
            check=_checkQualityLanguage,
            subject_id=SUBJECT_DISTILL_QUALITY,
            source=dict(QUALITY_SOURCE),
            cost_hint=dict(COST_HINT),
        ),
        EvalCase(
            case_id="memory-distill-quality-confidence",
            suite_id=SUITE_ID,
            prompt="用户：2026年11月20日评审双时间戳方案。\n助手：好的。",
            check=_checkQualityConfidence,
            subject_id=SUBJECT_DISTILL_QUALITY,
            source=dict(QUALITY_SOURCE),
            cost_hint=dict(COST_HINT),
        ),
    ]


def buildMemoryDistillCases() -> List[EvalCase]:
    return [
        EvalCase(
            case_id="memory-distill-v2-001", suite_id=SUITE_ID,
            prompt="从对话提炼自包含事实，并标注 work_* 子类型",
            check=_checkDistillV2, subject_id=SUBJECT_DISTILL_V2,
            source=dict(SOURCE), cost_hint=dict(COST_HINT),
        ),
        EvalCase(
            case_id="memory-merge-v1-001", suite_id=SUITE_ID,
            prompt="比较新候选与候选池，逐条输出 store/skip/merge/update 动作",
            check=_checkMergeV1, subject_id=SUBJECT_MERGE_V1,
            source=dict(SOURCE), cost_hint=dict(COST_HINT),
        ),
        *buildWriteQualityEvalCases(),
    ]


def registerMemoryDistillCases() -> None:
    existing = {case.case_id for case in listEvalCases()}
    for case in buildMemoryDistillCases():
        if case.case_id not in existing:
            registerEvalCase(case)


registerMemoryDistillCases()
