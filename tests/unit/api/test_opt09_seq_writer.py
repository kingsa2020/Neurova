"""OPT-09：移动 WS 的 seq 必须单写者落账，写盘不得占用事件循环。"""
from __future__ import annotations

import asyncio
import threading
import time

import pytest

from neurova.api.mobile_ws_ledger import LedgerWs


class _LedgerProbe:
    def __init__(self):
        self.seq = 0
        self.lock = threading.Lock()
        self.appendThreads = []
        self.batchSizes = []

    def _append(self, frames):
        time.sleep(0.15)
        with self.lock:
            start = self.seq + 1
            self.seq += len(frames)
        return list(range(start, self.seq + 1))

    def appendEvent(self, pairing_id, epoch, frame):
        self.appendThreads.append(threading.get_ident())
        return self._append([frame])[0]

    def appendEvents(self, pairing_id, epoch, frames):
        self.appendThreads.append(threading.get_ident())
        self.batchSizes.append(len(frames))
        return self._append(frames)

    async def appendEventsAsync(self, pairing_id, epoch, frames):
        return await asyncio.to_thread(self.appendEvents, pairing_id, epoch, frames)

    def lastSeq(self, pairing_id):
        return self.seq


class _WsProbe:
    def __init__(self):
        self.sent = []

    async def send_json(self, frame):
        # 首帧发送慢一点：旧实现会在等待期间让后续帧先发，seq 与出站顺序相反。
        if frame.get("content") == "0":
            await asyncio.sleep(0.03)
        self.sent.append(dict(frame))


@pytest.mark.asyncio
async def testSeqAppendRunsOffEventLoopAndConcurrentSendsStayOrdered():
    ledger = _LedgerProbe()
    ws = _WsProbe()
    proxy = LedgerWs(ws, ledger, "pair-opt09", 3)
    mainThread = threading.get_ident()
    ticks = 0

    async def heartbeat():
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0.005)

    task = asyncio.create_task(heartbeat())
    try:
        await asyncio.gather(*(
            proxy.send_json({"type": "chat:chunk", "content": str(i)})
            for i in range(12)
        ))
        advanced = ticks
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        close = getattr(proxy, "close", None)
        if close is not None:
            await close()

    assert advanced >= 10, f"SQLite 落账占用事件循环：心跳只推进 {advanced} 次"
    assert ledger.appendThreads and all(t != mainThread for t in ledger.appendThreads)
    assert [frame["content"] for frame in ws.sent] == [str(i) for i in range(12)]
    assert [frame["seq"] for frame in ws.sent] == list(range(1, 13))
    assert all(frame["epoch"] == 3 for frame in ws.sent)
    assert any(size > 1 for size in ledger.batchSizes), "并发帧未组提交"


@pytest.mark.asyncio
async def testConcurrentFramesUseOneSqliteCommitAndReplayInOrder(tmp_path):
    from neurova.api.mobile_ws_ledger import MobileWsLedger

    ledger = MobileWsLedger(db_path=tmp_path / "ordered.db")
    statements = []
    ledger._conn.set_trace_callback(statements.append)
    ws = _WsProbe()
    proxy = LedgerWs(ws, ledger, "pair-commit", 1)
    try:
        await asyncio.gather(*(
            proxy.send_json({"type": "chat:chunk", "content": str(i)})
            for i in range(20)
        ))
        commits = [sql for sql in statements if sql.strip().upper() == "COMMIT"]
        rows = ledger.replaySince("pair-commit", 0)
        assert len(commits) == 1, f"20 帧没有组提交：COMMIT 次数={len(commits)}"
        assert [row["seq"] for row in rows] == list(range(1, 21))
        assert [row["frame"]["content"] for row in rows] == [str(i) for i in range(20)]
        assert [frame["seq"] for frame in ws.sent] == list(range(1, 21))
    finally:
        await proxy.close()
        ledger.close()


@pytest.mark.asyncio
async def testReplayRestoresThePersistedConnectionEpoch(tmp_path):
    from neurova.api.mobile_ws_ledger import MobileWsLedger

    ledger = MobileWsLedger(db_path=tmp_path / "epoch-replay.db")
    try:
        ledger.appendEvent("pair-epoch", 3, {"type": "chat:chunk", "content": "old"})
        ledger.appendEvent("pair-epoch", 7, {"type": "chat:chunk", "content": "new"})
        rows = ledger.replaySince("pair-epoch", 0)
        assert [row["frame"]["epoch"] for row in rows] == [3, 7]
    finally:
        ledger.close()


@pytest.mark.asyncio
async def testOfflineQueueSeqAppendDoesNotBlockEventLoop(tmp_path, monkeypatch):
    from neurova.api import mobile_ws_ledger as wsledger
    from neurova.api.endpoints import mobile_pairing as mobile_ep
    from neurova.device_bridge.router import DeviceBridgeRouter

    class SlowLedger(wsledger.MobileWsLedger):
        def beginCommand(self, *args):
            time.sleep(0.15)
            return super().beginCommand(*args)

        def currentEpoch(self, *args):
            time.sleep(0.15)
            return super().currentEpoch(*args)

        def appendEvents(self, pairing_id, epoch, frames):
            time.sleep(0.15)
            return super().appendEvents(pairing_id, epoch, frames)

    ledger = SlowLedger(db_path=tmp_path / "offline.db")
    ledger.startTaskWindow("pair-offline", "task-offline", epoch=0)
    monkeypatch.setattr(wsledger, "getMobileWsLedger", lambda: ledger)
    monkeypatch.setattr(mobile_ep, "listDevicesForUser", lambda user_id: [{
        "pairing_id": "pair-offline", "last_active": 1.0,
    }])
    monkeypatch.setattr("neurova.device_bridge.router._pushWakeSignal", lambda *args: False)
    ticks = 0

    async def heartbeat():
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0.005)

    task = asyncio.create_task(heartbeat())
    try:
        result = await DeviceBridgeRouter()._queueOffline(
            "u-offline", "clipboard_read", {}, "", "task-offline"
        )
        advanced = ticks
        rows = ledger.replaySince("pair-offline", 0)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        ledger.close()

    assert result.get("queued") is True
    assert advanced >= 10, f"离线入队 seq 落账阻塞事件循环：心跳只推进 {advanced} 次"
    assert [row["frame"]["action"] for row in rows] == ["clipboard_read"]
