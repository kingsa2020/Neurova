# -*- coding: utf-8 -*-
"""UO-7 Agent 级「无/有本体」配对评测 CLI（本地手动，零付费模型）。

本脚本是本地手动协议的薄执行壳：题集 JSON + 各臂回答 JSON（由任何外部
Agent/harness 产出）→ 调 `neurova.benchmark.agent_ontology_eval` 出配对报告。
不连模型、不写数据库、不写 suite_run_store；只有显式 `--out` 才写本地 JSON。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _summary(report: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "protocol": report.get("protocol"),
        "status": report.get("status"),
        "questions_total": report.get("questions_total"),
        "runs_per_question": report.get("runs_per_question"),
        "baseline_arm": report.get("baseline_arm"),
        "budget_exhausted": report.get("budget_exhausted"),
        "elapsed_ms": report.get("elapsed_ms"),
        "arms": {
            name: {"metrics": arm.get("metrics")}
            for name, arm in (report.get("arms") or {}).items()
        },
        "paired_deltas": report.get("paired_deltas") or {},
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="UO-7 Agent 级「无/有本体」配对评测（本地手动，零付费模型）")
    parser.add_argument("--questions", required=True, help="题集 JSON（showcase 默认拒绝）")
    parser.add_argument("--answers", required=True,
                        help="各臂回答 JSON：{arm: {question_id: answer|{answer,tools}}}")
    parser.add_argument("--runs", type=int, default=3, help="每题每臂重复次数（majority-of-k）")
    parser.add_argument("--timeout-s", type=float, default=None, help="单次跑批超时秒数")
    parser.add_argument("--budget-s", type=float, default=None, help="整场评测时间预算秒数")
    parser.add_argument("--allow-showcase", action="store_true",
                        help="显式放行 showcase 题集（默认拒绝，防污染）")
    parser.add_argument("--summary", action="store_true", help="只输出臂指标与配对差")
    parser.add_argument("--out", help="把报告 JSON 写入本地文件（可选；不写库）")
    args = parser.parse_args(argv)

    try:
        from neurova.benchmark.agent_ontology_eval import (
            loadQuestionSet,
            runAgentOntologyEval,
        )

        loaded = loadQuestionSet(args.questions, allowShowcase=args.allow_showcase)
        answersRaw = json.loads(Path(args.answers).read_text(encoding="utf-8"))
        if not isinstance(answersRaw, dict) or not answersRaw:
            raise ValueError("answers JSON 必须是非空对象 {arm: {question_id: answer}}")
        answers: Dict[str, Dict[str, Any]] = {}
        for armName, mapping in answersRaw.items():
            if not isinstance(mapping, dict):
                raise ValueError("answers.%s 必须是 {question_id: answer} 对象" % armName)
            answers[str(armName)] = mapping

        def makeArm(armName: str):
            mapping = answers[armName]

            def _answer(question):
                return mapping.get(question.question_id, "")

            return _answer

        arms = {name: makeArm(name) for name in answers}
        report = runAgentOntologyEval(
            loaded["questions"],
            arms,
            runs=args.runs,
            timeoutSeconds=args.timeout_s,
            budgetSeconds=args.budget_s,
            costNote={"run_by": "manual", "paid_model": False},
        )
        payload = _summary(report) if args.summary else report
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        print(text)
        if args.out:
            Path(args.out).write_text(text, encoding="utf-8")
        return 0
    except Exception as exc:  # noqa: BLE001 - CLI 诚实报错，不静默零分
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
