# -*- coding: utf-8 -*-
"""B2 生成端注入——红→绿判据。

覆盖（docs/04-plans/2026-11-30-continual-self-improvement-memory-gate-plan.md §3 B2）：
- 注入段对提案可见：``_mutate`` 把 ``ProblemLedger.readoutForPrompt`` 产出以
  ``problem_history`` 传入变异器（能力探测，旧签名契约不漂移）；
- 注入留痕幂等：同一轮只计算一次并复用同一投影段（源闭包只调一次）；
- **透传不换源**：注入段 = 源闭包给定 ``(ownerAgentId, generations)`` 经 B1
  过滤后的投影，逐字透传；跨 agent / 无主行不进段（隔离判据经消费链生效）；
- 诚实缺席：源缺席/返回 None/投影为空/源故障 → 不传 kwarg，提示词与旧版一致；
- 有界（limit 硬顶）：注入段长度恒 ≤ ``_PROBLEM_HISTORY_MAX_CHARS``；
- 变异器侧：【同问题历史尝试】段渲染；缺省时提示词与旧版逐字节一致；
- 先 case 后修：新 subject ``eval_mutator_prompt`` 的 EvalCase 注册 +
  ``assertCaseRedGreen``（旧文本红 / 新文本绿）；
- 装配线：factory 透传 + ``make_problem_history_source`` 真账本闭包
  （真 ``resolveGenerationsPersistencePath`` 读真 per-agent 文件）。
"""

from types import SimpleNamespace

import pytest

from neurova.evolution.eval.config import EvolutionConfig
from neurova.evolution.eval.runner import (
    _PROBLEM_HISTORY_MAX_CHARS,
    SkillEvolutionRunner,
)
from neurova.evolution.rsi.generation_ledger import (
    ChangeRef,
    EvolutionGeneration,
    GenerationLedger,
    resolveGenerationsPersistencePath,
)
from neurova.evolution.rsi.problem_ledger import ProblemLedger


def _gen(no, *, owner="agent-a", ref="p: 1 -> 2", targetId="t1",
         rationale="尝试", status="deployed", observed=None):
    return EvolutionGeneration(
        generationNo=no, parentNo=None, basisCommit="abc",
        createdAt="2026-11-30T00:00:00+00:00", signals=[],
        changes=[ChangeRef(targetId=targetId, kind="parameter", ref=ref,
                           rationale=rationale,
                           observedOutcome=dict(observed or {}))],
        verdicts={}, decision=None, status=status, roundNo=no,
        ownerAgentId=owner,
    )


def _makeRunner(**kwargs):
    defaults = dict(judge=SimpleNamespace(), mutate=None)
    return SkillEvolutionRunner(EvolutionConfig(), **{**defaults, **kwargs})


async def _captureMutate(*, artifact_text, artifact_type, failures,
                         problem_history=None, **_kw):
    _captureMutate.received = problem_history
    return artifact_text + "（变异）"


_captureMutate.received = None


