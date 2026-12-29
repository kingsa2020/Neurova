"""
模型上下文窗口统一查询（llmrouter 层单一来源）— 2026-09-10

用户要求：上下文窗口大小按模型真实能力自动调节，而非系统写死；
收敛到 llmrouter 层。

此前断链：ContextPool.get_token_budget_for_model 的"元数据优先"路径只遍历
models/discovered_models（字符串列表，无 context_window）——真实窗口值存在
provider.model_metadata dict（服务商发现/文档维护）里从未被查询，实际恒走
过时静态表（gpt-4=32000 等旧值）。

统一入口 resolve_model_context_window 的优先级：
1. provider.model_metadata（真实元数据；4096=占位哨兵视为未知）
2. capability_detector.MODEL_PRESETS（族级预埋档案）
3. model_limits.MODEL_CONTEXT_WINDOWS（服务商文档精确表）
4. 保守默认 16000
"""
import logging
from types import SimpleNamespace
from unittest.mock import patch

import pytest


class _ListOnlyProviderManager:
    """只暴露公开 list_providers() 的 provider_manager 替身（P2-4）。

    旧替身同时挂 ``MagicMock.providers`` 与 ``list_providers.return_value``，
    把「生产代码读不存在的 providers 属性 → 循环恒空转」的断链掩盖成假绿；
    替身只保留真实业务对象有的公开读法。
    """

    def __init__(self, providers):
        self._items = list(providers)
        self.list_calls = 0

    def list_providers(self):
        self.list_calls += 1
        return list(self._items)


def _mk_pm(metadata_map):
    """构造只含公开读法的 provider_manager 替身。

    metadata_map: {model_id: context_window or None}
    """
    provider = SimpleNamespace(
        model_metadata={
            mid: ({} if w is None else {"context_window": w})
            for mid, w in metadata_map.items()
        },
        models=list(metadata_map.keys()),
        discovered_models=[],
        default_model=None,
    )
    return _ListOnlyProviderManager([provider])


class TestResolveModelContextWindow:
    def test_provider_metadata_first(self):
        """真实元数据最高优先（gpt-4o 在静态表=32000 旧值，元数据 200000 应胜出）。"""
        from neurova.llm.llm_router import resolve_model_context_window

        pm = _mk_pm({"my-custom-model": 200_000})
        with patch("neurova.llm.provider_manager.get_provider_manager", return_value=pm):
            assert resolve_model_context_window("my-custom-model") == 200_000
        assert pm.list_calls == 1, "必须走公开 list_providers() 读取服务商"

    def test_metadata_placeholder_4096_treated_unknown(self):
        """元数据 4096 占位哨兵 → 视为未知，落 preset/model_limits。"""
        from neurova.llm.llm_router import resolve_model_context_window

        pm = _mk_pm({"gpt-4o": 4096})
        with patch("neurova.llm.provider_manager.get_provider_manager", return_value=pm):
            # gpt-4o 在 MODEL_CONTEXT_WINDOWS = 128_000
            assert resolve_model_context_window("gpt-4o") == 128_000

    def test_preset_family_fallback(self):
        """族级预埋命中：deepseek-chat（MODEL_PRESETS 65536）。"""
        from neurova.llm.llm_router import resolve_model_context_window

        pm = _mk_pm({})
        with patch("neurova.llm.provider_manager.get_provider_manager", return_value=pm):
            assert resolve_model_context_window("deepseek-chat") == 65_536

    def test_model_limits_exact_table(self):
        """预埋档案命中：glm-4-flash → glm-4 族级 preset 131072。"""
        from neurova.llm.llm_router import resolve_model_context_window

        pm = _mk_pm({})
        with patch("neurova.llm.provider_manager.get_provider_manager", return_value=pm):
            assert resolve_model_context_window("glm-4-flash") == 131_072  # 族级预埋 glm-4 命中（131072）

    def test_unknown_model_conservative_default(self):
        """完全未知模型 → 保守默认 16000（宁可早压缩不可撑爆）。"""
        from neurova.llm.llm_router import resolve_model_context_window

        pm = _mk_pm({})
        with patch("neurova.llm.provider_manager.get_provider_manager", return_value=pm):
            assert resolve_model_context_window("totally-unknown-model-xyz") == 16_000

    def test_substring_match_for_routed_variant(self):
        """路由变体名（如 DeepSeek-V4-Flash）按子串命中元数据条目。"""
        from neurova.llm.llm_router import resolve_model_context_window

        pm = _mk_pm({"DeepSeek-V4-Flash": 222_000})
        with patch("neurova.llm.provider_manager.get_provider_manager", return_value=pm):
            assert resolve_model_context_window("DeepSeek-V4-Flash") == 222_000

    def test_provider_manager_failure_falls_through(self):
        """provider_manager 异常 → 不崩，走静态源。"""
        from neurova.llm.llm_router import resolve_model_context_window

        with patch(
            "neurova.llm.provider_manager.get_provider_manager",
            side_effect=RuntimeError("boom"),
        ):
            assert resolve_model_context_window("glm-4-flash") == 131_072  # 族级预埋 glm-4 命中（131072）

    def test_provider_manager_failure_logs_debug(self, caplog):
        """元数据源异常必须留 debug 记录（不得静默 pass）。"""
        from neurova.llm.llm_router import resolve_model_context_window

        with caplog.at_level(logging.DEBUG, logger="neurova.llm.llm_router"):
            with patch(
                "neurova.llm.provider_manager.get_provider_manager",
                side_effect=RuntimeError("boom-p2-4"),
            ):
                assert resolve_model_context_window("glm-4-flash") == 131_072
        assert any(
            "上下文窗口元数据读取失败" in record.getMessage() and "boom-p2-4" in record.getMessage()
            for record in caplog.records
        ), "provider_manager 异常必须 debug 记录原因，不得静默吞掉"


