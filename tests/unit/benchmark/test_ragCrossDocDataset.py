# -*- coding: utf-8 -*-
"""M2：跨条目多跳出题（`mode="cross_entry"`）契约。

口径（计划 docs/04-plans/2026-12-09-memory-compilation-and-multihop-eval-plan.md §4 M2）：
- 每题 support 块 ≥2 且来自 ≥2 个条目；hard negative（诱饵）≥2；
- `category="multi_hop"`、`source="cross_entry"`；
- 少于 2 个可用条目必须拒绝，不伪造单条目跨条目题；
- 非自包含题（代词主体等）丢弃并计数，不假装全覆盖；
- 固定 seed 输出逐字节可复现；模板路径不依赖 LLM（CI 零付费调用）。

隔离：全部合成本地语料，不读生产知识库/记忆库。
"""
from __future__ import annotations

import json

from neurova.benchmark.rag_dataset_gen import generate_items


def _entry(kid: str, title: str, *texts: str) -> dict:
    return {
        "knowledge_id": kid,
        "title": title,
        "chunks": [{"content": text} for text in texts],
    }


def _crossEntries() -> list:
    return [
        _entry("k1", "项目台账", "项目甲 的 负责人 是 张三", "项目甲 的 预算 是 50 万"),
        _entry("k2", "项目台账", "项目乙 的 负责人 是 李四", "项目乙 的 预算 是 80 万"),
        _entry("k3", "人事档案", "张三 的 城市 是 上海", "张三 的 职位 是 架构师"),
        _entry("k4", "人事档案", "王五 的 城市 是 北京"),
    ]


def test_crossEntryEmitsSupportDecoysAndSourceTags():
    """每题 ≥2 support（跨 ≥2 条目）、≥2 decoy、category/source 齐备。"""
    out = generate_items(items=_crossEntries(), sample_n=10, mode="cross_entry", rng_seed=7)

    assert out.get("error") is None
    assert out["mode"] == "cross_entry"
    assert out["generated"] == len(out["dataset"]["items"]) >= 2

    corpus = {row["chunk_id"] for row in out["dataset"]["corpus"]}
    for item in out["dataset"]["items"]:
        support = item["support_chunk_ids"]
        decoys = item["decoy_chunk_ids"]
        assert item["category"] == "multi_hop"
        assert item["source"] == "cross_entry"
        assert len(support) >= 2 and len(set(support)) == len(support)
        assert len(decoys) >= 2 and len(set(decoys)) == len(decoys)
        assert set(support).isdisjoint(decoys)
        assert set(support) | set(decoys) <= corpus
        # 跨条目：support 必须落在 ≥2 个条目上（单条目题不属于本模式）
        assert len({cid.split("#")[0] for cid in support}) >= 2
        assert item["query"].strip()
        for cid in support + decoys:
            assert "#" in cid


def test_crossEntryRejectsFewerThanTwoUsableEntries():
    """少于 2 个可用条目（无知识 id / 无可提取事实）必须拒绝，不降级成单条目题。"""
    single = generate_items(
        items=[_entry("k1", "T", "项目甲 的 负责人 是 张三")],
        sample_n=5,
        mode="cross_entry",
        rng_seed=1,
    )
    assert single["error"] and single["generated"] == 0
    assert single["mode"] == "cross_entry"

    second_unusable = generate_items(
        items=[
            _entry("k1", "T", "项目甲 的 负责人 是 张三"),
            _entry("k2", "T", "这段文字没有可提取的结构化事实"),
        ],
        sample_n=5,
        mode="cross_entry",
        rng_seed=1,
    )
    assert second_unusable["error"] and second_unusable["generated"] == 0

    no_identity = generate_items(
        items=[
            _entry("", "T", "项目甲 的 负责人 是 张三"),
            _entry("k2", "T", "项目乙 的 负责人 是 李四"),
        ],
        sample_n=5,
        mode="cross_entry",
        rng_seed=1,
    )
    assert no_identity["error"] and no_identity["generated"] == 0


def test_crossEntryDiscardsNonSelfContainedQuestions():
    """代词主体生成的题不自包含：丢弃并计数，其余题照常产出（不假装全覆盖）。"""
    entries = [
        _entry("k1", "T", "他 的 负责人 是 张三"),
        _entry("k2", "T", "项目甲 的 负责人 是 李四"),
        _entry("k3", "T", "项目乙 的 负责人 是 王五"),
        _entry("k4", "T", "项目甲 的 预算 是 50 万"),
        _entry("k5", "T", "项目乙 的 预算 是 80 万"),
        _entry("k6", "T", "项目丙 的 负责人 是 赵六"),
    ]
    out = generate_items(items=entries, sample_n=50, mode="cross_entry", rng_seed=3)

    assert out.get("error") is None
    assert out["discarded"]["not_self_contained"] >= 1
    assert out["generated"] >= 1
    assert out["skipped"] == sum(out["discarded"].values())
    assert all("他" not in item["query"] for item in out["dataset"]["items"])


