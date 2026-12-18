# -*- coding: utf-8 -*-
"""Core F-41：request_archive 写器计数加锁、reset 停止并 join 旧写线程。"""
from __future__ import annotations

import threading
import time

import pytest

from neurova.core import request_archive as archiveModule


@pytest.fixture()
def isolatedArchive(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path / "data"))
    archiveModule.resetRequestArchive()
    yield
    archiveModule.resetRequestArchive()


def _entry(sessionId="f41-s"):
    return {
        "ts": time.time(), "tsIso": "2026-12-19T00:00:00", "sessionId": sessionId,
        "userId": "u1", "provider": "p", "model": "m", "roles": {},
        "usage": {}, "durationMs": 1, "success": True, "stream": False, "fullText": False,
    }


def testWriterStatsAcquiresStatsLock(isolatedArchive):
    writer = archiveModule.getArchiveWriter()
    lock = getattr(writer, "_statsLock", None)
    assert lock is not None, "RequestArchiveWriter 缺少 stats 锁"
    done = threading.Event()
    lock.acquire()
    try:
        t = threading.Thread(target=lambda: (writer.stats(), done.set()))
        t.start()
        assert not done.wait(0.1), "stats() 未持锁读计数器"
    finally:
        lock.release()
    assert done.wait(2.0)


def testResetStopsAndJoinsOldWriterThread(isolatedArchive):
    writer = archiveModule.getArchiveWriter()
    writer.enqueue(_entry())
    thread = writer._thread
    assert thread is not None and thread.is_alive()

    archiveModule.resetRequestArchive()

    assert not thread.is_alive(), "resetRequestArchive 后旧写线程仍常驻"
    assert archiveModule.getArchiveWriter() is not writer
