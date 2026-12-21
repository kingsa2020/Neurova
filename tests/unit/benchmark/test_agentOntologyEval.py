# -*- coding: utf-8 -*-
"""UO-7：Agent 级「无/有本体」配对评测协议（本地手动，零付费模型）。

契约：
- 同一题集/同一 Agent（调用方注入各臂 answerFn）配对跑 baseline vs 有本体臂
  （工具或注入），产出 majority-of-k 通过率、逐臂指标与配对胜负差；
- 器械故障（取答异常/超时/判分异常）不冒充零分题，judged 不足多数门槛时
  诚实标 un-evidenced；预算耗尽如实标 budget_exhausted 并停止剩余跑批；
- 工具调用率 / 本体工具调用率 / 平均工具调用数；
- 防污染：showcase 题集/文件名默认拒绝，--allow-showcase 才放行；gold 支持
  运行期 callable 现算；
- 数据不入库：协议不写 suite_run_store / 知识库 / 任何数据库，只返回报告。
"""

from __future__ import annotations

import json

import pytest

from neurova.benchmark.agent_ontology_eval import (
    AgentEvalQuestion,
    ArmAnswer,
    loadQuestionSet,
    questionCheck,
    runAgentOntologyEval,
)


def _q(qid: str, gold: str = "ok", **kwargs) -> AgentEvalQuestion:
    return AgentEvalQuestion(question_id=qid, question="问题 " + qid, gold=gold, **kwargs)


