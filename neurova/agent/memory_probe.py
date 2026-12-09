# -*- coding: utf-8 -*-
"""M4：memory_probe —— tool-first 多轮召回探针（不改聊天热路径）。

形态（计划 §4 M4，D5 推荐 tool-first）：
- 轮 1 grounding：把问题拆成可独立检索的子问题（共享 `decomposeQuery` 单源，
  ChatRetrievalMixin._decompose_query 委托这里，不复制第二份 prompt）；
- 轮 2 实体钉住：从 grounding 命中的实体里收敛；**多候选不擅自替用户选**，
  如实返回候选清单（candidate_ambiguous）；
- 轮 3 答案寻求：围绕钉住实体再检索一次，返回紧凑片段 + 引用 id；
- 死胡同：连续无新命中即停，并记 `memory_gap`（不静默吞）；
- 预算：`maxRounds` 钳位 ≤2、子查询 ≤6、单轮结果有界。

作用域：本模块**不做身份解析**——检索由调用方注入的 `retrieve` 决定，
探针只在传入结果之上工作；因此不可能跨作用域扩域（fail-closed 由既有
检索链承担）。工具执行体从 agent 的检索链取 retrieve。
"""
from __future__ import annotations

import json
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

from neurova.core.logger import get_logger

logger = get_logger(__name__)

#: 子查询上限（与自适应检索同口径）
MAX_SUB_QUERIES = 6
#: 轮次上限（grounding + 答案寻求；再多只是重复同一往返）
MAX_ROUNDS_CAP = 2
#: 单轮取回条数上限
ROUND_LIMIT = 8
#: 引用条数上限（回给模型的紧凑片段）
MAX_CITATIONS = 8
#: 单条引用正文截断
CITATION_TEXT_BOUND = 240
#: 实体候选上限
MAX_CANDIDATE_ENTITIES = 6

DECOMPOSE_PROMPT = (
    "把下面的用户问题拆解成 2-3 个可独立检索的子问题（保留关键实体与时间限定）。"
    '输出严格的 JSON 数组，仅含子问题字符串，不要解释。例如：["子问题一", "子问题二"]\n'
    "问题："
)

RetrieveFn = Callable[[str, int], Awaitable[Sequence[Dict[str, Any]]]]
DecomposeFn = Callable[[str], List[str]]


def _parseSubQueries(text: str) -> List[str]:
    """从 LLM 输出解析子问题 JSON 数组（容忍代码围栏）；畸形输出返回 []。"""
    import re as _re

    if not text:
        return []
    fence = _re.search(r"```(?:json)?\s*(.*?)\s*```", text, _re.S)
    raw = fence.group(1) if fence else text
    start = raw.find("[")
    end = raw.rfind("]")
    if start == -1 or end == -1 or end <= start:
        return []
    try:
        data = json.loads(raw[start : end + 1])
    except Exception:  # noqa: BLE001 - LLM 输出不可信
        return []
    if not isinstance(data, list):
        return []
    return [str(item).strip() for item in data if str(item).strip()][:MAX_SUB_QUERIES]


async def decomposeQuery(llm: Any, query: str) -> List[str]:
    """拆题单源：LLM 把问题拆成可独立检索的子问题；失败返回 []。"""
    if llm is None or not hasattr(llm, "chat"):
        return []
    try:
        resp = await llm.chat([{"role": "user", "content": DECOMPOSE_PROMPT + query}])
        text = getattr(resp, "content", "") or ""
    except Exception as exc:  # noqa: BLE001 - 拆题失败退化单查询
        logger.warning("[MEMORY_PROBE] 子问题拆解失败: %s", exc)
        return []
    return _parseSubQueries(text)


def _entitiesOf(item: Dict[str, Any]) -> List[str]:
    metadata = item.get("metadata") or {}
    raw = metadata.get("entities") if isinstance(metadata, dict) else None
    if not isinstance(raw, (list, tuple)):
        return []
    return [str(e).strip() for e in raw if str(e).strip()]


def _citations(items: Sequence[Dict[str, Any]]) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    for item in items[:MAX_CITATIONS]:
        text = str(item.get("content") or "").strip()
        out.append({
            "memory_id": str(item.get("memory_id") or ""),
            "content": text[:CITATION_TEXT_BOUND],
        })
    return out


