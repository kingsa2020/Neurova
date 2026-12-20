# -*- coding: utf-8 -*-
"""HS-01 重排降级链与本地重排正增益（升级计划 波 1 / AO-4②）。

钉住的契约：
- ``MemberChainRerankRunner``：成员按序尝试；成员抛错→记冷却（默认 30s）并换下一个
  成员，成功时 trace 标实际 member 与 failedMembers/cooldownRemaining；冷却期内不
  重打坏成员；全挂→按输入序返回（融合序）且 trace ``method=degraded`` /
  ``note=all_members_failed``；
- ``buildMemoryReranker``：model 模式支持 ``NEUROVA_MEMORY_RERANK_FALLBACK_PROVIDERS``
  （逗号分隔）构成成员链；成员构造经 rerank_factory.buildRunner 单源且显式
  ``fallback_weights=None``（成员失败必须抛给链，不得被内部静默退化）；
- 本地 rank 词法特征：``NEUROVA_MEMORY_RERANK_LEXICAL`` 显式开/关；未设取
  ``LOCAL_RERANK_LEXICAL_DEFAULT``——该常量必须与 E1 冻结重放门槛一致
  （MRR 严格高于旧 local_rank 且 hit5/trap 不降才可为 True，0 回归不算正增益）。
"""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest


def _mem(mid, content="", *, fusion=1.0, text=None):
    scores = {"fusion": fusion}
    if text is not None:
        scores["text"] = text
    return SimpleNamespace(
        memory_id=mid, content=content, score=fusion,
        metadata={"channel_scores": scores},
    )


# ────────────────────────────────────────────────────────────
# 成员链
# ────────────────────────────────────────────────────────────


class _RecordingRunner:
    def __init__(self, name, *, fail=False, reverse=False, calls=None):
        self.name = name
        self.fail = fail
        self.reverse = reverse
        self.calls = calls if calls is not None else []

    def rerank(self, query, docs):
        self.calls.append(self.name)
        if self.fail:
            raise RuntimeError(f"{self.name} down")
        order = list(range(len(docs)))
        if self.reverse:
            order.reverse()
        return [{"index": docs[i]["index"], "score": float(len(docs) - pos), "doc": docs[i]}
                for pos, i in enumerate(order)]


def test_memberChainFailsOverCoolsDownAndRecovers():
    from neurova.knowledge.rerank.rerank_factory import MemberChainRerankRunner

    now = {"t": 100.0}
    calls = []
    chain = MemberChainRerankRunner(
        [
            {"name": "primary", "runner": _RecordingRunner("primary", fail=True, calls=calls)},
            {"name": "backup", "runner": _RecordingRunner("backup", reverse=True, calls=calls)},
        ],
        cooldownSeconds=30.0,
        clock=lambda: now["t"],
    )
    docs = [{"index": 0, "id": "a", "content": "甲"}, {"index": 1, "id": "b", "content": "乙"}]
    out = chain.rerank("q", docs)
    trace = chain.lastTrace
    assert len(out) == 2 and trace["method"] == "model"
    assert trace["member"] == "backup"
    assert trace["failedMembers"] == ["primary"]
    assert trace["cooldownRemaining"].get("primary", 0) > 0

    # 冷却期内不重打 primary
    calls.clear()
    chain.rerank("q", docs)
    assert calls == ["backup"]

    # 冷却到期后重新尝试 primary（仍坏则再次记冷却，backup 收尾）
    now["t"] += 31.0
    calls.clear()
    chain.rerank("q", docs)
    assert calls == ["primary", "backup"]


def test_memberChainAllFailDegradesToInputOrder():
    from neurova.knowledge.rerank.rerank_factory import MemberChainRerankRunner

    calls = []
    chain = MemberChainRerankRunner(
        [
            {"name": "primary", "runner": _RecordingRunner("primary", fail=True, calls=calls)},
            {"name": "backup", "runner": _RecordingRunner("backup", fail=True, calls=calls)},
        ],
        cooldownSeconds=12.0,
        clock=lambda: 50.0,
    )
    docs = [
        {"index": 0, "id": "a"}, {"index": 1, "id": "b"}, {"index": 2, "id": "c"},
    ]
    out = chain.rerank("q", docs)
    assert [row["index"] for row in out] == [0, 1, 2], "全挂必须退化为输入序（融合序）"
    trace = chain.lastTrace
    assert trace["method"] == "degraded"
    assert "all_members_failed" in str(trace.get("note") or "")
    assert set(trace.get("failedMembers") or []) == {"primary", "backup"}
    assert set((trace.get("cooldownRemaining") or {}).keys()) == {"primary", "backup"}


