# -*- coding: utf-8 -*-
"""HS-14 证据式反思问答与引用校验（evidence_reflect）——单源模块。

与 proactive_recall 的边界（显式调用 vs 主动打扰）：
- 本模块只由显式工具调用（``memory_reflect``）与 REST 端点（``POST /api/v1/memory/reflect``）
  触发，**绝不接入** ``proactive_recall`` 轮询或聊天热路径；
- ``proactive_recall`` 不引用本模块，本模块代码体也不依赖 ``proactive_recall``。

核心纪律：
1. 必须先检索至少一次才可作答（un-retrieved answer → rejected）；
2. 检索层级：standing answer（HS-06）→ consolidated observation（HS-05）→ raw memories；
3. ``based_on`` 只允许引用本轮检索集内 id（编造/外部/跨作用域 id 一律拒绝）；
4. 结构化输出解析（``parseReflectResponse``），证据不足 → ``abstain``（不得强答）；
5. 每次 LLM 调用接 HS-16 统一 LLM 调用账本（``purpose="reflect"``，默认无原文）；
6. trace 记录（metadata-only：question 短哈希、evidence_ids、layers、based_on、rounds），
   并 fail-soft 写入 HS-03 RecallTraceStore；
7. 开关 ``NEUROVA_MEMORY_REFLECT`` 默认 on（显式 0/false/off/no/disabled 关闭）。
"""
from __future__ import annotations

import inspect
import json
import re
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from neurova.core.logger import get_logger

logger = get_logger(__name__)

REFLECT_ENV = "NEUROVA_MEMORY_REFLECT"

#: 有界轮次与证据上限（单源常量）
REFLECT_MAX_ROUNDS = 3
REFLECT_MAX_EVIDENCE = 12
REFLECT_MAX_CITATIONS = 8
REFLECT_EVIDENCE_SNIPPET_CHARS = 240

#: 状态封闭词表
STATUS_ANSWERED = "answered"
STATUS_ABSTAINED = "abstained"
STATUS_REJECTED = "rejected"
STATUS_ERROR = "error"

#: 拒绝/弃答原因封闭词表
REASON_DISABLED = "reflect_disabled"
REASON_MISSING_QUESTION = "missing_question"
REASON_NOT_RETRIEVED = "retrieval_required_before_answer"
REASON_INSUFFICIENT = "insufficient_evidence"
REASON_INVALID_SCHEMA = "invalid_response_schema"
REASON_MISSING_CITATIONS = "missing_citations"
REASON_LLM_FAILED = "llm_call_failed"

#: 检索层级名
LAYER_STANDING = "standing_answer"
LAYER_OBSERVATION = "observation"
LAYER_RAW = "raw_memory"

#: 结构化输出契约（单源说明；模型须返回该 JSON 对象）
REFLECT_RESPONSE_SCHEMA = {
    "type": "object",
    "required": ["answer", "based_on", "abstain"],
    "properties": {
        "answer": {"type": "string"},
        "based_on": {"type": "array", "items": {"type": "string"}},
        "abstain": {"type": "boolean"},
        "reason": {"type": "string"},
        "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
    },
}

_OFF_VALUES = frozenset({"0", "false", "off", "no", "disabled"})

REFLECT_PROMPT = (
    "你是证据式反思问答助手。只能依据下方列出的证据作答，不得引入外部知识或编造引用。\n"
    "只输出 JSON：{{\"answer\": \"…\", \"based_on\": [\"证据 id\", …], \"abstain\": false, "
    "\"confidence\": 0.0-1.0, \"reason\": \"\"}}。\n"
    "规则：\n"
    "1) based_on 只能填写证据行方括号中的 id；\n"
    "2) 证据不足以回答时输出 abstain=true、answer 为空串、based_on 为空数组；\n"
    "3) 禁止编造证据 id。\n"
    "问题：{question}\n证据：\n{evidence}"
)


REFLECT_MAX_OUTPUT_TOKENS = 800


