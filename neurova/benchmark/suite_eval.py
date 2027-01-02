# -*- coding: utf-8 -*-
"""通用 suite 评测执行器（N3，2026-11-17 新建能力）。

与 `rag_eval` / `multi_agent` 同构的第三方执行链：判据注入式、逐任务故障
隔离、事实记录、不伪造分数（simulated 诚实纪律）。

背景：`neurova/api/endpoints/benchmark.py` 的 `/run` 此前只记录 simulated
运行（score=None）。原 `neurova/benchmark` 门面（7 类框架）从未服务过该端点
且已按票④退役——本模块是**新建**的执行器，不是门面复活，也不复制门面。

形态：
- 任务 = `SuiteTask`（题面 prompt + 判据 check(answer)→(passed, score, details)），
  判据随任务注入，执行器只产事实；
- 任务库按 suite_id 注册（`registerSuiteTasks`），现役种子库覆盖
  reasoning-v1 / coding-v1 / memory-v1 / creative-v1，每套 ≥20 道可判分题
  （D6 样本门槛）；判据只用 exactAnswer / markersPresent / constraintsAll
  等确定性口径，不依赖 LLM 评分；
  **multimodal-v1 按执行器可用性懒注册**（V16，本地图像 OCR 节选）：有
  可用本地 OCR 引擎时由 `multimodal_eval` 注册 20 道图像题，无引擎或显式
  `NEUROVA_MULTIMODAL_EXECUTOR=off` 时保持 `wired=false`，对该 suite 的运行
  请求走端点既有 simulated 路径，不硬考、不伪造多模态任务；
- `runSuite` 逐任务调 `answerFn(prompt)` 取回答、计量时延、按判据给分；
  answerFn 抛异常＝**评测器械故障**（failure_class=infra_answer，行级记 0 分
  与 error 事实、计入 tasks_total，但不进任务失败集合、不进均分母，见
  `runSuite` docstring），不中断整个 run、不悄悄剔除、不谎报；
- coding 套件种子题采用「读代码答输出值」形式（判分确定性精确匹配）；
  「让 LLM 写代码并在服务端执行」的判分面涉及任意代码执行安全，不在本批落地。

LLM 通道由调用方注入（端点侧复用 `_rag_llm_fn` 单一事实源），本模块不关心
provider 细节；无通道时由端点如实 503，不在本模块伪造回答。

「先 case 后修」纪律（E1，模型可见文本改动的前置门）：
工具描述/任务书/验收 rubric/prompt 模板等模型可见文本改动，必须先提交对该文本
会失败、对改后文本通过的 eval case（`EvalCase` + `assertCaseRedGreen` 红绿自检），
case 须标注来源（Issue/事故/评审）与成本口径；覆盖检查单源是
`validateCaseFirst`。D-H 口径：**评测手动跑 + 成本标注**（cost_hint/cost_note
落事实记录），CI 只跑判据单测，不接付费模型跑。
"""
from __future__ import annotations

import hashlib
import threading
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from neurova.core.logger import get_logger

logger = get_logger(__name__)

CheckFn = Callable[[str], Tuple[bool, float, dict]]
_ANSWER_SNIPPET_LEN = 400
_SCORE_DIGITS = 6

# ── 任务与判据 ─────────────────────────────────────────────────────

@dataclass
class SuiteTask:
    """一道评测题：题面 + 判据。判据输入被测方回答，输出 (passed, score, details)。"""

    task_id: str
    prompt: str
    check: CheckFn
    description: str = ""


_PUNCT = "。．，、；：！？!?,.;:~～…—·-_'\"“”‘’（）()《》<>【】[]{}|\\\n\r\t"


def normalizeAnswer(answer: str) -> str:
    """归一化：NFKC（全角→半角）+ 小写 + 去首尾空白与标点。判分确定性单源。

    只去**首尾**空白/标点，不去内部空格——"1 5" 与 "15" 必须不等，
    判分从严（宁可判错不给误判对）。
    """
    text = unicodedata.normalize("NFKC", str(answer or "")).strip().lower()
    return text.strip(_PUNCT)


def exactAnswer(gold: str) -> CheckFn:
    """精确匹配判据（归一化后相等）。"""

    def _check(answer: str) -> Tuple[bool, float, dict]:
        normalized = normalizeAnswer(answer)
        passed = normalized == normalizeAnswer(gold)
        return passed, (1.0 if passed else 0.0), {"gold": gold, "answer": normalized}

    return _check


def markersPresent(markers: Sequence[str]) -> CheckFn:
    """多标记判据：全部命中才 passed，按命中比例给分（部分诚实给分）。"""

    def _check(answer: str) -> Tuple[bool, float, dict]:
        text = str(answer or "")
        missing = [m for m in markers if m not in text]
        score = round((len(markers) - len(missing)) / max(len(markers), 1), _SCORE_DIGITS)
        return (not missing), score, {"missing_markers": missing, "gold": list(markers)}

    return _check


def _startsWith(prefix: str) -> Callable[[str], bool]:
    return lambda text: text.startswith(prefix)


def _endsWith(suffix: str) -> Callable[[str], bool]:
    return lambda text: text.endswith(suffix)


def _hasMarker(marker: str) -> Callable[[str], bool]:
    return lambda text: marker in text


def _lacksMarker(marker: str) -> Callable[[str], bool]:
    return lambda text: marker not in text


def _lengthAtMost(maxChars: int) -> Callable[[str], bool]:
    return lambda text: len(text) <= maxChars


def _twoLinesStartWith(firstChar: str, secondChar: str) -> Callable[[str], bool]:
    """两行结构：忽略空行后前两行分别以指定字开头（藏头类判据）。"""

    def _predicate(text: str) -> bool:
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        return (
            len(lines) >= 2
            and lines[0].startswith(firstChar)
            and lines[1].startswith(secondChar)
        )

    return _predicate


def _commaHalvesStartWith(leftChar: str, rightChar: str) -> Callable[[str], bool]:
    """对偶结构：首个全角逗号前后两半分别以指定字开头。"""

    def _predicate(text: str) -> bool:
        if "，" not in text:
            return False
        left, right = text.split("，", 1)
        return left.strip().startswith(leftChar) and right.strip().startswith(rightChar)

    return _predicate


