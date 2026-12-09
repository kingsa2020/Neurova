# -*- coding: utf-8 -*-
"""M4：memory_probe 工具契约（tool-first 多轮召回探针）。

前置（已有读数）：tier2 语料 adaptive 把 support_coverage 0.60→0.775，
单跳 hit@k 0.975 vs oracle 1.0——多跳确有缺口，才立项本卡。

红灯先行：实现前 `neurova.agent.memory_probe` 不存在、schema/dispatch 无此工具。
钉死：
- 拆题 prompt 单源：ChatRetrievalMixin._decompose_query 委托共享实现（不复制第二份）；
- 多候选实体不擅自替用户选，返回候选清单 + 证据；
- 连续无新命中即停并记 memory gap（不静默吞）；
- 跨作用域检索由注入的 retrieve 决定，探针不得自行扩域；
- 预算：max_rounds 钳位 ≤2、子查询 ≤6。
"""
import asyncio

import pytest

from neurova.builtin_tools import _BUILTIN_SCHEMAS, get_builtin_tool_params


def run(coro):
    return asyncio.run(coro)


def _item(memoryId, content, score=1.0, entities=()):
    return {
        "memory_id": memoryId,
        "content": content,
        "score": score,
        "metadata": {"entities": list(entities)} if entities else {},
    }


class TestToolSurface:
    def test_schemaRegistered(self):
        assert "memory_probe" in _BUILTIN_SCHEMAS
        schema = get_builtin_tool_params("memory_probe")
        params = schema["parameters"]
        assert "question" in params["properties"]
        assert params["required"] == ["question"]
        assert params["properties"]["max_rounds"]["maximum"] <= 2

    def test_dispatchTargetExists(self):
        from neurova.tool_executor import ToolExecutor

        target = ToolExecutor._builtin_dispatch.get("memory_probe")
        assert target, "memory_probe 有 schema 必须有执行体"
        assert callable(getattr(ToolExecutor, target, None))

    def test_declaredReadOnly(self):
        cap = _BUILTIN_SCHEMAS["memory_probe"]["capability"]
        assert cap["readOnly"] is True
        assert cap["writeScopes"] == ("none",)


class TestDecomposeSingleSource:
    def test_sharedHelperOwnsPrompt(self, monkeypatch):
        """拆题 prompt 在共享 helper 里；Mixin 只委托，不复制第二份。"""
        from neurova.agent import memory_probe

        calls = []

        async def fakeChat(messages, **kwargs):
            calls.append(messages)
            return type("R", (), {"content": '["子问题一", "子问题二"]'})()

        class _Llm:
            chat = staticmethod(fakeChat)

        result = run(memory_probe.decomposeQuery(_Llm(), "张三负责的项目城市是什么"))
        assert result == ["子问题一", "子问题二"]
        assert calls and "拆解" in calls[0][0]["content"]

    def test_mixinDelegatesToSharedHelper(self):
        from neurova.agent.chat_retrieval import ChatRetrievalMixin
        from neurova.agent import memory_probe

        source = ChatRetrievalMixin._decompose_query.__doc__ or ""
        assert "memory_probe.decomposeQuery" in source, (
            "ChatRetrievalMixin._decompose_query 必须委托共享实现（单源），"
            f"现文档串：{source!r}"
        )
        assert callable(memory_probe.decomposeQuery)


class TestProbeRounds:
    def test_groundingThenAnswerSeeking(self):
        from neurova.agent.memory_probe import probeMemory

        hits = {
            "「项目甲」的负责人是谁？": [_item("m1", "项目甲 的 负责人 是 张三", 0.9, ["张三"])],
            "「项目甲」的负责人对应的城市是什么？": [
                _item("m2", "张三 的 城市 是 上海", 0.8, ["张三"]),
            ],
        }

        async def retrieve(query, limit):
            return hits.get(query, [])

        out = run(probeMemory(
            "「项目甲」的负责人对应的城市是什么？",
            retrieve=retrieve,
            decompose=lambda q: ["「项目甲」的负责人是谁？", "「项目甲」的负责人对应的城市是什么？"],
            maxRounds=2,
        ))
        assert out["status"] == "answered"
        assert out["pinned_entity"] == "张三"
        assert {c["memory_id"] for c in out["citations"]} == {"m1", "m2"}
        assert out["rounds_used"] == 2

    def test_multipleEntityCandidatesAreReported(self):
        """多候选不擅自选：返回候选清单，状态 candidate_ambiguous。"""
        from neurova.agent.memory_probe import probeMemory

        hits = {
            "「星轨」的负责人是谁？": [
                _item("m1", "星轨 的 负责人 是 张三", 0.9, ["张三"]),
                _item("m2", "星轨 的 负责人 是 李四", 0.9, ["李四"]),
            ],
        }

        async def retrieve(query, limit):
            return hits.get(query, [])

        out = run(probeMemory(
            "「星轨」的负责人是谁？",
            retrieve=retrieve,
            decompose=lambda q: ["「星轨」的负责人是谁？"],
            maxRounds=2,
        ))
        assert out["status"] == "candidate_ambiguous"
        assert out["pinned_entity"] is None
        assert set(out["candidate_entities"]) == {"张三", "李四"}

    def test_deadEndStopsAndRecordsGap(self):
        """连续无新命中即停，并如实记 memory gap。"""
        from neurova.agent.memory_probe import probeMemory

        async def retrieve(query, limit):
            return []

        out = run(probeMemory(
            "「不存在」的相关信息",
            retrieve=retrieve,
            decompose=lambda q: ["「不存在」是谁？", "「不存在」在哪里？"],
            maxRounds=2,
        ))
        assert out["status"] == "no_result"
        assert out["rounds_used"] >= 1
        assert out["memory_gap"], "无结果必须记 gap，不静默吞"
        assert out["citations"] == []

    def test_budgetClamped(self):
        from neurova.agent.memory_probe import probeMemory

        seen = []

        async def retrieve(query, limit):
            seen.append(query)
            return [_item("m1", "随意内容", 0.1)]

        out = run(probeMemory(
            "问题",
            retrieve=retrieve,
            decompose=lambda q: [f"子问题{i}" for i in range(20)],
            maxRounds=99,
        ))
        assert out["rounds_used"] <= 2
        assert len(seen) <= 6, f"子查询必须 ≤6，实际 {len(seen)}"

    def test_retrieveErrorIsHonest(self):
        from neurova.agent.memory_probe import probeMemory

        async def retrieve(query, limit):
            raise RuntimeError("scope denied")

        out = run(probeMemory(
            "问题",
            retrieve=retrieve,
            decompose=lambda q: ["子问题"],
            maxRounds=1,
        ))
        assert out["status"] == "error"
        assert "scope denied" in out["reason"]


class TestGovernanceConsistency:
    def test_probeIsFailOpenReadOnly(self):
        """memory_probe 与 memory_search 同为只读：治理不可用时 fail-open 白名单须含它。"""
        from neurova.tool_layers.tool_governance import ToolGovernanceMixin

        assert "memory_probe" in ToolGovernanceMixin._GOVERNANCE_FAILOPEN_READONLY_TOOLS
        assert _BUILTIN_SCHEMAS["memory_probe"]["capability"]["readOnly"] is True
