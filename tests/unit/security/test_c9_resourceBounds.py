# -*- coding: utf-8 -*-
"""C9：上传流式上限、通信消息有界、沙箱 session TTL/容量回收。

根因（2026-12-17 审计 C9 / F-33 / F-14 / F-03）：
- console upload 先 `await file.read()` 全量读入后再判 100MB；
  knowledge import / audio minutes 全量读入且无上限；
- agent_communication `_messages` 进程内 list 无限 append；
- sandbox `_SESSIONS` 无 TTL/容量回收（仅测试 reset 出口）。
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone

import pytest

os.environ.setdefault("NEUROVA_JWT_SECRET", "test_secret_for_c9_resource_bounds_0123456789")
os.environ.setdefault("NEUROVA_JWT_SECRET_KEY", "test_secret_for_c9_resource_bounds_0123456789")


class _ChunkedUpload:
    filename = "probe.bin"
    content_type = "application/octet-stream"

    def __init__(self, data: bytes, chunk: int = 4):
        self._data = data
        self._pos = 0
        self._chunk = chunk
        self.readCalls = 0

    async def read(self, size: int = -1):
        self.readCalls += 1
        if self._pos >= len(self._data):
            return b""
        remain = len(self._data) - self._pos
        step = remain if size is None or size < 0 else min(size, remain, self._chunk)
        chunk = self._data[self._pos : self._pos + step]
        self._pos += step
        return chunk


class TestConsoleUploadStreamingLimit:
    def testTooLargeUploadRejected413WithoutLeavingFile(self, tmp_path, monkeypatch):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from neurova.api.deps import get_current_user
        from neurova.api.endpoints import console as consoleModule
        from neurova.api.endpoints import console_files

        monkeypatch.setattr(consoleModule, "_CONSOLE_UPLOAD_DIR", tmp_path / "uploads")
        monkeypatch.setattr(console_files, "MAX_CONSOLE_UPLOAD_BYTES", 16)
        app = FastAPI()
        app.include_router(consoleModule.router, prefix="/api/v1/console")
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "u1", "role": "user"}

        with TestClient(app) as client:
            resp = client.post(
                "/api/v1/console/upload",
                files={"file": ("big.bin", b"x" * 64, "application/octet-stream")},
            )

        assert resp.status_code == 413, resp.text
        left = list((tmp_path / "uploads").rglob("*"))
        files = [p for p in left if p.is_file()]
        assert files == [], f"超限上传留下了半截文件：{files}"

    def testSmallUploadStillSucceeds(self, tmp_path, monkeypatch):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from neurova.api.deps import get_current_user
        from neurova.api.endpoints import console as consoleModule

        monkeypatch.setattr(consoleModule, "_CONSOLE_UPLOAD_DIR", tmp_path / "uploads")
        app = FastAPI()
        app.include_router(consoleModule.router, prefix="/api/v1/console")
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "u1", "role": "user"}

        with TestClient(app) as client:
            resp = client.post(
                "/api/v1/console/upload",
                files={"file": ("ok.bin", b"hello", "application/octet-stream")},
            )

        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["size"] == 5


class TestKnowledgeImportStreamingLimit:
    def testOversizeKnowledgeUploadRejected413(self, monkeypatch):
        from fastapi import HTTPException

        from neurova.api.endpoints import knowledge_ingestion as kb

        monkeypatch.setattr(kb, "MAX_KNOWLEDGE_UPLOAD_BYTES", 8)
        upload = _ChunkedUpload(b"0123456789abcdef")
        with pytest.raises(HTTPException) as raised:
            asyncio.run(kb.import_knowledge_file(
                upload, request=None, current_user={"user_id": "u1", "role": "admin"},
                agent_id="default", sync=True,
            ))
        assert raised.value.status_code == 413

    def testWithinLimitKnowledgeUploadStillReads(self, monkeypatch):
        from neurova.api.endpoints import knowledge_ingestion as kb

        monkeypatch.setattr(kb, "MAX_KNOWLEDGE_UPLOAD_BYTES", 64)
        upload = _ChunkedUpload(b"hello knowledge content")
        seen = {}

        def fakeImport(data, filename, agent_id, user, **kwargs):
            seen["data"] = data
            return [{"knowledge_id": "k1", "content": "hello knowledge content"}], "ok"

        monkeypatch.setattr(kb, "_import_file_data", fakeImport)
        result = asyncio.run(kb.import_knowledge_file(
            upload, request=None, current_user={"user_id": "u1", "role": "admin"},
            agent_id="default", sync=True,
        ))
        assert result["code"] == 0
        assert seen["data"] == b"hello knowledge content"


class TestAudioMinutesStreamingLimit:
    def testOversizeVoiceMinutesRejected413(self, monkeypatch):
        from fastapi import HTTPException

        from neurova.api.endpoints import audio

        monkeypatch.setattr(audio, "MAX_VOICE_MINUTES_UPLOAD_BYTES", 8)
        upload = _ChunkedUpload(b"0123456789abcdef")
        with pytest.raises(HTTPException) as raised:
            asyncio.run(audio.create_voice_minutes(upload, current_user={"user_id": "u1"}))
        assert raised.value.status_code == 413


class TestAgentCommunicationMessagesBounded:
    def testMessagesListCappedToNewest(self, monkeypatch):
        from neurova.api.endpoints import agent_communication_api as comm

        monkeypatch.setattr(comm, "MAX_COMMUNICATION_MESSAGES", 3)
        comm._messages.clear()
        try:
            for i in range(5):
                asyncio.run(comm.send_message(
                    comm.SendMessageRequest(target_agent_id="t", content={"text": str(i)}),
                    auth={"user_id": "u1"},
                ))
            assert len(comm._messages) == 3, f"消息列表无界增长：{len(comm._messages)}"
            assert [m["content"]["text"] for m in comm._messages] == ["2", "3", "4"]
        finally:
            comm._messages.clear()


class TestSandboxSessionTtlAndCap:
    @staticmethod
    def _session(sid: str, updated: datetime, created: datetime | None = None):
        ts = updated.isoformat()
        return {
            "id": sid, "name": sid, "image": "python:3.11-slim", "language": "python",
            "timeout": 300, "backend": "auto", "status": "running",
            "agent_id": None, "topic": None, "description": "", "max_steps": 10,
            "steps": [], "created_at": (created or updated).isoformat(),
            "updated_at": ts, "carrier": None,
        }

    def testExpiredSessionsReapedOnList(self, monkeypatch):
        from neurova.api.endpoints import sandbox

        sandbox.reset_execution_sandboxes()
        monkeypatch.setattr(sandbox, "SANDBOX_SESSION_TTL_SECONDS", 60)
        old = datetime.now(timezone.utc) - timedelta(hours=2)
        fresh = datetime.now(timezone.utc)
        with sandbox._SESSIONS_LOCK:
            sandbox._SESSIONS["old_session"] = self._session("old_session", old)
            sandbox._SESSIONS["fresh_session"] = self._session("fresh_session", fresh)
        try:
            out = asyncio.run(sandbox.list_all_sandboxes(
                current_user={"user_id": "admin", "role": "admin"}))
            ids = [s["id"] for s in out["data"]["sandboxes"]]
            assert "old_session" not in ids, f"过期 session 未被回收：{ids}"
            assert "fresh_session" in ids
            with sandbox._SESSIONS_LOCK:
                assert "old_session" not in sandbox._SESSIONS
        finally:
            sandbox.reset_execution_sandboxes()

    def testSessionCountCappedEvictingOldest(self, monkeypatch):
        from neurova.api.endpoints import sandbox

        sandbox.reset_execution_sandboxes()
        monkeypatch.setattr(sandbox, "SANDBOX_MAX_SESSIONS", 2)
        now = datetime.now(timezone.utc)
        with sandbox._SESSIONS_LOCK:
            for i, delta in enumerate((300, 200, 100)):
                sid = f"s{i}"
                sandbox._SESSIONS[sid] = self._session(
                    sid, now - timedelta(seconds=delta)
                )
        try:
            asyncio.run(sandbox.list_all_sandboxes(
                current_user={"user_id": "admin", "role": "admin"}))
            with sandbox._SESSIONS_LOCK:
                remaining = set(sandbox._SESSIONS)
            assert len(remaining) <= 2, f"session 数未封顶：{remaining}"
            assert "s0" not in remaining, f"最旧 session 未被淘汰：{remaining}"
        finally:
            sandbox.reset_execution_sandboxes()