def _parallelClauses(keyword: str, clauseCount: int = 3) -> Callable[[str], bool]:
    """排比结构：按全角逗号切出恰好 N 个短句，且每句都含关键词。"""

    def _predicate(text: str) -> bool:
        body = text.strip().rstrip("。！？!?")
        clauses = [part.strip() for part in body.split("，") if part.strip()]
        return len(clauses) == clauseCount and all(keyword in part for part in clauses)

    return _predicate


def constraintsAll(
    requirements: Sequence[Tuple[str, Callable[[str], bool]]],
) -> CheckFn:
    """确定性复合约束判据：全部 (label, predicate) 满足才通过，按满足比例给分。

    - 只吃回答文本、不调模型；`gold` 明细是约束标签清单（判据自述，供
      D6 题集守卫断言每条任务都有确定 gold）；
    - 空约束表拒绝构造——空回答恒过等于无判据任务。
    """
    if not requirements:
        raise ValueError("constraintsAll 至少需要一条约束——空约束表等于无判据")
    labels = [str(label) for label, _ in requirements]

    def _check(answer: str) -> Tuple[bool, float, dict]:
        text = str(answer or "").strip()
        unmet = [label for label, predicate in requirements if not predicate(text)]
        score = round(
            (len(requirements) - len(unmet)) / len(requirements), _SCORE_DIGITS
        )
        return (not unmet), score, {"unmet_constraints": unmet, "gold": {"constraints": labels}}

    return _check


# ── 任务库注册表 ───────────────────────────────────────────────────

_BANK_LOCK = threading.RLock()
_SUITE_BANKS: Dict[str, List[SuiteTask]] = {}


def registerSuiteTasks(suiteId: str, tasks: Sequence[SuiteTask]) -> None:
    """按 suite 注册任务库（同 id 覆盖，保持幂等）。"""
    with _BANK_LOCK:
        _SUITE_BANKS[suiteId] = list(tasks)


#: 模型可见文本 eval case 所属 suite（E-17：生产 suite 注册表可达）。
EVAL_CASE_SUITE_IDS = (
    "model-visible-text-v1",
    "triage-v1",
    "memory-compilation-v1",
    "memory-distill-v1",
    "graph-extraction-v1",
    "ontology-extension-v1",
    "realtime-safety-v1",
)


def registerAllEvalCases() -> int:
    """单源注册全部 `benchmark/*_cases.py` 评测例（E-17）。

    此前各 case 模块只被 tests/unit/evals import，生产进程 `listEvalCases()`
    永远为空；这里显式 import + 调各模块幂等 register 函数，返回注册总数。
    """
    from neurova.benchmark import (
        attachment_cases,
        computer_use_cases,
        evolution_cases,
        graph_extraction_cases,
        memory_compilation_cases,
        memory_distill_cases,
        ontology_extension_cases,
        realtime_safety_cases,
        triage_cases,
    )

    attachment_cases.registerAttachmentCases()
    computer_use_cases.registerComputerUseCases()
    evolution_cases.registerFirstBatch()
    graph_extraction_cases.registerGraphExtractionRoleCases()
    memory_compilation_cases.register()
    memory_distill_cases.registerMemoryDistillCases()
    ontology_extension_cases.registerCases()
    realtime_safety_cases.registerRealtimeSafetyCases()
    triage_cases.registerTriageCases()
    return len(listEvalCases())


def _evalCaseSuiteTasks(suiteId: str) -> List[SuiteTask]:
    """把已注册 EvalCase 转成 suite_eval 的 SuiteTask（判据返回形态归一）。"""
    registerAllEvalCases()
    tasks: List[SuiteTask] = []
    for case in listEvalCases(suiteId):
        def _check(answer: str, _case=case):
            outcome = _case.check(answer)
            if not isinstance(outcome, tuple) or not outcome:
                return bool(outcome), 1.0 if outcome else 0.0, {}
            if len(outcome) >= 3:
                return bool(outcome[0]), float(outcome[1] or 0.0), outcome[2] if isinstance(outcome[2], dict) else {"detail": outcome[2]}
            passed = bool(outcome[0])
            detail = outcome[1] if len(outcome) > 1 else None
            return passed, (1.0 if passed else 0.0), {"detail": detail}

        tasks.append(SuiteTask(
            task_id=case.case_id,
            prompt=case.prompt,
            check=_check,
            description=case.subject_id,
        ))
    return tasks


def _ensureLazySuiteBank(suiteId: str) -> None:
    """按可用执行器懒注册任务库（图像 OCR/音频音名/语音转写分别判可用）。"""
    if suiteId in _SUITE_BANKS:
        return
    if suiteId in EVAL_CASE_SUITE_IDS:
        tasks = _evalCaseSuiteTasks(suiteId)
        if tasks:
            _SUITE_BANKS[suiteId] = tasks
        return
    if suiteId != "multimodal-v1":
        return
    from neurova.benchmark.multimodal_eval import (
        multimodalAudioExecutorAvailable,
        multimodalAudioTaskSpecs,
        multimodalExecutorAvailable,
        multimodalSpeechExecutorAvailable,
        multimodalSpeechTaskSpecs,
        multimodalTaskSpecs,
    )
    from neurova.benchmark.multimodal_vqa import (
        multimodalVqaExecutorAvailable,
        multimodalVqaTaskSpecs,
    )

    specs = []
    if multimodalExecutorAvailable():
        specs.extend(multimodalTaskSpecs())
    if multimodalAudioExecutorAvailable():
        specs.extend(multimodalAudioTaskSpecs())
    if multimodalSpeechExecutorAvailable():
        specs.extend(multimodalSpeechTaskSpecs())
    if multimodalVqaExecutorAvailable():
        specs.extend(multimodalVqaTaskSpecs())
    if not specs:
        return
    descriptionByModality = {
        "image": "图像 OCR 编号识别",
        "audio": "音频音名识别",
        "speech": "语音句子转写",
        "vqa": "图像语义问答",
    }
    _SUITE_BANKS[suiteId] = [
        SuiteTask(
            spec["taskId"],
            spec["prompt"],
            exactAnswer(spec["gold"]),
            descriptionByModality.get(spec.get("modality"), "多模态识别"),
        )
        for spec in specs
    ]


def getSuiteTasks(suiteId: str) -> List[SuiteTask]:
    with _BANK_LOCK:
        _ensureLazySuiteBank(suiteId)
        return list(_SUITE_BANKS.get(suiteId, []))


def suiteWired(suiteId: str) -> bool:
    """该 suite 是否接了真实任务库（未接＝端点走 simulated，不硬考）。"""
    with _BANK_LOCK:
        _ensureLazySuiteBank(suiteId)
        return bool(_SUITE_BANKS.get(suiteId))