def resolveReflectLlmFn(agent: Any) -> Optional[Callable[[str], str]]:
    """从 agent 解析同步 LLM 回调（chat 优先，generate 走既有 buildSyncLlmFn 单源）。

    无客户端/无可用接口返回 None（调用方维持确定性证据拼接，不阻断）。
    """
    client = getattr(agent, "llm_client", None)
    if client is None:
        return None
    chat = getattr(client, "chat", None)
    if callable(chat):
        def _sync(prompt: str) -> str:
            from neurova.llm.response_text import responseText

            response = chat(
                [{"role": "user", "content": str(prompt or "")}],
                temperature=0.0,
                max_tokens=REFLECT_MAX_OUTPUT_TOKENS,
            )
            if inspect.isawaitable(response):
                from neurova.mem_core import run_async_safely

                response = run_async_safely(response)
            return responseText(response)

        _sync.__name__ = f"reflect_llm:{type(client).__name__}"
        return _sync
    if hasattr(client, "generate"):
        from neurova.cognitive_layers.memory_layer.sleep_induction import buildSyncLlmFn

        return buildSyncLlmFn(client)
    return None


def reflectEnabled() -> bool:
    """HS-14 总开关：默认 on，显式假值关闭。"""
    import os

    raw = os.environ.get(REFLECT_ENV)
    if raw is None:
        return True
    return str(raw).strip().lower() not in _OFF_VALUES


def parseReflectResponse(raw: Any) -> Optional[Dict[str, Any]]:
    """解析反思结构化输出（容忍 ```json 围栏）；畸形或字段不全返回 None。"""
    text = str(raw or "").strip()
    if not text:
        return None
    fence = re.search(r"```(?:json)?\s*(.*?)\s*```", text, re.S)
    payloadText = fence.group(1) if fence else text
    start = payloadText.find("{")
    end = payloadText.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        data = json.loads(payloadText[start : end + 1])
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    if "answer" not in data or not isinstance(data.get("answer"), str):
        return None
    rawBasedOn = data.get("based_on")
    if rawBasedOn is None:
        rawBasedOn = []
    if not isinstance(rawBasedOn, list):
        return None
    basedOn = [str(item).strip() for item in rawBasedOn if str(item or "").strip()]
    abstain = bool(data.get("abstain", False))
    try:
        confidence = float(data.get("confidence", 1.0))
    except (TypeError, ValueError):
        confidence = 1.0
    confidence = max(0.0, min(1.0, confidence))
    return {
        "answer": data["answer"].strip(),
        "based_on": basedOn[:REFLECT_MAX_CITATIONS],
        "abstain": abstain,
        "confidence": confidence,
        "reason": str(data.get("reason") or "").strip(),
    }


def _scopeContext(manager: Any, scopeTuple: Tuple[str, str, str, str]):
    from contextlib import nullcontext

    if manager is not None and callable(getattr(manager, "request_scope", None)):
        return manager.request_scope(neuser_id=scopeTuple[1], user_id=scopeTuple[2])
    return nullcontext()


def _normalizeScope(scope: Any) -> Optional[Tuple[str, str, str, str]]:
    if scope is None:
        return None
    try:
        from neurova.cognitive_layers.memory_layer.entity_normalization import normalizeScope

        return normalizeScope(scope)
    except Exception:  # noqa: BLE001 - 非法作用域 fail-closed
        return None


def _lexicalOverlap(query: str, text: str) -> float:
    """确定性词法重叠（字符二元组覆盖率；零模型调用）。"""
    q = "".join(ch for ch in str(query or "") if ch.strip() and ch not in "，。！？、；：,.!?;:")
    t = "".join(ch for ch in str(text or "") if ch.strip() and ch not in "，。！？、；：,.!?;:")
    if not q or not t:
        return 0.0
    qGrams = {q[i : i + 2] for i in range(max(0, len(q) - 1))} or {q}
    tGrams = {t[i : i + 2] for i in range(max(0, len(t) - 1))} or {t}
    hit = len(qGrams & tGrams)
    return hit / len(qGrams) if qGrams else 0.0


