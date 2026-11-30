# -*- coding: utf-8 -*-
"""F2 对比式提案——红→绿判据。

覆盖（docs/04-plans/2026-11-30-continual-self-improvement-memory-gate-plan.md §3 F2）：
- 成对摘要对变异器可见：``_mutate`` 把同轮最好/最差候选对照段透传变异器
  （能力探测，旧签名契约不漂移）；
- 同轮不重复注入：同轮内多次变异复用同一份对照段（run 级一次计算）；
- 候选级粒度：摘要含候选文本截断与得分（最好=最高分、最差=最低分）；
- 诚实缺席：run 首轮无已评测候选时对照段缺席（首变异不看空对照）；
- mutator 渲染【同轮最好/最差候选对照】段；缺省时提示词与旧版逐字节一致；
- 有界：整段 ≤ 硬顶（摘要各自截断 + 显式标注）；
- run 结束状态复位：下一轮 run 不再残留上一轮的对照段；
- 先 case 后修：subject ``eval_mutator_prompt`` 新增对照段 case 立案
  （markers 红绿自检，新段标记）。
"""

from types import SimpleNamespace

import pytest

from neurova.evolution.eval.config import EvolutionConfig
from neurova.evolution.eval.runner import (
    _CANDIDATE_PAIR_UNSET,
    SkillEvolutionRunner,
)


async def _captureMutate(*, artifact_text, artifact_type, failures,
                         candidate_pair=None, **_kw):
    _captureMutate.received = candidate_pair
    return artifact_text + "（变异）"


_captureMutate.received = None


class TestPairSummaryInjection:
    @pytest.mark.asyncio
    async def test_pairVisibleToMutator(self):
        """成对摘要对变异器可见（候选级粒度：文本截断+得分）。"""
        runner = _makeRunner(mutate=_captureMutate)
        runner._updateCandidatePair("最好候选正文" * 10, 0.83)
        runner._updateCandidatePair("最差候选正文" * 10, 0.41)
        await runner._mutate("正文", "skill", [])
        received = _captureMutate.received
        assert received is not None
        # 摘要体（runner 侧）：最好/最差各自得分+截断正文；段标题在 mutator 块
        assert "最好(得分0.83)" in received
        assert "最差(得分0.41)" in received
        assert "最好候选正文"[:20] in received
        assert "最差候选正文"[:20] in received

    @pytest.mark.asyncio
    async def test_sameRoundCachedNotRecomputed(self):
        """同轮不重复注入：多次变异复用同一份对照段（run 级一次计算）。"""
        runner = _makeRunner(mutate=_captureMutate)
        runner._updateCandidatePair("a" * 50, 0.9)
        runner._updateCandidatePair("b" * 50, 0.2)
        first = runner._candidatePairSummary()
        await runner._mutate("正文", "skill", [])
        assert _captureMutate.received == first
        # 再来一轮变异前状态更新过 → 段重算
        runner._updateCandidatePair("c" * 50, 0.95)
        second = runner._candidatePairSummary()
        assert second != first
        assert "c" * 20 in second

    @pytest.mark.asyncio
    async def test_firstRoundHonestAbsence(self):
        """run 首轮无已评测候选 → 对照段缺席（首变异不看空对照）。"""
        runner = _makeRunner(mutate=_captureMutate)
        await runner._mutate("正文", "skill", [])
        assert _captureMutate.received is None

    @pytest.mark.asyncio
    async def test_worstOnlyStillRendered(self):
        """只有一次评测（最好=最差同一候选）时如实单列，不编造对照。"""
        runner = _makeRunner(mutate=_captureMutate)
        runner._updateCandidatePair("唯一候选正文内容", 0.5)
        runner._updateCandidatePair("唯一候选正文内容", 0.5)  # 同分同文
        await runner._mutate("正文", "skill", [])
        received = _captureMutate.received
        assert received is not None
        assert "最好(得分0.50)" in received
        assert "最差" not in received  # 同候选不重复列两遍
        assert received.count("唯一候选正文内容") == 1

    @pytest.mark.asyncio
    async def test_boundedHardCap(self):
        runner = _makeRunner(mutate=_captureMutate)
        runner._updateCandidatePair("长" * 900, 0.99)
        runner._updateCandidatePair("短" * 900, 0.01)
        await runner._mutate("正文", "skill", [])
        assert len(_captureMutate.received) <= 900

    @pytest.mark.asyncio
    async def test_runResetsPairState(self):
        """run 结束状态复位：下一轮 run 不残留上一轮对照段。"""
        from neurova.evolution.eval.dataset import EvalDataset, EvalExample

        ds = EvalDataset(
            train=[EvalExample(task_input="t", expected_behavior="x")],
            val=[EvalExample(task_input="v", expected_behavior="x")],
            holdout=[],
        )

        async def judge(*, task_input, expected_behavior, output, skill_text, **kw):
            from neurova.evolution.eval.fitness import FitnessScore

            return FitnessScore(correctness=0.5, procedure_following=0.5,
                                conciseness=0.5, feedback="")

        runner2 = SkillEvolutionRunner(
            EvolutionConfig(), judge=judge, mutate=_captureMutate,
        )
        # 先污染上一轮状态再走 run：run 开头应把缓存与累计复位
        runner2._updateCandidatePair("上一轮的最好", 0.9)
        await runner2.run(
            baseline_text="正文", artifact_type="skill", dataset=ds,
            iterations=0,
        )
        # run 走完（含 zero-iteration 早退路径）后状态复位
        assert runner2._candidatePairCache is _CANDIDATE_PAIR_UNSET
        assert runner2._pairBestScore is None

    @pytest.mark.asyncio
    async def test_oldSignatureMutateUnaffected(self):
        async def old_style(*, artifact_text, artifact_type, failures):
            old_style.called = True
            return artifact_text

        old_style.called = False
        runner = _makeRunner(mutate=old_style)
        runner._updateCandidatePair("x" * 30, 0.7)
        out = await runner._mutate("正文", "skill", [])
        assert old_style.called and out == "正文"