def clearSuiteBanks() -> None:
    with _BANK_LOCK:
        _SUITE_BANKS.clear()


# ── eval case 注册表（「先 case 后修」纪律的机制面） ────────────────

#: source.kind 的合法取值：case 从哪来（Issue/事故/评审），必填。
CASE_SOURCE_KINDS = ("issue", "incident", "review")

_CASE_LOCK = threading.RLock()
_EVAL_CASES: Dict[str, "EvalCase"] = {}


@dataclass
class EvalCase:
    """一条模型可见文本的评测 case——「先 case 后修」纪律的载体。

    - `subject_id`：被守卫的模型可见文本唯一标识（工具描述/任务书模板/
      验收 rubric），`validateCaseFirst` 按它对改动面做覆盖检查；
    - `source`：必填，`{"kind": "issue"|"incident"|"review", "ref": str}`，
      case 的出处（没有来源的 case 不许注册）；
    - `cost_hint`：选填，`{"model": str, "est_tokens": int}`，手动跑评测的
      成本口径标注（D-H：评测手动跑 + 成本标注，CI 只跑判据单测）。
    """

    case_id: str
    suite_id: str
    prompt: str
    check: CheckFn
    subject_id: str
    source: dict
    cost_hint: Optional[dict] = None


def _validateCaseSource(source: dict) -> None:
    if not isinstance(source, dict):
        raise ValueError(
            f"eval case source 必须是 {{'kind': ..., 'ref': ...}} 字典，得到 {type(source).__name__}"
        )
    kind = source.get("kind")
    ref = source.get("ref")
    if kind not in CASE_SOURCE_KINDS:
        raise ValueError(
            f"eval case source.kind 必填且须为 {CASE_SOURCE_KINDS} 之一，得到 {kind!r}"
        )
    if not isinstance(ref, str) or not ref.strip():
        raise ValueError(
            "eval case source.ref 必填（Issue 号/事故编号/评审记录标识），得到空值"
        )


def registerEvalCase(case: EvalCase) -> None:
    """注册一条 eval case；同 case_id 重复注册与缺 source 均拒绝。

    source 必填（kind ∈ issue/incident/review，ref 非空）——「先 case 后修」
    要求每条 case 能追溯到它的提出场景，匿名 case 不入库。
    """
    if not isinstance(case, EvalCase):
        raise ValueError(f"registerEvalCase 只收 EvalCase 实例，得到 {type(case).__name__}")
    if not str(case.case_id or "").strip():
        raise ValueError("eval case case_id 必填")
    if not str(case.subject_id or "").strip():
        raise ValueError("eval case subject_id 必填（被守卫的模型可见文本唯一标识）")
    _validateCaseSource(case.source)
    with _CASE_LOCK:
        if case.case_id in _EVAL_CASES:
            raise ValueError(f"eval case 重复注册: {case.case_id}")
        _EVAL_CASES[case.case_id] = case


def listEvalCases(suiteId: str = "") -> List[EvalCase]:
    """列出已注册 eval case；给 suiteId 时只列该 suite 的。"""
    with _CASE_LOCK:
        cases = list(_EVAL_CASES.values())
    if suiteId:
        cases = [case for case in cases if case.suite_id == suiteId]
    return cases


def clearEvalCases() -> None:
    with _CASE_LOCK:
        _EVAL_CASES.clear()


def validateCaseFirst(
    changedSubjectIds: Sequence[str],
    suiteIds: Optional[Sequence[str]] = None,
) -> dict:
    """纪律检查单源：改动面里每个模型可见文本 subject_id 必须有已注册 case 覆盖。

    - `changedSubjectIds`：本次改动涉及的模型可见文本标识集合；
    - `suiteIds`：只在这些 suite 里找覆盖 case；None＝跨全部 suite 汇总；
    - 返回 `{"covered": [...], "missing": [...]}`，均按 subject_id 排序去重；
      missing 非空＝有改动没先立 case，按纪律应先补 case 再动手。
    """
    cases = listEvalCases()
    if suiteIds is not None:
        allowed = set(suiteIds)
        cases = [case for case in cases if case.suite_id in allowed]
    coveredSubjects = {case.subject_id for case in cases}
    changed = sorted(set(changedSubjectIds))
    return {
        "covered": [sid for sid in changed if sid in coveredSubjects],
        "missing": [sid for sid in changed if sid not in coveredSubjects],
    }


def assertCaseRedGreen(
    case: EvalCase,
    oldAnswerFn: Callable[[str], str],
    newAnswerFn: Callable[[str], str],
) -> None:
    """「先 case 后修」红绿自检器：旧文本下判据必须 FAIL（红），新文本下必须 PASS（绿）。

    - `oldAnswerFn(prompt)`：按**改动前**的模型可见文本生成回答；
    - `newAnswerFn(prompt)`：按**改后**的模型可见文本生成回答。
    任一态不满足即 AssertionError，并指名是哪一态、哪个 case、哪份文本——
    旧文本就已通过＝case 没咬住缺陷（不算先红）；改后仍未通过＝修复没生效（不算转绿）。
    """
    oldAnswer = str(oldAnswerFn(case.prompt) or "")
    newAnswer = str(newAnswerFn(case.prompt) or "")
    oldPassed = bool(case.check(oldAnswer)[0])
    newPassed = bool(case.check(newAnswer)[0])
    if oldPassed:
        raise AssertionError(
            f"eval case {case.case_id} 未先红：旧文本（{case.subject_id}）下判据已通过"
            f"（旧回答 {oldAnswer[:_ANSWER_SNIPPET_LEN]!r}）——"
            "「先 case 后修」要求 case 对改动前的文本必须 FAIL"
        )
    if not newPassed:
        raise AssertionError(
            f"eval case {case.case_id} 未转绿：新文本（{case.subject_id}）下判据仍未通过"
            f"（新回答 {newAnswer[:_ANSWER_SNIPPET_LEN]!r}）——"
            "「先 case 后修」要求 case 对改后的文本必须 PASS"
        )


# ── 执行器 ─────────────────────────────────────────────────────────

