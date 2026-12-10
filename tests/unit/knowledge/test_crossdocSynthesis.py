# -*- coding: utf-8 -*-
"""M5-lite：跨文档合成候选（证据约束 + 人工审阅 + 默认关）。

前置读数（2026-12-10，知识库侧 24 条目/80 题）：hit@5=0.875 但
support_coverage=0.362、trap_fail=25/80——检索能碰到一条，但不足合成答案。
本卡只做受控试点：
- 离线把跨条目题交给 LLM，只允许用 support 事实作答；
- 逐条校验 used_chunk_ids ⊆ support、quotes 必须是原文子串、答案无指代词；
- 候选先落 JSONL 账本（pending），人工 approve 后才写知识条目；
- 不直写 knowledge_facts；不自动转正；默认门控 off。
"""
from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

import pytest

from neurova.knowledge import crossdoc_synthesis as cds


class _FakeRepo:
    def __init__(self):
        self.created: List[Dict[str, Any]] = []

    def create_knowledge(self, **kwargs):
        self.created.append(kwargs)
        return {"knowledge_id": "k-new-1"}


def _support():
    return [
        {"chunk_id": "c1", "text": "项目甲 的 负责人 是 张三"},
        {"chunk_id": "c2", "text": "张三 的 城市 是 上海"},
    ]


def _validJson():
    return {
        "answer": "项目甲的负责人是张三，张三的城市是上海。",
        "used_chunk_ids": ["c1", "c2"],
        "quotes": ["项目甲 的 负责人 是 张三", "张三 的 城市 是 上海"],
    }


class TestGate:
    def test_defaultOff(self, monkeypatch):
        monkeypatch.delenv(cds.SYNTHESIS_ENV, raising=False)
        assert cds.synthesisEnabled() is False


class TestSynthesizeValidation:
    def test_validCandidateKeepsEvidence(self):
        out = cds.synthesizeCandidate(
            "「项目甲」的负责人对应的城市是什么？",
            _support(),
            lambda prompt: json.dumps(_validJson(), ensure_ascii=False),
        )
        assert out["status"] == "ok", out
        assert out["answer"].endswith("。")
        assert out["used_chunk_ids"] == ["c1", "c2"]
        assert out["quotes"]

    def test_usedIdOutsideSupportRejected(self):
        bad = _validJson()
        bad["used_chunk_ids"] = ["c1", "c9"]
        out = cds.synthesizeCandidate("q", _support(), lambda p: json.dumps(bad, ensure_ascii=False))
        assert out["status"] == "rejected"
        assert "used_chunk_ids" in out["reason"]

    def test_quoteNotInEvidenceRejected(self):
        bad = _validJson()
        bad["quotes"] = ["编造的证据"]
        out = cds.synthesizeCandidate("q", _support(), lambda p: json.dumps(bad, ensure_ascii=False))
        assert out["status"] == "rejected"
        assert "quote" in out["reason"]

    def test_pronounAnswerRejected(self):
        bad = _validJson()
        bad["answer"] = "他是张三，他的城市是上海。"
        out = cds.synthesizeCandidate("q", _support(), lambda p: json.dumps(bad, ensure_ascii=False))
        assert out["status"] == "rejected"
        assert "指代" in out["reason"]

    def test_badJsonRejected(self):
        out = cds.synthesizeCandidate("q", _support(), lambda p: "不是 JSON")
        assert out["status"] == "rejected"


class TestCandidateStore:
    def testDedupeApproveReject(self, tmp_path):
        store = cds.CrossDocCandidateStore(tmp_path / "candidates.jsonl")
        repo = _FakeRepo()
        scope = {"agent_id": "default", "tenant_id": "default", "owner_user_id": "1"}

        first = store.propose(
            question="「项目甲」的负责人对应的城市是什么？",
            answer="张三的城市是上海。",
            support_chunk_ids=["c1", "c2"],
            used_chunk_ids=["c1", "c2"],
            quotes=["张三 的 城市 是 上海"],
            **scope,
        )
        assert first["status"] == "pending"
        second = store.propose(
            question="「项目甲」的负责人对应的城市是什么？",
            answer="张三的城市是上海。",
            support_chunk_ids=["c1", "c2"],
            used_chunk_ids=["c1", "c2"],
            quotes=["张三 的 城市 是 上海"],
            **scope,
        )
        assert second["candidate_id"] == first["candidate_id"]
        assert len(store.list(status="pending")) == 1

        approved = store.approve(first["candidate_id"], repo, agentId="default", tenantId="default", userName="admin")
        assert approved["status"] == "approved"
        assert approved["knowledge_id"] == "k-new-1"
        assert repo.created and repo.created[0]["source_type"] == "crossdoc_synthesis"
        assert repo.created[0]["agent_id"] == "default"
        # 题面必须进正文，否则检索索引不认题面（2026-12-10 严格口径实测 2/6）
        content = repo.created[0]["content"]
        assert "问题：" in content and "答案：" in content
        assert "「项目甲」的负责人对应的城市是什么？" in content
        assert store.list(status="approved")[0]["candidate_id"] == first["candidate_id"]

        third = store.propose(
            question="第二个问题", answer="答案。", support_chunk_ids=["c1"],
            used_chunk_ids=["c1"], quotes=["项目甲 的 负责人 是 张三"], **scope,
        )
        rejected = store.reject(third["candidate_id"], reason="证据不足", decided_by="admin")
        assert rejected["status"] == "rejected"
        assert store.list(status="pending") == []

    def test_scopeFiltered(self, tmp_path):
        store = cds.CrossDocCandidateStore(tmp_path / "candidates.jsonl")
        store.propose(
            question="q-a", answer="a。", support_chunk_ids=["c1"], used_chunk_ids=["c1"],
            quotes=["项目甲 的 负责人 是 张三"],
            agent_id="agent-a", tenant_id="t-a", owner_user_id="u-a",
        )
        store.propose(
            question="q-b", answer="b。", support_chunk_ids=["c1"], used_chunk_ids=["c1"],
            quotes=["项目甲 的 负责人 是 张三"],
            agent_id="agent-b", tenant_id="t-b", owner_user_id="u-b",
        )
        onlyA = store.list(agentId="agent-a", tenantId="t-a", ownerUserId="u-a")
        assert [c["question"] for c in onlyA] == ["q-a"]
