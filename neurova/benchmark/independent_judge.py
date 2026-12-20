# -*- coding: utf-8 -*-
"""独立 LLM judge（HS-23，可选）：异模型 + reasoning-first + 不确定时 2/3 多数复核。

默认路径仍是既有确定性多数复核（`run_recall_queries_with_review`）；本模块只在调用方
显式注入 `judge_fn` 时启用，不内置任何付费模型/网络客户端。判官模型必须与被测模型
不同（`JudgeNotIndependentError`），首判要求先给 reasoning 再给 verdict；首判不确定
（或响应不可解析）时升到 0.5 温度重问两次，取 2/3 多数；三次全不可解析显式报错，
不静默当成通过/失败。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, FrozenSet, List, Optional

DEFAULT_JUDGE_MODE = "deterministic_majority"

JUDGE_VERDICT_PASS = "pass"
JUDGE_VERDICT_FAIL = "fail"
JUDGE_VERDICT_UNCERTAIN = "uncertain"
JUDGE_VERDICTS: FrozenSet[str] = frozenset({
    JUDGE_VERDICT_PASS, JUDGE_VERDICT_FAIL, JUDGE_VERDICT_UNCERTAIN,
})

DEFAULT_JUDGE_TEMPERATURE = 0.0
RETRY_JUDGE_TEMPERATURE = 0.5
MAX_RETRY_CALLS = 2

_JSON_BLOCK = re.compile(r"\{.*\}", re.S)


class JudgeNotIndependentError(ValueError):
    """judge 模型与被测模型相同（违反独立性硬约束）。"""


class JudgeResponseError(ValueError):
    """judge 响应不可解析（三次全不可解析时显式抛出）。"""


def buildJudgePrompt(question: str, gold_answer: str, candidate_answer: str) -> str:
    """reasoning-first 判官提示：先逐条写判断理由，再输出 JSON verdict。"""
    return (
        "你是独立评测判官。请判断「候选回答」是否满足「标准答案」，只依据给定材料。\n"
        "要求：\n"
        "1. 必须先写 reasoning（判断依据，逐条核对事实/数字/范围），再给 verdict；\n"
        "2. verdict 只能是 pass / fail / uncertain 三者之一；\n"
        "3. 信息不足或无法确认时输出 uncertain，不要猜测；\n"
        "4. 只输出一个 JSON 对象，不要附加解释文字。\n"
        "\n"
        "问题：{question}\n"
        "标准答案：{gold}\n"
        "候选回答：{candidate}\n"
        "\n"
        '输出格式：{{"reasoning": "<先写推理>", "verdict": "pass|fail|uncertain"}}'
    ).format(
        question=str(question or ""),
        gold=str(gold_answer or ""),
        candidate=str(candidate_answer or ""),
    )


def parseJudgeResponse(text: Any) -> Optional[Dict[str, str]]:
    """解析判官 JSON；畸形/缺少 verdict/reasoning 返回 None（由调用方重问/报错）。"""
    if not isinstance(text, str) or not text.strip():
        return None
    candidate = text.strip()
    if not candidate.startswith("{"):
        matched = _JSON_BLOCK.search(candidate)
        if not matched:
            return None
        candidate = matched.group(0)
    try:
        payload = json.loads(candidate)
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    reasoning = str(payload.get("reasoning") or "").strip()
    verdict = str(payload.get("verdict") or "").strip().lower()
    if not reasoning or verdict not in JUDGE_VERDICTS:
        return None
    return {"reasoning": reasoning, "verdict": verdict}


@dataclass
class IndependentLlmJudge:
    """异模型独立判官（可注入 judge_fn；不内置 provider 客户端）。"""

    judge_model: str
    model_under_test: str
    judge_fn: Callable[..., str]

    def __post_init__(self) -> None:
        judgeModel = str(self.judge_model or "").strip()
        targetModel = str(self.model_under_test or "").strip()
        if not judgeModel or not targetModel:
            raise JudgeNotIndependentError("judge_model 与 model_under_test 均不能为空")
        if judgeModel.lower() == targetModel.lower():
            raise JudgeNotIndependentError(
                f"judge 模型不得与被测模型相同: {judgeModel!r}"
            )

    def _ask(self, prompt: str, *, temperature: float) -> str:
        return self.judge_fn(prompt, temperature=temperature)

    def judge(
        self, question: str, gold_answer: str, candidate_answer: str,
    ) -> Dict[str, Any]:
        prompt = buildJudgePrompt(question, gold_answer, candidate_answer)
        attempts: List[Dict[str, Any]] = []

        def _call(temperature: float) -> Optional[Dict[str, str]]:
            raw = self._ask(prompt, temperature=temperature)
            parsed = parseJudgeResponse(raw)
            attempts.append({
                "temperature": temperature, "raw": raw if isinstance(raw, str) else str(raw),
                "parsed": parsed,
            })
            return parsed

        first = _call(DEFAULT_JUDGE_TEMPERATURE)
        if first is not None and first["verdict"] != JUDGE_VERDICT_UNCERTAIN:
            return {
                "verdict": first["verdict"],
                "reasoning": first["reasoning"],
                "rounds": 1,
                "votes": [first["verdict"]],
                "attempts": attempts,
                "judge_model": self.judge_model,
                "model_under_test": self.model_under_test,
                "independent": True,
                "judge_mode": "independent_llm_majority",
                "cost": {"paid_model": False, "mode": "injected_judge_fn"},
            }

        parsedList: List[Optional[Dict[str, str]]] = [first]
        for _ in range(MAX_RETRY_CALLS):
            parsedList.append(_call(RETRY_JUDGE_TEMPERATURE))
        if all(item is None for item in parsedList):
            raise JudgeResponseError(
                f"judge 三次响应均不可解析（judge_model={self.judge_model}）"
            )
        votes = [
            (item["verdict"] if item is not None else JUDGE_VERDICT_UNCERTAIN)
            for item in parsedList
        ]
        passVotes = votes.count(JUDGE_VERDICT_PASS)
        failVotes = votes.count(JUDGE_VERDICT_FAIL)
        if passVotes >= 2:
            verdict = JUDGE_VERDICT_PASS
        elif failVotes >= 2:
            verdict = JUDGE_VERDICT_FAIL
        else:
            verdict = JUDGE_VERDICT_UNCERTAIN
        reasoning = next(
            (item["reasoning"] for item in parsedList if item is not None and item["reasoning"]),
            "",
        )
        return {
            "verdict": verdict,
            "reasoning": reasoning,
            "rounds": 1 + MAX_RETRY_CALLS,
            "votes": votes,
            "attempts": attempts,
            "judge_model": self.judge_model,
            "model_under_test": self.model_under_test,
            "independent": True,
            "judge_mode": "independent_llm_majority",
            "cost": {"paid_model": False, "mode": "injected_judge_fn"},
        }