class _FakeClock:
    def __init__(self, now: float = 0.0):
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class TestPairedProtocol:
    def testPairedArmsMajorityAndDelta(self):
        questions = [_q("q1"), _q("q2"), _q("q3")]

        def baseline(q):
            return "wrong"

        def ontologyArm(q):
            return "ok" if q.question_id in ("q1", "q2") else "wrong"

        report = runAgentOntologyEval(
            questions,
            {"baseline": baseline, "ontology_tool": ontologyArm},
            runs=3,
        )
        assert report["status"] == "completed"
        assert report["questions_total"] == 3
        assert report["runs_per_question"] == 3
        assert report["arms"]["baseline"]["metrics"]["pass_rate"] == 0.0
        assert report["arms"]["ontology_tool"]["metrics"]["pass_rate"] == pytest.approx(2 / 3, rel=1e-4)
        assert report["arms"]["ontology_tool"]["metrics"]["mean_per_run_accuracy"] == pytest.approx(
            2 / 3, rel=1e-4)
        delta = report["paired_deltas"]["ontology_tool"]
        assert delta["paired_questions"] == 3
        assert delta["wins"] == 2 and delta["losses"] == 0 and delta["ties"] == 1
        assert delta["net_wins"] == 2

    def testMajorityOfThreeNeedsTwoPasses(self):
        q = [_q("q1")]
        results = iter(["ok", "no", "no"])

        def flakyOntology(question):
            return next(results)

        report = runAgentOntologyEval(
            q, {"baseline": lambda question: "no", "ontology_tool": flakyOntology}, runs=3)
        cell = report["arms"]["ontology_tool"]["per_question"][0]
        assert cell["passed"] is False
        assert cell["measure_state"] == "measured"
        assert cell["mean_per_run"] == pytest.approx(1 / 3, rel=1e-4)

        results2 = iter(["ok", "ok", "no"])
        report2 = runAgentOntologyEval(
            q, {"baseline": lambda question: "no",
                "ontology_tool": lambda question: next(results2)}, runs=1)
        # runs=1 时多数门槛为 1，单次通过即通过（反向钉）
        assert report2["arms"]["ontology_tool"]["per_question"][0]["passed"] is True

        results3 = iter(["ok", "ok", "no"])
        report3 = runAgentOntologyEval(
            q, {"baseline": lambda question: "no",
                "ontology_tool": lambda question: next(results3)}, runs=3)
        cell3 = report3["arms"]["ontology_tool"]["per_question"][0]
        assert cell3["passed"] is True
        assert cell3["mean_per_run"] == pytest.approx(2 / 3, rel=1e-4)

    def testToolCallRateAndOntologyToolRate(self):
        q = [_q("q1")]
        calls = {"n": 0}

        def ontologyArm(question):
            calls["n"] += 1
            if calls["n"] == 1:
                return {"answer": "ok", "tools": ["knowledge_search", "memory_search"]}
            return ArmAnswer(text="ok")

        report = runAgentOntologyEval(
            q, {"baseline": lambda question: "ok", "ontology_tool": ontologyArm}, runs=3)
        metrics = report["arms"]["ontology_tool"]["metrics"]
        assert metrics["tool_call_rate"] == pytest.approx(1 / 3, rel=1e-4)
        assert metrics["ontology_tool_rate"] == pytest.approx(1 / 3, rel=1e-4)
        assert metrics["avg_tool_calls"] == pytest.approx(2 / 3, rel=1e-4)
        baselineMetrics = report["arms"]["baseline"]["metrics"]
        assert baselineMetrics["tool_call_rate"] == 0.0

    def testInfraFaultsAreNotZeroScoresAndInsufficientMajorityIsUnevidenced(self):
        q = [_q("q1")]
        calls = {"n": 0}

        def flaky(question):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("provider down")
            return "ok"

        report = runAgentOntologyEval(
            q, {"baseline": flaky, "ontology_tool": lambda question: "no"}, runs=3)
        cell = report["arms"]["baseline"]["per_question"][0]
        assert cell["runs_judged"] == 2
        assert cell["infra_failed"] == 1
        assert cell["passed"] is True, "两票通过仍达多数（2/3），器械故障不冒充失败票"
        assert report["arms"]["baseline"]["metrics"]["runs_infra_failed"] == 1

        calls2 = {"n": 0}

        def mostlyBroken(question):
            calls2["n"] += 1
            if calls2["n"] <= 2:
                raise RuntimeError("provider down")
            return "ok"

        report2 = runAgentOntologyEval(
            q, {"baseline": mostlyBroken, "ontology_tool": lambda question: "no"}, runs=3)
        cell2 = report2["arms"]["baseline"]["per_question"][0]
        assert cell2["runs_judged"] == 1
        assert cell2["passed"] is None
        assert cell2["measure_state"] == "unevidenced"

    def testTimeoutIsClassifiedInfraTimeout(self):
        clock = _FakeClock()
        q = [_q("q1")]

        def slow(question):
            clock.advance(5.0)
            return "ok"

        report = runAgentOntologyEval(
            q, {"baseline": lambda question: "ok", "ontology_tool": slow},
            runs=3, timeoutSeconds=1.0, clockFn=clock)
        metrics = report["arms"]["ontology_tool"]["metrics"]
        assert metrics["timeout_runs"] == 3
        assert metrics["runs_judged"] == 0
        assert metrics["pass_rate"] is None
        cell = report["arms"]["ontology_tool"]["per_question"][0]
        assert cell["passed"] is None
        assert cell["measure_state"] == "unevidenced"

    def testBudgetExhaustionStopsRemainingRunsHonestly(self):
        clock = _FakeClock()
        questions = [_q("q1"), _q("q2"), _q("q3")]

        def slowBase(question):
            clock.advance(2.0)
            return "no"

        def slowOntology(question):
            clock.advance(2.0)
            return "ok"

        report = runAgentOntologyEval(
            questions, {"baseline": slowBase, "ontology_tool": slowOntology},
            runs=1, budgetSeconds=3.0, clockFn=clock)
        assert report["budget_exhausted"] is True
        assert report["status"] == "budget_exhausted"
        # 预算耗尽后不应继续把剩余题静默补跑完
        totalCells = sum(
            len(arm.get("per_question") or [])
            for arm in report["arms"].values()
        )
        assert totalCells < len(questions) * 2


