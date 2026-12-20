# -*- coding: utf-8 -*-
"""类型化微判决接口（HS-24）：askChoice / askScore / askBool 单源。

- 三类输出类型安全：choice 必为给定 options 之一；score 必为范围内有限浮点；
  bool 必为严格布尔；任何 adapter 输出非法/超时/异常一律回落确定性默认并标
  fallback=True + reason；
- adapter 支持：确定性规则（可注入 deterministic 规则 + 默认值）、LLM（走既有
  llm_fn 注入并记 HS-16 LLM 调用账本 purpose="decision"）、NeuJudge 特征模型
  （score/bool，choice 回落确定性）；
- 按作用域缓存判决结果（key 含四元作用域 + kind + 问题哈希 + 参数；跨作用域不
  串缓存）；clearDecisionCache / use_cache=False 可控；
- 默认 deterministic 模式（灰度开关 NEUROVA_MEMORY_DECISION_ENGINE=deterministic|
  llm|neujudge）；失败回落写审计 memory_decision.fallback（问题只记短哈希，不存原文）；
- 不替换 judgeClauseConflict / 确定性 triage，不作召回唯一重排。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import queue
import re
import threading
import time
from typing import Any, Callable, Dict, Optional, Sequence, Tuple

from neurova.core.logger import get_logger

logger = get_logger(__name__)

DECISION_ENGINE_ENV = "NEUROVA_MEMORY_DECISION_ENGINE"
DECISION_TIMEOUT_ENV = "NEUROVA_MEMORY_DECISION_TIMEOUT_MS"
DECISION_CACHE_ENV = "NEUROVA_MEMORY_DECISION_CACHE"

MODE_DETERMINISTIC = "deterministic"
MODE_LLM = "llm"
MODE_NEUJUDGE = "neujudge"
VALID_MODES: Tuple[str, ...] = (MODE_DETERMINISTIC, MODE_LLM, MODE_NEUJUDGE)

DECISION_DEFAULT_TIMEOUT_MS = 3000.0
DECISION_CACHE_MAX = 512
DECISION_LEDGER_PURPOSE = "decision"

_OFF_VALUES = ("0", "false", "off", "no", "disabled")
_JSON_BLOCK = re.compile(r"\{.*\}", re.S)


class DecisionTimeout(TimeoutError):
    """判决 adapter 超时（触发确定性回落）。"""


class DecisionAdapterError(RuntimeError):
    """判决 adapter 返回非法值/不可用（触发确定性回落）。"""


def decisionEngineMode() -> str:
    raw = str(os.environ.get(DECISION_ENGINE_ENV, "") or "").strip().lower()
    if raw in VALID_MODES:
        return raw
    if raw:
        logger.warning("非法 %s=%r，回落 deterministic", DECISION_ENGINE_ENV, raw)
    return MODE_DETERMINISTIC


def decisionTimeoutMs() -> float:
    raw = str(os.environ.get(DECISION_TIMEOUT_ENV, "") or "").strip()
    if not raw:
        return DECISION_DEFAULT_TIMEOUT_MS
    try:
        value = float(raw)
    except ValueError:
        return DECISION_DEFAULT_TIMEOUT_MS
    return value if value > 0 else DECISION_DEFAULT_TIMEOUT_MS


def decisionCacheEnabled() -> bool:
    raw = str(os.environ.get(DECISION_CACHE_ENV, "") or "").strip().lower()
    if not raw:
        return True
    return raw not in _OFF_VALUES


def _effectiveMode(adapterMode: Optional[str]) -> str:
    if adapterMode is None:
        return decisionEngineMode()
    mode = str(adapterMode).strip().lower()
    if mode not in VALID_MODES:
        raise ValueError(f"非法 adapterMode={adapterMode!r}，须为 {VALID_MODES}")
    return mode


def _normalizeScope(scope: Any) -> Tuple[str, str, str, str]:
    if scope is None:
        return ("default", "default", "default", "direct")
    from neurova.cognitive_layers.memory_layer.entity_normalization import normalizeScope

    return normalizeScope(scope)


def _questionHash(question: str) -> str:
    return hashlib.sha256(str(question or "").encode("utf-8")).hexdigest()[:16]


def _parseJsonObject(raw: Any) -> Optional[Dict[str, Any]]:
    text = str(raw or "").strip()
    if not text:
        return None
    if not text.startswith("{"):
        matched = _JSON_BLOCK.search(text)
        if not matched:
            return None
        text = matched.group(0)
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _extractLlmValue(raw: Any, responseKey: str) -> Any:
    payload = _parseJsonObject(raw)
    if payload is None:
        raise DecisionAdapterError("invalid_json")
    if responseKey not in payload:
        raise DecisionAdapterError(f"missing_{responseKey}")
    return payload.get(responseKey)


def _callWithTimeout(fn: Callable[[str], Any], prompt: str, timeoutMs: float) -> Any:
    resultQueue: "queue.Queue[Tuple[str, Any]]" = queue.Queue(maxsize=1)

    def _worker() -> None:
        try:
            resultQueue.put(("ok", fn(prompt)))
        except BaseException as exc:  # noqa: BLE001 - 传递给调用方决定回落
            resultQueue.put(("err", exc))

    worker = threading.Thread(target=_worker, daemon=True)
    worker.start()
    try:
        kind, value = resultQueue.get(timeout=max(0.001, float(timeoutMs) / 1000.0))
    except queue.Empty as exc:
        raise DecisionTimeout(f"decision timeout after {timeoutMs}ms") from exc
    if kind == "err":
        raise value
    return value


def _recordDecisionLlm(
    *, model: str, latencyMs: float, status: str, errorKind: str = "",
    prompt: Optional[str], reply: Optional[str], scope: Tuple[str, str, str, str],
) -> None:
    try:
        from neurova.cognitive_layers.memory_layer.llm_request_ledger import (
            recordLlmRequest,
        )

        recordLlmRequest(
            purpose=DECISION_LEDGER_PURPOSE,
            model=model,
            latency_ms=latencyMs,
            status=status,
            error_kind=errorKind,
            prompt=prompt,
            reply=reply,
            scope=scope,
        )
    except Exception as exc:  # noqa: BLE001 - 账本失败不阻断判决
        logger.warning("判决调用账本记录失败（不阻断判决）: %s", exc)


def _auditFallback(
    kind: str, reason: str, *, scope: Tuple[str, str, str, str], adapter: str,
    question: str,
) -> None:
    try:
        from neurova.security.audit_logger import (
            AuditEventType,
            AuditSeverity,
            log_audit,
        )

        log_audit(
            AuditEventType.SECURITY_EVENT,
            AuditSeverity.MEDIUM,
            user_id=str(scope[2] or ""),
            action="memory_decision.fallback",
            details={
                "kind": kind,
                "reason": reason,
                "adapter": adapter,
                "question_hash": _questionHash(question),
                "scope": list(scope),
            },
            resource_type="memory",
        )
    except Exception as exc:  # noqa: BLE001 - 审计失败不阻断判决
        logger.warning("判决回落审计失败（不阻断判决）: %s", exc)


_CACHE: Dict[str, Dict[str, Any]] = {}
_CACHE_LOCK = threading.RLock()


def clearDecisionCache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def _cacheKey(
    scope: Tuple[str, str, str, str], kind: str, question: str, params: Any,
) -> str:
    payload = json.dumps(
        {"scope": list(scope), "kind": kind, "q": _questionHash(question), "p": params},
        ensure_ascii=False, sort_keys=True, default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _cacheParams(
    *, mode: str, responseKey: str, model: str, promptOverride: Optional[str],
    features: Optional[Dict[str, Any]], extra: Dict[str, Any],
) -> Dict[str, Any]:
    promptHash = (
        hashlib.sha256(str(promptOverride).encode("utf-8")).hexdigest()[:16]
        if promptOverride else ""
    )
    featureDigest = (
        hashlib.sha256(
            json.dumps(features, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()[:16]
        if features is not None else ""
    )
    params = dict(extra)
    params.update({
        "mode": mode,
        "responseKey": responseKey,
        "model": model,
        "prompt": promptHash,
        "features": featureDigest,
    })
    return params


def _cacheGet(key: str) -> Optional[Dict[str, Any]]:
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit is None:
            return None
        result = dict(hit)
        result["cached"] = True
        return result


def _cachePut(key: str, result: Dict[str, Any]) -> None:
    with _CACHE_LOCK:
        if len(_CACHE) >= DECISION_CACHE_MAX:
            firstKey = next(iter(_CACHE))
            _CACHE.pop(firstKey, None)
        _CACHE[key] = dict(result)


def _baseResult(
    kind: str, value: Any, *, adapter: str, fallback: bool, reason: str,
    cached: bool, durationMs: float, scope: Tuple[str, str, str, str],
) -> Dict[str, Any]:
    return {
        "kind": kind,
        "value": value,
        "adapter": adapter,
        "fallback": fallback,
        "reason": reason,
        "cached": cached,
        "durationMs": round(float(durationMs), 3),
        "scope": list(scope),
    }


def _llmPrompt(kind: str, question: str, options: Optional[Sequence[str]],
               bounds: Optional[Tuple[float, float]], responseKey: str) -> str:
    if kind == "choice":
        optionText = " / ".join(str(opt) for opt in (options or ()))
        return (
            "你是类型化微判决器。请从候选选项中选且仅选一个，只输出 JSON。\n"
            f'输出：{{"{responseKey}": "<候选之一>", "reason": "<简短依据>"}}\n'
            f"候选：{optionText}\n问题：{question}"
        )
    if kind == "score":
        low, high = bounds or (0.0, 1.0)
        return (
            f"你是类型化微判决器。请给出 [{low:.6f}, {high:.6f}] 范围内的分数，只输出 JSON。\n"
            f'输出：{{"{responseKey}": 0.0, "reason": "<简短依据>"}}\n'
            f"范围：[{low}, {high}]\n问题：{question}"
        )
    return (
        "你是类型化微判决器。请判断是/否，只输出 JSON。\n"
        f'输出：{{"{responseKey}": true, "reason": "<简短依据>"}}\n'
        f"问题：{question}"
    )


def _resolveCandidate(
    kind: str, *, question: str, options: Optional[Sequence[str]],
    bounds: Optional[Tuple[float, float]], default: Any,
    deterministic: Optional[Callable[[], Any]], mode: str,
    llmFn: Optional[Callable[[str], Any]], model: str, timeoutMs: float,
    promptOverride: Optional[str], responseKey: str, features: Optional[Dict[str, Any]],
    scope: Tuple[str, str, str, str],
) -> Tuple[Any, str, bool, str, float]:
    """返回 (value, adapter, fallback, reason, durationMs)。"""
    startedAt = time.perf_counter()

    def _accept(candidate: Any) -> Tuple[bool, Any, str]:
        if kind == "choice":
            if not isinstance(candidate, str) or candidate not in (options or ()):
                return False, default, "invalid_choice"
            return True, candidate, "llm"
        if kind == "score":
            if isinstance(candidate, bool) or not isinstance(candidate, (int, float)):
                return False, default, "invalid_score"
            number = float(candidate)
            low, high = bounds or (0.0, 1.0)
            if not math.isfinite(number) or number < low or number > high:
                return False, default, "invalid_score"
            return True, number, "llm"
        if not isinstance(candidate, bool):
            return False, default, "invalid_bool"
        return True, candidate, "llm"

    def _detValue() -> Tuple[Any, str]:
        if deterministic is not None:
            try:
                candidate = deterministic()
            except Exception as exc:  # noqa: BLE001 - 规则失败回落 default
                logger.warning("确定性判决规则失败（回落默认值）: %s", exc)
                return default, "deterministic_failed"
            ok, value, _reason = _accept(candidate)
            return (value, "deterministic") if ok else (default, "deterministic_invalid")
        return default, "deterministic"

    if mode == MODE_DETERMINISTIC:
        value, reason = _detValue()
        return value, "deterministic", False, reason, (time.perf_counter() - startedAt) * 1000.0

    if mode == MODE_NEUJUDGE:
        try:
            from neurova.collaboration.neu_judge import NeuJudge

            if kind == "choice":
                raise DecisionAdapterError("neujudge_unsupported_choice")
            try:
                judge = NeuJudge.loadDefault()
            except Exception as loadExc:  # noqa: BLE001 - 模型缺失统一回落
                if type(loadExc).__name__ == "NeuJudgeUnavailable":
                    raise DecisionAdapterError("neujudge_unavailable") from loadExc
                raise
            if not isinstance(features, dict):
                raise DecisionAdapterError("neujudge_missing_features")
            score = judge.score(features)
            candidate = (score >= 0.5) if kind == "bool" else score
            ok, value, reason = _accept(candidate)
            latency = (time.perf_counter() - startedAt) * 1000.0
            _recordDecisionLlm(
                model=f"neujudge:{judge.modelVersion}", latencyMs=latency,
                status="ok" if ok else "failed",
                errorKind="" if ok else "parse",
                prompt=None, reply=None, scope=scope,
            )
            if not ok:
                _auditFallback(kind, reason, scope=scope, adapter="neujudge", question=question)
                return default, "neujudge", True, reason, latency
            return value, "neujudge", False, "neujudge", latency
        except Exception as exc:  # noqa: BLE001 - 特征模型不可用/不支持 → 确定性回落
            reason = str(exc) or "neujudge_failed"
            latency = (time.perf_counter() - startedAt) * 1000.0
            _recordDecisionLlm(
                model="neujudge", latencyMs=latency, status="failed",
                errorKind="provider", prompt=None, reply=None, scope=scope,
            )
            _auditFallback(kind, reason, scope=scope, adapter="neujudge", question=question)
            defaultValue, _ = _detValue()
            return defaultValue, "neujudge", True, reason, latency

    # MODE_LLM
    if not callable(llmFn):
        _auditFallback(kind, "llm_fn_missing", scope=scope, adapter="llm", question=question)
        defaultValue, _ = _detValue()
        return defaultValue, "llm", True, "llm_fn_missing", (time.perf_counter() - startedAt) * 1000.0
    prompt = promptOverride or _llmPrompt(kind, question, options, bounds, responseKey)
    modelLabel = str(model or getattr(llmFn, "__name__", "") or "decision_llm")
    raw: Any = None
    try:
        raw = _callWithTimeout(llmFn, prompt, timeoutMs)
    except DecisionTimeout as exc:
        latency = (time.perf_counter() - startedAt) * 1000.0
        _recordDecisionLlm(
            model=modelLabel, latencyMs=latency, status="failed", errorKind="timeout",
            prompt=prompt, reply=None, scope=scope,
        )
        _auditFallback(kind, "timeout", scope=scope, adapter="llm", question=question)
        defaultValue, _ = _detValue()
        return defaultValue, "llm", True, "timeout", latency
    except Exception as exc:  # noqa: BLE001 - adapter 异常 → 确定性回落
        latency = (time.perf_counter() - startedAt) * 1000.0
        _recordDecisionLlm(
            model=modelLabel, latencyMs=latency, status="failed", errorKind="provider",
            prompt=prompt, reply=None, scope=scope,
        )
        reason = f"llm_error:{type(exc).__name__}"
        _auditFallback(kind, reason, scope=scope, adapter="llm", question=question)
        defaultValue, _ = _detValue()
        return defaultValue, "llm", True, reason, latency
    latency = (time.perf_counter() - startedAt) * 1000.0
    try:
        candidate = _extractLlmValue(raw, responseKey)
        ok, value, reason = _accept(candidate)
    except DecisionAdapterError as exc:
        ok, value, reason = False, default, str(exc)
    if not ok:
        _recordDecisionLlm(
            model=modelLabel, latencyMs=latency, status="failed", errorKind="parse",
            prompt=prompt, reply=raw if isinstance(raw, str) else str(raw),
            scope=scope,
        )
        _auditFallback(kind, reason, scope=scope, adapter="llm", question=question)
        defaultValue, _ = _detValue()
        return defaultValue, "llm", True, reason, latency
    _recordDecisionLlm(
        model=modelLabel, latencyMs=latency, status="ok", errorKind="",
        prompt=prompt, reply=raw if isinstance(raw, str) else str(raw), scope=scope,
    )
    return value, "llm", False, "llm", latency


def askChoice(
    question: str, options: Sequence[str], *, scope: Any, default: str,
    deterministic: Optional[Callable[[], str]] = None,
    adapterMode: Optional[str] = None,
    llmFn: Optional[Callable[[str], Any]] = None,
    model: str = "decision_llm",
    timeoutMs: Optional[float] = None,
    responseKey: str = "choice",
    promptOverride: Optional[str] = None,
    useCache: bool = True,
) -> Dict[str, Any]:
    choices = [str(opt) for opt in (options or ())]
    if not choices or len(set(choices)) != len(choices):
        raise ValueError("askChoice options 必须为非空且不重复的字符串序列")
    if default not in choices:
        raise ValueError(f"askChoice default={default!r} 不在 options 内")
    scopeTuple = _normalizeScope(scope)
    mode = _effectiveMode(adapterMode)
    key = _cacheKey(
        scopeTuple, "choice", question,
        _cacheParams(
            mode=mode, responseKey=responseKey, model=model,
            promptOverride=promptOverride, features=None,
            extra={"options": choices, "default": default},
        ),
    )
    if useCache and mode != MODE_DETERMINISTIC and decisionCacheEnabled():
        cached = _cacheGet(key)
        if cached is not None:
            return cached
    value, adapter, fallback, reason, durationMs = _resolveCandidate(
        "choice", question=question, options=choices, bounds=None, default=default,
        deterministic=deterministic, mode=mode, llmFn=llmFn,
        model=model, timeoutMs=timeoutMs if timeoutMs is not None else decisionTimeoutMs(),
        promptOverride=promptOverride, responseKey=responseKey, features=None,
        scope=scopeTuple,
    )
    result = _baseResult(
        "choice", value, adapter=adapter, fallback=fallback, reason=reason,
        cached=False, durationMs=durationMs, scope=scopeTuple,
    )
    if useCache and mode != MODE_DETERMINISTIC and decisionCacheEnabled() and not fallback:
        _cachePut(key, result)
    return result


def askScore(
    question: str, *, scope: Any, default: float,
    minValue: float = 0.0, maxValue: float = 1.0,
    deterministic: Optional[Callable[[], float]] = None,
    adapterMode: Optional[str] = None,
    llmFn: Optional[Callable[[str], Any]] = None,
    model: str = "decision_llm",
    timeoutMs: Optional[float] = None,
    responseKey: str = "score",
    promptOverride: Optional[str] = None,
    features: Optional[Dict[str, Any]] = None,
    useCache: bool = True,
) -> Dict[str, Any]:
    low, high = float(minValue), float(maxValue)
    if not (math.isfinite(low) and math.isfinite(high)) or low > high:
        raise ValueError("askScore minValue/maxValue 非法")
    if isinstance(default, bool) or not isinstance(default, (int, float)):
        raise ValueError("askScore default 必须为数值")
    defaultFloat = float(default)
    if not math.isfinite(defaultFloat) or defaultFloat < low or defaultFloat > high:
        raise ValueError("askScore default 超出范围")
    scopeTuple = _normalizeScope(scope)
    mode = _effectiveMode(adapterMode)
    key = _cacheKey(
        scopeTuple, "score", question,
        _cacheParams(
            mode=mode, responseKey=responseKey, model=model,
            promptOverride=promptOverride, features=features,
            extra={"bounds": [low, high], "default": defaultFloat},
        ),
    )
    if useCache and mode != MODE_DETERMINISTIC and decisionCacheEnabled():
        cached = _cacheGet(key)
        if cached is not None:
            return cached
    value, adapter, fallback, reason, durationMs = _resolveCandidate(
        "score", question=question, options=None, bounds=(low, high),
        default=defaultFloat, deterministic=deterministic, mode=mode,
        llmFn=llmFn, model=model,
        timeoutMs=timeoutMs if timeoutMs is not None else decisionTimeoutMs(),
        promptOverride=promptOverride, responseKey=responseKey, features=features,
        scope=scopeTuple,
    )
    result = _baseResult(
        "score", float(value), adapter=adapter, fallback=fallback, reason=reason,
        cached=False, durationMs=durationMs, scope=scopeTuple,
    )
    if useCache and mode != MODE_DETERMINISTIC and decisionCacheEnabled() and not fallback:
        _cachePut(key, result)
    return result


def askBool(
    question: str, *, scope: Any, default: bool,
    deterministic: Optional[Callable[[], bool]] = None,
    adapterMode: Optional[str] = None,
    llmFn: Optional[Callable[[str], Any]] = None,
    model: str = "decision_llm",
    timeoutMs: Optional[float] = None,
    responseKey: str = "answer",
    promptOverride: Optional[str] = None,
    features: Optional[Dict[str, Any]] = None,
    useCache: bool = True,
) -> Dict[str, Any]:
    if not isinstance(default, bool):
        raise ValueError("askBool default 必须为 bool")
    scopeTuple = _normalizeScope(scope)
    mode = _effectiveMode(adapterMode)
    key = _cacheKey(
        scopeTuple, "bool", question,
        _cacheParams(
            mode=mode, responseKey=responseKey, model=model,
            promptOverride=promptOverride, features=features,
            extra={"default": default},
        ),
    )
    if useCache and mode != MODE_DETERMINISTIC and decisionCacheEnabled():
        cached = _cacheGet(key)
        if cached is not None:
            return cached
    value, adapter, fallback, reason, durationMs = _resolveCandidate(
        "bool", question=question, options=None, bounds=None, default=default,
        deterministic=deterministic, mode=mode, llmFn=llmFn,
        model=model, timeoutMs=timeoutMs if timeoutMs is not None else decisionTimeoutMs(),
        promptOverride=promptOverride, responseKey=responseKey, features=features,
        scope=scopeTuple,
    )
    result = _baseResult(
        "bool", bool(value), adapter=adapter, fallback=fallback, reason=reason,
        cached=False, durationMs=durationMs, scope=scopeTuple,
    )
    if useCache and mode != MODE_DETERMINISTIC and decisionCacheEnabled() and not fallback:
        _cachePut(key, result)
    return result