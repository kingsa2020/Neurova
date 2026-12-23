# -*- coding: utf-8 -*-
"""Core F-25：ShutdownGuard 崩溃恢复走真实会话布局，且只恢复用户消息。"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from neurova.core.agent_workspaces import get_agent_sessions_dir
from neurova.recovery.shutdown_guard import ShutdownGuard


class _Memory:
    def __init__(self):
        self.items = []

    def remember(self, content):
        self.items.append(content)
        return len(self.items)


class _Agent:
    def __init__(self):
        self.memory_manager = _Memory()


def testRecoveryScansRealAgentSessionsDir(tmp_path):
    agentId = "main"
    sessionsDir = get_agent_sessions_dir(agentId)
    sessionsDir.mkdir(parents=True, exist_ok=True)
    crashTime = datetime.now(timezone.utc) - timedelta(hours=1)
    payload = {
        "agent_id": agentId,
        "session_id": "s1",
        "messages": [
            {"role": "user", "content": "lost-user", "timestamp": (crashTime + timedelta(minutes=5)).isoformat()},
            {"role": "assistant", "content": "lost-assistant", "timestamp": (crashTime + timedelta(minutes=6)).isoformat()},
        ],
    }
    (sessionsDir / "session_s1_2026-12-23.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )
    guard = ShutdownGuard(workspace_dir=str(tmp_path / "shutdown"))
    agent = _Agent()
    result = guard.recover_from_sessions({"main": agent}, crash_time=crashTime)
    assert result["recovered"] == 1
    assert agent.memory_manager.items == ["lost-user"], "只应恢复用户消息，assistant 文本不得记成记忆"


def testLifecycleLogsHonestShutdownOutcome():
    from pathlib import Path
    src = Path("neurova/api/app_lifecycle.py").read_text(encoding="utf-8")
    assert "sentinel 已摘除" not in src or "clean_shutdown" in src, \
        "关停日志必须按 graceful_shutdown 返回的 clean_shutdown 分支，不得无条件声称已摘除"
