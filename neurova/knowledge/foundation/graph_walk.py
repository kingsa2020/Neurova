"""多跳图走查（工单 013，灭 B04）：属性图进对话链，读的是底座而不是 JSON 图。

B04 的形状是"图有 26% 覆盖率但答题时完全不被利用"。这里**不**把
`cognitive_layers/knowledge_graph/manager.py` 当读面：它把节点/边存成 JSON 文件、
遍历是 Python 侧 BFS 走内存 dict，与事实库是两套真相——从它读多跳，就会出现
"图上说一套、事实库里说一套"，正是这批改造要灭的病。

权威读面是 `knowledge_subjects` + `knowledge_facts` 上的递归 CTE，四条口径：

- **只走三元组**。叙述行的客体是内容键，当成边就会凭空造出一条没连过的链。
- **一跳不在此列**。一跳是时效读面（012）的活；两条分支都给就是同一说法占两个槽。
- **不跨 agent 域**。身份是 (agent, tenant, label) 维内唯一（`ux_subject_label_tenant`），
  跨域拼接等于把两个 agent 的说法连成一条链。
- **环靠"路径不重复经过同一主体"终止**，深度另有硬上限。SQLite 的递归 CTE 用
  `UNION ALL`，不去重——放任就是组合爆炸。

与 012 的另一处差别是刻意的：这里不按新近窗口筛（多跳问的是结构关系，不是"最近说过"），
但只走当前有效窗口——尚未生效与已到期说法都不进入锚点段或递归段。
"""

from __future__ import annotations

import datetime
import os
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence

from neurova.core.tenant_scope import resolve_tenant, tenant_sql_where
from .knowledge_facts import KnowledgeFactStore
from .temporal_facts import subjectsMentionedIn
from ..derivation_citation import conditionClassRouteOn, derivationInfo

GRAPH_RETRIEVER_ENV = "NEUROVA_KB_GRAPH_RETRIEVER"
_OFF_VALUES = ("0", "false", "off", "no")

#: D-23 共享实体扩展（AH-5）：off|shadow|on，默认 shadow（票面默认态）。
#: 现值只在这里解一次（defaultOffFlags 读数委托本函数，单一事实源）。
ENV_SHARED_EXPANSION = "NEUROVA_ONTOLOGY_SHARED_EXPANSION"
_SHARED_EXPANSION_MODES = ("off", "shadow", "on")


def sharedExpansionMode() -> str:
    """D-23 现值形读数：off | shadow | on；非法值回落 shadow（票面默认态）。"""
    raw = str(os.environ.get(ENV_SHARED_EXPANSION) or "").strip().lower()
    return raw if raw in _SHARED_EXPANSION_MODES else "shadow"
_MAX_HOPS_CEILING = 4
#: 零子串锚点时的种子锚点上限（N3 接线）：兜底召回不放开到全图
SEED_ANCHOR_CAP = 3
#: 本体扩展锚点上限（W0-2 并入）：概念实例/关系主体增补锚点的封顶
_EXPANSION_ANCHOR_CAP = 8
#: 扩展词形最小长度（与 subjectsMentionedIn 的短标签口径一致：一个"的"字拽不动全图）
_EXPANSION_MIN_WORD_CHARS = 2
#: 命中术语上限：超长查询也不把术语表扫满
_EXPANSION_TERM_MATCH_CAP = 8


@dataclass
class GraphWalkConfig:
    """多跳读面开关。默认开：B04 是断点不是新能力，关掉它等于把断点留在原地。"""

    enabled: bool = True
    maxHops: int = 2
    limit: int = 8
    #: AK-2 多态展开：True 时概念锚点传递展开全部子孙；默认 False（旧行为逐位）
    includeSubtypes: bool = False

    @classmethod
    def fromEnv(cls) -> "GraphWalkConfig":
        raw = (os.environ.get(GRAPH_RETRIEVER_ENV) or "").strip().lower()
        return cls(enabled=raw not in _OFF_VALUES)