class TestRouterReadsCustomContextWindowFromRealManager:
    def test_custom_context_window_reaches_router(self, tmp_path, monkeypatch):
        """配置自定义 context_window 后，router 经公开 list_providers() 取到真实值。"""
        from neurova.llm.llm_router import resolve_model_context_window
        from neurova.llm.provider_manager import LLMProviderManager, reset_provider_manager

        reset_provider_manager()
        manager = LLMProviderManager(config={"config_path": str(tmp_path / "providers.json")})
        provider = manager.add_provider(
            name="RouterMeta",
            provider="openai",
            base_url="https://api.example.com/v1",
            api_key="sk-test-router-meta",
            models=["custom-window-model"],
        )
        manager.update_model_metadata(
            provider.id, "custom-window-model", {"context_window": 200_000}
        )
        monkeypatch.setattr(
            "neurova.llm.provider_manager.get_provider_manager", lambda *a, **k: manager
        )
        try:
            assert resolve_model_context_window("custom-window-model") == 200_000
        finally:
            reset_provider_manager()


class TestTokenBudgetViaUnifiedEntry:
    def test_pool_budget_uses_metadata_window(self):
        """ContextPool.get_token_budget_for_model 经统一入口吃真实元数据。"""
        from neurova.context_pool import ContextPool

        pm = _mk_pm({"DeepSeek-V4-Flash": 163_840})
        with patch("neurova.llm.provider_manager.get_provider_manager", return_value=pm):
            budget = ContextPool.get_token_budget_for_model("DeepSeek-V4-Flash")
        # 163840 × 0.6 = 98304（与静态兜底 131072×0.6 不同，可区分是否真查到元数据）
        assert budget == int(163_840 * 0.6)

    def test_pool_budget_fallback_static_table_when_no_metadata(self):
        """无元数据时：静态源兜底（glm-4-flash → 精确表 128000 → ×0.6）。"""
        from neurova.context_pool import ContextPool

        pm = _mk_pm({})
        with patch("neurova.llm.provider_manager.get_provider_manager", return_value=pm):
            budget = ContextPool.get_token_budget_for_model("glm-4-flash")
        assert budget == int(131_072 * 0.6)  # glm-4 族级 preset


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
