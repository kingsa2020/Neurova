# -*- coding: utf-8 -*-
"""Agent 持久配置读取与 AgentConfig 重建适配器（F-20 / F-41 单源）。

启动路径（默认 Agent 与已存盘 Agent 装载）此前各写一份字段映射：
- `_agent_config_from_saved` 漏 `group_id`/`personality`/`constitution`/`tts_engine`；
- `app_state._initialize_components` 的默认 Agent 只读 name/model/provider/description，
  owner/group/人格/宪法/温度/最大令牌/TTS 全部丢弃，重启后非 admin 被属主门拒绝。

本模块收口两端共用：
- `loadAgentSavedConfig`：workspace `agent_config.json` 主档 + `agents.json` 登记补缺字段；
- `agentConfigFromSaved`：全部持久字段 → `AgentConfig` 的唯一构造入口。
"""
from __future__ import annotations

import json
from typing import Any, Dict

from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = ["agentConfigFromSaved", "loadAgentSavedConfig"]

#: 登记面可回填的字段（agents.json 顶层或 config 子字典）
_REGISTRY_FALLBACK_FIELDS = (
    "name", "description", "owner_user_id", "model", "provider", "group_id",
    "personality", "constitution", "tts_engine",
)


def loadAgentSavedConfig(agent_id: str) -> Dict[str, Any]:
    """读取 agent 持久配置（F-20/F-41 单源）：workspace 主档 + 登记面补缺。

    - workspace `agent_config.json` 为写入侧主档（`_save_agent_config` 落全字段），
      既有键值（含显式空值）优先保留；
    - `data/agents/agents.json` 登记记录仅在 workspace 缺键/None 时回填基础字段，
      覆盖旧格式配置与只登记未落盘文件的 agent。
    """
    from neurova.core.agent_workspaces import get_agent_config_path

    merged: Dict[str, Any] = {}
    config_path = get_agent_config_path(agent_id)
    if config_path.exists():
        try:
            with open(config_path, encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                merged.update(raw)
        except Exception as e:  # noqa: BLE001 - 坏文件按空配置继续，登记面仍可补缺
            logger.warning("读取 Agent '%s' workspace 配置失败: %s", agent_id, e)

    try:
        from neurova.agent_config import get_config_manager

        registered = get_config_manager().get_agent(agent_id) or {}
    except Exception as e:  # noqa: BLE001 - 登记面不可用不阻断启动读取
        logger.debug("读取 Agent '%s' 登记配置失败: %s", agent_id, e)
        registered = {}

    if isinstance(registered, dict):
        reg_config = registered.get("config")
        fallback_sources = [registered]
        if isinstance(reg_config, dict):
            fallback_sources.append(reg_config)
        for key in _REGISTRY_FALLBACK_FIELDS:
            if key in merged and merged.get(key) is not None:
                continue
            for source in fallback_sources:
                value = source.get(key)
                if value not in (None, ""):
                    merged[key] = value
                    break
    return merged


def agentConfigFromSaved(
    cfg: Dict[str, Any],
    agent_id: str,
    workspace_path: str,
    *,
    defaultName: str = "",
    defaultModel: str = "gpt-4",
    defaultProvider: str = "",
):
    """从持久化 dict 构造 AgentConfig（F-20/F-41 单源，补齐全部持久字段）。"""
    from neurova.agent_core import AgentConfig

    # 最大令牌：0=跟随模型能力。旧版落盘未区分显式与自动解析值，4096 是当年
    # DEFAULT_MAX_TOKENS 兜底（非用户选择），按自动哨兵迁移；其余正值保持显式。
    _savedMaxTokens = int(cfg.get("max_tokens") or 0)
    _explicitRaw = cfg.get("max_tokens_explicit")
    if _explicitRaw is None:
        _maxTokens = 0 if _savedMaxTokens == 4096 else _savedMaxTokens
    else:
        _maxTokens = _savedMaxTokens if bool(_explicitRaw) else 0

    return AgentConfig(
        name=cfg.get("name") or defaultName,
        agent_id=agent_id,
        workspace_path=workspace_path,
        llm_model=cfg.get("model") or defaultModel,
        llm_provider=cfg.get("provider") or defaultProvider,
        # 温度：落盘值显式覆盖；未落盘（None）走记忆设置全局默认 llm.temperature
        llm_temperature=(
            float(cfg["temperature"]) if cfg.get("temperature") is not None else None
        ),
        # 最大令牌：落盘值显式覆盖；0/旧默认兜底走模型自动适配
        max_tokens=_maxTokens,
        owner_user_id=cfg.get("owner_user_id") or None,
        group_id=cfg.get("group_id") or None,
        description=cfg.get("description") or "",
        personality=cfg.get("personality") or "",
        constitution=cfg.get("constitution") or "",
        enable_tts=bool(cfg.get("enable_tts", False)),
        tts_engine=cfg.get("tts_engine") or "auto",
        tts_voice=cfg.get("tts_voice") or "zh-CN-XiaoxiaoNeural",
        tts_speed=float(cfg.get("tts_speed", 1.0) or 1.0),
        tts_pitch=float(cfg.get("tts_pitch", 1.0) or 1.0),
    )
