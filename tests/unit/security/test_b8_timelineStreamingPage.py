# -*- coding: utf-8 -*-
"""B8（部分）：readTimelinePage 流式逐行读，不整文件 read_text/全量留内存。"""
from __future__ import annotations

from pathlib import Path

import pytest

from neurova.session_manager import SessionManager


@pytest.fixture()
def sm(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_SESSIONS_DIR", str(tmp_path / "sessions"))
    SessionManager._instance = None
    mgr = SessionManager()
    yield mgr
    SessionManager._instance = None


def testReadTimelinePageStreamsAndKeepsPaginationSemantics(sm, monkeypatch):
    agent = "a1"
    sid = sm.create_session(agent_id=agent, user_id="u1")
    for i in range(5):
        sm.append_timeline_event(agent, sid, {"type": "chunk", "content": str(i)})
    tl = sm._get_timeline_file(agent, sid)
    with open(tl, "a", encoding="utf-8") as f:
        f.write("{broken\n")
        f.write("123\n")
        f.write('{"type": "done", "content": "end"}\n')

    def refuseFullRead(self, *args, **kwargs):
        raise AssertionError("时间线读取仍整文件 read_text（应由逐行流式读替代）")

    monkeypatch.setattr(Path, "read_text", refuseFullRead)
    page = sm.readTimelinePage(agent, sid, limit=2, offset=1)
    assert page["total"] == 6, "坏行/非 dict 行应跳过，total 为全量有效事件数"
    assert [e["content"] for e in page["events"]] == ["4", "end"]

    allEvents = sm.read_timeline(agent, sid)
    assert [e["content"] for e in allEvents] == ["0", "1", "2", "3", "4", "end"]
