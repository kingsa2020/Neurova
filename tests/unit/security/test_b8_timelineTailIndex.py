# -*- coding: utf-8 -*-
"""B8：时间线尾部读取走行偏移索引，只解析分页窗口而非整份 JSONL。"""
from __future__ import annotations

import json

import pytest

from neurova.session_manager import SessionManager


@pytest.fixture()
def sm(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_SESSIONS_DIR", str(tmp_path / "sessions"))
    SessionManager._instance = None
    mgr = SessionManager()
    yield mgr
    SessionManager._instance = None


def testTimelineTailReadUsesOffsetIndexAndParsesOnlyWindow(sm, monkeypatch):
    agent, sid = "a1", sm.create_session(agent_id="a1", user_id="u1")
    for i in range(200):
        assert sm.append_timeline_event(agent, sid, {"type": "chunk", "content": str(i)})
    path = sm._get_timeline_file(agent, sid)
    idx = path.with_name(path.name + ".idx")
    assert idx.exists() and idx.stat().st_size == 200 * 16

    loads = []
    realLoads = json.loads

    def countingLoads(*args, **kwargs):
        loads.append(args[0] if args else None)
        return realLoads(*args, **kwargs)

    monkeypatch.setattr("neurova.session_manager.json.loads", countingLoads)
    page = sm.readTimelinePage(agent, sid, limit=3, offset=0)
    assert page["total"] == 200
    assert [e["content"] for e in page["events"]] == ["197", "198", "199"]
    assert len(loads) == 3, (
        f"索引读取仍逐行解析全量事件（json.loads {len(loads)} 次，应仅 3 次）")

    page2 = sm.readTimelinePage(agent, sid, limit=2, offset=5)
    assert page2["total"] == 200
    assert [e["content"] for e in page2["events"]] == ["198", "199"]


def testStaleIndexFallsBackToStreamingScan(sm, monkeypatch):
    agent, sid = "a2", sm.create_session(agent_id="a2", user_id="u1")
    for i in range(3):
        sm.append_timeline_event(agent, sid, {"type": "chunk", "content": str(i)})
    path = sm._get_timeline_file(agent, sid)
    with open(path, "a", encoding="utf-8") as f:
        f.write("{broken\n")
        f.write('{"type":"done","content":"end"}\n')
    page = sm.readTimelinePage(agent, sid, limit=2, offset=0)
    assert page["total"] == 4
    assert [e["content"] for e in page["events"]] == ["2", "end"]
