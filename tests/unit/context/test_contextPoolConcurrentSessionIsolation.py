# -*- coding: utf-8 -*-
"""A12-01 红灯：同一 agent 的两个并发会话共用编排器/池时的串写与串读。

根因：每 Agent 一个 ContextOrchestrator/ContextPool，而 `_archivePoolInputs`
每轮就地把 `pool.session_id/turn_scope` 改写；`_assembleResolutionLadder` 又按
`pool.session_id` 过滤摘要层。并发会话交替执行时，A 轮的归档/摘要会写进 B 的
分区，B 的摘要层会装进 A 的视图（跨会话摘要注入 + 归档错标）。
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from neurova.core.turn_context import set_turn_identity


def _agent():
    class _A:
        def __init__(self):
            self.config = MagicMock()
            self.config.name = "t"
            self.config.agent_id = "a1"
            self.config.constitution = ""
            self.config.behavior_rules = []
            self.config.llm_model = "test-model"
            self.config.enable_auto_tagging = False
            self.memory_manager = MagicMock()
            self.context_builder = MagicMock()
            self.tool_router = None
            self._skill_registry = None
            self.soul = "测试助手"
            self.personality = ""
            self.conversation_history = []
            self.growth_log_manager = MagicMock()
            self.user_id = "u1"
            self.agent_id = "a1"

        @property
        def current_session_id(self):
            from neurova.core.turn_context import get_turn_session_id

            return get_turn_session_id()

    return _A()


def _history(topic: str, rounds: int = 8):
    return [
        {"role": "user", "content": f"{topic}-第{i}条：" + topic * 30}
        for i in range(rounds)
    ]


@pytest.mark.asyncio
async def testConcurrentSessionsDoNotCrossWriteOrLeakSummary(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path / "data"))
    from neurova.context.orchestrator import ContextOrchestrator
    from neurova.context_pool_registry import get_registry

    get_registry().reset()
    orch = ContextOrchestrator(_agent(), use_pool=True)
    orch._window_token_budget = 260

    summaries: list[str] = []

    async def summarize(dropped, previous_summary=""):
        await asyncio.sleep(0.02)  # 强制两轮交错
        text = "\n".join(str(m.get("content") or "") for m in dropped)
        topic = "机密A" if "机密A" in text else ("机密B" if "机密B" in text else "?")
        summaries.append(topic)
        return f"摘要-{topic}"

    orch._window_summarizer = summarize

    async def runTurn(session_id: str, topic: str):
        set_turn_identity("继续", session_id)
        with patch.object(orch, "get_tools_description", new_callable=AsyncMock) as tools:
            tools.return_value = "工具描述"
            return await orch.build_context(
                user_input="继续",
                session_context=_history(topic),
                relevant_memories=[],
                chat_collab=False,
            )

    viewA, viewB = await asyncio.gather(
        runTurn("sess-A", "机密A"),
        runTurn("sess-B", "机密B"),
    )

    # ① 归档条目归属必须按各自会话打标（不许交叉错标）
    for entry in orch.context_pool.get_contexts():
        content = str(getattr(entry, "content", "") or "")
        meta = getattr(entry, "metadata", None) or {}
        if "机密A" in content:
            assert meta.get("session_id") == "sess-A", (
                f"会话A条目被错标为 {meta.get('session_id')!r}: {content[:40]}"
            )
        if "机密B" in content:
            assert meta.get("session_id") == "sess-B", (
                f"会话B条目被错标为 {meta.get('session_id')!r}: {content[:40]}"
            )

    # ② 摘要层归属正确且视图不串入对方摘要
    layers = orch.context_pool.summaryLayers()
    session_ids = {layer.get("session_id") for layer in layers}
    assert "sess-A" in session_ids and "sess-B" in session_ids, (
        f"两会话摘要层未各自入册: {session_ids}"
    )
    joinedA = "\n".join(str(m.get("content") or "") for m in viewA)
    joinedB = "\n".join(str(m.get("content") or "") for m in viewB)
    assert "摘要-机密B" not in joinedA, "会话A视图注入了会话B的摘要"
    assert "摘要-机密A" not in joinedB, "会话B视图注入了会话A的摘要"
