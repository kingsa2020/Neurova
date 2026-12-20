# -*- coding: utf-8 -*-
"""HS-22 D7 评测矩阵扩展：12 类 × ≥2 case、per-category 表与 E1 诱饵清零判据。

固定冻结时钟 + 固定 id + 只读播种 + 预热；CI 只跑确定性判据（不接付费模型）。
E1 残余常识诱饵通过内容情境帧规则线索清偿（零模型、可冻结重放）。
"""
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timezone

import pytest

from neurova.benchmark.recall_quality import (
    CATEGORY_CASES,
    CATEGORY_FROZEN_NOW,
    CATEGORY_NAMES,
    DECOY_MAP,
    build_category_corpus_specs,
    build_seeded_manager,
    evaluate_category_matrix,
    run_recall_queries,
    warmup_engine,
)

pytestmark = pytest.mark.timeout(300)

EXPECTED_CATEGORIES = {
    "attribution",
    "fidelity",
    "no_invention",
    "chunk_boundary",
    "currency",
    "multi_hop",
    "precision",
    "duplicates",
    "distinct",
    "update",
    "aggregation",
    "source_authority",
}


def testCategoryMatrixCoversTwelveCategoriesWithAtLeastTwoCases():
    assert set(CATEGORY_NAMES) == EXPECTED_CATEGORIES
    assert len(CATEGORY_NAMES) == 12
    counts = Counter(case["category"] for case in CATEGORY_CASES)
    missing = {name: counts.get(name, 0) for name in EXPECTED_CATEGORIES if counts.get(name, 0) < 2}
    assert not missing, f"类别 case 不足 2 条: {missing}"
    assert len(CATEGORY_CASES) >= 24

    row_roles = {row[0] for row in build_category_corpus_specs()}
    for case in CATEGORY_CASES:
        referenced = set(case.get("expected_roles", ())) | set(case.get("support_roles", ())) | set(case.get("decoy_roles", ()))
        assert referenced, f"case {case['id']} 未绑定任何角色"
        assert referenced <= row_roles, f"case {case['id']} 引用不存在的语料角色: {referenced - row_roles}"


def testCategoryMatrixReportHasPerCategoryTableAndTrapFirst(tmp_path):
    report = evaluate_category_matrix(str(tmp_path / "matrix"))
    assert report["evaluation"] == "category_matrix_frozen"
    assert report["frozen_now"] == CATEGORY_FROZEN_NOW.isoformat()
    assert set(report["per_category"]) == EXPECTED_CATEGORIES
    assert set(report["categories"]) == EXPECTED_CATEGORIES
    assert "table" in report and "trap_fail" in report["table"]
    for name in EXPECTED_CATEGORIES:
        assert name in report["table"], f"per-category 表缺类别行: {name}"
        agg = report["per_category"][name]
        assert agg["n"] >= 2, f"{name} case 数不足: {agg}"
        assert agg["trap_fail"] == 0, f"{name} 诱饵未清零: {agg}"
        assert list(agg.keys())[0] == "trap_fail", (
            f"{name} 指标未按 trap-first 排序: {list(agg.keys())}"
        )
        for field in ("pass_rate", "hit5", "mrr", "top1_rate"):
            assert field in agg, f"{name} 缺字段 {field}"
    assert report["trap_fail"] == 0, report["trap_failures"]
    assert report["trap_failures"] == []
    assert report["n"] == len(CATEGORY_CASES)
    assert report["pass_rate"] == 1.0, report["per_category"]


def testCategoryMatrixIsDeterministicAcrossIndependentRuns(tmp_path):
    first = evaluate_category_matrix(str(tmp_path / "run1"))
    second = evaluate_category_matrix(str(tmp_path / "run2"))
    assert json.dumps(first, ensure_ascii=False, sort_keys=True) == json.dumps(
        second, ensure_ascii=False, sort_keys=True
    ), "固定时钟/固定 id 下两次矩阵读数不一致"


def testE1DecoyTrapClearedToZeroWithFixedClockAndIds(tmp_path):
    """E1 残余常识诱饵经内容情境帧规则线索清偿：trap_fail == 0 且明细为空。"""
    from neurova.cognitive_layers.memory_layer.neurova_recall import NeurovaRecallEngine

    frozenNow = datetime(2026, 11, 1, 8, 0, 0, tzinfo=timezone.utc)
    manager, role_to_id, queries = build_seeded_manager(
        str(tmp_path / "e1_decoy.db"), "C", now_override=frozenNow, fixed_ids=True,
    )
    manager._hit_writeback = False
    engine = NeurovaRecallEngine(
        memory_manager=manager, use_plugins=False,
        clock=lambda: frozenNow, fusion_mode="rrf",
    )
    warmup_engine(engine, queries, role_to_id, rounds=1)
    metrics, _ = run_recall_queries(engine, queries, role_to_id, decoy_map=DECOY_MAP)
    assert metrics["trap_fail"] == 0, metrics["trap_failures"]
    assert metrics["trap_failures"] == []
    assert metrics["trap_fail"] == len(metrics["trap_failures"])
    manager.close()


def testSituationFrameCuesBridgeCommonSenseRelationsDeterministically():
    """情境帧规则对四类残余常识关系给出可检索线索，且同输入逐条相等。"""
    from neurova.cognitive_layers.memory_layer.association_cues import (
        deriveRuleAssociationCues,
    )

    samples = (
        ("已记录：进食虾后出现皮疹，待复查过敏原", ("聚餐", "菜单", "忌口")),
        ("已记录：12 月 3 日 07:50 的航班飞新加坡", ("机场", "叫车", "出行")),
        ("已记录：午后禁咖啡因，已改洋甘菊茶", ("茶歇", "饮品")),
        ("已记录：投标截止本月 25 日 17:00，需附资质复印件", ("材料准备", "截止")),
    )
    for content, expectedTerms in samples:
        once = deriveRuleAssociationCues(content)
        twice = deriveRuleAssociationCues(content)
        assert once == twice, f"情境帧派生不确定: {content}"
        assert once, f"情境帧未派生线索: {content}"
        joined = "".join(str(cue["cue_text"]) for cue in once)
        assert any(term in joined for term in expectedTerms), (
            f"情境帧线索未桥接 {expectedTerms}: {joined}"
        )
        assert all(cue["cue_kind"] in ("hypernym", "situation") for cue in once)
