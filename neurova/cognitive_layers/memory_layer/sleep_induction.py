"""睡眠归纳相位（T2）——深睡/休眠窗口内的 LLM schema 归纳。

记忆双过程研究（arXiv:2606.09483）System2 的启发：夜间引擎在"整理"之外还要做"归纳"——
从尚未被上层结构引用的事实里，按主题聚簇并归纳出行为规律（schema），供
后续检索浮出。本模块把这一相位装进本仓既有的睡眠窗口（IdleTimeTracker 的
deep_sleep/hibernate 触发点），不新增后台链路。

纪律（方案文档总原则）：
- **门控默认开**：治理设置 ``sleep_induction_enabled`` 默认 True；env
  ``NEUROVA_SLEEP_INDUCTION`` 显式 ``0`` 可关，``1`` 强制开。关闭时本相位
  整体直通，行为与旧默认关一致；LLM 客户端缺席时直接短路（不选材、不扫质心）；
- **产物必带证据回指**：每个 schema 节点的 metadata.evidence 落源记忆 id；
- **按隔离三元组分桶**：聚类绝不跨 (agent, neuser, user) 作用域——
  alice 的事实归纳不出 bob 的 schema；
- **读路径零 LLM**：本模块只在睡眠窗口被调用，召回面不引入模型调用；
- **fail-soft**：LLM 单簇失败只跳过该簇并如实计数，绝不阻断整理主流程。

产物落点 = T4b 收口后的统一依赖图（``get_dependency_graph()``），实体类型
``schema``，检索面（/neuron API 与 T3 的行为匹配浮出）据此消费。
"""

from __future__ import annotations

import json
import re
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from neurova.core.logger import get_logger
from neurova.core.vector_math import cosineSimilarity
from neurova.cognitive_layers.memory_layer.observation_contract import (
    ObservationContractError,
    contractObservationMetadata,
    recordConsolidatedObservation,
)

logger = get_logger(__name__)

#: 门控环境变量（默认开；显式 "0" 关闭，"1" 强制开）
INDUCTION_ENV = "NEUROVA_SLEEP_INDUCTION"

#: 簇内最少事实数（低于此数不成簇——单条事实没有"规律"可归纳）
INDUCTION_MIN_CLUSTER = 2

#: 每周期 schema 产量上限（LLM 预算闸）
INDUCTION_MAX_SCHEMAS_PER_CYCLE = 8

#: 同簇相似度下限（语义近邻；区别于睡眠去重的"近等价" 0.98——归纳要的是
#: 同主题，不是同一条事实的重复记录。0.75 经真嵌入实测标定：同主题句对
#: ≈0.84-0.86，无关句对通常 <0.5）
INDUCTION_COSINE_THRESHOLD = 0.75

#: 单周期选材上限（超出按温度优先取舍，余量如实计入 deferred）
INDUCTION_MAX_CANDIDATES = 400

#: 归纳 LLM 调用提示词（要求严格 JSON，便于确定性解析）。kind 供 T5 identity
#: 打标；intention 供 T6 意图节点（可选，没有则空串）。
INDUCTION_PROMPT = (
    "以下是从同一用户记忆中聚出的一组事实。请归纳它们共同体现的行为规律或"
    "稳定偏好，输出严格 JSON（不要多余文字）：\n"
    '{"name": "<4-12 字的模式名>", "pattern": "<一句话规律描述>", '
    '"kind": "identity 或 behavior（这组事实在说用户是谁/其稳定偏好=identity；'
    "一般行为规律=behavior）\", "
    '"intention": "<可选：这组事实提示的、值得主动跟进的未来事项；没有则空串>"}\n'
    "事实清单：\n"
)

#: 依赖图上 schema 实体的类型标识
SCHEMA_ENTITY_TYPE = "schema"

#: core schema 实体类型（T3 跨域碰撞归纳产物）
CORE_SCHEMA_ENTITY_TYPE = "core_schema"

#: 行为相似阈值（θ_beh=0.72）：行为描述嵌入余弦须超过
BEHAVIOR_COSINE_THRESHOLD = 0.72

#: 语义遥远阈值（θ_sem 本仓标定值 0.40）：证据话题嵌入余弦须低于
#: （行为像、话题远）。0.65 经真嵌入（bge-small-zh-v1.5，512 维）实测标定：
#: 无关话题句对 ≈0.52，同话题句对 ≈0.84+——0.40 在该嵌入空间会把所有对
#: 都判成"话题不远"而恒空扫。
SEMANTIC_COSINE_THRESHOLD = 0.65

#: core 节点 evidence 并集上限（有界内嵌）
CORE_EVIDENCE_CAP = 50

#: T3 core 归纳提示词（成员规律 → 更高层通用模式）
CORE_INDUCTION_PROMPT = (
    "以下是几个不同生活域里的行为规律，它们在行为上同构（话题不同）。请归纳一个"
    "更高层的通用模式，输出严格 JSON（不要多余文字）：\n"
    '{"name": "<4-12 字的通用模式名>", "pattern": "<一句话通用规律>"}\n'
    "成员规律：\n"
)

_JSON_RE = re.compile(r"\{.*\}", re.DOTALL)

_TRUTHY = ("1", "true", "on", "yes")


def sleepInductionEnabled() -> bool:
    """门控读取——治理开关单一优先级口径（resolve_flag）：

    env ``NEUROVA_SLEEP_INDUCTION`` 显式 "0"/"1" 强制覆盖 > 治理设置页
    ``sleep_induction_enabled`` > 默认开。治理页开关即本键（前端
    /governance/settings 读写），环境变量保留作运维强制通道。
    """
    from neurova.security.governance_settings import resolve_flag

    return resolve_flag("sleep_induction_enabled", INDUCTION_ENV)


def get_dependency_graph_safe():
    """统一图的单例取法（失败返回 None，选材退化为"无既有 schema"）。"""
    try:
        from neurova.cognitive_layers.memory_layer.dependency_graph import (
            get_dependency_graph,
        )

        return get_dependency_graph()
    except Exception as e:  # noqa: BLE001
        logger.debug("依赖图单例不可用: %s", e)
        return None