class GraphFactWalker:
    """从查询提到的主体出发，沿客体↔主体接力走若干跳。"""

    def __init__(self, store: Any, agentId: Optional[str] = None,
                 config: Optional[GraphWalkConfig] = None) -> None:
        if store is None:
            raise ValueError("GraphFactWalker 需要底座库句柄——不给权威就没得走")
        self._store = store
        self._agentId = agentId
        self._config = config or GraphWalkConfig.fromEnv()

    @property
    def factStore(self) -> Any:
        """检索器要拿它回写注入账（G07）；不暴露就别让旁路自己猜路径。"""
        return self._store

    @property
    def enabled(self) -> bool:
        return self._config.enabled

    def resolveQueryAnchors(self, query: str, tenantId: Optional[str] = None,
                            now: Optional[datetime.datetime] = None,
                            includeSubtypes: Optional[bool] = None) -> List[str]:
        """查询锚点（AH-4b 唯一解析器 + W0-2 术语扩展增补；不含 BM25 兜底）。

        时效读面与多跳走查共用同一份"问的是谁"（subject_recall）；术语/类型
        扩展只增补不排挤。BM25 兜底（`_seedAnchors`）不在本方法内——它是走查
        专属的历史兜底链，是否退役由 AH-1 benchmark 裁定（计划 §5 AH-4b）。
        AH-5 的共享实体扩展也以这里的结果为种子。
        AK-2：includeSubtypes 显式 True 才传递展开子孙概念（缺省取 config，默认关）。
        """
        moment = now or datetime.datetime.now(datetime.timezone.utc)
        tenant = str(tenantId or "").strip()
        if not tenant:
            # tenant 缺省＝精确段历史语义（不滤租户，仅限无租户上下文的调用面）；
            # 有租户必走唯一解析器（AH-4b：精确优先，off/shadow 行为逐位）
            anchors = subjectsMentionedIn(
                self._store, query or "", self._agentId, None
            )
        else:
            from .subject_recall import resolveQuerySubjects

            recall = resolveQuerySubjects(self._store, query or "",
                                          agentId=self._agentId,
                                          tenantId=tenant, now=moment)
            anchors = list(recall.subjectKeys)
        # W0-2 本体扩展（query_expander 先比后合退役并入，D6）：强判据优先，
        # 概念实例/关系主体只增补，不排挤既有锚。
        expandSubtypes = (self._config.includeSubtypes if includeSubtypes is None
                          else bool(includeSubtypes))
        expanded = self._expandedAnchors(
            query or "", tenantId, now=moment, includeSubtypes=expandSubtypes)
        if expanded:
            existing = set(anchors)
            anchors = anchors + [k for k in expanded if k not in existing]
        return anchors

    def walkFromQuery(self, query: str, maxHops: Optional[int] = None,
                      limit: Optional[int] = None,
                      now: Optional[datetime.datetime] = None,
                      tenantId: Optional[str] = None,
                      allowedCategories: Optional[List[str]] = None,
                      includeSubtypes: Optional[bool] = None) -> List[Dict[str, Any]]:
        """返回 hop ≥ 2 的终点事实，按跳数由近及远、同跳内按置信与新近。

        allowedCategories（specs/2026-11-07 批 E）：部门分类白名单下推——
        锚点段与递归段都只走白名单内 category 的事实；空列表 = 受限且无可见
        分类 → 零命中；None = 未启用白名单，行为不变。
        """
        if allowedCategories is not None and not [c for c in allowedCategories if str(c)]:
            return []
        hops = min(max(int(maxHops if maxHops is not None else self._config.maxHops), 2),
                   _MAX_HOPS_CEILING)
        cap = max(int(limit if limit is not None else self._config.limit), 1)
        moment = (now or datetime.datetime.now(datetime.timezone.utc)).astimezone(
            datetime.timezone.utc)
        tenant = str(tenantId or "").strip()
        anchors = self.resolveQueryAnchors(
            query or "", tenantId, moment, includeSubtypes=includeSubtypes)
        seeded = False
        if not anchors:
            # on 档的候选生成已含 BM25 腿（RRF），不再另起 _seedAnchors 分支；
            # off/shadow 保留旧兜底链以保行为逐位（合并/退役由 AH-1 benchmark 裁定）
            legacySeed = True
            if tenant:
                from .subject_recall import seedRecallMode

                legacySeed = seedRecallMode() != "on"
            if legacySeed:
                anchors = self._seedAnchors(
                    query or "", tenantId, allowedCategories=allowedCategories)
                seeded = bool(anchors)
        if not anchors:
            return []
        rows = self._walk(anchors, hops, cap, moment, tenantId,
                          allowedCategories=allowedCategories)
        # 翻主路态才给跳板挂溯源标注：观察态下推导行根本进不了 CTE（_walk 里排除），
        # 去查一遍账本只是白花一次 IO，还会让人以为过滤与标注是两套判据。
        # v35 加了按规则类的物化档位：灰度 off 但本租户有 enforce 规则时，推导行
        # 也进得来（且混合推导仍被排除），所以那种场合标注照取。
        derivedIds: set = set()
        ledgerForIds = getattr(self._store, "_derivationLedger", None)
        routeOn = conditionClassRouteOn()
        if routeOn or (ledgerForIds is not None
                       and ledgerForIds.hasEnforceRules(tenantId)):
            try:
                derivedIds = set(ledgerForIds.derivedFactIds())
            except Exception:  # noqa: BLE001 - 标注失败只丢标注，走查照旧返回
                derivedIds = set()
        if seeded:
            # 收益记账：种子驱动的走查实际返回行数（对比批 C1 观测项）。
            try:
                from ..retrieval_metrics import get_retrieval_metrics

                get_retrieval_metrics().recordSeedWalkHits(walkHits=len(rows))
            except Exception:  # noqa: BLE001 - 观测面故障绝不影响走查
                pass
        return [
            self._asHopDict(row, derivedIds)
            for row in rows
        ]

    # ── 内部 ──────────────────────────────────────────────────

    def _expandedAnchors(self, query: str, tenantId: Optional[str],
                         now: Optional[datetime.datetime] = None,
                         includeSubtypes: bool = False) -> List[str]:
        """本体级锚点扩展（W0-2：query_expander 先比后合退役，不可替代部分并入此处）。

        查询文本包含注册术语词形（term_id/label/别名，casefold）时：
        - concept → 该类型及**直接子类**的主体实例（子类实例展开）；
        - relation → 断言该谓词的主体（关系邻域）。
        「别名→扩展词」不并入：别名归一已有 query_normalization（检索侧）与
        subjectsMentionedIn（锚点侧）两处既有面，再并就是第三份实现。
        词形匹配先精确（整查询＝词形）后子串；子串态下若一词形是另一命中词形的
        严格子串（层级命名如 Order ⊂ HighRiskOrder），长词形胜出、短词形不重复锚入。
        强判据（subjectsMentionedIn）优先，本方法只增补；去重封顶；未命中零扩展；
        术语表读取失败让路返回空（走查退回强判据，与种子兜底同款让路口径）。
        """
        haystack = (query or "").casefold()
        if not haystack:
            return []
        try:
            from ..ontology.term_registry import OntologyTermRegistry

            registry = OntologyTermRegistry(self._store)
            tenant = str(tenantId or "default")
            exact: List[Any] = []
            fuzzy: List[tuple] = []  # (term, 命中词形 casefold)
            for term in registry.terms(tenantId=tenant):
                words = [str(term.get("term_id") or ""), str(term.get("label") or "")]
                words += [str(a) for a in (term.get("aliases") or [])]
                # AK-4：多语言 label/altLabel 作为增补词形（旧词形与优先级不变）
                labels = term.get("labels") if isinstance(term.get("labels"), dict) else {}
                words += [str(v) for v in labels.values() if str(v or "").strip()]
                altLabels = term.get("alt_labels") if isinstance(term.get("alt_labels"), dict) else {}
                for values in altLabels.values():
                    if isinstance(values, list):
                        words += [str(v) for v in values if str(v or "").strip()]
                words = [w for w in words
                         if len(w.strip()) >= _EXPANSION_MIN_WORD_CHARS]
                if not words:
                    continue
                hit = next((w for w in words if w.casefold() == haystack), None)
                if hit is not None:
                    exact.append(term)
                    if len(exact) >= _EXPANSION_TERM_MATCH_CAP:
                        break
                    continue
                hit = next((w.casefold() for w in words if w.casefold() in haystack), None)
                if hit is not None:
                    fuzzy.append((term, hit))
                    if len(fuzzy) >= _EXPANSION_TERM_MATCH_CAP:
                        break
            if exact:
                matched = exact
            else:
                # 层级命名去重：短词形是长词形严格子串时，长词形（更具体）胜出
                folded = [w for _t, w in fuzzy]
                matched = [t for t, w in fuzzy
                           if not any(w != other and w in other for other in folded)]
        except Exception:  # noqa: BLE001 - 扩展失败让路，走查退回强判据（旧行为）
            return []
        if not matched:
            return []
        keys: List[str] = []
        seen: set = set()

        def _collect(sql: str, params: List[Any]) -> None:
            with self._store._lock:
                for row in self._store._conn.execute(sql, params).fetchall():
                    key = str(row["subject_key"] or "")
                    if key and key not in seen:
                        seen.add(key)
                        keys.append(key)

        for term in matched:
            if len(keys) >= _EXPANSION_ANCHOR_CAP:
                break
            kind = str(term.get("kind") or "")
            termId = str(term.get("term_id") or "")
            if kind == "concept":
                if includeSubtypes:
                    children = [termId] + registry.descendantTermIds(
                        termId, tenantId=tenant, maxCount=_EXPANSION_ANCHOR_CAP)
                else:
                    children = [termId] + registry.descendantTermIds(
                        termId, tenantId=tenant, maxDepth=1, maxCount=None)
                sql = ("SELECT subject_key FROM knowledge_subjects"
                       " WHERE type_term_id IN (%s) AND status = 'active'"
                       % ",".join("?" * len(children)))
                params: List[Any] = list(children)
            elif kind == "relation":
                currentClause, currentParams = KnowledgeFactStore.currentFactWhere(now=now)
                sql = ("SELECT DISTINCT subject_key FROM knowledge_facts"
                       " WHERE predicate_term_id = ? AND " + currentClause +
                       " AND record_kind = 'triple'")
                params = [termId, *currentParams]
            else:
                continue
            if self._agentId:
                sql += " AND agent_id = ?"
                params.append(self._agentId)
            if tenantId is not None:
                tenantClause, tenantParams = tenant_sql_where(str(tenantId or "default"))
                sql += " AND " + tenantClause
                params.extend(tenantParams)
            sql += " LIMIT ?"
            params.append(_EXPANSION_ANCHOR_CAP - len(keys))
            _collect(sql, params)
        return keys[:_EXPANSION_ANCHOR_CAP]

    def _seedAnchors(self, query: str, tenantId: Optional[str],
                     allowedCategories: Optional[List[str]] = None) -> List[str]:
        """零子串锚点时的 BM25 事实种子兜底（对比批 N3 接线，2026-11-05）。

        subjectsMentionedIn 是「这条查询在问谁」的强判据（时效读面与走查共用，
        不动）；但换说法/未登记别名的查询会零锚点，多跳走查整路空转。事实池
        BM25（FactSurface.search）在词法不精确时仍能召回相关事实行，其主体即
        种子锚点。受 NEUROVA_KB_FACT_SURFACE 闸门控：闸关返回空列表，行为逐位
        等于旧行为；仅在强判据零命中时调用，强判据优先地位不变。
        观测跟闸走（对比批 C1 观测项）：闸关零记录；扫描只记
        latency/pool/anchors，收益（walk_hits）由 walkFromQuery 种子路径记账。
        """
        try:
            import time

            from .read_surface import FactSurface

            surface = FactSurface(self._store)
            if not surface.enabled:
                return []  # 闸关：零扫描、零观测
            started = time.monotonic()
            hits = surface.search(
                query, limit=SEED_ANCHOR_CAP, agentId=self._agentId,
                tenantId=tenantId, allowedCategories=allowedCategories,
            )
            elapsedMs = (time.monotonic() - started) * 1000.0
        except Exception:  # noqa: BLE001 - 种子失败让路，走查空手而归（旧行为）
            return []
        keys: List[str] = []
        for hit in hits:
            key = str(hit.get("subject_key") or "")
            if key and key not in keys:
                keys.append(key)
        keys = keys[:SEED_ANCHOR_CAP]
        try:
            from ..retrieval_metrics import get_retrieval_metrics

            get_retrieval_metrics().recordSeedScan(
                latencyMs=elapsedMs, poolSize=len(hits), anchors=len(keys)
            )
        except Exception:  # noqa: BLE001 - 观测面故障绝不影响走查
            pass
        return keys

    def _walk(self, anchors: List[str], maxHops: int, limit: int,
              now: datetime.datetime, tenantId: Optional[str] = None,
              allowedCategories: Optional[List[str]] = None) -> List[Any]:
        placeholders = ",".join("?" * len(anchors))
        # 部门分类白名单（specs/2026-11-07 批 E）：锚点段 f 与递归段 f2 同口径——
        # 走查不得"绕道"白名单外事实接出白名单内事实
        catValues: List[Any] = []
        if allowedCategories is not None:
            catValues = [str(c) for c in allowedCategories if str(c)]
            catClause = "category IN (%s)" % ",".join("?" * len(catValues)) if catValues else "1 = 0"
        anchorCurrent, anchorValues = KnowledgeFactStore.currentFactWhere("f", now)
        anchorClauses = [anchorCurrent, "f.record_kind = 'triple'"]
        if allowedCategories is not None:
            anchorClauses.append("f.%s" % catClause)
            anchorValues.extend(catValues)
        if self._agentId:
            anchorClauses.append("f.agent_id = ?")
            anchorValues.append(self._agentId)
        if tenantId is not None:
            tenantClause, tenantParams = tenant_sql_where(
                str(tenantId or "default"), alias="f")
            anchorClauses.append(tenantClause)
            anchorValues.extend(tenantParams)
        # 观察态灰度（升级计划 B1 拍板项 2）落在这里，不只落在读面：递归段里
        # 一条推导行可以当**跳板**——自己不带条目，却把挂在条目上的显式事实接进
        # 排序，那是推导进对话的真实路径。只在 FactSurface 摘条目管不到这一层。
        # 判据与读面共用同一处（conditionClassRouteOn），不各写一份 env 解析。

        ledger = getattr(self._store, "_derivationLedger", None)
        if not conditionClassRouteOn() and ledger is not None:
            anchorClauses.append(ledger.derivedExclusionClause("f"))
        # 递归段不再按 agent 过滤事实本身：域已经由 s2.agent_id = w.agent_id 与
        # f2.agent_id = s2.agent_id 两道锁住；多写一遍只会让"谁约束谁"看不清。
        headCurrent, headValues = KnowledgeFactStore.currentFactWhere("f2", now)
        headClause = (headCurrent + " AND f2.record_kind = 'triple'"
                      " AND f2.agent_id = s2.agent_id")
        if tenantId is not None:
            headTenantClause, headTenantParams = tenant_sql_where(
                str(tenantId or "default"), alias="f2")
            headClause += " AND " + headTenantClause
        if allowedCategories is not None:
            headClause += " AND f2.%s" % catClause
        if not conditionClassRouteOn() and ledger is not None:
            headClause += " AND " + ledger.derivedExclusionClause("f2")
        #  visited 只记**经过的主体**（不含当前客体）：把客体也记进去，下一跳的起点
        #  永远被判成"重复经过"，整条链一步都走不动（本票第一版就是这么红的）。
        #  路径分隔符一律 ASCII：这条串会进日志与提示词，而 Windows 控制台默认码页
        #  不是 UTF-8，一个"⇒"就够把打印打成 UnicodeEncodeError。
        sql = (
            "WITH RECURSIVE walk(fact_id, agent_id, subject_key, predicate_term_id,"
            " object_term, confidence, recorded_at, rowid, hop, visited, path,"
            " via_derived) AS ("
            "  SELECT f.fact_id, f.agent_id, f.subject_key, f.predicate_term_id,"
            "         f.object_term, f.confidence, f.recorded_at, f.rowid, 1,"
            "         '|' || lower(s0.canonical_label) || '|',"
            "         s0.canonical_label || ' -' || f.predicate_term_id || '-> '"
            "         || f.object_term,"
            "         EXISTS (SELECT 1 FROM knowledge_derivation_edges e"
            "                 WHERE e.derived_fact_id = f.fact_id)"
            "  FROM knowledge_facts f"
            "  JOIN knowledge_subjects s0 ON s0.subject_key = f.subject_key"
            "  WHERE %s AND f.subject_key IN (%s)"
            "  UNION ALL"
            "  SELECT f2.fact_id, f2.agent_id, f2.subject_key, f2.predicate_term_id,"
            "         f2.object_term, f2.confidence, f2.recorded_at, f2.rowid, w.hop + 1,"
            "         w.visited || lower(s2.canonical_label) || '|',"
            "         w.path || ' ; ' || s2.canonical_label || ' -' || f2.predicate_term_id"
            "         || '-> ' || f2.object_term,"
            "         (w.via_derived OR EXISTS (SELECT 1"
            "             FROM knowledge_derivation_edges e2"
            "             WHERE e2.derived_fact_id = f2.fact_id))"
            "  FROM walk w"
            "  JOIN knowledge_subjects s2 ON s2.agent_id = w.agent_id"
            "       AND s2.normalized_label = lower(trim(w.object_term))"
            "       AND s2.status = 'active'"
            "  JOIN knowledge_facts f2 ON f2.subject_key = s2.subject_key"
            "  WHERE w.hop < ? AND %s"
            "        AND instr(w.visited, '|' || lower(s2.canonical_label) || '|') = 0"
            ")"
            " SELECT * FROM walk WHERE hop >= 2"
            " ORDER BY hop, (confidence IS NULL), confidence DESC, recorded_at DESC, rowid DESC"
            " LIMIT ?"
        ) % (" AND ".join(anchorClauses), placeholders, headClause)
        params = anchorValues + anchors + [maxHops, *headValues]
        if tenantId is not None:
            params.extend(headTenantParams)
        if allowedCategories is not None:
            # f2 的白名单占位在 headClause 里，参数序在 tenant 之后、limit 之前
            params.extend(catValues)
        params.append(limit)
        with self._store._lock:
            return self._store._conn.execute(sql, params).fetchall()

    def _assertionEvidence(self, factId: str) -> Dict[str, Any]:
        """断言证据单点（AH-3/AH-5 共用）：medium_ref→source/entry_id，span 透出。

        走查跳与共享扩展事实都必须读这一份——两处各解一遍
        `assertions[-1]["medium_ref"]` 就是在同一数据上做第二套解析。
        """
        assertions = self._store.assertions(factId)
        last = assertions[-1] if assertions else {}
        medium = str(last.get("medium_ref", "") or "")
        span = last.get("source_span") if last.get("source_span") else {}
        return {
            "source": medium,
            "entry_id": medium.partition("entry:")[2] if "entry:" in medium else "",
            "source_span": span,
        }

    def _asHopDict(self, row: Any, derivedIds: Optional[set] = None) -> Dict[str, Any]:
        fact = dict(row)
        subject = self._store.subjectFor(fact["subject_key"]) or {}
        evidence = self._assertionEvidence(fact["fact_id"])
        hop = {
            "id": fact["fact_id"],
            "subject": str(subject.get("canonical_label", "") or ""),
            "predicate": fact["predicate_term_id"],
            "object": fact["object_term"],
            "confidence": fact["confidence"],
            "hop": fact["hop"],
            "path": fact["path"],
            "visited": fact["visited"],
            "source": evidence["source"],
            "entry_id": evidence["entry_id"],
            # 证据位置锚定（AH-3）：断言带 source_span 时透出，供路由/前端回跳原文
            "source_span": evidence["source_span"],
            "tenant_id": resolve_tenant(fact),
            # 整条路径有没有经过推导行：跳板本身不在返回里（只回 hop>=2 的叶子），
            # 标志不随叶子走，图谱路由就不知道自己顶上来的是推导还是观察
            "via_derived": bool(fact.get("via_derived")),
        }
        if derivedIds and fact["fact_id"] in derivedIds:
            # 这条跳是推出来的：对话侧的引用标注据它挂「推导」，不伪装成观察事实
            try:
                edges = self._store._derivationLedger.premisesOf(fact["fact_id"])
            except Exception:  # noqa: BLE001 - 读不到就不挂键（缺席＝没溯过源）
                return hop
            hop["derivation"] = derivationInfo(edges)
        return hop

    # ── 共享实体扩展（AH-5，D-23 默认 shadow）─────────────────

    def expandSharedEntities(
        self, seedKeys: Sequence[str], *,
        limit: int = 8,
        maxFactsPerSeed: int = 20,
        includeReverse: bool = True,
        includeSiblings: bool = True,
        now: Optional[datetime.datetime] = None,
        tenantId: Optional[str] = None,
        allowedCategories: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """共享实体扩展：种子作客体（反向事实）与共享实体（兄弟事实）。

        过滤与 `_walk` 同口径（record_kind='triple'、currentFactWhere、agent/
        tenant/category、观察态推导排除）。两个分支都显式带 tenant+agent——
        object 归一匹配只在同租户内进行，不"先跨租户取候选再过滤"；缺租户
        fail-closed 空结果。预算：每种子 maxFactsPerSeed、全局 limit；排序：
        共享种子数降序 → confidence 降序 → recorded_at 降序 → fact_id。
        返回事实带 `via='shared_entity'`、`shared_role`（reverse|sibling）与
        entry/span 证据（`_assertionEvidence` 单点）。
        """
        tenant = str(tenantId or "").strip()
        keys = list(dict.fromkeys(str(k) for k in (seedKeys or []) if str(k)))
        if not tenant or not keys or not (includeReverse or includeSiblings):
            return []
        if allowedCategories is not None and not [c for c in allowedCategories if str(c)]:
            return []
        moment = (now or datetime.datetime.now(datetime.timezone.utc)).astimezone(
            datetime.timezone.utc)
        capPerSeed = max(1, int(maxFactsPerSeed))
        cap = max(1, int(limit))

        clauses, values = self._sharedBaseClauses(moment, tenant, allowedCategories)
        seedRows = self._sharedSeedRows(keys, tenant)
        if not seedRows:
            return []
        seedNorm = {str(r["subject_key"]): str(r["normalized_label"] or "")
                    for r in seedRows}

        collected: Dict[str, Dict[str, Any]] = {}
        for seedKey, norm in seedNorm.items():
            perSeed: Dict[str, Dict[str, Any]] = {}
            if includeReverse and norm:
                for row in self._sharedReverseFacts(clauses, values, norm, capPerSeed):
                    entry = perSeed.setdefault(row["fact_id"],
                                               {"row": dict(row), "roles": set()})
                    entry["roles"].add("reverse")
            if includeSiblings:
                for row in self._sharedSiblingFacts(clauses, values, seedKey, norm,
                                                    capPerSeed, tenant):
                    entry = perSeed.setdefault(row["fact_id"],
                                               {"row": dict(row), "roles": set()})
                    entry["roles"].add("sibling")
            for factId, entry in list(perSeed.items())[:capPerSeed]:
                merged = collected.setdefault(
                    factId, {"row": entry["row"], "roles": set(), "seedCount": 0})
                merged["roles"] |= entry["roles"]
                merged["seedCount"] += 1

        derivedIds: set = set()
        ledger = getattr(self._store, "_derivationLedger", None)
        if conditionClassRouteOn() or (ledger is not None
                                       and ledger.hasEnforceRules(tenant)):
            try:
                derivedIds = set(ledger.derivedFactIds())
            except Exception:  # noqa: BLE001 - 标注失败只丢标注，扩展照旧返回
                derivedIds = set()

        items = list(collected.items())
        items.sort(key=lambda kv: kv[0])  # fact_id 升序（末位 tie-break）
        items.sort(key=lambda kv: str(kv[1]["row"].get("recorded_at") or ""),
                   reverse=True)
        items.sort(key=lambda kv: (
            kv[1]["row"].get("confidence") is None,
            -(float(kv[1]["row"].get("confidence") or 0.0)),
        ))
        items.sort(key=lambda kv: -kv[1]["seedCount"])
        return [
            self._asSharedDict(entry["row"], entry["roles"], entry["seedCount"],
                               derivedIds)
            for _factId, entry in items[:cap]
        ]

    def _sharedBaseClauses(self, moment: datetime.datetime, tenant: str,
                           allowedCategories: Optional[List[str]]
                           ) -> tuple:
        """共享扩展的公共过滤段（与 _walk 同口径，单一来源）。"""
        currentClause, currentValues = KnowledgeFactStore.currentFactWhere("f", moment)
        clauses = [currentClause, "f.record_kind = 'triple'"]
        values: List[Any] = list(currentValues)
        if self._agentId:
            clauses.append("f.agent_id = ?")
            values.append(self._agentId)
        tenantClause, tenantParams = tenant_sql_where(str(tenant or "default"), alias="f")
        clauses.append(tenantClause)
        values.extend(tenantParams)
        if allowedCategories is not None:
            catValues = [str(c) for c in allowedCategories if str(c)]
            clauses.append("f.category IN (%s)" % ",".join("?" * len(catValues)))
            values.extend(catValues)
        ledger = getattr(self._store, "_derivationLedger", None)
        if not conditionClassRouteOn() and ledger is not None:
            clauses.append(ledger.derivedExclusionClause("f"))
        return clauses, values

    def _sharedSeedRows(self, keys: List[str], tenant: str) -> List[Any]:
        placeholders = ",".join("?" * len(keys))
        tenantClause, tenantParams = tenant_sql_where(str(tenant or "default"),
                                                      alias="s")
        sql = ("SELECT subject_key, canonical_label, normalized_label"
               " FROM knowledge_subjects s WHERE s.subject_key IN (%s)"
               " AND s.status = 'active' AND %s" % (placeholders, tenantClause))
        params: List[Any] = [*keys, *tenantParams]
        if self._agentId:
            sql += " AND s.agent_id = ?"
            params.append(self._agentId)
        with self._store._lock:
            return self._store._conn.execute(sql, params).fetchall()

    def _sharedReverseFacts(self, clauses: List[str], values: List[Any],
                            norm: str, cap: int) -> List[Any]:
        """反向事实：种子作客体（object 归一 = 种子规范名）。"""
        sql = ("SELECT f.* FROM knowledge_facts f WHERE %s"
               " AND lower(trim(f.object_term)) = ?"
               " ORDER BY (f.confidence IS NULL), f.confidence DESC,"
               " f.recorded_at DESC, f.fact_id LIMIT ?" % " AND ".join(clauses))
        with self._store._lock:
            return self._store._conn.execute(sql, [*values, norm, cap]).fetchall()

    def _sharedSiblingFacts(self, clauses: List[str], values: List[Any],
                            seedKey: str, seedNorm: str, cap: int,
                            tenant: str) -> List[Any]:
        """兄弟事实：与种子共同出现在事实中的实体（两侧）的事实。

        先取共现实体键：种子作为 subject 的客体实体（object_term 反查主体）
        + 种子作为 object 的 subject；再取这些实体**在事实两侧出现过**的事实
        （以它们为 subject，或以它们的规范名为 object）。
        """
        coKeys: List[str] = []
        coNorms: List[str] = []

        def _addCo(key: str, norm: str) -> None:
            if key and key != seedKey and key not in coKeys:
                coKeys.append(key)
                if norm:
                    coNorms.append(norm)

        if seedNorm:
            sql = ("SELECT DISTINCT lower(trim(f.object_term)) AS norm"
                   " FROM knowledge_facts f WHERE %s AND f.subject_key = ?"
                   % " AND ".join(clauses))
            with self._store._lock:
                norms = [str(r["norm"] or "")
                         for r in self._store._conn.execute(
                             sql, [*values, seedKey]).fetchall()]
            norms = [n for n in dict.fromkeys(norms) if n]
            if norms:
                tenantClause, tenantParams = tenant_sql_where(
                    str(tenant or "default"), alias="s")
                sql2 = ("SELECT subject_key, normalized_label FROM knowledge_subjects s"
                        " WHERE s.normalized_label IN (%s) AND s.status = 'active'"
                        " AND %s" % (",".join("?" * len(norms)), tenantClause))
                params: List[Any] = [*norms, *tenantParams]
                if self._agentId:
                    sql2 += " AND s.agent_id = ?"
                    params.append(self._agentId)
                with self._store._lock:
                    for row in self._store._conn.execute(sql2, params).fetchall():
                        _addCo(str(row["subject_key"] or ""),
                               str(row["normalized_label"] or ""))
        if seedNorm:
            sql3 = ("SELECT DISTINCT f.subject_key FROM knowledge_facts f WHERE %s"
                    " AND lower(trim(f.object_term)) = ?" % " AND ".join(clauses))
            with self._store._lock:
                subjects = [str(r["subject_key"] or "")
                            for r in self._store._conn.execute(
                                sql3, [*values, seedNorm]).fetchall()]
            for key in subjects:
                if key and key != seedKey and key not in coKeys:
                    subj = self._store.subjectFor(key) or {}
                    if str(subj.get("status") or "") == "active":
                        _addCo(key, str(subj.get("normalized_label") or ""))
        if not coKeys:
            return []
        normList = [n for n in dict.fromkeys(coNorms) if n]
        conds = ["f.subject_key IN (%s)" % ",".join("?" * len(coKeys))]
        params = list(coKeys)
        if normList:
            conds.append("lower(trim(f.object_term)) IN (%s)"
                         % ",".join("?" * len(normList)))
            params.extend(normList)
        sql4 = ("SELECT f.* FROM knowledge_facts f WHERE %s AND (%s)"
                " ORDER BY (f.confidence IS NULL), f.confidence DESC,"
                " f.recorded_at DESC, f.fact_id LIMIT ?"
                % (" AND ".join(clauses), " OR ".join(conds)))
        with self._store._lock:
            return self._store._conn.execute(sql4, [*values, *params, cap]).fetchall()

    def _asSharedDict(self, fact: Dict[str, Any], roles: set, seedCount: int,
                      derivedIds: set) -> Dict[str, Any]:
        subject = self._store.subjectFor(fact["subject_key"]) or {}
        evidence = self._assertionEvidence(fact["fact_id"])
        return {
            "id": fact["fact_id"],
            "subject": str(subject.get("canonical_label", "") or ""),
            "predicate": fact["predicate_term_id"],
            "object": fact["object_term"],
            "confidence": fact["confidence"],
            "via": "shared_entity",
            "shared_role": "reverse" if "reverse" in roles else "sibling",
            "shared_seed_count": int(seedCount),
            "source": evidence["source"],
            "entry_id": evidence["entry_id"],
            "source_span": evidence["source_span"],
            "tenant_id": resolve_tenant(fact),
            "via_derived": fact["fact_id"] in derivedIds,
        }
