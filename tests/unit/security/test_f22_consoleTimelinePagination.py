# -*- coding: utf-8 -*-
"""F-22：console timeline 分页 total/offset 语义。

根因：`console_reads.getTimeline` 先以 `limit` 截断再整体 `offset` 切片，且 `total`
取截断后的长度；`SessionManager.read_timeline` 也不支持 offset。

契约：`offset` 跳过全量前 N 条；`limit>0` 取剩余范围内最近 N 条；`total` 恒为全量有效事件数。
"""
from __future__ import annotations

import asyncio

import pytest

from neurova.api.endpoints import console as console_module
from neurova.api.endpoints import console_reads
from neurova.session_manager import SessionManager


@pytest.fixture()
def isolatedSessions(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_SESSIONS_DIR", str(tmp_path / "sessions"))
    SessionManager._instance = None
    manager = SessionManager()
    yield manager
    SessionManager._instance = None


def _seed(manager: SessionManager, count: int = 4):
    agent = "a1"
    sid = manager.create_session(agent_id=agent, user_id="u1")
    for i in range(count):
        manager.append_timeline_event(agent, sid, {"type": "chunk", "content": str(i)})
    return agent, sid


def _wireConsole(monkeypatch, manager: SessionManager, agent: str):
    monkeypatch.setattr(console_module, "_get_user_id", lambda request, current_user=None: "u1")
    monkeypatch.setattr(console_module, "get_session_repository", lambda: manager)
    monkeypatch.setattr(
        console_module, "_find_session_target",
        lambda repo, sessionId, userId: {"agent_id": agent, "session_id": sessionId},
    )


def testManagerReadTimelineSupportsOffsetPage(isolatedSessions):
    agent, sid = _seed(isolatedSessions, 5)
    events = isolatedSessions.read_timeline(agent, sid, limit=2, offset=1)
    assert [e["content"] for e in events] == ["3", "4"]


def testManagerReadTimelinePageReportsFullTotal(isolatedSessions):
    agent, sid = _seed(isolatedSessions, 5)
    page = isolatedSessions.readTimelinePage(agent, sid, limit=2, offset=1)
    assert page["total"] == 5
    assert [e["content"] for e in page["events"]] == ["3", "4"]


def testEndpointLimitKeepsFullTotal(monkeypatch, isolatedSessions):
    agent, sid = _seed(isolatedSessions, 4)
    _wireConsole(monkeypatch, isolatedSessions, agent)
    result = asyncio.run(console_reads.getTimeline(sid, None, 2, 0, {"user_id": "u1"}))
    data = result["data"]
    assert data["total"] == 4
    assert [e["content"] for e in data["events"]] == ["2", "3"]


def testEndpointOffsetAppliedBeforeLimit(monkeypatch, isolatedSessions):
    agent, sid = _seed(isolatedSessions, 4)
    _wireConsole(monkeypatch, isolatedSessions, agent)
    result = asyncio.run(console_reads.getTimeline(sid, None, 2, 1, {"user_id": "u1"}))
    data = result["data"]
    assert data["total"] == 4
    assert [e["content"] for e in data["events"]] == ["2", "3"]


def testEndpointOffsetOnlyReturnsTail(monkeypatch, isolatedSessions):
    agent, sid = _seed(isolatedSessions, 4)
    _wireConsole(monkeypatch, isolatedSessions, agent)
    result = asyncio.run(console_reads.getTimeline(sid, None, 0, 2, {"user_id": "u1"}))
    data = result["data"]
    assert data["total"] == 4
    assert [e["content"] for e in data["events"]] == ["2", "3"]


def testEndpointOffsetBeyondEndEmptyWithFullTotal(monkeypatch, isolatedSessions):
    agent, sid = _seed(isolatedSessions, 4)
    _wireConsole(monkeypatch, isolatedSessions, agent)
    result = asyncio.run(console_reads.getTimeline(sid, None, 2, 10, {"user_id": "u1"}))
    data = result["data"]
    assert data["total"] == 4
    assert data["events"] == []
