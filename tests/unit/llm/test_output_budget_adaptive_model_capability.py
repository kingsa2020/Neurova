# -*- coding: utf-8 -*-
"""单次回复输出预算自适应模型能力（2026-12-19 用户拍板）。

口径：
- `llm_config.max_tokens` 默认 / 0 = 跟随所选模型的输出能力上限；
- 模型能力来源：provider 模型元数据（含服务商原始 metadata 里的 max_output_tokens /
  max_completion_tokens）> 静态目录 > 兜底；
- 去掉 131072 / 200000 / 65536 等固定上限：显式值只受模型真实能力约束，
  模型能力未知时不施加上限；
- 全局 `advanced.max_output_tokens` 只给能力未知的模型兜底，不覆盖已知模型能力。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from neurova.llm import model_limits as ml


@pytest.fixture(autouse=True)
def _clearMirror():
    ml.clear_persisted_output_limits()
    yield
    ml.clear_persisted_output_limits()


class TestNoFixedOutputCaps:
    def test_default_config_follows_model_sentinel(self):
        from neurova.llm_client import LLMConfig

        assert LLMConfig().max_tokens == 0, "0=跟随模型能力，不再用 131072 固定默认"

    def test_global_default_is_follow_model(self):
        from neurova.core import app_settings as asm

        assert asm.LLM_DEFAULT_MAX_TOKENS == 0
        assert asm.ADVANCED_DEFAULTS["max_output_tokens"] == 0

    def test_persisted_capability_not_capped_at_200k(self):
        ml.set_persisted_output_limit("p", "big-model", 384000)
        assert ml.get_model_max_tokens("big-model", "p") == 384000

    def test_unknown_model_explicit_value_has_no_global_ceiling(self):
        assert ml.clamp_max_tokens(500000, "totally-unknown-model") == 500000

    def test_known_model_capability_still_bounds_explicit(self):
        ml.set_persisted_output_limit("p", "big-model", 384000)
        assert ml.clamp_max_tokens(500000, "big-model", "p") == 384000
        assert ml.clamp_max_tokens(4096, "big-model", "p") == 4096

    def test_raised_budget_has_no_65536_ceiling_and_never_shrinks(self):
        from neurova.agent.loops.openai_loop import _raised_output_budget

        assert _raised_output_budget(40000) == 80000, "不再被 65536 硬顶截断"
        assert _raised_output_budget(384000) == 768000
        assert _raised_output_budget(131072) >= 131072


class TestNestedProviderCapability:
    def test_provider_metadata_nested_output_capability_is_synced(self, tmp_path):
        config_path = tmp_path / "providers.json"
        config_path.write_text(
            json.dumps(
                {
                    "providers": [
                        {
                            "id": "agg",
                            "name": "Aggregator",
                            "provider": "openai",
                            "base_url": "https://agg.example.com/v1",
                            "models": ["Mega-Model"],
                            "model_metadata": {
                                "Mega-Model": {
                                    "max_tokens": 4096,
                                    "context_window": 4096,
                                    "max_output_tokens": None,
                                    "metadata": {
                                        "context_length": 1048576,
                                        "max_output_tokens": 384000,
                                    },
                                }
                            },
                        }
                    ],
                    "default_provider_id": None,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        from neurova.llm.provider_manager import LLMProviderManager

        LLMProviderManager(config={"config_path": str(config_path)})
        assert ml.get_model_max_tokens("Mega-Model", "agg") == 384000


class TestRequestAssembly:
    def test_auto_config_uses_model_capability_in_request(self):
        pytest.importorskip("openai")
        from neurova.llm_client import LLMClient, LLMConfig

        ml.set_persisted_output_limit("agg", "Mega-Model", 384000)
        client = LLMClient(
            LLMConfig(model="Mega-Model", api_key="sk-test", base_url="https://agg.example.com/v1"),
            provider_id="agg",
        )
        params = client._build_request_params([{"role": "user", "content": "hi"}])
        assert params["max_tokens"] == 384000

    def test_explicit_larger_than_capability_clamped_to_model_limit(self):
        pytest.importorskip("openai")
        from neurova.llm_client import LLMClient, LLMConfig

        ml.set_persisted_output_limit("agg", "Mega-Model", 384000)
        client = LLMClient(
            LLMConfig(
                model="Mega-Model",
                api_key="sk-test",
                base_url="https://agg.example.com/v1",
                max_tokens=500000,
            ),
            provider_id="agg",
        )
        params = client._build_request_params([{"role": "user", "content": "hi"}])
        assert params["max_tokens"] == 384000

    def test_resolve_request_max_tokens_helper(self):
        assert hasattr(ml, "resolve_request_max_tokens"), "需要统一请求预算解析单源"
        ml.set_persisted_output_limit("p", "m", 384000)
        assert ml.resolve_request_max_tokens("m", "p", 0) == 384000
        assert ml.resolve_request_max_tokens("m", "p", None) == 384000
        assert ml.resolve_request_max_tokens("m", "p", 65536) == 65536
        assert ml.resolve_request_max_tokens("m", "p", 500000) == 384000
        assert ml.resolve_request_max_tokens("unknown-x", "", 300000) == 300000


class TestAgentFollowsModel:
    def test_global_flag_does_not_cap_known_model_at_request_time(self):
        pytest.importorskip("openai")
        from neurova.llm_client import LLMClient, LLMConfig

        ml.set_persisted_output_limit("agg", "Mega-Model", 384000)
        cfg = LLMConfig(
            model="Mega-Model",
            api_key="sk-test",
            base_url="https://agg.example.com/v1",
            max_tokens=128000,
        )
        cfg._global_output_budget_applied = True
        client = LLMClient(cfg, provider_id="agg")
        params = client._build_request_params([{"role": "user", "content": "hi"}])
        assert params["max_tokens"] == 384000, "启动顺序竞态下全局兜底值不得变成硬限"

    def test_agent_config_auto_keeps_follow_model_sentinel(self, tmp_path):
        from neurova.agent_core import AgentConfig

        cfg = AgentConfig(
            workspace_path=str(tmp_path / "ws"),
            llm_model="totally-unknown-model",
            llm_provider="p",
        )
        assert cfg.llm_config.max_tokens == 0, "自动模式必须保留哨兵，不能冻结成构造期查到的固定值"

    def test_global_default_does_not_override_known_model_capability(self, tmp_path):
        from neurova.core import app_settings as asm

        settings_file = tmp_path / "app_settings.json"
        asm.save_app_settings("advanced", {"max_output_tokens": 128000}, settings_file)
        ml.set_persisted_output_limit("agg", "Mega-Model", 384000)

        class Cfg:
            model = "Mega-Model"
            max_tokens = 0

        cfg = Cfg()
        assert asm.apply_global_output_budget(cfg, settings_file) is False
        assert cfg.max_tokens == 0, "已知模型能力应优先于全局兜底值"


class TestLegacyAndUpdateMigration:
    def test_legacy_default_4096_migrates_to_follow_model(self, tmp_path):
        from neurova.api.agent_config_adapter import agentConfigFromSaved

        cfg = agentConfigFromSaved(
            {"name": "legacy", "model": "m", "provider": "p", "max_tokens": 4096},
            "legacy",
            str(tmp_path / "ws"),
        )
        assert cfg.llm_config.max_tokens == 0

    def test_explicit_flag_preserves_saved_value(self, tmp_path):
        from neurova.api.agent_config_adapter import agentConfigFromSaved

        cfg = agentConfigFromSaved(
            {"name": "explicit", "model": "m", "provider": "p", "max_tokens": 8192,
             "max_tokens_explicit": True},
            "explicit",
            str(tmp_path / "ws"),
        )
        assert cfg.llm_config.max_tokens == 8192
        assert cfg.max_tokens_explicit is True

    def test_zero_config_value_resets_to_auto(self):
        from neurova.api.endpoints.agent import _max_tokens_from_body_config

        assert _max_tokens_from_body_config({"max_tokens": 0}) == 0
        assert _max_tokens_from_body_config({"max_tokens": -1}) is None
        assert _max_tokens_from_body_config({}) is None
