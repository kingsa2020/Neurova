# -*- coding: utf-8 -*-
"""HS-23 外部基准适配器 / 独立 LLM judge / 中英双语重复评估判据。

契约（全部确定性、零付费模型、外部数据不入库）：
1. 三个外部基准适配器（LongMemEval/LoCoMo/BEIR SciFact）登记许可与 local_only/
   commit_allowed；许可未核验者默认拒绝加载，显式确认后才能本地使用；
2. 适配器归一化 rows/cases；仓库内数据路径一律拒绝；输出带成本口径；
3. 独立 judge 拒绝与被测同模型；reasoning-first 提示；首判不确定时以 0.5 温度
   重问两次取 2/3 多数；三次全畸形显式报错；确定性 majority 仍是默认路径；
4. 双语重复评估同 case 中/英各跑、per_language/agreement/cost 字段齐全、
   固定时钟+固定 id 下两次独立运行逐字节一致。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from neurova.benchmark.external_benchmarks import (
    BeirSciFactAdapter,
    ExternalDataInRepoError,
    LoCoMoAdapter,
    LongMemEvalAdapter,
    REPO_ROOT,
    LicenseNotVerifiedError,
    getExternalBenchmarkAdapter,
    listExternalBenchmarks,
)

pytestmark = pytest.mark.timeout(180)

_LME_SAMPLE = [{
    "question_id": "q1",
    "question": "生产数据库端口是多少？",
    "answer": "54333",
    "question_type": "fidelity",
    "haystack_session_ids": ["s1", "s2"],
    "evidence_session_ids": ["s1"],
    "haystack_sessions": [
        [{"role": "user", "content": "生产数据库端口是 54333"}],
        [{"role": "user", "content": "无关的聊天内容"}],
    ],
}]

_LOCOMO_SAMPLE = {
    "sample_id": "sample1",
    "conversation": {
        "session_1": [
            {"dia_id": "D1", "speaker": "Alice", "text": "I moved to Paris last year."},
        ],
    },
    "qa": [
        {"question": "Where did Alice move?", "answer": "Paris", "evidence": ["D1"], "category": "single_hop"},
    ],
}

_BEIR_SAMPLE = {
    "corpus": [
        {"_id": "d1", "title": "Production port", "text": "The production port is 54333."},
    ],
    "queries": [{"_id": "q1", "text": "What is the production port?"}],
    "qrels": {"q1": {"d1": 1}},
}


class TestExternalBenchmarkAdapters:
    def testRegistryListsThreeAdaptersWithLicenseAndLocalBoundary(self):
        listed = {item["name"]: item for item in listExternalBenchmarks()}
        assert {"longmemeval", "locomo", "beir_scifact"} <= set(listed)
        for item in listed.values():
            assert item["license"], item["name"]
            assert item["license_status"], item["name"]
            assert item["local_only"] is True
            assert item["commit_allowed"] is False
            assert item["cost"]["paid_model"] is False
        assert listed["longmemeval"]["license"] == "MIT"
        assert listed["longmemeval"]["license_status"] == "verified"
        assert listed["locomo"]["license_status"] == "unverified"
        assert listed["beir_scifact"]["license_status"] == "unverified"
        assert getExternalBenchmarkAdapter("scifact").name == "beir_scifact"

    def testLongMemEvalNormalizesSessionsAndCases(self):
        adapter = LongMemEvalAdapter()
        out = adapter.normalize(_LME_SAMPLE)
        assert out["benchmark"] == "longmemeval"
        assert out["local_only"] is True and out["commit_allowed"] is False
        assert out["cost"]["paid_model"] is False
        assert len(out["rows"]) == 2
        assert any("54333" in row["content"] for row in out["rows"])
        case = out["cases"][0]
        assert case["question"] == "生产数据库端口是多少？"
        assert case["gold_answer"] == "54333"
        assert case["category"] == "fidelity"
        assert case["evidence_roles"]
        assert all(role.startswith("lme:q1:s1") for role in case["evidence_roles"])

    def testLoCoMoRequiresLicenseAcknowledgementAndNormalizes(self):
        adapter = LoCoMoAdapter()
        with pytest.raises(LicenseNotVerifiedError):
            adapter.load(self._write(None, _LOCOMO_SAMPLE))
        out = adapter.normalize(_LOCOMO_SAMPLE)
        assert out["benchmark"] == "locomo" and out["license_status"] == "unverified"
        assert out["rows"][0]["role_id"] == "locomo:sample1:D1"
        assert "Alice: I moved to Paris" in out["rows"][0]["content"]
        case = out["cases"][0]
        assert case["question"] == "Where did Alice move?"
        assert case["gold_answer"] == "Paris"
        assert case["evidence_roles"] == ["locomo:sample1:D1"]

    def testBeirSciFactNormalizesCorpusQueriesQrels(self):
        adapter = BeirSciFactAdapter()
        out = adapter.normalize(_BEIR_SAMPLE)
        assert out["benchmark"] == "beir_scifact"
        assert out["rows"][0]["role_id"] == "scifact:d1"
        assert "54333" in out["rows"][0]["content"]
        case = out["cases"][0]
        assert case["question"] == "What is the production port?"
        assert case["evidence_roles"] == ["scifact:d1"]

    def testAdapterRefusesPathInsideRepository(self):
        with pytest.raises(ExternalDataInRepoError):
            LongMemEvalAdapter().load(REPO_ROOT / "README.md")

    def testAdapterLoadsLocalSampleOutsideRepoWithCostNote(self, tmp_path):
        target = self._write(tmp_path, _LME_SAMPLE)
        out = LongMemEvalAdapter().load(target)
        assert out["source_name"] == target.name
        assert out["local_only"] is True and out["commit_allowed"] is False
        assert out["cost"]["mode"] == "local_manual"
        assert out["cases"][0]["gold_answer"] == "54333"
        # LoCoMo 许可未核验：默认拒绝，显式确认后仅本地加载
        locomoPath = self._write(tmp_path, _LOCOMO_SAMPLE, name="locomo.json")
        with pytest.raises(LicenseNotVerifiedError):
            LoCoMoAdapter().load(locomoPath)
        loaded = LoCoMoAdapter().load(locomoPath, allowUnverifiedLicense=True)
        assert loaded["cases"][0]["gold_answer"] == "Paris"

    @staticmethod
    def _write(tmp_path, payload, name="sample.json") -> Path:
        if tmp_path is None:
            import tempfile
            tmp_path = Path(tempfile.mkdtemp(prefix="hs23_adapter_"))
        target = Path(tmp_path) / name
        target.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return target


def _judgeReply(verdict: str, reasoning: str = "逐条核对：事实一致") -> str:
    return json.dumps({"reasoning": reasoning, "verdict": verdict}, ensure_ascii=False)


class TestIndependentLlmJudge:
    def testJudgeMustDifferFromModelUnderTest(self):
        from neurova.benchmark.independent_judge import (
            IndependentLlmJudge,
            JudgeNotIndependentError,
        )

        with pytest.raises(JudgeNotIndependentError):
            IndependentLlmJudge(
                judge_model="model-a", model_under_test="model-a",
                judge_fn=lambda prompt, temperature=0.0: _judgeReply("pass"),
            )
        with pytest.raises(JudgeNotIndependentError):
            IndependentLlmJudge(
                judge_model="", model_under_test="model-a",
                judge_fn=lambda prompt, temperature=0.0: _judgeReply("pass"),
            )

    def testPromptIsReasoningFirstAndDefiniteVerdictStopsAfterOneCall(self):
        from neurova.benchmark.independent_judge import (
            IndependentLlmJudge,
            buildJudgePrompt,
        )

        prompt = buildJudgePrompt("问题Q", "标准A", "候选B")
        assert "先写 reasoning" in prompt and "verdict" in prompt
        assert "问题Q" in prompt and "标准A" in prompt and "候选B" in prompt
        assert prompt.index("reasoning") < prompt.index("verdict")

        calls = []

        def judgeFn(text, *, temperature):
            calls.append((text, temperature))
            return _judgeReply("pass", "数字与标准一致")

        judge = IndependentLlmJudge(
            judge_model="judge-independent", model_under_test="target-model",
            judge_fn=judgeFn,
        )
        outcome = judge.judge("Q", "A", "B")
        assert outcome["verdict"] == "pass"
        assert outcome["rounds"] == 1 and len(calls) == 1
        assert calls[0][1] == 0.0
        assert outcome["independent"] is True
        assert outcome["judge_model"] == "judge-independent"
        assert outcome["model_under_test"] == "target-model"
        assert outcome["reasoning"] == "数字与标准一致"

    def testUncertainFirstVerdictReasksTwiceAtHalfTemperatureAndMajorityPasses(self):
        from neurova.benchmark.independent_judge import IndependentLlmJudge

        replies = [
            _judgeReply("uncertain", "第一遍不确定"),
            _judgeReply("pass", "第二遍确认通过"),
            _judgeReply("pass", "第三遍确认通过"),
        ]
        temperatures = []

        def judgeFn(prompt, *, temperature):
            temperatures.append(temperature)
            return replies[len(temperatures) - 1]

        judge = IndependentLlmJudge(
            judge_model="judge-b", model_under_test="model-x", judge_fn=judgeFn,
        )
        outcome = judge.judge("Q", "A", "B")
        assert outcome["verdict"] == "pass"
        assert outcome["rounds"] == 3
        assert outcome["votes"] == ["uncertain", "pass", "pass"]
        assert temperatures == [0.0, 0.5, 0.5]
        assert len(outcome["attempts"]) == 3

    def testMajorityUnresolvedStaysUncertainAndAllMalformedRaises(self):
        from neurova.benchmark.independent_judge import (
            IndependentLlmJudge,
            JudgeResponseError,
        )

        replies = [
            _judgeReply("uncertain", "不确定"),
            _judgeReply("pass", "一票通过"),
            _judgeReply("fail", "一票失败"),
        ]
        calls = {"n": 0}

        def judgeFn(prompt, *, temperature):
            calls["n"] += 1
            return replies[calls["n"] - 1]

        outcome = IndependentLlmJudge(
            judge_model="judge-b", model_under_test="model-x", judge_fn=judgeFn,
        ).judge("Q", "A", "B")
        assert outcome["verdict"] == "uncertain"
        assert outcome["votes"] == ["uncertain", "pass", "fail"]

        malformedCalls = {"n": 0}

        def malformedFn(prompt, *, temperature):
            malformedCalls["n"] += 1
            return "not-json"

        with pytest.raises(JudgeResponseError):
            IndependentLlmJudge(
                judge_model="judge-b", model_under_test="model-x", judge_fn=malformedFn,
            ).judge("Q", "A", "B")
        assert malformedCalls["n"] == 3

    def testDeterministicMajorityRemainsDefaultPath(self):
        from neurova.benchmark.independent_judge import DEFAULT_JUDGE_MODE

        assert DEFAULT_JUDGE_MODE == "deterministic_majority"
        from neurova.benchmark.recall_quality import run_recall_queries_with_review

        assert callable(run_recall_queries_with_review), "确定性多数复核路径必须保留"


class TestBilingualRepeatEvaluation:
    def testBilingualReportShapeDeterminismAndDefaultDeterministicMode(self, tmp_path):
        from neurova.benchmark.bilingual_eval import (
            BILINGUAL_CASES,
            evaluate_bilingual_repeat,
        )

        first = evaluate_bilingual_repeat(str(tmp_path / "run1"))
        second = evaluate_bilingual_repeat(str(tmp_path / "run2"))
        assert first["evaluation"] == "bilingual_repeat"
        assert first["languages"] == ["zh", "en"]
        assert first["runs"] == 2
        assert first["repeat_identical"] is True
        assert first["n_cases"] == len(BILINGUAL_CASES)
        assert first["judge_mode"] == "deterministic_majority"
        assert first["cost"]["paid_model"] is False
        for lang in ("zh", "en"):
            agg = first["per_language"][lang]
            for field in ("trap_fail", "n", "passed", "pass_rate", "hit5", "mrr", "top1_rate"):
                assert field in agg, f"{lang} 缺字段 {field}"
            assert agg["n"] == len(BILINGUAL_CASES)
            assert agg["trap_fail"] == 0, agg
            assert agg["pass_rate"] == 1.0, agg
        assert 0.0 <= first["agreement_rate"] <= 1.0
        assert first["agreement_rate"] == 1.0
        assert all("zh" in row and "en" in row and "agree" in row for row in first["per_case"])
        assert "zh" in first["table"] and "en" in first["table"]
        assert "agreement" in first["table"]
        assert json.dumps(first, ensure_ascii=False, sort_keys=True) == json.dumps(
            second, ensure_ascii=False, sort_keys=True
        ), "双语重复评估两次独立运行读数不一致"