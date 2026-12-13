# -*- coding: utf-8 -*-
"""O1 掩码事实补全：case 级指标（纯函数，无 store 依赖）。

一个 case = 一次掩码实验：
- `expected`：被掩码后仍应被规则/溯因重建出来的答案集合；
- `derived`：引擎实际重建出的答案集合；
- `missingPremise`：引擎明确报缺前提（或没有任何可推导来源）；
- `leaked`：被掩码事实仍能从输入/掩码外直接读到。

`exactRecall`/`partialRecall` 按 **case** 计：exact=期望答案全中；
partial=只中一部分。`missingPremiseRate`/`leakRate` 也按 case 计。
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Sequence


def _answers(values: Iterable[Any] | None) -> set[str]:
    return {str(value) for value in (values or ()) if str(value)}


def summarizeCompletion(cases: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """汇总一批掩码 case；空输入返回全 0，不造分母。"""
    exact = partial = missing = leaked = 0
    for case in cases:
        expected = _answers(case.get("expected"))
        derived = _answers(case.get("derived"))
        hit = expected & derived
        if expected and hit == expected:
            exact += 1
        elif hit:
            partial += 1
        if case.get("missingPremise"):
            missing += 1
        if case.get("leaked"):
            leaked += 1
    total = len(cases)

    def _rate(count: int) -> float:
        return round(count / total, 4) if total else 0.0

    return {
        "caseCount": total,
        "exactRecall": _rate(exact),
        "partialRecall": _rate(partial),
        "missingPremiseRate": _rate(missing),
        "leakRate": _rate(leaked),
    }


def reliabilityOf(runs: Sequence[Sequence[Any]]) -> float:
    """同一 case 重复运行的结果一致率（与第一次运行逐集合相等）。"""
    if not runs:
        return 0.0
    baseline = frozenset(_answers(runs[0]))
    same = sum(1 for run in runs if frozenset(_answers(run)) == baseline)
    return round(same / len(runs), 4)


def derivedClosure(store: Any, factIds: Iterable[str]) -> set[str]:
    """沿推导账本递归收集掩码事实的下游派生结论。

    掩码只排前提不够：前向链物化出的结论是独立 active 行，只排前提时
    `proveGoal` 仍可能直接命中派生行——那是泄漏，不是补全。基准必须把
    该闭包一并放进 `FactExclusion`。
    """
    seen: set[str] = set()
    stack = [str(fid) for fid in (factIds or ()) if str(fid)]
    while stack:
        premiseId = stack.pop()
        for row in store._derivationLedger.derivationsOf(premiseId):
            derivedId = str(row.get("derived_fact_id") or "")
            if derivedId and derivedId not in seen:
                seen.add(derivedId)
                stack.append(derivedId)
    return seen


__all__: List[str] = ["summarizeCompletion", "reliabilityOf", "derivedClosure"]
