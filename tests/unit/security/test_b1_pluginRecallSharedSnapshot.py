# -*- coding: utf-8 -*-
"""B1：记忆插件通道共享一次作用域快照 + 温度 SQL Top-N + 图通道无图弃权 + 无新增不重扫索引。"""
from __future__ import annotations

import pytest


def _items():
    return [
        {"id": "m1", "content": "alpha memory", "temperature": 90, "category": "general",
         "memory_type": "text", "metadata": {}},
        {"id": "m2", "content": "beta memory", "temperature": 20, "category": "knowledge",
         "memory_type": "text", "metadata": {}},
    ]


class _CountingManager:
    def __init__(self):
        self._memories = {it["id"]: it for it in _items()}
        self.get_all_calls = 0

    def get_all_memories(self, scoped: bool = False):
        self.get_all_calls += 1
        return [dict(v) for v in self._memories.values()]

    def get_top_memories_by_temperature(self, limit: int = 10):
        rows = sorted(
            self._memories.values(),
            key=lambda mem: (-float(mem.get("temperature", 50)), str(mem.get("id", ""))),
        )
        return [dict(row) for row in rows[:limit]]


class _FakeRegistry:
    def __init__(self, channels):
        self._channels = channels

    def get_active(self):
        return list(self._channels)

    async def initialize_all(self):
        return {ch.metadata.name: True for ch in self._channels}


class TestPluginRecallSharedSnapshot:
    def testPluginChannelsShareOneScopedSnapshot(self):
        from neurova.cognitive_layers.memory_layer.channels.builtin import (
            CategoryChannel, GraphChannel, TemperatureChannel, TextChannel, VoiceChannel,
        )
        from neurova.cognitive_layers.memory_layer.neurova_recall import (
            NeurovaRecallEngine, RecallChannel,
        )

        mgr = _CountingManager()
        channels = [
            TextChannel(), CategoryChannel(), VoiceChannel(),
            TemperatureChannel(), GraphChannel(),
        ]
        registry = _FakeRegistry(channels)
        engine = NeurovaRecallEngine(
            memory_manager=mgr, use_plugins=True, registry=registry,
        )
        engine._phase1_plugin_recall(
            query="alpha",
            channels=[
                RecallChannel.TEXT, RecallChannel.CATEGORY, RecallChannel.VOICE,
                RecallChannel.TEMPERATURE, RecallChannel.GRAPH,
            ],
            limit=5,
            channel_weights=None,
        )
        assert mgr.get_all_calls == 1, (
            "5 个插件通道应共享一次 get_all_memories 快照，实际 %d 次"
            % mgr.get_all_calls
        )

    @pytest.mark.asyncio
    async def testTemperatureChannelUsesSqlTopNWhenAvailable(self):
        from neurova.cognitive_layers.memory_layer.channels.builtin.temperature import (
            TemperatureChannel,
        )

        class _Mgr:
            def __init__(self):
                self.top_calls = []

            def get_top_memories_by_temperature(self, limit=10):
                self.top_calls.append(limit)
                return [{"id": "hot", "content": "hot", "temperature": 99}]

            def get_all_memories(self, scoped=False):
                raise AssertionError("有 SQL Top-N API 时不得全量 get_all_memories")

        mgr = _Mgr()
        results = await TemperatureChannel().retrieve("hot", limit=3, memory_manager=mgr)
        assert [r.memory_id for r in results] == ["hot"]
        assert mgr.top_calls == [3]

    @pytest.mark.asyncio
    async def testGraphChannelDelegatesToCanonicalNeuronChannel(self):
        from neurova.cognitive_layers.memory_layer.channels.builtin.graph import GraphChannel

        calls = []

        class _Engine:
            def _channel_graph(self, query, limit, scope=None):
                calls.append((query, limit, scope))
                return []

        results = await GraphChannel().retrieve(
            "alpha", limit=5, recall_engine=_Engine(),
        )
        assert results == []
        assert calls == [("alpha", 5, None)]


class TestSemanticRecallSkipsUnchangedReindex:
    def testRepeatedRecallDoesNotCallIndexMemoriesWhenUnchanged(self, tmp_path, monkeypatch):
        from neurova.cognitive_layers.memory_layer.manager import MemoryManager

        manager = MemoryManager(
            db_path=str(tmp_path / "mem.db"),
            agent_id="agent-b1", neuser_id="ne-b1", user_id="u-b1",
        )
        manager.remember("内容一", auto_classify=False)
        manager.remember("内容二", auto_classify=False)
        manager.recall("内容", use_semantic=True)

        store = manager._get_vector_store()
        calls = []
        original = store.index_memories

        def spy(memories, incremental=False):
            calls.append((len(memories), incremental))
            return original(memories, incremental=incremental)

        monkeypatch.setattr(store, "index_memories", spy)
        manager.recall("内容", use_semantic=True)
        assert calls == [], "无新增记忆时 _semantic_recall 不应再次调用 index_memories: %r" % (calls,)
