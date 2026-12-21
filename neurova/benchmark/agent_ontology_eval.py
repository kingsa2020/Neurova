# -*- coding: utf-8 -*-
"""UO-7：Agent 级「无/有本体」配对评测协议（本地手动，零付费模型）。

机制对照（只借方法，不搬实现/题面/命名）：
- **同 Agent / 同题集配对**：同一批题目分别喂给无本体 baseline 臂与有本体臂
  （工具或注入由调用方注入 answerFn——同一 Agent 只换配置），产出 per-arm
  指标与逐题配对胜负差（wins / losses / ties / delta_pass_rate）；
- **majority-of-k**：每题每臂重复 runs 次（默认 3），多数票通过（needs =
  runs//2+1）；同时报 mean_per_run_accuracy，单次抖动不冒充稳定结论；
- **工具调用率**：answerFn 可返回 str 或 `{answer, tools/tool_calls}` /
  `ArmAnswer`；统计 tool_call_rate、ontology_tool_rate、avg_tool_calls；
- **预算 / 超时**：单次超 timeoutSeconds（返回后按 elapsed 判定或 TimeoutError）
  记 infra_timeout；全局 budgetSeconds 耗尽即停止剩余跑批并置
  status=budget_exhausted；器械故障（infra_*）不冒充零分题，judged 不足多数
  门槛诚实标 measure_state=unevidenced；
- **防污染**：showcase 题集（metadata showcase=true / source=showcase / 文件名含
  showcase）默认拒绝，显式 allowShowcase 才放行；gold 可为 callable，每次判分
  现算（运行时取真值，不在题集文件里固化）；
- **数据不入库**：协议与加载器不读写数据库、不写 suite_run_store，只返回内存
  报告；CLI 仅在显式 `--out` 时写本地 JSON 文件；
- **CI 不接付费模型**：默认判据走 suite_eval 的确定性 exactAnswer /
  markersPresent（exactAnswer 仅在 gold 现算时调用）；judge 注入面留给本地手动
  评测，CI 只跑判据单测（AGENTS.md §4）。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from neurova.benchmark.suite_eval import exactAnswer, markersPresent

PROTOCOL_VERSION = "paired-ontology-agent-v1"
DEFAULT_RUNS = 3
#: 默认认定「本体工具」的名字标记（调用方可用 ontologyToolNames 覆盖）。
ONTOLOGY_TOOL_MARKERS: Tuple[str, ...] = (
    "ontology_", "knowledge_search", "knowledge_feedback", "fact_submit",
)


@dataclass
class AgentEvalQuestion:
    """一道 Agent 任务级评测题：题面 + 确定性判据（gold 精确匹配或 markers）。"""

    question_id: str
    question: str
    gold: Any = ""
    must_include: Tuple[str, ...] = ()
    showcase: bool = False


@dataclass(frozen=True)
class ArmAnswer:
    """answerFn 的结构化回答：正文 + 工具调用名（用于调用率统计）。"""

    text: str = ""
    tools: Tuple[str, ...] = ()
    tool_call_count: int = 0


def normalizeArmAnswer(raw: Any) -> ArmAnswer:
    """把 answerFn 返回值归一成 ArmAnswer（纯字符串=零工具调用）。"""
    if isinstance(raw, ArmAnswer):
        tools = tuple(str(t) for t in raw.tools if str(t))
        count = max(int(raw.tool_call_count or 0), len(tools))
        return ArmAnswer(str(raw.text or ""), tools, count)
    if isinstance(raw, dict):
        text = raw.get("answer", raw.get("text", ""))
        toolsRaw = raw.get("tools")
        if toolsRaw is None:
            toolsRaw = raw.get("tool_calls")
        tools: Tuple[str, ...] = ()
        count: Optional[int] = None
        if isinstance(toolsRaw, (list, tuple)):
            tools = tuple(str(t) for t in toolsRaw if str(t))
        elif toolsRaw is not None:
            try:
                count = int(toolsRaw)
            except (TypeError, ValueError):
                count = None
        explicit = raw.get("tool_call_count")
        if explicit is not None:
            try:
                count = int(explicit)
            except (TypeError, ValueError):
                pass
        if count is None:
            count = len(tools)
        return ArmAnswer(str(text or ""), tools, max(count, len(tools)))
    return ArmAnswer("" if raw is None else str(raw), (), 0)


def questionCheck(question: AgentEvalQuestion, answer: str) -> bool:
    """默认确定性判据：must_include 全中，否则 gold 精确匹配（运行期现算 gold）。"""
    if question.must_include:
        passed, _score, _details = markersPresent(tuple(question.must_include))(answer)
        return bool(passed)
    gold = question.gold() if callable(question.gold) else question.gold
    goldText = str(gold or "")
    if not goldText.strip():
        raise ValueError("题面 %s 缺少 gold/must_include 判据" % question.question_id)
    passed, _score, _details = exactAnswer(goldText)(answer)
    return bool(passed)


def _validateQuestions(questions: Sequence[AgentEvalQuestion], *, judgeProvided: bool) -> None:
    if not questions:
        raise ValueError("题集为空——空题集不产出可读评测结论")
    seen = set()
    for question in questions:
        if not isinstance(question, AgentEvalQuestion):
            raise ValueError("题集元素必须是 AgentEvalQuestion")
        qid = str(question.question_id or "").strip()
        if not qid:
            raise ValueError("题面 question_id 不能为空")
        if qid in seen:
            raise ValueError("题集 question_id 重复: %s" % qid)
        seen.add(qid)
        if not str(question.question or "").strip():
            raise ValueError("题目 %s 缺少题面文本" % qid)
        if judgeProvided:
            continue
        if question.must_include:
            continue
        if callable(question.gold):
            continue
        if not str(question.gold or "").strip():
            raise ValueError("题目 %s 缺少 gold/must_include 判据" % qid)


def loadQuestionSet(path: Any, *, allowShowcase: bool = False) -> Dict[str, Any]:
    """读取本地题集 JSON（只读，不写任何库）；showcase 默认拒绝（防污染）。

    形状：`{"name","description","showcase","questions":[{"id","question",
    "gold","must_include","showcase"}]}` 或裸 questions 列表。
    """
    filePath = Path(path)
    data = json.loads(filePath.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        rawQuestions = data.get("questions")
        name = str(data.get("name") or filePath.stem)
        description = str(data.get("description") or "")
        showcaseFlag = bool(data.get("showcase")) or \
            str(data.get("source") or "").strip().lower() == "showcase"
    elif isinstance(data, list):
        rawQuestions = data
        name = filePath.stem
        description = ""
        showcaseFlag = False
    else:
        raise ValueError("题集 JSON 必须是对象或问题列表")
    pathShowcase = "showcase" in filePath.name.lower()
    showcase = bool(showcaseFlag or pathShowcase)
    if showcase and not allowShowcase:
        raise ValueError(
            "拒绝 showcase 题集（防污染）：%s——确需放行请显式 allowShowcase/--allow-showcase"
            % filePath)
    if not isinstance(rawQuestions, list) or not rawQuestions:
        raise ValueError("题集缺少 questions 或为空")
    questions: List[AgentEvalQuestion] = []
    seen = set()
    for index, row in enumerate(rawQuestions):
        if not isinstance(row, dict):
            raise ValueError("第 %d 题必须是对象" % (index + 1))
        qid = str(row.get("id") or row.get("question_id") or "").strip()
        questionText = str(row.get("question") or row.get("prompt") or "").strip()
        if not qid or not questionText:
            raise ValueError("第 %d 题缺少 id/question" % (index + 1))
        if qid in seen:
            raise ValueError("题集 question_id 重复: %s" % qid)
        seen.add(qid)
        rawGold = row.get("gold")
        if rawGold is None:
            rawGold = row.get("gold_answer", "")
        gold = str(rawGold if rawGold is not None else "")
        rawMarkers = row.get("must_include") or ()
        if isinstance(rawMarkers, str) or not isinstance(rawMarkers, (list, tuple)):
            raise ValueError("题目 %s 的 must_include 必须是字符串列表" % qid)
        markers = tuple(str(item) for item in rawMarkers if str(item))
        if not markers and not gold.strip():
            raise ValueError("题目 %s 缺少 gold/must_include 判据" % qid)
        itemShowcase = bool(row.get("showcase"))
        if itemShowcase and not allowShowcase:
            raise ValueError("题目 %s 标记为 showcase，默认拒绝（防污染）" % qid)
        questions.append(AgentEvalQuestion(
            question_id=qid, question=questionText, gold=gold,
            must_include=markers, showcase=itemShowcase,
        ))
    return {
        "name": name,
        "description": description,
        "showcase": showcase,
        "questions": questions,
    }


def _isOntologyTool(toolName: str, markers: Sequence[str]) -> bool:
    lower = str(toolName or "").lower()
    for marker in markers:
        text = str(marker or "").lower()
        if text and text in lower:
            return True
    return False


def _summarizeCell(
    questionId: str, runRows: List[Dict[str, Any]], plannedRuns: int, complete: bool,
) -> Dict[str, Any]:
    judged = [row for row in runRows if row["failure_class"] == ""]
    passCount = sum(1 for row in judged if row["passed"])
    needed = plannedRuns // 2 + 1
    if not complete:
        passed: Optional[bool] = None
        measureState = "budget_exhausted"
    elif len(judged) >= needed:
        passed = passCount >= needed
        measureState = "measured"
    else:
        passed = None
        measureState = "unevidenced"
    runCount = len(runRows)
    return {
        "question_id": questionId,
        "runs_planned": plannedRuns,
        "runs": runCount,
        "runs_judged": len(judged),
        "passes": passCount,
        "needed_majority": needed,
        "passed": passed,
        "measure_state": measureState,
        "complete": bool(complete),
        "mean_per_run": round(passCount / len(judged), 6) if judged else None,
        "infra_failed": runCount - len(judged),
        "timeout_runs": sum(1 for row in runRows if row["failure_class"] == "infra_timeout"),
        "tool_calls_total": sum(int(row["tool_call_count"]) for row in runRows),
        "avg_tool_calls": (
            round(sum(int(row["tool_call_count"]) for row in runRows) / runCount, 6)
            if runCount else 0.0),
        "tool_call_rate": (
            round(sum(1 for row in runRows if row["tool_called"]) / runCount, 6)
            if runCount else 0.0),
        "ontology_tool_rate": (
            round(sum(1 for row in runRows if row["ontology_tool_called"]) / runCount, 6)
            if runCount else 0.0),
        "avg_latency_ms": (
            round(sum(float(row["latency_ms"]) for row in runRows) / runCount, 2)
            if runCount else None),
    }


def _armMetrics(
    cells: List[Dict[str, Any]], runRows: List[Dict[str, Any]], questionTotal: int,
) -> Dict[str, Any]:
    judgedRuns = [row for row in runRows if row["failure_class"] == ""]
    judgedCells = [cell for cell in cells if cell["passed"] is not None]
    passedCells = [cell for cell in cells if cell["passed"] is True]
    totalRuns = len(runRows)
    return {
        "questions_total": questionTotal,
        "questions_attempted": len(cells),
        "questions_judged": len(judgedCells),
        "questions_passed": len(passedCells),
        "pass_rate": (
            round(len(passedCells) / len(judgedCells), 6) if judgedCells else None),
        "mean_per_run_accuracy": (
            round(sum(1 for row in judgedRuns if row["passed"]) / len(judgedRuns), 6)
            if judgedRuns else None),
        "runs_total": totalRuns,
        "runs_judged": len(judgedRuns),
        "runs_infra_failed": totalRuns - len(judgedRuns),
        "timeout_runs": sum(
            1 for row in runRows if row["failure_class"] == "infra_timeout"),
        "avg_latency_ms": (
            round(sum(float(row["latency_ms"]) for row in runRows) / totalRuns, 2)
            if totalRuns else None),
        "avg_tool_calls": (
            round(sum(int(row["tool_call_count"]) for row in runRows) / totalRuns, 6)
            if totalRuns else 0.0),
        "tool_call_rate": (
            round(sum(1 for row in runRows if row["tool_called"]) / totalRuns, 6)
            if totalRuns else 0.0),
        "ontology_tool_rate": (
            round(sum(1 for row in runRows if row["ontology_tool_called"]) / totalRuns, 6)
            if totalRuns else 0.0),
        "unjudged_questions": len(cells) - len(judgedCells),
    }


def _pairedDeltas(
    questionIds: Sequence[str],
    baselineCells: Mapping[str, Dict[str, Any]],
    armCells: Mapping[str, Dict[str, Any]],
    baselineMetrics: Dict[str, Any],
    armMetrics: Dict[str, Any],
) -> Dict[str, Any]:
    pairedIds = [
        qid for qid in questionIds
        if qid in baselineCells and qid in armCells
        and baselineCells[qid]["passed"] is not None
        and armCells[qid]["passed"] is not None
    ]
    wins = sum(
        1 for qid in pairedIds
        if armCells[qid]["passed"] is True and baselineCells[qid]["passed"] is False)
    losses = sum(
        1 for qid in pairedIds
        if armCells[qid]["passed"] is False and baselineCells[qid]["passed"] is True)
    ties = len(pairedIds) - wins - losses
    passDelta = None
    if armMetrics.get("pass_rate") is not None and baselineMetrics.get("pass_rate") is not None:
        passDelta = round(armMetrics["pass_rate"] - baselineMetrics["pass_rate"], 6)
    return {
        "paired_questions": len(pairedIds),
        "wins": wins,
        "losses": losses,
        "ties": ties,
        "net_wins": wins - losses,
        "delta_pass_rate": round((wins - losses) / len(pairedIds), 6) if pairedIds else None,
        "arm_pass_rate_minus_baseline": passDelta,
    }


def runAgentOntologyEval(
    questions: Sequence[AgentEvalQuestion],
    arms: Mapping[str, Callable[[AgentEvalQuestion], Any]],
    *,
    baselineArm: str = "baseline",
    runs: int = DEFAULT_RUNS,
    judge: Optional[Callable[[AgentEvalQuestion, str], Any]] = None,
    timeoutSeconds: Optional[float] = None,
    budgetSeconds: Optional[float] = None,
    ontologyToolNames: Sequence[str] = ONTOLOGY_TOOL_MARKERS,
    clockFn: Callable[[], float] = time.perf_counter,
    costNote: Optional[dict] = None,
) -> Dict[str, Any]:
    """配对评测主入口：只读内存协议，不写数据库 / suite_run_store。"""
    questionList = list(questions or [])
    _validateQuestions(questionList, judgeProvided=judge is not None)
    armMap = dict(arms or {})
    if baselineArm not in armMap:
        raise ValueError("arms 必须包含 baseline 臂 %r" % baselineArm)
    if len(armMap) < 2:
        raise ValueError("配对评测至少需要 baseline 臂与一个本体臂")
    runs = int(runs)
    if runs < 1:
        raise ValueError("runs 必须 >= 1")
    if timeoutSeconds is not None and float(timeoutSeconds) <= 0:
        raise ValueError("timeoutSeconds 必须 > 0")
    if budgetSeconds is not None and float(budgetSeconds) <= 0:
        raise ValueError("budgetSeconds 必须 > 0")

    armOrder = [baselineArm] + [name for name in armMap if name != baselineArm]
    started = clockFn()
    deadline = (
        started + float(budgetSeconds) if budgetSeconds is not None else None)
    judgeFn = judge if judge is not None else (
        lambda question, answer: questionCheck(question, answer))

    budgetExhausted = False
    stopAll = False
    cellsByArm: Dict[str, Dict[str, Dict[str, Any]]] = {
        name: {} for name in armOrder}
    runRowsByArm: Dict[str, List[Dict[str, Any]]] = {
        name: [] for name in armOrder}

    for armName in armOrder:
        if stopAll:
            break
        answerFn = armMap[armName]
        for question in questionList:
            if deadline is not None and clockFn() >= deadline:
                budgetExhausted = True
                stopAll = True
                break
            runRows: List[Dict[str, Any]] = []
            complete = True
            for runIndex in range(runs):
                if deadline is not None and clockFn() >= deadline:
                    budgetExhausted = True
                    complete = False
                    stopAll = True
                    break
                startedRun = clockFn()
                failureClass = ""
                error: Optional[str] = None
                answer = ArmAnswer()
                passed = False
                score = 0.0
                try:
                    raw = answerFn(question)
                    elapsed = max(0.0, clockFn() - startedRun)
                    answer = normalizeArmAnswer(raw)
                    if timeoutSeconds is not None and elapsed > float(timeoutSeconds):
                        failureClass = "infra_timeout"
                        error = "timeout: %.3fs > %.3fs" % (
                            elapsed, float(timeoutSeconds))
                except TimeoutError as exc:
                    elapsed = max(0.0, clockFn() - startedRun)
                    failureClass = "infra_timeout"
                    error = "TimeoutError: %s" % exc
                except Exception as exc:  # noqa: BLE001 - 故障隔离：行级留痕
                    elapsed = max(0.0, clockFn() - startedRun)
                    failureClass = "infra_answer"
                    error = "%s: %s" % (type(exc).__name__, exc)
                if failureClass == "":
                    try:
                        verdict = judgeFn(question, answer.text)
                        if isinstance(verdict, tuple):
                            passed = bool(verdict[0])
                            score = float(verdict[1]) if len(verdict) > 1 else (
                                1.0 if passed else 0.0)
                        else:
                            passed = bool(verdict)
                            score = 1.0 if passed else 0.0
                    except Exception as exc:  # noqa: BLE001 - 判据故障不掩盖执行事实
                        failureClass = "infra_judge"
                        error = "%s: %s" % (type(exc).__name__, exc)
                        passed = False
                        score = 0.0
                ontologyCalled = any(
                    _isOntologyTool(tool, ontologyToolNames) for tool in answer.tools)
                runRows.append({
                    "run_index": runIndex + 1,
                    "passed": bool(passed) if failureClass == "" else False,
                    "score": round(score, 6) if failureClass == "" else 0.0,
                    "failure_class": failureClass,
                    "error": error,
                    "text_snippet": answer.text[:200],
                    "tools": list(answer.tools),
                    "tool_call_count": int(answer.tool_call_count),
                    "tool_called": answer.tool_call_count > 0,
                    "ontology_tool_called": ontologyCalled,
                    "latency_ms": round(elapsed * 1000.0, 2),
                })
            cell = _summarizeCell(
                question.question_id, runRows, runs, complete)
            cellsByArm[armName][question.question_id] = cell
            runRowsByArm[armName].extend(runRows)
            if stopAll:
                break

    questionIds = [q.question_id for q in questionList]
    armReports: Dict[str, Dict[str, Any]] = {}
    metricsByArm: Dict[str, Dict[str, Any]] = {}
    for armName in armOrder:
        cells = [
            cellsByArm[armName][qid] for qid in questionIds
            if qid in cellsByArm[armName]
        ]
        metrics = _armMetrics(cells, runRowsByArm[armName], len(questionList))
        metricsByArm[armName] = metrics
        armReports[armName] = {"metrics": metrics, "per_question": cells}

    baselineCells = cellsByArm.get(baselineArm, {})
    pairedDeltas: Dict[str, Dict[str, Any]] = {}
    for armName in armOrder:
        if armName == baselineArm:
            continue
        pairedDeltas[armName] = _pairedDeltas(
            questionIds, baselineCells, cellsByArm.get(armName, {}),
            metricsByArm[baselineArm], metricsByArm[armName])

    report: Dict[str, Any] = {
        "protocol": PROTOCOL_VERSION,
        "status": "budget_exhausted" if budgetExhausted else "completed",
        "questions_total": len(questionList),
        "runs_per_question": runs,
        "baseline_arm": baselineArm,
        "budget_exhausted": budgetExhausted,
        "elapsed_ms": round(max(0.0, clockFn() - started) * 1000.0, 2),
        "arms": armReports,
        "paired_deltas": pairedDeltas,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    if costNote is not None:
        report["cost_note"] = dict(costNote)
    return report
