"""单元测试：neurova/skills/agent_skill_manager.py

测试 Agent 技能管理器：AgentSkillManager
"""
import asyncio
import unittest
from unittest.mock import MagicMock, patch

import sys
import os

# 添加项目根目录到路径
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')))

from neurova.skills.agent_skill_manager import AgentSkillManager
from neurova.skills.market_searcher import SearchResult
from neurova.skills.skill_need_analyzer import SkillNeedAnalyzer, SkillAcquisitionResult


class _ContractSearcher:
    """按 SkillMarketSearcher.search_all_markets 真实签名记录调用（非 MagicMock 替身）"""

    def __init__(self):
        self.results = []
        self.markets = [{"name": "github"}, {"name": "clawhub"}]
        self.search_calls = []

    def search_all_markets(self, query, limit_per_market=10, markets=None):
        self.search_calls.append({
            "query": query,
            "limit_per_market": limit_per_market,
            "markets": markets,
        })
        return list(self.results)

    def list_markets(self):
        return list(self.markets)


class TestAgentSkillManager(unittest.TestCase):
    """测试 AgentSkillManager 类"""

    def setUp(self):
        """测试前设置"""
        # 模拟依赖
        self.mock_decomposer = MagicMock()
        self.contract_searcher = _ContractSearcher()
        self.mock_importer = MagicMock()

        # 创建管理器
        with patch('neurova.skills.task_decomposer.TaskDecomposer', return_value=self.mock_decomposer), \
             patch('neurova.skills.skill_need_analyzer.SkillNeedAnalyzer', return_value=MagicMock(spec=SkillNeedAnalyzer)) as mock_analyzer_class, \
             patch('neurova.skills.market_searcher.SkillMarketSearcher', return_value=self.contract_searcher), \
             patch('neurova.skills.hub_client.SkillHubClient', return_value=self.mock_importer):
            self.manager = AgentSkillManager(
                agent_id="test-agent",
                auto_acquire=True,
            )
            self.mock_analyzer = self.manager.analyzer

    def test_init(self):
        """测试初始化"""
        self.assertEqual(self.manager.agent_id, "test-agent")
        self.assertTrue(self.manager.auto_acquire)
        self.assertIsNotNone(self.manager.decomposer)
        self.assertIsNotNone(self.manager.analyzer)
        self.assertIsNotNone(self.manager.searcher)
        self.assertIsNotNone(self.manager.importer)

    def test_analyze_task(self):
        """测试分析任务"""
        # 模拟 analyzer.analyze_and_acquire 返回结果
        self.mock_analyzer.analyze_and_acquire.return_value = {
            "results": [MagicMock(skill_name="skill1", success=True, source="market", version="1.0.0", error=None)],
        }

        # 执行分析
        result = asyncio.run(self.manager.analyze_task("实现一个计算器"))

        # 验证
        self.assertIn("skills_needed", result)
        self.assertTrue(result["success"])
        self.assertTrue(self.mock_analyzer.analyze_and_acquire.called)

    def test_analyze_task_with_context(self):
        """测试分析任务（带上下文）"""
        context = {"user": "test", "priority": "high"}
        self.mock_analyzer.analyze_and_acquire.return_value = {
            "results": [MagicMock(skill_name="skill1", success=True, source="market", version="1.0.0", error=None)],
        }

        result = asyncio.run(self.manager.analyze_task("实现一个计算器", context))

        self.assertIn("skills_needed", result)
        self.assertTrue(self.mock_analyzer.analyze_and_acquire.called)

    def test_search_skill_in_markets(self):
        """测试在市场中搜索技能"""
        # 真实签名契约替身返回搜索结果
        self.contract_searcher.results = [
            SearchResult(skill_name="test/skill1", description="Skill 1", market="github", url="https://example.com/1"),
            SearchResult(skill_name="test/skill2", description="Skill 2", market="clawhub", url="https://example.com/2"),
        ]

        # 执行搜索
        results = self.manager.search_skill("calculator", markets=["github"], limit_per_market=10)

        # 验证
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0].skill_name, "test/skill1")
        self.assertEqual(results[1].skill_name, "test/skill2")
        self.assertEqual(self.contract_searcher.search_calls, [{
            "query": "calculator",
            "limit_per_market": 10,
            "markets": ["github"],
        }])

    def test_search_skill_in_markets_with_market_filter(self):
        """测试在指定市场中搜索技能"""
        self.contract_searcher.results = [
            SearchResult(skill_name="test/skill1", description="Skill 1", market="github", url="https://example.com/skill1"),
        ]

        results = self.manager.search_skill(
            "calculator",
            markets=["github"],
            limit_per_market=5,
        )

        self.assertEqual(len(results), 1)
        self.assertEqual(self.contract_searcher.search_calls, [{
            "query": "calculator",
            "limit_per_market": 5,
            "markets": ["github"],
        }])

    def test_retired_methods_are_gone(self):
        """审计 §3.4-9：acquire_skill / suggest_skills_for_task 生产零调用，
        已方法级退役——不许悄悄复活（复活即回到"测试以 inspect 断言引用"
        的死码形态）。"""
        self.assertFalse(hasattr(self.manager, "acquire_skill"))
        self.assertFalse(hasattr(self.manager, "suggest_skills_for_task"))

    def test_get_skill_status(self):
        """测试获取技能状态"""
        # 模拟 skill_registry.list_skills 返回结果
        mock_skill = MagicMock()
        mock_skill.name = "skill1"

        self.manager.skill_registry = MagicMock()
        self.manager.skill_registry.list_skills.return_value = [mock_skill]

        # 模拟 searcher.list_markets 返回结果
        self.contract_searcher.markets = [
            {"name": "github"},
            {"name": "clawhub"},
        ]

        # 执行获取状态
        status = self.manager.get_skill_status()

        # 验证
        self.assertEqual(status["agent_id"], "test-agent")
        self.assertEqual(status["auto_acquire"], True)
        self.assertEqual(len(status["skills"]), 1)
        self.assertEqual(status["available_markets"], self.contract_searcher.markets)


if __name__ == "__main__":
    unittest.main()
