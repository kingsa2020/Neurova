# -*- coding: utf-8 -*-
"""P1-10 票 A 验收·检索链请求作用域隔离黑盒测试。

背景（全库断点审计 P1-10 复核，audit-reports/simplification-audit-2026-11-12-复核.md）：
- 票 B（渠道 sender→neuser 绑定）已由并发批在 channel_router.py:290-292 落地
  （每回合 set_request_scope(真 turnIdentity)）；
- 写路径经 memoryScope() 单源盖章（cognitive_storage_engine.py:389-395）；
- 本文件验证读侧：同一 MemoryManager（同一 agent 库）下，用户 A 写入的私有记忆
  在用户 B 的请求作用域里**不得被召回**——覆盖 manager.recall、
  CognitiveStorageEngine.retrieve、UnifiedRetriever.retrieve、
  NeurovaRecallEngine.recall_flat 四条读路。

已知的未覆盖面（另票）：MoE 向量索引在 mem_core.py:806-812 按 persist.db 全库
无差别建索引（不含身份元数据），MoE 支路的隔离需先改索引形状，见台账复核。
"""
import pytest


@pytest.fixture
def stack(tmp_path):
    from neurova.cognitive_layers.memory_layer.manager import MemoryManager
    from neurova.cognitive_layers.memory_layer.cognitive_storage_engine import (
        CognitiveStorageEngine,
    )
    from neurova.cognitive_layers.memory_layer.unified_retriever import UnifiedRetriever
    from neurova.cognitive_layers.memory_layer.neurova_recall import NeurovaRecallEngine

    mgr = MemoryManager(
        db_path=str(tmp_path / "mem.db"),
        agent_id="agent_iso",
        neuser_id="default",
        user_id="default",
    )
    engine = CognitiveStorageEngine(agent_id="agent_iso", memory_manager=mgr)
    retriever = UnifiedRetriever(engine)
    recall = NeurovaRecallEngine(memory_manager=mgr)
    return mgr, retriever, recall


PRIVATE_FACT = "用户A的私有事实：出生地是杭州"


def _contents(rows):
    out = []
    for r in rows:
        if isinstance(r, dict):
            out.append(str(r.get("content") or ""))
        else:
            out.append(str(getattr(r, "content", "") or ""))
    return out


