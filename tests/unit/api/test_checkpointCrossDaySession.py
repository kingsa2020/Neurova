# -*- coding: utf-8 -*-
"""A11-04 红灯：`SessionManager.get_session` 缺省只读当天分片。

根因：get_session(agent_id, session_id) 默认取今天的分片；跨天会话返回空
SessionRecord → 检查点恢复的 `_current_session_owner` 取空后按 P0-08 回落
主管理员，随后 delete_session + save_message 重建把会话属主改写成管理员；
模型上下文镜像/工具结果读面等消费方也看不到跨天历史。
"""

from __future__ import annotations

import json

import pytest


@pytest.fixture()
def sm(tmp_path, monkeypatch):
    from neurova.session_manager import SessionManager

    monkeypatch.setenv("NEUROVA_SESSIONS_DIR", str(tmp_path / "sessions"))
    SessionManager._instance = None
    manager = SessionManager()
    yield manager
    SessionManager._instance = None


def _writeShard(sm, agent, sid, date, msgs, *, owner="owner-1", title="跨天标题"):
    path = sm._get_session_file(agent, sid, date)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "agent_id": agent,
        "session_id": sid,
        "session_date": date,
        "messages": msgs,
        "created_at": f"{date}T00:00:00",
        "updated_at": f"{date}T01:00:00",
        "total_messages": len(msgs),
        "title": title,
        "user_id": owner,
    }
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def testGetSessionAggregatesAllDateShards(sm):
    _writeShard(sm, "a1", "sess-x", "2026-12-14", [
        {"role": "user", "content": "昨天问", "timestamp": "2026-12-14T10:00:00"},
        {"role": "assistant", "content": "昨天答", "timestamp": "2026-12-14T10:00:01"},
    ])
    _writeShard(sm, "a1", "sess-x", "2026-12-15", [
        {"role": "user", "content": "今天问", "timestamp": "2026-12-15T10:00:00"},
    ], owner="")

    rec = sm.get_session("a1", "sess-x")
    assert [m.content for m in rec.messages] == ["昨天问", "昨天答", "今天问"]
    assert rec.user_id == "owner-1", "跨天聚合丢掉了早先分片的属主"
    assert rec.title == "跨天标题"
    assert rec.session_date == "2026-12-15"


def testGetSessionExplicitDateStillReadsThatShard(sm):
    _writeShard(sm, "a1", "sess-d", "2026-12-14", [
        {"role": "user", "content": "旧日", "timestamp": "2026-12-14T10:00:00"},
    ])
    rec = sm.get_session("a1", "sess-d", "2026-12-14")
    assert [m.content for m in rec.messages] == ["旧日"]
    assert rec.user_id == "owner-1"


def testCheckpointRecoveryPreservesCrossDayOwner(sm):
    from neurova.api.endpoints.agent_checkpoints_api import _apply_restore

    _writeShard(sm, "a1", "sess-cp", "2026-12-14", [
        {"role": "user", "content": "昨天的会话", "timestamp": "2026-12-14T10:00:00"},
    ], owner="owner-1")
    apply = _apply_restore("a1", "sess-cp")
    apply({"session_json": json.dumps({"messages": [
        {"role": "user", "content": "恢复消息"},
    ]}, ensure_ascii=False)})

    rec = sm.get_session("a1", "sess-cp")
    assert rec.user_id == "owner-1", "跨天恢复把会话属主改写成管理员"
    assert [m.content for m in rec.messages] == ["恢复消息"]
