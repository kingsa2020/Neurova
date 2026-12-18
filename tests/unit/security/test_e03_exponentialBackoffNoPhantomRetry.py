# -*- coding: utf-8 -*-
"""LLM E-03：ExponentialBackoff 最后一次失败不再消耗重试预算/额外 sleep。"""
from __future__ import annotations

import asyncio

import pytest

from neurova.llm.providers import rate_limiter as module


class FakeBudget:
    def __init__(self):
        self.calls = 0

    def tryConsume(self) -> bool:
        self.calls += 1
        return True


def testSyncRetryDoesNotConsumeBudgetAfterFinalAttempt(monkeypatch):
    sleeps = []
    monkeypatch.setattr(module.time, "sleep", lambda seconds: sleeps.append(seconds))
    budget = FakeBudget()
    eb = module.ExponentialBackoff(
        max_attempts=3, initial_delay=0.05, max_delay=0.05,
        retry_budget=budget,
    )
    attempts = []

    def alwaysFails():
        attempts.append(1)
        raise ValueError("boom")

    with pytest.raises(ValueError):
        eb.retry(alwaysFails)

    assert len(attempts) == 3
    assert budget.calls == 2, f"末次失败仍消耗重试预算（应 2 次重试，实际 {budget.calls}）"
    assert len(sleeps) == 2, f"末次失败仍 sleep（实际 {len(sleeps)} 次）"


def testAsyncRetryDoesNotConsumeBudgetAfterFinalAttempt():
    budget = FakeBudget()
    eb = module.ExponentialBackoff(
        max_attempts=3, initial_delay=0, max_delay=0,
        retry_budget=budget,
    )
    attempts = []

    async def alwaysFails():
        attempts.append(1)
        raise ValueError("boom")

    async def scenario():
        with pytest.raises(ValueError):
            await eb.aretry(alwaysFails)

    asyncio.run(scenario())

    assert len(attempts) == 3
    assert budget.calls == 2
