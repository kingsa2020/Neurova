# -*- coding: utf-8 -*-
"""Core F-33：LLM 定价/成本估算单源。

同一 usage 经 `/usage` 的 `TokenUsageAccounting.estimate_cost_for` 与
`/budget` 的 `_calculate_cost_from_usage` 必须得到同一金额；价格表只允许
`models/cost_tracking.py` 一份。
"""
from __future__ import annotations

import ast
from pathlib import Path

from neurova.core.usage_accounting import TokenUsageAccounting
from neurova.models.cost_tracking import LLMProvider, _calculate_cost_from_usage

REPO = Path(__file__).resolve().parents[3]


class TestSameUsageSameCost:
    def testGpt4oCostsMatchAcrossEstimators(self):
        usage = {"prompt_tokens": 1200, "completion_tokens": 300}
        fromBudget = _calculate_cost_from_usage(LLMProvider.OPENAI, "gpt-4o", usage)
        fromUsage = TokenUsageAccounting.estimate_cost_for("gpt-4o", 1200, 300)
        assert fromBudget == fromUsage > 0

    def testDeepSeekCostsMatchAcrossEstimators(self):
        usage = {"prompt_tokens": 1000, "completion_tokens": 100}
        fromBudget = _calculate_cost_from_usage("deepseek", "deepseek-chat", usage)
        fromUsage = TokenUsageAccounting.estimate_cost_for("deepseek-chat", 1000, 100)
        assert fromBudget == fromUsage > 0

    def testProviderReportedWinsInSharedEstimator(self):
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "provider_reported_cost_usd": 0.42}
        assert _calculate_cost_from_usage(LLMProvider.OPENAI, "gpt-4o", usage) == 0.42

    def testUnknownModelZeroInBoth(self):
        usage = {"prompt_tokens": 10, "completion_tokens": 5}
        assert _calculate_cost_from_usage("ghost-provider", "ghost-model", usage) == 0.0
        assert TokenUsageAccounting.estimate_cost_for("ghost-model", 10, 5) == 0.0


class TestSinglePriceTableSource:
    def testUsageAccountingHasNoOwnPricingTable(self):
        src = (REPO / "neurova" / "core" / "usage_accounting.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        for node in tree.body:
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                name = node.target.id if isinstance(node, ast.AnnAssign) else getattr(node.targets[0], "id", "")
                assert "PRICING" not in name.upper(), f"usage_accounting 仍自带价目表 {name}"

    def testPriceTableLivesOnlyInCostTracking(self):
        hits = []
        for p in (REPO / "neurova").rglob("*.py"):
            txt = p.read_text(encoding="utf-8", errors="ignore")
            if "PRICE_TABLES =" in txt or "PRICE_TABLES=" in txt:
                hits.append(str(p.relative_to(REPO)).replace("\\", "/"))
        assert hits == ["neurova/models/cost_tracking.py"], hits