class TestRunnerInjection:
    @pytest.mark.asyncio
    async def test_mutateReceivesProjectionVerbatim(self):
        """注入段 = B1 过滤后投影逐字透传（不换源不变形）。"""
        gens = [_gen(1, observed={"rolledBack": True}), _gen(2)]
        source_calls = []

        def source():
            source_calls.append(1)
            return ("agent-a", gens)

        runner = _makeRunner(mutate=_captureMutate, problem_history_source=source)
        await runner._mutate("正文", "skill", [])
        expected = ProblemLedger(gens, ownerAgentId="agent-a").readoutForPrompt(
            _PROBLEM_HISTORY_MAX_CHARS
        )
        assert _captureMutate.received == expected
        assert expected  # 非空段才算真的注入了
        assert len(source_calls) == 1

    @pytest.mark.asyncio
    async def test_providerCalledOnceAcrossCalls(self):
        """同一轮不重复注入：投影段只计算一次，后续变异复用同一份（留痕幂等）。"""
        gens = [_gen(1)]
        calls = []

        def source():
            calls.append(1)
            return ("agent-a", gens)

        runner = _makeRunner(mutate=_captureMutate, problem_history_source=source)
        await runner._mutate("正文", "skill", [])
        first = _captureMutate.received
        await runner._mutate("正文", "skill", [])
        assert _captureMutate.received == first
        assert len(calls) == 1

    @pytest.mark.asyncio
    async def test_sourceUnavailableKwargAbsent(self):
        async def mutate_with_support(*, artifact_text, artifact_type, failures,
                                      problem_history=None):
            mutate_with_support.received = problem_history
            return artifact_text

        mutate_with_support.received = "sentinel-untouched"
        runner = _makeRunner(
            mutate=mutate_with_support, problem_history_source=lambda: None
        )
        await runner._mutate("正文", "skill", [])
        assert mutate_with_support.received is None  # kwarg 支持但源缺席 → 缺席注入

    @pytest.mark.asyncio
    async def test_noSourceKwargAbsent(self):
        runner = _makeRunner(mutate=_captureMutate)
        await runner._mutate("正文", "skill", [])
        assert _captureMutate.received is None

    @pytest.mark.asyncio
    async def test_emptyProjectionKwargAbsent(self):
        """空账本投影 = 空串 = 诚实缺席（不注入空段）。"""
        runner = _makeRunner(
            mutate=_captureMutate,
            problem_history_source=lambda: ("agent-a", []),
        )
        await runner._mutate("正文", "skill", [])
        assert _captureMutate.received is None

    @pytest.mark.asyncio
    async def test_sourceFailureFailSoft(self):
        """投影源故障不阻断变异（点名原因留痕，诚实缺席）。"""
        def broken_source():
            raise OSError("账本文件读不了")

        runner = _makeRunner(mutate=_captureMutate, problem_history_source=broken_source)
        await runner._mutate("正文", "skill", [])
        assert _captureMutate.received is None

    @pytest.mark.asyncio
    async def test_crossAgentAndLegacyRowsFiltered(self):
        """隔离判据经消费链生效：他 agent 行与无主旧行不进注入段。"""
        gens = [
            _gen(1, rationale="本 agent 尝试"),
            _gen(2, owner="agent-b", rationale="他 agent 尝试"),
            _gen(3, owner="", rationale="无主旧行"),
        ]
        runner = _makeRunner(
            mutate=_captureMutate,
            problem_history_source=lambda: ("agent-a", gens),
        )
        await runner._mutate("正文", "skill", [])
        assert "本 agent 尝试" in _captureMutate.received
        assert "他 agent 尝试" not in _captureMutate.received
        assert "无主旧行" not in _captureMutate.received

    @pytest.mark.asyncio
    async def test_boundedHardCap(self):
        """有界（limit 硬顶）：注入段长度恒 ≤ 上限且超预算显式截断标注。"""
        gens = [
            _gen(i + 1, ref=f"p{i}: 1 -> 2", targetId=f"t{i}")
            for i in range(40)
        ]
        runner = _makeRunner(
            mutate=_captureMutate,
            problem_history_source=lambda: ("agent-a", gens),
        )
        await runner._mutate("正文", "skill", [])
        assert len(_captureMutate.received) <= _PROBLEM_HISTORY_MAX_CHARS
        assert _captureMutate.received.endswith("…（截断）")

    @pytest.mark.asyncio
    async def test_oldSignatureMutateFnUnaffected(self):
        """旧签名（无 problem_history 形参）的注入 mutate 不收新 kwarg——装配契约不漂移。"""
        async def old_style(*, artifact_text, artifact_type, failures):
            old_style.called = True
            return artifact_text

        old_style.called = False
        runner = _makeRunner(
            mutate=old_style,
            problem_history_source=lambda: ("agent-a", [_gen(1)]),
        )
        out = await runner._mutate("正文", "skill", [])
        assert old_style.called and out == "正文"


