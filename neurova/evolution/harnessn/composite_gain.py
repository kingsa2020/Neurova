# -*- coding: utf-8 -*-
"""P6-3 复合增益观测面（六指标族，缺证据如实 unmeasured）。

只聚合**已有读数**，不重算也不造数：
1. 候选存活率：世代终局 deployed / (deployed+rejected+rolledBack)；
2. 门禁一次通过率：overall passed 且无窄化重试键（``.preNarrow``）；
3. 单位预算增益：账本不带逐代增益/成本 → unmeasured（由 ROI 读面呈报）；
4. 改进器 Γ：消费配对探针 score（unevidenced 原样透传）；
5. 可演化面覆盖率：covered/expected（coverageReadout 单源）；
6. 复合基线：账本不存 G2 绝对分 → unmeasured。
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

__all__ = ["compositeGainReadout"]


def _rate(numerator: int, denominator: int) -> Optional[float]:
    if denominator <= 0:
        return None
    return round(numerator / denominator, 6)


def _family(
    *, state: str, value: Any = None, evidence: Any = None, reason: str = ""
) -> Dict[str, Any]:
    return {"state": state, "value": value, "evidence": evidence, "reason": reason}


def compositeGainReadout(
    *,
    generations: Iterable[Any],
    budget: Optional[Dict[str, Any]] = None,
    improverProbe: Optional[Dict[str, Any]] = None,
    coverage: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """六指标族复合增益读数（纯函数；缺失一律 unmeasured，不冒充 0）。"""
    gens: List[Any] = list(generations or [])

    terminal = [
        gen for gen in gens
        if str(getattr(gen, "status", "")) in ("deployed", "rejected", "rolled_back")
    ]
    deployed = sum(1 for gen in terminal if str(getattr(gen, "status", "")) == "deployed")
    survival = _rate(deployed, len(terminal))
    survivalFamily = (
        _family(
            state="measured",
            value=survival,
            evidence={"deployed": deployed, "terminal": len(terminal)},
        )
        if survival is not None
        else _family(state="unmeasured", reason="尚无终局世代（deployed/rejected/rolled_back）")
    )

    gateJudged = []
    firstPass = 0
    for gen in gens:
        verdicts = getattr(gen, "verdicts", {}) or {}
        overall = verdicts.get("overall")
        if overall is None:
            continue
        gateJudged.append(gen)
        passed = str(getattr(overall, "state", "")) == "passed"
        retried = any(".preNarrow" in str(key) for key in verdicts)
        if passed and not retried:
            firstPass += 1
    firstPassRate = _rate(firstPass, len(gateJudged))
    firstPassFamily = (
        _family(
            state="measured",
            value=firstPassRate,
            evidence={"first_pass": firstPass, "gate_judged": len(gateJudged)},
        )
        if firstPassRate is not None
        else _family(state="unmeasured", reason="尚无门禁 overall 结论")
    )

    gamma = (improverProbe or {}).get("score")
    gammaState = str((improverProbe or {}).get("state") or "")
    if isinstance(gamma, (int, float)):
        gammaFamily = _family(
            state="measured", value=float(gamma), evidence=dict(improverProbe or {})
        )
    else:
        gammaFamily = _family(
            state="unmeasured" if gammaState != "passed" else "unmeasured",
            reason=str((improverProbe or {}).get("reason") or "配对探针无数值读数"),
        )

    covered = list((coverage or {}).get("covered") or [])
    expected = list((coverage or {}).get("expected") or [])
    coverageRate = _rate(len(covered), len(expected))
    coverageFamily = (
        _family(
            state="measured",
            value=coverageRate,
            evidence={"covered": covered, "expected": expected},
        )
        if coverageRate is not None
        else _family(state="unmeasured", reason="无覆盖矩阵读数")
    )

    budgetTokens = 0
    budgetGain = 0.0
    evidencedGain = 0
    for gen in gens:
        telemetry = getattr(gen, "telemetry", None) or {}
        if isinstance(telemetry, dict):
            tokens = telemetry.get("tokenDelta")
            if isinstance(tokens, (int, float)) and tokens > 0:
                budgetTokens += int(tokens)
            gain_value = telemetry.get("gain")
            if telemetry.get("gainEvidenced") and isinstance(gain_value, (int, float)):
                budgetGain += float(gain_value)
                evidencedGain += 1
    if evidencedGain and budgetTokens > 0:
        unitBudgetGain = _family(
            state="measured",
            value=round(budgetGain / (budgetTokens / 1000.0), 6),
            evidence={
                "gain": round(budgetGain, 6),
                "tokens": budgetTokens,
                "generations": evidencedGain,
            },
        )
    else:
        unitBudgetGain = _family(
            state="unmeasured",
            reason="无带增益证据且带 token 遥测的世代",
            evidence={"budget": dict(budget or {})},
        )

    return {
        "candidate_survival": survivalFamily,
        "gate_first_pass": firstPassFamily,
        "unit_budget_gain": unitBudgetGain,
        "improver_gamma": gammaFamily,
        "evolution_coverage": coverageFamily,
        "composite_baseline": _family(
            state="unmeasured",
            reason="世代账本不存 G2 绝对分；复合基线需在评测面单独落账",
        ),
    }