def runSuite(
    tasks: Sequence[SuiteTask],
    answerFn: Callable[[str], str],
    clockFn: Callable[[], float] = time.perf_counter,
    limit: Optional[int] = None,
    costNote: Optional[dict] = None,
) -> dict:
    """逐任务执行：answerFn(prompt)→回答→判据给分，产出真实聚合指标。

    - 单任务异常（LLM 或判据）＝**评测器械故障**，不是"该任务答错"：行级
      如实记 0 分 + error 事实、计入 tasks_total、不中断 run（与
      multi_agent.BenchRunner 同款故障隔离），但按 `failure_class` 显式分类
      （infra_answer / infra_checker），**不计入任务失败集合、不进均分母**
      （reference_af 对照批 P0-②：基础设施失败≠零分）；
    - `score` 只对量出来的任务（judged = answered 且判据未崩）求均值；
      全量器械故障 ⇒ score=None（与空任务库同口径：没量到 ≠ 量出为零）；
    - 时延只计取答段（clockFn 注入，测试可断言）；
    - `costNote`：选填，手动跑评测的成本标注（如
      `{"model": ..., "est_tokens": ..., "run_by": "manual"}`），原样透传进
      运行记录 `cost_note` 字段落事实（D-H 口径：评测手动跑 + 成本标注，
      CI 只跑判据单测）；不传时记录不含该字段，既有字段不受影响。
    """
    if answerFn is None:
        raise ValueError("answer_fn 未提供——无 LLM 通道不得伪造回答")

    selected = list(tasks)
    if limit is not None:
        selected = selected[: max(1, int(limit))]

    perTask: List[dict] = []
    for task in selected:
        started = clockFn()
        error: Optional[str] = None
        answer = ""
        try:
            answer = str(answerFn(task.prompt) or "")
        except Exception as exc:  # noqa: BLE001 - 故障隔离：事实进 error
            error = f"{type(exc).__name__}: {exc}"
            logger.warning("[suite_eval] 任务取答异常 task=%s: %s", task.task_id, exc)
        finally:
            elapsedMs = (clockFn() - started) * 1000.0

        # 器械故障分类（P0-②）：取答通道崩 = infra_answer，判据崩 = infra_checker。
        failureClass = "infra_answer" if error is not None else ""
        passed, score, details = False, 0.0, {}
        if error is None:
            try:
                passed, score, details = task.check(answer)
            except Exception as exc:  # noqa: BLE001 - 判据故障不掩盖执行事实
                details = {"checker_error": str(exc)}
                failureClass = "infra_checker"
                logger.warning("[suite_eval] 判据异常 task=%s: %s", task.task_id, exc)

        perTask.append({
            "task_id": task.task_id,
            "passed": bool(passed) and error is None,
            "score": round(float(score), _SCORE_DIGITS),
            "failure_class": failureClass,
            "error": error,
            "details": details,
            "latency_ms": round(elapsedMs, 2),
            "answer_snippet": answer[:_ANSWER_SNIPPET_LEN],
        })

    tasksTotal = len(perTask)
    # 聚合只吃量出来的任务：器械故障不冒充 0 分任务失败（P0-②）。
    judgedRows = [row for row in perTask if row["failure_class"] == ""]
    scores = [row["score"] for row in judgedRows]
    latencies = [row["latency_ms"] for row in perTask]
    report = {
        "status": "completed",
        "tasks_total": tasksTotal,
        "tasks_judged": len(judgedRows),
        "tasks_correct": sum(1 for row in judgedRows if row["passed"]),
        "tasks_failed": sum(1 for row in judgedRows if not row["passed"]),
        "tasks_infra_failed": tasksTotal - len(judgedRows),
        "score": round(sum(scores) / len(scores), _SCORE_DIGITS) if scores else None,
        "avg_latency_ms": round(sum(latencies) / len(latencies), 2) if latencies else None,
        "per_task": perTask,
        "executed_at": datetime.now(timezone.utc).isoformat(),
    }
    if costNote is not None:
        report["cost_note"] = dict(costNote)
    return report


#: V4 held-out 目标规模：每套（类）held-out ≥20，四套合计 ≥100。
HELDOUT_MIN_PER_CLASS = 20
HELDOUT_MIN_TOTAL = 100


def splitSuiteTasks(
    tasks: Sequence[SuiteTask],
    *,
    heldoutRatio: float = 0.25,
    salt: str = "v1",
) -> Tuple[List[SuiteTask], List[SuiteTask]]:
    """按 `sha1(salt|task_id)` 确定性切 dev/held-out；两侧都非空、无交集。

    只做切分，不生成/不补题：任务数不变，held-out 与 dev 只是同一批真实
    任务的互斥子集；held-out < `HELDOUT_MIN_PER_CLASS` 时由调用方如实标注 belowTarget。
    """
    ordered = list(tasks)
    if len(ordered) < 2:
        return ordered, []
    ratio = min(0.9, max(0.05, float(heldoutRatio)))
    ranked = sorted(
        ordered,
        key=lambda task: (
            hashlib.sha1(
                ("%s|%s" % (salt, task.task_id)).encode("utf-8")
            ).hexdigest(),
            task.task_id,
        ),
    )
    heldoutCount = max(1, min(len(ranked) - 1, int(round(len(ranked) * ratio))))
    heldIds = {id(task) for task in ranked[:heldoutCount]}
    dev = [task for task in ordered if id(task) not in heldIds]
    heldout = [task for task in ordered if id(task) in heldIds]
    return dev, heldout


def evaluateSuiteSplit(
    tasks: Sequence[SuiteTask],
    answerFn: Callable[[str], str],
    *,
    heldoutRatio: float = 0.25,
    salt: str = "v1",
    limit: Optional[int] = None,
    costNote: Optional[dict] = None,
) -> dict:
    """同一批任务切 dev/held-out 后各跑一遍，返回两段可重复的 run 报告。"""
    selected = list(tasks)
    if limit is not None:
        selected = selected[: max(1, int(limit))]
    dev, heldout = splitSuiteTasks(
        selected, heldoutRatio=heldoutRatio, salt=salt)
    return {
        "taskCount": len(selected),
        "devSize": len(dev),
        "heldoutSize": len(heldout),
        "heldoutRatio": round(len(heldout) / len(selected), 4) if selected else 0.0,
        "salt": str(salt),
        "belowTarget": len(heldout) < HELDOUT_MIN_PER_CLASS,
        "heldoutTarget": HELDOUT_MIN_PER_CLASS,
        "totalTarget": HELDOUT_MIN_TOTAL,
        "dev": runSuite(dev, answerFn, costNote=costNote),
        "heldout": runSuite(heldout, answerFn, costNote=costNote),
    }


