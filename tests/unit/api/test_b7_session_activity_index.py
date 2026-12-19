# -*- coding: utf-8 -*-
"""B7 残余：usage-overview 冷启动不再逐会话读消息文件。

会话 sidecar 索引在写路径/重建时维护消息活动派生字段（activity_dates +
message_span_seconds），SessionRepository.list_session_activity 单点供
usage-overview 取会话类 KPI；索引新鲜时零会话文件解析。
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from neurova.api.endpoints import stats as stats_endpoint
from neurova.core.usage_history import reset_usage_history
from neurova.session_manager import SessionManager


@pytest.fixture(autouse=True)
def _cleanHistory():
    reset_usage_history()
    yield
    reset_usage_history()


@pytest.fixture
def repo(tmp_path):
    mgr = SessionManager()
    assert mgr._sessions_dir == tmp_path / "sessions"
    mgr._summary_cache.clear()
    mgr._feedback_cache.clear()
    if hasattr(mgr, "_sidecar_cache"):
        mgr._sidecar_cache.clear()
    yield mgr


def _writeSessionFile(agent_id: str, sid: str, day: str, messages: list) -> Path:
    d = Path(SessionManager._instance._sessions_dir) / agent_id
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"session_{sid}_{day}.json"
    p.write_text(
        json.dumps(
            {
                "agent_id": agent_id,
                "session_id": sid,
                "session_date": day,
                "messages": messages,
                "created_at": f"{day}T00:00:00",
                "updated_at": f"{day}T00:00:00",
                "total_messages": len(messages),
                "title": "测试会话",
                "user_id": "u1",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return p


class TestSidecarActivityIndex:
    def testActivityAggregatesAcrossDateFilesWithoutMessageReads(self, repo, monkeypatch):
        _writeSessionFile(
            "act",
            "s1",
            "2026-01-01",
            [
                {"role": "user", "content": "q1", "timestamp": "2026-01-01T09:00:00"},
                {"role": "assistant", "content": "a1", "timestamp": "2026-01-01T09:30:00"},
            ],
        )
        _writeSessionFile(
            "act",
            "s1",
            "2026-01-02",
            [{"role": "user", "content": "q2", "timestamp": "2026-01-02T10:00:00"}],
        )

        rows = repo.list_session_activity(agent_id="act", user_id="u1")
        assert len(rows) == 1
        row = rows[0]
        assert row["session_id"] == "s1"
        assert row["activity_dates"] == ["2026-01-01", "2026-01-02"]
        assert row["message_span_seconds"] == 25 * 3600, (
            "跨日期文件的消息时间跨度必须按最早→最晚消息计算，而非取单文件"
        )

        calls = {"n": 0}
        real_read = repo._read_session_file

        def counting_read(file_path):
            calls["n"] += 1
            return real_read(file_path)

        monkeypatch.setattr(repo, "_read_session_file", counting_read)
        rows2 = repo.list_session_activity(agent_id="act", user_id="u1")
        assert rows2 == rows
        assert calls["n"] == 0, "sidecar 索引新鲜时 list_session_activity 不得解析会话文件"

    def testIncrementalAppendMergesActivityWithPriorDateFiles(self, repo):
        sid = "inc1"
        _writeSessionFile(
            "inc",
            sid,
            "2026-01-01",
            [{"role": "user", "content": "old", "timestamp": "2026-01-01T09:00:00"}],
        )
        repo.list_session_activity(agent_id="inc", user_id="u1")

        assert repo.save_message("inc", sid, "user", "new", user_id="u1") is True
        rows = repo.list_session_activity(agent_id="inc", user_id="u1")
        assert len(rows) == 1
        assert set(rows[0]["activity_dates"]) == {"2026-01-01", date.today().isoformat()}
        assert rows[0]["message_span_seconds"] > 0

    def testDeleteRoundRecomputesActivity(self, repo):
        sid = "del1"
        _writeSessionFile(
            "del",
            sid,
            "2026-01-01",
            [
                {"role": "user", "content": "q1", "timestamp": "2026-01-01T09:00:00"},
                {"role": "assistant", "content": "a1", "timestamp": "2026-01-01T09:10:00"},
            ],
        )
        _writeSessionFile(
            "del",
            sid,
            "2026-01-02",
            [{"role": "user", "content": "q2", "timestamp": "2026-01-02T10:00:00"}],
        )
        before = repo.list_session_activity(agent_id="del", user_id="u1")[0]
        assert before["activity_dates"] == ["2026-01-01", "2026-01-02"]
        assert before["message_span_seconds"] == 25 * 3600

        deleted = repo.delete_round("del", sid, "2026-01-01T09:00:00")
        assert len(deleted) == 2
        after = repo.list_session_activity(agent_id="del", user_id="u1")[0]
        assert after["activity_dates"] == ["2026-01-02"], (
            "删除轮次后必须重算活动日期，不得保留已删消息的旧日期"
        )
        assert after["message_span_seconds"] == 0


class TestUsageOverviewConsumesActivityIndex:
    @pytest.mark.asyncio
    async def testUsesListSessionActivityWithoutGetHistory(self, monkeypatch):
        today = date.today().isoformat()
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        calls = {"history": 0, "sessions": 0}

        class _IndexedRepo:
            def list_session_activity(self, agent_id="", user_id=""):
                return [
                    {
                        "agent_id": "a1",
                        "session_id": "s1",
                        "activity_dates": sorted({yesterday, today}),
                        "message_span_seconds": 300,
                    }
                ]

            def get_history(self, agent_id, session_id, max_messages=0):
                calls["history"] += 1
                return [{"role": "user", "timestamp": f"{today}T09:00:00"}]

            def list_sessions(self, agent_id="", user_id=""):
                calls["sessions"] += 1
                return []

        monkeypatch.setattr(
            "neurova.session_repository.get_session_repository",
            lambda: _IndexedRepo(),
        )
        res = await stats_endpoint.get_usage_overview(
            MagicMock(), days=7, trend_days=7, current_user={"user_id": "u1"}
        )
        summary = res["summary"]
        assert summary["longest_session_seconds"] == 300
        assert summary["active_days"] == 2
        assert calls["history"] == 0, "有活动索引时不得逐会话读消息历史"
        assert calls["sessions"] == 0, "有活动索引时无需先全量列会话摘要"