def test_crossEntryDeterministicWithFixedSeed():
    """同一 rng_seed 两次输出逐字节一致；模板路径无需 LLM 即可产出。"""
    first = generate_items(items=_crossEntries(), sample_n=10, mode="cross_entry", rng_seed=11)
    second = generate_items(items=_crossEntries(), sample_n=10, mode="cross_entry", rng_seed=11)
    assert json.dumps(first, sort_keys=True, ensure_ascii=False) == json.dumps(
        second, sort_keys=True, ensure_ascii=False
    )

    # 未注入 llm_fn 仍然出题：CI 走纯模板路径，零外部调用
    no_llm = generate_items(
        items=_crossEntries(), sample_n=10, mode="cross_entry", rng_seed=11, llm_fn=None
    )
    assert no_llm["generated"] == first["generated"] >= 1


def test_crossEntryHardNegativesIncludeSwappedSubjectAndWrongDate():
    """hard negative 三型至少两型可命中：换主体近重复、同主体错值/错日期。"""
    swapped = [
        _entry("k1", "T", "项目甲 的 负责人 是 张三", "项目甲 的 预算 是 50 万"),
        _entry("k2", "T", "张三 的 城市 是 上海"),
        _entry("k3", "T", "王五 的 城市 是 上海"),
    ]
    out = generate_items(items=swapped, sample_n=10, mode="cross_entry", rng_seed=5)
    chain = [item for item in out["dataset"]["items"] if "负责人" in item["query"]]
    assert len(chain) == 1
    assert "k3#0" in chain[0]["decoy_chunk_ids"]  # 换主体近重复（同属性同客体）
    assert "k1#1" in chain[0]["decoy_chunk_ids"]  # 同主体错值

    dated = [
        _entry("k1", "T", "项目甲 的 启动 是 2025 年 3 月 1 日"),
        _entry("k2", "T", "项目甲 的 启动 是 2026 年 3 月 1 日"),
        _entry("k3", "T", "项目乙 的 启动 是 2025 年 5 月 1 日"),
        _entry("k4", "T", "项目乙 的 预算 是 80 万"),
    ]
    out2 = generate_items(items=dated, sample_n=10, mode="cross_entry", rng_seed=5)
    datedItem = next(
        item for item in out2["dataset"]["items"]
        if item["support_chunk_ids"] == ["k1#0", "k3#0"]
    )
    assert "k2#0" in datedItem["decoy_chunk_ids"]  # 同主体错日期


def test_singleModeStillRequiresLlmAndKeepsShape():
    """默认 single 模式行为不变：无 LLM 如实报错；有 LLM 仍产单条目 gold。"""
    assert "error" in generate_items(items=[], sample_n=2, llm_fn=None)

    items = [
        {
            "knowledge_id": "kA",
            "title": "T",
            "content": "甲乙丙",
            "chunks": [
                {"char_start": 0, "char_end": 1},
                {"char_start": 1, "char_end": 2},
            ],
        }
    ]

    def fake_llm(prompt: str) -> str:
        return json.dumps({"question": "这是问题？", "answer": "这是回答"})

    out = generate_items(items=items, sample_n=2, llm_fn=fake_llm)
    assert out["generated"] >= 1
    for row in out["dataset"]["items"]:
        assert len(row["gold_chunk_ids"]) == 1
        assert "category" not in row and "source" not in row


def test_crossEntryAcceptsContentOnlyItems():
    """端点的 visible_items 只回 content（无 chunks）；跨条目也必须能出题。"""
    items = [
        {"knowledge_id": "k1", "title": "台账",
         "content": "项目甲 的 负责人 是 张三\n项目甲 的 预算 是 50 万"},
        {"knowledge_id": "k2", "title": "台账",
         "content": "项目乙 的 负责人 是 李四\n项目乙 的 预算 是 80 万"},
        {"knowledge_id": "k3", "title": "人事",
         "content": "张三 的 城市 是 上海\n张三 的 职位 是 架构师"},
        {"knowledge_id": "k4", "title": "人事",
         "content": "王五 的 城市 是 北京\n王五 的 职位 是 产品经理"},
        {"knowledge_id": "k5", "title": "台账",
         "content": "赵六 的 城市 是 深圳\n赵六 的 预算 是 60 万"},
    ]
    out = generate_items(items=items, sample_n=10, mode="cross_entry", rng_seed=1)
    assert out.get("error") is None, out
    assert out["generated"] >= 1
    for row in out["dataset"]["items"]:
        assert all(cid.endswith("#0") for cid in row["support_chunk_ids"])
