# -*- coding: utf-8 -*-
"""B7：usage-overview 会话活动聚合按摘要指纹做短 TTL 缓存，重复查询不重读消息文件。"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from neurova.api.endpoints import stats as stats_endpoint
from neurova.core.usage_history import reset_usage_history


@pytest.fixture(autouse=True)
def _clean_history():
    reset_usage_history()
    yield
    reset_usage_history()


class _SessionRepo:
    def __init__(self):
        self.sessions = [{
            "user_id": "u1",
            "agent_id": "a1",
            "session_id": "s1",
            "created_at": "2026-09-01T09:00:00",
            "updated_at": "2026-09-01T10:05:00",
            "total_messages": 2,
        }]
        self.messages = [
            {"role": "user", "timestamp": "2026-09-01T10:00:00"},
            {"role": "assistant", "timestamp": "2026-09-01T10:05:00"},
        ]
        self.historyCalls = 0

    def list_sessions(self, user_id="", agent_id=""):
        return [dict(s) for s in self.sessions if not user_id or s["user_id"] == user_id]

    def get_history(self, agent_id, session_id, max_messages=0):
        self.historyCalls += 1
        return list(self.messages)


@pytest.mark.asyncio
async def testRepeatedOverviewReusesSessionActivityCache(monkeypatch):
    repo = _SessionRepo()
    monkeypatch.setattr(
        "neurova.session_repository.get_session_repository", lambda: repo
    )

    res1 = await stats_endpoint.get_usage_overview(
        MagicMock(), days=7, trend_days=7, current_user={"user_id": "u1"}
    )
    assert repo.historyCalls == 1
    assert res1["summary"]["longest_session_seconds"] == 300

    res2 = await stats_endpoint.get_usage_overview(
        MagicMock(), days=7, trend_days=7, current_user={"user_id": "u1"}
    )
    assert repo.historyCalls == 1, (
        "相同摘要指纹的重复查询不应重新读取会话消息: %d 次" % repo.historyCalls
    )
    assert res2["summary"]["longest_session_seconds"] == 300
    assert res2["summary"]["active_days"] == res1["summary"]["active_days"]

    # 摘要变化（updated_at / total_messages）必须失效缓存重新取消息
    repo.sessions[0]["updated_at"] = "2026-09-01T10:20:00"
    repo.sessions[0]["total_messages"] = 3
    repo.messages.append({"role": "assistant", "timestamp": "2026-09-01T10:20:00"})

    res3 = await stats_endpoint.get_usage_overview(
        MagicMock(), days=7, trend_days=7, current_user={"user_id": "u1"}
    )
    assert repo.historyCalls == 2, "会话摘要变化后应重新读取消息"
    assert res3["summary"]["longest_session_seconds"] == 20 * 60