def gatherReflectEvidence(
    manager: Any,
    question: str,
    *,
    scope: Any,
    tags: Optional[List[str]] = None,
    raw_retrieve: Optional[Callable[[str], List[Dict[str, Any]]]] = None,
    max_evidence: int = REFLECT_MAX_EVIDENCE,
) -> Dict[str, Any]:
    """按层级检索证据：standing answer → consolidated observation → raw memories。

    只读当前作用域（fail-closed）；返回 ``{"evidence": [...], "ids": set, "layers": {...}}``。
    """
    empty = {"evidence": [], "ids": set(), "layers": {LAYER_STANDING: 0, LAYER_OBSERVATION: 0, LAYER_RAW: 0}}
    scopeTuple = _normalizeScope(scope)
    if manager is None or scopeTuple is None or not str(question or "").strip():
        return empty
    entries: List[Dict[str, Any]] = []
    ids: Set[str] = set()
    layers = {LAYER_STANDING: 0, LAYER_OBSERVATION: 0, LAYER_RAW: 0}

    with _scopeContext(manager, scopeTuple):
        # 1) standing answer（HS-06）
        try:
            from neurova.cognitive_layers.memory_layer.standing_answers import (
                standingAnswerMemories,
            )

            standingRows = standingAnswerMemories(
                manager, question, chat_scope=scopeTuple[3],
            ) or []
        except Exception as exc:  # noqa: BLE001 - 层故障不阻断其余层
            logger.debug("反思检索：常驻答案层跳过: %s", exc)
            standingRows = []
        for row in standingRows:
            if not isinstance(row, dict):
                continue
            rid = str(row.get("id") or row.get("memory_id") or "").strip()
            content = str(row.get("content") or "").strip()
            if not rid or not content:
                continue
            entries.append({
                "id": rid,
                "content": content[:REFLECT_EVIDENCE_SNIPPET_CHARS],
                "kind": LAYER_STANDING,
                "score": float(row.get("score") or 1.0),
                "metadata": row.get("metadata") or {},
            })
            ids.add(rid)
            layers[LAYER_STANDING] += 1

        # 2) consolidated observation（HS-05 观察态契约视图）
        try:
            from neurova.cognitive_layers.memory_layer.dependency_graph import (
                get_dependency_graph,
            )
            from neurova.cognitive_layers.memory_layer.observation_contract import (
                OBSERVATION_ENTITY_TYPES,
                observationView,
            )

            graph = get_dependency_graph()
            entityList = graph.entitiesInScope(scopeTuple) if graph is not None else []
            scored: List[Tuple[float, Any, Dict[str, Any]]] = []
            for entity in entityList or []:
                if str(getattr(entity, "entity_type", "") or "") not in OBSERVATION_ENTITY_TYPES:
                    continue
                view = observationView(entity)
                if view is None:
                    continue
                meta = getattr(entity, "metadata", None) or {}
                probeText = " ".join([
                    str(getattr(entity, "name", "") or ""),
                    str(view.get("pattern") or ""),
                    str(meta.get("text") or ""),
                ])
                score = _lexicalOverlap(question, probeText)
                if score <= 0.0:
                    continue
                scored.append((score, entity, view))
            scored.sort(key=lambda item: (-item[0], -float(getattr(item[1], "updated_at", 0.0) or 0.0)))
            for score, entity, view in scored[:4]:
                eid = str(view.get("id") or getattr(entity, "id", "") or "").strip()
                content = str(view.get("pattern") or getattr(entity, "name", "") or "").strip()
                if not eid or not content or eid in ids:
                    continue
                entries.append({
                    "id": eid,
                    "content": content[:REFLECT_EVIDENCE_SNIPPET_CHARS],
                    "kind": LAYER_OBSERVATION,
                    "score": round(score, 4),
                    "metadata": {"entityType": view.get("entityType"), "evidenceIds": view.get("evidenceIds") or []},
                })
                ids.add(eid)
                layers[LAYER_OBSERVATION] += 1
        except Exception as exc:  # noqa: BLE001 - 层故障不阻断其余层
            logger.debug("反思检索：观察态层跳过: %s", exc)

        # 3) raw memories（既有经理召回，带作用域）
        rawRows: List[Dict[str, Any]] = []
        try:
            if callable(raw_retrieve):
                rawRows = list(raw_retrieve(question) or [])
            else:
                recallFn = getattr(manager, "recall", None)
                if callable(recallFn):
                    rawRows = list(recallFn(query=question, limit=max_evidence) or [])
        except Exception as exc:  # noqa: BLE001 - 层故障不阻断其余层
            logger.debug("反思检索：原始记忆层跳过: %s", exc)
            rawRows = []
        for row in rawRows:
            if not isinstance(row, dict):
                continue
            rid = str(row.get("id") or row.get("memory_id") or "").strip()
            content = str(row.get("content") or "").strip()
            if not rid or not content or rid in ids:
                continue
            entries.append({
                "id": rid,
                "content": content[:REFLECT_EVIDENCE_SNIPPET_CHARS],
                "kind": LAYER_RAW,
                "score": float(row.get("score") or 0.0),
                "metadata": row.get("metadata") or {},
            })
            ids.add(rid)
            layers[LAYER_RAW] += 1

    bounded = entries[: max(1, int(max_evidence))]
    boundedIds = {e["id"] for e in bounded if e.get("id")}
    return {"evidence": bounded, "ids": boundedIds, "layers": layers}


