"""WS 历史重放帧标记契约：前端据此区分历史重放与本轮实时事件。"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api.endpoints import session_sync
from neurova.sync.session_sync_manager import EventType, SessionEvent, get_session_sync_manager, reset_session_sync_manager
from tests.auth_headers import pinJwtSecret, wsTicket


@pytest.fixture
def client():
    pinJwtSecret()
    reset_session_sync_manager()
    app = FastAPI()
    app.include_router(session_sync.router, prefix="/api/v1/sync")
    yield TestClient(app)
    reset_session_sync_manager()


def testHistoryReplayFramesCarryReplayedAndLastMarker(client):
    manager = get_session_sync_manager()
    session = manager.register_or_create_session(session_id="s-replay-flag", user_id="u1", agent_id="default")
    session.add_event(SessionEvent(event_type=EventType.AGENT_STREAM_CHUNK, payload={"content": "半截"}))

    ticket = wsTicket("sync", "s-replay-flag", sub="u1")
    with client.websocket_connect(
        f"/api/v1/sync/ws/s-replay-flag?channel_type=web&ticket={ticket}"
    ) as ws:
        hello = ws.receive_json()
        assert hello["type"] == "sync_hello"
        frames = []
        while True:
            frame = ws.receive_json()
            frames.append(frame)
            if frame.get("replay_last"):
                break
        assert frames, "建连应重放历史帧"
        assert all(frame.get("replayed") is True for frame in frames)
        assert frames[-1]["replay_last"] is True
        assert sum(1 for frame in frames if frame.get("replay_last")) == 1
        assert any(frame.get("event_type") == "agent_stream_chunk" for frame in frames)
        # 后续实时事件不带重放标记
        import asyncio

        asyncio.run(manager.broadcast_event(
            "s-replay-flag",
            SessionEvent(event_type=EventType.AGENT_STREAM_CHUNK, payload={"content": "实时"}),
        ))
        live = ws.receive_json()
        assert live.get("event_type") == "agent_stream_chunk"
        assert not live.get("replayed")
        assert not live.get("replay_last")
