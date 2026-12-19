"""聊天链路对待审写入的容错（S1 默认 redact 后高风险 PII 会抛待审）。

默认姿态翻转后，聊天记忆写入可能因手机号/身份证等高危 PII 进入
``pending_memories``，此时写入方必须：
- 把该条如实标成"转人工待审"，而不是整步 FAILED；
- 同一轮的另一条（用户/助手）继续落库，不因一条待审丢掉整轮记忆；
- 队列/技能面不得把待审内容无限重试或伪装成普通失败。
"""

from __future__ import annotations

import asyncio
from unittest.mock import Mock

from neurova.memory_admission import MemoryAdmissionPending


PHONE_TEXT = "我的手机号是 13800138000"


class _PendingForPhoneManager:
    """用户句含手机号 → 抛待审；其余照常写入。"""

    def __init__(self):
        self.written = []

    def memoryScope(self):
        return ("neu", "u1")

    def remember(self, content, **kwargs):
        if "13800138000" in str(content):
            raise MemoryAdmissionPending("pending-phone-1", "phone")
        self.written.append(str(content))
        return f"mem-{len(self.written)}"

    def get_memory(self, memory_id, agent_wide=False):
        return {"id": memory_id, "content": "ok", "metadata": {}}


def test_post_chat_save_memory_degrades_to_pending_without_losing_peer():
    from neurova.post_chat_contracts import StepStatus
    from neurova.post_chat_pipeline import PostChatPipeline

    manager = _PendingForPhoneManager()
    agent = Mock()
    agent.memory_manager = manager
    agent.conversation_buffer = None
    pipeline = PostChatPipeline(agent)

    asyncio.run(
        pipeline._step_save_memory(PHONE_TEXT, "好的，已记下", "s1", save_memory=True)
    )

    result = pipeline._step_results[-1]
    assert result.status == StepStatus.DEGRADED, result
    assert result.data.get("pending_review_ids") == ["pending-phone-1"]
    assert manager.written and manager.written[0].startswith("助手:"), (
        f"用户句待审后助手句必须继续落库：{manager.written}"
    )


def test_mem_core_save_conversation_memory_keeps_peer_after_pending(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_MEMORY_SECURITY_WRITE_ACTION", "redact")
    from neurova.cognitive_layers.memory_layer.security import reset_memory_security
    from neurova.mem_core import MemCore

    reset_memory_security()
    try:
        manager = _PendingForPhoneManager()
        agent = Mock()
        agent.memory_manager = None
        core = MemCore(agent)
        core.memory_manager = manager  # 生产装配点：准入闸生效

        core.save_conversation_memory(PHONE_TEXT, "好的，已记下")

        assert manager.written and manager.written[0].startswith("助手:"), (
            f"用户句待审后助手句必须继续落库：{manager.written}"
        )
    finally:
        reset_memory_security()


def test_write_queue_does_not_requeue_pending_forever():
    from neurova.cognitive_layers.memory_layer.conversation_buffer import (
        MemoryItem,
        MemoryWriteQueue,
    )
    from datetime import datetime

    manager = _PendingForPhoneManager()
    queue = MemoryWriteQueue(memory_manager=manager)
    queue.enqueue(MemoryItem(id="m1", content=PHONE_TEXT, timestamp=datetime.now()))
    queue.enqueue(MemoryItem(id="m2", content="用户喜欢深色主题", timestamp=datetime.now()))

    written = queue.flush_to_storage()

    assert written == 1
    assert queue.get_queue_size() == 0, "待审条目不得无限重试（应转人工队列）"


def test_memory_skill_reports_pending_review_instead_of_generic_failure():
    from neurova.skills.builtin.memory_executor import MemorySkillExecutor

    manager = _PendingForPhoneManager()
    result = MemorySkillExecutor(memory_manager=manager).execute(
        {"action": "store", "content": PHONE_TEXT}
    )

    assert result.success is True, result.error
    assert (result.output or {}).get("pending") is True
    assert (result.output or {}).get("review_id") == "pending-phone-1"
    assert (result.output or {}).get("stored") is False