class TestReflectiveMutatorBlock:
    def _assemble(self, problem_history=None):
        from neurova.evolution.eval.mutator import ReflectiveMutator

        mutator = ReflectiveMutator(EvolutionConfig())
        return mutator._assembleInstruction(
            artifact_text="旧正文", artifact_type="skill", failures=[],
            history=None, domain_harnesses=None, diagnosis=None,
            problem_history=problem_history,
        )

    def test_blockRenderedWhenProvided(self):
        text = self._assemble("回滚1 命中0 末态rejected missed=['t1']")
        assert "【同问题历史尝试" in text
        assert "已证伪" in text
        assert "回滚1" in text

    def test_promptByteIdenticalWhenAbsent(self):
        base = self._assemble()
        assert self._assemble(None) == base
        assert self._assemble("") == base


class TestEvalCaseB2:
    @pytest.fixture(autouse=True)
    def _registry(self):
        from neurova.benchmark.suite_eval import clearEvalCases

        clearEvalCases()
        yield
        clearEvalCases()

    def test_caseRegisteredAndCovered(self):
        from neurova.benchmark.evolution_cases import registerFirstBatch
        from neurova.benchmark.suite_eval import validateCaseFirst

        registerFirstBatch()
        report = validateCaseFirst(["eval_mutator_prompt"])
        assert report["missing"] == []
        assert report["covered"] == ["eval_mutator_prompt"]

    def test_caseRedGreenOnRealAssembledPrompt(self):
        """先 case 后修：旧文本（无投影段）判据红，新文本（真实拼装段）判据绿。"""
        from neurova.benchmark.evolution_cases import registerFirstBatch
        from neurova.benchmark.suite_eval import assertCaseRedGreen, listEvalCases

        registerFirstBatch()
        case = next(
            c for c in listEvalCases() if c.subject_id == "eval_mutator_prompt"
        )
        mutator_blocks = TestReflectiveMutatorBlock()
        segment = (
            "- p.threshold(up) 尝试2 回滚1 命中1 末态rejected "
            "missed=['t1'] rolledBack=True"
        )
        assertCaseRedGreen(
            case,
            oldAnswerFn=lambda _p: mutator_blocks._assemble(None),
            newAnswerFn=lambda _p: mutator_blocks._assemble(segment),
        )


class TestWiring:
    def test_factoryPassthrough(self, monkeypatch):
        monkeypatch.setenv("NEUROVA_TEXT_EVOLUTION", "1")
        from neurova.evolution.eval.factory import make_skill_evolution_runner

        source = lambda: None  # noqa: E731
        runner = make_skill_evolution_runner(
            EvolutionConfig(), judge=SimpleNamespace(), problem_history_source=source,
        )
        assert runner is not None
        assert runner._problemHistorySource is source

    def test_makeProblemHistorySourceRealLedger(self, monkeypatch, tmp_path):
        """真闭包：真路径派生读真 per-agent 文件；缺席诚实返回 None。"""
        monkeypatch.delenv("NEUROVA_EVOLUTION_GENERATIONS", raising=False)
        monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path))
        from neurova.evolution.eval.factory import make_problem_history_source

        path = resolveGenerationsPersistencePath(agentId="b2-live-agent")
        assert path is not None
        ledger = GenerationLedger(statePath=path)
        ledger.openGeneration(
            parentNo=None, signals=[],
            changes=[ChangeRef(targetId="t1", kind="parameter",
                               ref="p: 1 -> 2", rationale="真账本行")],
            basisCommit="abc", roundNo=1, ownerAgentId="b2-live-agent",
        )

        source = make_problem_history_source("b2-live-agent")
        owner, generations = source()
        assert owner == "b2-live-agent"
        assert [g.generationNo for g in generations] == [1]

        missing = make_problem_history_source("b2-live-nobody")
        assert missing() is None  # 文件不存在 → 诚实缺席

        anonymous = make_problem_history_source("")
        assert anonymous() is None  # 归属缺失 → 路径派生 None → 诚实缺席
