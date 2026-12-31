# -*- coding: utf-8 -*-
"""入站队列租约心跳与同进程活跃认领保护（2026-12-31）。

事故：飞书长回合（LLM 429 重试 > 120 秒）期间入站队列默认 `lease_seconds=120`
到期，后台排水循环把内联路径仍在执行中的同一行重新 claim（attempt 1→2），
同一消息第二次送入 Agent（会话围栏 gen1→gen2 夺权、会话文件落两条同文 user 消息）。

本文件判据：
1. 长回合执行期间心跳持续续租，旁路队列/排水 claim 不得重领（红→绿）；
2. 同一队列实例内活跃 claim 即使租约时间过期，也不被再次 claim；
3. `renewLease` 必须按 claim_token 设栅栏，旧令牌/错令牌不得续租；
4. 跨实例陈旧租约恢复能力保留（进程真崩溃后仍可重新 claim）。
"""
from __future__ import annotations

import asyncio
import sqlite3
from unittest.mock import AsyncMock

import pytest

from neurova.channels.base import ChannelEventType, ChannelMessage
from neurova.channels.channel_ingress_queue import ChannelIngressQueue
from neurova.channels.manager import ChannelManager


def _msg(mid: str = "m1", chat: str = "ct1", content: str = "hello") -> ChannelMessage:
    return ChannelMessage(
        channel_type="feishu",
        message_id=mid,
        sender_id="u1",
        sender_name="User",
        content=content,
        chat_id=chat,
    )


@pytest.mark.asyncio
async def testLongInlineTurnNotReclaimedByDrainLoop(tmp_path):
    """内联长回合 > 租约：排水循环心跳续租后不得重领（事故复现判据）。"""
    queue = ChannelIngressQueue(
        db_path=tmp_path / "ingress.db", lease_seconds=0.15
    )
    manager = ChannelManager()
    manager.ingress_queue = queue
    manager.outbound_ledger = False
    manager._sync_to_session_sync = AsyncMock(return_value=None)
    calls = []

    async def handler(message):
        calls.append(message.message_id)
        await asyncio.sleep(0.55)
        return None

    manager.set_message_handler(handler)
    queue.start_drain(manager._dispatch_message, poll_interval=0.02)
    try:
        await manager._on_channel_event(
            ChannelEventType.MESSAGE_RECEIVED, _msg(mid="long-inline")
        )
    finally:
        await queue.stop_drain()
        queue.close()

    assert calls == ["long-inline"], (
        f"120s 租约型重领复现：同一消息被二次送入 handler：{calls}"
    )
    with sqlite3.connect(tmp_path / "ingress.db") as conn:
        row = conn.execute(
            "SELECT status, attempt FROM channel_ingress_events WHERE message_id='long-inline'"
        ).fetchone()
    assert tuple(row) == ("done", 1), (
        f"长回合应 heartbeat 续租并一次 ack 完成，实得 status/attempt={row}"
    )


def testSameInstanceActiveClaimNotReclaimedAfterLeaseExpiry(tmp_path):
    """同实例活跃 claim 即使 claimed_at 已过期，也不得被再次 claim。"""
    queue = ChannelIngressQueue(db_path=tmp_path / "ingress.db", lease_seconds=60.0)
    queue.enqueue(_msg(mid="active-claim"))
    ev1 = queue.claim(worker="inline")
    assert ev1 is not None
    # 模拟时间流逝：租约字段落到过期区（心跳未启动也无法被同实例自己抢走）
    with queue._lock, queue._conn:
        queue._conn.execute(
            "UPDATE channel_ingress_events SET claimed_at=claimed_at-120 WHERE id=?",
            (ev1.event_id,),
        )
    ev2 = queue.claim(worker="drain")
    assert ev2 is None, (
        "同一队列实例仍在执行的 claim 被自己重领（同进程重复投递）"
    )
    assert queue.ack(ev1.event_id, claim_token=ev1.claim_token) is True
    queue.close()


def testRenewLeaseFencesByClaimToken(tmp_path):
    """续租只认当前 claim_token，旧/错令牌不得推进 claimed_at。"""
    queue = ChannelIngressQueue(db_path=tmp_path / "ingress.db", lease_seconds=60.0)
    queue.enqueue(_msg(mid="renew-1"))
    ev = queue.claim(worker="inline")
    assert ev is not None
    with queue._lock, queue._conn:
        queue._conn.execute(
            "UPDATE channel_ingress_events SET claimed_at=claimed_at-120 WHERE id=?",
            (ev.event_id,),
        )
        before = queue._conn.execute(
            "SELECT claimed_at FROM channel_ingress_events WHERE id=?", (ev.event_id,)
        ).fetchone()[0]
    assert queue.renewLease(ev.event_id, "wrong-token") is False
    assert queue.renewLease(ev.event_id, ev.claim_token) is True
    with sqlite3.connect(tmp_path / "ingress.db") as conn:
        after = conn.execute(
            "SELECT claimed_at FROM channel_ingress_events WHERE id=?", (ev.event_id,)
        ).fetchone()[0]
    assert after > before, "正确 claim_token 续租后 claimed_at 必须推进"
    queue.ack(ev.event_id, claim_token=ev.claim_token)
    queue.close()


def testOtherQueueStillRecoversStaleClaimAfterProcessCrash(tmp_path):
    """活跃 claim 保护只限本队列实例：另一队列（模拟重启）仍可接管过期租约。"""
    db = tmp_path / "ingress.db"
    queue1 = ChannelIngressQueue(db_path=db, lease_seconds=60.0)
    queue1.enqueue(_msg(mid="crash-recover"))
    ev1 = queue1.claim(worker="inline")
    assert ev1 is not None
    with queue1._lock, queue1._conn:
        queue1._conn.execute(
            "UPDATE channel_ingress_events SET claimed_at=claimed_at-120 WHERE id=?",
            (ev1.event_id,),
        )
    queue2 = ChannelIngressQueue(db_path=db, lease_seconds=0.0)
    ev2 = queue2.claim(worker="drain")
    assert ev2 is not None and ev2.message.message_id == "crash-recover"
    assert queue2.ack(ev2.event_id, claim_token=ev2.claim_token) is True
    queue2.close()
    queue1.close()