def _recordReflectLlm(
    *,
    scope: Any,
    llmFn: Any,
    prompt: str,
    reply: str,
    status: str,
    error_kind: str = "",
) -> Optional[Dict[str, Any]]:
    try:
        from neurova.cognitive_layers.memory_layer.llm_request_ledger import (
            PURPOSE_REFLECT,
            recordLlmRequest,
        )

        modelLabel = str(getattr(llmFn, "__name__", "") or "reflect_llm_fn")
        return recordLlmRequest(
            purpose=PURPOSE_REFLECT,
            model=modelLabel,
            status=status,
            error_kind=error_kind,
            prompt=prompt,
            reply=reply,
            scope=scope,
        )
    except Exception as exc:  # noqa: BLE001 - 账本失败不阻断反思
        logger.debug("反思 LLM 账本记录跳过: %s", exc)
        return None


def _rejected(reason: str, *, trace: Optional[Dict[str, Any]] = None, based_on: Optional[List[str]] = None) -> Dict[str, Any]:
    return {
        "status": STATUS_REJECTED,
        "reason": reason,
        "answer": "",
        "based_on": list(based_on or []),
        "confidence": 0.0,
        "trace": dict(trace or {}),
    }


def _abstained(reason: str, *, trace: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return {
        "status": STATUS_ABSTAINED,
        "reason": reason,
        "answer": "",
        "based_on": [],
        "confidence": 0.0,
        "trace": dict(trace or {}),
    }


def synthesizeReflectAnswer(
    manager: Any,
    question: str,
    *,
    scope: Any,
    retrieved_ids: Iterable[str],
    llm_fn: Optional[Callable[[str], str]] = None,
    evidence: Optional[List[Dict[str, Any]]] = None,
    trace: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """基于本轮检索集作答（引用校验 + schema 解析 + abstain）；未检索先答直接拒绝。"""
    if not reflectEnabled():
        return {
            "status": STATUS_ERROR, "reason": REASON_DISABLED,
            "answer": "", "based_on": [], "confidence": 0.0, "trace": dict(trace or {}),
        }
    q = str(question or "").strip()
    if not q:
        return _rejected(REASON_MISSING_QUESTION, trace=trace)
    allowedIds = {str(i).strip() for i in (retrieved_ids or []) if str(i or "").strip()}
    if not allowedIds:
        return _rejected(REASON_NOT_RETRIEVED, trace=trace)

    evidenceList = [
        e for e in (evidence or [])
        if isinstance(e, dict) and str(e.get("id") or "") in allowedIds and str(e.get("content") or "").strip()
    ]
    # HS-24：证据充分性走统一类型化微判决（默认 deterministic 与 bool(evidenceList) 一致）
    from neurova.cognitive_layers.memory_layer.decision_engine import askBool

    hasEvidence = bool(evidenceList)
    sufficiency = askBool(
        "检索证据是否足以回答", scope=scope, default=hasEvidence,
        deterministic=lambda: hasEvidence, llmFn=llm_fn, useCache=False,
    )
    if not evidenceList or not bool(sufficiency.get("value")):
        return _abstained(REASON_INSUFFICIENT, trace=trace)

    traceOut = dict(trace or {})
    traceOut.setdefault("evidence_ids", sorted(allowedIds))

    if llm_fn is not None:
        evidenceText = "\n".join(
            f"- [{e['id']}] ({e.get('kind', 'evidence')}) {e['content']}"
            for e in evidenceList[:REFLECT_MAX_EVIDENCE]
        )
        prompt = REFLECT_PROMPT.format(question=q, evidence=evidenceText)
        try:
            rawText = llm_fn(prompt)
        except Exception as exc:  # noqa: BLE001 - 如实暴露 LLM 失败
            from neurova.cognitive_layers.memory_layer.llm_request_ledger import (
                STATUS_FAILED,
                classifyLlmError,
            )

            _recordReflectLlm(
                scope=scope, llmFn=llm_fn, prompt=prompt, reply="",
                status=STATUS_FAILED, error_kind=classifyLlmError(exc),
            )
            return {
                "status": STATUS_ERROR,
                "reason": f"{REASON_LLM_FAILED}: {type(exc).__name__}",
                "answer": "", "based_on": [], "confidence": 0.0, "trace": traceOut,
            }
        parsed = parseReflectResponse(rawText)
        if parsed is None:
            _recordReflectLlm(
                scope=scope, llmFn=llm_fn, prompt=prompt, reply=str(rawText or ""),
                status="failed", error_kind="parse",
            )
            return _rejected(REASON_INVALID_SCHEMA, trace=traceOut)
        _recordReflectLlm(
            scope=scope, llmFn=llm_fn, prompt=prompt, reply=str(rawText or ""), status="ok",
        )
        if parsed["abstain"]:
            return _abstained(parsed.get("reason") or "model_abstained", trace=traceOut)
        invalid = [bid for bid in parsed["based_on"] if bid not in allowedIds]
        if invalid:
            traceOut["based_on"] = parsed["based_on"]
            return _rejected(f"invalid_citations: {', '.join(invalid)}", trace=traceOut, based_on=parsed["based_on"])
        if not parsed["based_on"]:
            return _rejected(REASON_MISSING_CITATIONS, trace=traceOut)
        traceOut["based_on"] = parsed["based_on"]
        return {
            "status": STATUS_ANSWERED,
            "answer": parsed["answer"],
            "based_on": parsed["based_on"],
            "confidence": parsed["confidence"],
            "reason": parsed["reason"],
            "trace": traceOut,
        }

    # 无 LLM 回调：确定性证据约束汇总（仍要求至少一条带 id 的证据，不编造）
    used = evidenceList[:3]
    basedOn = [str(e["id"]) for e in used][:REFLECT_MAX_CITATIONS]
    if not basedOn:
        return _abstained(REASON_INSUFFICIENT, trace=traceOut)
    answer = "；".join(str(e["content"]) for e in used)
    traceOut["based_on"] = basedOn
    return {
        "status": STATUS_ANSWERED,
        "answer": answer,
        "based_on": basedOn,
        "confidence": 1.0,
        "reason": "",
        "trace": traceOut,
    }


def _persistReflectTrace(scope: Any, question: str, result: Dict[str, Any], trace: Dict[str, Any]) -> Optional[str]:
    """HS-03 联动：metadata-only 写入 RecallTraceStore（fail-soft）。"""
    try:
        from neurova.cognitive_layers.memory_layer.recall_trace_store import (
            getRecallTraceStore,
            queryFingerprint,
            recallTracePersistEnabled,
        )

        if not recallTracePersistEnabled():
            return None
        payload = {
            "kind": "reflect",
            "query_hash": queryFingerprint(question),
            "status": result.get("status"),
            "reason": result.get("reason") or "",
            "trace": {
                "evidence_ids": list(trace.get("evidence_ids") or []),
                "layers": dict(trace.get("layers") or {}),
                "based_on": list(trace.get("based_on") or []),
                "rounds": int(trace.get("rounds") or 1),
            },
        }
        return getRecallTraceStore().record(scope=scope, payload=payload)
    except Exception as exc:  # noqa: BLE001 - trace 落库失败不阻断反思
        logger.debug("反思 trace 持久化跳过: %s", exc)
        return None


def runEvidenceReflect(
    manager: Any,
    question: str,
    *,
    scope: Any,
    llm_fn: Optional[Callable[[str], str]] = None,
    cited_ids: Optional[List[str]] = None,
    tags: Optional[List[str]] = None,
    raw_retrieve: Optional[Callable[[str], List[Dict[str, Any]]]] = None,
    rounds: int = 1,
) -> Dict[str, Any]:
    """完整证据式反思：先检索（必选）→ 引用校验/结构化合成 → trace 记账。"""
    if not reflectEnabled():
        return {
            "status": STATUS_ERROR, "reason": REASON_DISABLED,
            "answer": "", "based_on": [], "confidence": 0.0,
            "trace": {"evidence_ids": [], "layers": {}},
        }
    q = str(question or "").strip()
    if not q:
        return _rejected(REASON_MISSING_QUESTION)
    scopeTuple = _normalizeScope(scope)
    if scopeTuple is None:
        return _rejected("invalid_scope")

    from neurova.cognitive_layers.memory_layer.recall_trace_store import queryFingerprint

    roundsUsed = max(1, min(REFLECT_MAX_ROUNDS, int(rounds or 1)))
    gathered = gatherReflectEvidence(
        manager, q, scope=scopeTuple, tags=tags, raw_retrieve=raw_retrieve,
    )
    evidenceById = {str(e["id"]): e for e in gathered["evidence"]}
    trace: Dict[str, Any] = {
        "question_fingerprint": queryFingerprint(q),
        "evidence_ids": sorted(gathered["ids"]),
        "layers": dict(gathered["layers"]),
        "based_on": [],
        "rounds": roundsUsed,
    }

    # 显式引用声明校验（HTTP/工具调用方传入的 based_on）：必须全在本轮检索集内
    if cited_ids is not None:
        requested = [str(cid).strip() for cid in (cited_ids or []) if str(cid or "").strip()]
        invalid = [cid for cid in requested if cid not in gathered["ids"]]
        if invalid:
            result = _rejected(f"invalid_citations: {', '.join(invalid)}", trace=trace, based_on=requested)
            traceId = _persistReflectTrace(scopeTuple, q, result, trace)
            if traceId:
                result["trace"]["trace_id"] = traceId
            return result
        if not requested:
            result = _abstained(REASON_INSUFFICIENT, trace=trace)
            traceId = _persistReflectTrace(scopeTuple, q, result, trace)
            if traceId:
                result["trace"]["trace_id"] = traceId
            return result
        # 合法引用：用被引用证据拼出受约束答案（无需 LLM，不编造）
        used = [evidenceById[cid] for cid in requested if cid in evidenceById][:REFLECT_MAX_CITATIONS]
        trace["based_on"] = [str(e["id"]) for e in used]
        result = {
            "status": STATUS_ANSWERED,
            "answer": "；".join(str(e["content"]) for e in used),
            "based_on": trace["based_on"],
            "confidence": 1.0,
            "reason": "",
            "trace": trace,
        }
        traceId = _persistReflectTrace(scopeTuple, q, result, trace)
        if traceId:
            result["trace"]["trace_id"] = traceId
        return result

    if not gathered["ids"] or not gathered["evidence"]:
        result = _abstained(REASON_INSUFFICIENT, trace=trace)
        traceId = _persistReflectTrace(scopeTuple, q, result, trace)
        if traceId:
            result["trace"]["trace_id"] = traceId
        return result

    result = synthesizeReflectAnswer(
        manager,
        q,
        scope=scopeTuple,
        retrieved_ids=gathered["ids"],
        llm_fn=llm_fn,
        evidence=gathered["evidence"],
        trace=trace,
    )
    traceId = _persistReflectTrace(scopeTuple, q, result, result.get("trace") or trace)
    if traceId:
        result.setdefault("trace", {})["trace_id"] = traceId
    return result