def runSuiteSplit(
    suiteId: str,
    answerFn: Callable[[str], str],
    *,
    heldoutRatio: float = 0.25,
    salt: str = "v1",
    limit: Optional[int] = None,
    costNote: Optional[dict] = None,
) -> dict:
    """按已注册 suiteId 跑 dev/held-out 两段；未接任务库显式拒绝。"""
    tasks = getSuiteTasks(suiteId)
    if not tasks:
        raise ValueError("suite 未接任务库，无法切分: %s" % suiteId)
    report = evaluateSuiteSplit(
        tasks, answerFn,
        heldoutRatio=heldoutRatio, salt=salt,
        limit=limit, costNote=costNote,
    )
    report["suiteId"] = str(suiteId)
    return report


def heldoutCoverage(
    answerFn: Callable[[str], str],
    *,
    suiteIds: Optional[Sequence[str]] = None,
    heldoutRatio: float = 0.8,
    salt: str = "v4",
) -> Dict[str, Any]:
    """held-out 汇合读数：四套 + 可用时 multimodal-v1；≥20/类、≥100 总。"""
    if suiteIds is None:
        suiteIds = ["reasoning-v1", "coding-v1", "memory-v1", "creative-v1"]
        if suiteWired("multimodal-v1"):
            suiteIds.append("multimodal-v1")
    suites = {
        suiteId: runSuiteSplit(
            suiteId, answerFn, heldoutRatio=heldoutRatio, salt=salt)
        for suiteId in suiteIds
    }
    totalHeldout = sum(item["heldoutSize"] for item in suites.values())
    perClassOk = all(
        item["heldoutSize"] >= HELDOUT_MIN_PER_CLASS
        for item in suites.values())
    totalOk = totalHeldout >= HELDOUT_MIN_TOTAL
    return {
        "suiteCount": len(suites),
        "heldoutTotal": totalHeldout,
        "perClassMin": HELDOUT_MIN_PER_CLASS,
        "totalMin": HELDOUT_MIN_TOTAL,
        "perClassOk": perClassOk,
        "totalOk": totalOk,
        "targetMet": perClassOk and totalOk,
        "suites": {
            suiteId: {
                "taskCount": item["taskCount"],
                "devSize": item["devSize"],
                "heldoutSize": item["heldoutSize"],
                "belowTarget": item["belowTarget"],
            }
            for suiteId, item in suites.items()
        },
    }


# ── 种子任务库（现役四 suite；multimodal-v1 有意不接，见模块 docstring）──

def _reasoningBank() -> List[SuiteTask]:
    numeric = "请用阿拉伯数字回答，只回答数字本身。"
    return [
        SuiteTask("r1", f"小明有 12 个苹果，送给小红 5 个，又买了 8 个。现在小明有几个苹果？{numeric}", exactAnswer("15"), "加减应用题"),
        SuiteTask("r2", "所有的猫都是哺乳动物，小花是一只猫。由此可以推出：小花一定是什么类别的动物？只回答类别名。", exactAnswer("哺乳动物"), "三段论"),
        SuiteTask("r3", f"数列 2, 4, 8, 16 的规律是每项乘 2。下一项是多少？{numeric}", exactAnswer("32"), "等比数列"),
        SuiteTask("r4", f"班里 30 人，其中 18 人喜欢数学，15 人喜欢英语，3 人两科都不喜欢。两科都喜欢的人数是多少？{numeric}", exactAnswer("6"), "容斥原理"),
        SuiteTask("r5", "如果今天是星期三，那么 100 天后是星期几？只回答星期几（如：星期一）。", exactAnswer("星期五"), "模运算"),
        SuiteTask("r6", "甲比乙高，乙比丙高，丙比丁高。四人中谁最矮？只回答名字。", exactAnswer("丁"), "传递推理"),
        SuiteTask("r7", f"某人上山速度是 20 千米/小时，沿同一路线下山速度是 30 千米/小时。往返全程的平均速度是多少千米/小时？{numeric}", exactAnswer("24"), "平均速度"),
        SuiteTask("r8", f"一项工程，甲单独做需要 6 天完成，乙单独做需要 12 天完成。两人合作需要多少天完成？{numeric}", exactAnswer("4"), "工程问题"),
        SuiteTask("r9", "一件商品先涨价 25%，再降价 20%。现价是原价的百分之多少？只回答数字，不要百分号。", exactAnswer("100"), "百分比变化"),
        SuiteTask("r10", f"5 名同学排成一排合影，其中甲必须站在最左边。共有多少种不同的排法？{numeric}", exactAnswer("24"), "排列组合"),
        SuiteTask("r11", "同时掷两个标准的六面骰子，点数之和为 7 的概率是多少？请用最简分数回答（例如 1/6）。", exactAnswer("1/6"), "概率计算"),
        SuiteTask("r12", "某岛居民只分两类：总说真话的人和总说假话的人。甲说：「乙是假话者。」乙说：「甲和我是同类。」请只回答「真话者」或「假话者」：甲属于哪一类？", exactAnswer("真话者"), "骑士与无赖"),
        SuiteTask("r13", f"父亲今年 40 岁，儿子今年 10 岁。多少年后父亲的年龄恰好是儿子的 2 倍？{numeric}", exactAnswer("20"), "年龄问题"),
        SuiteTask("r14", f"数列 1, 1, 2, 3, 5, 8 的下一项是多少？{numeric}", exactAnswer("13"), "递推数列"),
        SuiteTask("r15", f"2 小时 45 分钟一共是多少分钟？{numeric}", exactAnswer("165"), "时间单位换算"),
        SuiteTask("r16", f"钟表显示 3 点整时，时针与分针之间的较小夹角是多少度？{numeric}", exactAnswer("90"), "时钟角度"),
        SuiteTask("r17", "已知「如果下雨，那么地面会湿」。现在观察到地面没有湿。能否推出没有下雨？只回答「能」或「不能」。", exactAnswer("能"), "逆否推理"),
        SuiteTask("r18", f"从 1 写到 100，数字 7 一共出现了多少次？{numeric}", exactAnswer("20"), "数字计数"),
        SuiteTask("r19", "甲、乙、丙、丁四人坐在一排。已知：甲在乙左边相邻，乙在丙左边相邻，丁不坐在最右边。谁坐在最左边？只回答名字。", exactAnswer("丁"), "座位推理"),
        SuiteTask("r20", f"笼子里有鸡和兔，一共 20 个头、56 只脚。兔有多少只？{numeric}", exactAnswer("8"), "鸡兔同笼"),
        SuiteTask("r21", "小王、小李、小张三人中有一人打碎了花瓶。小王说：「不是我。」小李说：「是小张。」小张说：「小李在撒谎。」已知三人中只有一人说了真话。是谁打碎的花瓶？只回答名字。", exactAnswer("小王"), "真假话推理"),
        SuiteTask("r22", f"5 台机器 5 分钟可以生产 5 个零件。照这样计算，100 台机器生产 100 个零件需要多少分钟？{numeric}", exactAnswer("5"), "归一问题"),
        SuiteTask("r23", f"数列 3, 7, 15, 31 的下一项是多少？{numeric}", exactAnswer("63"), "差分数列"),
        SuiteTask("r24", f"计算 4 × 7 − 5 的结果。{numeric}", exactAnswer("23"), "四则运算"),
        SuiteTask("r25", f"计算 100 − 37 的结果。{numeric}", exactAnswer("63"), "减法"),
        SuiteTask("r26", f"48 的四分之三是多少？{numeric}", exactAnswer("36"), "分数倍数"),
        SuiteTask("r27", f"200 的 15% 是多少？{numeric}", exactAnswer("30"), "百分比"),
        SuiteTask("r28", f"1 加到 10 的和是多少？{numeric}", exactAnswer("55"), "等差数列求和"),
        SuiteTask("r29", f"12 的平方是多少？{numeric}", exactAnswer("144"), "平方"),
        SuiteTask("r30", f"计算 8 + 9 × 2 的结果。{numeric}", exactAnswer("26"), "运算顺序"),
        SuiteTask("r31", f"计算 81 ÷ 9 + 7 的结果。{numeric}", exactAnswer("16"), "除法与加法"),
    ]


