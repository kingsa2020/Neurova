# -*- coding: utf-8 -*-
"""M1：蒸馏候选自包含 + 实体显化契约。

红灯先行：实现前 `distiller._isSelfContained`/重写链不存在，含代词的候选
原样进 pending；本文件应红。实现后：
- sparse（默认）不重写、只计数；
- full 对失败候选做一次有界重写，失败保留原文；
- 敏感内容先过 admission 判断，不送重写；
- 显式实体句原样通过。
"""
import asyncio
import json
from types import SimpleNamespace

import pytest

from neurova.memory import distiller as distill
from neurova.memory import pending_memory as pending_memory_module
from neurova.memory.pending_memory import get_pending_memory_store

WINDOW_INPUT = "请帮我把这个项目背景记录下来，后续对话请保持口径一致，不要偏离既定结论"
WINDOW_REPLY = "好的，我已理解该项目背景，并会在后续回答中保持同一口径与结论。"


def run(coro):
    return asyncio.run(coro)


def candidatesJson(*items) -> str:
    return json.dumps(list(items), ensure_ascii=False)


class RoutedLLM:
    """按 prompt 路由：抽取返回候选 JSON，改写返回脚本化句子。"""

    def __init__(self, extraction: str, rewrites=()):
        self.extraction = extraction
        self.rewrites = list(rewrites)
        self.calls = []

    async def chat(self, messages, **kwargs):
        prompt = messages[0]["content"]
        self.calls.append(prompt)
        if "改写" in prompt:
            if not self.rewrites:
                raise AssertionError("unexpected rewrite call")
            return SimpleNamespace(content=self.rewrites.pop(0))
        return SimpleNamespace(content=self.extraction)


def makeAgent(llm, agent_id="agent-m1"):
    return SimpleNamespace(llm_client=llm, config=SimpleNamespace(agent_id=agent_id))


