# -*- coding: utf-8 -*-
"""B2 自动快判定器（D8）——复用既有路由/快模型，无可用自动 fail-soft 到规则。

边界（不越过封闭契约）：
- 只回答三个有界问题：`step_done` / `needs_replan` / `risk`；答案词表封闭
  （yes/no 或 low/check），不返回自由文本决策；
- 复用仓内既有低成本判定设施：`llm.llm_router.select_model_for_request` 选
  快模型 + `MultiModelLLMClient.chat`；无可用模型/解析失败/超时自动回落确定性
  规则（`ruleDecide`），不下载第三方本地权重、不新增依赖；
- 预算与超时单源上限来自 `fast_batch`（`FAST_DECIDER_TIMEOUT_S` /
  `FAST_DECIDER_MAX_CALLS_PER_TURN`），经 `TurnComputerState.takeDeciderBudget()`
  按轮封顶；失败不阻断主流程；
- 结果只作为 `next_hint`/停步建议被消费，**不修改也不覆盖 `action_result`
  封闭契约**；无需人工启停。
"""
from __future__ import annotations

import asyncio
import inspect
import json
import re
from typing import Any, Awaitable, Callable, Dict, List, Optional

from neurova.computer_use import fast_batch

__all__ = [
    "QUESTIONS",
    "RULE_ANSWERS",
    "ruleDecide",
    "adviseFastDecision",
]

QUESTIONS = ("step_done", "needs_replan", "risk")
RULE_ANSWERS: Dict[str, frozenset] = {
    "step_done": frozenset({"yes", "no"}),
    "needs_replan": frozenset({"yes", "no"}),
    "risk": frozenset({"low", "check"}),
}

_JSON_RE = re.compile(r"\{.*\}", re.DOTALL)