class TestRecallScopeIsolation:
    @pytest.mark.asyncio
    async def test_user_a_writes_user_b_cannot_recall(self, stack):
        mgr, retriever, recall = stack

        mgr.set_request_scope(neuser_id="ne-a", user_id="u-a")
        mgr.remember(PRIVATE_FACT, auto_classify=False)

        # 用户 B 的请求作用域：任何读路都不得带回 A 的私有事实
        mgr.set_request_scope(neuser_id="ne-b", user_id="u-b")
        leaked = []

        recalled = mgr.recall(PRIVATE_FACT[:6], limit=10)
        if PRIVATE_FACT in _contents(recalled):
            leaked.append("manager.recall")

        engine_rows = retriever.engine.retrieve(PRIVATE_FACT[:6], limit=10)
        if PRIVATE_FACT in _contents(engine_rows):
            leaked.append("storage_engine.retrieve")

        unified = await retriever.retrieve(PRIVATE_FACT[:6], limit=10)
        if PRIVATE_FACT in _contents(unified):
            leaked.append("unified_retriever.retrieve")

        flat = recall.recall_flat(PRIVATE_FACT[:6], limit=10)
        if PRIVATE_FACT in _contents(flat):
            leaked.append("recall_flat")

        assert not leaked, (
            f"跨人串忆实锤：用户 B 的作用域召回了用户 A 的私有记忆，泄漏读路={leaked}"
        )

    def test_pendingSupersedeDoesNotCrossChatScope(self, stack):
        from neurova.core.turn_context import set_turn_chat_scope
        from neurova.memory.pending_memory import supersede_same_key

        mgr, _retriever, _recall = stack
        mgr.set_request_scope(neuser_id="ne-a", user_id="u-a")
        try:
            set_turn_chat_scope("direct")
            direct = mgr.remember(
                "用户偏好深色", auto_classify=False, metadata={"chat_scope": "direct"},
            )
            set_turn_chat_scope("room:r")
            room = mgr.remember(
                "用户偏好深色", auto_classify=False, metadata={"chat_scope": "room:r"},
            )
            assert supersede_same_key(mgr, "用户偏好深色") == [room]
            set_turn_chat_scope("direct")
            assert mgr.get_memory(direct)["lifecycle_stage"] == "active"
            set_turn_chat_scope("room:r")
            assert mgr.get_memory(room)["lifecycle_stage"] == "forgotten"
        finally:
            set_turn_chat_scope(None)

    @pytest.mark.asyncio
    async def test_owner_still_recalls_own_memory(self, stack):
        """反向对照：作用域隔离不得把本人记忆也隔离掉。"""
        mgr, retriever, recall = stack
        mgr.set_request_scope(neuser_id="ne-a", user_id="u-a")
        mgr.remember(PRIVATE_FACT, auto_classify=False)

        assert PRIVATE_FACT in _contents(mgr.recall(PRIVATE_FACT[:6], limit=10)), "本人召回不得丢"
        unified = await retriever.retrieve(PRIVATE_FACT[:6], limit=10)
        assert PRIVATE_FACT in _contents(unified), "本人经统一检索器不得丢"
    @pytest.mark.asyncio
    async def test_chat_scope_filters_all_scoped_read_paths(self, stack):
        from neurova.core.turn_context import set_turn_chat_scope

        mgr, retriever, recall = stack
        mgr.set_request_scope(neuser_id="ne-a", user_id="u-a")
        direct = mgr.remember("direct 独有事实：杭州", auto_classify=False, metadata={"chat_scope": "direct"})
        room = mgr.remember("room 独有事实：上海", auto_classify=False, metadata={"chat_scope": "room:r"})
        other = mgr.remember("other 独有事实：北京", auto_classify=False, metadata={"chat_scope": "room:other"})
        try:
            set_turn_chat_scope("direct")
            directRows = mgr.get_all_memories(scoped=True)
            assert {row["id"] for row in directRows} == {direct}
            assert {mem.id for mem in mgr.scopedMemoryObjects()} == {direct}
            assert {row["id"] for row in mgr.recall("独有事实", limit=10)} == {direct}
            assert {mem.memory_id for mem in recall.recall_flat("独有事实", limit=10)} == {direct}
            assert {mem.id for mem in mgr.searchMemoriesFulltext("独有事实", limit=10)} == {direct}

            set_turn_chat_scope("room:r")
            roomRows = mgr.get_all_memories(scoped=True)
            assert {row["id"] for row in roomRows} == {direct, room}
            assert {mem.id for mem in mgr.scopedMemoryObjects()} == {direct, room}
            assert {row["id"] for row in mgr.recall("独有事实", limit=10)} == {direct, room}
            assert {mem.memory_id for mem in recall.recall_flat("独有事实", limit=10)} == {direct, room}
            assert {mem.id for mem in mgr.searchMemoriesFulltext("独有事实", limit=10)} == {direct, room}
            assert other not in {row["id"] for row in roomRows}
        finally:
            set_turn_chat_scope(None)

    @pytest.mark.asyncio
    async def test_chat_scope_gates_single_memory_crud_even_agent_wide(self, stack):
        from neurova.core.turn_context import set_turn_chat_scope

        mgr, _, _ = stack
        mgr.set_request_scope(neuser_id="ne-a", user_id="u-a")
        roomId = mgr.remember(
            "room 单条秘密：上海", auto_classify=False,
            metadata={"chat_scope": "room:r"},
        )
        try:
            set_turn_chat_scope("direct")
            assert mgr.get_memory(roomId) is None
            assert mgr.get_memory(roomId, agent_wide=True) is None
            assert mgr.update_memory(roomId, content="越权改写") is False
            assert mgr.update_memory(roomId, agent_wide=True, content="越权改写") is False
            assert mgr.forget(roomId) is False
            assert mgr.forget(roomId, agent_wide=True) is False

            set_turn_chat_scope("room:r")
            assert mgr.get_memory(roomId)["content"] == "room 单条秘密：上海"
            assert mgr.update_memory(roomId, content="room 合法改写") is True
        finally:
            set_turn_chat_scope(None)

    def test_graph_scope_inherits_turn_chat_scope(self, stack):
        from neurova.core.turn_context import set_turn_chat_scope

        _mgr, _retriever, recall = stack
        try:
            set_turn_chat_scope("room:r")
            assert recall._requestGraphScope() == ("agent_iso", "default", "default", "room:r")
            set_turn_chat_scope("chgrp:feishu:room-1")
            assert recall._requestGraphScope() == (
                "agent_iso", "default", "default", "chgrp:feishu:room-1",
            )
        finally:
            set_turn_chat_scope(None)

    @pytest.mark.asyncio
    async def test_emotion_channel_rechecks_manager_scope(self, stack):
        from neurova.core.turn_context import get_turn_chat_scope
        from neurova.cognitive_layers.memory_layer.channels.builtin.emotion import EmotionChannel
        from neurova.cognitive_layers.memory_layer.modules.emotion_module import (
            EmotionState, EmotionType,
        )

        mgr, _, _ = stack
        mgr.set_request_scope(neuser_id="ne-a", user_id="u-a")
        aliceId = mgr.remember("Alice 的开心事实", auto_classify=False)
        mgr.set_request_scope(neuser_id="ne-b", user_id="u-b")
        bobId = mgr.remember("Bob 的私有开心事实", auto_classify=False)
        state = EmotionState(
            primary_emotion=EmotionType.JOY, intensity=0.9, valence=0.8, arousal=0.7,
        )
        mgr.emotion_module.set_emotion(aliceId, state)
        mgr.emotion_module.set_emotion(bobId, state)
        mgr.emotion_module.analyze_text_emotion = lambda _query: state

        mgr.set_request_scope(neuser_id="ne-a", user_id="u-a")
        assert mgr.emotion_module.analyze_text_emotion("开心") == state
        assert set(mgr.emotion_module.get_emotional_memories(EmotionType.JOY, 0.3, None)) == {aliceId, bobId}
        assert mgr.isOwnedByRequestScope(mgr._memories[aliceId]), (
            mgr._memories[aliceId].agent_id,
            mgr._memories[aliceId].neuser_id,
            mgr._memories[aliceId].user_id,
            mgr._eff_neuser_id(), mgr._eff_user_id(), get_turn_chat_scope(),
        )
        rows = await EmotionChannel().retrieve("开心", limit=10, memory_manager=mgr)
        assert [row.memory_id for row in rows] == [aliceId], rows
        assert all("Bob" not in row.content for row in rows)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
