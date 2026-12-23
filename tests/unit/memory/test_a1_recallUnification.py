# -*- coding: utf-8 -*-
"""A1/F-02：记忆召回单源统一（插件通道委托 legacy、D8 门、分词/哈希与装配同源）。"""
from __future__ import annotations

import asyncio
import hashlib
import inspect
from types import SimpleNamespace

import pytest


@pytest.fixture(autouse=True)
def _isolateSemanticSearch():
    """隔离全局 SemanticSearch 单例（跨测试文件不继承上一条用例的倒排索引）。"""
    from neurova.cognitive_layers.memory_layer import semantic_search as ssModule

    ssModule._reset_semantic_search()
    yield
    ssModule._reset_semantic_search()


def _freshKeywordSemanticSearch():
    from neurova.cognitive_layers.memory_layer import semantic_search as ssModule

    ssModule._reset_semantic_search()
    return ssModule.get_semantic_search(use_embedding=False)


class TestPluginTemperatureGateParity:
    @pytest.mark.asyncio
    async def testPluginTemperatureChannelAppliesD8RelevanceGate(self, monkeypatch):
        """D8：热而无关记忆不得进入插件温度通道（与 legacy 同一门限实现）。"""
        from neurova.cognitive_layers.memory_layer import semantic_search as ssModule
        from neurova.cognitive_layers.memory_layer.channels.builtin.temperature import (
            TemperatureChannel,
        )

        def fakeSimilarity(self, text1, text2):
            return 0.9 if "温湿度" in text2 else 0.1

        monkeypatch.setattr(ssModule.SemanticSearch, "compute_similarity", fakeSimilarity)

        class _Mgr:
            def __init__(self):
                self.rows = [
                    {"id": "hot", "content": "食堂周三供应红烧肉", "temperature": 95,
                     "category": "general", "metadata": {}},
                    {"id": "rel", "content": "仓库温湿度传感器型号是 SHT31", "temperature": 30,
                     "category": "general", "metadata": {}},
                ]

            def get_top_memories_by_temperature(self, limit=10):
                return sorted(self.rows, key=lambda r: -r["temperature"])[:limit]

            def get_all_memories(self, scoped=True):
                return list(self.rows)

        results = await TemperatureChannel().retrieve(
            "仓库的温湿度传感器是什么型号", limit=5, memory_manager=_Mgr(),
        )
        ids = [r.memory_id for r in results]
        assert "rel" in ids, f"相关热候选应保留：{ids}"
        assert "hot" not in ids, f"热而无关候选必须被 D8 门掉：{ids}"


class TestCanonicalChannelDelegation:
    @pytest.mark.asyncio
    async def testGraphChannelDelegatesToEngineAndRetiresDeadKnowledgeGraphBranch(self):
        from neurova.cognitive_layers.memory_layer.channels.builtin import graph as graphModule
        from neurova.cognitive_layers.memory_layer.channels.builtin.graph import GraphChannel
        from neurova.cognitive_layers.memory_layer.neurova_recall import RecalledMemory

        assert not hasattr(GraphChannel, "set_knowledge_graph"), (
            "生产零调用的 KnowledgeGraphManager 分支必须退役"
        )
        assert "KnowledgeGraphManager" not in inspect.getsource(graphModule), (
            "GraphChannel 不得保留未接线的知识图谱实现"
        )

        calls = []

        class _StubEngine:
            def _channel_graph(self, query, limit, scope=None):
                calls.append((query, limit, scope))
                return [RecalledMemory(memory_id="g1", content="图命中", score=0.8)]

        results = await GraphChannel().retrieve(
            "图查询", limit=3, recall_engine=_StubEngine(), graph_scope=("a", "b"),
        )
        assert calls == [("图查询", 3, ("a", "b"))]
        assert [r.memory_id for r in results] == ["g1"]

    def testPluginChannelsMatchLegacyOnChineseQuery(self, tmp_path):
        """同一 manager/查询下插件模式与 legacy 模式结果与分数逐位一致。"""
        from neurova.cognitive_layers.memory_layer.channels.base import ChannelState
        from neurova.cognitive_layers.memory_layer.channels.builtin import (
            CategoryChannel,
            EmotionChannel,
            GraphChannel,
            TemperatureChannel,
            TextChannel,
            VoiceChannel,
        )
        from neurova.cognitive_layers.memory_layer.manager import MemoryManager
        from neurova.cognitive_layers.memory_layer.neurova_recall import (
            NeurovaRecallEngine,
            RecallChannel,
        )

        _freshKeywordSemanticSearch()
        manager = MemoryManager(
            db_path=str(tmp_path / "a1_parity.db"), agent_id="a1", enable_buffer=False,
        )
        rel = manager.remember(
            "数据库服务器的温湿度传感器型号是 SHT31",
            category="technical", memory_type="semantic", temperature=20,
        )
        hot = manager.remember(
            "食堂周三供应红烧肉",
            category="general", memory_type="semantic", temperature=95,
        )
        manager._hit_writeback = False

        class _ActiveRegistry:
            def __init__(self):
                self._channels = [
                    TemperatureChannel(), TextChannel(), CategoryChannel(),
                    GraphChannel(), EmotionChannel(), VoiceChannel(),
                ]
                for channel in self._channels:
                    channel._state = ChannelState.ACTIVE

            def get_active(self):
                return list(self._channels)

            async def initialize_all(self):
                return {channel.metadata.name: True for channel in self._channels}

        channels = [
            RecallChannel.TEXT, RecallChannel.TEMPERATURE, RecallChannel.CATEGORY,
        ]
        query = "数据库服务器机房的温湿度传感器是什么型号"
        pluginEngine = NeurovaRecallEngine(
            memory_manager=manager, use_plugins=True, registry=_ActiveRegistry(),
            fusion_mode="rrf", reranker_fn=None,
        )
        legacyEngine = NeurovaRecallEngine(
            memory_manager=manager, use_plugins=False, fusion_mode="rrf", reranker_fn=None,
        )
        pluginRows = pluginEngine.recall_flat(query, limit=5, channels=channels)
        legacyRows = legacyEngine.recall_flat(query, limit=5, channels=channels)

        pluginIds = [row.memory_id for row in pluginRows]
        legacyIds = [row.memory_id for row in legacyRows]
        assert legacyIds and legacyIds[0] == rel, f"legacy 基线应首命中相关记忆：{legacyIds}"
        assert hot not in legacyIds, f"D8 应门掉热而无关记忆：{legacyIds}"
        assert pluginIds == legacyIds, (
            f"插件召回与 legacy 分叉：plugin={pluginIds} legacy={legacyIds}"
        )
        assert [round(row.score, 12) for row in pluginRows] == [
            round(row.score, 12) for row in legacyRows
        ]


    def testLegacyChannelThreadsPropagateRequestScope(self, tmp_path):
        """legacy 线程池通道不得丢失请求作用域（ContextVar）→ 与插件路径同结果。"""
        from neurova.cognitive_layers.memory_layer.manager import MemoryManager
        from neurova.cognitive_layers.memory_layer.neurova_recall import (
            NeurovaRecallEngine,
            RecallChannel,
        )

        _freshKeywordSemanticSearch()
        manager = MemoryManager(
            db_path=str(tmp_path / "a1_scope.db"), agent_id="a1", enable_buffer=False,
        )
        with manager.request_scope(neuser_id="alice", user_id="alice"):
            rel = manager.remember(
                "数据库服务器的温湿度传感器型号是 SHT31",
                category="technical", memory_type="semantic", temperature=20,
            )
            manager._hit_writeback = False
            engine = NeurovaRecallEngine(
                memory_manager=manager, use_plugins=False, fusion_mode="rrf", reranker_fn=None,
            )
            rows = engine.recall_flat(
                "数据库服务器机房的温湿度传感器是什么型号", limit=5,
                channels=[RecallChannel.TEXT, RecallChannel.TEMPERATURE, RecallChannel.CATEGORY],
            )
        assert [row.memory_id for row in rows] == [rel]


