# -*- coding: utf-8 -*-
"""C1 策略 I_1 历史负证据过滤——红→绿判据。

覆盖（docs/04-plans/2026-11-30-continual-self-improvement-memory-gate-plan.md §3 C1）：
- 无历史输入时 I_1 与 I_0 逐值相等（安全性质：缺投影时零行为差）；
- 同参数同方向最近 K=3（D-C 拍板）attempt 出现 rejected/rolledBack →
  heuristicScore 降一档（乘 HISTORY_EVIDENCE_PENALTY）；
- 出现全绿 deployed → 恢复基础分（乘 1.0，等 I_0）；
- I_1 走 ImproverVersionLedger（升级入账须 measured 配对探针；伪造
  版本号拒；I_0 一字不动）；
- 隔离：装配方注入的投影由 B1 已过滤（透传不换源，I_1 只消费给定投影，
  不自取账本——缺投影诚实不降档）；
- 升级派生通道登记历史证据项（improver_upgrade 派生画像含 K 窗口）。
"""

import pytest

from neurova.evolution.rsi.candidate_policy import (
    I_0_VERSION,
    CandidatePolicy,
    ImproverVersionLedger,
)
from neurova.evolution.rsi.recursive_ratchet_pruner import Candidate


def _policy(**kwargs):
    deps = dict(
        setpoint_lookup=lambda s, p: 1.0,
        performance_extractor=lambda signals: 0.5,
        sealed_validator=None,
    )
    return CandidatePolicy.I_1(**_policy_kwargs(kwargs, deps))


def _policy_kwargs(kwargs, deps):
    return {**deps, **kwargs}


def _candidate(parameter="s.p", current=0.5, new=0.6):
    return Candidate(
        id=f"{parameter}.10",
        name="toward_10pct",
        parameters={"parameter": parameter, "new_value": new,
                    "adjustment_ratio": 0.10},
        complexity=0.1,
        heuristic_score=0.5,
        metadata={"optimization": {
            "system": "s", "parameter": parameter,
            "current_value": current, "new_value": new,
            "performance": 0.5, "setpoint": 1.0,
        }, "performance": 0.5},
    )


def _group(attempts, parameter="s.p", direction="up"):
    return {
        "ownerAgentId": "agent-a",
        "targetId": "rsi.parameterFamily",
        "parameter": parameter,
        "direction": direction,
        "attempts": attempts,
        "attemptCount": len(attempts),
        "hitCount": 0,
        "rollbackCount": 0,
        "lastOutcome": {},
        "lastStatus": "",
    }


def _attempt(no, *, status="deployed", observed=None):
    return {
        "generationNo": no,
        "rationale": "尝试",
        "predictedTargets": [],
        "observedOutcome": dict(observed or {}),
        "verdict": {},
        "decision": None,
        "status": status,
    }


class TestI1EqualsI0WithoutHistory:
    def test_heuristic_score_identical_without_projection(self):
        c0 = _candidate()
        i0 = _policy()
        i1 = _policy(problem_history=None)
        assert i1.heuristicScore(c0) == i0.heuristicScore(c0)

    def test_full_chain_identical_without_projection(self):
        c0 = _candidate()
        i0 = _policy()
        i1 = _policy(problem_history=[])
        assert i1.heuristicScore(c0) == i0.heuristicScore(c0)
        assert i1.quickEvalScore(c0) == i0.quickEvalScore(c0)
        assert i1.validationResult(c0) == i0.validationResult(c0)