class TestQuestionsAndAntiContamination:
    def testQuestionCheckExactAndMarkers(self):
        assert questionCheck(_q("q1", "上海"), "  上海。") is True
        assert questionCheck(_q("q1", "上海"), "北京") is False
        markerQ = AgentEvalQuestion("q2", "问", must_include=("alpha", "beta"))
        assert questionCheck(markerQ, "alpha and beta") is True
        assert questionCheck(markerQ, "alpha only") is False

    def testGoldCallableComputedAtEvalTime(self):
        calls = []

        def liveGold():
            calls.append(1)
            return "live-%d" % len(calls)

        q = [AgentEvalQuestion("q1", "问", gold=liveGold)]
        report = runAgentOntologyEval(
            q,
            {"baseline": lambda question: "live-1",
             "ontology_tool": lambda question: "live-1"},
            runs=2,
        )
        cell = report["arms"]["baseline"]["per_question"][0]
        # 第 1 次运行 gold=live-1 通过；第 2 次运行 gold=live-2 失败
        assert cell["mean_per_run"] == pytest.approx(0.5, rel=1e-4)
        assert len(calls) >= 4, "gold 必须在每次判分时现算而不是题集加载时固化"

    def testLoadQuestionSetRejectsShowcaseByDefault(self, tmp_path):
        payload = {
            "name": "demo",
            "showcase": True,
            "questions": [{"id": "q1", "question": "问", "gold": "答"}],
        }
        path = tmp_path / "questions.json"
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        with pytest.raises(ValueError, match="showcase"):
            loadQuestionSet(path)
        loaded = loadQuestionSet(path, allowShowcase=True)
        assert loaded["name"] == "demo"
        assert len(loaded["questions"]) == 1
        assert loaded["showcase"] is True

        named = tmp_path / "showcase_eval.json"
        named.write_text(json.dumps({"questions": [
            {"id": "q1", "question": "问", "gold": "答"}]}), encoding="utf-8")
        with pytest.raises(ValueError, match="showcase"):
            loadQuestionSet(named)
        assert loadQuestionSet(named, allowShowcase=True)["questions"]

    def testLoadQuestionSetValidatesShape(self, tmp_path):
        good = tmp_path / "valid.json"
        good.write_text(json.dumps({"name": "real", "questions": [
            {"id": "q1", "question": "问", "gold": "答", "must_include": ["x"]},
        ]}, ensure_ascii=False), encoding="utf-8")
        loaded = loadQuestionSet(good)
        q = loaded["questions"][0]
        assert q.question_id == "q1" and q.gold == "答" and q.must_include == ("x",)

        for payload in (
            {"questions": []},
            {"questions": [{"id": "q1", "question": "问"}]},
            {"questions": [{"id": "q1", "question": "问", "gold": "a"},
                           {"id": "q1", "question": "问2", "gold": "b"}]},
        ):
            bad = tmp_path / "bad.json"
            bad.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            with pytest.raises(ValueError):
                loadQuestionSet(bad)

    def testProtocolDoesNotPersistToSuiteRunStore(self, monkeypatch):
        import neurova.benchmark.suite_run_store as store

        def _forbidden(*args, **kwargs):
            raise AssertionError("UO-7 协议数据不入库，不得调用 suite_run_store")

        monkeypatch.setattr(store, "saveSuiteRun", _forbidden)
        report = runAgentOntologyEval(
            [_q("q1")],
            {"baseline": lambda question: "no", "ontology_tool": lambda question: "ok"},
            runs=1,
        )
        assert report["status"] == "completed"


class TestCli:
    def testCliRunsScriptedAnswers(self, tmp_path, capsys):
        from scripts import benchmark_ontology_agent_eval as cli

        questions = tmp_path / "questions.json"
        questions.write_text(json.dumps({
            "name": "paired-demo",
            "questions": [
                {"id": "q1", "question": "首都", "gold": "北京"},
                {"id": "q2", "question": "水沸点", "gold": "100"},
            ],
        }, ensure_ascii=False), encoding="utf-8")
        answers = tmp_path / "answers.json"
        answers.write_text(json.dumps({
            "baseline": {"q1": "上海", "q2": "100"},
            "ontology_tool": {
                "q1": {"answer": "北京", "tools": ["knowledge_search"]},
                "q2": "100",
            },
        }, ensure_ascii=False), encoding="utf-8")
        code = cli.main(["--questions", str(questions), "--answers", str(answers),
                         "--runs", "1", "--summary"])
        assert code == 0
        out = json.loads(capsys.readouterr().out)
        assert out["paired_deltas"]["ontology_tool"]["wins"] == 1
        assert out["arms"]["ontology_tool"]["metrics"]["ontology_tool_rate"] == pytest.approx(0.5)
