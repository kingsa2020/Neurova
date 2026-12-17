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
SUITE_ID = "memory-distill-v1"
SOURCE = {"kind": "review", "ref": "2026-12-17-p0-3-conflict-merge"}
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
    ]


def registerMemoryDistillCases() -> None:
    existing = {case.case_id for case in listEvalCases()}
    for case in buildMemoryDistillCases():
        if case.case_id not in existing:
            registerEvalCase(case)


registerMemoryDistillCases()
