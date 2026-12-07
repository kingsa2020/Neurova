# -*- coding: utf-8 -*-
"""图谱抽取 prompt 的角色字段案例（模型可见文本「先 case 后修」）。

subject 与 graph_bridge 的两套提示词模板一一对应；案例口径是**输出契约**：
每个实体必须带 role ∈ {actor, location, other}，且至少一个 actor。
不调模型（判据单测），真实模型效果由手动评测另行记录成本。
"""

from __future__ import annotations

import json
from typing import Dict, List

from neurova.benchmark.suite_eval import EvalCase, listEvalCases, registerEvalCase

SUBJECT_V1 = "knowledge.graph_extraction.prompt_v1"
SUBJECT_V2 = "knowledge.graph_extraction.prompt_v2"
SUITE_ID = "graph-extraction-v1"
SOURCE = {"kind": "review", "ref": "2026-12-06-d24-semantic-participant-precision"}
COST_HINT = {"model": "deterministic", "est_tokens": 0}

_SAMPLE = ("2026-12-05 Alice met the bank manager at the hall and read a book. "
           "Alice felt a little irritated.")


def _check(answer: str):
    try:
        rows = json.loads(answer)
    except (TypeError, ValueError):
        return False, 0.0, {"reason": "not_json"}
    entities = rows.get("entities") if isinstance(rows, dict) else None
    if not isinstance(entities, list) or not entities:
        return False, 0.0, {"reason": "no_entities"}
    passed = all(
        isinstance(e, dict) and e.get("role") in ("actor", "location", "other")
        for e in entities
    ) and any(e.get("role") == "actor" for e in entities)
    return passed, 1.0 if passed else 0.0, {"entities": entities}


def buildGraphExtractionRoleCases() -> List[EvalCase]:
    return [
        EvalCase(
            case_id="graph-role-v1-001", suite_id=SUITE_ID, prompt=_SAMPLE,
            check=_check, subject_id=SUBJECT_V1, source=dict(SOURCE),
            cost_hint=dict(COST_HINT)),
        EvalCase(
            case_id="graph-role-v2-001", suite_id=SUITE_ID, prompt=_SAMPLE,
            check=_check, subject_id=SUBJECT_V2, source=dict(SOURCE),
            cost_hint=dict(COST_HINT)),
    ]


def registerGraphExtractionRoleCases() -> None:
    existing = {case.case_id for case in listEvalCases()}
    for case in buildGraphExtractionRoleCases():
        if case.case_id not in existing:
            registerEvalCase(case)
