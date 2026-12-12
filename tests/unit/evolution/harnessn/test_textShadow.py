# -*- coding: utf-8 -*-
"""T1 文本隔离执行面判据（Harness^N 文本臂子进程影子）。

钉住：
1. 协议：stdin JSON → 隔离子进程配对评测 → 哨兵行 JSON，候选/基线同批用例；
2. 无 golden ⇒ unevaluable/no_golden_dataset，不起子进程；
3. 超时 ⇒ failed（fail-closed），不把没跑成包装成测量；
4. 隔离根：生产数据根零新增写入，子进程数据根跑完即删；
5. 预算门超限 ⇒ failed 并记 text_shadow 拒绝计数；
6. 例级回归按 ``_caseRegressionReadout`` 口径出街，未量出不冒充无回归。
"""

from __future__ import annotations

import json
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

from neurova.evolution.eval.dataset import EvalDataset, EvalExample, dataset_dir_for
from neurova.evolution.harnessn import text_shadow
from neurova.evolution.harnessn.budget import reset_shared_budget_gate


def _cases(count: int = 3):
    return [
        {
            "task_input": f"task-{index}",
            "expected_behavior": f"rubric-{index}",
            "source": "golden",
        }
        for index in range(count)
    ]


def _stubRun(**stub):
    payload = {"baselineScore": 0.3, "candidateScore": 0.7}
    payload.update(stub)
    return text_shadow.run_text_shadow(
        skillId="demo",
        candidateText="candidate body",
        baselineText="baseline body",
        cases=_cases(3),
        mode="stub",
        timeoutSeconds=120,
        stub=payload,
    )


@pytest.fixture(autouse=True)
def _isolatedDataRoot(monkeypatch, tmp_path):
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path / "dataRoot"))
    (tmp_path / "dataRoot").mkdir(parents=True, exist_ok=True)
    reset_shared_budget_gate()
    yield
    reset_shared_budget_gate()


def testStubShadowMeasuresPairedGoldenCases():
    result = _stubRun()

    assert result["status"] == "measured"
    assert result["cases"] == 3
    assert result["executorKind"] == "stub"
    assert result["baselineScore"] == pytest.approx(0.3)
    assert result["candidateScore"] == pytest.approx(0.7)
    assert result["improvement"] == pytest.approx(0.4)
    assert result["caseRegressions"] == []
    assert result["unevidencedCases"] == []
    assert result["evalErrors"] == 0


def testStubShadowReportsCaseRegressionByTask():
    task = "task-1"
    result = _stubRun(
        baselineScore=0.9,
        candidateScore=0.95,
        penaltyScore=0.1,
        candidatePenaltyCases=[task],
    )

    assert result["status"] == "measured"
    assert result["caseRegressions"] == [task]
    assert result["unevidencedCases"] == []


def testNoGoldenDatasetIsUnevaluableWithoutSpawn(monkeypatch):
    def _failSpawn(*_args, **_kwargs):
        raise AssertionError("无 golden 时不得起子进程")

    monkeypatch.setattr(text_shadow.subprocess, "run", _failSpawn)
    result = text_shadow.run_text_shadow(
        skillId="missing-skill",
        candidateText="candidate body",
        baselineText="baseline body",
        cases=[],
        mode="stub",
    )

    assert result["status"] == "unevaluable"
    assert result["reason"] == "no_golden_dataset"
    assert text_shadow.goldenCasesForSkill("missing-skill") == []


def testGoldenCasesPreferHoldoutAndCap():
    skillId = "golden-skill"
    dataset = EvalDataset(
        train=[EvalExample("train-task", "r", source="golden")],
        val=[EvalExample("val-task", "r", source="golden")],
        holdout=[
            EvalExample("holdout-task-1", "r", source="golden"),
            EvalExample("holdout-task-2", "r", source="golden"),
        ],
    )
    dataset.save(dataset_dir_for(skillId))

    cases = text_shadow.goldenCasesForSkill(skillId, limit=1)

    assert [case["task_input"] for case in cases] == ["holdout-task-1"]


def testTimeoutFailsClosed(monkeypatch):
    result = text_shadow.run_text_shadow(
        skillId="demo",
        candidateText="candidate body",
        baselineText="baseline body",
        cases=_cases(3),
        mode="stub",
        timeoutSeconds=1,
        stub={"delaySeconds": 5},
    )

    assert result["status"] == "failed"
    assert "未完成" in result["reason"]


def testIsolationRootLeavesProductionUntouched(tmp_path):
    from neurova.core.data_root import get_data_root

    production = Path(get_data_root())
    sentinel = production / "sentinel.txt"
    sentinel.write_text("production", encoding="utf-8")
    before = sorted(item.name for item in production.iterdir())

    result = _stubRun()

    assert result["status"] == "measured"
    assert sorted(item.name for item in production.iterdir()) == before
    assert sentinel.read_text(encoding="utf-8") == "production"
    assert result["dataRoot"] != str(production)
    # 隔离根已在 finally 回收（结论里的路径不再存在）。
    assert not Path(result["dataRoot"]).exists()


def testBudgetExhaustionBlocksShadow(monkeypatch):
    ledgerPath = Path(tempfile.mkdtemp(prefix="textShadowBudget-"))
    try:
        today = datetime.now(timezone.utc).date().isoformat()
        ledgerPath.joinpath("budget.json").write_text(
            json.dumps({"day": today, "tokens": 10, "wall_ms": 0}),
            encoding="utf-8",
        )
        monkeypatch.setenv("NEUROVA_EVOLUTION_BUDGET", str(ledgerPath / "budget.json"))
        monkeypatch.setenv("NEUROVA_EVOLUTION_DAILY_TOKENS", "10")
        reset_shared_budget_gate()

        result = _stubRun()

        assert result["status"] == "failed"
        assert "预算" in result["reason"]
        from neurova.evolution.harnessn.budget import get_shared_budget_gate

        assert get_shared_budget_gate().readout()["blocked_by"]["text_shadow"] == 1
    finally:
        reset_shared_budget_gate()
        shutil.rmtree(str(ledgerPath), ignore_errors=True)


def testSwitchDefaultsOnAndExplicitOff(monkeypatch):
    monkeypatch.delenv("NEUROVA_TEXT_SHADOW", raising=False)
    assert text_shadow.textShadowEnabled() is True
    monkeypatch.setenv("NEUROVA_TEXT_SHADOW", "0")
    assert text_shadow.textShadowEnabled() is False