def _scopeKey(row: Dict[str, Any]) -> Tuple[str, str, str, str]:
    from neurova.collaboration.memory_scope import scope_from_metadata

    return (
        str(row.get("agent_id") or "default"),
        str(row.get("neuser_id") or "default"),
        str(row.get("user_id") or "default"),
        scope_from_metadata(row.get("metadata") or {}),
    )


def _existingEvidenceIds(graph: Any) -> set:
    """既有 schema 节点已引用的事实 id 集合（这些事实不再重复参选）。"""
    covered: set = set()
    if graph is None:
        return covered
    try:
        for entity in graph.entities.values():
            if getattr(entity, "entity_type", "") != SCHEMA_ENTITY_TYPE:
                continue
            for eid in (getattr(entity, "metadata", None) or {}).get("evidence") or []:
                covered.add(str(eid))
    except Exception as e:  # noqa: BLE001 - 图读取失败按"无既有 schema"处理
        logger.debug("既有 schema 证据索引读取失败: %s", e)
    return covered


def _existingPatterns(graph: Any) -> Dict[Optional[Tuple[str, str, str, str]], set]:
    """既有 schema 的 pattern 归一集合，按四元作用域分桶。"""
    patterns: Dict[Optional[Tuple[str, str, str, str]], set] = defaultdict(set)
    if graph is None:
        return patterns
    try:
        for entity in graph.entities.values():
            if getattr(entity, "entity_type", "") != SCHEMA_ENTITY_TYPE:
                continue
            pattern = str((getattr(entity, "metadata", None) or {}).get("pattern") or "")
            if not pattern.strip():
                continue
            scope = _nodeScope(entity)
            key = scope if scope is not None else None
            patterns[key].add("".join(pattern.split()).lower())
    except Exception as e:  # noqa: BLE001
        logger.debug("既有 pattern 索引读取失败: %s", e)
    return patterns


def selectInductionCandidates(
    manager: Any, graph: Any = None
) -> Dict[Tuple[str, str, str, str], List[Dict[str, Any]]]:
    """选材：活跃、有嵌入、未被既有 schema 证据引用的事实，按四元作用域分桶。

    使用系统面 ``get_all_memories()``（睡眠窗口本就是后台系统上下文），
    分桶保证归纳不跨作用域。``graph`` 缺省取模块单例。
    """
    if graph is None:
        graph = get_dependency_graph_safe()
    rows = manager.get_all_memories() or []
    covered = _existingEvidenceIds(graph)
    buckets: Dict[Tuple[str, str, str, str], List[Dict[str, Any]]] = defaultdict(list)
    for row in rows:
        if not isinstance(row, dict):
            continue
        if str(row.get("lifecycle_stage") or "active").lower() != "active":
            continue  # 退役行不参选（与睡眠整理的退役口径一致）
        # C1：triage 分级过滤——chatter/restates 行不进归纳篮子（增量巩固的
        # 写入瞬间定级在此消费；未标记行按 change_or_new 处理，宁可多归纳
        # 不静默漏）
        triage_kind = (row.get("metadata") or {}).get("_triage", {}).get("kind")
        if triage_kind in ("chatter", "restates"):
            continue
        embedding = row.get("embedding") or []
        if not isinstance(embedding, (list, tuple)) or len(embedding) == 0:
            continue  # 无嵌入无法聚类
        if str(row.get("id") or "") in covered:
            continue  # 已被既有 schema 引用
        buckets[_scopeKey(row)].append(row)
    # 温度优先取舍（与联想线索冷启动同一取舍观：先保最"热"的）；
    # HS-08：按作用域策略 maxCandidates 截断（缺省回退具名常量）。
    for scope, bucket in buckets.items():
        bucket.sort(key=lambda r: float(r.get("temperature") or 0.0), reverse=True)
        policy = _effectiveConsolidationPolicy(scope)
        cap = int(policy.get("maxCandidates") or INDUCTION_MAX_CANDIDATES)
        if len(bucket) > cap:
            del bucket[cap:]
    return dict(buckets)


def _effectiveConsolidationPolicy(scope) -> Dict[str, Any]:
    """HS-08：读作用域巩固策略（失败回退现有具名常量，不阻断旧链）。"""
    try:
        from neurova.cognitive_layers.memory_layer.consolidation_policy import (
            effectiveConsolidationPolicy,
        )

        return effectiveConsolidationPolicy(scope)
    except Exception as e:  # noqa: BLE001
        logger.debug("巩固策略读取失败（回退默认）: %s", e)
        return {
            "mission": None,
            "maxSchemasPerCycle": INDUCTION_MAX_SCHEMAS_PER_CYCLE,
            "maxCandidates": INDUCTION_MAX_CANDIDATES,
            "tokenBudget": None,
            "overridden": False,
        }


def _scopePolicyKey(scope) -> str:
    try:
        from neurova.cognitive_layers.memory_layer.consolidation_policy import (
            scopePolicyKey,
        )

        return scopePolicyKey(scope)
    except Exception:  # noqa: BLE001
        from .entity_normalization import normalizeScope

        return json.dumps(list(normalizeScope(scope)), ensure_ascii=False, separators=(",", ":"))


def _consolidationPolicyStats(scope) -> Dict[str, Any]:
    try:
        from neurova.cognitive_layers.memory_layer.consolidation_policy import (
            consolidationPolicyStats,
        )

        return consolidationPolicyStats(scope)
    except Exception:  # noqa: BLE001
        policy = _effectiveConsolidationPolicy(scope)
        return {
            "maxSchemasPerCycle": int(policy["maxSchemasPerCycle"]),
            "maxCandidates": int(policy["maxCandidates"]),
            "tokenBudget": policy.get("tokenBudget"),
            "missionSet": bool(policy.get("mission")),
            "source": "override" if policy.get("overridden") else "default",
        }


