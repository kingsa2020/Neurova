# -*- coding: utf-8 -*-
"""C1：增量巩固确定性 triage（超越计划批次三）——写入瞬间定级，归纳只吃
change_or_new 篮子。

三分类（零模型调用；对照批用 0.8B 决策模型做同一件事，本仓的超越点是判
据全部复用既有单源）：
- **chatter**：低信息行（超短句/寒暄词表命中）——进库但不值得归纳；
- **restates**：同作用域内与既有行归一化命中（内容门 `_content_gate_key`
  单源复用）——既有行已覆盖，无新语义；
- **change_or_new**：judgeClauseConflict 命中（冲突=新语义）或全新内容
  ——归纳篮子的唯一准入类。

隔离：比对只在同一三元组作用域内进行（内容门键自带作用域段）；跨作用域
记忆永不互判（对方 ``observation_scopes: shared`` 的全局合并语义不学）。
判定结果落 ``metadata._triage``（kind/reason 可审计），消费方
``sleep_induction.filterTriaged`` 在选材时过滤。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, List

from neurova.core.logger import get_logger

logger = get_logger(__name__)

#: chatter 判据的最短有效长度（低于此长度视为无归纳价值）
CHATTER_MIN_LENGTH = 6

#: 寒暄/应答词表（确定性低信息判据；triage 领域资产，非第二份相似度）
_CHATTER_PHRASES = frozenset(
    {
        "好的", "嗯", "嗯嗯", "哦", "哦哦", "哈哈", "呵呵", "ok", "ok！", "ok。",
        "OK", "Ok", "收到", "谢谢", "谢谢啦", "多谢", "好", "好的！", "好的。",
        "行", "行！", "对", "对的", "是的", "没错", "明白", "了解了", "了解",
        "知道了", "知道了！", "hi", "hello", "hey", "嗨", "哈喽", "在",
        "在吗", "嗯呢", "好嘞", "好滴", "得嘞",
    }
)


@dataclass(frozen=True)
class TriageResult:
    kind: str  # chatter / restates / change_or_new
    reason: str


def triageMemory(manager: Any, memory: Any) -> TriageResult:
    """对一条已入库记忆做确定性三分类。

    纯读判据（不改状态）；记录走 :func:`recordTriage`。比对只在同作用域
    内（内容门键自带作用域段），跨作用域不互判。
    """
    content = (getattr(memory, "content", "") or "").strip()
    # 1. chatter：超短句或寒暄词表命中
    if len(content) < CHATTER_MIN_LENGTH or content.lower() in _CHATTER_PHRASES:
        return TriageResult("chatter", "低信息行（超短句或寒暄应答）")
    # 2. restates：同作用域归一化命中既有行（内容门键单源；本行排除）
    gate_key = getattr(manager, "_content_gate_key", None)
    if gate_key is not None:
        try:
            key = gate_key(memory)
        except Exception:  # noqa: BLE001 - 键构造失败按新内容处理，不阻断
            key = None
        if key is not None:
            index = getattr(manager, "_content_index", {}) or {}
            existing_id = index.get(key)
            if existing_id and existing_id != getattr(memory, "id", None):
                return TriageResult("restates", "同作用域既有行的归一化重述")
    # 3. change_or_new：同作用域候选逐条复用唯一冲突判据；共现/相似度不另造判据。
    from neurova.cognitive_layers.memory_layer.conflict import judgeClauseConflict
    from neurova.collaboration.memory_scope import scope_from_metadata

    targetScope = (
        str(getattr(memory, "agent_id", "") or ""),
        str(getattr(memory, "neuser_id", "") or ""),
        str(getattr(memory, "user_id", "") or ""),
        scope_from_metadata(getattr(memory, "metadata", {}) or {}),
    )
    candidates = []
    for candidate in (getattr(manager, "_memories", {}) or {}).values():
        if candidate is memory or getattr(candidate, "id", None) == getattr(memory, "id", None):
            continue
        candidateScope = (
            str(getattr(candidate, "agent_id", "") or ""),
            str(getattr(candidate, "neuser_id", "") or ""),
            str(getattr(candidate, "user_id", "") or ""),
            scope_from_metadata(getattr(candidate, "metadata", {}) or {}),
        )
        if candidateScope == targetScope and scope_from_metadata(getattr(candidate, "metadata", {})) == scope_from_metadata(getattr(memory, "metadata", {})):
            candidates.append(candidate)
    if not candidates:
        return TriageResult("change_or_new", "no_prior_candidate")
    for candidate in sorted(candidates, key=lambda row: str(getattr(row, "id", ""))):
        hit = judgeClauseConflict(str(getattr(candidate, "content", "") or ""), content)
        if hit is not None:
            return TriageResult("change_or_new", f"conflict:{hit[0]}")
    return TriageResult("change_or_new", "no_conflict")


def recordTriage(manager: Any, memory: Any, verdict: TriageResult) -> None:
    """把 triage 结果落 metadata._triage（可审计；同步持久化）。"""
    metadata = getattr(memory, "metadata", None)
    if metadata is None:
        return
    metadata["_triage"] = {"kind": verdict.kind, "reason": verdict.reason}
    persist = getattr(manager, "_persist_memory", None)
    if persist is not None:
        try:
            persist(memory)
        except Exception:  # noqa: BLE001 - 记录失败不阻断写入主链
            logger.debug("triage 记录持久化失败（内存态保留）: %s", memory.id)


def filterTriaged(memories: Iterable[Any]) -> List[Any]:
    """归纳选材过滤（sleep_induction 消费）：只放行 change_or_new 行。

    无 _triage 标记的行（历史存量/未接线路径）按 change_or_new 处理——
    宁可多归纳，不静默漏。
    """
    kept: List[Any] = []
    for memory in memories:
        metadata = getattr(memory, "metadata", {}) or {}
        kind = (metadata.get("_triage") or {}).get("kind")
        if kind in ("chatter", "restates"):
            continue
        kept.append(memory)
    return kept
