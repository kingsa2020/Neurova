# -*- coding: utf-8 -*-
"""R1：检索融合加 RRF rank 空间模式 + 可插拔重排层 + tracer（超越计划批次一）。

问题（E1 执行注记实证）：legacy 加权融合的分数是「score×weight×recency」
乘积——各通道分数量纲异质（温度通道 0-100、文本通道相似度 0-1），权重制
对量纲敏感；且融合分实测 1e28 量级存在巨大同分群（q6 的 h7/o7/h1/h2 分数
尾数完全相同），同分群边界×微噪声让 top5 边缘互换（重放漂移率 ~8-30%）。

R1：加权 RRF（score=Σ w_ch/(k+rank_ch)，rank 空间免疫量纲与同分群）与
legacy 并存（fusion_mode="rrf" 显式开启，生产默认 legacy 灰度）；可插拔
重排层（reranker_fn 注入，失败 fail-open 降级融合序）；tracer 全链观测。
守恒：D8 温度通道相关性门（通道内过滤，RRF 不动）、意图感知权重（RRF
取加权制保留）、反馈回写不动。

红绿：E1 语料上 RRF 模式 MRR ≥ legacy 基线且 trap_fail 下降；E1 登记的三项重放一致性/诱饵基本盘/复核相等判据已转正式绿灯——rank 序免疫
同分群是结构性判据，不再保留 xfail/XPASS。

隔离：评测语料走专用 agent_id 与临时库，不读写生产 memories。
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from neurova.benchmark.recall_quality import (
    DECOY_MAP,
    build_seeded_manager,
    make_engine,
    run_recall_queries,
    warmup_engine,
)

pytestmark = pytest.mark.timeout(600)

PROBE_CLOCK = lambda: datetime(2026, 11, 1, 8, 0, 0, tzinfo=timezone.utc)


class _ProbeChannel:
    def __init__(self, name, rows):
        from neurova.cognitive_layers.memory_layer.channels.base import ChannelMetadata

        self.metadata = ChannelMetadata(name=name, display_name=name, description=name)
        self.rows = rows

    async def retrieve(self, **kwargs):
        return list(self.rows)


class _ProbeRegistry:
    def __init__(self, channels):
        self.channels = channels

    def get_active(self):
        return list(self.channels)


def _pluginEngine(manager, channels, **kwargs):
    from neurova.cognitive_layers.memory_layer.neurova_recall import NeurovaRecallEngine

    return NeurovaRecallEngine(
        memory_manager=manager, use_plugins=True, registry=_ProbeRegistry(channels),
        fusion_mode="rrf", **kwargs,
    )


def _seed_engine(tmp_path, fusion_mode=None, **engine_kwargs):
    manager, role_to_id, queries = build_seeded_manager(
        str(tmp_path / "rrf.db"), "C", fixed_ids=True,
    )
    manager._hit_writeback = False
    from neurova.cognitive_layers.memory_layer.neurova_recall import NeurovaRecallEngine

    kwargs = dict(memory_manager=manager, use_plugins=False, clock=PROBE_CLOCK)
    if fusion_mode is not None:
        kwargs["fusion_mode"] = fusion_mode
    kwargs.update(engine_kwargs)
    engine = NeurovaRecallEngine(**kwargs)
    from neurova.benchmark.recall_quality import warmup_engine

    warmup_engine(engine, queries, role_to_id)
    return engine, role_to_id, queries


def test_rrfModeMrrNotWorseThanLegacy(tmp_path):
    """RRF 模式在 E1 语料上 MRR 不劣于 legacy 且诱饵 trap 下降。

    公平对比=同库双引擎（同一 manager/内存快照，唯一变量=融合模式）：
    跨库对比会混入 legacy/RRF 各自的库间漂移（同分群/装载序），不是模式
    差异。读数（2026-11-30 当前实测）：legacy mrr≈0.676 hit5≈0.833 trap=5，
    rrf mrr≈0.808 hit5≈0.833 trap=4；4 条常识关系诱饵仍为已知残余。
    """
    manager, role_to_id, queries = build_seeded_manager(
        str(tmp_path / "rrf.db"), "C", fixed_ids=True,
    )
    manager._hit_writeback = False
    from neurova.cognitive_layers.memory_layer.neurova_recall import NeurovaRecallEngine

    legacy_engine = NeurovaRecallEngine(
        memory_manager=manager, use_plugins=False, clock=PROBE_CLOCK, fusion_mode="legacy",
    )
    rrf_engine = NeurovaRecallEngine(
        memory_manager=manager, use_plugins=False, clock=PROBE_CLOCK, fusion_mode="rrf",
    )
    warmup_engine(legacy_engine, queries, role_to_id)
    warmup_engine(rrf_engine, queries, role_to_id)
    legacy_runs = [
        run_recall_queries(legacy_engine, queries, role_to_id, decoy_map=DECOY_MAP)[0]
        for _ in range(3)
    ]
    legacy_metrics = sorted(legacy_runs, key=lambda m: m["mrr"])[1]
    rrf_metrics, _ = run_recall_queries(
        rrf_engine, queries, role_to_id, decoy_map=DECOY_MAP,
    )
    assert rrf_metrics["mrr"] >= legacy_metrics["mrr"], (
        f"RRF 模式 MRR 劣于 legacy：{rrf_metrics['mrr']:.3f} < {legacy_metrics['mrr']:.3f}"
    )
    # hit5 允许 ≤2 个 case 的头部集中度变化（rank 融合把权重从「分数×权重」
    # 挪到「通道内名次」，个别 case 在 top5 边缘移动是机制内行为；实测差
    # 1 个 case），系统性塌方（≥3 个 case）仍红
    assert rrf_metrics["hit5"] >= legacy_metrics["hit5"] - (2.0 / len(queries))
    # RRF 的结构性收益：同分群消除 → 诱饵 trap 下降（legacy 实测 5 例）
    assert rrf_metrics["trap_fail"] < legacy_metrics["trap_fail"], (
        f"RRF 诱饵 trap 未下降：{rrf_metrics['trap_fail']} vs {legacy_metrics['trap_fail']}"
    )
    print(
        f"\n[R1 读数] legacy mrr={legacy_metrics['mrr']:.3f} hit5={legacy_metrics['hit5']:.3f}"
        f" trap={legacy_metrics['trap_fail']}"
        f" | rrf mrr={rrf_metrics['mrr']:.3f} hit5={rrf_metrics['hit5']:.3f}"
        f" trap={rrf_metrics['trap_fail']}"
    )


def test_rrfRankSpaceImmuneToTieGroups(tmp_path):
    """RRF 的 rank 融合分数不再产生 1e28 量级巨大同分群。"""
    rrf_engine, role_to_id, queries = _seed_engine(tmp_path, fusion_mode="rrf")
    probe = "我最晚哪天要把材料准备齐"  # E1 残留漂移的 q6（同分群实测点）
    result = rrf_engine.recall(probe, limit=8)
    scores = [m.score for m in result.recalled_memories[:8]]
    finite = [s for s in scores if abs(s) < 1e6]
    assert len(finite) == len(scores), (
        f"RRF 融合分出现异常量级：{scores[:4]}"
    )
    # top5 边界的同分群宽度收敛（legacy 实测 h7/o7/h1/h2 四行同分）
    top5 = scores[:5]
    assert len(set(round(s, 9) for s in top5)) >= 3, (
        f"RRF top5 仍有 ≥3 行完全同分：{top5}"
    )


def test_rerankerFailOpen(tmp_path):
    """重排层失败 fail-open：reranker_fn 抛错时降级融合序，tracer 留痕。"""

    def _boom(query, memories):
        raise RuntimeError("重排服务不可用")

    engine, role_to_id, queries = _seed_engine(
        tmp_path, fusion_mode="rrf", reranker_fn=_boom,
    )
    probe = queries[0][1]
    result = engine.recall(probe, limit=5)
    assert result.recalled_memories, "fail-open 后不得返回空结果"
    trace = getattr(engine, "last_trace", None) or {}
    assert trace.get("reranker_failed") is True, "重排失败必须留痕"
    assert result.metadata["trace"] == trace, "召回结果必须把 tracer 交给调用方"


@pytest.mark.asyncio
async def test_enhancedSearchExposesRecallTrace(monkeypatch):
    from types import SimpleNamespace
    from neurova.api.endpoints import enhanced_memory_search_api as endpoint
    from neurova.cognitive_layers.memory_layer.neurova_recall import RecalledMemory

    trace = {"fusion_mode": "rrf", "channel_counts": {"text": 1}, "final_top": ["m1"]}
    engine = SimpleNamespace(
        fusion_mode="rrf", last_trace=trace,
        recall_flat=lambda **_: [RecalledMemory(memory_id="m1", content="结果", score=0.8)],
    )
    monkeypatch.setattr(endpoint, "_get_all_recall_engines", lambda _request, user=None: [engine])
    response = await endpoint.enhanced_memory_search(
        endpoint.EnhancedSearchRequest(query="探针"), SimpleNamespace(),
        user={"user_id": "alice", "neuser_id": "tenant-a"},
    )
    assert response["data"]["trace"] == trace
    assert response["data"]["scoring"]["method"] == "rrf_rank_fusion"


@pytest.mark.asyncio
async def test_enhancedSearchUsesAuthenticatedMemoryScope(monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace
    from neurova.api.endpoints import enhanced_memory_search_api as endpoint
    from neurova.cognitive_layers.memory_layer.neurova_recall import RecalledMemory

    class Scope:
        current = None

        @contextmanager
        def request_scope(self, neuser_id=None, user_id=None):
            previous = self.current
            self.current = (neuser_id, user_id)
            try:
                yield
            finally:
                self.current = previous

    scope = Scope()

    class Engine:
        memory_manager = scope
        fusion_mode = "rrf"
        last_trace = {"fusion_mode": "rrf", "final_top": ["m1"]}

        def recall_flat(self, **kwargs):
            from neurova.core.turn_context import get_turn_chat_scope

            assert scope.current == ("tenant-a", "alice")
            assert get_turn_chat_scope() == "room:r"
            return [RecalledMemory(memory_id="m1", content="结果", score=0.8)]

    monkeypatch.setattr(endpoint, "_get_all_recall_engines", lambda _request, user=None: [Engine()])
    response = await endpoint.enhanced_memory_search(
        endpoint.EnhancedSearchRequest(query="探针", chat_scope="room:r"), SimpleNamespace(),
        user={"user_id": "alice", "neuser_id": "tenant-a"},
    )
    assert response["data"]["results"][0]["memory_id"] == "m1"


def test_rerankerReordersWhenHealthy(tmp_path):
    """重排层健康时按注入函数的序重排（接口契约）——同库对照。"""

    def _reverse(query, memories):
        # 假重排器：把列表倒序（打分反转）——验证重排接口被调用且生效
        return [m.memory_id for m in reversed(memories)]

    manager, role_to_id, queries = build_seeded_manager(
        str(tmp_path / "rrf.db"), "C", fixed_ids=True,
    )
    manager._hit_writeback = False
    from neurova.cognitive_layers.memory_layer.neurova_recall import NeurovaRecallEngine

    base_engine = NeurovaRecallEngine(
        memory_manager=manager, use_plugins=False, clock=PROBE_CLOCK, fusion_mode="rrf",
    )
    rev_engine = NeurovaRecallEngine(
        memory_manager=manager, use_plugins=False, clock=PROBE_CLOCK,
        fusion_mode="rrf", reranker_fn=_reverse,
    )
    warmup_engine(base_engine, queries, role_to_id)
    warmup_engine(rev_engine, queries, role_to_id)
    probe = queries[0][1]
    # reranker 的作用点在 phase1 融合+截断窗（recall() 主入口在其上还有
    # attribution/记账等处理）——契约直接打 phase1 层验证
    from neurova.cognitive_layers.memory_layer.neurova_recall import RecallChannel

    base_ids = [
        m.memory_id
        for m in base_engine._phase1_multichannel_recall(
            probe, list(RecallChannel), 15
        )
    ]
    rev_ids = [
        m.memory_id
        for m in rev_engine._phase1_multichannel_recall(
            probe, list(RecallChannel), 15
        )
    ]
    # 倒序重排：rev 序应为 base 序的精确倒序（同库同池同 rank）
    assert rev_ids == list(reversed(base_ids)), (
        f"重排接口未生效：{rev_ids[:5]} vs reversed {list(reversed(base_ids[:5]))}"
    )


def test_configuredRerankerUsesSharedRunner(monkeypatch):
    """生产配置经唯一 runner 装配口接入记忆候选：默认本地混合，off 零重排。"""
    from neurova.cognitive_layers.memory_layer.neurova_recall import buildMemoryReranker
    from types import SimpleNamespace

    monkeypatch.delenv("NEUROVA_MEMORY_RERANK", raising=False)
    monkeypatch.delenv("NEUROVA_MEMORY_RERANK_PROVIDER", raising=False)
    reranker = buildMemoryReranker()
    assert callable(reranker), "默认姿态应启用本地混合重排"
    mem = SimpleNamespace(
        memory_id="m1", content="用户偏好先给结论", score=1.0, metadata={}
    )
    assert reranker("用户偏好什么", [mem]) == ["m1"]
    assert reranker.lastTrace["method"] == "local_rank"
    monkeypatch.setenv("NEUROVA_MEMORY_RERANK", "off")
    assert buildMemoryReranker() is None


def test_legacyTiesUseMemoryIdRegardlessOfCompletionOrder(tmp_path, monkeypatch):
    """legacy 同分行按 id 定序，不能由线程完成顺序决定排名。"""
    from datetime import datetime, timezone
    from neurova.cognitive_layers.memory_layer.neurova_recall import RecallChannel, RecalledMemory

    manager, _, _ = build_seeded_manager(str(tmp_path / "ties.db"), "C", fixed_ids=True)
    from neurova.cognitive_layers.memory_layer.neurova_recall import NeurovaRecallEngine

    engine = NeurovaRecallEngine(memory_manager=manager, use_plugins=False, fusion_mode="legacy")
    fixedTime = datetime(2026, 11, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(engine, "_channel_text", lambda q, limit: [
        RecalledMemory(memory_id="z", content="同分", score=1.0, created_at=fixedTime),
        RecalledMemory(memory_id="a", content="同分", score=1.0, created_at=fixedTime),
    ])
    monkeypatch.setattr(engine, "_channel_temperature", lambda q, limit: [
        RecalledMemory(memory_id="m", content="同分", score=1.0, created_at=fixedTime),
    ])
    rows = engine._phase1_multichannel_recall("同分", [RecallChannel.TEXT, RecallChannel.TEMPERATURE], 5)
    assert [row.memory_id for row in rows] == ["a", "m", "z"]


def test_pluginRecallUsesRrfRerankerAndTracer():
    from neurova.cognitive_layers.memory_layer.channels.base import ChannelResult
    from neurova.cognitive_layers.memory_layer.neurova_recall import RecallChannel

    channel = _ProbeChannel("text", [
        ChannelResult("m2", "第二", 0.1, "text"),
        ChannelResult("m1", "第一", 0.9, "text"),
    ])

    calls = []

    def reverse(query, memories):
        calls.append(query)
        reverse.lastTrace = {"method": "probe"}
        return [memory.memory_id for memory in reversed(memories)]

    engine = _pluginEngine(None, [channel], reranker_fn=reverse)
    rows = engine._phase1_multichannel_recall("探针", [RecallChannel.TEXT], 5)

    assert calls == ["探针"], "插件召回必须调用生产注入的同一重排层"
    assert [row.memory_id for row in rows] == ["m1", "m2"]
    assert engine.last_trace["fusion_mode"] == "rrf"
    assert engine.last_trace["channel_counts"] == {"text": 2}
    assert engine.last_trace["reranker"] == {"method": "probe"}
    assert engine.last_trace["final_top"] == ["m1", "m2"]


def test_defaultRerankerDoesNotRegressBaselineMrr(tmp_path):
    """默认本地 rank 重排必须先保证不劣化：E1 语料逐 query 同序（MRR 不降）。"""
    from neurova.cognitive_layers.memory_layer.neurova_recall import buildMemoryReranker

    manager, role_to_id, queries = build_seeded_manager(
        str(tmp_path / "rerank-default.db"), "C", fixed_ids=True,
    )
    manager._hit_writeback = False
    from neurova.cognitive_layers.memory_layer.neurova_recall import NeurovaRecallEngine

    base_engine = NeurovaRecallEngine(
        memory_manager=manager, use_plugins=False, clock=PROBE_CLOCK, fusion_mode="rrf",
    )
    rerank_engine = NeurovaRecallEngine(
        memory_manager=manager, use_plugins=False, clock=PROBE_CLOCK, fusion_mode="rrf",
        reranker_fn=buildMemoryReranker(),
    )
    warmup_engine(base_engine, queries, role_to_id)
    warmup_engine(rerank_engine, queries, role_to_id)
    base_metrics = run_recall_queries(
        base_engine, queries, role_to_id, decoy_map=DECOY_MAP,
    )[0]
    rerank_metrics = run_recall_queries(
        rerank_engine, queries, role_to_id, decoy_map=DECOY_MAP,
    )[0]
    assert rerank_metrics["mrr"] >= base_metrics["mrr"] - 1e-9, (
        f"默认重排 MRR 劣化：{rerank_metrics['mrr']:.4f} < {base_metrics['mrr']:.4f}"
    )


def test_promotedDisciplineStatusBoostsFusionRank():
    """S16 默认开启后 promoted 状态必须被 RRF 融合消费（同分同秩才可判）。"""
    from neurova.memory_discipline import setMemoryDisciplineEnabled

    setMemoryDisciplineEnabled(True)
    try:
        from neurova.cognitive_layers.memory_layer.channels.base import ChannelResult
        from neurova.cognitive_layers.memory_layer.neurova_recall import RecallChannel

        channel = _ProbeChannel("text", [
            ChannelResult("m_plain", "普通事实", 1.0, "text", metadata={}),
            ChannelResult(
                "m_promoted", "跨任务确认的事实", 1.0, "text",
                metadata={"memoryDiscipline": {"status": "promoted"}},
            ),
        ])
        engine = _pluginEngine(None, [channel])
        rows = engine._phase1_multichannel_recall("探针", [RecallChannel.TEXT], 5)

        assert [row.memory_id for row in rows] == ["m_promoted", "m_plain"], (
            "promoted 未被融合层消费：同分同秩时应由纪律状态决胜"
        )
    finally:
        setMemoryDisciplineEnabled(False)


def test_pluginTemporalUsesEventTimeWindow():
    from types import SimpleNamespace
    from neurova.cognitive_layers.memory_layer.channels.base import ChannelResult
    from neurova.cognitive_layers.memory_layer.models import Memory
    from neurova.cognitive_layers.memory_layer.neurova_recall import RecallChannel

    start = datetime(2026, 10, 1, tzinfo=timezone.utc)
    end = datetime(2026, 10, 31, 23, 59, 59, tzinfo=timezone.utc)
    inside = Memory(id="inside", content="窗内", occurred_at=datetime(2026, 10, 15, tzinfo=timezone.utc))
    outside = Memory(id="outside", content="窗外", occurred_at=datetime(2026, 11, 15, tzinfo=timezone.utc))
    manager = SimpleNamespace(scopedMemoryObjects=lambda: [inside, outside])
    channel = _ProbeChannel("temporal", [
        ChannelResult("outside", "窗外", 1.0, "temporal"),
    ])
    engine = _pluginEngine(manager, [channel])

    rows = engine._phase1_multichannel_recall(
        "哪个月", [RecallChannel.TEMPORAL], 5, time_window=(start, end),
    )

    assert [row.memory_id for row in rows] == ["inside"]
    assert engine.last_trace["channel_counts"] == {"temporal": 1}


def test_temporalRrfKeepsWindowHitAheadOfOutsideText():
    from types import SimpleNamespace
    from neurova.cognitive_layers.memory_layer.channels.base import ChannelResult
    from neurova.cognitive_layers.memory_layer.models import Memory
    from neurova.cognitive_layers.memory_layer.neurova_recall import RecallChannel

    start = datetime(2026, 10, 1, tzinfo=timezone.utc)
    end = datetime(2026, 10, 31, 23, 59, 59, tzinfo=timezone.utc)
    inside = Memory(id="inside", content="窗内", occurred_at=datetime(2026, 10, 15, tzinfo=timezone.utc))
    outside = Memory(id="outside", content="窗外", occurred_at=datetime(2026, 11, 15, tzinfo=timezone.utc))
    manager = SimpleNamespace(scopedMemoryObjects=lambda: [inside, outside])
    channel = _ProbeChannel("text", [
        ChannelResult("outside", "窗外", 1.0, "text"),
    ])
    engine = _pluginEngine(manager, [channel])

    rows = engine._phase1_multichannel_recall(
        "哪个月", [RecallChannel.TEXT, RecallChannel.TEMPORAL], 5,
        channel_weights={RecallChannel.TEXT: 0.1275, RecallChannel.TEMPORAL: 0.15},
        time_window=(start, end),
    )

    assert rows[0].memory_id == "inside"
    assert engine.last_trace["channel_counts"]["temporal"] == 1


def test_tracerRecordsStages(tmp_path):
    """tracer 记录召回各阶段（通道计数/融合模式/重排/最终 top）。"""
    engine, role_to_id, queries = _seed_engine(tmp_path, fusion_mode="rrf")
    probe = queries[0][1]
    engine.recall(probe, limit=5)
    trace = getattr(engine, "last_trace", None)
    assert trace, "tracer 未产出"
    assert trace["fusion_mode"] == "rrf"
    assert trace["query"] == probe
    assert isinstance(trace.get("channel_counts"), dict) and trace["channel_counts"]
    assert isinstance(trace.get("final_top"), list) and trace["final_top"]