def _cliamp(value: Any, low: int, high: int, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


async def probeMemory(
    question: str,
    *,
    retrieve: RetrieveFn,
    decompose: DecomposeFn,
    maxRounds: int = MAX_ROUNDS_CAP,
) -> Dict[str, Any]:
    """两轮探针：grounding → 实体钉住 → 答案寻求；死胡同即停并记 gap。

    返回形状：
    {"status": "answered"|"candidate_ambiguous"|"no_result"|"error",
     "pinned_entity": str|None, "candidate_entities": [...],
     "citations": [{"memory_id","content"}], "rounds_used": int,
     "sub_queries": [...], "memory_gap": str}
    """
    query = str(question or "").strip()
    if not query:
        return {
            "status": "error", "reason": "缺少 question",
            "pinned_entity": None, "candidate_entities": [], "citations": [],
            "rounds_used": 0, "sub_queries": [], "memory_gap": "",
        }
    roundsBudget = _cliamp(maxRounds, 1, MAX_ROUNDS_CAP, MAX_ROUNDS_CAP)
    subQueries = [str(q).strip() for q in (decompose(query) or []) if str(q).strip()]
    subQueries = subQueries[:MAX_SUB_QUERIES] or [query]

    async def _retrieveRound(queries: Sequence[str]) -> Tuple[List[Dict[str, Any]], set]:
        collected: List[Dict[str, Any]] = []
        seen: set = set()
        for sub in queries:
            try:
                hits = await retrieve(sub, ROUND_LIMIT)
            except Exception as exc:  # noqa: BLE001 - 检索失败如实上报
                return [], {"error": exc}
            for item in hits or []:
                memoryId = str(item.get("memory_id") or "")
                if memoryId and memoryId in seen:
                    continue
                if memoryId:
                    seen.add(memoryId)
                collected.append(dict(item))
        return collected, seen

    def _entitiesFrom(items: Sequence[Dict[str, Any]]) -> List[str]:
        names: List[str] = []
        for item in items:
            for name in _entitiesOf(item):
                if name not in names:
                    names.append(name)
        return names[:MAX_CANDIDATE_ENTITIES]

    roundsUsed = 0
    # 轮 1：grounding
    hits, marker = await _retrieveRound(subQueries)
    roundsUsed += 1
    if "error" in marker:
        return {
            "status": "error", "reason": str(marker["error"]),
            "pinned_entity": None, "candidate_entities": [], "citations": [],
            "rounds_used": roundsUsed, "sub_queries": subQueries, "memory_gap": "",
        }
    if not hits:
        return {
            "status": "no_result",
            "reason": "grounding 无命中",
            "pinned_entity": None, "candidate_entities": [], "citations": [],
            "rounds_used": roundsUsed, "sub_queries": subQueries,
            "memory_gap": f"探针在 grounding 轮未召回任何记忆：{query}",
        }

    candidates = _entitiesFrom(hits)
    if len(candidates) > 1:
        # 多候选不擅自替用户选：交回候选清单 + 已命中证据
        return {
            "status": "candidate_ambiguous",
            "reason": "命中多个实体候选，请指定其一后再问",
            "pinned_entity": None,
            "candidate_entities": candidates,
            "citations": _citations(hits),
            "rounds_used": roundsUsed,
            "sub_queries": subQueries,
            "memory_gap": "",
        }

    pinned = candidates[0] if candidates else ""
    if not pinned or roundsUsed >= roundsBudget:
        return {
            "status": "answered",
            "pinned_entity": pinned or None,
            "candidate_entities": candidates,
            "citations": _citations(hits),
            "rounds_used": roundsUsed,
            "sub_queries": subQueries,
            "memory_gap": "",
        }

    # 轮 2：围绕钉住实体做答案寻求（补一条以实体为锚的检索）
    seekingQueries = [f"「{pinned}」{query}"] + subQueries
    more, marker = await _retrieveRound(seekingQueries[:MAX_SUB_QUERIES])
    roundsUsed += 1
    if "error" in marker:
        return {
            "status": "error", "reason": str(marker["error"]),
            "pinned_entity": pinned, "candidate_entities": candidates,
            "citations": _citations(hits), "rounds_used": roundsUsed,
            "sub_queries": subQueries, "memory_gap": "",
        }
    seenIds = {str(item.get("memory_id") or "") for item in hits}
    fresh = [item for item in more if str(item.get("memory_id") or "") not in seenIds]
    merged = list(hits)
    for item in fresh:
        merged.append(item)
    if not fresh:
        return {
            "status": "answered",
            "pinned_entity": pinned,
            "candidate_entities": candidates,
            "citations": _citations(merged),
            "rounds_used": roundsUsed,
            "sub_queries": subQueries,
            "memory_gap": f"围绕实体 {pinned} 的答案轮无新增命中（已命中 {len(hits)} 条）",
        }
    return {
        "status": "answered",
        "pinned_entity": pinned,
        "candidate_entities": candidates,
        "citations": _citations(merged),
        "rounds_used": roundsUsed,
        "sub_queries": subQueries,
        "memory_gap": "",
    }
