# -*- coding: utf-8 -*-
"""A04-03：`[LLM Error]` 文本在调用生成处归一为 LLMError 异常。

根因（改前实证）：AgentLLMClient.chat 失败返回 LLMResponse(content="[LLM Error] ...")，
非流式 loop/legacy 把它当正常回复返回，ChatPipeline 继续落会话并喂经验提炼；
而流式路径抛异常走失败落点。同一失败三种语义。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from neurova.agent import legacy_call


def _pipelineForLegacy(response):
    llm = SimpleNamespace(chat=_async_return(response))
    return SimpleNamespace(llm_client=llm)


def _async_return(value):
    async def _call(*a, **kw):
        return value
    return _call


class TestLegacyCallNormal:
    def testErrorTextRaisesLLMError(self):
        from neurova.llm_client import LLMError, LLMResponse

        pipe = _pipelineForLegacy(LLMResponse(content="[LLM Error] No client available"))
        with pytest.raises(LLMError, match="No client available"):
            asyncio.run(legacy_call.callLegacyNormal(pipe, SimpleNamespace(context=[])))

    def testErrorDictRaisesLLMError(self):
        from neurova.llm_client import LLMError

        pipe = _pipelineForLegacy({"success": False, "error": "upstream down"})
        with pytest.raises(LLMError, match="upstream down"):
            asyncio.run(legacy_call.callLegacyNormal(pipe, SimpleNamespace(context=[])))

    def testNormalReplyUnchanged(self):
        from neurova.llm_client import LLMResponse

        pipe = _pipelineForLegacy(LLMResponse(content="正常回复"))
        reply = asyncio.run(legacy_call.callLegacyNormal(pipe, SimpleNamespace(context=[])))
        assert reply == "正常回复"


class TestLoopNormal:
    def testLoopErrorTextRaisesLLMError(self):
        from neurova.agent.chat_pipeline import ChatPipeline
        from neurova.llm_client import LLMError, LLMResponse

        pipe = ChatPipeline.__new__(ChatPipeline)

        async def predict_step(**kwargs):
            return LLMResponse(content="[LLM Error] quota exhausted")

        pipe._agent = SimpleNamespace(
            set_current_reasoning=lambda *a: None,
            loop=SimpleNamespace(predict_step=predict_step),
        )

        async def _auto_continue(ctx, response, reply, tools):
            return reply

        pipe._auto_continue = _auto_continue
        ctx = SimpleNamespace(context=[], metadata={}, session_id="s")
        with pytest.raises(LLMError, match="quota exhausted"):
            asyncio.run(pipe._call_loop_normal(ctx, None))
