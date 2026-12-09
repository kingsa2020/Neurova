# -*- coding: utf-8 -*-
"""M2 多跳检索评测入口（跨条目题 + hard negative + 冻结重放）。

四条臂（计划 §4 M2 的 D3 口径：记忆侧 + 知识侧）：

- `memory`：生产同款 `NeurovaRecallEngine`（adaptive off，基线）；
- `memory_adaptive`：adaptive on。二次检索住在
  `ChatPipeline._adaptive_second_retrieval`（依赖 Agent LLM 与
  `memory_retrieval_chain`），本卡**不改** `chat_retrieval.py`、也不另造第二套
  自适应实现；未接线时如实返回 `status="not_wired"`，不产出伪读数；
- `graph`：`GraphFactWalker` 读种入的 `knowledge_facts` 底座。该 walker 只返回
  hop≥2 的叶子事实，所以图用例必须显式给出两跳链末尾的 support fact id，
  不能把单跳块级题面直接复用——这是本卡要暴露的机制读数之一；
- `oracle`：把全部 support 放进上下文的上限臂（ceiling）。

指标：hit@k、MRR、`support_coverage`（top-k 覆盖 ≥2 个 support）、`trap_fail`
（诱饵排名先于首个 support；目标缺席时诱饵进 top-k 也记失败）、每查询延迟。

冻结重放：`freezeMultihopFixture` 落盘语料 + 题面 + 固定时间基准；
`runMultihopEval` 以固定 id/冻结时钟播种，两遍重放读数应逐位一致（延迟除外）。
评测只读临时库与合成语料，不读写生产记忆/知识库，不调用付费模型。
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

MULTIHOP_FIXTURE_VERSION = 1
#: support_coverage 的"覆盖"门槛：top-k 至少要够到 2 个 support
SUPPORT_COVERAGE_MIN = 2
DEFAULT_TOP_K = 5

#: adaptive 臂未接线的原因（单一出处；接线后换成真读数并删掉本常量）
_ADAPTIVE_NOT_WIRED_REASON = (
    "adaptive 二次检索只在 ChatPipeline._adaptive_second_retrieval 内"
    "（依赖 Agent LLM 与 memory_retrieval_chain），本卡不改 chat_retrieval.py、"
    "不另造第二套自适应实现；该臂未接线，不产出伪读数。接线后应记录 "
    "sub_queries 与 LLM 调用数。"
)


def computeMultihopMetrics(
    rankedIds: Sequence[str],
    supportIds: Sequence[str],
    decoyIds: Sequence[str],
    k: int = DEFAULT_TOP_K,
) -> Dict[str, Any]:
    """单题多跳指标（命中/排名/覆盖/诱饵）。top-k 为传入顺序的前 k 个 id。

    - `support_found`：top-k 内命中的**不同** support 数；
    - `support_coverage`：support 数 ≥ 门槛（默认 2，题面不足 2 时按实际数）；
    - `trap_fail`：任一诱饵进入 top-k 且排在首个 support 之前；若 support
      全部缺席，则诱饵进 top-k 即失败（与 recall_quality 的 trap 语义同源）。
    """
    top = [str(cid) for cid in list(rankedIds or [])[: max(0, int(k))]]
    support = {str(cid) for cid in (supportIds or []) if str(cid)}
    decoys = {str(cid) for cid in (decoyIds or []) if str(cid)}

    supportRanks = [index + 1 for index, cid in enumerate(top) if cid in support]
    decoyRanks = [index + 1 for index, cid in enumerate(top) if cid in decoys]
    firstSupport = supportRanks[0] if supportRanks else 0
    firstDecoy = decoyRanks[0] if decoyRanks else 0
    supportFound = len({cid for cid in top if cid in support})
    need = min(SUPPORT_COVERAGE_MIN, len(support)) if support else 0
    return {
        "hit": bool(firstSupport),
        "rank": firstSupport,
        "mrr": (1.0 / firstSupport) if firstSupport else 0.0,
        "support_found": supportFound,
        "support_coverage": bool(support) and supportFound >= need,
        "trap_fail": bool(firstDecoy) and (not firstSupport or firstDecoy < firstSupport),
    }


def _armReport(
    armName: str,
    perQuery: List[Dict[str, Any]],
    latencies: Sequence[float],
    k: int,
) -> Dict[str, Any]:
    """把逐题读数聚成臂读数；trap_fail 键排在 hit/mrr 之前（trap-first）。"""
    count = len(perQuery)
    metrics: Dict[str, Any] = {
        "n": count,
        "trap_fail": sum(1 for row in perQuery if row["trap_fail"]),
        "hit_at_k": (
            sum(1 for row in perQuery if row["hit"]) / count if count else 0.0
        ),
        "mrr": sum(row["mrr"] for row in perQuery) / count if count else 0.0,
        "support_coverage": (
            sum(1 for row in perQuery if row["support_coverage"]) / count
            if count else 0.0
        ),
        "latency_ms_mean": (
            sum(latencies) / len(latencies) if latencies else 0.0
        ),
    }
    return {
        "arm": armName,
        "status": "ok" if count else "empty",
        "k": int(k),
        "metrics": metrics,
        "per_query": perQuery,
    }


def _datasetOf(payload: Dict[str, Any]) -> Dict[str, Any]:
    """兼容 `generate_items(...)["dataset"]` 与冻结 fixture 两种外层。"""
    inner = payload.get("dataset")
    return inner if isinstance(inner, dict) else payload


def _itemsOf(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [dict(item) for item in (_datasetOf(payload).get("items") or [])]


def _corpusOf(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [dict(row) for row in (_datasetOf(payload).get("corpus") or [])]


def _frozenMoment(payload: Dict[str, Any]) -> datetime:
    raw = payload.get("frozen_now") if isinstance(payload, dict) else None
    if raw:
        return datetime.fromisoformat(str(raw))
    return datetime.now(timezone.utc)


def freezeMultihopFixture(
    dataset: Dict[str, Any],
    path: str,
    frozenNow: Optional[datetime] = None,
) -> Dict[str, Any]:
    """冻结跨条目语料/题面/时间基准为 JSON fixture（重放只读这一份）。

    不复用 `recall_quality.freeze_fixture`：它的 queries 是单 gold 四元组
    （category/query/expected/confusable），没有多 support/decoy 字段；硬塞会逼
    `replay_worker` 改 schema（不在本卡文件域）。冻结语义与 E1 同口径——固定
    时间基准 + 固定 id + 固定打分时钟，装置直接复用 `build_seeded_manager` /
    `make_engine`，不另建一套播种逻辑。
    """
    inner = _datasetOf(dataset)
    moment = frozenNow or datetime.now(timezone.utc)
    fixture = {
        "schema_version": MULTIHOP_FIXTURE_VERSION,
        "frozen_now": moment.isoformat(),
        "name": str(inner.get("name") or ""),
        "description": str(inner.get("description") or ""),
        "corpus": [dict(row) for row in (inner.get("corpus") or [])],
        "items": [dict(item) for item in (inner.get("items") or [])],
    }
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(fixture, handle, ensure_ascii=False)
    return fixture


def loadMultihopFixture(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as handle:
        fixture = json.load(handle)
    if fixture.get("schema_version") != MULTIHOP_FIXTURE_VERSION:
        raise ValueError(
            "多跳 fixture 版本不匹配：期望 %d，得到 %r"
            % (MULTIHOP_FIXTURE_VERSION, fixture.get("schema_version"))
        )
    return fixture


def buildMemoryRows(dataset: Dict[str, Any]) -> List[tuple]:
    """把 fixture 语料摊成 `build_seeded_manager` 的行（块 id 作记忆 id）。

    温度/空闲天数/访问次数按语料序确定性分配——冻结重放不得引入第二套随机源。
    """
    rows: List[tuple] = []
    for index, chunk in enumerate(_corpusOf(dataset)):
        chunkId = str(chunk.get("chunk_id") or "").strip()
        text = str(chunk.get("text") or "").strip()
        if not chunkId or not text:
            continue
        rows.append((
            chunkId,
            text,
            60.0,
            float((index % 7) + 1),
            int(index % 4),
            40.0,
            "active",
        ))
    return rows


def evaluateMemoryArm(
    dataset: Dict[str, Any],
    dbPath: str,
    k: int = DEFAULT_TOP_K,
    frozenNow: Optional[datetime] = None,
    warmupRounds: int = 1,
) -> Dict[str, Any]:
    """记忆侧 A 臂：生产同款融合召回，语料=fixture chunk（id 固定）。"""
    from neurova.benchmark import recall_quality as rq

    items = _itemsOf(dataset)
    rows = buildMemoryRows(dataset)
    if not items or not rows:
        return {
            "arm": "memory",
            "status": "empty_dataset",
            "k": int(k),
            "metrics": None,
            "per_query": [],
            "reason": "fixture 缺题面或语料，无法跑记忆侧召回",
        }
    moment = frozenNow or _frozenMoment(dataset)
    manager, roleToId, _ = rq.build_seeded_manager(
        str(dbPath), "C", rows=rows, now_override=moment, fixed_ids=True,
    )
    engine = rq.make_engine(manager, clock=lambda: moment)
    # 预热丢弃首跑懒初始化效应（与 recall_quality 的评测协议同口径）
    for _ in range(max(0, int(warmupRounds))):
        for item in items:
            engine.recall(str(item.get("query") or ""), limit=k)

    reverseIds = {memoryId: chunkId for chunkId, memoryId in roleToId.items()}
    perQuery: List[Dict[str, Any]] = []
    latencies: List[float] = []
    for item in items:
        query = str(item.get("query") or "")
        started = time.perf_counter()
        result = engine.recall(query, limit=k)
        latencies.append((time.perf_counter() - started) * 1000.0)
        ranked = [
            reverseIds.get(str(memory.memory_id), str(memory.memory_id))
            for memory in result.recalled_memories[:k]
        ]
        row = computeMultihopMetrics(
            ranked,
            item.get("support_chunk_ids") or [],
            item.get("decoy_chunk_ids") or [],
            k,
        )
        row.update({"query": query, "ranked_ids": ranked})
        perQuery.append(row)
    return _armReport("memory", perQuery, latencies, k)


def evaluateOracleArm(dataset: Dict[str, Any], k: int = DEFAULT_TOP_K) -> Dict[str, Any]:
    """D 臂（上限）：全部 support 入上下文，支撑覆盖率与陷阱判定本身正确。"""
    perQuery: List[Dict[str, Any]] = []
    for item in _itemsOf(dataset):
        support = [str(cid) for cid in (item.get("support_chunk_ids") or [])]
        decoys = [str(cid) for cid in (item.get("decoy_chunk_ids") or [])]
        effectiveK = max(int(k), len(support))
        ranked = support + decoys
        row = computeMultihopMetrics(ranked, support, decoys, effectiveK)
        row.update({"query": str(item.get("query") or ""), "ranked_ids": ranked})
        perQuery.append(row)
    report = _armReport("oracle", perQuery, [], k)
    if perQuery:
        report["oracle_k"] = max(
            max(int(k), len(item.get("support_chunk_ids") or []))
            for item in _itemsOf(dataset)
        )
    else:
        report["oracle_k"] = int(k)
    return report


def _adaptiveArmStub() -> Dict[str, Any]:
    return {
        "arm": "memory_adaptive",
        "status": "not_wired",
        "metrics": None,
        "per_query": [],
        "adaptive": True,
        "reason": _ADAPTIVE_NOT_WIRED_REASON,
    }


def seedGraphFacts(
    store: Any,
    triples: Sequence[Dict[str, Any]],
    agentId: str,
    tenantId: str = "default",
    category: str = "",
    recordedAt: Optional[str] = None,
) -> Dict[tuple, str]:
    """把 `{subject, attribute|predicate, value|object}` 种入权威事实底座。

    返回 `(subject, predicate, object) -> fact_id`。中间实体（作为客体又一次
    成为主体）由各自的三元组顺带建主体行——走查的递归段要靠这条主体行接力。
    """
    factIds: Dict[tuple, str] = {}
    for triple in triples or []:
        subject = str(triple.get("subject") or "").strip()
        predicate = str(triple.get("attribute") or triple.get("predicate") or "").strip()
        rawValue = triple.get("value")
        if rawValue is None:
            rawValue = triple.get("object")
        value = str(rawValue if rawValue is not None else "").strip()
        if not subject or not predicate or not value:
            continue
        subjectKey = store.upsertSubject(agentId, subject, tenantId=tenantId)
        content = str(triple.get("content") or f"{subject} 的 {predicate} 是 {value}")
        factId = store.upsertFact(
            agentId,
            subjectKey,
            predicate,
            value,
            content,
            tenantId=tenantId,
            category=category,
            confidence=float(triple.get("confidence") or 0.9),
            recordedAt=recordedAt,
        )
        factIds[(subject, predicate, value)] = factId
    return factIds


def evaluateGraphArm(
    store: Any,
    cases: Sequence[Dict[str, Any]],
    k: int = 8,
    agentId: Optional[str] = None,
    tenantId: str = "default",
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """知识侧 C 臂：`GraphFactWalker` 走查 seeded `knowledge_facts`。

    每个用例：`{"query": str, "support_fact_ids": [...], "decoy_fact_ids": [...]}`。
    support/decoy 都是 **fact id**（不是 chunk id）；walker 只回 hop≥2 的叶子，
    用例必须按两跳链构造。
    """
    from neurova.knowledge.foundation.graph_walk import GraphFactWalker

    walker = GraphFactWalker(store, agentId=agentId)
    perQuery: List[Dict[str, Any]] = []
    latencies: List[float] = []
    for case in cases or []:
        query = str(case.get("query") or "")
        support = [str(fid) for fid in (case.get("support_fact_ids") or []) if str(fid)]
        decoys = [str(fid) for fid in (case.get("decoy_fact_ids") or []) if str(fid)]
        started = time.perf_counter()
        hops = walker.walkFromQuery(
            query, limit=k, now=now, tenantId=tenantId or "default",
        )
        latencies.append((time.perf_counter() - started) * 1000.0)
        ranked = [
            str(hop.get("id") or "")
            for hop in (hops or [])[:k]
        ]
        row = computeMultihopMetrics(ranked, support, decoys, k)
        row.update({"query": query, "ranked_ids": ranked})
        perQuery.append(row)
    report = _armReport("graph", perQuery, latencies, k)
    report["walker"] = "GraphFactWalker"
    return report


def runMultihopEval(
    dataset: Dict[str, Any],
    dbPath: str,
    k: int = DEFAULT_TOP_K,
    graphStore: Any = None,
    graphCases: Optional[Sequence[Dict[str, Any]]] = None,
    graphAgentId: Optional[str] = None,
    graphTenantId: str = "default",
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """四臂评测总入口：A 记忆侧 / B adaptive（未接线如实标注）/ C 图 / D 上限。"""
    items = _itemsOf(dataset)
    report: Dict[str, Any] = {
        "n_items": len(items),
        "k": int(k),
        "arms": {},
        "adaptive_delta": None,
    }
    report["arms"]["memory"] = evaluateMemoryArm(dataset, dbPath, k=k)
    report["arms"]["memory_adaptive"] = _adaptiveArmStub()
    if not graphCases:
        report["arms"]["graph"] = {
            "arm": "graph",
            "status": "skipped_no_graph_cases",
            "metrics": None,
            "per_query": [],
            "reason": (
                "图臂需要显式的两跳链用例（support 为 fact id）；"
                "未提供 graphCases 时不产出伪零分"
            ),
        }
    elif graphStore is None:
        report["arms"]["graph"] = {
            "arm": "graph",
            "status": "skipped_no_graph_store",
            "metrics": None,
            "per_query": [],
            "reason": "图臂需要种入 knowledge_facts 的底座句柄（graphStore 未提供）",
        }
    else:
        report["arms"]["graph"] = evaluateGraphArm(
            graphStore,
            graphCases,
            k=k,
            agentId=graphAgentId,
            tenantId=graphTenantId,
            now=now,
        )
    report["arms"]["oracle"] = evaluateOracleArm(dataset, k=k)
    return report