def _makeRunner(**kwargs):
    return SkillEvolutionRunner(EvolutionConfig(), judge=SimpleNamespace(),
                                **kwargs)


class TestMutatorBlock:
    def _assemble(self, candidate_pair=None):
        from neurova.evolution.eval.mutator import ReflectiveMutator

        mutator = ReflectiveMutator(EvolutionConfig())
        return mutator._assembleInstruction(
            artifact_text="旧正文", artifact_type="skill", failures=[],
            history=None, domain_harnesses=None, diagnosis=None,
            problem_history=None, candidate_pair=candidate_pair,
        )

    def test_blockRendered(self):
        text = self._assemble("最好(得分0.90): 保留有效改法...；最差(得分0.20): 重蹈的问题...")
        assert "【同轮最好/最差候选对照（候选级粒度）】" in text
        assert "对比着改" in text
        assert "0.90" in text and "0.20" in text

    def test_promptByteIdenticalWhenAbsent(self):
        base = self._assemble()
        assert self._assemble(None) == base
        assert self._assemble("") == base


class TestEvalCaseF2:
    @pytest.fixture(autouse=True)
    def _registry(self):
        from neurova.benchmark.suite_eval import clearEvalCases

        clearEvalCases()
        yield
        clearEvalCases()

    def test_pairCaseRegisteredAndCovered(self):
        from neurova.benchmark.evolution_cases import registerFirstBatch
        from neurova.benchmark.suite_eval import validateCaseFirst

        registerFirstBatch()
        report = validateCaseFirst(["eval_mutator_prompt"])
        assert report["missing"] == []
        subjects = {c.subject_id for c in __import__(
            "neurova.benchmark.suite_eval", fromlist=["listEvalCases"]).listEvalCases()}
        assert "eval_mutator_prompt" in subjects

    def test_pairCaseRedGreen(self):
        """先 case 后修：新对照段标记的旧文本红、新文本绿。"""
        from neurova.benchmark.evolution_cases import registerFirstBatch
        from neurova.benchmark.suite_eval import (
            assertCaseRedGreen, listEvalCases,
        )

        registerFirstBatch()
        case = next(
            c for c in listEvalCases()
            if c.subject_id == "eval_mutator_prompt"
            and c.case_id == "mutator-candidate-pair-v1"
        )
        blocks = TestMutatorBlock()
        assertCaseRedGreen(
            case,
            oldAnswerFn=lambda _p: blocks._assemble(None),
            newAnswerFn=lambda _p: blocks._assemble(
                "最好(0.83): 好正文...；最差(0.41): 差正文..."),
        )