def ruleDecide(question: str, context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """确定性规则判定（无网络/无模型；始终可用）。"""
    if question not in QUESTIONS:
        raise ValueError(f"未知快判定问题: {question!r}（允许 {QUESTIONS}）")
    ctx = context if isinstance(context, dict) else {}
    success = bool(ctx.get("success"))
    effect = str(ctx.get("batch_effect") or ctx.get("completion") or "")
    stopReason = str(ctx.get("stop_reason") or "")
    repeated = int(ctx.get("repeated_failure") or 0)
    stall = ctx.get("stall")
    stallSignal = (
        bool(stall.get("signal")) if isinstance(stall, dict) else bool(stall)
    )
    if question == "step_done":
        if success and effect == "confirmed" and not stopReason:
            return {"question": question, "answer": "yes", "hint": "", "source": "rules"}
        return {
            "question": question,
            "answer": "no",
            "hint": "动作尚未确认完成：先重新观察或用 computer_verify 核验，不要重复重放",
            "source": "rules",
        }
    if question == "needs_replan":
        if (
            stopReason in ("suspected_noop", "step_failed", "step_exception")
            or repeated >= fast_batch.REPEATED_FAILURE_NOTICE_THRESHOLD
            or stallSignal
            or effect in ("suspected_noop", "outcome_unknown")
        ):
            return {
                "question": question,
                "answer": "yes",
                "hint": "当前动作未完成或画面无变化：先重新观察并换策略/换工具，不要重放同一动作",
                "source": "rules",
            }
        return {"question": question, "answer": "no", "hint": "", "source": "rules"}
    # risk 补充：显式风险信号/risky 态要求确认已走审批/隔离
    signals = ctx.get("signals") or []
    if str(ctx.get("risk") or "") in ("risky", "high") or bool(signals):
        return {
            "question": question,
            "answer": "check",
            "hint": "存在显式风险信号：确认已走审批或隔离平面后再执行",
            "source": "rules",
        }
    return {"question": question, "answer": "low", "hint": "", "source": "rules"}


def _boundedPrompt(question: str, context: Dict[str, Any]) -> str:
    """只喂有界白名单字段，避免把整包工具结果/敏感文本塞进判定请求。"""
    bounded = {
        key: context.get(key)
        for key in (
            "success", "batch_effect", "completion", "stop_reason",
            "last_effect", "repeated_failure", "consecutive_look_only",
            "stall", "risk", "signals", "executed_steps", "total_steps",
        )
        if key in context
    }
    allowed = sorted(RULE_ANSWERS[question])
    return (
        f"有界问题: {question}；允许答案: {allowed}\n"
        f"上下文(JSON): {json.dumps(bounded, ensure_ascii=False, default=str)[:2000]}\n"
        "只输出 JSON 对象，形如 {\"answer\": \"yes|no|low|check\", \"hint\": \"\"}。"
    )


def _parseAnswer(raw: Any, question: str) -> Optional[Dict[str, Any]]:
    if isinstance(raw, dict):
        payload = raw
    else:
        text = str(raw or "").strip()
        if not text:
            return None
        match = _JSON_RE.search(text)
        candidate = match.group(0) if match else text
        try:
            payload = json.loads(candidate)
        except (TypeError, ValueError):
            return None
    if not isinstance(payload, dict):
        return None
    answer = str(payload.get("answer") or "").strip().lower()
    if answer not in RULE_ANSWERS[question]:
        return None
    return {"answer": answer, "hint": str(payload.get("hint") or "").strip()[:300]}


async def _autoModelCaller(
    messages: List[Dict[str, str]], timeout_s: float
) -> Any:
    """自动快模型调用（复用 LLMRouter 选型 + MultiModelLLMClient）；不可用抛错由上层回落。"""
    from neurova.llm.llm_router import RequestType, select_model_for_request

    selection = select_model_for_request(RequestType.CHAT)
    if selection is None:
        raise RuntimeError("decider_model_unavailable")
    from neurova.llm.multi_model_client import get_multi_model_client

    client = get_multi_model_client()
    result = await client.chat(
        messages, model=selection.model, provider_id=selection.provider_id
    )
    if not isinstance(result, dict) or not result.get("success"):
        raise RuntimeError("decider_model_failed")
    from neurova.llm.response_text import responseText

    return responseText(result)


async def adviseFastDecision(
    question: str,
    context: Optional[Dict[str, Any]] = None,
    *,
    timeout_s: Optional[float] = None,
    modelCaller: Optional[Callable[[List[Dict[str, str]], float], Any]] = None,
    state: Any = None,
) -> Dict[str, Any]:
    """回答有界问题：优先既有快模型（超时/失败/无模型自动回落规则）。

    `state`（TurnComputerState）提供时按轮消耗 `takeDeciderBudget()` 预算。
    返回 `{"question","answer","hint","source": "model"|"rules"|"fallback"}`。
    """
    if question not in QUESTIONS:
        raise ValueError(f"未知快判定问题: {question!r}（允许 {QUESTIONS}）")
    ctx = dict(context or {})
    rule = ruleDecide(question, ctx)
    limit = float(
        fast_batch.FAST_DECIDER_TIMEOUT_S if timeout_s is None else timeout_s
    )
    if limit <= 0:
        out = dict(rule)
        out["source"] = "rules"
        return out
    if state is not None:
        try:
            if hasattr(state, "takeDeciderBudget") and not state.takeDeciderBudget():
                out = dict(rule)
                out["source"] = "rules"
                out["budget_exhausted"] = True
                return out
        except Exception:  # noqa: BLE001 - 预算面异常按规则回落
            pass
    caller = modelCaller or _autoModelCaller
    messages = [
        {
            "role": "system",
            "content": (
                "你是电脑操控快判定器，只输出 JSON 对象，不执行动作、不提出新工具调用。"
            ),
        },
        {"role": "user", "content": _boundedPrompt(question, ctx)},
    ]

    async def _invoke() -> Any:
        result = caller(messages, limit)
        if inspect.isawaitable(result):
            result = await result
        return result

    try:
        raw = await asyncio.wait_for(_invoke(), timeout=limit)
        parsed = _parseAnswer(raw, question)
        if parsed is None:
            raise ValueError("invalid_answer")
        return {
            "question": question,
            "answer": parsed["answer"],
            "hint": parsed["hint"] or str(rule.get("hint") or ""),
            "source": "model",
            "rule_answer": rule["answer"],
        }
    except Exception as exc:  # noqa: BLE001 - 无模型/超时/解析失败自动 fail-soft 到规则
        out = dict(rule)
        out["source"] = "fallback"
        out["fallback_reason"] = type(exc).__name__
        return out