@pytest.fixture
def freshStore(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(pending_memory_module, "_process_store", None)
    return get_pending_memory_store()


def _counterDelta(before, after, key):
    return after.get(key, 0) - before.get(key, 0)


class TestSparseMode:
    def test_pronounCandidateKeptAndFlagged(self, freshStore, monkeypatch):
        monkeypatch.setenv("NEUROVA_MEMORY_DISTILL", "1")
        llm = RoutedLLM(candidatesJson({
            "content": "他很喜欢这个方案",
            "category": "fact",
            "entities": ["张三", "方案X"],
        }))
        before = distill.distillCounters()
        out = run(distill.distillTurnMemory(
            makeAgent(llm), user_input=WINDOW_INPUT, reply=WINDOW_REPLY, session_id="s1"))
        after = distill.distillCounters()

        assert out.get("submitted") == 1, out
        assert len(llm.calls) == 1, "sparse 不得为重写额外调用 LLM"
        pendings = freshStore.list_pending(proposed_by="distiller")
        assert pendings[0]["content"] == "他很喜欢这个方案"
        assert _counterDelta(before, after, "flagged") >= 1
        assert _counterDelta(before, after, "rewritten") == 0

    def test_explicitEntityCandidatePassesUnchanged(self, freshStore, monkeypatch):
        monkeypatch.setenv("NEUROVA_MEMORY_DISTILL", "1")
        llm = RoutedLLM(candidatesJson({
            "content": "张三喜欢方案X",
            "category": "fact",
            "entities": ["张三", "方案X"],
        }))
        before = distill.distillCounters()
        run(distill.distillTurnMemory(
            makeAgent(llm), user_input=WINDOW_INPUT, reply=WINDOW_REPLY, session_id="s1"))
        after = distill.distillCounters()

        pendings = freshStore.list_pending(proposed_by="distiller")
        assert pendings[0]["content"] == "张三喜欢方案X"
        assert _counterDelta(before, after, "selfContained") >= 1
        assert _counterDelta(before, after, "flagged") == 0


class TestFullMode:
    def test_fullRewritesPronounCandidate(self, freshStore, monkeypatch):
        monkeypatch.setenv("NEUROVA_MEMORY_DISTILL", "full")
        llm = RoutedLLM(
            candidatesJson({
                "content": "他很喜欢这个方案",
                "category": "fact",
                "entities": ["张三", "方案X"],
            }),
            rewrites=["张三喜欢方案X"],
        )
        before = distill.distillCounters()
        out = run(distill.distillTurnMemory(
            makeAgent(llm), user_input=WINDOW_INPUT, reply=WINDOW_REPLY, session_id="s1"))
        after = distill.distillCounters()

        assert out.get("submitted") == 1, out
        assert len(llm.calls) == 2, "full 每候选最多一次重写"
        pendings = freshStore.list_pending(proposed_by="distiller")
        assert pendings[0]["content"] == "张三喜欢方案X"
        assert _counterDelta(before, after, "rewritten") >= 1

    def test_rewriteFailureKeepsOriginal(self, freshStore, monkeypatch):
        monkeypatch.setenv("NEUROVA_MEMORY_DISTILL", "full")
        llm = RoutedLLM(
            candidatesJson({
                "content": "他很喜欢这个方案",
                "category": "fact",
                "entities": ["张三", "方案X"],
            }),
            rewrites=[""],
        )
        before = distill.distillCounters()
        run(distill.distillTurnMemory(
            makeAgent(llm), user_input=WINDOW_INPUT, reply=WINDOW_REPLY, session_id="s1"))
        after = distill.distillCounters()

        pendings = freshStore.list_pending(proposed_by="distiller")
        assert pendings[0]["content"] == "他很喜欢这个方案"
        assert _counterDelta(before, after, "rewriteFailed") >= 1

    def test_sensitiveCandidateIsNotRewritten(self, freshStore, monkeypatch):
        monkeypatch.setenv("NEUROVA_MEMORY_DISTILL", "full")
        sensitive = "他的 API key 是 sk-abcdefghijklmnopqrstuvwxyz012345"
        llm = RoutedLLM(
            candidatesJson({
                "content": sensitive,
                "category": "fact",
                "entities": ["张三"],
            }),
            rewrites=[],
        )
        run(distill.distillTurnMemory(
            makeAgent(llm), user_input=WINDOW_INPUT, reply=WINDOW_REPLY, session_id="s1"))

        assert len(llm.calls) == 1, "敏感内容必须先过 admission，不送重写"
        assert freshStore.list_pending(proposed_by="distiller") == []

    def test_timeDeicticWithoutEventTimeIsRewritten(self, freshStore, monkeypatch):
        monkeypatch.setenv("NEUROVA_MEMORY_DISTILL", "full")
        llm = RoutedLLM(
            candidatesJson({
                "content": "张三昨天提交了方案X",
                "category": "fact",
                "entities": ["张三", "方案X"],
            }),
            rewrites=["张三提交了方案X"],
        )
        run(distill.distillTurnMemory(
            makeAgent(llm), user_input=WINDOW_INPUT, reply=WINDOW_REPLY, session_id="s1"))

        pendings = freshStore.list_pending(proposed_by="distiller")
        assert pendings[0]["content"] == "张三提交了方案X"
        assert "昨天" not in pendings[0]["content"]

    def test_oneRewriteCallPerCandidate(self, freshStore, monkeypatch):
        monkeypatch.setenv("NEUROVA_MEMORY_DISTILL", "full")
        llm = RoutedLLM(
            candidatesJson(
                {"content": "他喜欢方案A", "category": "fact", "entities": ["张三", "方案A"]},
                {"content": "她负责方案B", "category": "fact", "entities": ["李四", "方案B"]},
                {"content": "它属于项目C", "category": "fact", "entities": ["项目C"]},
            ),
            rewrites=["张三喜欢方案A", "李四负责方案B", "项目C是一个独立项目"],
        )
        run(distill.distillTurnMemory(
            makeAgent(llm), user_input=WINDOW_INPUT, reply=WINDOW_REPLY, session_id="s1"))

        rewriteCalls = [p for p in llm.calls if "改写" in p]
        assert len(rewriteCalls) == 3
