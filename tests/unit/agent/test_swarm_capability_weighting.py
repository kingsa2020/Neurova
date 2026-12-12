# -*- coding: utf-8 -*-
"""P4-2 画像加权派活判据：同角色多候选按执行体存活率选人 + 候选结局入画像。

钉住：
1. 同角色/同任务命中多成员时，能力画像分高者被选中（并列按名册序）；
2. 非外部 run 不写画像，外部 run 的合入/失败写 source=swarm；
3. 画像不可用时回退名册首匹配（不阻断派活）。
"""

from __future__ import annotations

from types import SimpleNamespace

from neurova.agent.swarm import SwarmManager
from neurova.agent.swarm_candidates import SwarmCandidatesMixin
from neurova.evolution.harnessn.capability import (
    get_shared_capability_ledger,
    reset_shared_capability_ledger,
)


class _Candidates(SwarmCandidatesMixin):
    def __init__(self):
        self._externalAdapters = {"run-ext": ("adapter", None)}
        # 只测画像辅助方法；其它状态不参与。


def _member(userId: str) -> dict:
    return {"user_id": userId, "name": userId, "role": "researcher"}


def testCapabilityWeightedMemberSelection(monkeypatch, tmp_path):
    monkeypatch.setenv(
        "NEUROVA_EXECUTOR_CAPABILITY", str(tmp_path / "capability.json")
    )
    reset_shared_capability_ledger()
    ledger = get_shared_capability_ledger()
    for _ in range(3):
        ledger.recordOutcome("member-b", survived=True)
    ledger.recordOutcome("member-a", survived=False)

    selected = SwarmManager._pickCapabilityWeighted(
        [_member("member-a"), _member("member-b")]
    )

    assert selected["user_id"] == "member-b"
    reset_shared_capability_ledger()


def testCapabilityWeightedTieKeepsRosterOrder(monkeypatch, tmp_path):
    monkeypatch.setenv(
        "NEUROVA_EXECUTOR_CAPABILITY", str(tmp_path / "capability.json")
    )
    reset_shared_capability_ledger()
    selected = SwarmManager._pickCapabilityWeighted(
        [_member("member-a"), _member("member-b")]
    )
    assert selected["user_id"] == "member-a"
    reset_shared_capability_ledger()


def testExternalCandidateOutcomeWritesProfile(monkeypatch, tmp_path):
    monkeypatch.setenv(
        "NEUROVA_EXECUTOR_CAPABILITY", str(tmp_path / "capability.json")
    )
    reset_shared_capability_ledger()
    swarm = _Candidates()

    swarm._recordExternalCandidateOutcome(
        SimpleNamespace(subagent_id="run-ext", agent_id="ext-member"),
        survived=True,
    )
    swarm._recordExternalCandidateOutcome(
        SimpleNamespace(subagent_id="run-int", agent_id="int-member"),
        survived=True,
    )
    swarm._recordExternalCandidateOutcome(
        SimpleNamespace(subagent_id="run-ext", agent_id="ext-member"),
        survived=False,
    )

    readout = {item["executor_id"]: item for item in get_shared_capability_ledger().readout()}
    assert readout["ext-member"]["attempts"] == 2
    assert readout["ext-member"]["survived"] == 1
    assert readout["ext-member"]["sources"] == {"swarm": 2}
    assert "int-member" not in readout, "非外部 run 不写能力画像"
    reset_shared_capability_ledger()
