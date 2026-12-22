# -*- coding: utf-8 -*-
"""Agent 身份解析唯一访问器（F-04）。

真实 Agent 没有裸 `agent_id` 属性，身份事实源在 `AgentConfig.agent_id`；
测试替身可能只设 `agent.agent_id`。统一从这里解析（只接受非空字符串，
防止 MagicMock 的 auto-attr 被当成真身份），调用方不再各写一份
`getattr(agent, "agent_id", ...)`。
"""
from __future__ import annotations

from typing import Any


def resolveAgentId(agent: Any, default: str = "") -> str:
    """返回 agent 的字符串身份；无可用身份时返回 default。"""
    if agent is None:
        return default
    config = getattr(agent, "config", None)
    for candidate in (
        getattr(config, "agent_id", None),
        getattr(agent, "agent_id", None),
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate
    return default


__all__ = ["resolveAgentId"]
