# -*- coding: utf-8 -*-
"""文本影子 worker（T1 文本隔离执行面）——协议入口，不做任何生产写入。

父进程（``neurova.evolution.harnessn.text_shadow``）把一次候选文本的
配对评测打包成 JSON 从 stdin 传入；本进程在**临时数据根**里用既有
``SkillEvolutionRunner`` 的执行/判分路径（同一个 ``_evaluate`` /
``_score_example`` / ``_call_judge``）对候选与基线各跑一遍同一批 golden
用例，把三态读数用哨兵行写回 stdout。

为什么是独立模块而不是函数：文本臂此前只有提案产出的冻结证据
（``_textEvidenceResult`` 的已知边界）。影子测量必须跑在一个**独立进程
+ 临时数据根**里——候选文本不经生产技能库、评测花费不进生产用量账、
进程崩溃/超时不会带倒主进程。

诚实边界：

- **golden-only**：本 worker 只吃父进程给的 golden 用例；没有 golden 时
  父进程直接判 ``unevaluable``，不会调用本入口。
- **执行器来源**：子进程里没有在线 agent 位，``resolveEvolutionExecutor``
  与既有离线装配同路，回落到模拟执行器；实际执行器类别由
  ``executorKind()`` 结构推导后如实写进结论，不冒充真臂。
- **judge 可用性**：先用既有 ``_judge_available`` 探针问一次；不可用即
  ``unevaluable``（judge_unavailable），不把中性分当测量结果。

协议：

- stdin：单个 JSON 对象（见 ``loadTextShadowInput`` 的字段校验）。
- stdout：以 ``WORKER_SENTINEL`` 开头的一行 JSON（其余输出一律重定向到
  stderr，stdout 只留结论，父进程按哨兵行解析）。
- 退出码：0 = 协议成立的结论（measured/unevaluable）；1 = 结论内错误
  （status=error）；2 = 输入非法（stdout 无结论，父进程按失败处理）。
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
import traceback
from typing import Any, Dict, List

from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = [
    "WORKER_SENTINEL",
    "STATUS_MEASURED",
    "STATUS_UNEVALUABLE",
    "STATUS_ERROR",
    "REASON_NO_GOLDEN_DATASET",
    "REASON_NO_EVALUATION_CASES",
    "REASON_JUDGE_UNAVAILABLE",
    "loadTextShadowInput",
    "evaluateTextShadow",
    "main",
]

#: stdout 结论行哨兵（父进程只认这一行；与 shadow_verify 的 JSON 哨兵同款纪律）。
WORKER_SENTINEL = "__NEUROVA_TEXT_SHADOW__"

STATUS_MEASURED = "measured"
STATUS_UNEVALUABLE = "unevaluable"
STATUS_ERROR = "error"

REASON_NO_GOLDEN_DATASET = "no_golden_dataset"
REASON_NO_EVALUATION_CASES = "no_evaluation_cases"
REASON_JUDGE_UNAVAILABLE = "judge_unavailable"

#: stdin 载体的硬顶：候选/基线正文各 ≤15KB，加上有界用例，512KB 足够；
#: 超限直接拒（不给无界读留下门）。
MAX_INPUT_BYTES = 512 * 1024
#: worker 自己再夹一次用例数（父进程已按 4 条物化，双保险）。
MAX_CASES = 32
#: 文本面在既有评测路径里的 artifact_type（surfaces.sizeBudgetFor 的分支键）。
ARTIFACT_TYPE = "skill"


def _requireText(payload: Dict[str, Any], key: str, *, allowEmpty: bool = False) -> str:
    value = payload.get(key)
    if not isinstance(value, str):
        raise ValueError(f"输入缺字符串字段 {key}")
    if not allowEmpty and not value.strip():
        raise ValueError(f"输入字段 {key} 不得为空")
    return value


def _loadCases(raw: Any) -> List[Dict[str, str]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("输入字段 cases 必须是数组")
    cases: List[Dict[str, str]] = []
    for index, item in enumerate(raw[:MAX_CASES]):
        if not isinstance(item, dict):
            raise ValueError(f"cases[{index}] 必须是对象")
        taskInput = item.get("task_input")
        if not isinstance(taskInput, str) or not taskInput.strip():
            raise ValueError(f"cases[{index}].task_input 不得为空")
        expected = item.get("expected_behavior")
        cases.append(
            {
                "task_input": taskInput,
                "expected_behavior": expected if isinstance(expected, str) else "",
            }
        )
    return cases


def loadTextShadowInput(raw: str) -> Dict[str, Any]:
    """校验并归一 worker 输入；非法输入抛 ValueError（点名缺哪一格）。"""
    if not isinstance(raw, str):
        raise ValueError("输入必须是 UTF-8 文本")
    if len(raw.encode("utf-8", errors="replace")) > MAX_INPUT_BYTES:
        raise ValueError(f"输入超过 {MAX_INPUT_BYTES} 字节上限")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"输入不是合法 JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("输入必须是 JSON 对象")

    mode = str(payload.get("mode") or "stub").strip().lower()
    if mode not in ("stub", "live"):
        raise ValueError(f"mode 只接受 stub/live，收到 {mode!r}")
    stub = payload.get("stub")
    if stub is not None and not isinstance(stub, dict):
        raise ValueError("stub 必须是对象")
    return {
        "skillId": _requireText(payload, "skillId"),
        "agentId": str(payload.get("agentId") or ""),
        "candidateText": _requireText(payload, "candidateText"),
        "baselineText": _requireText(payload, "baselineText", allowEmpty=True),
        "judgeModel": str(payload.get("judgeModel") or ""),
        "mode": mode,
        "cases": _loadCases(payload.get("cases")),
        "stub": dict(stub or {}),
    }


class _StubJudge:
    """协议自证用判分桩：按 skill_text 命中候选/基线返回可预期的分。

    仅在 ``mode="stub"`` 下使用（红→绿判据与协议演练）；生产走 LLMJudge。
    """

    def __init__(self, payload: Dict[str, Any]):
        stub = payload.get("stub") or {}
        self._baselineText = payload["baselineText"]
        self._candidateText = payload["candidateText"]
        self._baselineScore = float(stub.get("baselineScore", 0.5))
        self._candidateScore = float(stub.get("candidateScore", 0.6))
        self._penaltyScore = float(stub.get("penaltyScore", 0.05))
        self._penaltyCases = {
            str(task) for task in (stub.get("candidatePenaltyCases") or [])
        }

    async def score(self, *, task_input: str, skill_text: str, **_kwargs: Any) -> float:
        if skill_text == self._candidateText:
            if task_input in self._penaltyCases:
                return self._penaltyScore
            return self._candidateScore
        if skill_text == self._baselineText:
            return self._baselineScore
        return 0.5


class _StubAgent:
    """协议自证用执行器桩：回显技能正文指纹；可选延迟用于超时判据。"""

    def __init__(self, delaySeconds: float = 0.0):
        self._delaySeconds = max(0.0, float(delaySeconds or 0.0))

    async def run(self, *, skill_text: str, task_input: str) -> str:
        if self._delaySeconds:
            await asyncio.sleep(self._delaySeconds)
        return f"stub-output:{skill_text[:64]}"


def _buildRunner(payload: Dict[str, Any]):
    """构造 runner：stub 全桩；live 复用生产同一套判分/执行装配路径。"""
    from neurova.evolution.eval.config import EvolutionConfig
    from neurova.evolution.eval.runner import SkillEvolutionRunner

    cfg = EvolutionConfig(judge_model=payload["judgeModel"])
    if payload["mode"] == "stub":
        judge = _StubJudge(payload)
        agent = _StubAgent((payload.get("stub") or {}).get("delaySeconds") or 0.0)
        return SkillEvolutionRunner(cfg, judge=judge, agent=agent), "stub", cfg

    from neurova.evolution.eval.fitness import LLMJudge
    from neurova.evolution.eval.service import (
        executorKind,
        resolveEvolutionExecutor,
    )

    judge = LLMJudge(cfg)
    executor = resolveEvolutionExecutor(
        None, config=cfg, skill_name=payload["skillId"], agent_id=payload["agentId"]
    )
    return (
        SkillEvolutionRunner(cfg, judge=judge, agent=executor),
        executorKind(executor),
        cfg,
    )


def _unevaluable(reason: str, **extra: Any) -> Dict[str, Any]:
    return {"status": STATUS_UNEVALUABLE, "reason": reason, **extra}


async def evaluateTextShadow(payload: Dict[str, Any]) -> Dict[str, Any]:
    """对候选/基线在**同一批 golden 用例**上配对测量，返回诚实三态读数。"""
    started = time.monotonic()
    cases = [
        dict(item) for item in payload["cases"]
    ]
    if not cases:
        return _unevaluable(REASON_NO_EVALUATION_CASES, cases=0)

    from neurova.evolution.eval.dataset import EvalExample
    from neurova.evolution.eval.runner import _caseRegressionReadout

    examples = [EvalExample.from_dict(item) for item in cases]
    runner, executorKindName, cfg = _buildRunner(payload)

    from neurova.core.data_root import get_data_root
    from neurova.core.usage_accounting import get_usage_accounting

    tokensBefore = get_usage_accounting().snapshot()["total"]["total_tokens"]

    available = await runner._judge_available(
        payload["candidateText"], examples, ARTIFACT_TYPE
    )
    if not available:
        return _unevaluable(
            REASON_JUDGE_UNAVAILABLE,
            cases=len(examples),
            executorKind=executorKindName,
            dataRoot=str(get_data_root()),
        )

    baselineAvg, baselineDetails = await runner._evaluate(
        payload["baselineText"], examples, ARTIFACT_TYPE, arm="baseline"
    )
    candidateAvg, candidateDetails = await runner._evaluate(
        payload["candidateText"], examples, ARTIFACT_TYPE, arm="candidate"
    )

    baselineScores = {
        ex.task_input: (score, failed)
        for ex, score, _o, _f, failed, _env in baselineDetails
    }
    candidateScores = {
        ex.task_input: (score, failed)
        for ex, score, _o, _f, failed, _env in candidateDetails
    }
    caseScores = {
        task: {
            "baseline": baselineScores[task][0],
            "candidate": candidateScores[task][0],
            "baseline_failed": baselineScores[task][1],
            "candidate_failed": candidateScores[task][1],
        }
        for task in candidateScores
        if task in baselineScores
    }
    regressions, unevidenced = _caseRegressionReadout(caseScores)
    evalErrors = sum(
        int(failed)
        for _ex, _score, _o, _f, failed, _env in baselineDetails + candidateDetails
    )
    tokensAfter = get_usage_accounting().snapshot()["total"]["total_tokens"]
    tokensUsed = max(0, int(tokensAfter) - int(tokensBefore))

    return {
        "status": STATUS_MEASURED,
        "skillId": payload["skillId"],
        "mode": payload["mode"],
        "executorKind": executorKindName,
        "judgeModel": str(cfg.judge_model or ""),
        "cases": len(examples),
        "baselineScore": round(float(baselineAvg), 6),
        "candidateScore": round(float(candidateAvg), 6),
        "improvement": round(float(candidateAvg) - float(baselineAvg), 6),
        "caseRegressions": list(regressions),
        "unevidencedCases": list(unevidenced),
        "evalErrors": int(evalErrors),
        "caseAllowance": max(0, int(cfg.case_regression_allowance)),
        "caseScores": caseScores,
        "tokensUsed": tokensUsed,
        "durationMs": int((time.monotonic() - started) * 1000),
        "dataRoot": str(get_data_root()),
    }


def main(argv: List[str] | None = None) -> int:
    """stdin JSON → 配对评测 → stdout 哨兵行；stdout 之外一律重定向到 stderr。"""
    del argv  # 本入口不收命令行参数（载荷全在 stdin，避免 argv 泄露正文）
    realStdout = sys.stdout
    # 评测链里的日志/进度输出一律走 stderr：stdout 只留给哨兵行。
    sys.stdout = sys.stderr
    try:
        try:
            raw = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1).decode(
                "utf-8", errors="replace"
            )
            payload = loadTextShadowInput(raw)
        except ValueError as exc:
            print(f"text shadow worker 输入非法: {exc}", file=sys.stderr)
            return 2
        try:
            result = asyncio.run(evaluateTextShadow(payload))
        except Exception as exc:  # noqa: BLE001 - 结论内报错，父进程按失败处理
            traceback.print_exc(file=sys.stderr)
            result = {
                "status": STATUS_ERROR,
                "reason": f"{type(exc).__name__}: {str(exc)[:400]}",
            }
    finally:
        sys.stdout = realStdout
    print(WORKER_SENTINEL + json.dumps(result, ensure_ascii=False), flush=True)
    return 0 if result.get("status") in (STATUS_MEASURED, STATUS_UNEVALUABLE) else 1


if __name__ == "__main__":  # pragma: no cover - 子进程入口
    raise SystemExit(main())
