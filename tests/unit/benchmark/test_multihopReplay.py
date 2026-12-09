# -*- coding: utf-8 -*-
"""M2：多跳检索评测入口（记忆侧 A、知识侧 C、oracle 上限 D、adaptive 臂 B）。

口径（计划 docs/04-plans/2026-12-09-memory-compilation-and-multihop-eval-plan.md §4 M2）：
- 指标：hit@k、MRR、support_coverage（top-k 覆盖 ≥2 个 support）、trap_fail
  （诱饵排名先于首个 support）、延迟；
- 冻结重放：模板题 fixture 两遍重放读数一致（时间基准/id/时钟钉死）；
- GraphFactWalker 臂读种入的 `knowledge_facts` 底座，图用例的 support 是 fact id；
  该 walker 只返回 hop≥2 的叶子事实，故图用例必须显式给出两跳链的叶子集合；
- adaptive 臂（B）：adaptive 二次检索在 `ChatPipeline._adaptive_second_retrieval`
  内，本卡不改 `chat_retrieval.py`、不造第二套自适应实现；未接线时诚实标注
  `not_wired`，不产出伪读数。

隔离：全部临时 SQLite 库 + 合成语料，不读写生产记忆库/知识库。
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from neurova.benchmark.multihop_eval import (
    computeMultihopMetrics,
    evaluateGraphArm,
    freezeMultihopFixture,
    loadMultihopFixture,
    runMultihopEval,
    seedGraphFacts,
)
from neurova.benchmark.rag_dataset_gen import generate_items

pytestmark = pytest.mark.timeout(300)

FROZEN_NOW = datetime(2026, 11, 1, 8, 0, 0, tzinfo=timezone.utc)


def _crossEntries() -> list:
    return [
        {
            "knowledge_id": "k1",
            "title": "项目台账",
            "chunks": [
                {"content": "项目甲 的 负责人 是 张三"},
                {"content": "项目甲 的 预算 是 50 万"},
            ],
        },
        {
            "knowledge_id": "k2",
            "title": "项目台账",
            "chunks": [
                {"content": "项目乙 的 负责人 是 李四"},
                {"content": "项目乙 的 预算 是 80 万"},
            ],
        },
        {
            "knowledge_id": "k3",
            "title": "人事档案",
            "chunks": [
                {"content": "张三 的 城市 是 上海"},
                {"content": "张三 的 职位 是 架构师"},
            ],
        },
        {
            "knowledge_id": "k4",
            "title": "人事档案",
            "chunks": [{"content": "王五 的 城市 是 北京"}],
        },
    ]


def _templateDataset() -> dict:
    out = generate_items(items=_crossEntries(), sample_n=2, mode="cross_entry", rng_seed=11)
    assert out.get("error") is None and out["dataset"]["items"]
    return out["dataset"]


def _frozenFixture(tmp_path) -> dict:
    fixturePath = str(tmp_path / "multihop_fixture.json")
    freezeMultihopFixture(_templateDataset(), fixturePath, frozenNow=FROZEN_NOW)
    return loadMultihopFixture(fixturePath)


def _metricSnapshot(report: dict) -> dict:
    """只取确定性标量（延迟是墙钟读数，不参与逐位比较）。"""
    metrics = report["arms"]["memory"]["metrics"]
    return {
        key: round(metrics[key], 6) if isinstance(metrics[key], float) else metrics[key]
        for key in ("n", "trap_fail", "hit_at_k", "mrr", "support_coverage")
    }


def test_templateFixtureReplayTwiceIdenticalMetrics(tmp_path):
    """模板 fixture 两遍重放（独立库、冻结时钟/id）指标一致；oracle 为上限。"""
    fixture = _frozenFixture(tmp_path)
    assert fixture["frozen_now"] == FROZEN_NOW.isoformat()

    first = runMultihopEval(fixture, str(tmp_path / "run0.db"), k=5)
    second = runMultihopEval(fixture, str(tmp_path / "run1.db"), k=5)

    assert first["arms"]["memory"]["status"] == "ok"
    assert second["arms"]["memory"]["status"] == "ok"
    assert _metricSnapshot(first) == _metricSnapshot(second)
    assert _metricSnapshot(first)["n"] == len(fixture["items"]) >= 1

    oracle = first["arms"]["oracle"]["metrics"]
    assert oracle["hit_at_k"] == 1.0
    assert oracle["support_coverage"] == 1.0
    assert oracle["trap_fail"] == 0
    # trap-first：读数键序先诱饵后正答
    keys = list(first["arms"]["memory"]["metrics"].keys())
    assert keys.index("trap_fail") < keys.index("hit_at_k") < keys.index("mrr")


def test_supportCoverageAndTrapFailLogic():
    """support_coverage（top-k 覆盖 ≥2 个 support）与 trap_fail（诱饵先于首个 support）。"""
    support = ["s1", "s2"]
    decoys = ["d1"]

    trapped = computeMultihopMetrics(["d1", "s1", "s2", "x"], support, decoys, k=4)
    assert trapped["hit"] is True and trapped["rank"] == 2
    assert trapped["mrr"] == pytest.approx(0.5)
    assert trapped["support_found"] == 2 and trapped["support_coverage"] is True
    assert trapped["trap_fail"] is True

    safe = computeMultihopMetrics(["x", "s1", "s2", "d1"], support, decoys, k=4)
    assert safe["hit"] is True and safe["rank"] == 2
    assert safe["support_coverage"] is True
    assert safe["trap_fail"] is False

    half = computeMultihopMetrics(["s1", "d1", "x"], support, decoys, k=3)
    assert half["support_found"] == 1 and half["support_coverage"] is False
    assert half["trap_fail"] is False  # 首个 support 先于诱饵

    missed = computeMultihopMetrics(["d1", "x"], support, decoys, k=2)
    assert missed["hit"] is False and missed["rank"] == 0 and missed["mrr"] == 0.0
    assert missed["support_coverage"] is False
    assert missed["trap_fail"] is True  # 目标缺席时诱饵进 top-k 即失败

    cleanMiss = computeMultihopMetrics(["x"], support, decoys, k=1)
    assert cleanMiss["hit"] is False and cleanMiss["trap_fail"] is False


def test_graphFactWalkerArmReturnsTwoSupportFacts(tmp_path):
    """知识侧臂：种入两跳链后，查询锚点走查返回 ≥2 条 support 事实。"""
    from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore

    store = KnowledgeFactStore(str(tmp_path / "facts.db"))
    try:
        factIds = seedGraphFacts(
            store,
            [
                {"subject": "星轨", "attribute": "负责人", "value": "张三",
                 "content": "星轨 的 负责人 是 张三"},
                {"subject": "张三", "attribute": "城市", "value": "上海",
                 "content": "张三 的 城市 是 上海"},
                {"subject": "张三", "attribute": "职位", "value": "架构师",
                 "content": "张三 的 职位 是 架构师"},
            ],
            agentId="mh-agent",
            tenantId="default",
            recordedAt="2026-10-01T00:00:00+00:00",
        )
        supportIds = [
            factIds[("张三", "城市", "上海")],
            factIds[("张三", "职位", "架构师")],
        ]
        assert len(set(supportIds)) == 2

        report = evaluateGraphArm(
            store,
            [
                {"query": "星轨 的 负责人 是谁", "support_fact_ids": supportIds},
                {"query": "查无此实体的问题", "support_fact_ids": supportIds},
            ],
            k=8,
            agentId="mh-agent",
            tenantId="default",
            now=FROZEN_NOW,
        )
        assert report["status"] == "ok"
        perQuery = {row["query"]: row for row in report["per_query"]}
        hitRow = perQuery["星轨 的 负责人 是谁"]
        assert hitRow["support_found"] >= 2
        assert hitRow["hit"] is True
        assert hitRow["support_coverage"] is True
        missRow = perQuery["查无此实体的问题"]
        assert missRow["hit"] is False and missRow["support_coverage"] is False
        assert report["metrics"]["support_coverage"] == pytest.approx(0.5)
    finally:
        store.close()


def test_adaptiveArmIsWiredAndReportsDelta(tmp_path):
    """adaptive 臂（B）走真实 `_adaptive_second_retrieval` + 确定性 planner。"""
    report = runMultihopEval(_frozenFixture(tmp_path), str(tmp_path / "stub.db"), k=5)

    adaptive = report["arms"]["memory_adaptive"]
    assert adaptive["status"] == "ok", adaptive
    assert adaptive["metrics"] is not None
    assert adaptive["metrics"]["n"] >= 1
    assert adaptive["triggered"] >= 1
    assert adaptive["llm"] == "deterministic-planner"
    assert adaptive["forced_trigger"] is True

    delta = report["adaptive_delta"]
    assert delta is not None
    assert set(delta) == {"hit_at_k", "mrr", "support_coverage"}
    assert all(isinstance(value, float) for value in delta.values())

    graph = report["arms"]["graph"]
    assert graph["status"] in ("ok", "skipped_no_graph_cases")
    if graph["status"] == "ok":
        assert graph["metrics"]["n"] >= 1

    assert report["arms"]["oracle"]["status"] == "ok"
    assert set(report["arms"]) == {"memory", "memory_adaptive", "graph", "oracle"}


def test_graphArmAutoBuildsFromDatasetChain(tmp_path):
    """C 臂自动构图：dataset 带 graph_triples + 链题 support_fact_keys 时，
    无需调用方手工给 fact id，自动种子并走查。"""
    dataset = generate_items(
        items=_crossEntries(), sample_n=10, mode="cross_entry", rng_seed=11
    )["dataset"]
    assert dataset.get("graph_triples"), "出题器应产出 graph_triples"
    assert any(item.get("support_fact_keys") for item in dataset["items"]), "应至少有一道接力链题"

    report = runMultihopEval(dataset, str(tmp_path / "auto.db"), k=8)
    graph = report["arms"]["graph"]
    assert report["graph_auto_built"] is True
    assert graph["status"] == "ok", graph
    assert graph["metrics"]["n"] >= 1
    assert any(row["support_found"] >= 1 for row in graph["per_query"])
    # 叶子支持集对齐后，链条题应能真正覆盖（此前把中间跳也算 support → 恒 0）
    assert any(row["support_coverage"] for row in graph["per_query"])
    assert graph["metrics"]["support_coverage"] > 0
