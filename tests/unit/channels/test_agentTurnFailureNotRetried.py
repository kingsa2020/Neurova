# -*- coding: utf-8 -*-
"""回合级失败不得被入站队列整条重投（同一内容三次进 agent 的根因）。

事故：飞书语音 ASR 转写后 `agent.chat` 因 LLM 429 抛错 → ChannelRouter 抛普通
RuntimeError → manager 包成无差别的 ChannelDispatchError → 入站队列默认 nack
重试到 max_attempts=3，每次重投重新调用 `agent.chat`，同一段转写文本被送了三次。

契约：
- 已进入 agent 回合的失败带 retryable=False（ChannelTurnError）；
- ChannelDispatchError 原样携带 retryable（只有全部失败原因可重试才可重试）；
- 入站队列 nack(retryable=False) 立即 dead-letter（attempt=1），不重投；
- 普通处理器异常仍按有界重试语义（CHAN-06 不倒退）。
"""

from __future__ import annotations

import asyncio
import sqlite3

import pytest

from neurova.channels.base import ChannelEventType, ChannelMessage, ChannelTurnError
from neurova.channels.channel_ingress_queue import ChannelIngressQueue
from neurova.channels.manager import ChannelDispatchError, ChannelManager, get_channel_manager


def _msg(mid="m-turn1", chat="c1", channel="feishu", content="转写后的文本"):
    return ChannelMessage(
        channel_type=channel,
        message_id=mid,
        sender_id="u1",
        sender_name="User",
        content=content,
        chat_id=chat,
    )


@pytest.fixture()
def queue(tmp_path):
    q = ChannelIngressQueue(db_path=tmp_path / "ingress.db")
    yield q
    q.close()


@pytest.fixture()
def manager(queue, tmp_path):
    from tests.manual._liveVerifyIsolation import isolatedDataRoot

    isolatedDataRoot()
    ChannelManager._instance = None
    mgr = get_channel_manager()
    mgr.ingress_queue = queue
    mgr.outbound_ledger = False
    yield mgr
    mgr._message_handlers = []
    ChannelManager._instance = None


class TestChannelTurnErrorCarriesRetryability:
    def test_turnErrorIsMarkedNonRetryable(self):
        err = ChannelTurnError("agent.chat 失败")
        assert getattr(err, "retryable", None) is False

    def test_routerAgentChatFailureRaisesNonRetryableTurnError(self):
        from neurova.channels import channel_router

        class _FailingAgent:
            class config:
                owner_user_id = None

            async def chat(self, **kwargs):
                raise RuntimeError("模型 429")

        ChannelManager._instance = None
        mgr = ChannelManager()
        try:
            handler = channel_router.make_handler(mgr, agent_lookup=lambda aid: _FailingAgent())
            with pytest.raises(Exception) as excinfo:
                asyncio.run(handler(_msg()))
            assert getattr(excinfo.value, "retryable", None) is False, (
                "agent.chat 失败未标记 retryable=False，入站队列会整条重投重复调 agent"
            )
        finally:
            ChannelManager._instance = None

    def test_dispatchErrorPreservesRetryableFalse(self, manager):
        async def _turnBoom(message):
            raise ChannelTurnError("agent.chat 失败")

        manager.add_message_handler(_turnBoom, priority=10)
        with pytest.raises(ChannelDispatchError) as excinfo:
            asyncio.run(manager._dispatch_message(_msg()))
        assert excinfo.value.retryable is False

    def test_genericHandlerFailureStillRetryable(self, manager):
        async def _boom(message):
            raise RuntimeError("普通处理器失败")

        manager.add_message_handler(_boom, priority=10)
        with pytest.raises(ChannelDispatchError) as excinfo:
            asyncio.run(manager._dispatch_message(_msg()))
        assert excinfo.value.retryable is True, "普通异常的重试语义不得倒退（CHAN-06）"


class TestIngressQueueHonorsRetryable:
    def test_nonRetryableNackGoesDeadImmediately(self, queue):
        queue.enqueue(_msg(mid="nr1"))
        ev = queue.claim(worker="w")
        assert queue.nack(ev.event_id, "agent.chat 失败", claim_token=ev.claim_token,
                          retryable=False) is True
        with sqlite3.connect(queue.db_path) as conn:
            status, attempt, last_error = conn.execute(
                "SELECT status, attempt, last_error FROM channel_ingress_events WHERE id=?",
                (ev.event_id,),
            ).fetchone()
        assert status == "dead", f"非重试失败仍回 pending 会被重投：{status}"
        assert attempt == 1
        assert "agent.chat" in (last_error or "")
        assert queue.claim(worker="w2") is None, "非重试失败不得被再次 claim"

    def test_retryableNackStillRequeues(self, queue):
        queue.enqueue(_msg(mid="r1"))
        ev = queue.claim(worker="w")
        queue.nack(ev.event_id, "transient", claim_token=ev.claim_token)
        ev2 = queue.claim(worker="w2")
        assert ev2 is not None and ev2.attempt == 2


class TestManagerAndDrainDoNotReplayAgentTurn:
    def test_inlineEventAgentTurnFailureCallsHandlerOnceAndDeadLetters(self, manager, queue):
        calls = []

        async def _turnBoom(message):
            calls.append(message.content)
            raise ChannelTurnError("ChannelRouter: agent.chat 失败")

        manager.add_message_handler(_turnBoom, priority=10)
        asyncio.run(manager._on_channel_event(ChannelEventType.MESSAGE_RECEIVED, _msg()))

        assert calls == ["转写后的文本"], f"同一内容被重复送入回合：{calls}"
        with sqlite3.connect(queue.db_path) as conn:
            status, attempt = conn.execute(
                "SELECT status, attempt FROM channel_ingress_events WHERE message_id='m-turn1'"
            ).fetchone()
        assert status == "dead" and attempt == 1

    def test_drainLoopDoesNotRetryNonRetryableFailure(self, queue):
        calls = {"n": 0}

        async def handler(message):
            calls["n"] += 1
            raise ChannelTurnError("agent.chat 失败")

        async def _run():
            queue.start_drain(handler, poll_interval=0.01)
            queue.enqueue(_msg(mid="dl-nr1"))
            for _ in range(100):
                await asyncio.sleep(0.01)
                if queue.list_dead_letters(agent_id=""):
                    break
            await queue.stop_drain()

        asyncio.run(_run())
        assert calls["n"] == 1, f"非重试失败被重投了 {calls['n']} 次"
        assert queue.list_dead_letters(agent_id="")[0]["message_id"] == "dl-nr1"
