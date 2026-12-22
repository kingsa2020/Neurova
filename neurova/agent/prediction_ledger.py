# -*- coding: utf-8 -*-
"""PHL-P0 确定性预测账：工具执行前落预测，执行后落结果，离线算信号。

零额外 LLM token。预测头：
- ``toolOutcome``：工具成功概率，Beta(1,1) 后验，历史取工具调用账本；
- ``selfPerf``：回合成功概率，Beta(1,1) 后验，历史取运行台账；
- ``missingInfo``：工具必填项缺口，确定性计数（不猜）；
- ``sideEffect``：工具副作用分类，只读工具自身 capability；
- ``failure``：失败类型众数，历史取同工具失败记录；
- ``intent``：当前轮用户输入的确定性动作意图分类；无输入时如实 ``unevidenced``；
- ``cost``：同工具历史耗时的慢调用概率（≥10s 记慢）；样本不足如实 ``unevidenced``。

样本不足一律 ``unevidenced`` + 概率 None，不拿 0.5 冒充中间值。
预测账只读写 JSONL，不改决策/门控/上下文；默认关（``NEUROVA_PHL_PREDICTIONS=1``
才落账），打开后也不影响工具执行结果。
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from neurova.core.logger import get_logger

logger = get_logger(__name__)

ENV_PREDICTIONS = "NEUROVA_PHL_PREDICTIONS"
SUCCESS_STATUSES = frozenset({"succeeded", "success", "completed"})
FAILURE_STATUSES = frozenset({"failed", "error", "unknown"})
SELF_FAILURE_STATUSES = frozenset({"failed", "error"})
MIN_SAMPLES = 3
_LEDGER_LOCK = threading.RLock()
COST_SLOW_THRESHOLD_SECONDS = 10.0
_INTENT_KEYWORDS = {
    "write": ("写", "创建", "新建", "保存", "修改", "删除", "发送", "邮件", "通知",
              "写入", "生成文件", "write", "create", "save", "delete", "send", "edit"),
    "execute": ("执行", "运行", "跑", "测试", "构建", "安装", "启动", "命令",
                "终端", "run", "execute", "test", "build", "install", "shell"),
    "read": ("查看", "读取", "读", "搜索", "查找", "列出", "打开", "显示",
             "read", "view", "search", "find", "list", "open", "show"),
    "communicate": ("回复", "告诉", "回答", "解释", "总结", "翻译",
                    "reply", "answer", "explain", "summarize", "translate"),
}
_INTENT_CLASSES = ("read", "write", "execute", "communicate", "other")


def predictionsEnabled() -> bool:
    """默认关；1/true/on/shadow 打开（shadow 与 on 在 P0 行为相同：只观测）。"""
    return str(os.environ.get(ENV_PREDICTIONS) or "").strip().lower() in (
        "1", "true", "on", "shadow",
    )


def ledgerPath() -> Path:
    from neurova.core.data_root import dataPath

    return Path(dataPath("phl", "predictions.jsonl"))


from neurova.core.time_utils import nowIso as _now


def _betaProbability(successes: int, failures: int) -> Optional[float]:
    total = successes + failures
    if total <= 0:
        return None
    return round((1.0 + successes) / (2.0 + total), 4)


def _predictionHead(probability: Optional[float], sampleCount: int) -> Dict[str, Any]:
    if probability is None or sampleCount < MIN_SAMPLES:
        return {
            "successProbability": None,
            "sampleCount": int(sampleCount),
            "confidence": "unevidenced",
        }
    return {
        "successProbability": float(probability),
        "sampleCount": int(sampleCount),
        "confidence": "measured",
    }


def predictToolOutcome(
    toolName: str, history: Sequence[Mapping[str, Any]]
) -> Dict[str, Any]:
    """工具成功概率：只统计 succeeded/failed/unknown，其余状态不计样本。"""
    successes = failures = 0
    for row in history:
        status = str(row.get("status") or "").strip().lower()
        if status in SUCCESS_STATUSES:
            successes += 1
        elif status in FAILURE_STATUSES:
            failures += 1
    head = _predictionHead(_betaProbability(successes, failures), successes + failures)
    return {
        "head": "toolOutcome",
        "toolName": str(toolName or ""),
        "historySource": "tool_call_journal",
        **head,
    }


def predictSelfPerf(history: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """回合成功概率：只统计 completed/failed，running/queued/cancelled 不计。"""
    successes = failures = 0
    for row in history:
        status = str(row.get("status") or "").strip().lower()
        if status in SUCCESS_STATUSES:
            successes += 1
        elif status in SELF_FAILURE_STATUSES:
            failures += 1
    head = _predictionHead(_betaProbability(successes, failures), successes + failures)
    return {
        "head": "selfPerf",
        "historySource": "agent_runs",
        **head,
    }


def predictMissingInfo(
    toolName: str,
    params: Optional[Mapping[str, Any]],
    *,
    schema: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """工具必填项缺口：确定性计数；未知工具如实标 unknown，不猜必填项。"""
    resolved = schema
    if resolved is None:
        try:
            from neurova.builtin_tools import get_builtin_tool_params

            resolved = get_builtin_tool_params(str(toolName or ""))
        except Exception:  # noqa: BLE001 - schema 面故障不影响工具执行
            resolved = None
    if not isinstance(resolved, Mapping):
        return {
            "head": "missingInfo",
            "toolName": str(toolName or ""),
            "state": "unknown",
            "missing": [],
            "requiredCount": 0,
            "providedCount": len(params or {}),
            "confidence": "deterministic",
        }
    parameters = resolved.get("parameters")
    requiredSource = parameters if isinstance(parameters, Mapping) else resolved
    required = [
        str(name) for name in (requiredSource.get("required") or [])
        if str(name or "").strip()
    ]
    provided = params or {}
    missing = [
        name for name in required
        if name not in provided or provided.get(name) in (None, "")
    ]
    return {
        "head": "missingInfo",
        "toolName": str(toolName or ""),
        "state": "missing" if missing else "complete",
        "missing": missing,
        "requiredCount": len(required),
        "providedCount": len(provided),
        "confidence": "deterministic",
    }


def predictFailure(
    toolName: str, history: Sequence[Mapping[str, Any]]
) -> Dict[str, Any]:
    """工具失败类型预测：最近同工具失败记录的 error_class 众数；样本<3 不猜。"""
    failures = [
        str(row.get("error_class") or "unknown")
        for row in history or []
        if str(row.get("tool_name") or "") == str(toolName or "")
        and str(row.get("status") or "") in ("failed", "unknown")
    ]
    if len(failures) < 3:
        return {
            "head": "failure",
            "toolName": str(toolName or ""),
            "state": "unevidenced",
            "likelyClass": "",
            "probability": None,
            "sampleCount": len(failures),
            "confidence": "unevidenced",
        }
    counts: Dict[str, int] = {}
    for name in failures:
        counts[name] = counts.get(name, 0) + 1
    likely = max(counts, key=lambda name: (counts[name], name))
    return {
        "head": "failure",
        "toolName": str(toolName or ""),
        "state": "measured",
        "likelyClass": likely,
        "probability": round(counts[likely] / len(failures), 4),
        "sampleCount": len(failures),
        "confidence": "measured",
    }


def _classifyIntentText(text: str) -> tuple:
    lowered = str(text or "").lower()
    scored = [
        (sum(1 for keyword in keywords if keyword in lowered), category, keywords)
        for category, keywords in _INTENT_KEYWORDS.items()
    ]
    scored.sort(key=lambda item: (-item[0], item[1]))
    hits, category, keywords = scored[0]
    if hits <= 0:
        return "other", 0.25, []
    matched = [keyword for keyword in keywords if keyword in lowered]
    return category, round(min(0.95, 0.55 + 0.1 * hits), 4), matched


def predictIntent(userInput: Optional[str] = None) -> Dict[str, Any]:
    """当前轮用户输入的确定性动作意图分类；无输入时如实 unevidenced。"""
    text = userInput
    if text is None:
        try:
            from neurova.core.turn_context import get_turn_user_input

            text = get_turn_user_input()
        except Exception:  # noqa: BLE001 - 上下文面故障按无输入
            text = None
    text = str(text or "").strip()
    if not text:
        return {
            "head": "intent",
            "state": "unevidenced",
            "probability": None,
            "sampleCount": 0,
            "confidence": "unevidenced",
            "reason": "no_structured_intent_source",
        }
    predictedClass, probability, matched = _classifyIntentText(text)
    return {
        "head": "intent",
        "state": "measured",
        "predictedClass": predictedClass,
        "probability": probability,
        "matchedKeywords": matched,
        "sampleCount": 1,
        "confidence": "rule",
        "source": "turn_user_input",
        "reason": "",
    }


def predictCost(
    toolName: str, history: Sequence[Mapping[str, Any]]
) -> Dict[str, Any]:
    """同工具历史耗时 → 慢调用（≥10s）概率；样本<3 不猜。"""
    durations: List[float] = []
    for row in history or []:
        if str(row.get("tool_name") or "") != str(toolName or ""):
            continue
        try:
            created = float(row.get("created_at"))
            settled = float(row.get("settled_at"))
        except (TypeError, ValueError):
            continue
        if settled < created:
            continue
        durations.append(settled - created)
    if len(durations) < MIN_SAMPLES:
        return {
            "head": "cost",
            "toolName": str(toolName or ""),
            "state": "unevidenced",
            "slowProbability": None,
            "thresholdSeconds": COST_SLOW_THRESHOLD_SECONDS,
            "sampleCount": len(durations),
            "confidence": "unevidenced",
            "historySource": "tool_call_journal",
        }
    slow = sum(
        1 for duration in durations
        if duration >= COST_SLOW_THRESHOLD_SECONDS
    )
    ordered = sorted(durations)
    median = ordered[len(ordered) // 2]
    return {
        "head": "cost",
        "toolName": str(toolName or ""),
        "state": "measured",
        "slowProbability": round((1.0 + slow) / (2.0 + len(durations)), 4),
        "thresholdSeconds": COST_SLOW_THRESHOLD_SECONDS,
        "medianSeconds": round(median, 4),
        "sampleCount": len(durations),
        "confidence": "measured",
        "historySource": "tool_call_journal",
    }


def _actualIntentClass(toolName: str) -> str:
    """执行后的工具动作意图标签（与 predictIntent 同一闭集）。"""
    name = str(toolName or "").strip().lower()
    if not name:
        return "other"
    if any(token in name for token in (
        "send", "email", "message", "notify", "reply", "chat",
    )):
        return "communicate"
    if any(token in name for token in (
        "shell", "terminal", "run", "execute", "browser", "computer",
        "test", "build", "install",
    )):
        return "execute"
    try:
        from neurova.builtin_tools import get_builtin_tool_capability

        capability = get_builtin_tool_capability(name)
    except Exception:  # noqa: BLE001 - 能力面故障按未知
        capability = None
    if capability is not None:
        return "read" if capability.readOnly else "write"
    return "other"


def predictSideEffect(toolName: str, params: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """工具副作用预测：只读 known capability，未知工具如实 unknown。

    不从工具名猜“会不会写”；写作用域来自工具自身声明（capability.writeScopes）。
    跨租户/网络/预算副作用没有 metadata，state 只到 read_only|write|unknown，
    不把未知折成“无副作用”。
    """
    try:
        from neurova.builtin_tools import get_builtin_tool_capability

        capability = get_builtin_tool_capability(str(toolName or ""))
    except Exception:  # noqa: BLE001 - capability 面故障按未知
        capability = None
    if capability is None:
        return {
            "head": "sideEffect",
            "toolName": str(toolName or ""),
            "state": "unknown",
            "readOnly": None,
            "writeScopes": [],
            "confidence": "unevidenced",
        }
    return {
        "head": "sideEffect",
        "toolName": str(toolName or ""),
        "state": "read_only" if capability.readOnly else "write",
        "readOnly": bool(capability.readOnly),
        "writeScopes": sorted(scope.value for scope in capability.writeScopes),
        "confidence": "deterministic",
    }


def loadPredictionRows(path: Any) -> List[Dict[str, Any]]:
    target = Path(path)
    if not target.exists():
        return []
    rows: List[Dict[str, Any]] = []
    for lineNumber, line in enumerate(
        target.read_text(encoding="utf-8").splitlines(), start=1
    ):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError as exc:
            raise ValueError(
                "预测账第 %s 行不是合法 JSON: %s" % (lineNumber, exc)
            ) from exc
        if not isinstance(row, dict):
            raise ValueError("预测账第 %s 行不是对象" % lineNumber)
        rows.append(row)
    return rows


def _append(path: Any, row: Mapping[str, Any]) -> Dict[str, Any]:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(row)
    with _LEDGER_LOCK:
        with target.open("a", encoding="utf-8") as handle:
            handle.write(
                json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n"
            )
    return payload


def recordToolPrediction(
    path: Any,
    predictionId: str,
    toolName: str,
    heads: Mapping[str, Any],
    *,
    sessionId: str = "",
    agentId: str = "",
    createdAt: str = "",
) -> Dict[str, Any]:
    """执行前落一条预测；同 predictionId 幂等（重试不追加）。"""
    target = Path(path)
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
    with _LEDGER_LOCK:
        existing = next(
            (row for row in loadPredictionRows(target)
             if row.get("kind") == "prediction"
             and str(row.get("predictionId") or "") == str(predictionId)),
            None,
        )
        if existing is not None:
            return existing
    return _append(target, {
        "kind": "prediction",
        "predictionId": str(predictionId),
        "toolName": str(toolName or ""),
        "heads": dict(heads),
        "sessionId": str(sessionId or ""),
        "agentId": str(agentId or ""),
        "createdAt": str(createdAt or _now()),
    })


def settleToolPrediction(
    path: Any,
    predictionId: str,
    result: Optional[Mapping[str, Any]],
    *,
    success: Optional[bool] = None,
    skipped: bool = False,
    error: str = "",
    actualIntent: str = "",
    elapsedMs: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """执行后落一条结果；同 predictionId 幂等（先写入者为准）。"""
    if not str(predictionId or ""):
        return None
    target = Path(path)
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
    with _LEDGER_LOCK:
        existing = next(
            (row for row in loadPredictionRows(target)
             if row.get("kind") == "outcome"
             and str(row.get("predictionId") or "") == str(predictionId)),
            None,
        )
        if existing is not None:
            return existing
    if success is None and not skipped:
        if isinstance(result, Mapping):
            success = not result.get("error") and result.get("success") is not False
        else:
            success = error == ""
    row: Dict[str, Any] = {
        "kind": "outcome",
        "predictionId": str(predictionId),
        "success": None if skipped else bool(success),
        "skipped": bool(skipped),
        "error": str(error or "")[:200],
        "settledAt": _now(),
    }
    if actualIntent:
        row["actualIntent"] = str(actualIntent)[:64]
    if elapsedMs is not None:
        row["elapsedMs"] = round(max(0.0, float(elapsedMs)), 2)
    return _append(target, row)


def _brier(samples: Sequence[Mapping[str, Any]]) -> Optional[float]:
    if not samples:
        return None
    total = 0.0
    for sample in samples:
        probability = float(sample["features"]["score"])
        actual = 1.0 if sample["label"] == "success" else 0.0
        total += (probability - actual) ** 2
    return round(total / len(samples), 4)


def evaluatePredictionRows(
    rows: Sequence[Mapping[str, Any]], *, head: str = "toolOutcome"
) -> Dict[str, Any]:
    """配对预测与结果，复用 O3 的 AUC/ECE 实现；只收 measured 且已执行样本。"""
    from neurova.benchmark.fact_outcome import evaluateOutcomePrediction

    predictions = {
        str(row.get("predictionId") or ""): row
        for row in rows if row.get("kind") == "prediction"
    }
    samples: List[Dict[str, Any]] = []
    for outcome in rows:
        if outcome.get("kind") != "outcome" or outcome.get("skipped"):
            continue
        prediction = predictions.get(str(outcome.get("predictionId") or ""))
        if prediction is None:
            continue
        headRow = (prediction.get("heads") or {}).get(head) or {}
        probability = headRow.get("successProbability")
        if probability is None:
            continue
        samples.append({
            "label": "success" if outcome.get("success") else "failure",
            "features": {"score": float(probability)},
            "source": str(prediction.get("toolName") or ""),
        })
    report = evaluateOutcomePrediction(samples, lambda features: features["score"])
    brier = _brier(samples)
    report.update({
        "head": head,
        "brier": brier,
        "brier_state": "measured" if brier is not None else "unevidenced",
    })
    return report


#: P3 结构化 surprise 分类闭集（设计 §5.2：tool/factual/temporal/causal/intent/cost）。
SURPRISE_CATEGORIES = ("tool", "factual", "temporal", "causal", "intent", "cost")
#: 预测概率与实际 0/1 相差超过一半才记方向性错位。
SURPRISE_ERROR_THRESHOLD = 0.5
_MISSING_MARKERS = ("missing", "required", "缺少", "缺失", "参数")


def surpriseProfile(
    rows: Sequence[Mapping[str, Any]], *, limit: int = 500
) -> Dict[str, Any]:
    """结算账 → 结构化 surprise 分类（只读，不自动改策略）。

    SurpriseRouter 的数据面：只在有观测的类别计数，其余类别如实
    `unevidenced`。
    - tool：toolOutcome 方向错位 + failure 预测类与真实 error 不匹配；
    - intent：missingInfo 预测缺失但成功（over-ask）、预测齐全但失败报缺参
      （under-ask），以及 intent 预测类与 outcome.actualIntent 不一致；
    - cost：cost.slowProbability 与 outcome.elapsedMs 的慢/快方向错位。
    """
    predictions = {
        str(row.get("predictionId") or ""): row
        for row in rows if row.get("kind") == "prediction"
    }
    pairs: List[tuple] = []
    for outcome in rows:
        if outcome.get("kind") != "outcome" or outcome.get("skipped"):
            continue
        prediction = predictions.get(str(outcome.get("predictionId") or ""))
        if prediction is not None:
            pairs.append((prediction, outcome))
    pairs = pairs[:max(1, int(limit))]

    toolCounts = {
        "outcomeSamples": 0, "outcomeSurprises": 0,
        "failureSamples": 0, "failureSurprises": 0,
    }
    intentCounts = {
        "overAsk": 0, "underAsk": 0, "samples": 0,
        "headSamples": 0, "headSurprises": 0,
    }
    costCounts = {"samples": 0, "surprises": 0}
    for prediction, outcome in pairs:
        heads = prediction.get("heads") or {}
        actual = 1.0 if outcome.get("success") else 0.0
        errorText = str(outcome.get("error") or "").strip().lower()

        outcomeHead = heads.get("toolOutcome") or {}
        probability = outcomeHead.get("successProbability")
        if probability is not None:
            toolCounts["outcomeSamples"] += 1
            if abs(float(probability) - actual) > SURPRISE_ERROR_THRESHOLD:
                toolCounts["outcomeSurprises"] += 1

        failureHead = heads.get("failure") or {}
        likelyClass = str(failureHead.get("likelyClass") or "").strip().lower()
        if actual == 0.0 and likelyClass and likelyClass != "unknown":
            toolCounts["failureSamples"] += 1
            if likelyClass not in errorText:
                toolCounts["failureSurprises"] += 1

        missingHead = heads.get("missingInfo") or {}
        missingState = str(missingHead.get("state") or "")
        if missingState in ("missing", "complete"):
            intentCounts["samples"] += 1
            if missingState == "missing" and actual == 1.0:
                intentCounts["overAsk"] += 1
            elif (
                missingState == "complete"
                and actual == 0.0
                and any(marker in errorText for marker in _MISSING_MARKERS)
            ):
                intentCounts["underAsk"] += 1

        intentHead = heads.get("intent") or {}
        predictedClass = str(intentHead.get("predictedClass") or "")
        actualIntent = str(outcome.get("actualIntent") or "")
        if (
            intentHead.get("state") == "measured"
            and predictedClass
            and actualIntent
        ):
            intentCounts["headSamples"] += 1
            if predictedClass != actualIntent:
                intentCounts["headSurprises"] += 1

        costHead = heads.get("cost") or {}
        slowProbability = costHead.get("slowProbability")
        elapsedMs = outcome.get("elapsedMs")
        if (
            costHead.get("state") == "measured"
            and slowProbability is not None
            and elapsedMs is not None
        ):
            try:
                threshold = float(
                    costHead.get("thresholdSeconds") or COST_SLOW_THRESHOLD_SECONDS
                )
                actualSlow = (float(elapsedMs) / 1000.0) >= threshold
            except (TypeError, ValueError):
                actualSlow = None
            if actualSlow is not None:
                costCounts["samples"] += 1
                if abs(float(slowProbability) - (1.0 if actualSlow else 0.0)) > SURPRISE_ERROR_THRESHOLD:
                    costCounts["surprises"] += 1

    categories: Dict[str, Dict[str, Any]] = {}
    toolSamples = toolCounts["outcomeSamples"] + toolCounts["failureSamples"]
    toolSurprises = toolCounts["outcomeSurprises"] + toolCounts["failureSurprises"]
    if toolSamples:
        categories["tool"] = {
            "state": "measured",
            **toolCounts,
            "samples": toolSamples,
            "surprises": toolSurprises,
            "rate": round(toolSurprises / toolSamples, 4),
        }
    else:
        categories["tool"] = {
            "state": "unevidenced",
            "reason": "no_settled_tool_prediction",
        }
    intentSamples = intentCounts["samples"] + intentCounts["headSamples"]
    if intentSamples:
        intentSurprises = (
            intentCounts["overAsk"]
            + intentCounts["underAsk"]
            + intentCounts["headSurprises"]
        )
        categories["intent"] = {
            "state": "measured",
            **intentCounts,
            "surprises": intentSurprises,
            "rate": round(intentSurprises / intentSamples, 4),
        }
    else:
        categories["intent"] = {
            "state": "unevidenced",
            "reason": "no_settled_missing_info",
        }
    if costCounts["samples"]:
        categories["cost"] = {
            "state": "measured",
            **costCounts,
            "rate": round(costCounts["surprises"] / costCounts["samples"], 4),
        }
    else:
        categories["cost"] = {
            "state": "unevidenced",
            "reason": "no_settled_cost_prediction",
        }
    for category in ("factual", "temporal", "causal"):
        categories[category] = {
            "state": "unevidenced",
            "reason": "no_observed_head",
        }
    return {
        "pairCount": len(pairs),
        "categories": categories,
        "basis": "settled_prediction_ledger",
        "readonly": True,
    }


def replayJournalPredictions(
    history: Sequence[Mapping[str, Any]], *, limit: int = 2000
) -> Dict[str, Any]:
    """真工具账本时序回放：每条只用**此前**同工具历史预测，样本不足回落全局。

    这是 P0 停止线的真数据读数：不是模拟、不是先看答案再写预测。只收
    succeeded/failed；unknown/running 不进标签，也不进历史。
    """
    from neurova.benchmark.fact_outcome import evaluateOutcomePrediction

    ordered = sorted(
        history,
        key=lambda row: (
            float(row.get("created_at") or 0.0),
            str(row.get("tool_name") or ""),
        ),
    )[:max(1, int(limit))]
    perTool: Dict[str, List[Mapping[str, Any]]] = {}
    globalPrior: List[Mapping[str, Any]] = []
    samples: List[Dict[str, Any]] = []
    fallbackSamples = 0
    for row in ordered:
        status = str(row.get("status") or "").strip().lower()
        if status not in ("succeeded", "failed"):
            continue
        toolName = str(row.get("tool_name") or "")
        prediction = predictToolOutcome(toolName, perTool.get(toolName, []))
        usedFallback = False
        if prediction["successProbability"] is None:
            prediction = predictToolOutcome(toolName, globalPrior)
            usedFallback = True
        probability = prediction["successProbability"]
        if probability is not None:
            samples.append({
                "label": "success" if status == "succeeded" else "failure",
                "features": {"score": float(probability)},
                "source": toolName,
            })
            if usedFallback:
                fallbackSamples += 1
        perTool.setdefault(toolName, []).append(row)
        globalPrior.append(row)
    report = evaluateOutcomePrediction(samples, lambda features: features["score"])
    brier = _brier(samples)
    report.update({
        "journalCount": len(history),
        "toolCount": len(perTool),
        "fallbackSamples": fallbackSamples,
        "brier": brier,
        "brier_state": "measured" if brier is not None else "unevidenced",
    })
    return report


def phlFitnessReadout(
    history: Sequence[Mapping[str, Any]], *, limit: int = 2000
) -> Dict[str, Any]:
    """RSI fitness 读数：任务成功率与预测误差（Brier）同升。

    fitness = 0.5 * successRate + 0.5 * (1 - brier)，夹在 0..1；无样本或
    Brier 不可测时如实 unevidenced，不给占位分。
    """
    report = replayJournalPredictions(history, limit=limit)
    brier = report.get("brier")
    successRate = report.get("positiveRate")
    if (
        report.get("brier_state") != "measured"
        or brier is None
        or successRate is None
    ):
        return {
            "state": "unevidenced",
            "reason": "insufficient_samples",
            "sampleCount": int(report.get("sampleCount") or 0),
        }
    fitness = round(min(1.0, max(0.0,
        0.5 * float(successRate) + 0.5 * (1.0 - float(brier)))), 4)
    return {
        "state": "measured",
        "fitness": fitness,
        "brier": float(brier),
        "successRate": float(successRate),
        "sampleCount": int(report.get("sampleCount") or 0),
        "auc": report.get("auc"),
        "formula": "0.5*successRate+0.5*(1-brier)",
    }


def gateCounterfactualReport(
    history: Sequence[Mapping[str, Any]], *, ceiling: Optional[float] = None,
    limit: int = 2000,
) -> Dict[str, Any]:
    """PHL 门反事实读数：按真工具账本逐条回放"若门开着会不会拦、拦对没有"。

    每条只用此前同工具历史预测（与门读历史同口径，无全局回退）；拦住样本
    的失败率与全体失败率之差 `failureLift` 即反事实差异。只读、不改历史。
    """
    if ceiling is None:
        try:
            from neurova.agent.prediction_gate import FAILURE_CEILING

            ceiling = FAILURE_CEILING
        except Exception:  # noqa: BLE001 - 常量缺席回落默认阈值
            ceiling = 0.35
    ordered = sorted(
        history or [],
        key=lambda row: (
            float(row.get("created_at") or 0.0),
            str(row.get("tool_name") or ""),
        ),
    )[:max(1, int(limit))]
    perTool: Dict[str, List[Mapping[str, Any]]] = {}
    terminal = 0
    failures = 0
    measuredPredictions = 0
    interrupted = 0
    interruptedFailures = 0
    for row in ordered:
        status = str(row.get("status") or "").strip().lower()
        if status not in ("succeeded", "failed", "unknown"):
            continue
        toolName = str(row.get("tool_name") or "")
        prediction = predictToolOutcome(toolName, perTool.get(toolName, []))
        probability = prediction.get("successProbability")
        if prediction.get("confidence") == "measured" and probability is not None:
            measuredPredictions += 1
            if float(probability) <= float(ceiling):
                interrupted += 1
                if status != "succeeded":
                    interruptedFailures += 1
        terminal += 1
        if status != "succeeded":
            failures += 1
        perTool.setdefault(toolName, []).append(row)
    if not terminal:
        return {
            "state": "unevidenced",
            "reason": "no_terminal_journal_rows",
            "sampleCount": 0,
        }
    baselineFailureRate = round(failures / terminal, 4)
    interruptedFailureRate = (
        round(interruptedFailures / interrupted, 4) if interrupted else None
    )
    return {
        "state": "measured" if measuredPredictions else "unevidenced",
        "ceiling": round(float(ceiling), 4),
        "sampleCount": terminal,
        "measuredPredictions": measuredPredictions,
        "wouldInterrupt": interrupted,
        "interruptedFailureRate": interruptedFailureRate,
        "baselineFailureRate": baselineFailureRate,
        "failureLift": (
            round(interruptedFailureRate - baselineFailureRate, 4)
            if interruptedFailureRate is not None else None
        ),
        "basis": "prior_same_tool_history",
    }


def replaySelfPerfHistory(
    history: Sequence[Mapping[str, Any]], *, limit: int = 2000
) -> Dict[str, Any]:
    """真运行账本时序回放：每条只用此前 completed/failed 预测下一条。"""
    from neurova.benchmark.fact_outcome import evaluateOutcomePrediction

    ordered = sorted(
        history, key=lambda row: float(row.get("created_at") or 0.0)
    )[:max(1, int(limit))]
    prior: List[Mapping[str, Any]] = []
    samples: List[Dict[str, Any]] = []
    for row in ordered:
        status = str(row.get("status") or "").strip().lower()
        if status not in ("completed", "failed"):
            continue
        prediction = predictSelfPerf(prior)
        probability = prediction["successProbability"]
        if probability is not None:
            samples.append({
                "label": "success" if status == "completed" else "failure",
                "features": {"score": float(probability)},
            })
        prior.append(row)
    report = evaluateOutcomePrediction(samples, lambda features: features["score"])
    brier = _brier(samples)
    report.update({
        "runCount": len(history),
        "brier": brier,
        "brier_state": "measured" if brier is not None else "unevidenced",
    })
    return report


def _journalHistory(toolName: str, limit: int = 200) -> List[Dict[str, Any]]:
    try:
        from neurova.core.tool_call_journal import get_tool_call_journal

        return get_tool_call_journal().recentEntries(
            tool_name=str(toolName or ""), limit=limit
        )
    except Exception:  # noqa: BLE001 - 历史面故障按无数据（unevidenced）处理
        return []


def _runHistory(limit: int = 200) -> List[Dict[str, Any]]:
    try:
        from neurova.core.agent_run_store import get_agent_run_store

        return get_agent_run_store().list_runs_for_audit(limit=limit)
    except Exception:  # noqa: BLE001 - 同上
        return []


def _toolOutcomeHead(toolName: str) -> Dict[str, Any]:
    """同工具历史优先；样本<3 时回落全局工具历史，并如实标来源。"""
    prediction = predictToolOutcome(toolName, _journalHistory(toolName))
    if prediction["successProbability"] is not None:
        return prediction
    globalPrediction = predictToolOutcome(
        toolName, _journalHistory("", limit=500)
    )
    if globalPrediction["successProbability"] is not None:
        globalPrediction["historySource"] = "tool_call_journal:global"
        return globalPrediction
    return prediction


def beginToolPrediction(
    toolName: str,
    params: Optional[Mapping[str, Any]],
    *,
    executor: Any = None,
    path: Any = None,
    callId: Optional[str] = None,
) -> str:
    """执行前入口；未开启/无 call ID 返回空串（调用方零分支）。"""
    if not predictionsEnabled():
        return ""
    if callId is None:
        try:
            from neurova.core.turn_context import get_turn_tool_call_id

            callId = get_turn_tool_call_id()
        except Exception:  # noqa: BLE001
            callId = ""
    callId = str(callId or "")
    if not callId:
        return ""
    agent = getattr(executor, "_agent", None) if executor is not None else None
    sessionId = str(getattr(agent, "current_session_id", "") or "")
    from neurova.agent.agent_identity import resolveAgentId

    agentId = resolveAgentId(agent, "default")
    target = path if path is not None else ledgerPath()
    journalHistory = _journalHistory(toolName)
    heads = {
        "toolOutcome": _toolOutcomeHead(toolName),
        "selfPerf": predictSelfPerf(_runHistory()),
        "missingInfo": predictMissingInfo(toolName, params),
        "sideEffect": predictSideEffect(toolName, params),
        "failure": predictFailure(toolName, journalHistory),
        "intent": predictIntent(),
        "cost": predictCost(toolName, journalHistory),
    }
    try:
        recordToolPrediction(
            target, callId, toolName, heads,
            sessionId=sessionId, agentId=agentId,
        )
    except Exception:  # noqa: BLE001 - 预测账故障不阻断工具执行
        logger.debug("预测账写入失败（忽略）: %s", toolName, exc_info=True)
    return callId


def finishToolPrediction(
    predictionId: str,
    result: Optional[Mapping[str, Any]],
    *,
    path: Any = None,
    skipped: bool = False,
    success: Optional[bool] = None,
    error: str = "",
    toolName: str = "",
    elapsedMs: Optional[float] = None,
) -> None:
    """执行后入口：工具账本拒绝（未真执行）标 skipped，不混入成功/失败分母。"""
    if not predictionId:
        return
    target = path if path is not None else ledgerPath()
    try:
        settleToolPrediction(
            target, predictionId, result,
            success=success, skipped=skipped, error=error,
            actualIntent=_actualIntentClass(toolName) if toolName else "",
            elapsedMs=elapsedMs,
        )
    except Exception:  # noqa: BLE001 - 同上
        logger.debug("预测账收敛失败（忽略）: %s", predictionId, exc_info=True)
