# -*- coding: utf-8 -*-
"""记忆编译 EvalCase 案例集（suite memory-compilation-v1）。

「先 case 后修」纪律（AGENTS.md §4）在 M1/M3 模型可见 prompt 上的立案：

- `memory-distill-self-containment`：蒸馏 prompt 必须产出脱离对话仍可独立
  理解的候选（无代词、主体实体名在正文）。旧 prompt 回答“他很喜欢这个方案”
  判红；新 prompt 回答“张三喜欢这个方案”判绿。
- `standing-answer-synthesis`：常驻答案合成 prompt 必须产出成品答案而非
  证据清单。旧形态“偏好：…；偏好：…”判红；新合成“用户偏好…。”判绿。

判据全部确定性、零模型费用（cost_hint 显式 est_tokens=0）；评测手动跑，
CI 只跑判据单测。import 后显式调用 `register()`，避免测试清空注册表后
模块级注册态失配。
"""
from __future__ import annotations

from typing import Tuple

from neurova.benchmark.suite_eval import EvalCase, listEvalCases, registerEvalCase

CASE_SUITE_ID = "memory-compilation-v1"
DISTILL_SUBJECT_ID = "memory.distiller.self_containment"
STANDING_SUBJECT_ID = "memory.standing_answer.synthesis"

CASE_SOURCE = {
    "kind": "review",
    "ref": "docs/04-plans/2026-12-09-memory-compilation-and-multihop-eval-plan.md#M1-M3",
}
CASE_COST_HINT = {"model": "deterministic-check", "est_tokens": 0}

#: 蒸馏候选的自包含判据：无指代词 + 主体实体名出现 + 不是原始对话前缀。
_DISTILL_PRONOUNS = (
    "他", "她", "它", "这个", "那个", "上述", "前者", "后者", "这里", "那里",
)


def _checkDistillSelfContained(answer: str) -> Tuple[bool, str]:
    text = str(answer or "").strip()
    if not text:
        return False, "空回答"
    if text.startswith(("用户:", "用户：", "助手:", "助手：")):
        return False, "仍是原始对话前缀"
    hit = next((word for word in _DISTILL_PRONOUNS if word in text), "")
    if hit:
        return False, f"含指代词 {hit!r}"
    if "张三" not in text:
        return False, "缺主体实体 张三"
    return True, ""


def _checkStandingAnswer(answer: str) -> Tuple[bool, str]:
    text = str(answer or "").strip()
    if not text:
        return False, "空回答"
    if text.endswith("；") or "；" in text:
        return False, "仍是证据清单（含分号分隔）"
    if not text.endswith("。"):
        return False, "不是完整句子"
    if "深色主题" not in text or "深色模式" not in text:
        return False, "缺证据中的关键事实"
    if any(word in text for word in ("他", "她", "它", "这个", "那个")):
        return False, "含指代词"
    return True, ""


DISTILL_CASE = EvalCase(
    case_id="memory-distill-self-containment",
    suite_id=CASE_SUITE_ID,
    prompt=(
        "用户：请记住，张三很喜欢方案X，后续都按这个口径。\n"
        "助手：好的，张三喜欢方案X。"
    ),
    check=_checkDistillSelfContained,
    subject_id=DISTILL_SUBJECT_ID,
    source=CASE_SOURCE,
    cost_hint=CASE_COST_HINT,
)

STANDING_CASE = EvalCase(
    case_id="standing-answer-synthesis",
    suite_id=CASE_SUITE_ID,
    prompt=(
        "主题：偏好：用户喜欢深色主\n证据：\n"
        "- [m1] 偏好：用户喜欢深色主题\n"
        "- [m2] 偏好：用户喜欢深色模式"
    ),
    check=_checkStandingAnswer,
    subject_id=STANDING_SUBJECT_ID,
    source=CASE_SOURCE,
    cost_hint=CASE_COST_HINT,
)

CASES = (DISTILL_CASE, STANDING_CASE)


def register() -> None:
    """幂等注册两张 case（测试清空注册表后可重复调用）。"""
    existing = {case.case_id for case in listEvalCases()}
    for case in CASES:
        if case.case_id not in existing:
            registerEvalCase(case)