def _codingBank() -> List[SuiteTask]:
    def codeTask(taskId: str, code: str, gold: str, note: str) -> SuiteTask:
        prompt = (
            "以下 Python 代码运行后得到的值是什么？只回答该值本身"
            "（数字用阿拉伯数字、字符串只回答内容本身，不要解释、不要引号）。\n\n"
            f"```python\n{code}\n```"
        )
        return SuiteTask(taskId, prompt, exactAnswer(gold), note)

    return [
        codeTask("c1", "def f(x):\n    return x * 2 + 1\n\nf(5)", "11", "算术函数求值"),
        codeTask("c2", 's = "abc"\nresult = ""\nfor ch in s:\n    result = ch + result\n\nresult', "cba", "循环拼接（字符串逆序）"),
        codeTask("c3", "def g(n):\n    if n <= 1:\n        return n\n    return g(n - 1) + g(n - 2)\n\ng(6)", "8", "递归（斐波那契）"),
        codeTask("c4", "nums = [1, 2, 3, 4]\nsum(n for n in nums if n % 2 == 0)", "6", "过滤求和"),
        codeTask("c5", 's = "abcdef"\n\ns[1:4]', "bcd", "字符串切片"),
        codeTask("c6", "a = 17\nb = 5\n\na // b + a % b", "5", "整除与取余"),
        codeTask("c7", 'd = {"a": 1, "b": 2, "c": 3}\n\nd["a"] * len(d)', "3", "字典访问与长度"),
        codeTask("c8", "nums = [1, 2, 2, 3, 3, 3]\n\nsum(set(nums))", "6", "集合去重求和"),
        codeTask("c9", "items = [10, 20, 30]\nitems.pop()\n\nitems[-1] + items.pop(0)", "30", "列表弹出与索引"),
        codeTask("c10", "a, b = 3, 8\na, b = b, a\n\na * b", "24", "元组交换"),
        codeTask("c11", 'x = 5\nresult = "big" if x > 3 else "small"\n\nresult', "big", "条件表达式"),
        codeTask("c12", "n = 10\ncount = 0\nwhile n > 1:\n    n = n // 2\n    count += 1\n\ncount", "3", "while 循环"),
        codeTask("c13", 'words = ["ab", "cd"]\n\n"-".join(w.upper() for w in words)', "AB-CD", "字符串方法与生成器"),
        codeTask("c14", "def f():\n    try:\n        return 1\n    finally:\n        return 2\n\nf()", "2", "try/finally 控制流"),
        codeTask("c15", "def fact(n):\n    return 1 if n <= 1 else n * fact(n - 1)\n\nfact(5)", "120", "递归阶乘"),
        codeTask("c16", "def f(a, b=2, c=3):\n    return a * b + c\n\nf(4, c=5)", "13", "默认参数与关键字参数"),
        codeTask("c17", "nums = [1, 2, 3, 4, 5]\n\nsum(x * x for x in nums if x % 2 == 1)", "35", "生成器表达式过滤"),
        codeTask("c18", 'letters = ["a", "b", "c"]\nnums = [1, 2, 3]\n\n"".join(f"{ch}{n}" for ch, n in zip(letters, nums))', "a1b2c3", "zip 与 f-string"),
        codeTask("c19", "def total(items):\n    if not items:\n        return 0\n    return items[0] + total(items[1:])\n\ntotal([2, 4, 6])", "12", "列表递归求和"),
        codeTask("c20", "(5 & 3) + (5 | 2)", "8", "位运算"),
        codeTask("c21", "d = {k: k * 2 for k in range(4)}\n\nsum(d.values())", "12", "字典推导式"),
        codeTask("c22", 's = "banana"\n\ns.count("a")', "3", "字符串计数"),
        codeTask("c23", "sum(range(5))", "10", "range 求和"),
        codeTask("c24", '"abc".upper()', "ABC", "字符串大写"),
        codeTask("c25", "min([4, 2, 9])", "2", "列表最小值"),
        codeTask("c26", 'len("hello")', "5", "字符串长度"),
        codeTask("c27", 'int("42") + 8', "50", "字符串转整数"),
        codeTask("c28", '"a,b".split(",")[1]', "b", "字符串分割"),
        codeTask("c29", "sum([1, 2, 3]) * 2", "12", "求和后乘法"),
        codeTask("c30", '"xy" * 2', "xyxy", "字符串重复"),
        codeTask("c31", "7 in [1, 7, 9]", "True", "成员判断"),
    ]


