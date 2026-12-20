# -*- coding: utf-8 -*-
"""记忆蒸馏回写（2026-11-18 立项，docs/04-plans/2026-11-18-memory-distillation-plan.md）。

对话轮末异步归纳"值得长期记住的事实"，走既有治理链落库：

    LLM 归纳（agent 自身 provider 链，非流式 chat）
      → memory_admission 敏感筛查（enforce 策略下源头跳过）
      → PendingMemoryStore.propose（指纹幂等/墓碑/S16 敏感标记）
      → 人工审阅（pending 审阅面 + S16 转正）
      → memories 表（温度生命周期）

红线：不直写 memories 表；不写任何文件旁路；LLM 失败 fail-soft 不阻断
主对话，连续失败熔断。开关 NEUROVA_MEMORY_DISTILL 默认 sparse，仅对
episodic 轮生效；显式 off 关闭。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from neurova.memory.conflict_merge import (
    MERGE_PROMPT_VERSION,
    adjudicateConflictMerge,
    mergeEnabled,
    normalizeWorkType,
)
from neurova.memory.event_time import (
    DISTILL_OUTPUT_FIELDS,
    EVENT_TIME_FIELDS,
    evaluateDistillQuality,
)
from neurova.memory.pending_memory import PENDING_SCOPE_KEYS, get_pending_memory_store
from neurova.memory_admission import currentAdmissionPolicy, screenMemoryContent

logger = logging.getLogger(__name__)

#: 灰度开关：默认 sparse（仅 episodic 轮；显式 off 关闭）
DISTILL_ENV = "NEUROVA_MEMORY_DISTILL"
DISTILL_PROMPT_VERSION = "distill-v3"

#: 单次归纳的 LLM 超时（秒）
_LLM_TIMEOUT_S = 30.0
#: 单轮候选上限（洪水防护）
_MAX_CANDIDATES = 8
#: 取材窗口 token 上限（唯一成本口径；字符只用于最短价值判断）
_WINDOW_TOKENS = 6000
#: 单次输出 token 上限
_MAX_OUTPUT_TOKENS = 1200
#: 窗口最小长度：过短对话无蒸馏价值，省一次 LLM 调用
_MIN_WINDOW_CHARS = 24
#: 连续失败熔断阈值（同 agent）
_BREAKER_LIMIT = 3
#: 熔断冷却（秒）：超过后自动半开重试
_BREAKER_COOLDOWN_S = 300.0
#: full 档单候选重写的输出上限
_REWRITE_MAX_TOKENS = 200

# ── HS-25 scan 任务感知切块 / mini-batch / 嵌入合并（默认 off 实验模式）──
SCAN_MINI_BATCH_PIECES = 3
SCAN_DOC_TOKEN_BUDGET = 60000
SCAN_DOC_TOKEN_BUDGET_ENV = "NEUROVA_DISTILL_SCAN_TOKEN_BUDGET"
SCAN_OUTLINE_MAX_TOKENS = 1200
SCAN_EMBEDDING_COALESCE_THRESHOLD = 0.97
SCAN_EMBEDDING_BATCH_SIZE = 64
_ENGINE_UNSET = object()

#: 指代/指示词（自包含检查；第三人称代词排除"其他/其它"）
_DEICTIC_TERMS = (
    "这个", "那个", "上述", "前者", "后者", "这里", "那里",
    "该方案", "该事项", "该项目", "该文件", "该用户",
    "其内容", "其方案", "其项目",
)
_PERSON_PRONOUN_RE = re.compile(r"(?<!其)[他她它]")
#: 时间指示词：event_time 为空时不可用（否则记忆脱离对话后没有时间锚点）
_TIME_DEICTIC_TERMS = (
    "昨天", "今天", "刚才", "上周", "上月", "今年", "去年", "前几天", "最近",
)
#: 原始对话前缀（不是反思句）
_RAW_PREFIXES = ("用户:", "用户：", "助手:", "助手：")

_lock = threading.Lock()
_failureCounts: Dict[str, int] = {}
_lastFailureAt: Dict[str, float] = {}
_counters: Dict[str, int] = {
    "turns": 0,
    "llmFailures": 0,
    "candidates": 0,
    "submitted": 0,
    "skippedSensitive": 0,
    "duplicates": 0,
    "breakerOpens": 0,
    "selfContained": 0,
    "flagged": 0,
    "rewritten": 0,
    "rewriteFailed": 0,
    "merged": 0,
    "mergeSkipped": 0,
    "mergeCalls": 0,
    "qualityDropped": 0,
    "qualityDowngraded": 0,
    "eventTimeApplied": 0,
    "eventTimeRejected": 0,
}


def distillMode() -> str:
    """三档门控（W1）：默认 sparse；显式 off 关闭；full 使用全额预算。"""
    import os

    raw = os.environ.get(DISTILL_ENV, "sparse").strip().lower()
    if raw in ("1", "sparse"):
        return "sparse"
    if raw == "full":
        return "full"
    return "off"


def distillEnabled() -> bool:
    """灰度开关（向后兼容读数）：任何非 off 档视为启用。"""
    return distillMode() != "off"


def distillScanEnabled() -> bool:
    """HS-25 scan 切块开关（与 document_pipeline 同一事实源，默认 off）。"""
    from neurova.knowledge.document_pipeline import scanChunkingEnabled

    return scanChunkingEnabled()


def _scanDocTokenBudget() -> int:
    import os

    raw = str(os.environ.get(SCAN_DOC_TOKEN_BUDGET_ENV, "") or "").strip()
    if raw:
        try:
            value = int(raw)
            if value > 0:
                return value
        except ValueError:
            logger.warning("非法 %s=%r，回落默认 %d", SCAN_DOC_TOKEN_BUDGET_ENV, raw, SCAN_DOC_TOKEN_BUDGET)
    return SCAN_DOC_TOKEN_BUDGET


def _estimateTokens(text: Any) -> int:
    try:
        from neurova.context.token_estimator import estimate_tokens

        return max(1, int(estimate_tokens(str(text or ""))))
    except Exception as exc:  # noqa: BLE001 - 估算器缺席时按字符近似
        logger.debug("scan token 估算回退字符近似: %s", exc)
        return max(1, len(str(text or "")) // 4)


def _extractLlmPayload(response: Any) -> Tuple[str, Any]:
    """从 LLM 响应形态提取 (文本, usage)，与 _distillWindow 口径一致。"""
    payload = response.get("response") if isinstance(response, dict) else response
    if isinstance(payload, dict):
        return str(payload.get("content") or ""), payload.get("usage") or {}
    if isinstance(payload, str):
        usage = response.get("usage") if isinstance(response, dict) else {}
        return payload, usage or {}
    return str(getattr(payload, "content", "") or ""), getattr(payload, "usage", None) or {}


class EmbeddingCandidateCoalescer:
    """文档候选嵌入合并器：唯一文本一次批量编码 + 近重复候选合并（默认仅在 scan 模式）。

    - 复用既有 embedding 引擎（get_embedding_engine，支持 ONNX/远程通道，不新增依赖）；
    - 同一文档内跨 mini-batch 缓存文本向量，重复文本不重复编码；
    - 向量余弦 ≥ SCAN_EMBEDDING_COALESCE_THRESHOLD 或归一化文本相同 → 合并候选（实体并集）；
    - 引擎不可用/编码失败诚实记 stats（status=unavailable/failed）并原样放行候选，不阻断抽取。
    """

    def __init__(
        self,
        engine: Any = _ENGINE_UNSET,
        *,
        threshold: float = SCAN_EMBEDDING_COALESCE_THRESHOLD,
        batchSize: int = SCAN_EMBEDDING_BATCH_SIZE,
    ) -> None:
        self._engine = engine
        self._threshold = float(threshold)
        self._batchSize = max(1, int(batchSize))
        self._cache: Dict[str, Optional[List[float]]] = {}
        self._stats: Dict[str, Any] = {
            "status": "not_run",
            "runs": 0,
            "encodeCalls": 0,
            "uniqueTexts": 0,
            "coalesced": 0,
            "errors": [],
        }

    def stats(self) -> Dict[str, Any]:
        return {
            **self._stats,
            "errors": list(self._stats.get("errors") or []),
        }

    def _resolveEngine(self) -> Any:
        if self._engine is not _ENGINE_UNSET:
            return self._engine
        try:
            from neurova.embedding import get_embedding_engine

            self._engine = get_embedding_engine()
        except Exception as exc:  # noqa: BLE001 - 引擎工厂失败按不可用暴露
            self._engine = None
            self._stats["errors"].append(f"engine:{type(exc).__name__}")
            logger.warning("scan 嵌入合并：embedding 引擎不可用: %s", exc)
        return self._engine

    def _encodeNew(self, texts: List[str]) -> None:
        pending = [text for text in texts if text not in self._cache]
        if not pending:
            return
        engine = self._resolveEngine()
        if engine is None:
            return
        uniqueNew = list(dict.fromkeys(pending))
        try:
            vectors: List[Any] = []
            for start in range(0, len(uniqueNew), self._batchSize):
                batchTexts = uniqueNew[start:start + self._batchSize]
                self._stats["encodeCalls"] += 1
                if hasattr(engine, "encode_batch"):
                    batch = engine.encode_batch(batchTexts)
                    rows = getattr(batch, "vectors", batch)
                    if not isinstance(rows, list):
                        rows = [engine.encode(t) for t in batchTexts]
                else:
                    rows = [engine.encode(t) for t in batchTexts]
                if len(rows) != len(batchTexts):
                    raise ValueError(
                        f"embedding 条数不齐: {len(rows)} != {len(batchTexts)}"
                    )
                vectors.extend(rows)
            for text, vector in zip(uniqueNew, vectors):
                self._cache[text] = list(vector) if vector is not None else None
                self._stats["uniqueTexts"] += 1
            self._stats["status"] = "ok"
        except Exception as exc:  # noqa: BLE001 - 嵌入失败不阻断抽取，如实入 stats
            self._stats["status"] = "failed"
            self._stats["errors"].append(f"encode:{type(exc).__name__}:{str(exc)[:120]}")
            logger.warning("scan 嵌入合并编码失败（候选原样放行）: %s", exc)
            for text in uniqueNew:
                self._cache.setdefault(text, None)

    def coalesce(self, candidates: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        self._stats["runs"] += 1
        if not candidates:
            return candidates
        texts = [str(candidate.get("content") or "") for candidate in candidates]
        self._encodeNew(texts)
        engine = self._resolveEngine()
        if engine is None:
            self._stats["status"] = "unavailable"
            return candidates

        from neurova.core.content_identity import normalized_key
        from neurova.core.vector_math import cosineSimilarity, isZeroVector

        kept: List[Dict[str, Any]] = []
        keptVectors: List[Optional[List[float]]] = []
        keptKeys: List[str] = []
        for candidate, text in zip(candidates, texts):
            vector = self._cache.get(text)
            if vector is not None and isZeroVector(vector):
                vector = None
            key = normalized_key(text)
            merged = False
            for index, existingKey in enumerate(keptKeys):
                if key and key == existingKey:
                    merged = True
                else:
                    existingVector = keptVectors[index]
                    if (
                        vector is not None and existingVector is not None
                        and cosineSimilarity(vector, existingVector) >= self._threshold
                    ):
                        merged = True
                if merged:
                    target = kept[index]
                    existingEntities = list(target.get("entities") or [])
                    for entity in candidate.get("entities") or []:
                        name = str(entity or "").strip()
                        if name and name not in existingEntities:
                            existingEntities.append(name[:200])
                    target["entities"] = existingEntities
                    self._stats["coalesced"] += 1
                    break
            if merged:
                continue
            kept.append(candidate)
            keptVectors.append(vector)
            keptKeys.append(key)
        return kept


async def _runScanOutline(
    agent: Any, llm: Any, turns: List[Dict[str, Any]], scope: tuple, budget: Dict[str, int],
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """HS-25 outline 阶段：一次 LLM 读每轮摘要定任务边界；预算不足/失败诚实回落确定性。"""
    from neurova.knowledge.document_pipeline import (
        buildScanOutlinePrompt,
        defaultScanOutline,
        parseScanOutlineResponse,
    )
    from neurova.cognitive_layers.memory_layer.llm_request_ledger import (
        PURPOSE_DISTILL,
        STATUS_FAILED,
        STATUS_OK,
        classifyLlmError,
        recordLlmRequest,
    )

    prompt = buildScanOutlinePrompt(turns)
    estimate = _estimateTokens(prompt)
    if estimate > budget.get("remaining", 0):
        return defaultScanOutline(turns), {
            "source": "budget_skipped",
            "calls": 0,
            "estimated_tokens": 0,
            "reason": "budget_exhausted",
        }
    budget["remaining"] = budget.get("remaining", 0) - estimate
    budget["used"] = budget.get("used", 0) + estimate
    modelLabel = _llmModelLabel(llm)
    t0 = time.monotonic()
    try:
        response = await asyncio.wait_for(
            llm.chat(
                [{"role": "user", "content": prompt}],
                temperature=0.0, max_tokens=SCAN_OUTLINE_MAX_TOKENS,
            ),
            timeout=_LLM_TIMEOUT_S,
        )
        if isinstance(response, dict) and not response.get("success", True):
            raise RuntimeError(str(response.get("error") or "outline llm error envelope"))
        text, usage = _extractLlmPayload(response)
        if text.startswith("[LLM Error]"):
            raise RuntimeError(text[:200])
    except Exception as exc:  # noqa: BLE001 - outline 失败回落确定性切块，统计如实暴露
        recordLlmRequest(
            purpose=PURPOSE_DISTILL, model=modelLabel,
            tokens_in=estimate, latency_ms=(time.monotonic() - t0) * 1000.0,
            status=STATUS_FAILED, error_kind=classifyLlmError(exc),
            prompt=prompt, scope=scope,
        )
        logger.warning("scan outline 失败（回落确定性切块）: %s", exc)
        return defaultScanOutline(turns), {
            "source": "deterministic_fallback",
            "calls": 1,
            "estimated_tokens": estimate,
            "reason": f"{type(exc).__name__}",
        }
    latencyMs = (time.monotonic() - t0) * 1000.0
    tin, tout = _usageTokenPair(usage)
    recordLlmRequest(
        purpose=PURPOSE_DISTILL, model=modelLabel,
        tokens_in=tin or estimate, tokens_out=tout, latency_ms=latencyMs,
        status=STATUS_OK, prompt=prompt, reply=text, scope=scope,
    )
    try:
        outline = parseScanOutlineResponse(text, turns)
    except ValueError as exc:
        logger.warning("scan outline 输出畸形（回落确定性切块）: %s", exc)
        return defaultScanOutline(turns), {
            "source": "deterministic_fallback",
            "calls": 1,
            "estimated_tokens": estimate,
            "reason": "invalid_outline",
        }
    return outline, {
        "source": "llm",
        "calls": 1,
        "estimated_tokens": estimate,
        "reason": "",
    }


async def _distillScanDocument(
    agent: Any, document: Any, *, scope: tuple, source_id: str = "",
) -> Optional[Dict[str, Any]]:
    """HS-25 文档 scan 抽取：outline → mini-batch 逐批抽取 → 候选嵌入合并。

    仅在 scan 开关打开且输入是对话文本时接管；否则返回 None 走旧固定切块路径。
    """
    if not distillScanEnabled():
        return None
    from neurova.knowledge import document_pipeline as _dp

    content = str(getattr(document, "content", "") or "")
    if not content or not _dp.isConversationText(content):
        return None
    turns = _dp.splitConversationTurns(content)
    llm = getattr(agent, "llm_client", None)
    if llm is None or not hasattr(llm, "chat"):
        return None
    agent_id = _agentId(agent)
    if _breakerOpen(agent_id):
        return None
    budgetLimit = _scanDocTokenBudget()
    budget = {"limit": budgetLimit, "remaining": budgetLimit, "used": 0}
    outline, outlineInfo = await _runScanOutline(agent, llm, turns, scope, budget)
    pieces = _dp.buildScanPieces(content, outline, turns=turns)
    if not pieces:
        return None

    coalescer = EmbeddingCandidateCoalescer()
    totals: Dict[str, Any] = {
        "candidates": 0, "submitted": 0, "skipped_sensitive": 0, "duplicates": 0,
    }
    llmCalls = 0
    batches = 0
    estimatedTokens = int(outlineInfo.get("estimated_tokens") or 0)
    budgetExhausted = False
    skippedBudgetPieces = 0
    _bump("turns")
    _recordMetric("turn")
    for start in range(0, len(pieces), SCAN_MINI_BATCH_PIECES):
        batch = pieces[start:start + SCAN_MINI_BATCH_PIECES]
        window = "\n\n".join(str(piece.get("content") or "") for piece in batch)
        promptEstimate = _estimateTokens(_buildPrompt(window))
        if promptEstimate > budget["remaining"]:
            budgetExhausted = True
            skippedBudgetPieces += len(batch)
            break
        budget["remaining"] -= promptEstimate
        budget["used"] += promptEstimate
        estimatedTokens += promptEstimate
        previous = pieces[start - 1] if start > 0 else None
        followingIndex = start + len(batch)
        following = pieces[followingIndex] if followingIndex < len(pieces) else None
        batchSummary = "；".join(
            str(piece.get("summary") or "").strip() for piece in batch
        )[:200]
        result = await _distillWindow(
            agent, window,
            source_sentence=batchSummary,
            scope=scope,
            session_id=source_id or str(getattr(document, "doc_id", "") or ""),
            context_before=str(previous.get("content") or "")[-300:] if previous else "",
            context_after=str(following.get("content") or "")[:300] if following else "",
            windowTokenBudget=_estimateTokens(window),
            candidateCoalescer=coalescer.coalesce,
        )
        batches += 1
        if "usage" in result or "candidates" in result:
            llmCalls += 1
        for key in totals:
            totals[key] += int(result.get(key) or 0)
    totals["agent_id"] = agent_id
    totals.update({
        "scan": True,
        "chunk_mode": "scan",
        "turns": len(turns),
        "pieces": len(pieces),
        "batches": batches,
        "outline_source": str(outlineInfo.get("source") or "deterministic_fallback"),
        "outline_calls": int(outlineInfo.get("calls") or 0),
        "llm_calls": llmCalls,
        "estimated_tokens": estimatedTokens,
        "doc_token_budget": budgetLimit,
        "budget_exhausted": budgetExhausted,
        "skipped_budget_pieces": skippedBudgetPieces,
        "embedding": coalescer.stats(),
    })
    return totals


def _windowTokens() -> int:
    """取材窗口 token 上限（sparse 减半）。"""
    if distillMode() == "sparse":
        return _WINDOW_TOKENS // 2
    return _WINDOW_TOKENS


def _maxOutputTokens() -> int:
    if distillMode() == "sparse":
        return _MAX_OUTPUT_TOKENS // 2
    return _MAX_OUTPUT_TOKENS


def _maxCandidates() -> int:
    """单轮候选上限（sparse 减半）。"""
    if distillMode() == "sparse":
        return _MAX_CANDIDATES // 2
    return _MAX_CANDIDATES


def distillCounters() -> dict:
    """进程内蒸馏计数快照（D4 观测面数据源）。"""
    with _lock:
        return dict(_counters)


def resetDistillerBreaker(agent_id: str) -> None:
    """复位某 agent 的连续失败计数（测试与运维用）。"""
    with _lock:
        _failureCounts.pop(str(agent_id or "default"), None)
        _lastFailureAt.pop(str(agent_id or "default"), None)


def _bump(name: str) -> None:
    with _lock:
        _counters[name] = _counters.get(name, 0) + 1


def _recordMetric(outcome: str) -> None:
    """D4 观测面：蒸馏结果进既有 /metrics 指标读面（fail-soft）。"""
    try:
        from neurova.core.metrics import get_metrics

        get_metrics().record_memory_distill(outcome)
    except Exception:  # noqa: BLE001 - 观测失败不影响主流程
        pass


def _agentId(agent: Any) -> str:
    config = getattr(agent, "config", None)
    return str(getattr(config, "agent_id", "") or "default")


def _breakerOpen(agent_id: str) -> bool:
    with _lock:
        count = _failureCounts.get(agent_id, 0)
        if count < _BREAKER_LIMIT:
            return False
        last = _lastFailureAt.get(agent_id, 0.0)
        if time.time() - last >= _BREAKER_COOLDOWN_S:
            # 冷却过半开：给一次重试机会，失败会立刻重新计满
            _failureCounts[agent_id] = _BREAKER_LIMIT - 1
            return False
        return True


def _noteFailure(agent_id: str, message: str) -> Dict[str, Any]:
    opened = False
    with _lock:
        count = _failureCounts.get(agent_id, 0) + 1
        _failureCounts[agent_id] = count
        _lastFailureAt[agent_id] = time.time()
        if count == _BREAKER_LIMIT:
            _counters["breakerOpens"] = _counters.get("breakerOpens", 0) + 1
            opened = True
    _bump("llmFailures")
    _recordMetric("failed")
    if opened:
        logger.warning(
            "记忆蒸馏连续失败 %d 次，已熔断 %s（冷却 %.0fs）：%s",
            count, agent_id, _BREAKER_COOLDOWN_S, message)
    else:
        logger.warning("记忆蒸馏失败（%s）：%s", agent_id, message)
    return {"error": message, "agent_id": agent_id, "failures": count}


def _noteSuccess(agent_id: str) -> None:
    with _lock:
        _failureCounts.pop(agent_id, None)
        _lastFailureAt.pop(agent_id, None)


def _buildWindow(user_input: str, reply: str) -> str:
    parts = []
    if str(user_input or "").strip():
        parts.append(f"用户：{str(user_input).strip()}")
    if str(reply or "").strip():
        parts.append(f"助手：{str(reply).strip()}")
    return "\n".join(parts).strip()


def _fitWindowTokens(window: str, budgetTokens: Optional[int] = None) -> str:
    from neurova.context.token_estimator import estimate_tokens

    budget = _windowTokens() if budgetTokens is None else max(1, int(budgetTokens))
    if estimate_tokens(window) <= budget:
        return window
    low, high = 0, len(window)
    while low < high:
        mid = (low + high + 1) // 2
        if estimate_tokens(window[:mid]) <= budget:
            low = mid
        else:
            high = mid - 1
    return window[:low]


def _buildPrompt(window: str) -> str:
    return (
        "你是记忆蒸馏器。从下面的对话片段提炼\"值得长期记住的事实\""
        "（用户偏好、约束、项目背景、明确结论）。\n"
        "只输出 JSON 数组，每项形如 "
        '{"content": "事实一句话", "category": "preference|constraint|project|fact", '
        '"memory_type": "semantic", "subtype": "", '
        '"speaker": "user|assistant|third_party", "confidence": 0.9, '
        '"eventTime": {"occurredAt": "", "start": "", "end": "", "confidence": 0.0}, '
        '"event_time": "", "entities": ["实体名称"]}。'
        "subtype 可选：遇到工作协作记忆时填 work_fact/work_task/work_method/work_artifact"
        "（分别表示项目事实/任务/方法/资产），普通对话留空串；"
        "后端会把 work_* 归一到现有 memory_type/category 闭集。\n"
        "写入质量六维硬规则：\n"
        "1. 必然性：只提炼有长期记忆价值的事实/偏好/约束/明确结论，寒暄客套与一次性废话不要提炼；\n"
        "2. 选择性：对话里没有值得长期记住的内容时必须输出 []，不得硬凑低价值条目；\n"
        "3. 归属说话人：每条用 speaker 标明事实归属（user=用户自述、assistant=助手建议或回复、"
        "third_party=第三方）；不得把助手的建议或推测归成用户偏好；\n"
        "4. 不要编造日期：eventTime 只在对话出现明确日期/时间锚点时填写"
        "（occurredAt/start/end 为 ISO-8601，confidence∈[0,1]），"
        "无日期或仅模糊词（如最近/改天/前几天）时 occurredAt/start/end 留空串且 confidence 填 0.0；"
        "旧字段 event_time 仅在 occurredAt 高置信时同步填写，否则留空串；\n"
        "5. 原语言：content 必须保持与源对话一致的原语言，不得擅自翻译成其他语言；\n"
        "6. 置信度：每条用 confidence∈[0,1] 诚实标注事实置信度，猜测/含糊内容给低分。\n"
        "entities 只列事实中明确出现的人物、组织、地点或项目，没有就给 []。"
        "content 必须是自包含事实句：不得使用代词/指示词（他/她/它/这个/那个/"
        "上述/前者/后者等），主体实体名必须出现在 content 中，脱离这段对话也能"
        "独立理解。"
        "不要泛化、不要编造、不要包含密钥密码等敏感凭据；"
        "没有值得记的就输出 []。\n\n"
        f"对话片段：\n{window}"
    )


def _parseCandidates(text: str) -> List[Dict[str, Any]]:
    """从 LLM 输出解析候选数组（取首个 '[' 到末个 ']'，容错围栏文本）。"""
    start = text.find("[")
    end = text.rfind("]")
    if start == -1 or end <= start:
        raise ValueError("蒸馏输出不含 JSON 数组")
    data = json.loads(text[start:end + 1])
    if not isinstance(data, list):
        raise ValueError("蒸馏输出不是 JSON 数组")
    out: List[Dict[str, Any]] = []
    for item in data[:_maxCandidates()]:
        if not isinstance(item, dict):
            continue
        content = str(item.get("content") or "").strip()
        if not content:
            continue
        rawEntities = item.get("entities") or []
        if isinstance(rawEntities, str):
            rawEntities = [rawEntities]
        entities = []
        if isinstance(rawEntities, list):
            for entity in rawEntities:
                name = str(entity or "").strip()
                if name and name not in entities:
                    entities.append(name[:200])
        rawEventTime = item.get("eventTime")
        eventTimeDict = dict(rawEventTime) if isinstance(rawEventTime, dict) else None
        parsedItem: Dict[str, Any] = {
            "content": content,
            "category": str(item.get("category") or "").strip() or "fact",
            "memory_type": str(item.get("memory_type") or "").strip() or "semantic",
            "subtype": str(item.get("subtype") or "").strip().lower(),
            # W1/HS-10：结构化事件时间与旧 event_time 兼容；缺省空串=诚实「没提」
            "event_time": str(item.get("event_time") or "").strip(),
            "eventTime": eventTimeDict,
            "speaker": str(item.get("speaker") or "").strip().lower(),
            "confidence": item.get("confidence"),
            "entities": entities[:16],
        }
        out.append(parsedItem)
    # P0-3：work_* 类型映射回既有 memory_type/category 闭集（原类型保留在 subtype）
    for candidate in out:
        baseType, baseCategory, subtype = normalizeWorkType(
            candidate.get("memory_type"), candidate.get("category"),
            candidate.get("subtype"),
        )
        candidate["memory_type"] = baseType
        candidate["category"] = baseCategory
        candidate["subtype"] = subtype
    return out


def _responseText(response: Any) -> str:
    """LLM 响应归一为文本（单源：``neurova.llm.response_text.responseText``）。"""
    from neurova.llm.response_text import responseText

    return responseText(response)


def _isSelfContained(content: str, entities, event_time: str = "") -> bool:
    """候选是否脱离源对话仍可独立理解（M1 写入侧契约）。"""
    text = str(content or "").strip()
    if not text:
        return False
    if text.startswith(_RAW_PREFIXES):
        return False
    if _PERSON_PRONOUN_RE.search(text):
        return False
    if any(term in text for term in _DEICTIC_TERMS):
        return False
    entityNames = [str(item).strip() for item in (entities or []) if str(item).strip()]
    if entityNames and not any(name in text for name in entityNames):
        return False
    if not str(event_time or "").strip() and any(
        term in text for term in _TIME_DEICTIC_TERMS
    ):
        return False
    return True


def _llmModelLabel(llm: Any) -> str:
    for attr in ("model", "model_name"):
        val = getattr(llm, attr, None)
        if isinstance(val, str) and val.strip():
            return val.strip()
    cfg = getattr(llm, "config", None)
    if cfg is not None:
        val = getattr(cfg, "model", None) or getattr(cfg, "llm_model", None)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return type(llm).__name__


def _usageTokenPair(usage: Any) -> tuple:
    if not isinstance(usage, dict):
        return 0, 0
    tin = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    tout = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    return tin, tout


async def _rewriteSelfContained(llm: Any, candidate: Dict[str, Any], *, scope: Any = None) -> str:
    """full 档：一次有界重写；不能改写返回空串（调用方保留原文）。"""
    import time as _time

    from neurova.cognitive_layers.memory_layer.llm_request_ledger import (
        STATUS_FAILED,
        STATUS_OK,
        PURPOSE_DISTILL_REWRITE,
        classifyLlmError,
        recordLlmRequest,
    )

    entities = candidate.get("entities") or []
    entityText = "、".join(str(item) for item in entities) or "（无）"
    prompt = (
        "把下面这条记忆改写成自包含事实句：保留全部实体名，不得新增对话中没有的"
        "信息，不得使用代词/指示词（他/她/它/这个/那个/上述等）；不能改写就输出"
        "空串。只输出改写后的句子，不要解释。\n"
        f"实体：{entityText}\n原句：{candidate.get('content', '')}"
    )
    t0 = _time.monotonic()
    try:
        response = await asyncio.wait_for(
            llm.chat(
                [{"role": "user", "content": prompt}],
                temperature=0.0,
                max_tokens=_REWRITE_MAX_TOKENS,
            ),
            timeout=_LLM_TIMEOUT_S,
        )
    except Exception as exc:  # noqa: BLE001 - 重写失败保留原文
        recordLlmRequest(
            purpose=PURPOSE_DISTILL_REWRITE,
            model=_llmModelLabel(llm),
            latency_ms=(_time.monotonic() - t0) * 1000.0,
            status=STATUS_FAILED,
            error_kind=classifyLlmError(exc),
            prompt=prompt,
            scope=scope,
        )
        return ""
    replyText = _responseText(response).strip().strip('"').strip("'").strip()
    recordLlmRequest(
        purpose=PURPOSE_DISTILL_REWRITE,
        model=_llmModelLabel(llm),
        latency_ms=(_time.monotonic() - t0) * 1000.0,
        status=STATUS_OK,
        prompt=prompt,
        reply=replyText,
        scope=scope,
    )
    return replyText


async def _applySelfContainment(
    llm: Any, candidates: List[Dict[str, str]], mode: str, *, scope: Any = None,
) -> List[Dict[str, str]]:
    """M1：sparse 只标记；full 对失败候选做一次有界重写。

    敏感内容先过 admission 判定，不送重写（交给既有 pending/redact 链）。
    """
    out: List[Dict[str, str]] = []
    for candidate in candidates:
        content = str(candidate.get("content") or "")
        entities = candidate.get("entities") or []
        eventTime = str(candidate.get("event_time") or "")
        if _isSelfContained(content, entities, eventTime):
            _bump("selfContained")
            out.append(candidate)
            continue
        _bump("flagged")
        if mode != "full" or screenMemoryContent(content) is not None:
            out.append(candidate)
            continue
        rewritten = await _rewriteSelfContained(llm, candidate, scope=scope)
        if rewritten and _isSelfContained(rewritten, entities, eventTime):
            candidate = {**candidate, "content": rewritten}
            _bump("rewritten")
        else:
            _bump("rewriteFailed")
        out.append(candidate)
    return out


def _agentScope(agent: Any, metadata: Optional[Dict[str, Any]] = None, session_id: str = "") -> tuple:
    from neurova.collaboration.memory_scope import scope_tag_for_turn, turnScopeContext
    from neurova.core.identity_context import get_request_user_id

    config = getattr(agent, "config", None)
    manager = getattr(agent, "memory_manager", None)
    if manager is not None and callable(getattr(manager, "memoryScope", None)):
        neuser_id, user_id = manager.memoryScope()
    else:
        neuser_id = getattr(config, "neuser_id", "")
        user_id = getattr(config, "user_id", "")
    chatScope = (
        scope_tag_for_turn(**turnScopeContext(metadata, session_id))
        if metadata is not None
        else str(getattr(config, "chat_scope", "") or "direct")
    )
    return (
        _agentId(agent),
        str(neuser_id or "default"),
        str(get_request_user_id() or user_id or "default"),
        chatScope,
    )


async def _distillWindow(
    agent: Any, window: str, *, source_sentence: str, scope: tuple, session_id: str = "",
    memory_type: str = "episodic",
    context_before: str = "",
    context_after: str = "",
    windowTokenBudget: Optional[int] = None,
    candidateCoalescer: Optional[Callable[[List[Dict[str, Any]]], List[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    agent_id = _agentId(agent)
    if _breakerOpen(agent_id):
        return {"skipped": "breaker", "agent_id": agent_id}
    mode = distillMode()
    if mode == "sparse" and str(memory_type or "episodic").lower() != "episodic":
        return {"skipped": "non_episodic", "agent_id": agent_id, "mode": mode}
    window = _fitWindowTokens(window, budgetTokens=windowTokenBudget)
    if len(window) < _MIN_WINDOW_CHARS:
        return {"skipped": "window_too_short", "agent_id": agent_id, "mode": mode}
    llm = getattr(agent, "llm_client", None)
    if llm is None or not hasattr(llm, "chat"):
        return {"skipped": "no_llm", "agent_id": agent_id}

    from neurova.context.token_estimator import estimate_tokens

    import time as _time

    from neurova.cognitive_layers.memory_layer.llm_request_ledger import (
        PURPOSE_DISTILL,
        STATUS_FAILED,
        STATUS_OK,
        classifyLlmError,
        recordLlmRequest,
    )

    inputTokens = estimate_tokens(window)
    _bump("turns")
    _recordMetric("turn")
    extractPrompt = _buildPrompt(window)
    modelLabel = _llmModelLabel(llm)
    t0 = _time.monotonic()
    try:
        response = await asyncio.wait_for(
            llm.chat(
                [{"role": "user", "content": extractPrompt}],
                temperature=0.0, max_tokens=_maxOutputTokens(),
            ),
            timeout=_LLM_TIMEOUT_S,
        )
    except Exception as exc:  # noqa: BLE001 - 超时/网络/客户端异常统一 fail-soft
        recordLlmRequest(
            purpose=PURPOSE_DISTILL, model=modelLabel,
            tokens_in=inputTokens, latency_ms=(_time.monotonic() - t0) * 1000.0,
            status=STATUS_FAILED, error_kind=classifyLlmError(exc),
            prompt=extractPrompt, scope=scope,
        )
        return _noteFailure(agent_id, f"llm timeout/error: {exc}")
    latencyMs = (_time.monotonic() - t0) * 1000.0
    if isinstance(response, dict) and not response.get("success", True):
        recordLlmRequest(
            purpose=PURPOSE_DISTILL, model=modelLabel,
            tokens_in=inputTokens, latency_ms=latencyMs,
            status=STATUS_FAILED, error_kind="provider",
            prompt=extractPrompt, scope=scope,
        )
        return _noteFailure(agent_id, f"llm error envelope: {str(response.get('error') or '')[:200]}")
    payload = response.get("response") if isinstance(response, dict) else response
    if isinstance(payload, dict):
        text = str(payload.get("content") or "")
        usage = payload.get("usage") or {}
    elif isinstance(payload, str):
        text = payload
        usage = response.get("usage") or {} if isinstance(response, dict) else {}
    else:
        text = str(getattr(payload, "content", "") or "")
        usage = getattr(payload, "usage", None) or {}
    tin, tout = _usageTokenPair(usage)
    if text.startswith("[LLM Error]"):
        recordLlmRequest(
            purpose=PURPOSE_DISTILL, model=modelLabel,
            tokens_in=tin or inputTokens, tokens_out=tout, latency_ms=latencyMs,
            status=STATUS_FAILED, error_kind="provider",
            prompt=extractPrompt, reply=text, scope=scope,
        )
        return _noteFailure(agent_id, f"llm error envelope: {text[:200]}")
    try:
        candidates = _parseCandidates(text)
    except Exception as exc:  # noqa: BLE001 - 坏输出按失败计
        recordLlmRequest(
            purpose=PURPOSE_DISTILL, model=modelLabel,
            tokens_in=tin or inputTokens, tokens_out=tout, latency_ms=latencyMs,
            status=STATUS_FAILED, error_kind=classifyLlmError(exc),
            prompt=extractPrompt, reply=text, scope=scope,
        )
        return _noteFailure(agent_id, f"parse: {exc}")
    recordLlmRequest(
        purpose=PURPOSE_DISTILL, model=modelLabel,
        tokens_in=tin or inputTokens, tokens_out=tout, latency_ms=latencyMs,
        status=STATUS_OK, prompt=extractPrompt, reply=text, scope=scope,
    )

    # HS-10：写入质量六维校验与结构化事件时间门控（先于冲突合并，低质直接丢弃不污染池）
    referenceNow = datetime.now(timezone.utc)
    qualityByIndex: List[Dict[str, Any]] = []
    qualifiedCandidates: List[Dict[str, Any]] = []
    qualityDropped = 0
    qualityDowngraded = 0
    eventTimeApplied = 0
    eventTimeRejected = 0
    for candidate in candidates:
        quality = evaluateDistillQuality(
            candidate, sourceText=window, referenceTime=referenceNow,
        )
        if quality["disposition"] == "drop":
            qualityDropped += 1
            _bump("qualityDropped")
            _recordMetric("quality_dropped")
            continue
        eventTime = quality["eventTime"]
        if eventTime["applied"] and eventTime["occurredAt"]:
            candidate["event_time"] = (
                str(candidate.get("event_time") or "").strip()
                if eventTime.get("source") == "llm_legacy" and str(candidate.get("event_time") or "").strip()
                else eventTime["occurredAt"]
            )
            eventTimeApplied += 1
            _bump("eventTimeApplied")
        else:
            if eventTime["reason"] != "no_date":
                eventTimeRejected += 1
                _bump("eventTimeRejected")
            candidate["event_time"] = ""
        if quality["disposition"] == "pending_review":
            qualityDowngraded += 1
            _bump("qualityDowngraded")
            _recordMetric("quality_downgraded")
        candidate["_writeQuality"] = quality
        qualityByIndex.append(quality)
        qualifiedCandidates.append(candidate)
    candidates = qualifiedCandidates

    # M1：写入侧自包含/实体显化（sparse 只标记；full 每候选一次有界重写）
    candidates = await _applySelfContainment(llm, candidates, mode, scope=scope)

    # HS-25：scan 文档抽取的候选嵌入合并（近重复合并；失败/不可用原样放行）
    coalesced = 0
    if callable(candidateCoalescer) and candidates:
        beforeCoalesce = len(candidates)
        candidates = list(candidateCoalescer(candidates))
        coalesced = max(0, beforeCoalesce - len(candidates))

    # P0-3：跨会话冲突合并裁决（批量一次；旧件保护/降级在 conflict_merge 确定性执行）
    mergeAttempted = False
    if candidates and mergeEnabled():
        beforeMerge = candidates
        candidates = await adjudicateConflictMerge(
            agent, llm, candidates, scope=scope, sessionId=session_id,
        )
        mergeAttempted = candidates is not beforeMerge or any(
            (c.get("distill_metadata") or {}).get("distill_provenance", {}).get(
                "merge_prompt_version") == MERGE_PROMPT_VERSION
            for c in candidates
        )
        if mergeAttempted:
            _bump("mergeCalls")
    extractSha = hashlib.sha256(extractPrompt.encode("utf-8")).hexdigest()[:16]
    for candidate in candidates:
        meta = dict(candidate.get("distill_metadata") or {})
        prov = dict(meta.get("distill_provenance") or {})
        prov.setdefault("extract_prompt_version", DISTILL_PROMPT_VERSION)
        prov["extract_prompt_sha256"] = extractSha
        prov.setdefault("action", "store")
        prov.setdefault("targets", [])
        meta["distill_provenance"] = prov
        if candidate.get("subtype"):
            meta["work_subtype"] = candidate["subtype"]
        # HS-02：文档块邻接上下文随候选 metadata 落库（confirm 后随 metadata 进主库，
        # 供检索 includeContext 展开；无上下文（对话窗口）不写键）
        if context_before:
            meta.setdefault("context_before", str(context_before))
        if context_after:
            meta.setdefault("context_after", str(context_after))
        # HS-10：质量六维校验与结构化事件时间元数据（在冲突合并之后合入，防止被覆盖）
        quality = candidate.get("_writeQuality")
        if isinstance(quality, dict):
            meta["speaker"] = quality["speaker"]
            meta["confidence"] = quality["confidence"]
            meta["writeQuality"] = {
                "disposition": quality["disposition"],
                "issues": list(quality["issues"]),
                "dimensions": dict(quality["dimensions"]),
                "promptVersion": DISTILL_PROMPT_VERSION,
                "outputFields": list(DISTILL_OUTPUT_FIELDS),
                "eventTimeFields": list(EVENT_TIME_FIELDS),
            }
            if quality["disposition"] == "pending_review":
                meta["needsReview"] = True
                meta["qualityIssues"] = list(quality["issues"])
            eventTime = quality["eventTime"]
            if eventTime["applied"] and eventTime["occurredAt"]:
                candidate["event_time"] = (
                    str(candidate.get("event_time") or "").strip()
                    if eventTime.get("source") == "llm_legacy" and str(candidate.get("event_time") or "").strip()
                    else eventTime["occurredAt"]
                )
                meta["eventTimeConfidence"] = eventTime["confidence"]
                meta["eventTime"] = eventTime
            elif eventTime["reason"] != "no_date":
                candidate["event_time"] = ""
                meta["eventTimeConfidence"] = eventTime["confidence"]
                meta["eventTime"] = eventTime
        candidate["distill_metadata"] = meta

    def usageValue(key):
        value = usage.get(key) if isinstance(usage, dict) else getattr(usage, key, None)
        return int(value or 0)

    usageReading = {
        "prompt_tokens": usageValue("prompt_tokens"),
        "completion_tokens": usageValue("completion_tokens"),
        "estimated_input_tokens": inputTokens,
        "max_tokens": _maxOutputTokens(),
    }

    _bump("candidates")
    event_time_count = sum(1 for candidate in candidates if candidate.get("event_time"))
    _recordMetric("event_time") if event_time_count else None
    store = get_pending_memory_store()
    existing_ids = {
        str(row.get("id") or "")
        for row in store.list_pending(proposed_by="distiller", scope=scope)
    }
    submitted = skipped_sensitive = duplicates = merged = mergeSkipped = 0
    enforce = currentAdmissionPolicy() == "enforce"
    for candidate in candidates:
        content = candidate["content"]
        action = str(candidate.get("proposed_action") or "store").strip().lower()
        if action == "skip":
            mergeSkipped += 1
            _bump("mergeSkipped")
            continue
        if action not in ("merge", "update"):
            action = "store"
        targetIds = [str(t) for t in (candidate.get("target_ids") or []) if str(t)]
        if enforce and screenMemoryContent(content) is not None:
            skipped_sensitive += 1
            _bump("skippedSensitive")
            _recordMetric("sensitive")
            continue
        try:
            record = store.propose(
                content=content,
                category=candidate["category"],
                memory_type=candidate["memory_type"],
                source_sentence=source_sentence[:200],
                proposed_by="distiller",
                proposed_action=action,
                target_memory_id=targetIds[0] if targetIds else "",
                scope=scope,
                event_time=candidate.get("event_time", ""),
                entities=candidate.get("entities") or [],
                merged_from=targetIds,
                metadata=candidate.get("distill_metadata") or {},
            )
        except Exception as exc:  # noqa: BLE001 - 单条候选失败不拖垮整批
            logger.warning("蒸馏候选落候选队列失败: %s", exc)
            continue
        record_id = str(record.get("id") or "") if isinstance(record, dict) else ""
        if isinstance(record, dict) and record.get("rejected"):
            duplicates += 1
            _bump("duplicates")
            _recordMetric("duplicate")
            continue
        if record_id and record_id in existing_ids:
            duplicates += 1
            _bump("duplicates")
            _recordMetric("duplicate")
            continue
        if record_id:
            existing_ids.add(record_id)
        submitted += 1
        _bump("submitted")
        if action in ("merge", "update"):
            merged += 1
            _bump("merged")
        _recordMetric("submitted")

    _noteSuccess(agent_id)
    logger.info(
        "记忆蒸馏完成（%s/%s）：候选 %d，入候选队列 %d，合并/更新 %d，合并跳过 %d，"
        "质量丢弃 %d，质量降级 %d，事件时间落库 %d/拒写 %d，敏感跳过 %d，重复 %d",
        agent_id, session_id or "-", len(candidates), submitted, merged, mergeSkipped,
        qualityDropped, qualityDowngraded, eventTimeApplied, eventTimeRejected,
        skipped_sensitive, duplicates,
    )
    result = {
        "candidates": len(candidates), "submitted": submitted,
        "merged": merged, "merge_skipped": mergeSkipped,
        "quality_dropped": qualityDropped,
        "quality_downgraded": qualityDowngraded,
        "event_time_applied": eventTimeApplied,
        "event_time_rejected": eventTimeRejected,
        "skipped_sensitive": skipped_sensitive, "duplicates": duplicates,
        "usage": usageReading,
        "agent_id": agent_id,
    }
    if callable(candidateCoalescer):
        result["coalesced"] = coalesced
    return result


async def distillTurnMemory(
    agent: Any, *, user_input: str, reply: str, session_id: str = "",
    scope: Optional[tuple] = None, memory_type: str = "episodic",
) -> Dict[str, Any]:
    """轮末蒸馏入口：开关关/窗口短/熔断开时零行为；失败不阻断主对话。"""
    if not distillEnabled():
        return {"skipped": "disabled"}
    effectiveScope = tuple(scope) if scope is not None else _agentScope(agent)
    if len(effectiveScope) != 4 or not all(effectiveScope):
        raise ValueError("轮次蒸馏作用域必须为 agent/neuser/user/chat_scope 四元组")
    return await _distillWindow(
        agent, _buildWindow(user_input, reply), source_sentence=str(user_input or ""),
        scope=effectiveScope, session_id=session_id, memory_type=memory_type,
    )


def _safeJobValue(value: Any) -> Tuple[bool, Any]:
    from neurova.memory_admission import sanitizeMemoryPayload

    return sanitizeMemoryPayload(value, origin="memory_distill.job")


def scheduleTurnMemory(
    agent: Any, *, user_input: str, reply: str, session_id: str = "",
    metadata: Optional[Dict[str, Any]] = None, memory_type: str = "episodic",
) -> Dict[str, Any]:
    if not distillEnabled():
        return {}
    from neurova.memory_jobs import enqueueMemoryJob

    scope = _agentScope(agent, metadata, session_id)
    safe, payload = _safeJobValue({
        "target": "turn",
        "user_input": str(user_input or ""),
        "reply": str(reply or ""),
        "session_id": str(session_id or ""),
        "memory_type": str(memory_type or "episodic"),
    })
    if not safe:
        return {}
    window = _buildWindow(payload["user_input"], payload["reply"])
    digest = hashlib.sha256(window.encode("utf-8")).hexdigest()
    job = enqueueMemoryJob(
        "memory_distill", payload, scope, idempotencyKey=f"turn:{digest}",
    )
    return {**job, "scope": scope}


def scheduleDocumentMemory(
    agent_id: str, document: Any, user: Dict[str, Any], *, source_id: str = "",
):
    """把文档蒸馏落成作用域钉死的持久作业，再由当前循环或常驻 worker 执行。"""
    if not distillEnabled():
        return None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    try:
        from neurova.api.endpoints import get_agent_instance
        from neurova.memory_jobs import drainMemoryJobsAsync, enqueueMemoryJob, handleMemoryJob

        if get_agent_instance(agent_id) is None:
            return None
        scope = (
            str(agent_id or "default"),
            str(user.get("neuser_id") or user.get("tenant_id") or "default"),
            str(user.get("user_id") or "default"),
            "direct",
        )
        payloadDocument = {
            "doc_id": str(getattr(document, "doc_id", "") or source_id or "document"),
            "source_type": str(getattr(document, "source_type", "") or ""),
            "source_path": str(getattr(document, "source_path", "") or ""),
            "ingest_time": str(getattr(document, "ingest_time", "") or ""),
            "content": str(getattr(document, "content", "") or ""),
            "metadata": dict(getattr(document, "metadata", {}) or {}),
            "chunks": list(getattr(document, "chunks", []) or []),
        }
        jobPayload = {
            "target": "document",
            "document": payloadDocument,
            "source_id": source_id,
        }
        safe, jobPayload = _safeJobValue(jobPayload)
        if not safe:
            return None
        payloadDocument = jobPayload["document"]
        contentHash = hashlib.sha256(
            json.dumps(payloadDocument, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()
        job = enqueueMemoryJob(
            "memory_distill",
            jobPayload,
            scope,
            idempotencyKey=f"document:{contentHash}",
        )
        task = loop.create_task(drainMemoryJobsAsync(handleMemoryJob, scope=scope, maxJobs=1))
        return {**job, "task": task}
    except Exception as exc:  # noqa: BLE001 - 文档蒸馏不改变知识导入结果
        logger.warning("文档记忆蒸馏调度失败: %s", exc)
        return None


async def distillDocumentMemory(
    agent: Any, document: Any, *, scope: tuple, source_id: str = "",
) -> Dict[str, Any]:
    """长文档逐块抽取：每块只看同文档前后邻块的有界只读上下文。"""
    if not distillEnabled():
        return {"skipped": "disabled"}
    if not isinstance(scope, tuple) or len(scope) != 4:
        raise ValueError("文档蒸馏作用域必须为 agent/neuser/user/chat_scope 四元组")
    scanResult = await _distillScanDocument(
        agent, document, scope=scope, source_id=source_id,
    )
    if scanResult is not None:
        return scanResult
    from neurova.knowledge.document_pipeline import addChunkContext

    addChunkContext(document)
    totals = {"candidates": 0, "submitted": 0, "skipped_sensitive": 0, "duplicates": 0}
    for chunk in document.chunks:
        result = await _distillWindow(
            agent, str(chunk.get("extraction_text") or chunk.get("content") or ""),
            source_sentence=str(chunk.get("content") or ""),
            scope=scope, session_id=source_id or str(document.doc_id),
            context_before=str(chunk.get("context_before") or ""),
            context_after=str(chunk.get("context_after") or ""),
        )
        for key in totals:
            totals[key] += int(result.get(key) or 0)
    totals["agent_id"] = _agentId(agent)
    return totals