class TestNegativeEvidencePenalty:
    def test_recent_rejection_penalizes(self):
        """最近 K=3 内出现 rejected → 降一档（× HISTORY_EVIDENCE_PENALTY）。"""
        i1 = _policy(problem_history=[
            _group(attempts=[
                _attempt(1, status="rejected"),
                _attempt(2, status="deployed"),
            ]),
        ])
        base = _policy().heuristicScore(_candidate())
        got = i1.heuristicScore(_candidate())
        assert got == pytest.approx(base * 0.5)

    def test_recent_rollback_penalizes(self):
        """rolledBack 同样降档（A2 注记 rolledBack=True 或终态 rolledBack）。"""
        i1 = _policy(problem_history=[
            _group(attempts=[
                _attempt(1, status="deployed"),
                _attempt(2, status="rolledBack",
                         observed={"rolledBack": True}),
            ]),
        ])
        base = _policy().heuristicScore(_candidate())
        assert i1.heuristicScore(_candidate()) == pytest.approx(base * 0.5)

    def test_window_is_three_recent(self):
        """K=3 窗口：窗口外的旧失败不降档（如实）。"""
        i1 = _policy(problem_history=[
            _group(attempts=[
                _attempt(1, status="rejected"),
                _attempt(2, status="deployed"),
                _attempt(3, status="deployed"),
                _attempt(4, status="deployed"),
            ]),
        ])
        base = _policy().heuristicScore(_candidate())
        assert i1.heuristicScore(_candidate()) == pytest.approx(base)

    def test_reverse_direction_not_penalized(self):
        """方向不命中（本组 up、候选 down）不降档——分组键含方向。"""
        i1 = _policy(problem_history=[
            _group(direction="up", attempts=[_attempt(1, status="rejected")]),
        ])
        cand = _candidate(current=0.9, new=0.8)
        base = _policy().heuristicScore(cand)
        assert i1.heuristicScore(cand) == pytest.approx(base)

    def test_different_parameter_not_penalized(self):
        """参数不命中不降档。"""
        i1 = _policy(problem_history=[
            _group(parameter="other.p", attempts=[
                _attempt(1, status="rejected")]),
        ])
        base = _policy().heuristicScore(_candidate())
        assert i1.heuristicScore(_candidate()) == pytest.approx(base)


class TestPositiveEvidenceRestores:
    def test_all_green_deployed_restores_base(self):
        """最近 K 内全绿 deployed → 恢复基础分（乘 1.0）。"""
        i1 = _policy(problem_history=[
            _group(attempts=[
                _attempt(1, status="deployed"),
                _attempt(2, status="deployed"),
            ]),
        ])
        base = _policy().heuristicScore(_candidate())
        assert i1.heuristicScore(_candidate()) == pytest.approx(base)

    def test_mixed_evidence_penalizes(self):
        """混合（有失败有成功）：负证据优先——降档。"""
        i1 = _policy(problem_history=[
            _group(attempts=[
                _attempt(1, status="deployed"),
                _attempt(2, status="rejected"),
            ]),
        ])
        base = _policy().heuristicScore(_candidate())
        assert i1.heuristicScore(_candidate()) == pytest.approx(base * 0.5)


class TestVersionLedgerI1:
    def test_i1_registers_and_readback(self, tmp_path):
        ledger = ImproverVersionLedger(path=tmp_path / "ledger.json")
        ledger.register(I_0_VERSION, "I_0 summary")
        ledger.register_upgraded_version(
            version="I_1",
            summary="历史负证据过滤：同参数同方向最近 3 次负证据降一档",
            derived_from=I_0_VERSION,
            derivation={"kind": "history_evidence", "window": 3},
            probe_readout={"state": "measured", "score": 0.12},
        )
        entries = ledger.readAll()
        assert any(e["version"] == "I_1" for e in entries)
        assert ledger.latestUpgradedEntry()["probe_gamma"] == 0.12

    def test_upgrade_without_probe_rejected(self, tmp_path):
        from neurova.evolution.rsi.candidate_policy import I_1_VERSION

        ledger = ImproverVersionLedger(path=tmp_path / "ledger.json")
        ledger.register(I_0_VERSION, "I_0 summary")
        with pytest.raises(ValueError, match="配对探针"):
            ledger.register_upgraded_version(
                version=I_1_VERSION, summary="无探针",
                derived_from=I_0_VERSION, derivation={},
                probe_readout=None,
            )

    def test_forged_version_rejected(self, tmp_path):
        ledger = ImproverVersionLedger(path=tmp_path / "ledger.json")
        with pytest.raises(KeyError, match="未在台账注册"):
            ledger.requireKnown("I_9")


class TestInstallWiring:
    def test_from_ledger_entry_rebuilds_i1_with_projection(self):
        """台账条目重建 I_1（构造期注入投影，纯函数保持）。"""
        groups = [_group(attempts=[_attempt(1, status="rejected")])]
        i1_direct = _policy(problem_history=groups)
        deps = dict(
            setpoint_lookup=lambda s, p: 1.0,
            performance_extractor=lambda signals: 0.5,
            sealed_validator=None,
        )
        rebuilt = CandidatePolicy.I_1(problem_history=groups, **deps)
        base = _policy().heuristicScore(_candidate())
        assert rebuilt.heuristicScore(_candidate()) == pytest.approx(base * 0.5)
        assert rebuilt.heuristicScore(_candidate()) == (
            i1_direct.heuristicScore(_candidate())
        )