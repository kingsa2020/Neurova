# -*- coding: utf-8 -*-
"""schema 目录 → 本体术语/关系建议器（对照研究 P1-2，2026-11-15）。

从 P1-1 的 schema 目录自动产出**候选**（不直接落本体）：

- 术语建议（kind=term）：表 → 业务概念命名 + 描述 + 同义词 + 列显示名。
  确定性基线（humanize 表名）永远可用；给了 llm_call 才做 LLM 精化，
  LLM 失败/畸形输出回退确定性结果（不吞成空建议）。
- 关系候选：外键边（目录声明键 + 命名规约推断 `*_id`）进**既有**
  `ontology_relation_candidates` 审批流（B8 面不另造第二审批表）；
  命名规约推断的边可选做 join 探针数据证实（probe，按源显式开），
  证实后置信度上调、payload 记 confirmed_by。

治理纪律：机器只产候选，术语登记只发生在审批通过时（走注册表单点）；
被拒目标不再重新生成（人工否决是决定，不是噪声）。
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

from neurova.core.json_extract import extractJsonObject
from neurova.core.time_utils import nowIso as _now

#: v52：schema 建议表。关系候选不在此表（复用 ontology_relation_candidates）。
_SCHEMA_V52_SUGGESTIONS = """
CREATE TABLE IF NOT EXISTS ontology_schema_suggestions (
    suggestion_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    source_id TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'term',
    target TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    basis TEXT NOT NULL DEFAULT 'rule',
    confidence REAL,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL,
    reviewed_at TEXT,
    reviewed_by TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_schema_suggestions_review
    ON ontology_schema_suggestions(tenant_id, status, created_at);
CREATE UNIQUE INDEX IF NOT EXISTS ux_schema_suggestions_target
    ON ontology_schema_suggestions(tenant_id, source_id, kind, target);
"""

_SUGGESTION_STATUSES = ("pending", "approved", "rejected")

#: v54（对照研究 P3-1a，2026-11-19）：审批决策绑定证据内容哈希——建议生成时
#: 记下 payload_json 的 sha256 截断，人工审批请求必须回带同一哈希。
#: 存量行为空串：不带哈希放行（兼容），带哈希按不匹配拒。
_SCHEMA_V54_SUGGESTION_EVIDENCE = """
ALTER TABLE ontology_schema_suggestions
    ADD COLUMN evidence_hash TEXT NOT NULL DEFAULT '';
"""

_LLM_ENRICH_PROMPT = """你是数据目录编辑。根据表名与列清单给出业务概念命名。
输出严格 JSON（不要解释）：
{{"name": "业务概念名（如 Sales Order）", "description": "一句话业务定义",
  "synonyms": ["同义词"], "columns": [{{"column": "物理列名", "display_name": "显示名"}}]}}
约束：columns 必须覆盖给出的每个物理列，display_name 用业务词（空格分隔）。
表名：{table}
列：{columns}"""

_TOKEN_SPLIT = re.compile(r"[\W_]+", re.UNICODE)
#: 命名规约外键列：xxx_id；本体词形归一后与既有表名比对
_FK_COLUMN_RE = re.compile(r"^(?P<base>.+)_id$", re.IGNORECASE)
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?$")

# ── U10 画像证据权重口径（2026-11-23）────────────────────────────────
# 画像证据只上调**命名规约推断**边（declared=False 且未被 join 探针证实）。
# 两个子证据：
#   高唯一性：样本内 distinct/行数 ≥ 0.9（列近乎无重复 → 键候选信号）+0.08；
#   值域重叠：源列与目标列 min/max 数值区间相交（任一侧非数值回退样例值
#             交集非空）+0.07。
# 齐备 = 0.4+0.08+0.07 = 0.55。既有三类证据的相对次序不倒挂：
#   命名规约 0.4 < 命名+画像（≤0.55）< 声明外键 0.6 < join 探针证实 0.75；
# 声明外键边与探针证实边不叠加画像加成（DDL/数据级证据已更强，画像不越权）。
_PROFILE_UNIQUENESS_BOOST = 0.08
_PROFILE_RANGE_BOOST = 0.07
_PROFILE_UNIQUENESS_RATIO = 0.9


def _profileFloat(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _profileSamples(profile: Dict[str, Any]) -> List[str]:
    raw = profile.get("profile_samples_json")
    if isinstance(raw, (list, tuple)):
        return [str(v) for v in raw]
    try:
        data = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return [str(v) for v in data] if isinstance(data, list) else []


def _profileHighlyUnique(profile: Dict[str, Any]) -> bool:
    """样本内 distinct/行数 ≥ 0.9 判高唯一；行数 0 或未采样（None）不判。"""
    distinct = profile.get("profile_distinct")
    sampleRows = profile.get("profile_sample_rows")
    if distinct is None or not sampleRows:
        return False
    return (float(distinct) / float(sampleRows)) >= _PROFILE_UNIQUENESS_RATIO


def _profileRangeOverlap(source: Dict[str, Any], target: Dict[str, Any]) -> bool:
    """值域重叠：两侧 min/max 都可数值化时按区间相交判；否则回退样例值交集。"""
    sourceMin = _profileFloat(source.get("profile_min"))
    sourceMax = _profileFloat(source.get("profile_max"))
    targetMin = _profileFloat(target.get("profile_min"))
    targetMax = _profileFloat(target.get("profile_max"))
    if None not in (sourceMin, sourceMax, targetMin, targetMax):
        return max(sourceMin, targetMin) <= min(sourceMax, targetMax)
    sourceSamples = set(_profileSamples(source))
    if not sourceSamples:
        return False
    return any(sample in sourceSamples for sample in _profileSamples(target))


def _profileEvidenceBoost(sourceProfile: Optional[Dict[str, Any]],
                          targetProfile: Optional[Dict[str, Any]]
                          ) -> Tuple[float, List[str]]:
    """画像证据 → (置信度加成, 理由清单)。任一画像缺席（未采样）不加成，
    不冒充——画像缺失与「证据否定」是两回事。"""
    if not sourceProfile or not targetProfile:
        return 0.0, []
    boost = 0.0
    reasons: List[str] = []
    if _profileHighlyUnique(sourceProfile):
        boost += _PROFILE_UNIQUENESS_BOOST
        reasons.append("高唯一性")
    if _profileRangeOverlap(sourceProfile, targetProfile):
        boost += _PROFILE_RANGE_BOOST
        reasons.append("值域重叠")
    return boost, reasons


#: 兼容导出名（`cq_extension` 等调用方沿用）；实现统一在 `neurova.core.json_extract`。
parseLlmJson = extractJsonObject


def humanizeTableName(tableName: str) -> str:
    """`sales_orders` → "Sales Orders"（确定性命名基线，无 LLM 也成立）。"""
    parts = [p for p in _TOKEN_SPLIT.split(str(tableName or "")) if p]
    return " ".join(p[:1].upper() + p[1:] for p in parts)


def _slugTermId(name: str) -> str:
    parts = [p for p in _TOKEN_SPLIT.split(str(name or "")) if p]
    return "".join(p[:1].upper() + p[1:] for p in parts) or "SchemaTerm"


def _inferFkEdges(tables: List[Dict[str, Any]],
                  declaredEdges: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """外键边 = 目录声明键（confidence 0.6）＋ 命名规约推断（0.4，去重）。

    推断口径：列名 `xxx_id`，剥离 `_id` 后与同源某表名（含复数/下划线归一）
    匹配，且不是该表自己的主键自引用。
    """
    edges: List[Dict[str, Any]] = []
    seen: set = set()
    tableNames = {str(t.get("table_name") or "") for t in tables}
    normalizedTables = {re.sub(r"[\W_]+", "", n.lower()): n for n in tableNames}
    for edge in declaredEdges:
        key = (edge.get("source_table"), edge.get("source_column"),
               edge.get("target_table"), edge.get("target_column"))
        if key not in seen:
            seen.add(key)
            edges.append({**edge, "declared": True, "confidence": 0.6})
    for table in tables:
        tableName = str(table.get("table_name") or "")
        for column in table.get("columns") or []:
            columnName = str(column.get("column_name") or "")
            match = _FK_COLUMN_RE.match(columnName)
            if not match:
                continue
            base = re.sub(r"[\W_]+", "", match.group("base").lower())
            targetTable = normalizedTables.get(base)
            if not targetTable or targetTable == tableName:
                continue  # 无对应表 / 自引用不推断
            key = (tableName, columnName, targetTable, "id")
            if key in seen:
                continue
            seen.add(key)
            edges.append({"source_table": tableName, "source_column": columnName,
                          "target_table": targetTable, "target_column": "",
                          "declared": False, "confidence": 0.4})
    return edges


class SchemaSuggester:
    """schema 目录 → 术语/关系候选的唯一产出面。"""

    def __init__(self, store: Any, catalog: Any = None,
                 relationCandidates: Any = None, termRegistry: Any = None) -> None:
        self._store = store
        if catalog is None:
            from ..enterprise.schema_catalog import SchemaCatalogStore

            catalog = SchemaCatalogStore(store)
        self._catalog = catalog
        if relationCandidates is None:
            from .relation_candidates import RelationCandidateStore

            relationCandidates = RelationCandidateStore(store)
        self._relations = relationCandidates
        if termRegistry is None:
            from .term_registry import OntologyTermRegistry

            termRegistry = OntologyTermRegistry(store)
        self._terms = termRegistry
        from ..foundation.foundation_schema import applyTo

        with self._store._lock, self._store._conn:
            applyTo(self._store._conn)

    @property
    def catalog(self) -> Any:
        """schema 目录存储的公开访问面（跨模块调用者不得直取 `_catalog`）。"""
        return self._catalog

    # ── 产出 ────────────────────────────────────────────────

    def runForSource(self, tenantId: str, sourceId: str, llmCall: Optional[Callable[[str], str]] = None,
                     probeRunner: Optional[Callable[[str], List[Dict[str, Any]]]] = None
                     ) -> Dict[str, Any]:
        """对单个源跑一轮建议：术语建议落 suggestions 表，关系候选进审批流。

        probeRunner：可选只读探针执行器（端点层由适配器 executeReadonly 构造）；
        给了才对**命名规约推断**的外键边做 join 探针证实，失败/不可用如实降级。
        """
        tenant = str(tenantId or "default")
        source = str(sourceId or "")
        tables = self._catalog.listTables(tenant, sourceId=source, limit=10000)
        declaredEdges = self._catalog.foreignKeyEdges(tenant, sourceId=source)
        # listTables 行不带列集；推断与命名都要列，逐表取一次明细
        tableViews: List[Dict[str, Any]] = []
        for table in tables:
            detail = self._catalog.tableDetail(tenant, str(table["catalog_table_id"])) or {}
            tableViews.append({**table, "columns": list(detail.get("columns") or [])})
        # U10：列画像索引（(表名, 列名) → 目录列行）。列行自带 v59 画像列
        # （profile_distinct/null_rate/min/max/samples_json/sample_rows），
        # 未采样列该值为缺省（None/0/'[]'），画像证据如实不加成。
        columnProfiles: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for table in tableViews:
            for column in table.get("columns") or []:
                columnProfiles[(str(table["table_name"]),
                                str(column.get("column_name") or ""))] = column
        termsCreated = 0
        relationsCreated = 0
        probesConfirmed = 0
        for table in tableViews:
            tableName = str(table["table_name"])
            target = "term:%s:%s" % (source, tableName)
            if self._hasActiveSuggestion(tenant, source, "term", target):
                continue
            payload = self._termPayload(table, llmCall)
            self._recordSuggestion(tenant, source, "term", target, payload,
                                   basis=payload.pop("_basis", "rule"),
                                   confidence=payload.pop("_confidence", 0.5))
            termsCreated += 1
        for edge in _inferFkEdges(tableViews, declaredEdges):
            surface = humanizeTableName(
                re.sub(r"_id$", "", str(edge["source_column"]), flags=re.IGNORECASE))
            sourceEntryId = "catalog:%s:%s:%s" % (source, edge["source_table"],
                                                  edge["source_column"])
            sourceText = "%s.%s → %s%s（%s）" % (
                edge["source_table"], edge["source_column"], edge["target_table"],
                "." + str(edge["target_column"]) if edge.get("target_column") else "",
                "声明外键" if edge.get("declared") else "命名规约推断")
            confidence = float(edge.get("confidence") or 0.4)
            probeConfirmed = False
            if probeRunner is not None and not edge.get("declared"):
                confirmed = self._probeEdge(probeRunner, edge)
                if confirmed:
                    confidence = 0.75
                    probesConfirmed += 1
                    probeConfirmed = True
                    sourceText += "；join 探针证实"
            if not edge.get("declared") and not probeConfirmed:
                # U10 画像证据（只上调命名规约推断边；目标列缺省按 id 惯例，
                # 与 _probeEdge 的目标列取法一致）
                targetColumnName = str(edge.get("target_column") or "id")
                boost, reasons = _profileEvidenceBoost(
                    columnProfiles.get((str(edge["source_table"]),
                                        str(edge["source_column"]))),
                    columnProfiles.get((str(edge["target_table"]),
                                        targetColumnName)))
                if boost:
                    confidence = round(confidence + boost, 6)
                    sourceText += "；画像证据：" + "、".join(reasons)
            candidateId = self._relations.record(
                tenant, surface, sourceEntryId=sourceEntryId,
                sourceText=sourceText, confidence=confidence)
            if candidateId:
                relationsCreated += 1
        return {"source_id": source, "term_suggestions": termsCreated,
                "relation_candidates": relationsCreated,
                "probes_confirmed": probesConfirmed}

    def runForAllSources(self, tenantId: str, llmCall: Optional[Callable[[str], str]] = None,
                         probeRunnerFactory: Optional[Callable[[str], Any]] = None,
                         maxWorkers: int = 3) -> Dict[str, Any]:
        """全源并行跑建议（P3-3 有界并行：worker 异常逐项隔离，结果按序回收）。"""
        from .compile_kit import runBounded

        tenant = str(tenantId or "default")
        sources = self._catalog.sourcesInCatalog(tenant)
        summaries: List[Dict[str, Any]] = []

        def _worker(sourceId: str, _position: int) -> Dict[str, Any]:
            probeRunner = None
            if probeRunnerFactory is not None:
                probeRunner = probeRunnerFactory(sourceId)
            return self.runForSource(tenant, sourceId, llmCall=llmCall,
                                     probeRunner=probeRunner)

        outcome = runBounded(sources, _worker, maxWorkers=maxWorkers,
                             onResult=summaries.append)
        return {"sources": summaries, "errors": outcome["errors"]}

    # ── 审批 ────────────────────────────────────────────────

    def listSuggestions(self, tenantId: str, status: str = "pending",
                        sourceId: str = "", kind: str = "",
                        limit: int = 100) -> List[Dict[str, Any]]:
        if status not in _SUGGESTION_STATUSES:
            raise ValueError("未知建议状态 %r（有效值: %s）"
                             % (status, " / ".join(_SUGGESTION_STATUSES)))
        from neurova.core.tenant_db import TenantConnection
        from neurova.core.tenant_scope import TenantScope, tenantSqlPredicate

        scope = TenantScope(str(tenantId or "default").strip() or "default")
        connection = TenantConnection(self._store.connection, scope=scope)
        clauses = [tenantSqlPredicate(), "status = :status"]
        params: Dict[str, Any] = {"status": status}
        if sourceId:
            clauses.append("source_id = :sourceId")
            params["sourceId"] = str(sourceId)
        if kind:
            clauses.append("kind = :kind")
            params["kind"] = str(kind)
        params["limit"] = max(1, int(limit))
        sql = (
            "SELECT * FROM ontology_schema_suggestions WHERE " + " AND ".join(clauses)
            + " ORDER BY created_at, suggestion_id LIMIT :limit"
        )
        with self._store._lock:
            try:
                rows = connection.fetchAll(sql, params)
            finally:
                connection.close()
        out = []
        for row in rows:
            d = dict(row)
            d["payload"] = json.loads(d.pop("payload_json", "{}") or "{}")
            out.append(d)
        return out

    def decideSuggestion(self, tenantId: str, suggestionId: str, decision: str,
                         reviewedBy: str = "", evidenceHash: str = "",
                         evidenceMode: str = "shadow") -> Dict[str, Any]:
        """人工处置：approved 落术语并回填目录链接；rejected 留审计不再重生。

        证据哈希绑定（P3-1a）：建议带 evidence_hash 时审批请求必须回带同一哈希。
        AJ-3：payload 可选带 `rationale`/`evidenceRefs`，审批回执展示确定性证据
        报告；evidenceMode=shadow 只记账，enforce 下证据未通过即拒绝。
        """
        if decision not in ("approved", "rejected"):
            raise ValueError("decision 只允许 approved|rejected，收到 %r" % decision)
        mode = str(evidenceMode or "shadow").strip().lower()
        from .schema_evidence import SCHEMA_EVIDENCE_MODES, validateSchemaEditEvidence
        if mode not in SCHEMA_EVIDENCE_MODES:
            raise ValueError("evidenceMode 仅允许 %s，收到 %r"
                             % (" / ".join(SCHEMA_EVIDENCE_MODES), evidenceMode))
        tenant = str(tenantId or "default")
        from neurova.core.tenant_db import TenantConnection
        from neurova.core.tenant_scope import TenantScope, tenantSqlPredicate

        scope = TenantScope(tenant.strip() or "default")
        connection = TenantConnection(self._store.connection, scope=scope)
        sql = (
            "SELECT * FROM ontology_schema_suggestions WHERE " + tenantSqlPredicate()
            + " AND suggestion_id = :suggestionId"
        )
        with self._store._lock:
            try:
                row = connection.fetchOne(sql, {"suggestionId": str(suggestionId or "")})
            finally:
                connection.close()
        if row is None:
            raise LookupError("建议不存在: %s" % suggestionId)
        if row["status"] != "pending":
            raise ValueError("建议 %s 已是 %s 态，不能重复审批"
                             % (suggestionId, row["status"]))
        expectedHash = str(row["evidence_hash"] or "") if "evidence_hash" in row.keys() else ""
        if expectedHash:
            got = str(evidenceHash or "").strip()
            if not got:
                raise ValueError(
                    "建议 %s 绑定了证据哈希，审批请求必须回带 evidence_hash"
                    % suggestionId)
            if got != expectedHash:
                raise ValueError(
                    "建议 %s 的证据哈希不匹配（expected %s, got %s）"
                    % (suggestionId, expectedHash, got))
        payload = json.loads(row["payload_json"] or "{}")
        evidenceReport = None
        if decision == "approved" and mode != "off":
            evidenceReport = validateSchemaEditEvidence(
                self._store, tenant, [{
                    "targetType": "schema_suggestion",
                    "targetId": str(row["target"] or suggestionId),
                    "rationale": payload.get("rationale") or "",
                    "evidenceRefs": payload.get("evidenceRefs",
                                                payload.get("evidence_refs")),
                }], registry=self._terms)
            evidenceReport["mode"] = mode
            if mode == "enforce" and evidenceReport["verdict"] == "fail":
                summary = evidenceReport["summary"]
                raise ValueError(
                    "evidence fail：schema 建议 %s 证据校验未通过（缺理由 %d / 无效引用 %d）"
                    % (suggestionId, summary["missingRationale"], summary["invalidRefs"]))
        applied: Dict[str, Any] = {}
        if decision == "approved" and row["kind"] == "term":
            termId = _slugTermId(str(payload.get("name") or ""))
            if self._terms.term(termId, tenantId=tenant) is None:
                self._terms.register(
                    termId, "concept",
                    label=str(payload.get("name") or ""),
                    definition=str(payload.get("description") or ""),
                    aliases=[str(a) for a in (payload.get("synonyms") or [])],
                    tenantId=tenant, actorId=str(reviewedBy or ""),
                    reason=str(payload.get("rationale")
                               or ("schema 建议批准：%s" % suggestionId)))
            self._catalog.linkTableTerm(tenant, str(payload.get("table_id") or ""), termId)
            applied = {"term_id": termId,
                       "table_id": str(payload.get("table_id") or "")}
        elif decision == "approved" and row["kind"] in ("cq_term", "cq_rule"):
            # AJ-4：CQ 驱动扩展候选（术语/规则）批准统一走 pipeline.run（dry-run+基线）
            from .pipeline import OntologyPipeline

            pipeline = OntologyPipeline(self._store)
            rationale = str(payload.get("rationale")
                            or ("CQ 扩展建议批准：%s" % suggestionId))
            evidenceRefs = list(payload.get("evidenceRefs")
                                or payload.get("evidence_refs") or [])
            if row["kind"] == "cq_term":
                termSpec: Dict[str, Any] = {
                    "termId": str(payload.get("termId") or "").strip(),
                    "kind": str(payload.get("kind") or "concept"),
                    "label": str(payload.get("label") or payload.get("termId") or ""),
                    "definition": str(payload.get("definition") or ""),
                    "rationale": rationale, "evidenceRefs": evidenceRefs,
                }
                if payload.get("parentTermId"):
                    termSpec["parentTermId"] = str(payload["parentTermId"])
                if payload.get("aliases"):
                    termSpec["aliases"] = list(payload["aliases"])
                runResult = pipeline.run(
                    agentId="default", tenantId=tenant, termUpserts=[termSpec],
                    factCandidates=[], createdBy=str(reviewedBy or ""),
                    reason=rationale, evidenceMode=mode)
            else:
                ruleSpec: Dict[str, Any] = {
                    "ruleId": str(payload.get("ruleId") or "").strip(),
                    "headPredicate": str(payload.get("headPredicate") or "").strip(),
                    "body": list(payload.get("body") or []),
                    "rationale": rationale, "evidenceRefs": evidenceRefs,
                }
                for key in ("headSubjectVar", "headObjectConst", "materialization"):
                    if payload.get(key):
                        ruleSpec[key] = payload[key]
                runResult = pipeline.run(
                    agentId="default", tenantId=tenant, ruleRegistrations=[ruleSpec],
                    factCandidates=[], createdBy=str(reviewedBy or ""),
                    reason=rationale, evidenceMode=mode)
            if not runResult.get("accepted"):
                raise ValueError(
                    "CQ 扩展建议应用失败：%s"
                    % (runResult.get("summary") or "整批拒绝"))
            applied = {"candidate_kind": row["kind"],
                       "baseline_id": str(runResult.get("baselineId") or "")}
        from neurova.core.tenant_db import TenantConnection, TenantQueryBuilder
        from neurova.core.tenant_scope import TenantScope

        scope = TenantScope(tenant.strip() or "default")
        connection = TenantConnection(self._store.connection, scope=scope)
        builder = TenantQueryBuilder(connection, table="ontology_schema_suggestions")
        with self._store._lock, self._store._conn:
            try:
                builder.update(
                    {"status": decision, "reviewed_at": _now(),
                     "reviewed_by": str(reviewedBy or "")},
                    where="suggestion_id = :suggestionId",
                    whereParams={"suggestionId": str(suggestionId or "")})
            finally:
                connection.close()
        result = dict(applied)
        result.update({"suggestion_id": str(suggestionId), "status": decision})
        if evidenceReport is not None:
            result["evidence"] = evidenceReport
        return result

    # ── 内部 ────────────────────────────────────────────────

    def _hasActiveSuggestion(self, tenant: str, source: str, kind: str,
                             target: str) -> bool:
        """同目标已有任何状态的建议行即跳过：pending/approved 不重复生成，
        rejected 也不重生——人工否决是决定，不是噪声（机器不再纠缠）。"""
        from neurova.core.tenant_db import TenantConnection
        from neurova.core.tenant_scope import TenantScope, tenantSqlPredicate

        scope = TenantScope(str(tenant or "default").strip() or "default")
        connection = TenantConnection(self._store.connection, scope=scope)
        sql = (
            "SELECT 1 FROM ontology_schema_suggestions WHERE " + tenantSqlPredicate()
            + " AND source_id = :sourceId AND kind = :kind AND target = :target LIMIT 1"
        )
        with self._store._lock:
            try:
                row = connection.fetchOne(sql, {
                    "sourceId": source, "kind": kind, "target": target,
                })
            finally:
                connection.close()
        return row is not None

    def _recordSuggestion(self, tenant: str, source: str, kind: str, target: str,
                          payload: Dict[str, Any], basis: str,
                          confidence: float) -> str:
        suggestionId = "schsug_%s" % uuid.uuid4().hex[:12]
        payloadJson = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        evidenceHash = hashlib.sha256(payloadJson.encode("utf-8")).hexdigest()[:16]
        from neurova.core.tenant_db import TenantConnection, TenantQueryBuilder
        from neurova.core.tenant_scope import TenantScope

        scope = TenantScope(str(tenant or "default").strip() or "default")
        connection = TenantConnection(self._store.connection, scope=scope)
        builder = TenantQueryBuilder(connection, table="ontology_schema_suggestions")
        with self._store._lock, self._store._conn:
            try:
                builder.insert({
                    "suggestion_id": suggestionId, "source_id": source, "kind": kind,
                    "target": target, "payload_json": payloadJson, "basis": basis,
                    "confidence": confidence, "status": "pending",
                    "evidence_hash": evidenceHash, "created_at": _now(),
                }, orIgnore=True)
            finally:
                connection.close()
        return suggestionId

    def _termPayload(self, table: Dict[str, Any],
                     llmCall: Optional[Callable[[str], str]]) -> Dict[str, Any]:
        """术语建议载荷：确定性基线必得；llmCall 给了才精化，失败回退不吞。"""
        tableName = str(table["table_name"])
        columns = [dict(c) for c in (table.get("columns") or [])]
        columnNameList = [str(c["column_name"]) for c in columns]
        name = humanizeTableName(tableName)
        description = "表 %s 的业务概念，含 %d 列。" % (tableName, len(columns))
        synonyms: List[str] = []
        columnNames = {c: humanizeTableName(c) for c in columnNameList}
        basis = "rule"
        if llmCall is not None:
            try:
                raw = llmCall(_LLM_ENRICH_PROMPT.format(
                    table=tableName, columns=", ".join(columnNameList)))
                data = parseLlmJson(raw)
                if data and str(data.get("name") or "").strip():
                    name = str(data["name"]).strip()
                    description = str(data.get("description") or description).strip() \
                        or description
                    synonyms = [str(s) for s in (data.get("synonyms") or [])
                                if str(s).strip()][:8]
                    llmColumns = data.get("columns") or []
                    mapped = {}
                    for entry in llmColumns:
                        if not isinstance(entry, dict):
                            continue
                        key = str(entry.get("column") or "")
                        if key in columnNames and str(entry.get("display_name") or "").strip():
                            mapped[key] = str(entry["display_name"]).strip()
                    columnNames.update(mapped)
                    basis = "llm"
            except Exception:  # noqa: BLE001 - LLM 失败回退确定性基线，不产空建议
                basis = "rule"
        return {"table_id": str(table["catalog_table_id"]),
                "table_name": tableName,
                "name": name, "description": description, "synonyms": synonyms,
                "columns": [{"column": c, "display_name": d}
                            for c, d in columnNames.items()],
                "_basis": basis, "_confidence": 0.7 if basis == "llm" else 0.5}

    @staticmethod
    def _probeEdge(probeRunner: Callable[[str], List[Dict[str, Any]]],
                   edge: Dict[str, Any]) -> bool:
        """join 探针：两表按推断键连一行即证实（值域核对留给有采样的后续批）。"""
        sourceTable = str(edge.get("source_table") or "")
        sourceColumn = str(edge.get("source_column") or "")
        targetTable = str(edge.get("target_table") or "")
        targetColumn = str(edge.get("target_column") or "id")
        for ident in (sourceTable, sourceColumn, targetTable, targetColumn):
            if not _IDENTIFIER_RE.match(ident):
                return False
        sql = ("SELECT 1 AS hit FROM {st} s JOIN {tt} t"
               " ON CAST(s.{sc} AS TEXT) = CAST(t.{tc} AS TEXT) LIMIT 1").format(
            st=sourceTable, sc=sourceColumn, tt=targetTable, tc=targetColumn)
        try:
            rows = probeRunner(sql)
        except Exception:  # noqa: BLE001 - 探针失败＝未证实，不抬置信度
            return False
        return bool(rows)