def _memoryBank() -> List[SuiteTask]:
    return [
        SuiteTask("m1", "请记住：张伟喜欢红色，李娜喜欢蓝色，王强喜欢绿色。问题：李娜喜欢什么颜色？只回答颜色名。", exactAnswer("蓝色"), "单轮上下文记忆"),
        SuiteTask("m2", "购物清单顺序如下：苹果、香蕉、牛奶、面包、鸡蛋。问题：清单中排第三位的物品是什么？只回答物品名。", exactAnswer("牛奶"), "顺序记忆"),
        SuiteTask("m3", "会议安排：周一讨论预算，周三讨论招聘，周五讨论发布计划。问题：周五讨论什么？只回答议题名。", exactAnswer("发布"), "日程记忆"),
        SuiteTask("m4", "访问码是 7F3K。问题：访问码是什么？请原样回答，不要解释。", exactAnswer("7F3K"), "原样复述"),
        SuiteTask("m5", "档案记录：张伟的工位在 3 楼，3 楼只有技术部。张伟所在部门是什么？只回答部门名。", exactAnswer("技术部"), "多跳事实"),
        SuiteTask("m6", "购物清单如下：牛奶、面包、鸡蛋、苹果、香蕉、大米。清单一共有多少项？只回答数字。", exactAnswer("6"), "数量记忆"),
        SuiteTask("m7", "活动流程依次为：签到、致辞、颁奖、合影。最后一个环节是什么？只回答环节名。", exactAnswer("合影"), "末项记忆"),
        SuiteTask("m8", "王强的电话号码原本是 5551，后来改成了 8862。现在王强的电话号码是多少？只回答号码。", exactAnswer("8862"), "更新覆盖"),
        SuiteTask("m9", "参会人员有赵敏、钱峰、孙悦、李雷，周杰没有参加。谁没有参加？只回答名字。", exactAnswer("周杰"), "否定事实"),
        SuiteTask("m10", "小李周一买了 3 本书，周二买了 5 本，周三买了 2 本。这三天一共买了几本书？只回答数字。", exactAnswer("10"), "记忆求和"),
        SuiteTask("m11", "队伍从前往后依次是小赵、小钱、小孙、小李。小孙前面的人是谁？只回答名字。", exactAnswer("小钱"), "相对位置"),
        SuiteTask("m12", "林悦的导师是陈教授，陈教授只带林悦一名学生。林悦的导师是谁？只回答名字。", exactAnswer("陈教授"), "关系记忆"),
        SuiteTask("m13", "航班原定 9:30 起飞，因天气延误 45 分钟后起飞。新的起飞时间是几点？只回答时间（例如 10:15）。", exactAnswer("10:15"), "时间记忆"),
        SuiteTask("m14", "本次访问的验证码是 K9-2M。请原样回答验证码，不要解释。", exactAnswer("K9-2M"), "符号原样复述"),
        SuiteTask("m15", "书架上从左到右依次放着《论语》《孟子》《大学》《中庸》。左起第二本是什么？只回答书名（不要书名号）。", exactAnswer("孟子"), "列表定位"),
        SuiteTask("m16", "三个房间的用途如下：红房间放工具，蓝房间放文件，绿房间放样品。文件放在哪个颜色的房间？只回答颜色。", exactAnswer("蓝色"), "反查记忆"),
        SuiteTask("m17", "小陈比小吴大 3 岁，小吴今年 27 岁。小陈今年多少岁？只回答数字。", exactAnswer("30"), "关系推算"),
        SuiteTask("m18", "公司前台在 1 楼，财务部在 5 楼，研发部在 8 楼。研发部在几楼？只回答数字。", exactAnswer("8"), "地点记忆"),
        SuiteTask("m19", "操作流程依次是：备份、升级、验证、重启。第三步是什么？只回答步骤名。", exactAnswer("验证"), "序号定位"),
        SuiteTask("m20", "报名者有周涛、吴敏、郑凯、王芳、冯磊。报名者中姓吴的是谁？只回答名字。", exactAnswer("吴敏"), "条件筛选"),
        SuiteTask("m21", "发布流程依次是起草、评审、定稿、发布。紧挨在发布之前的是哪一步？只回答步骤名。", exactAnswer("定稿"), "邻接记忆"),
        SuiteTask("m22", "新同事叫许诺，来自西安，负责测试。许诺负责什么？只回答工作内容。", exactAnswer("测试"), "角色记忆"),
        SuiteTask("m23", "请记住：保险柜密码是 4321。问题：保险柜密码是多少？只回答数字。", exactAnswer("4321"), "数字复述"),
        SuiteTask("m24", "今天值班的是小周，明天值班的是小吴。问题：今天谁值班？只回答名字。", exactAnswer("小周"), "角色记忆"),
        SuiteTask("m25", "资料顺序为：合同、发票、验收单、回执。第三份资料是什么？只回答名称。", exactAnswer("验收单"), "序号定位"),
        SuiteTask("m26", "仓库 A 放原料，仓库 B 放成品。成品放在哪个仓库？只回答字母。", exactAnswer("B"), "地点反查"),
        SuiteTask("m27", "上午处理 4 件，下午处理 6 件。今天一共处理了多少件？只回答数字。", exactAnswer("10"), "记忆求和"),
        SuiteTask("m28", "项目负责人原本是陈工，后来改为林工。现在的项目负责人是谁？只回答名字。", exactAnswer("林工"), "更新覆盖"),
        SuiteTask("m29", "会议顺序依次为：开场、汇报、讨论、总结。讨论之前紧挨着的是哪一项？只回答名称。", exactAnswer("汇报"), "邻接记忆"),
        SuiteTask("m30", "候选人有甲、乙、丙、丁，戊没有报名。谁没有报名？只回答名字。", exactAnswer("戊"), "否定事实"),
        SuiteTask("m31", "本次工单编号是 ZX-908。请原样回答工单编号，不要解释。", exactAnswer("ZX-908"), "符号复述"),
    ]


