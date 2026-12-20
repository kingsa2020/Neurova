# -*- coding: utf-8 -*-
"""P0-3：蒸馏候选的跨会话冲突合并与旧件保护（自研实现）。

职责边界：
- 只读同作用域既有记忆生成候选池（复用 MemoryManager.recall，不另建索引）；
- 一次批量 LLM 裁决 store/skip/merge/update，再由**确定性代码**做旧事件保护：
  候选 event_time 早于目标最新时间时禁止 update/merge 覆盖，降级为独立 store；
- 输出候选仍交给 PendingMemoryStore 人工审阅，不直写 memories 表；
- 产出的合并/更新提案带 prompt 版本 + 哈希到 metadata（随确认写入记忆 metadata）。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from neurova.core.logger import get_logger

logger = get_logger(__name__)

MERGE_PROMPT_VERSION = "distill-merge-v1"
MERGE_ENV = "NEUROVA_MEMORY_DISTILL_MERGE"
_MERGE_TIMEOUT_S = 30.0
_MERGE_MAX_OUTPUT_TOKENS = 800
_POOL_PER_CANDIDATE = 5
_POOL_MAX = 15

#: work 类记忆映射到本仓既有闭集（memory_type/category），原类型保留在 subtype。
WORK_TYPE_MAP: Dict[str, Tuple[str, str]] = {
    "work_fact": ("semantic", "knowledge"),
    "work_task": ("episodic", "experience"),
    "work_method": ("procedural", "experience"),
    "work_artifact": ("semantic", "tool_usage"),
}
_VALID_TYPES = frozenset({
    "semantic", "episodic", "procedural", "pattern", "emotional", "working",
    "workflow_experience", "tool_memory",
})
_ACTIONS = frozenset({"store", "skip", "merge", "update"})


def mergeEnabled() -> bool:
    """合并阶段开关：默认开（与蒸馏同生命周期）；显式 0/off/false 关闭。"""
    raw = (os.environ.get(MERGE_ENV) or "1").strip().lower()
    return raw not in ("0", "false", "off", "no", "disabled")


def normalizeWorkType(memoryType: Any, category: Any, subtype: Any = "") -> Tuple[str, str, str]:
    """把 work_* 类型归一到既有 memory_type/category 闭集，返回 (type, category, subtype)。"""
    base = str(memoryType or "").strip().lower()
    cat = str(category or "").strip() or "fact"
    sub = str(subtype or "").strip().lower()
    if not sub and base in WORK_TYPE_MAP:
        sub = base
    if sub in WORK_TYPE_MAP:
        mappedType, mappedCat = WORK_TYPE_MAP[sub]
        return mappedType, mappedCat, sub
    if base in _VALID_TYPES:
        return base, cat, ""
    return "semantic", cat, ""


def _parseTime(value: Any) -> Optional[datetime]:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        if len(text) == 10 and text[4] == "-" and text[7] == "-":
            dt = datetime.strptime(text, "%Y-%m-%d")
        else:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def isOlderEvent(candidateEventTime: Any, poolItem: Dict[str, Any]) -> bool:
    """候选事件时间是否早于目标记忆的最新时间（旧信息补录保护判据）。"""
    candidate = _parseTime(candidateEventTime)
    if candidate is None or not isinstance(poolItem, dict):
        return False
    target = _parseTime(poolItem.get("occurred_at")) or _parseTime(poolItem.get("created_at"))
    if target is None:
        return False
    return candidate < target


@contextmanager
def _scopeContext(manager: Any, scope: Optional[tuple]):
    """在校验过的四元作用域内调用 recall；退出恢复 turn chat_scope。"""
    from neurova.core.turn_context import get_turn_chat_scope, set_turn_chat_scope

    if not scope or len(scope) != 4 or not all(scope):
        raise ValueError("冲突合并作用域必须为 agent/neuser/user/chat_scope 四元组")
    previousChat = get_turn_chat_scope()
    set_turn_chat_scope(str(scope[3]))
    try:
        scopeCtx = manager.request_scope(
            neuser_id=str(scope[1]), user_id=str(scope[2]), tenantId=str(scope[1]),
        )
        with scopeCtx:
            yield
    finally:
        set_turn_chat_scope(previousChat)


def collectConflictPool(
    manager: Any,
    candidates: Iterable[Dict[str, Any]],
    *,
    scope: tuple,
    perCandidate: int = _POOL_PER_CANDIDATE,
    maxPool: int = _POOL_MAX,
) -> List[Dict[str, Any]]:
    """按候选问题召回同作用域既有记忆作为冲突判定池（去重、有界）。"""
    if manager is None:
        return []
    pool: Dict[str, Dict[str, Any]] = {}
    with _scopeContext(manager, scope):
        for candidate in candidates:
            query = str(candidate.get("content") or "").strip()
            if not query:
                continue
            try:
                recalled = manager.recall(query=query, limit=max(1, int(perCandidate))) or []
            except Exception as exc:  # noqa: BLE001 - 单候选召回失败降级为无池
                logger.warning("冲突合并候选召回失败（跳过该候选）: %s", exc)
                continue
            for item in recalled:
                if not isinstance(item, dict):
                    continue
                rowId = str(item.get("id") or item.get("memory_id") or "").strip()
                if not rowId or rowId in pool:
                    continue
                if str(item.get("lifecycle_stage") or "") == "forgotten":
                    continue
                pool[rowId] = {
                    "id": rowId,
                    "content": str(item.get("content") or ""),
                    "category": str(item.get("category") or ""),
                    "memory_type": str(item.get("memory_type") or item.get("type") or ""),
                    "occurred_at": item.get("occurred_at") or "",
                    "created_at": item.get("created_at") or "",
                    "metadata": item.get("metadata") or {},
                }
                if len(pool) >= max(1, int(maxPool)):
                    return list(pool.values())
    return list(pool.values())


def buildConflictMergePrompt(candidates: List[Dict[str, Any]], pool: List[Dict[str, Any]]) -> str:
    """生成一次批量合并裁决 prompt（模型可见文本，subject 见 memory_distill_cases）。"""
    candidateRows = [
        {
            "index": idx,
            "content": str(candidate.get("content") or ""),
            "category": str(candidate.get("category") or ""),
            "memory_type": str(candidate.get("memory_type") or ""),
            "subtype": str(candidate.get("subtype") or ""),
            "event_time": str(candidate.get("event_time") or ""),
        }
        for idx, candidate in enumerate(candidates)
    ]
    poolRows = [
        {
            "id": item.get("id"),
            "content": item.get("content"),
            "category": item.get("category"),
            "memory_type": item.get("memory_type"),
            "occurred_at": item.get("occurred_at"),
            "created_at": item.get("created_at"),
        }
        for item in pool
    ]
    return (
        f"你是记忆冲突合并裁决器（版本 {MERGE_PROMPT_VERSION}）。"
        "批量比较【新候选】与【候选池】中的既有记忆，逐条决定处理动作。\n"
        "只允许四种动作：store（独立新增）、skip（已有更好或无增量，忽略）、"
        "merge（同一事实/演化过程且信息互补，合并为一条完整记忆）、"
        "update（同一事实/事件，新内容更具体/更新/纠错，替换旧记忆）。\n"
        "硬性规则：\n"
        "1. 旧信息保护：若新候选的 event_time 早于候选池某目标的 occurred_at/"
        "created_at（旧对话晚到补录），禁止用 update 覆盖较新的旧记忆；"
        "不矛盾的补充可 merge 并保留候选中较新的结论；矛盾则 store 为独立记忆。\n"
        "2. merge/update 必须给出 target_ids（只能来自候选池 id）与完整的 merged content"
        "（字段名 content），不得使用代词/指示词，脱离对话仍可独立理解。\n"
        "3. 不编造对话中没有的信息；不新增日期；event_time 以候选自带值为准。\n"
        "4. subtype 只允许留空或 work_fact/work_task/work_method/work_artifact。\n"
        "只输出 JSON 数组，每个元素对应一条新候选："
        '{"index": 0, "action": "store|skip|merge|update", "target_ids": ["..."], '
        '"content": "合并后内容（store/skip 可留原候选）", "category": "...", '
        '"memory_type": "...", "subtype": "..."}。\n\n'
        f"候选池：\n{json.dumps(poolRows, ensure_ascii=False)}\n\n"
        f"新候选：\n{json.dumps(candidateRows, ensure_ascii=False)}"
    )


def parseConflictMergeDecisions(text: str, candidateCount: int) -> List[Dict[str, Any]]:
    """解析批量裁决 JSON；畸形输出诚实抛 ValueError，由调用方降级 store。"""
    start = str(text or "").find("[")
    end = str(text or "").rfind("]")
    if start == -1 or end <= start:
        raise ValueError("合并裁决输出不含 JSON 数组")
    data = json.loads(str(text)[start:end + 1])
    if not isinstance(data, list):
        raise ValueError("合并裁决输出不是 JSON 数组")
    out: List[Dict[str, Any]] = [
        {"index": idx, "action": "store", "target_ids": [], "content": ""}
        for idx in range(max(0, int(candidateCount)))
    ]
    for item in data:
        if not isinstance(item, dict):
            continue
        try:
            idx = int(item.get("index"))
        except (TypeError, ValueError):
            continue
        if idx < 0 or idx >= len(out):
            continue
        action = str(item.get("action") or "store").strip().lower()
        if action not in _ACTIONS:
            action = "store"
        rawTargets = item.get("target_ids") or []
        if isinstance(rawTargets, str):
            rawTargets = [rawTargets]
        targets = []
        if isinstance(rawTargets, list):
            for target in rawTargets:
                targetId = str(target or "").strip()
                if targetId and targetId not in targets:
                    targets.append(targetId)
        out[idx] = {
            "index": idx,
            "action": action,
            "target_ids": targets,
            "content": str(item.get("content") or "").strip(),
            "category": str(item.get("category") or "").strip(),
            "memory_type": str(item.get("memory_type") or "").strip(),
            "subtype": str(item.get("subtype") or "").strip().lower(),
        }
    return out


def _promptHash(promptText: str) -> str:
    return hashlib.sha256(str(promptText or "").encode("utf-8")).hexdigest()[:16]


def applyConflictMergeDecisions(
    candidates: List[Dict[str, Any]],
    pool: List[Dict[str, Any]],
    decisions: List[Dict[str, Any]],
    *,
    promptText: str = "",
) -> List[Dict[str, Any]]:
    """把裁决应用到候选：校验 target、做确定性旧件保护、附加 provenance 元数据。"""
    poolById = {str(item.get("id")): item for item in pool if isinstance(item, dict) and item.get("id")}
    promptSha = _promptHash(promptText) if promptText else ""
    out: List[Dict[str, Any]] = []
    for idx, candidate in enumerate(candidates):
        decision = decisions[idx] if idx < len(decisions) else {
            "index": idx, "action": "store", "target_ids": [], "content": "",
        }
        action = str(decision.get("action") or "store").lower()
        if action not in _ACTIONS:
            action = "store"
        baseType, baseCategory, baseSubtype = normalizeWorkType(
            candidate.get("memory_type"), candidate.get("category"), candidate.get("subtype"),
        )
        content = str(candidate.get("content") or "").strip()
        targets = [str(t) for t in (decision.get("target_ids") or []) if str(t) in poolById]
        if action in ("merge", "update"):
            if not targets:
                action = "store"
            else:
                older = any(
                    isOlderEvent(candidate.get("event_time"), poolById[target])
                    for target in targets
                )
                if older:
                    # 旧信息补录：禁止覆盖较新结论；降级为独立 store（不采用裁决改写内容）
                    action = "store"
                    targets = []
        if action == "skip":
            nextCandidate = dict(candidate)
            nextCandidate["proposed_action"] = "skip"
            nextCandidate["target_ids"] = []
            nextCandidate["distill_metadata"] = {
                "distill_provenance": {
                    "merge_prompt_version": MERGE_PROMPT_VERSION,
                    "merge_prompt_sha256": promptSha,
                    "action": "skip",
                    "targets": [],
                },
            }
            out.append(nextCandidate)
            continue
        if action in ("merge", "update"):
            chosenContent = str(decision.get("content") or "").strip() or content
            chosenType, chosenCategory, chosenSubtype = normalizeWorkType(
                decision.get("memory_type") or candidate.get("memory_type"),
                decision.get("category") or candidate.get("category"),
                decision.get("subtype") or candidate.get("subtype"),
            )
        else:
            chosenContent = content
            chosenType, chosenCategory, chosenSubtype = baseType, baseCategory, baseSubtype
            targets = []
        nextCandidate = dict(candidate)
        nextCandidate.update({
            "content": chosenContent,
            "memory_type": chosenType,
            "category": chosenCategory,
            "subtype": chosenSubtype,
            "proposed_action": action,
            "target_ids": targets,
            "distill_metadata": {
                "work_subtype": chosenSubtype,
                "distill_provenance": {
                    "merge_prompt_version": MERGE_PROMPT_VERSION,
                    "merge_prompt_sha256": promptSha,
                    "action": action,
                    "targets": list(targets),
                },
            },
        })
        out.append(nextCandidate)
    return out


def _responseText(response: Any) -> str:
    from neurova.llm.response_text import responseText

    return responseText(response)


async def adjudicateConflictMerge(
    agent: Any,
    llm: Any,
    candidates: List[Dict[str, Any]],
    *,
    scope: tuple,
    sessionId: str = "",
) -> List[Dict[str, Any]]:
    """执行一次批量冲突合并裁决；失败/无池/关闸时原样返回候选（调用方落 store）。"""
    if not candidates or not mergeEnabled() or llm is None or not hasattr(llm, "chat"):
        return candidates
    manager = getattr(agent, "memory_manager", None)
    if manager is None:
        return candidates
    try:
        pool = collectConflictPool(manager, candidates, scope=scope)
    except Exception as exc:  # noqa: BLE001 - 采集失败不阻断蒸馏
        logger.warning("记忆冲突合并池采集失败（跳过合并）: %s", exc)
        return candidates
    if not pool:
        return candidates
    prompt = buildConflictMergePrompt(candidates, pool)
    try:
        response = await asyncio.wait_for(
            llm.chat(
                [{"role": "user", "content": prompt}],
                temperature=0.0, max_tokens=_MERGE_MAX_OUTPUT_TOKENS,
            ),
            timeout=_MERGE_TIMEOUT_S,
        )
        if isinstance(response, dict) and not response.get("success", True):
            raise RuntimeError(str(response.get("error") or "merge llm error envelope"))
        text = _responseText(response)
        decisions = parseConflictMergeDecisions(text, len(candidates))
        merged = applyConflictMergeDecisions(candidates, pool, decisions, promptText=prompt)
        logger.info(
            "记忆冲突合并完成（%s）：候选=%d 池=%d 动作=%s",
            sessionId or "-", len(candidates), len(pool),
            [c.get("proposed_action") for c in merged],
        )
        return merged
    except Exception as exc:  # noqa: BLE001 - 裁决失败按原候选 store（fail-soft，留痕）
        logger.warning("记忆冲突合并裁决失败（本轮候选按 store 处理）: %s", exc)
        return candidates


def supersedeMergedTargets(
    manager: Any,
    targetIds: Iterable[str],
    newId: str,
    *,
    basis: str = "llm_merge",
) -> List[str]:
    """确认合并后把目标旧代标记 superseded + forgotten（写 lineage 指针，不物理删）。"""
    done: List[str] = []
    newKey = str(newId or "").strip()
    if manager is None or not newKey:
        return done
    now = datetime.now(timezone.utc).isoformat()
    for targetId in targetIds or []:
        tid = str(targetId or "").strip()
        if not tid or tid == newKey or tid in done:
            continue
        try:
            row = manager.get_memory(tid)
            if not isinstance(row, dict):
                continue
            discipline = dict((row.get("metadata") or {}).get("memoryDiscipline") or {})
            discipline.update({
                "status": "superseded",
                "supersededBy": newKey,
                "supersededAt": now,
                "supersededBasis": str(basis or "llm_merge"),
            })
            ok = manager.update_memory(
                tid,
                lifecycle_stage="forgotten",
                metadata={"memoryDiscipline": discipline},
            )
            if ok:
                done.append(tid)
                try:
                    from neurova.cognitive_layers.memory_layer.freshness import (
                        freshnessScopeOfMemory,
                        markFreshnessForRemovedSource,
                    )

                    markFreshnessForRemovedSource(
                        manager, tid,
                        scope=freshnessScopeOfMemory(manager, row),
                        reason="superseded",
                    )
                except Exception as freshExc:  # noqa: BLE001 - 级联失败不阻断合并
                    logger.debug("合并新鲜度级联失败 target=%s: %s", tid, freshExc)
            else:
                logger.warning("合并目标失效更新失败: target=%s", tid)
        except Exception as exc:  # noqa: BLE001 - 单个目标失败留痕并继续
            logger.warning("合并目标失效异常 target=%s: %s", tid, exc)
    return done
