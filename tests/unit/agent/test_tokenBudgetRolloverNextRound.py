# -*- coding: utf-8 -*-
"""token 预算达到上限后的自动续轮（2026-12-24 用户拍板）。

口径：
- 每轮达到 token 预算上限时，若任务目标尚未完成（工具轮仍在推进，或主出口
  目标验收判未达成），不终止回合，而是开启下一轮预算窗口自动续跑；
- 主出口模型已停止调用工具且无未达成目标时，不再以 token 预算拦截最终答复；
- 首轮预算窗口已用满后才重置基线，done 事件仍报告累计 usage（不丢账）。
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from neurova.agent.gates import StopAction, TokenBudgetGate
from neurova.agent.loops.anthropic_loop import AnthropicLoop
from neurova.agent.loops.openai_loop import OpenAILoop
from neurova.agent.loops.turn_run_state import TurnRunState
from neurova.core import turn_context
from neurova.llm_client import LLMResponse
from neurova.security import agent_limits_settings as als

BUDGET = 100


def _usage(total: int) -> dict:
    return {
        "prompt_tokens": max(0, total - 10),
        "completion_tokens": min(10, total),
        "total_tokens": total,
    }


def _tool_call(call_id: str = "call_1", total: int = 120) -> LLMResponse:
    return LLMResponse(
        content="",
        tool_calls=[{
            "index": 0,
            "id": call_id,
            "type": "function",
            "function": {"name": "probe_read", "arguments": "{}"},
        }],
        usage=_usage(total),
        finish_reason="tool_calls",
    )


def _final(text: str = "最终答案。", total: int = 20) -> LLMResponse:
    return LLMResponse(content=text, usage=_usage(total), finish_reason="stop")


def _limits() -> dict:
    values = dict(als.DEFAULTS)
    values.update({
        "token_budget": BUDGET,
        "max_loop_rounds": 4,
        "goal_round_budget": 4,
        "goal_max_continuations": 2,
    })
    return values


def _hasRolloverPrompt(messages) -> bool:
    return any("自动续轮" in str(m.get("content") or "") for m in messages)


class _StreamClient:
    """按轮次产出流式 chunk，并记录每轮收到的消息。"""

    def __init__(self, rounds, model: str = "probe-model"):
        self.rounds = rounds
        self.calls = []
        self.config = SimpleNamespace(
            model=model, max_tokens=0, temperature=None, top_p=None, frequency_penalty=None
        )

    async def chat_stream(self, messages=None, **kwargs):
        self.calls.append([dict(m) for m in (messages or [])])
        idx = min(len(self.calls) - 1, len(self.rounds) - 1)
        for chunk in self.rounds[idx]:
            yield chunk

    async def chat(self, messages=None, **kwargs):
        self.calls.append([dict(m) for m in (messages or [])])
        idx = min(len(self.calls) - 1, len(self.rounds) - 1)
        return self.rounds[idx][-1]


class _NormalClient:
    """按轮次返回非流式响应，并记录每轮收到的消息。"""

    def __init__(self, rounds, model: str = "probe-model"):
        self.rounds = rounds
        self.calls = []
        self.config = SimpleNamespace(
            model=model, max_tokens=0, temperature=None, top_p=None, frequency_penalty=None
        )

    async def chat(self, messages=None, **kwargs):
        self.calls.append([dict(m) for m in (messages or [])])
        idx = min(len(self.calls) - 1, len(self.rounds) - 1)
        return self.rounds[idx]


def _agent(client, *, model: str = "probe-model"):
    return SimpleNamespace(
        llm_client=client,
        config=SimpleNamespace(
            name="budget-rollover-probe",
            agent_id="budget-rollover-probe-id",
            user_id="u1",
            llm_model=model,
        ),
        _tool_messages_list=[],
        skill_registry=None,
        tool_router=None,
        current_session_id="s-budget-rollover",
    )


async def _handle_tool_calls(tool_calls, messages):
    return [
        {
            "role": "tool",
            "tool_call_id": tc.get("id", "call"),
            "name": (tc.get("function") or {}).get("name", ""),
            "content": "ok",
        }
        for tc in tool_calls
    ]


def _makeLoop(provider: str, client):
    if provider == "openai":
        loop = OpenAILoop(_agent(client))
    else:
        loop = AnthropicLoop(_agent(client, model="claude-3-5-sonnet"))
    loop.llm_client = client
    loop.agent.llm_client = client
    loop._load_agent_limits = _limits
    loop.handle_tool_calls = _handle_tool_calls
    return loop


async def _runStream(loop, messages):
    gen = await loop.predict_step(messages, tools=None, stream=True)
    return [event async for event in gen]


class TestTokenBudgetGateDecision:
    def testToolRoundExhaustedRollsOverWhenTaskIncomplete(self):
        gate = TokenBudgetGate(max_tokens=BUDGET)
        decision = gate.check({
            "round_usage": {"total_tokens": 120},
            "task_incomplete": True,
        })
        assert decision.action is StopAction.INTERRUPT_AND_CONTINUE
        assert decision.reset_token_budget is True
        assert "下一轮" in decision.continuation_prompt

    def testLoopExitDoesNotTerminateFinalAnswer(self):
        gate = TokenBudgetGate(max_tokens=BUDGET)
        decision = gate.check({
            "round_usage": {"total_tokens": 120},
            "isLoopExit": True,
        })
        assert decision.action is StopAction.BYPASS

    def testDirectGateWithoutTaskFlagsStillTerminates(self):
        gate = TokenBudgetGate(max_tokens=BUDGET)
        decision = gate.check({"round_usage": {"total_tokens": 120}})
        assert decision.action is StopAction.TERMINATE


class TestBudgetWindowState:
    def testRolloverResetsWindowButKeepsTotalUsage(self):
        state = TurnRunState.forTurn(agentId="probe")
        state.roundUsage = _usage(120)
        assert state.rolloverTokenBudget() == 1
        assert state.roundUsage["total_tokens"] == 120
        assert state.budgetUsage()["total_tokens"] == 0
        state.roundUsage = _usage(140)
        assert state.budgetUsage()["total_tokens"] == 20


class TestToolRoundRollover:
    def testOpenAIStreamAutoContinuesNextRound(self):
        client = _StreamClient([[_tool_call()], [_final()]])
        loop = _makeLoop("openai", client)
        events = asyncio.run(_runStream(loop, [{"role": "user", "content": "做任务"}]))

        assert len(client.calls) == 2, (
            f"预算达到上限后应自动开下一轮，实测只调用了 {len(client.calls)} 次"
        )
        assert _hasRolloverPrompt(client.calls[1]), "下一轮未注入自动续轮提示"
        assert not [e for e in events if e.get("type") == "gate_terminate"], (
            f"不应以 token 预算终止流：{events}"
        )
        dones = [e for e in events if e.get("type") == "done"]
        assert len(dones) == 1 and dones[0]["reply"] == "最终答案。"
        assert dones[0]["usage"]["total_tokens"] == 140, "done 用量应保留累计值"

    def testOpenAINonStreamAutoContinuesNextRound(self):
        client = _NormalClient([_tool_call(), _final()])
        loop = _makeLoop("openai", client)
        response = asyncio.run(
            loop.predict_step([{"role": "user", "content": "做任务"}], tools=None, stream=False)
        )

        assert len(client.calls) == 2, f"预算达到上限后应自动开下一轮：{len(client.calls)}"
        assert _hasRolloverPrompt(client.calls[1]), "下一轮未注入自动续轮提示"
        assert response.content == "最终答案。", response.content
        assert "token 预算" not in (response.content or "")

    def testAnthropicStreamAutoContinuesNextRound(self):
        client = _StreamClient([[_tool_call()], [_final()]])
        loop = _makeLoop("anthropic", client)
        events = asyncio.run(_runStream(loop, [{"role": "user", "content": "做任务"}]))

        assert len(client.calls) == 2
        assert _hasRolloverPrompt(client.calls[1])
        assert not [e for e in events if e.get("type") == "gate_terminate"]
        dones = [e for e in events if e.get("type") == "done"]
        assert len(dones) == 1 and dones[0]["reply"] == "最终答案。"

    def testAnthropicNonStreamAutoContinuesNextRound(self):
        client = _NormalClient([_tool_call(), _final()])
        loop = _makeLoop("anthropic", client)
        response = asyncio.run(
            loop.predict_step([{"role": "user", "content": "做任务"}], tools=None, stream=False)
        )

        assert len(client.calls) == 2
        assert _hasRolloverPrompt(client.calls[1])
        assert response.content == "最终答案。"


class TestMainExitBudgetHandling:
    def testFinalAnswerNotInterceptedByTokenBudget(self):
        client = _StreamClient([[_final("完整回答。", total=120)]])
        loop = _makeLoop("openai", client)
        events = asyncio.run(_runStream(loop, [{"role": "user", "content": "回答问题"}]))

        assert not [e for e in events if e.get("type") == "gate_terminate"], events
        dones = [e for e in events if e.get("type") == "done"]
        assert len(dones) == 1 and dones[0]["reply"] == "完整回答。"

    def testUnmetGoalAtBudgetLimitContinuesNextRound(self):
        class GoalClient:
            def __init__(self):
                self.streamRounds = [
                    [_final("先给一半。", total=120)],
                    [_final("补齐后的完整答案。", total=20)],
                ]
                self.verdicts = [
                    json.dumps({"achieved": False, "confidence": 0.9,
                                "missing": ["第二步"], "explanation": "还差一步"},
                               ensure_ascii=False),
                    json.dumps({"achieved": True, "confidence": 0.9,
                                "missing": [], "explanation": "完成"},
                               ensure_ascii=False),
                ]
                self.streamCalls = 0
                self.chatCalls = 0
                self.streamMessages = []
                self.config = SimpleNamespace(
                    model="probe-model", max_tokens=0, temperature=None,
                    top_p=None, frequency_penalty=None,
                )

            async def chat_stream(self, messages=None, **kwargs):
                self.streamCalls += 1
                self.streamMessages.append([dict(m) for m in (messages or [])])
                idx = min(self.streamCalls - 1, len(self.streamRounds) - 1)
                for chunk in self.streamRounds[idx]:
                    yield chunk

            async def chat(self, messages=None, **kwargs):
                self.chatCalls += 1
                idx = min(self.chatCalls - 1, len(self.verdicts) - 1)
                return LLMResponse(content=self.verdicts[idx])

        client = GoalClient()
        loop = _makeLoop("openai", client)
        turn_context.set_turn_goal({"statement": "把两步都做完"})
        try:
            events = asyncio.run(_runStream(loop, [{"role": "user", "content": "开始"}]))
        finally:
            turn_context.clear_turn_state()

        assert client.streamCalls == 2, "目标未达成且预算到限时应自动开下一轮"
        assert client.chatCalls == 2, "两轮出口各验收一次"
        assert not [e for e in events if e.get("type") == "gate_terminate"], events
        assert any("补齐后的完整答案。" in str(e.get("data") or "") for e in events
                   if e.get("type") == "content")
