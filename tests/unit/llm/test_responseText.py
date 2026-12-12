# -*- coding: utf-8 -*-
"""LLM 响应文本提取单源判据（R6）。

钉住 chat 信封 ``{"success": True, "response": LLMResponse}`` 的对象形态：
历史消费方按字符串写，真模型路径上拿到 dataclass repr，判分 JSON 解析
恒失败。本判据同时覆盖四个合法承载（信封 / 裸对象 / 裸串 / OpenAI choices）。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from neurova.llm.response_text import responseText
from neurova.llm_client import LLMResponse


def testEnvelopeWithLLMResponseObject():
    envelope = {"success": True, "response": LLMResponse(content='{"ok": true}')}

    assert responseText(envelope) == '{"ok": true}'


def testFailedEnvelopeIsEmpty():
    assert responseText({"success": False, "error": "boom"}) == ""
    assert responseText({"success": False, "response": LLMResponse(content="x")}) == ""


def testRawObjectAndRawString():
    assert responseText(LLMResponse(content="正文")) == "正文"
    assert responseText("裸串") == "裸串"
    assert responseText(None) == ""


def testOpenAIChoicesDictAndObject():
    asDict = {"choices": [{"message": {"content": "dict 文本"}}]}
    asObject = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="object 文本"))]
    )

    assert responseText(asDict) == "dict 文本"
    assert responseText(asObject) == "object 文本"


@pytest.mark.asyncio
async def testLLMJudgeParsesLLMResponseEnvelope():
    """根因回归：judge 的 llm_call 返回 LLMResponse 对象时必须能解析 JSON。"""
    from neurova.evolution.eval.config import EvolutionConfig
    from neurova.evolution.eval.fitness import LLMJudge

    async def llm_call(messages, model):
        return {
            "success": True,
            "response": LLMResponse(
                content='{"correctness": 0.9, "procedure_following": 0.8, '
                '"conciseness": 0.7, "feedback": "好"}'
            ),
        }

    judge = LLMJudge(EvolutionConfig(), llm_call=llm_call)
    score = await judge.score(
        task_input="t",
        expected_behavior="e",
        output="o",
        skill_text="s",
    )

    assert score.correctness == pytest.approx(0.9)
    assert score.feedback == "好"
    assert score.judge_available is True