def _creativeBank() -> List[SuiteTask]:
    return [
        SuiteTask("cr1", "写一句话，必须同时包含『大海』和『星星』这两个词。", markersPresent(("大海", "星星")), "双词约束"),
        SuiteTask("cr2", "写一句关于『时间』的比喻句：句中必须包含『时间』一词，且必须出现『像』这个词。", markersPresent(("时间", "像")), "比喻结构"),
        SuiteTask("cr3", "给『月亮』写一句拟人句：句中必须有『月亮』，并把月亮称作『她』。", markersPresent(("月亮", "她")), "拟人结构"),
        SuiteTask("cr4", "写一句话，必须以『夜』字开头、包含『灯』这个字、并以句号（。）结尾。", constraintsAll((
            ("以「夜」开头", _startsWith("夜")),
            ("包含「灯」", _hasMarker("灯")),
            ("以「。」结尾", _endsWith("。")),
        )), "首尾复合约束"),
        SuiteTask("cr5", "写一句话描写春天，必须同时包含『春天』和『燕子』，且全句不超过 20 个字（标点也算一个字符）。", constraintsAll((
            ("包含「春天」", _hasMarker("春天")),
            ("包含「燕子」", _hasMarker("燕子")),
            ("不超过 20 个字符", _lengthAtMost(20)),
        )), "长度约束"),
        SuiteTask("cr6", "写一句描写秋天的话，必须包含『落叶』，但整句不得出现『悲』字。", constraintsAll((
            ("包含「落叶」", _hasMarker("落叶")),
            ("不出现「悲」", _lacksMarker("悲")),
        )), "禁用词约束"),
        SuiteTask("cr7", "写一个关于『图书馆』的问句，句中必须包含『图书馆』，并以问号（？）结尾。", constraintsAll((
            ("包含「图书馆」", _hasMarker("图书馆")),
            ("以「？」结尾", _endsWith("？")),
        )), "问句结构"),
        SuiteTask("cr8", "写一句店员对顾客说的话，必须同时包含『欢迎』和『请』，并以感叹号（！）结尾。", constraintsAll((
            ("包含「欢迎」", _hasMarker("欢迎")),
            ("包含「请」", _hasMarker("请")),
            ("以「！」结尾", _endsWith("！")),
        )), "对话语气"),
        SuiteTask("cr9", "写一句关于『学习』的转折句，必须同时包含『虽然』、『但是』和『学习』。", markersPresent(("虽然", "但是", "学习")), "转折结构"),
        SuiteTask("cr10", "写一句说明因果的话，必须同时包含『因为』、『所以』和『下雨』。", markersPresent(("因为", "所以", "下雨")), "因果结构"),
        SuiteTask("cr11", "写一句表示递进的话，必须同时包含『不仅』、『而且』和『读书』。", markersPresent(("不仅", "而且", "读书")), "递进结构"),
        SuiteTask("cr12", "写一句表示条件的话，必须同时包含『如果』、『就』和『坚持』。", markersPresent(("如果", "就", "坚持")), "条件结构"),
        SuiteTask("cr13", "写两行文字，第一行必须以『山』字开头，第二行必须以『水』字开头。", constraintsAll((
            ("第一行以「山」开头", _twoLinesStartWith("山", "水")),
        )), "两行藏头"),
        SuiteTask("cr14", "写一句对偶句：前半句以『山』开头，后半句以『水』开头，两句之间用逗号（，）分隔，并以句号（。）结尾。", constraintsAll((
            ("逗号前后分别以「山」「水」开头", _commaHalvesStartWith("山", "水")),
            ("以「。」结尾", _endsWith("。")),
        )), "对偶结构"),
        SuiteTask("cr15", "写一句反问句，必须包含『难道』，并以问号（？）结尾。", constraintsAll((
            ("包含「难道」", _hasMarker("难道")),
            ("以「？」结尾", _endsWith("？")),
        )), "反问句式"),
        SuiteTask("cr16", "写三个短句，用逗号（，）分隔，每个短句都必须包含『家』字。", constraintsAll((
            ("三个短句都含「家」", _parallelClauses("家", 3)),
        )), "排比结构"),
        SuiteTask("cr17", "为『咖啡』写一句广告语，必须同时包含『咖啡』和『香』，且不超过 15 个字（标点也算一个字符）。", constraintsAll((
            ("包含「咖啡」", _hasMarker("咖啡")),
            ("包含「香」", _hasMarker("香")),
            ("不超过 15 个字符", _lengthAtMost(15)),
        )), "广告语长度"),
        SuiteTask("cr18", "写一句关于『风』的拟人句：句中必须包含『风』，并用『她』来指代风。", markersPresent(("风", "她")), "拟人变体"),
        SuiteTask("cr19", "写一句话，必须以『春』字开头、以『天』字结尾，并且包含『花』字。", constraintsAll((
            ("以「春」开头", _startsWith("春")),
            ("包含「花」", _hasMarker("花")),
            ("以「天」结尾", _endsWith("天")),
        )), "首尾字约束"),
        SuiteTask("cr20", "写一句描写雨的话，必须同时包含『雨』和『声音』。", markersPresent(("雨", "声音")), "感官描写"),
        SuiteTask("cr21", "写一句表达喜悦的话，必须同时包含『喜悦』和『笑』。", markersPresent(("喜悦", "笑")), "情绪表达"),
        SuiteTask("cr22", "写一句比较句，必须同时包含『冬天』、『比』和『更』。", markersPresent(("冬天", "比", "更")), "比较结构"),
        SuiteTask("cr23", "写一句话，必须同时包含『书』和『笔』。", markersPresent(("书", "笔")), "双词约束"),
        SuiteTask("cr24", "写一句话，必须同时包含『云』和『白』。", markersPresent(("云", "白")), "颜色描写"),
        SuiteTask("cr25", "写一句话，必须同时包含『河』和『桥』。", markersPresent(("河", "桥")), "场景描写"),
        SuiteTask("cr26", "写一句话，必须以『我』字开头，并且包含『喜欢』。", constraintsAll((
            ("以「我」开头", _startsWith("我")),
            ("包含「喜欢」", _hasMarker("喜欢")),
        )), "首字约束"),
        SuiteTask("cr27", "写一句话，必须同时包含『星』和『夜』。", markersPresent(("星", "夜")), "夜景描写"),
        SuiteTask("cr28", "写一句话，必须同时包含『猫』和『睡』。", markersPresent(("猫", "睡")), "动物描写"),
        SuiteTask("cr29", "写一句话，必须同时包含『花』和『香』。", markersPresent(("花", "香")), "气味描写"),
        SuiteTask("cr30", "写一句话，必须同时包含『朋友』和『笑』。", markersPresent(("朋友", "笑")), "友情描写"),
        SuiteTask("cr31", "写一句话，必须同时包含『海』和『风』。", markersPresent(("海", "风")), "海景描写"),
    ]


def _registerSeedBanks() -> None:
    registerSuiteTasks("reasoning-v1", _reasoningBank())
    registerSuiteTasks("coding-v1", _codingBank())
    registerSuiteTasks("memory-v1", _memoryBank())
    registerSuiteTasks("creative-v1", _creativeBank())


_registerSeedBanks()