def test_buildMemoryRerankerWiresMemberChainFromEnv(monkeypatch):
    import neurova.knowledge.rerank.rerank_factory as rerankFactory

    monkeypatch.delenv("NEUROVA_MEMORY_RERANK", raising=False)
    monkeypatch.setenv("NEUROVA_MEMORY_RERANK_PROVIDER", "primary")
    monkeypatch.setenv("NEUROVA_MEMORY_RERANK_FALLBACK_PROVIDERS", "backup")
    monkeypatch.setenv("NEUROVA_MEMORY_RERANK_COOLDOWN_SECONDS", "30")
    seen = []

    def _build(config, providerResolver=None):
        seen.append(dict(config))
        name = config.get("rerank_provider")
        if name == "primary":
            return _RecordingRunner("primary", fail=True), "model", None
        return _RecordingRunner("backup", reverse=True), "model", None

    monkeypatch.setattr(rerankFactory, "buildRunner", _build)
    from neurova.cognitive_layers.memory_layer.neurova_recall import buildMemoryReranker

    reranker = buildMemoryReranker()
    assert callable(reranker)
    assert [c.get("rerank_provider") for c in seen] == ["primary", "backup"], seen
    assert all(c.get("fallback_weights", "missing") is None for c in seen), (
        "成员失败必须抛给链做切换，不得被 runner 内部静默退化"
    )
    memories = [_mem("a", "甲", fusion=0.9, text=0.8), _mem("b", "乙", fusion=0.8, text=0.7)]
    ids = reranker("查询", memories)
    # backup 倒序 → 输入序 [a,b] 被反转为 [b,a]
    assert ids == ["b", "a"]
    assert reranker.lastTrace["method"] == "model"
    assert reranker.lastTrace["member"] == "backup"
    assert reranker.lastTrace["failedMembers"] == ["primary"]
    assert reranker.lastTrace["cooldownRemaining"].get("primary", 0) > 0


# ────────────────────────────────────────────────────────────
# 本地词法特征 + E1 门控
# ────────────────────────────────────────────────────────────


def test_localRerankLexicalEnvToggle(monkeypatch):
    from neurova.cognitive_layers.memory_layer import neurova_recall as nr

    monkeypatch.delenv("NEUROVA_MEMORY_RERANK_LEXICAL", raising=False)
    assert nr.memoryRerankLexicalEnabled() is nr.LOCAL_RERANK_LEXICAL_DEFAULT
    monkeypatch.setenv("NEUROVA_MEMORY_RERANK_LEXICAL", "1")
    assert nr.memoryRerankLexicalEnabled() is True
    monkeypatch.setenv("NEUROVA_MEMORY_RERANK_LEXICAL", "0")
    assert nr.memoryRerankLexicalEnabled() is False


def test_e1LexicalGateMatchesDefaultPosture(tmp_path, monkeypatch):
    """E1 冻结重放读数决定 LOCAL_RERANK_LEXICAL_DEFAULT：MRR 严格提升且 hit5/trap
    不降才可为 True；0 回归/劣化必须保持显式档（默认 False）。"""
    from neurova.benchmark.recall_quality import (
        DECOY_MAP, build_seeded_manager, run_recall_queries, warmup_engine,
    )
    from neurova.cognitive_layers.memory_layer import neurova_recall as nr

    fixedClock = lambda: datetime(2026, 11, 1, 8, 0, 0, tzinfo=timezone.utc)
    manager, role_to_id, queries = build_seeded_manager(
        str(tmp_path / "lexical-gate.db"), "C", fixed_ids=True,
    )
    manager._hit_writeback = False

    def _metrics(lexicalFlag: str):
        monkeypatch.setenv("NEUROVA_MEMORY_RERANK_LEXICAL", lexicalFlag)
        monkeypatch.delenv("NEUROVA_MEMORY_RERANK", raising=False)
        monkeypatch.delenv("NEUROVA_MEMORY_RERANK_PROVIDER", raising=False)
        engine = nr.NeurovaRecallEngine(
            memory_manager=manager, use_plugins=False, clock=fixedClock, fusion_mode="rrf",
            reranker_fn=nr.buildMemoryReranker(),
        )
        warmup_engine(engine, queries, role_to_id)
        return run_recall_queries(engine, queries, role_to_id, decoy_map=DECOY_MAP)[0]

    base = _metrics("0")
    lex = _metrics("1")
    gatePassed = (
        lex["mrr"] > base["mrr"]
        and lex["hit5"] >= base["hit5"]
        and lex["trap_fail"] <= base["trap_fail"]
    )
    print(f"\n[HS-01 gate] base mrr={base['mrr']:.4f} hit5={base['hit5']:.4f} trap={base['trap_fail']}"
          f" | lexical mrr={lex['mrr']:.4f} hit5={lex['hit5']:.4f} trap={lex['trap_fail']}"
          f" | gatePassed={gatePassed}")
    assert nr.LOCAL_RERANK_LEXICAL_DEFAULT is gatePassed, (
        f"LOCAL_RERANK_LEXICAL_DEFAULT={nr.LOCAL_RERANK_LEXICAL_DEFAULT} 与 E1 门控读数不一致"
        f"（gatePassed={gatePassed}: base={base['mrr']:.4f}/{base['hit5']:.4f}/{base['trap_fail']},"
        f" lexical={lex['mrr']:.4f}/{lex['hit5']:.4f}/{lex['trap_fail']}）"
    )
