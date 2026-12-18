# -*- coding: utf-8 -*-
"""F-27：settings 保存 advanced 后输出预算热应用应读取生产 agents 单源（get_app_state）。"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from neurova.api.endpoints import get_app_state, set_app_state, settings as settingsModule
from neurova.core import app_settings as appSettings


def _request():
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()),
                           state=SimpleNamespace(request_id="rid-f27"))


def testUpdateSettingsHotAppliesOutputBudgetToRegisteredAgents(monkeypatch, tmp_path):
    settingsPath = tmp_path / "app_settings.json"
    monkeypatch.setattr(appSettings, "_settings_path", lambda path=None: settingsPath)
    config = SimpleNamespace(max_tokens=appSettings.LLM_DEFAULT_MAX_TOKENS)
    agent = SimpleNamespace(llm_client=SimpleNamespace(config=config))
    previous = get_app_state()
    set_app_state({"agents": {"a1": agent}})
    try:
        body = settingsModule.UpdateSettingsRequest(
            settings={"advanced": {"max_output_tokens": 32768}}
        )
        asyncio.run(settingsModule.update_settings(
            _request(), body, admin={"user_id": "admin", "role": "admin"},
        ))
        assert config.max_tokens == 32768, "注册表内 agent 的输出预算未热应用"
    finally:
        set_app_state(previous if previous is not None else {})


def testUpdateSettingsHotApplyKeepsExplicitAgentBudget(monkeypatch, tmp_path):
    settingsPath = tmp_path / "app_settings.json"
    monkeypatch.setattr(appSettings, "_settings_path", lambda path=None: settingsPath)
    config = SimpleNamespace(max_tokens=8192)
    agent = SimpleNamespace(llm_client=SimpleNamespace(config=config))
    previous = get_app_state()
    set_app_state({"agents": {"a1": agent}})
    try:
        body = settingsModule.UpdateSettingsRequest(
            settings={"advanced": {"max_output_tokens": 32768}}
        )
        asyncio.run(settingsModule.update_settings(
            _request(), body, admin={"user_id": "admin", "role": "admin"},
        ))
        assert config.max_tokens == 8192
    finally:
        set_app_state(previous if previous is not None else {})