class TestSingleTokenizerAndStableEmbedding:
    def testSemanticSearchKeywordsReuseKnowledgeTokenizer(self):
        from neurova.cognitive_layers.memory_layer.semantic_search import SemanticSearch
        from neurova.knowledge.search import tokenize

        text = "仓库的温湿度传感器是什么型号"
        expected = {token for token in tokenize(text) if len(token) >= 2}
        assert set(SemanticSearch()._extract_keywords(text)) == expected

    def testTextEmbeddingFallbackUsesStableSha256(self):
        from neurova.cognitive_layers.memory_layer.semantic_search import SemanticSearch

        search = SemanticSearch()
        text = "数据库挂了，API返回500错误"
        vector = search._text_to_embedding(text)
        assert len(vector) == 256
        keywords = search._extract_keywords(text)
        expectedDims = {
            int(hashlib.sha256(kw.encode("utf-8")).hexdigest(), 16) % 256
            for kw in keywords[:256]
        }
        actualDims = {index for index, value in enumerate(vector) if value != 0.0}
        assert actualDims == expectedDims, (
            f"降级嵌入维度应使用稳定 sha256：actual={sorted(actualDims)} "
            f"expected={sorted(expectedDims)}"
        )


class TestRecallAssemblySingleSource:
    def testBuildRecallEngineSharedByProductionAndBenchmark(self):
        from neurova.cognitive_layers.memory_layer import neurova_recall as nr
        from neurova.benchmark import recall_quality as rq

        assert callable(getattr(nr, "buildRecallEngine", None)), (
            "必须提供生产/台架共用的 buildRecallEngine 装配函数"
        )
        engine = nr.buildRecallEngine(memory_manager=None, reranker_fn=None)
        assert engine.use_plugins is True
        assert engine.fusion_mode == "rrf"

        benchEngine = rq.make_engine(SimpleNamespace(), clock=lambda: None)
        assert benchEngine.use_plugins is True, "评测台架必须与生产同源（不能 use_plugins=False）"
        assert benchEngine.fusion_mode == "rrf"
        assert callable(benchEngine._reranker_fn), "评测台架应装配与生产相同的默认重排层"

        import neurova.mem_core as memCore

        assert "buildRecallEngine(" in inspect.getsource(memCore), (
            "MemCore 生产装配必须调用 buildRecallEngine"
        )
        assert "buildRecallEngine(" in inspect.getsource(rq.make_engine), (
            "recall_quality.make_engine 必须调用 buildRecallEngine"
        )

    def testTemporalCasesAlsoUseSharedAssembly(self, tmp_path, monkeypatch):
        """A-2 同根因扫荡：temporal 评测台架同样走 make_engine，不直接构造 legacy 引擎。"""
        from neurova.benchmark import recall_quality as rq

        calls = []
        realMakeEngine = rq.make_engine

        def _spy(manager, clock=None):
            calls.append(manager)
            return realMakeEngine(manager, clock=clock)

        monkeypatch.setattr(rq, "make_engine", _spy)
        report = rq.evaluate_temporal_cases(str(tmp_path / "d7_temporal"))
        assert len(calls) == 1, "temporal 评测必须经 make_engine 同源装配"
        assert report["passed"] == report["total"], f"D7 temporal cases 未全过：{report}"