def _estimatePromptTokens(text: str) -> int:
    """HS-08：提示词 token 估算走统一估算单源。"""
    try:
        from neurova.context.token_estimator import estimate_tokens

        return max(1, int(estimate_tokens(str(text or ""))))
    except Exception:  # noqa: BLE001 - 估算器缺席时保守按字长近似
        return max(1, len(str(text or "")) // 4)


def _emptyReconcileSummary() -> Dict[str, Any]:
    return {
        "enabled": False,
        "merged": 0,
        "conflicts": 0,
        "llm_confirmed": 0,
        "llm_rejected": 0,
    }


def _reconcilePhase(
    graph: Any,
    manager: Any,
    scope: Optional[Tuple[str, str, str, str]] = None,
    llm_fn: Optional[Callable[[str], str]] = None,
) -> Dict[str, Any]:
    """HS-09：近重复对账相位（同作用域；确定性零 LLM；失败不阻断归纳）。"""
    try:
        from neurova.cognitive_layers.memory_layer.near_duplicate_reconcile import (
            memoryReconcileEnabled,
            reconcileAllObservationScopes,
            reconcileNearDuplicateObservations,
        )

        if not memoryReconcileEnabled():
            return {"enabled": False, "merged": 0, "mergedPairs": [], "conflicts": [],
                    "llm_confirmed": 0, "llm_rejected": 0}
        if scope is not None:
            return reconcileNearDuplicateObservations(
                graph, scope, manager=manager, llm_fn=llm_fn,
            )
        return reconcileAllObservationScopes(graph, manager=manager, llm_fn=llm_fn)
    except Exception as e:  # noqa: BLE001 - 对账故障不阻断归纳主链
        logger.warning("近重复对账失败（不阻断归纳）: %s", e)
        return {"enabled": False, "merged": 0, "mergedPairs": [], "conflicts": [],
                "llm_confirmed": 0, "llm_rejected": 0}


def _reconcileSummary(result: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(result, dict):
        return _emptyReconcileSummary()
    conflicts = result.get("conflicts")
    return {
        "enabled": bool(result.get("enabled")),
        "merged": int(result.get("merged") or 0),
        "conflicts": len(conflicts) if isinstance(conflicts, list) else int(conflicts or 0),
        "llm_confirmed": int(result.get("llm_confirmed") or 0),
        "llm_rejected": int(result.get("llm_rejected") or 0),
    }


def _mergeReconcileStats(base: Dict[str, Any], extra: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "enabled": bool(base.get("enabled")) or bool(extra.get("enabled")),
        "merged": int(base.get("merged", 0)) + int(extra.get("merged", 0)),
        "conflicts": int(base.get("conflicts", 0)) + int(extra.get("conflicts", 0)),
        "llm_confirmed": int(base.get("llm_confirmed", 0)) + int(extra.get("llm_confirmed", 0)),
        "llm_rejected": int(base.get("llm_rejected", 0)) + int(extra.get("llm_rejected", 0)),
    }


def clusterRecords(rows: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """贪心语义聚类：与簇代表余弦达阈值即入簇，否则自立新簇。"""
    clusters: List[List[Dict[str, Any]]] = []
    for row in rows:
        embedding = list(row.get("embedding") or [])
        best: Optional[List[Dict[str, Any]]] = None
        best_sim = 0.0
        for cluster in clusters:
            rep = list(cluster[0].get("embedding") or [])
            sim = _safeCosine(embedding, rep)
            if sim is None or sim < INDUCTION_COSINE_THRESHOLD:
                continue
            if sim > best_sim:
                best_sim = sim
                best = cluster
        if best is not None:
            best.append(row)
        else:
            clusters.append([row])
    return clusters


def _parseSchemaResponse(text: str) -> Optional[Dict[str, str]]:
    """从模型回复里取严格 JSON 的 name/pattern/kind/intention（容忍前后杂质）。

    kind 非法/缺省回落 "behavior"（T5：只有明确判为 identity 才打身份标）；
    intention 为可选字段（T6：空串/缺失=无意图节点）。
    """
    if not text:
        return None
    match = _JSON_RE.search(str(text))
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except (ValueError, TypeError):
        return None
    name = str(data.get("name") or "").strip()
    pattern = str(data.get("pattern") or "").strip()
    if not name or not pattern:
        return None
    kind = str(data.get("kind") or "").strip().lower()
    if kind not in ("behavior", "identity"):
        kind = "behavior"
    intention = str(data.get("intention") or "").strip()
    return {"name": name, "pattern": pattern, "kind": kind, "intention": intention}


def _buildInductionPrompt(cluster: List[Dict[str, Any]], *, mission: str = "") -> str:
    """构造单簇归纳提示词（HS-08：mission 只进本作用域提示词，与事实同块）。"""
    listing = "\n".join(
        f"- {row.get('id')}: {str(row.get('content') or '')[:200]}"
        for row in cluster
    )
    missionText = str(mission or "").strip()
    missionBlock = (
        f"本次巩固目标（仅当前作用域）：{missionText}\n" if missionText else ""
    )
    return missionBlock + INDUCTION_PROMPT + listing


def induceSchemaForCluster(
    cluster: List[Dict[str, Any]],
    llm_fn: Callable[[str], str],
    *,
    mission: str = "",
    scope: Any = None,
) -> Optional[Dict[str, str]]:
    """对一簇事实做一次 LLM 归纳；任何失败返回 None（调用方跳过该簇）。"""
    import time as _time

    from neurova.cognitive_layers.memory_layer.llm_request_ledger import (
        PURPOSE_SLEEP_INDUCTION,
        STATUS_FAILED,
        STATUS_OK,
        classifyLlmError,
        recordLlmRequest,
    )

    if llm_fn is None:
        return None
    prompt = _buildInductionPrompt(cluster, mission=mission)
    t0 = _time.monotonic()
    try:
        response = llm_fn(prompt)
    except Exception as e:  # noqa: BLE001 - 单簇归纳失败不阻断睡眠链
        recordLlmRequest(
            purpose=PURPOSE_SLEEP_INDUCTION, model="llm_fn",
            latency_ms=(_time.monotonic() - t0) * 1000.0,
            status=STATUS_FAILED, error_kind=classifyLlmError(e),
            prompt=prompt, scope=scope,
        )
        logger.warning("睡眠归纳：单簇 LLM 调用失败（跳过该簇）: %s", e)
        return None
    recordLlmRequest(
        purpose=PURPOSE_SLEEP_INDUCTION, model="llm_fn",
        latency_ms=(_time.monotonic() - t0) * 1000.0,
        status=STATUS_OK, prompt=prompt, reply=response, scope=scope,
    )
    return _parseSchemaResponse(response)


def runSleepInduction(
    manager: Any,
    llm_fn: Optional[Callable[[str], str]],
    graph: Any = None,
    *,
    max_schemas: Optional[int] = None,
    scope: Optional[Tuple[str, str, str, str]] = None,
) -> Dict[str, Any]:
    """执行一次睡眠归纳相位（深睡/休眠触发点调用；门控关闭时直通）。

    Returns:
        如实计数：enabled/candidates/clusters/schemas/deferred/dedup_skipped/
        failed/max_schemas；entities 为本轮新写的图节点（测试与日志用）。
    """
    stats: Dict[str, Any] = {
        "enabled": sleepInductionEnabled(),
        "skipped_no_llm": False,
        "candidates": 0,
        "clusters": 0,
        "schemas": 0,
        "deferred": 0,
        "dedup_skipped": 0,
        "failed": 0,
        "source_lost": 0,
        "identity_tagged": 0,
        "intentions": 0,
        "token_deferred": 0,
        "token_used": {},
        "policies": {},
        "reconciled": _emptyReconcileSummary(),
        "max_schemas": int(max_schemas) if max_schemas is not None else INDUCTION_MAX_SCHEMAS_PER_CYCLE,
        "entities": [],
    }
    if not stats["enabled"] or manager is None:
        return stats
    if llm_fn is None:
        # LLM 缺席时逐簇归纳必全失败——选材/聚类/嵌入扫描都是白跑。
        # 如实短路并留计数，不把"没有 LLM"伪装成 failed。
        stats["skipped_no_llm"] = True
        logger.info("睡眠归纳：LLM 客户端缺席，本周期跳过选材与归纳")
        return stats
    if graph is None:
        graph = get_dependency_graph_safe()
    if graph is None:
        logger.warning("睡眠归纳：依赖图不可用，本周期跳过")
        return stats

    buckets = selectInductionCandidates(manager, graph)
    requestedScope = scope
    if scope is not None:
        selectedScope = tuple(str(value or "") for value in scope)
        if len(selectedScope) != 4 or not all(selectedScope):
            raise ValueError("睡眠归纳作用域必须为四元组")
        buckets = {key: rows for key, rows in buckets.items() if key == selectedScope}
    # HS-09：批次开始前对账既有近重复产物（确定性零 LLM；scope=None 扫全部作用域）
    stats["reconciled"] = _reconcileSummary(
        _reconcilePhase(graph, manager, requestedScope, llm_fn)
    )
    existing_patterns = _existingPatterns(graph)
    written = 0
    policiesByScope: Dict[Any, Dict[str, Any]] = {}
    statsPolicies: Dict[str, Dict[str, Any]] = {}
    for scopeKey in buckets.keys():
        policiesByScope[scopeKey] = _effectiveConsolidationPolicy(scopeKey)
        statsPolicies[_scopePolicyKey(scopeKey)] = _consolidationPolicyStats(scopeKey)
    stats["policies"] = statsPolicies
    baseGlobalCap = (
        int(max_schemas) if max_schemas is not None else INDUCTION_MAX_SCHEMAS_PER_CYCLE
    )
    globalCap = baseGlobalCap
    if max_schemas is None and policiesByScope:
        globalCap = max(
            baseGlobalCap,
            max(int(item["maxSchemasPerCycle"]) for item in policiesByScope.values()),
        )
        stats["max_schemas"] = max(
            min(globalCap, int(item["maxSchemasPerCycle"]))
            for item in policiesByScope.values()
        )
    else:
        stats["max_schemas"] = baseGlobalCap
    writtenByScope: Dict[Any, int] = defaultdict(int)
    tokenUsedByScope: Dict[Any, int] = {}

    for scope, rows in sorted(buckets.items()):
        policy = policiesByScope.get(scope) or _effectiveConsolidationPolicy(scope)
        mission = str(policy.get("mission") or "")
        tokenBudget = policy.get("tokenBudget")
        scopeCap = min(
            globalCap,
            int(policy.get("maxSchemasPerCycle") or INDUCTION_MAX_SCHEMAS_PER_CYCLE),
        )
        clusters = [
            c for c in clusterRecords(rows) if len(c) >= INDUCTION_MIN_CLUSTER
        ]
        stats["clusters"] += len(clusters)
        for cluster in clusters:
            if written >= globalCap or writtenByScope[scope] >= scopeCap:
                stats["deferred"] += 1
                continue
            evidence_ids = [str(row.get("id") or "") for row in cluster]
            # HS-07 源存活校验（批次开始前）：证据源已失效（删/软删/取代）→ 中止该批
            if _freshnessEnabled() and not _sourcesAlive(manager, scope, evidence_ids):
                stats["source_lost"] += 1
                continue
            promptTokens = _estimatePromptTokens(
                _buildInductionPrompt(cluster, mission=mission)
            )
            usedTokens = tokenUsedByScope.get(scope, 0)
            if tokenBudget is not None and usedTokens + promptTokens > int(tokenBudget):
                stats["token_deferred"] += 1
                continue
            tokenUsedByScope[scope] = usedTokens + promptTokens
            parsed = induceSchemaForCluster(cluster, llm_fn, mission=mission, scope=scope)
            if parsed is None:
                stats["failed"] += 1
                continue
            normalized = "".join(parsed["pattern"].split()).lower()
            if normalized in existing_patterns.get(scope, set()) or normalized in existing_patterns.get(None, set()):
                stats["dedup_skipped"] += 1
                continue
            agent_id, neuser_id, user_id = scope[:3]
            entity_id = f"schema:{agent_id}:{uuid.uuid4().hex[:12]}"
            with _scopeWriteLock(scope):
                # HS-07 源存活校验（提交前，持作用域写集锁）：LLM 期间源失效 → 不写图
                if _freshnessEnabled() and not _sourcesAlive(manager, scope, evidence_ids):
                    stats["source_lost"] += 1
                    continue
                try:
                    entityNode = _makeSchemaEntity(entity_id, parsed, cluster, scope)
                except ObservationContractError as e:
                    logger.warning("睡眠归纳：schema 契约校验失败（跳过该簇）: %s", e)
                    stats["failed"] += 1
                    continue
                if not graph.add_entity(entityNode):
                    stats["failed"] += 1
                    continue
                stored = graph.get_entity(entity_id, scope=scope)
                if stored is None:  # add_entity 报成功但取不到——按失败处理，不装作写入了
                    stats["failed"] += 1
                    continue
                try:
                    recordConsolidatedObservation(
                        stored, manager=manager, description="sleep_induction:schema",
                        author="sleep_induction",
                    )
                except Exception as e:  # noqa: BLE001 - 版本快照/契约盖章失败不阻断归纳
                    logger.warning("睡眠归纳：观察态记录失败（不阻断）: %s", e)
            existing_patterns.setdefault(scope, set()).add(normalized)
            stats["entities"].append(stored)
            written += 1
            writtenByScope[scope] += 1
            stats["schemas"] = written
            # T5：identity 簇的证据行打标（晋升门的身份硬信号来源）
            if stored.metadata.get("kind") == "identity":
                stats["identity_tagged"] += _tagEvidenceAsIdentity(manager, cluster)
            # T6：可选 intention → 独立图节点（证据回指 + 关联 schema）
            intention = parsed.get("intention") or ""
            if intention:
                node = _writeIntentionNode(graph, intention, cluster, scope, stored.id)
                if node is not None:
                    stats["intentions"] += 1

    stats["candidates"] = sum(len(rows) for rows in buckets.values())
    stats["token_used"] = {
        _scopePolicyKey(scopeKey): int(used)
        for scopeKey, used in tokenUsedByScope.items()
    }
    # HS-09：本批写出新产物后收尾对账，把新产物与既有近重复产物并入同一条
    if written > 0:
        stats["reconciled"] = _mergeReconcileStats(
            stats["reconciled"],
            _reconcileSummary(_reconcilePhase(graph, manager, requestedScope, llm_fn)),
        )
    logger.info(
        "睡眠归纳完成: 候选 %s / 簇 %s / 新 schema %s（上限 %s，顺延 %s，"
        "去重跳过 %s，失败 %s）",
        stats["candidates"], stats["clusters"], stats["schemas"],
        stats["max_schemas"], stats["deferred"], stats["dedup_skipped"],
        stats["failed"],
    )
    return stats


def _clusterScope(cluster, scope):
    from .entity_normalization import normalizeScope

    return normalizeScope(scope)


def _freshnessEnabled() -> bool:
    """HS-07 门控（不可用按关闭处理，保持旧行为）。"""
    try:
        from neurova.cognitive_layers.memory_layer.freshness import memoryFreshnessEnabled

        return memoryFreshnessEnabled()
    except Exception:  # noqa: BLE001
        return False


def _sourcesAlive(manager: Any, scope, evidence_ids: List[str]) -> bool:
    """HS-07 证据源存活校验（源仍在同作用域且未失效）。"""
    try:
        from neurova.cognitive_layers.memory_layer.freshness import observationSourcesAlive

        return observationSourcesAlive(manager, scope, evidence_ids)
    except Exception:  # noqa: BLE001 - 校验故障按不可判放行（不误杀旧链）
        return True


def _scopeWriteLock(scope):
    from neurova.cognitive_layers.memory_layer.freshness import scopeWriteLock

    return scopeWriteLock(scope)


def _makeSchemaEntity(entity_id, parsed, cluster, scope):
    """构造 schema 实体（证据回指 + 作用域 + kind + 归纳元信息）。"""
    from neurova.cognitive_layers.memory_layer.dependency_graph import EntityNode

    scope = _clusterScope(cluster, scope)
    agent_id, neuser_id, user_id, chat_scope = scope
    metadata = {
        "pattern": parsed["pattern"],
        "kind": parsed.get("kind") or "behavior",
        "evidence": [str(row.get("id") or "") for row in cluster],
        "scope": list(scope) if chat_scope != "direct" else [agent_id, neuser_id, user_id],
        "induced_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": "sleep_induction",
        "cluster_size": len(cluster),
    }
    return EntityNode(
        id=entity_id,
        name=parsed["name"],
        entity_type=SCHEMA_ENTITY_TYPE,
        agent_id=agent_id, neuser_id=neuser_id, user_id=user_id, chat_scope=chat_scope,
        metadata=contractObservationMetadata(metadata, scope=scope),
    )


def _tagEvidenceAsIdentity(manager: Any, cluster: List[Dict[str, Any]]) -> int:
    """T5：identity 簇的证据行打 ``metadata.is_identity=true``（写入单点）。

    晋升门据此把身份事实优先常驻（复用既有晋升/结晶机制，不动召回热路径）。
    fail-soft：单条打标失败只留日志。
    """
    tagged = 0
    for row in cluster:
        eid = str(row.get("id") or "")
        if not eid or manager is None or not hasattr(manager, "update_memory"):
            continue
        try:
            if manager.update_memory(eid, metadata={"is_identity": True}):
                tagged += 1
        except Exception as e:  # noqa: BLE001 - 打标失败不阻断归纳
            logger.debug("identity 打标失败（%s）: %s", eid, e)
    return tagged


def _writeIntentionNode(
    graph: Any, intention: str, cluster: List[Dict[str, Any]], scope, schema_id: str
) -> Optional[Any]:
    """T6：把归纳出的 intention 落成图节点（证据回指 + 关联 schema）。"""
    if graph is None or not intention:
        return None
    from neurova.cognitive_layers.memory_layer.dependency_graph import EntityNode

    scope = _clusterScope(cluster, scope)
    agent_id, neuser_id, user_id, chat_scope = scope
    node_id = f"intention:{agent_id}:{uuid.uuid4().hex[:12]}"
    if not graph.add_entity(EntityNode(
        id=node_id,
        name=intention[:24],
        entity_type="intention",
        agent_id=agent_id, neuser_id=neuser_id, user_id=user_id, chat_scope=chat_scope,
        metadata={
            "pattern": intention,
            "evidence": [str(row.get("id") or "") for row in cluster],
            "related_schema": schema_id,
            "scope": list(scope) if chat_scope != "direct" else [agent_id, neuser_id, user_id],
            "induced_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "source": "sleep_induction",
        },
    )):
        return None
    return graph.get_entity(node_id)


def buildSyncLlmFn(client: Any) -> Optional[Callable[[str], str]]:
    """把异步 LLM 客户端桥接成睡眠线程可用的同步 ``llm_fn(prompt) -> str``。

    睡眠整理跑在空闲监控线程（无事件循环），客户端 ``generate`` 是协程——
    经 ``run_async_safely``（mem_core 的唯一桥）换新 loop 执行。客户端缺席
    或无 generate 返回 None（调用方跳过归纳，如实降级）。
    """
    if client is None or not hasattr(client, "generate"):
        return None

    def _sync(prompt: str) -> str:
        from neurova.mem_core import run_async_safely

        return run_async_safely(client.generate(prompt))

    return _sync


# ──────────────────────────────────────────────────────────────
# T3 跨域碰撞 sweeper——行为/语义双空间判据 → core schema 归纳
# ──────────────────────────────────────────────────────────────


def _norm(vec: Any) -> float:
    return float(sum(float(x) * float(x) for x in vec)) ** 0.5 if vec else 0.0


def _safeCosine(left: Any, right: Any) -> Optional[float]:
    """零向量安全余弦：任一侧零范数返回 None（不可判，不硬凑 0）。"""
    if not left or not right:
        return None
    na, nb = _norm(left), _norm(right)
    if na <= 0.0 or nb <= 0.0:
        return None
    try:
        return float(cosineSimilarity(list(left), list(right)))
    except Exception:  # noqa: BLE001 - 单对相似度失败按不可判处理
        return None


def _nodeScope(entity):
    scope = (getattr(entity, "metadata", None) or {}).get("scope")
    if isinstance(scope, (list, tuple)) and len(scope) in (3, 4):
        normalized = tuple(str(value) for value in scope)
        return normalized + (str(getattr(entity, "chat_scope", "direct") or "direct"),) if len(normalized) == 3 else normalized
    return None


def _schemaEntitiesByScope(graph: Any) -> Dict[Optional[Tuple[str, str, str, str]], List[Any]]:
    """schema 节点按四元作用域分桶（含 chat_scope）。"""
    by_scope: Dict[Optional[Tuple[str, str, str, str]], List[Any]] = defaultdict(list)
    for entity in graph.entities.values():
        if getattr(entity, "entity_type", "") == SCHEMA_ENTITY_TYPE:
            scope = _nodeScope(entity)
            if scope is not None:
                by_scope[scope].append(entity)
    return by_scope


def _evidenceCentroid(manager: Any, evidence_ids: List[str]) -> Optional[List[float]]:
    """证据事实嵌入的质心（系统面逐条取；取不到的跳过；全缺返回 None）。"""
    if manager is None:
        return None
    centroid: Optional[List[float]] = None
    count = 0
    for eid in evidence_ids:
        try:
            row = manager.get_memory(str(eid), agent_wide=True)
        except Exception:  # noqa: BLE001 - 单条证据缺失不阻断
            row = None
        if not isinstance(row, dict):
            continue
        embedding = row.get("embedding") or []
        if not embedding:
            continue
        if centroid is None:
            centroid = [0.0] * len(embedding)
        if len(embedding) != len(centroid):
            continue  # 维度不齐的证据不进质心（换过嵌入引擎的旧向量）
        for i, x in enumerate(embedding):
            centroid[i] += float(x)
        count += 1
    if centroid is None or count == 0:
        return None
    return [x / count for x in centroid]


def _unionFind(pairs: List[Tuple[str, str]]) -> Dict[str, List[str]]:
    """经典并查集：把碰撞对聚成连通簇（对照批同构）。"""
    parent: Dict[str, str] = {}

    def _find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in pairs:
        parent.setdefault(a, a)
        parent.setdefault(b, b)
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[rb] = ra
    clusters: Dict[str, List[str]] = defaultdict(list)
    for node in list(parent):
        clusters[_find(node)].append(node)
    return clusters


def _coreInductionPrompt(members: List[Any]) -> str:
    listing = "\n".join(
        f"- {getattr(m, 'name', '')}: {str((getattr(m, 'metadata', None) or {}).get('pattern') or '')}"
        for m in members
    )
    return CORE_INDUCTION_PROMPT + listing


def _hierarchicalType():
    """HIERARCHICAL 依赖类型（局部导入防环）。"""
    from neurova.cognitive_layers.memory_layer.dependency_graph import DependencyType

    return DependencyType.HIERARCHICAL


def runCrossDomainSweep(
    manager: Any,
    graph: Any = None,
    *,
    embed_fn: Optional[Callable[[str], List[float]]] = None,
    llm_fn: Optional[Callable[[str], str]] = None,
    behavior_threshold: float = BEHAVIOR_COSINE_THRESHOLD,
    semantic_threshold: float = SEMANTIC_COSINE_THRESHOLD,
    max_cores: int = INDUCTION_MAX_SCHEMAS_PER_CYCLE,
    scope: Optional[Tuple[str, str, str, str]] = None,
) -> Dict[str, Any]:
    """跨域碰撞扫描：行为像（cos>θ_beh）且话题远（cos<θ_sem）的 schema 对
    经 union-find 聚簇后，每簇一次 LLM 归纳出 core schema 节点。

    - 只在**同作用域**内扫（跨作用域永不碰撞——隔离纪律）；
    - 两个空间都高的是平凡冗余对，过滤掉（对照批同款）；
    - 行为嵌入 = schema pattern 的嵌入（T2 归纳提示词本就要求"行为规律"，
      它就是行为描述，不再多花一次 LLM）；话题嵌入 = 证据事实嵌入的质心；
    - fail-soft：LLM/图写失败只计数跳过，绝不抛出阻断睡眠链。
    """
    stats: Dict[str, Any] = {
        "enabled": sleepInductionEnabled(),
        "skipped_no_llm": False,
        "schemas_scanned": 0,
        "collisions": 0,
        "core_schemas": 0,
        "failed": 0,
        "source_lost": 0,
        "reconciled": _emptyReconcileSummary(),
        "max_cores": int(max_cores),
        "entities": [],
    }
    if not stats["enabled"] or graph is None or not callable(embed_fn):
        return stats
    if llm_fn is None:
        # 没有 LLM 时碰撞对无法归纳成 core schema；先扫质心再逐簇失败是纯浪费。
        stats["skipped_no_llm"] = True
        logger.info("跨域碰撞扫描：LLM 客户端缺席，本周期跳过扫描")
        return stats

    by_scope = _schemaEntitiesByScope(graph)
    if scope is not None:
        selectedScope = tuple(str(value or "") for value in scope)
        if len(selectedScope) != 4 or not all(selectedScope):
            raise ValueError("跨域归纳作用域必须为四元组")
        by_scope = {key: rows for key, rows in by_scope.items() if key == selectedScope}
    stats["schemas_scanned"] = sum(len(v) for v in by_scope.values())

    # 行为嵌入（每 schema 一次）
    behavior_emb: Dict[str, List[float]] = {}
    for scope, entities in by_scope.items():
        for entity in entities:
            pattern = str((getattr(entity, "metadata", None) or {}).get("pattern") or "")
            try:
                behavior_emb[entity.id] = list(embed_fn(pattern) or [])
            except Exception:  # noqa: BLE001 - 单点嵌入失败按零向量（不可判）处理
                behavior_emb[entity.id] = []

    centroidCache: Dict[str, Optional[List[float]]] = {}

    def _cachedCentroid(entity) -> Optional[List[float]]:
        """按 schema 实体缓存证据质心：一次扫描内每个 schema 只读一遍证据行。

        旧实现按 pair 现算——3 个 schema 全互碰时同一质心算 6 次，证据行读取
        是 O(pairs × evidence)。缓存按 entity.id 生效，不跨扫描保留（证据集会变，
        持久缓存会把陈旧质心当事实）。
        """
        if entity.id not in centroidCache:
            centroidCache[entity.id] = _evidenceCentroid(
                manager, (entity.metadata or {}).get("evidence") or []
            )
        return centroidCache[entity.id]

    collisions: List[Tuple[str, str]] = []
    for scope, entities in by_scope.items():
        for i in range(len(entities)):
            for j in range(i + 1, len(entities)):
                a, b = entities[i], entities[j]
                beh = _safeCosine(behavior_emb.get(a.id), behavior_emb.get(b.id))
                if beh is None or beh <= behavior_threshold:
                    continue  # 行为不像（或不可判）→ 不碰
                ca = _cachedCentroid(a)
                cb = _cachedCentroid(b)
                sem = _safeCosine(ca, cb)
                if sem is None or sem >= semantic_threshold:
                    continue  # 话题不远（或质心不可得）→ 不碰（含平凡冗余对）
                collisions.append((a.id, b.id))
    stats["collisions"] = len(collisions)
    if not collisions:
        return stats

    clusters = _unionFind(collisions)
    written = 0
    from neurova.cognitive_layers.memory_layer.dependency_graph import (
        DependencyEdge,
        EntityNode,
    )

    for _, member_ids in sorted(clusters.items()):
        if written >= max_cores:
            break
        members = [graph.get_entity(mid) for mid in member_ids]
        members = [m for m in members if m is not None]
        if len(members) < 2:
            continue
        parsed = None
        if llm_fn is not None:
            try:
                parsed = _parseSchemaResponse(llm_fn(_coreInductionPrompt(members)))
            except Exception as e:  # noqa: BLE001 - 单次归纳失败不阻断
                logger.warning("跨域归纳：core LLM 调用失败（跳过该簇）: %s", e)
        if parsed is None:
            stats["failed"] += 1
            continue
        scope = tuple(str(s) for s in (members[0].metadata or {}).get("scope") or [])
        evidence: List[str] = []
        for m in members:
            for eid in (m.metadata or {}).get("evidence") or []:
                eid = str(eid)
                if eid and eid not in evidence:
                    evidence.append(eid)
        entity_scope = getattr(members[0], "scope", None) or scope
        # HS-07 源存活校验（合并批次开始前）：证据源失效 → 中止该批
        if _freshnessEnabled() and not _sourcesAlive(manager, entity_scope, evidence):
            stats["source_lost"] += 1
            continue
        with _scopeWriteLock(entity_scope):
            # HS-07 提交前复核（持作用域写集锁）：并发删源/取代 → 不写 core/边
            if _freshnessEnabled() and not _sourcesAlive(manager, entity_scope, evidence):
                stats["source_lost"] += 1
                continue
            core = _upsertCoreSchema(
                graph,
                scope=scope,
                parsed=parsed,
                evidence=evidence,
                member_ids=[m.id for m in members],
                manager=manager,
            )
            if core is None:
                stats["failed"] += 1
                continue
            for m in members:
                graph.add_dependency(DependencyEdge(
                    id=f"edge:{uuid.uuid4().hex[:12]}",
                    source_id=core.id,
                    target_id=m.id,
                    dep_type=_hierarchicalType(),
                    metadata={"source": "sleep_induction_cross_sweep"},
                    agent_id=core.agent_id, neuser_id=core.neuser_id,
                    user_id=core.user_id, chat_scope=core.chat_scope,
                ))
        stats["entities"].append(core)
        written += 1
        stats["core_schemas"] = written

    # HS-09：本批写出新 core 产物后收尾对账（同作用域近重复并证据）
    if written > 0:
        stats["reconciled"] = _mergeReconcileStats(
            stats["reconciled"],
            _reconcileSummary(_reconcilePhase(graph, manager, None, llm_fn)),
        )
    logger.info(
        "跨域碰撞扫描完成: schema %s / 碰撞对 %s / 新 core %s（失败 %s）",
        stats["schemas_scanned"], stats["collisions"], stats["core_schemas"],
        stats["failed"],
    )
    return stats


def _upsertCoreSchema(
    graph: Any,
    scope: Tuple[str, str, str],
    parsed: Dict[str, Any],
    evidence: List[str],
    member_ids: Optional[List[str]] = None,
    manager: Any = None,
) -> Optional[Any]:
    from neurova.cognitive_layers.memory_layer.dependency_graph import EntityNode  # 局部 import 同既有段

    """C2（超越计划批次三）：core schema 的 refine-or-create 落库单点。

    - 新建：同 scope 同 name 无既有节点时创建，metadata 落 proofCount=
      len(unique evidence)（证据计数随行可读，读面经 /neuron metadata 透传）；
    - refine：同 scope 同 name 既有节点——证据并集 + proofCount 重算 +
      pattern 更新；矛盾 pattern（judgeClauseConflict 确定性判据单源）合成
      演化文本「此前归纳：旧；本次归纳：新」并把旧 pattern 追加进 history
      （refine 而非覆盖/并列，对照批语义），history 上限 CORE_EVIDENCE_CAP。
    隔离：比对只在同一 scope 三元组内，跨作用域 schema 永不互并。
    """
    from neurova.cognitive_layers.memory_layer.conflict import judgeClauseConflict
    from .entity_normalization import normalizeScope

    unique_evidence: List[str] = []
    for eid in evidence or []:
        eid = str(eid)
        if eid and eid not in unique_evidence:
            unique_evidence.append(eid)
    scope_list = list(scope) if scope else []
    normalized_scope = normalizeScope(scope)
    name = str(parsed.get("name") or "")

    for entity in graph.entities.values():
        if getattr(entity, "entity_type", "") != CORE_SCHEMA_ENTITY_TYPE:
            continue
        meta = getattr(entity, "metadata", None) or {}
        if meta.get("name") != name and getattr(entity, "name", "") != name:
            continue
        if _nodeScope(entity) != normalized_scope:
            continue  # 隔离：跨 scope 不互 refine
        old_pattern = str(meta.get("pattern") or "")
        new_pattern = str(parsed.get("pattern") or "")
        merged_evidence = list(meta.get("evidence") or [])
        for eid in unique_evidence:
            if eid not in merged_evidence:
                merged_evidence.append(eid)
        history = list(meta.get("history") or [])
        if old_pattern and judgeClauseConflict(old_pattern, new_pattern) is not None:
            history.append(old_pattern)
            merged_pattern = f"此前归纳：{old_pattern}；本次归纳：{new_pattern}"
        else:
            merged_pattern = new_pattern
        meta["pattern"] = merged_pattern
        meta["evidence"] = merged_evidence[:CORE_EVIDENCE_CAP]
        meta["proofCount"] = len(merged_evidence)
        meta["history"] = history[-CORE_EVIDENCE_CAP:]
        meta["refined_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if member_ids:
            merged_members = list(meta.get("member_schemas") or [])
            for mid in member_ids:
                if mid not in merged_members:
                    merged_members.append(mid)
            meta["member_schemas"] = merged_members[:CORE_EVIDENCE_CAP]
        # HS-07：重算/合并产生新证据 → 清除旧的新鲜度标记（stale/invalid/待重算）
        for freshKey in (
            "stale", "staleSince", "staleReason", "staleSource",
            "invalid", "invalidSince", "invalidReason", "invalidSource",
            "needsRecompute",
        ):
            meta.pop(freshKey, None)
        meta.update(contractObservationMetadata(meta, scope=normalized_scope))
        if not graph.add_entity(entity):
            return None
        if manager is not None:
            recordConsolidatedObservation(
                entity, manager=manager, description="sleep_induction:core",
                author="sleep_induction",
            )
        return entity
    # 无既有节点：新建
    core_id = (
        f"{CORE_SCHEMA_ENTITY_TYPE}:{scope[0] if scope else 'default'}:"
        f"{uuid.uuid4().hex[:12]}"
    )
    coreMetadata = contractObservationMetadata({
        "pattern": str(parsed.get("pattern") or ""),
        "evidence": unique_evidence[:CORE_EVIDENCE_CAP],
        "proofCount": len(unique_evidence),
        "member_schemas": list(member_ids or []),
        "scope": scope_list,
        "induced_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": "sleep_induction_cross_sweep",
        "name": name,
    }, scope=normalized_scope)
    if not graph.add_entity(EntityNode(
        id=core_id,
        name=name,
        entity_type=CORE_SCHEMA_ENTITY_TYPE,
        agent_id=normalized_scope[0], neuser_id=normalized_scope[1],
        user_id=normalized_scope[2], chat_scope=normalized_scope[3],
        metadata=coreMetadata,
    )):
        return None
    core = graph.get_entity(core_id, scope=normalized_scope)
    if core is None:
        return None
    if manager is not None:
        recordConsolidatedObservation(
            core, manager=manager, description="sleep_induction:core",
            author="sleep_induction",
        )
    return core


def _managerEmbedFn(manager: Any) -> Optional[Callable[[str], List[float]]]:
    """从 MemoryManager 取行嵌入入口包装成 embed_fn（缺席返回 None）。"""
    fn = getattr(manager, "_embeddingForNewRow", None)
    if not callable(fn):
        return None

    def _embed(text: str) -> List[float]:
        vec = fn(str(text))
        return list(vec) if isinstance(vec, (list, tuple)) else []

    return _embed


def runInductionPhase(
    manager: Any,
    llm_fn: Optional[Callable[[str], str]],
    graph: Any = None,
    *,
    embed_fn: Optional[Callable[[str], List[float]]] = None,
    scope: Optional[Tuple[str, str, str, str]] = None,
) -> Dict[str, Any]:
    """T2+T3 的一次性入口（两条触发点共用）：先归纳 schema，再跨域扫碰撞。

    embed_fn 缺省从 manager 的行嵌入入口解析（真嵌入；解析不到则 T3
    如实跳过——不硬凑相似度）。
    """
    if graph is None:
        graph = get_dependency_graph_safe()
    induction = runSleepInduction(manager, llm_fn, graph=graph, scope=scope)
    if embed_fn is None:
        embed_fn = _managerEmbedFn(manager)
    sweep = runCrossDomainSweep(
        manager, graph=graph, embed_fn=embed_fn, llm_fn=llm_fn, scope=scope,
    )
    return {"induction": induction, "sweep": sweep}


def filterTriaged(memories: Iterable[Any]) -> List[Any]:
    """C1：归纳选材过滤——chatter/restates 行不进篮子（change_or_new 唯一准入）。

    Memory 对象形态的过滤（dict 投影走 selectInductionCandidates 内联）；
    无 _triage 标记的行按 change_or_new 处理，宁可多归纳不静默漏。
    """
    from neurova.cognitive_layers.memory_layer.consolidation_triage import filterTriaged as _filter

    return _filter(memories)
