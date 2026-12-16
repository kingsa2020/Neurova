# -*- coding: utf-8 -*-
"""CQ 驱动 TBox 扩展 prompt 的 EvalCase（模型可见文本「先 case 后修」）。

subject 对应 `neurova.knowledge.ontology.cq_extension.CQ_EXTENSION_PROMPT_TEMPLATE`
的输出契约：严格 JSON `{"candidates": [...]}`，每项含 type +（termId|ruleId）+
rationale；旧文本（空/非 JSON）必须 FAIL，新文本严格结构必须 PASS。
不调模型（判据单测）；真实模型效果手动评测另行记录成本。
"""

from __future__ import annotations

import json
from typing import List

from neurova.benchmark.suite_eval import (
    EvalCase,
    assertCaseRedGreen,
    listEvalCases,
    registerEvalCase,
)

SUBJECT_V1 = "knowledge.ontology.cq_extension_prompt_v1"
SUITE_ID = "ontology-extension-v1"
SOURCE = {"kind": "review", "ref": "2026-12-16-reference-aj-aj4"}
COST_HINT = {"model": "deterministic", "est_tokens": 0}


def _check(answer: str):
    try:
        data = json.loads(answer)
    except (TypeError, ValueError):
        return False, 0.0, {"reason": "not_json"}
    candidates = data.get("candidates") if isinstance(data, dict) else None
    if not isinstance(candidates, list) or not candidates:
        return False, 0.0, {"reason": "no_candidates"}
    for candidate in candidates:
        if not isinstance(candidate, dict):
            return False, 0.0, {"reason": "candidate_not_object"}
        ctype = str(candidate.get("type") or "")
        if ctype == "term":
            if not str(candidate.get("termId") or "").strip() \
                    or candidate.get("kind") not in ("concept", "relation"):
                return False, 0.0, {"reason": "bad_term_candidate"}
        elif ctype == "rule":
            if not str(candidate.get("ruleId") or "").strip() \
                    or not str(candidate.get("headPredicate") or "").strip() \
                    or not isinstance(candidate.get("body"), list) \
                    or not candidate.get("body"):
                return False, 0.0, {"reason": "bad_rule_candidate"}
        else:
            return False, 0.0, {"reason": "unknown_type"}
        if not str(candidate.get("rationale") or "").strip():
            return False, 0.0, {"reason": "missing_rationale"}
    return True, 1.0, {"candidateCount": len(candidates)}


def buildCqExtensionCases() -> List[EvalCase]:
    prompt = (
        "能力问题（CQ）：哪些订单当前被归为高风险订单？\n"
        "已有本体最小片段：[{\"elementType\": \"term\", \"elementId\": \"order\"}]")
    return [EvalCase(
        case_id="ontology-cq-extension-v1-001", suite_id=SUITE_ID,
        prompt=prompt, check=_check, subject_id=SUBJECT_V1,
        source=dict(SOURCE), cost_hint=dict(COST_HINT))]


def registerCases() -> None:
    existing = {case.case_id for case in listEvalCases()}
    for case in buildCqExtensionCases():
        if case.case_id not in existing:
            registerEvalCase(case)


__all__ = ["SUBJECT_V1", "SUITE_ID", "buildCqExtensionCases", "registerCases",
           "assertCaseRedGreen"]
