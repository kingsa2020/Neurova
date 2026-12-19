# -*- coding: utf-8 -*-
"""B7 残余：analytics 同请求只扫一次会话摘要 + 按作用域 60s TTL 缓存。

- /analytics/usage 此前 _sessions() 与 home._aggregate_daily() 各调一次
  list_sessions()（单请求两次全量扫描）；
- /analytics/behavior 与重复轮询同样每次全量 list_sessions()；本批加挂仓库实例
  的短 TTL 缓存（按 global/user 作用域隔离），并让 usage 把快照透传给按天聚合。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from unittest.mock import MagicMock

import pytest

from neurova.api.endpoints import analytics
from neurova.core.usage_accounting import reset_usage_accounting


@pytest.fixture(autouse=True)
def _clean_globals():
    reset_usage_accounting()
    yield
    reset_usage_accounting()


class CountingSessionRepo:
    def __init__(self):
        today = datetime.now().strftime("%Y-%m-%d")
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        self._sessions = [
            {"session_id": "s1", "agent_id": "default", "user_id": "u1",
             "created_at": f"{today}T10:00:00", "total_messages": 5},
            {"session_id": "s2", "agent_id": "alt", "user_id": "u1",
             "created_at": f"{today}T11:00:00", "total_messages": 3},
            {"session_id": "s3", "agent_id": "default", "user_id": "u2",
             "created_at": f"{yesterday}T09:00:00", "total_messages": 1},
        ]
        self.listCalls = 0

    def list_sessions(self, agent_id: str = "", user_id: str = ""):
        self.listCalls += 1
        if user_id:
            return [dict(s) for s in self._sessions if s.get("user_id") == user_id]
        return [dict(s) for s in self._sessions]


def _install(monkeypatch, repo):
    monkeypatch.setattr(
        "neurova.session_repository.get_session_repository",
        lambda: repo,
    )
    return repo


@pytest.mark.asyncio
async def testUsageStatsScansSessionsOnceAndCachesAcrossEndpoints(monkeypatch):
    repo = _install(monkeypatch, CountingSessionRepo())
    admin = {"user_id": "1", "role": "admin"}

    first = await analytics.get_usage_stats(MagicMock(), period="week", current_user=admin)
    assert repo.listCalls == 1, f"/analytics/usage 单请求不应重复 list_sessions: {repo.listCalls}"

    second = await analytics.get_usage_stats(MagicMock(), period="week", current_user=admin)
    assert repo.listCalls == 1, f"同作用域 60s 内轮询应复用会话摘要缓存: {repo.listCalls}"

    behavior = await analytics.get_behavior_stats(MagicMock(), period="week", current_user=admin)
    assert repo.listCalls == 1, f"/analytics/behavior 应复用缓存: {repo.listCalls}"
    assert first["by_agent"] == second["by_agent"]
    assert sum(item["requests"] for item in behavior["peak_hours"]) == 3


@pytest.mark.asyncio
async def testCacheIsScopedByUserAndExpiresAfterTtl(monkeypatch):
    clock = {"now": 100.0}
    monkeypatch.setattr(analytics, "_monotonic", lambda: clock["now"])
    repo = _install(monkeypatch, CountingSessionRepo())
    admin = {"user_id": "1", "role": "admin"}
    user1 = {"user_id": "u1", "role": "user"}

    await analytics.get_usage_stats(MagicMock(), period="week", current_user=admin)
    assert repo.listCalls == 1
    await analytics.get_usage_stats(MagicMock(), period="week", current_user=user1)
    assert repo.listCalls == 2, "不同作用域不得共享会话摘要缓存"

    await analytics.get_usage_stats(MagicMock(), period="week", current_user=user1)
    assert repo.listCalls == 2, "同用户缓存命中不得重扫"

    clock["now"] = 161.0
    await analytics.get_usage_stats(MagicMock(), period="week", current_user=user1)
    assert repo.listCalls == 3, "60s TTL 到期后应重新扫描会话摘要"
