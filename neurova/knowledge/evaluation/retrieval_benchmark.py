"""检索质量离线评测台架（工单 002，设计文档 §8）。

主锚地位：本批所有"检索变好了"的结论都必须落在这里的读数上，治理指标只作辅证。
纪律：读数取不到即 `unevidenced` 并写明缺哪样，绝不按 `passed` 处理（ADR 0016）。
"""

from __future__ import annotations

import json
import math
import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from neurova.core.db_migration import migrate as apply_migrations, register_migration
from neurova.core.logger import get_logger

from neurova.knowledge.foundation.storage_fence import (
    PRODUCTION_STORAGE_DIR,
    assertNotUnderProductionStorage,
)
from neurova.knowledge.hybrid import hybrid_search_knowledge
from neurova.core.time_utils import nowIso as _now

logger = get_logger(__name__)

_LABEL_METHODS = ("title_literal", "tag", "category")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS evaluation_cases (
    case_id TEXT PRIMARY KEY,
    query TEXT NOT NULL,
    expected_ids TEXT NOT NULL DEFAULT '[]',
    domain TEXT NOT NULL DEFAULT '',
    labeling_method TEXT NOT NULL DEFAULT 'manual',
    created_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS evaluation_runs (
    run_id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL DEFAULT '',
    case_count INTEGER NOT NULL DEFAULT 0,
    top_k INTEGER NOT NULL DEFAULT 5,
    measure_state TEXT NOT NULL DEFAULT 'measured',
    missing_reason TEXT NOT NULL DEFAULT '',
    context_json TEXT NOT NULL DEFAULT '{}',
    recall_at_k REAL,
    mrr REAL,
    unhit_rate REAL,
    is_baseline INTEGER NOT NULL DEFAULT 0,
    frozen_at TEXT,
    note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS evaluation_findings (
    run_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    query TEXT NOT NULL,
    hit_ids TEXT NOT NULL DEFAULT '[]',
    reciprocal_rank REAL NOT NULL DEFAULT 0,
    recall_at_k REAL NOT NULL DEFAULT 0,
    unhit INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_eval_findings_run ON evaluation_findings(run_id);
"""
register_migration(1, _SCHEMA, domain="knowledge_evaluation")

# v2：NDCG@k、精排变体与增益。旧 run 的这些列为 NULL，不是 0——没测过就是没测过。
_SCHEMA_V2 = """
ALTER TABLE evaluation_runs ADD COLUMN ndcg_at_k REAL;
ALTER TABLE evaluation_runs ADD COLUMN rerank_ndcg_at_k REAL;
ALTER TABLE evaluation_runs ADD COLUMN rerank_gain REAL;
ALTER TABLE evaluation_runs ADD COLUMN variant TEXT NOT NULL DEFAULT '';
ALTER TABLE evaluation_findings ADD COLUMN ndcg_at_k REAL NOT NULL DEFAULT 0;
ALTER TABLE evaluation_findings ADD COLUMN rerank_ndcg_at_k REAL;
"""
register_migration(2, _SCHEMA_V2, domain="knowledge_evaluation")

# v3（AH-1，2026-12-02）：本体检索证据层——条目/事实/AE@k/证据区间与租户分区。
# 旧 run 的新指标保持 NULL；迁移存量行回填 default，不写 NULL 通配。
_SCHEMA_V3 = """
ALTER TABLE evaluation_cases ADD COLUMN case_kind TEXT NOT NULL DEFAULT 'entry';
ALTER TABLE evaluation_cases ADD COLUMN expected_fact_ids TEXT NOT NULL DEFAULT '[]';
ALTER TABLE evaluation_cases ADD COLUMN expected_spans TEXT NOT NULL DEFAULT '[]';
ALTER TABLE evaluation_cases ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE evaluation_cases ADD COLUMN agent_id TEXT NOT NULL DEFAULT '';
ALTER TABLE evaluation_runs ADD COLUMN entry_recall_at_k REAL;
ALTER TABLE evaluation_runs ADD COLUMN fact_recall_at_k REAL;
ALTER TABLE evaluation_runs ADD COLUMN all_evidence_at_k REAL;
ALTER TABLE evaluation_runs ADD COLUMN span_recall_at_k REAL;
ALTER TABLE evaluation_runs ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE evaluation_runs ADD COLUMN agent_id TEXT NOT NULL DEFAULT '';
ALTER TABLE evaluation_findings ADD COLUMN hit_fact_ids TEXT NOT NULL DEFAULT '[]';
ALTER TABLE evaluation_findings ADD COLUMN fact_recall REAL;
ALTER TABLE evaluation_findings ADD COLUMN all_evidence INTEGER;
ALTER TABLE evaluation_findings ADD COLUMN span_recall REAL;
ALTER TABLE evaluation_findings ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE evaluation_findings ADD COLUMN agent_id TEXT NOT NULL DEFAULT '';
CREATE INDEX IF NOT EXISTS idx_eval_cases_scope
    ON evaluation_cases(tenant_id, agent_id, created_at);
CREATE INDEX IF NOT EXISTS idx_eval_runs_scope
    ON evaluation_runs(tenant_id, agent_id, started_at);
"""
register_migration(3, _SCHEMA_V3, domain="knowledge_evaluation")

# v4（AH-1b，2026-12-02）：复现纪律——外部身份 + run 工件目录/配置摘要/排除计数。
_SCHEMA_V4 = """
ALTER TABLE evaluation_cases ADD COLUMN external_id TEXT NOT NULL DEFAULT '';
CREATE UNIQUE INDEX IF NOT EXISTS ux_eval_case_external
    ON evaluation_cases(tenant_id, agent_id, external_id)
    WHERE external_id != '';
ALTER TABLE evaluation_runs ADD COLUMN artifact_dir TEXT NOT NULL DEFAULT '';
ALTER TABLE evaluation_runs ADD COLUMN config_digest TEXT NOT NULL DEFAULT '';
ALTER TABLE evaluation_runs ADD COLUMN excluded_count INTEGER NOT NULL DEFAULT 0;
"""
register_migration(4, _SCHEMA_V4, domain="knowledge_evaluation")

_CASE_KINDS = ("entry", "fact", "multi_hop")


def _sha256Text(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _safePathSegment(value: str) -> str:
    import re

    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or ""))
    return cleaned.strip("._") or "default"


def _dedupeIds(values: Any) -> List[str]:
    out: List[str] = []
    seen: set = set()
    for value in values or []:
        key = str(value or "")
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(key)
    return out


def _avg(values: List[float]) -> Optional[float]:
    if not values:
        return None
    return round(sum(values) / len(values), 6)


def spanCoverage(
    expectedSpans: List[Dict[str, Any]], returnedSpans: List[Dict[str, Any]],
) -> float:
    """期望区间必须被同一 entry 的返回区间**包含**（起点≤、终点≥）。"""
    if not expectedSpans:
        return 0.0
    hits = 0
    for expected in expectedSpans:
        if not isinstance(expected, dict):
            continue
        entryId = str(expected.get("entry_id") or "")
        try:
            start = int(expected.get("start"))
            end = int(expected.get("end"))
        except (TypeError, ValueError):
            continue
        for returned in returnedSpans or []:
            if not isinstance(returned, dict):
                continue
            if str(returned.get("entry_id") or "") != entryId:
                continue
            try:
                rStart = int(returned.get("start"))
                rEnd = int(returned.get("end"))
            except (TypeError, ValueError):
                continue
            if rStart <= start and rEnd >= end:
                hits += 1
                break
    return hits / len(expectedSpans)


def computeCaseMetrics(
    case: Dict[str, Any], result: Dict[str, Any], topK: int = 5,
) -> Dict[str, Any]:
    """单 case 指标的唯一算法源：runOntology 与离线复核器共用。"""
    entryIds = _dedupeIds(result.get("entry_ids") or [])[:topK]
    factIds = _dedupeIds(result.get("fact_ids") or [])[:topK]
    returnedSpans = list(result.get("spans") or [])
    expectedEntries = set(json.loads(case.get("expected_ids") or "[]"))
    expectedFacts = set(json.loads(case.get("expected_fact_ids") or "[]"))
    expectedSpans = list(json.loads(case.get("expected_spans") or "[]"))

    entryRecall = (
        len(expectedEntries & set(entryIds)) / len(expectedEntries)
        if expectedEntries else None
    )
    factRecall = (
        len(expectedFacts & set(factIds)) / len(expectedFacts)
        if expectedFacts else None
    )
    if expectedEntries or expectedFacts:
        allEvidence = (
            1.0 if expectedEntries <= set(entryIds) and expectedFacts <= set(factIds)
            else 0.0
        )
    else:
        allEvidence = None
    spanRecall = spanCoverage(expectedSpans, returnedSpans) if expectedSpans else None

    rr = 0.0
    for rank, hid in enumerate(entryIds, start=1):
        if hid in expectedEntries:
            rr = 1.0 / rank
            break
    return {
        "entry_ids": entryIds,
        "fact_ids": factIds,
        "spans": returnedSpans,
        "entry_recall": entryRecall,
        "fact_recall": factRecall,
        "all_evidence": allEvidence,
        "span_recall": spanRecall,
        "rr": rr,
        "unhit": 0.0 if rr > 0 else 1.0,
        "has_entry": bool(expectedEntries),
    }


def aggregateCaseMetrics(rows: List[Dict[str, Any]]) -> Dict[str, float]:
    entry = [r["entry_recall"] for r in rows if r.get("entry_recall") is not None]
    fact = [r["fact_recall"] for r in rows if r.get("fact_recall") is not None]
    allEvidence = [r["all_evidence"] for r in rows if r.get("all_evidence") is not None]
    span = [r["span_recall"] for r in rows if r.get("span_recall") is not None]
    rr = [r["rr"] for r in rows if r.get("has_entry")]
    unhit = [r["unhit"] for r in rows if r.get("has_entry")]
    return {
        "entry_recall_at_k": _avg(entry),
        "fact_recall_at_k": _avg(fact),
        "all_evidence_at_k": _avg(allEvidence),
        "span_recall_at_k": _avg(span),
        "recall_at_k": _avg(entry),
        "mrr": _avg(rr),
        "unhit_rate": _avg(unhit),
    }


# 生产路径只有 storage_fence 一处定义；评测账本与底座库同目录但分库，互不共用存储。
DEFAULT_EVAL_DB = str(Path(PRODUCTION_STORAGE_DIR) / "knowledge_evaluation.db")


class RetrievalBenchmark:
    """标注案例 → 真检索路 → recall@k / MRR / 未命中率，读数落库可对比。"""

    def __init__(self, db_path: str) -> None:
        assertNotUnderProductionStorage(db_path, "评测账本")
        self._db_path = db_path
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._ensureSchema()

    # ── schema ────────────────────────────────────────────────

    def _ensureSchema(self) -> None:
        with self._lock:
            apply_migrations(self._conn, "knowledge_evaluation")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ── 案例 ──────────────────────────────────────────────────

    def addCase(
        self,
        query: str,
        expectedIds: List[str],
        domain: str = "",
        createdBy: str = "",
        labelingMethod: str = "manual",
        *,
        caseKind: str = "entry",
        expectedFactIds: Optional[List[str]] = None,
        expectedSpans: Optional[List[Dict[str, Any]]] = None,
        tenantId: str = "default",
        agentId: str = "",
        externalId: str = "",
        scopeCheck: Optional[Any] = None,
    ) -> str:
        if labelingMethod not in _LABEL_METHODS + ("manual",):
            raise ValueError("未知标注口径: %r（有效值: %s）" % (labelingMethod, _LABEL_METHODS + ("manual",)))
        if caseKind not in _CASE_KINDS:
            raise ValueError("未知案例种类: %r（有效值: %s）" % (caseKind, _CASE_KINDS))
        tenant = str(tenantId or "default")
        agent = str(agentId or "")
        entries = list(expectedIds or [])
        facts = list(expectedFactIds or [])
        spans = list(expectedSpans or [])
        if not entries and not facts and not spans:
            raise ValueError("评测案例至少要有一个期望 entry/fact/span")
        if scopeCheck is not None:
            foreign = list(scopeCheck([*entries, *facts], tenant, agent) or [])
            if foreign:
                raise ValueError(
                    "评测案例跨租户：%s 不属于 tenant=%s agent=%s"
                    % (sorted(foreign)[:5], tenant, agent)
                )
        external = str(externalId or "").strip()
        if external:
            with self._lock:
                exists = self._conn.execute(
                    "SELECT 1 FROM evaluation_cases WHERE tenant_id = ? AND agent_id = ?"
                    " AND external_id = ? LIMIT 1",
                    (tenant, agent, external),
                ).fetchone()
            if exists:
                raise ValueError(
                    "评测案例 external_id 重复：%s（tenant=%s agent=%s）"
                    % (external, tenant, agent)
                )
        case_id = "evc_%s" % uuid.uuid4().hex[:12]
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO evaluation_cases (case_id, query, expected_ids, domain,"
                " labeling_method, created_by, created_at, case_kind, expected_fact_ids,"
                " expected_spans, tenant_id, agent_id, external_id)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (case_id, query, json.dumps(entries, ensure_ascii=False), domain,
                 labelingMethod, createdBy, _now(), caseKind,
                 json.dumps(facts, ensure_ascii=False),
                 json.dumps(spans, ensure_ascii=False), tenant, agent, external),
            )
        return case_id

    def cases(
        self, tenantId: Optional[str] = None, agentId: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if tenantId is not None:
            clauses.append("tenant_id = ?")
            params.append(str(tenantId or "default"))
        if agentId is not None:
            clauses.append("agent_id = ?")
            params.append(str(agentId or ""))
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM evaluation_cases%s ORDER BY created_at, rowid" % where,
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def caseCount(
        self, tenantId: Optional[str] = None, agentId: Optional[str] = None,
    ) -> int:
        clauses: List[str] = []
        params: List[Any] = []
        if tenantId is not None:
            clauses.append("tenant_id = ?")
            params.append(str(tenantId or "default"))
        if agentId is not None:
            clauses.append("agent_id = ?")
            params.append(str(agentId or ""))
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._lock:
            return int(
                self._conn.execute(
                    "SELECT COUNT(*) FROM evaluation_cases%s" % where, params
                ).fetchone()[0]
            )

    def labelingBreakdown(self) -> Dict[str, int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT labeling_method, COUNT(*) AS n FROM evaluation_cases GROUP BY labeling_method"
            ).fetchall()
        return {r["labeling_method"]: int(r["n"]) for r in rows}

    # ── 基线快照的可移植面 ────────────────────────────────────
    # 评测库与语料库都在 .gitignore 的 /data/ 下，只活在本机。基线要能被复查，
    # 至少 case 集必须入库；否则"对比冻结基线"这句话换个人就跑不通。

    def exportCases(self, path: str) -> int:
        cases = self.cases()
        payload = {
            "schema": "neurova.knowledge.evaluation.cases/v2",
            "case_count": len(cases),
            "labeling_breakdown": self.labelingBreakdown(),
            "cases": [
                {
                    "query": c["query"], "expected_ids": json.loads(c["expected_ids"] or "[]"),
                    "domain": c["domain"], "labeling_method": c["labeling_method"],
                    "created_by": c["created_by"],
                    "case_kind": c.get("case_kind") or "entry",
                    "expected_fact_ids": json.loads(c.get("expected_fact_ids") or "[]"),
                    "expected_spans": json.loads(c.get("expected_spans") or "[]"),
                    "tenant_id": c.get("tenant_id") or "default",
                    "agent_id": c.get("agent_id") or "",
                    "external_id": c.get("external_id") or "",
                }
                for c in cases
            ],
        }
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return len(cases)

    def loadCases(self, path: str) -> int:
        """按 (口径, query, tenant, agent) 幂等导入——已有即跳过，不重复堆案例。

        兼容 v1 快照：缺的新字段按 entry/default/空 agent 补，不把旧快照判成非法。
        """
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        schema = payload.get("schema")
        if schema not in (
            "neurova.knowledge.evaluation.cases/v1",
            "neurova.knowledge.evaluation.cases/v2",
        ):
            raise ValueError("评测案例快照版本不符: %r" % schema)
        existing = {
            (c["labeling_method"], c["query"], c.get("tenant_id") or "default",
             c.get("agent_id") or "")
            for c in self.cases()
        }
        loaded = 0
        for case in payload["cases"]:
            tenant = case.get("tenant_id") or "default"
            agent = case.get("agent_id") or ""
            key = (case["labeling_method"], case["query"], tenant, agent)
            if key in existing:
                continue
            self.addCase(
                case["query"], case["expected_ids"], domain=case.get("domain", ""),
                createdBy=case.get("created_by", ""),
                labelingMethod=case["labeling_method"],
                caseKind=case.get("case_kind") or "entry",
                expectedFactIds=case.get("expected_fact_ids") or [],
                expectedSpans=case.get("expected_spans") or [],
                tenantId=tenant, agentId=agent,
                externalId=case.get("external_id") or "",
            )
            existing.add(key)
            loaded += 1
        return loaded

    def baselineSnapshot(
        self, tenantId: str = "default", agentId: str = "",
    ) -> Dict[str, Any]:
        """可入库的基线摘要，供复查与 011 前后对比引用。"""
        baseline = self.baseline(tenantId=tenantId, agentId=agentId)
        if baseline is None:
            return {"measure_state": "unevidenced",
                    "missing_reason": "尚未冻结基线",
                    "case_count": self.caseCount(tenantId, agentId)}
        return {
            "measure_state": baseline.get("measure_state"),
            "run_id": baseline.get("run_id"),
            "frozen_at": baseline.get("frozen_at"),
            "case_count": baseline.get("case_count"),
            "top_k": baseline.get("top_k"),
            "context": json.loads(baseline.get("context_json") or "{}"),
            "readings": {
                "recall_at_k": baseline.get("recall_at_k"),
                "mrr": baseline.get("mrr"),
                "unhit_rate": baseline.get("unhit_rate"),
                "entry_recall_at_k": baseline.get("entry_recall_at_k"),
                "fact_recall_at_k": baseline.get("fact_recall_at_k"),
                "all_evidence_at_k": baseline.get("all_evidence_at_k"),
                "span_recall_at_k": baseline.get("span_recall_at_k"),
            },
            "labeling_breakdown": self.labelingBreakdown(),
            "unhit_queries": [
                f["query"] for f in self.findings(baseline["run_id"]) if f["unhit"]
            ],
        }

    def seedFromRepository(self, repo: Any, minCases: int = 30) -> int:
        """从真实条目自动标注：口径混合，不靠标题直取充数。

        自动标注衡量的是检索管路是否通，不等于语义质量——所以 labeling_method
        逐案留痕，人工标注（manual）随时可叠加进来。
        """
        items: List[Dict[str, Any]] = []
        for entries in getattr(repo, "_items", {}).values():
            items.extend(entries)
        produced = 0
        seen: set = set()
        # tag/category 口径的正确答案天然是"该类的全部条目"，只标一条会把
        # 检索判成漏报。故先建全量映射，expected 用整个集合，不按单条 id 苛求。
        expectedByQuery: Dict[tuple, List[str]] = {}
        for item in items:
            for method in _LABEL_METHODS:
                query = self._queryFor(method, item)
                kid = str(item.get("knowledge_id", ""))
                if query and kid:
                    expectedByQuery.setdefault((method, query), []).append(kid)
        if len(expectedByQuery) < minCases:
            raise ValueError(
                "条目不足：现有 %d 条、去重后仅 %d 种可标注 query，凑不满 %d 例"
                % (len(items), len(expectedByQuery), minCases)
            )

        # 三种口径逐条轮转产例：整批压在标题直取上会让"管路通"被当成"检索准"。
        # 同一 (口径, query) 只产一例——重复例会把同一个 query 计多次，把读数带偏。
        for item in items:
            for method in _LABEL_METHODS:
                if produced >= minCases:
                    break
                query = self._queryFor(method, item)
                if not query or (method, query) in seen:
                    continue
                seen.add((method, query))
                self.addCase(
                    query, expectedByQuery[(method, query)],
                    domain=str(item.get("category", "") or ""),
                    createdBy="seedFromRepository", labelingMethod=method,
                )
                produced += 1
            if produced >= minCases:
                break
        return produced

    @staticmethod
    def _queryFor(method: str, item: Dict[str, Any]) -> str:
        if method == "title_literal":
            return str(item.get("title", "")).strip()
        if method == "tag":
            return " ".join(str(t) for t in (item.get("tags") or []) if t).strip()
        return str(item.get("category", "")).strip()

    # ── 跑测 ──────────────────────────────────────────────────

    def run(
        self,
        repo: Any,
        user: Optional[Dict[str, Any]] = None,
        agentId: Optional[str] = None,
        topK: int = 5,
        note: str = "",
        searchFn: Optional[Any] = None,
        domain: str = "",
        rerank: Optional[Any] = None,
        variant: str = "",
    ) -> Dict[str, Any]:
        started = _now()
        run_id = "evr_%s" % uuid.uuid4().hex[:12]
        tenantId = str((user or {}).get("tenant_id") or "default")
        cases = [
            case for case in self.cases(tenantId=tenantId)
            if not domain or str(case.get("domain") or "") == str(domain)
        ]
        # 身份必须随读数落库：生产条目多为 private 且各有 owner，
        # 换一个 user 就是在测另一份语料，不记下来读数不可复现。
        context = {
            "user": user or {},
            "agent_id": agentId,
            "scope": "all",
            "domain": domain,
            "variant": variant,
            "rerank": bool(rerank),
            "tenant_id": tenantId,
        }

        if not cases:
            reason = (
                "该域没有任何评测案例，读数无依据（不是检索差，是没测）" if domain
                else "没有任何评测案例，读数无依据（不是检索差，是没测）"
            )
            report = self._writeRun(
                run_id, started, _now(), 0, topK, "unevidenced",
                reason, None, note, context,
            )
            report["variant"] = variant
            return report

        recalls: List[float] = []
        rrs: List[float] = []
        unhits: List[float] = []
        ndcgs: List[float] = []
        rerankNdcgs: List[float] = []
        with self._lock, self._conn:
            for case in cases:
                expected = set(json.loads(case["expected_ids"] or "[]"))
                hits = (searchFn or self._defaultSearch(repo, user, agentId, topK))(case["query"])
                hitIds = [str(h.get("knowledge_id", "")) for h in hits][:topK]
                rr = 0.0
                for rank, hid in enumerate(hitIds, start=1):
                    if hid in expected:
                        rr = 1.0 / rank
                        break
                recall = (len(expected & set(hitIds)) / len(expected)) if expected else 0.0
                unhit = 0.0 if rr > 0 else 1.0
                ndcg = self._ndcg(hitIds, expected, topK)
                rerankNdcg = None
                if rerank is not None:
                    reranked = rerank(case["query"], hits) or []
                    rerankIds = [str(h.get("knowledge_id", "")) for h in reranked][:topK]
                    rerankNdcg = self._ndcg(rerankIds, expected, topK)
                    rerankNdcgs.append(rerankNdcg)
                recalls.append(recall)
                rrs.append(rr)
                unhits.append(unhit)
                ndcgs.append(ndcg)
                self._conn.execute(
                    "INSERT INTO evaluation_findings (run_id, case_id, query, hit_ids,"
                    " reciprocal_rank, recall_at_k, unhit, ndcg_at_k, rerank_ndcg_at_k,"
                    " hit_fact_ids, fact_recall, all_evidence, span_recall,"
                    " tenant_id, agent_id)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (run_id, case["case_id"], case["query"],
                     json.dumps(hitIds, ensure_ascii=False), rr, recall, int(unhit),
                     ndcg, rerankNdcg, "[]", None, None, None,
                     tenantId, str(agentId or "")),
                )

        metrics = {
            "recall_at_k": round(sum(recalls) / len(recalls), 6),
            "entry_recall_at_k": round(sum(recalls) / len(recalls), 6),
            "mrr": round(sum(rrs) / len(rrs), 6),
            "unhit_rate": round(sum(unhits) / len(unhits), 6),
            "ndcg_at_k": round(sum(ndcgs) / len(ndcgs), 6),
        }
        if rerankNdcgs:
            metrics["rerank_ndcg_at_k"] = round(sum(rerankNdcgs) / len(rerankNdcgs), 6)
            metrics["rerank_gain"] = round(
                metrics["rerank_ndcg_at_k"] - metrics["ndcg_at_k"], 6
            )
        report = self._writeRun(
            run_id, started, _now(), len(cases), topK, "measured", "",
            metrics, note, context,
        )
        report["variant"] = variant
        return report

    def runOntology(
        self,
        cases: List[Dict[str, Any]],
        searchFn: Any,
        *,
        tenantId: str = "default",
        agentId: str = "",
        topK: int = 5,
        note: str = "",
        variant: str = "",
        baselineSearchFn: Optional[Any] = None,
        searchMeta: Optional[Dict[str, Any]] = None,
        excludedCases: Optional[List[Dict[str, Any]]] = None,
        resumeDir: Optional[str] = None,
    ) -> Dict[str, Any]:
        """本体证据层评测：条目召回 + 事实召回 + AE@k + 证据区间覆盖。

        `resumeDir` 给定已有 run 工件目录时续跑：先校验 config（租户/agent/
        top_k/variant/case_digest）与 identity，再只跑 details 里缺席的 case，
        指标按全部已完成为分母重算。配置或身份不一致直接 ValueError。

        `searchFn(query) -> {"entry_ids": [...], "fact_ids": [...], "spans": [...]}`。
        只统计本 `(tenant, agent)` 的 case；跨租户 case 不进分母。
        AE@k = 该 case 的期望 entry 与 fact 全部出现在各自 top-k；span 单列。
        没有期望维度的 case 不参与该维度均值（None，不写 0）。
        """
        tenant = str(tenantId or "default")
        agent = str(agentId or "")
        scoped = [
            case for case in cases
            if str(case.get("tenant_id") or "default") == tenant
            and str(case.get("agent_id") or "") == agent
        ]
        resumeState = None
        if resumeDir:
            resumeState = self._loadResumeState(
                resumeDir, scoped, topK, variant, tenant, agent)
            run_id = resumeState["run_id"]
            started = resumeState["started_at"]
        else:
            run_id = "evr_%s" % uuid.uuid4().hex[:12]
            started = _now()
        context = {
            "tenant_id": tenant,
            "agent_id": agent,
            "scope": "ontology",
            "variant": variant,
            "top_k": topK,
        }
        if not scoped:
            if resumeState is not None:
                raise ValueError("resume 的 case 集为空：config 与当前库的 case 集不一致")
            report = self._writeRun(
                run_id, started, _now(), 0, topK, "unevidenced",
                "该 (tenant, agent) 下没有任何评测案例，读数无依据（不是检索差，是没测）",
                None, note, context,
            )
            report["variant"] = variant
            return report

        caseDigest = _sha256Text(json.dumps([
            {
                "case_id": c["case_id"], "query": c["query"],
                "expected_ids": c.get("expected_ids"),
                "expected_fact_ids": c.get("expected_fact_ids"),
                "expected_spans": c.get("expected_spans"),
            }
            for c in sorted(scoped, key=lambda row: row["case_id"])
        ], ensure_ascii=False, sort_keys=True))
        if resumeState is not None:
            artifact_dir = resumeState["artifact_dir"]
            config = resumeState["config"]
            config_digest = resumeState["config_digest"]
            excluded = resumeState["excluded"]
        else:
            artifact_dir = self._artifactDir(tenant, agent, run_id)
            config = {
                "schema": "neurova.knowledge.evaluation.run/v1",
                "run_id": run_id,
                "tenant_id": tenant,
                "agent_id": agent,
                "scope": "ontology",
                "case_kind": "ontology",
                "case_count": len(scoped),
                "case_digest": caseDigest,
                "top_k": topK,
                "variant": variant,
                "search": dict(searchMeta or {}),
                "created_at": started,
            }
            config_digest = _sha256Text(json.dumps(config, ensure_ascii=False, sort_keys=True))
            excluded = list(excludedCases or [])
            if artifact_dir:
                self._writeJson(Path(artifact_dir) / "config.json", config)
                self._writeJson(Path(artifact_dir) / "cases.json", {
                    "schema": "neurova.knowledge.evaluation.cases/v2",
                    "cases": scoped,
                })
                if excluded:
                    self._writeJsonl(Path(artifact_dir) / "excluded.jsonl", excluded)

        rows: List[Dict[str, Any]] = list(resumeState["rows"]) if resumeState else []
        details: List[Dict[str, Any]] = list(resumeState["details"]) if resumeState else []
        completed = set(resumeState["completed"]) if resumeState else set()
        pending = [case for case in scoped if case["case_id"] not in completed]
        with self._lock, self._conn:
            for case in pending:
                import time as _time

                case_started = _time.perf_counter()
                errorClass = ""
                try:
                    result = searchFn(case["query"]) or {}
                except Exception as exc:  # noqa: BLE001 - 单题故障进 details，不炸整批
                    result = {}
                    errorClass = type(exc).__name__
                elapsedMs = round((_time.perf_counter() - case_started) * 1000.0, 3)
                computed = computeCaseMetrics(case, result, topK)
                rows.append(computed)
                usage = result.get("usage") if isinstance(result, dict) else None
                detail = {
                    "case_id": case["case_id"],
                    "external_id": case.get("external_id") or "",
                    "query": case["query"],
                    "status": "error" if errorClass else "completed",
                    "error_class": errorClass,
                    "expected_entry_ids": json.loads(case.get("expected_ids") or "[]"),
                    "expected_fact_ids": json.loads(case.get("expected_fact_ids") or "[]"),
                    "expected_spans": json.loads(case.get("expected_spans") or "[]"),
                    "retrieved_entry_ids": computed["entry_ids"],
                    "retrieved_fact_ids": computed["fact_ids"],
                    "retrieved_spans": computed["spans"],
                    "entry_recall": computed["entry_recall"],
                    "fact_recall": computed["fact_recall"],
                    "all_evidence": computed["all_evidence"],
                    "span_recall": computed["span_recall"],
                    "reciprocal_rank": computed["rr"],
                    "unhit": computed["unhit"],
                    "elapsed_ms": elapsedMs,
                    "usage": usage,
                }
                details.append(detail)
                self._conn.execute(
                    "INSERT INTO evaluation_findings (run_id, case_id, query, hit_ids,"
                    " reciprocal_rank, recall_at_k, unhit, ndcg_at_k, rerank_ndcg_at_k,"
                    " hit_fact_ids, fact_recall, all_evidence, span_recall,"
                    " tenant_id, agent_id)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (run_id, case["case_id"], case["query"],
                     json.dumps(computed["entry_ids"], ensure_ascii=False),
                     computed["rr"],
                     computed["entry_recall"] if computed["entry_recall"] is not None else 0.0,
                     int(computed["unhit"]), 0.0, None,
                     json.dumps(computed["fact_ids"], ensure_ascii=False),
                     computed["fact_recall"],
                     None if computed["all_evidence"] is None else int(computed["all_evidence"]),
                     computed["span_recall"], tenant, agent),
                )
                if artifact_dir:
                    self._writeJsonl(Path(artifact_dir) / "details.jsonl", [detail])

        metrics = {k: v for k, v in aggregateCaseMetrics(rows).items() if v is not None}
        baselineMetrics: Dict[str, Any] = {}
        baselineErrorCount = 0
        if baselineSearchFn is not None:
            baselineRows: List[Dict[str, Any]] = []
            baselineDetails: List[Dict[str, Any]] = []
            reused = self._loadBaselineDetails(resumeState, artifact_dir)
            for case in scoped:
                priorEntry = reused.get(case["case_id"])
                if case["case_id"] in completed and priorEntry is not None:
                    # N-08：resume 时已完成的 case 复用既有基线读数，只补缺席 case
                    baselineRows.append(self._baselineRowFromDetail(priorEntry, case))
                    baselineDetails.append(priorEntry)
                    if priorEntry.get("status") == "error":
                        baselineErrorCount += 1
                    continue
                errorClass = ""
                try:
                    result = baselineSearchFn(case["query"]) or {}
                except Exception as exc:  # noqa: BLE001 - 基线故障如实记，不炸主批
                    result = {}
                    errorClass = type(exc).__name__
                    logger.warning("基线检索失败 case_id=%s error_class=%s: %s",
                                   case["case_id"], errorClass, exc)
                computed = computeCaseMetrics(case, result, topK)
                baselineRows.append(computed)
                baselineDetails.append({
                    "case_id": case["case_id"],
                    "status": "error" if errorClass else "completed",
                    "error_class": errorClass,
                    "entry_ids": computed["entry_ids"],
                    "fact_ids": computed["fact_ids"],
                    "entry_recall": computed["entry_recall"],
                    "fact_recall": computed["fact_recall"],
                    "all_evidence": computed["all_evidence"],
                    "span_recall": computed["span_recall"],
                    "reciprocal_rank": computed["rr"],
                    "unhit": computed["unhit"],
                })
                if errorClass:
                    baselineErrorCount += 1
                    # N-09：故障不是零命中——该 case 不进基线均值（主臂已按 error_class
                    # 诚实标注，基线臂同姿态），读数在 baseline_results.json 里点名异常
                    computed.update({
                        "entry_recall": None, "fact_recall": None,
                        "all_evidence": None, "span_recall": None,
                        "rr": None, "unhit": None, "has_entry": False,
                    })
            baselineMetrics = {
                k: v for k, v in aggregateCaseMetrics(baselineRows).items() if v is not None
            }
            if artifact_dir:
                self._writeJson(Path(artifact_dir) / "baseline_results.json", {
                    "metrics": baselineMetrics,
                    "baseline_error_count": baselineErrorCount,
                    "cases": baselineDetails,
                })

        context["artifact_dir"] = artifact_dir
        context["config_digest"] = config_digest
        excluded_count = (resumeState["excluded_count"] if resumeState
                          else len(excluded))
        context["excluded_count"] = excluded_count
        context["error_count"] = sum(1 for row in details if row["status"] == "error")
        if baselineSearchFn is not None:
            context["baseline_error_count"] = baselineErrorCount
        if baselineMetrics:
            context["baseline_metrics"] = baselineMetrics
        if resumeState is not None:
            report = self._updateRun(
                run_id, started, _now(), len(scoped), topK, metrics,
                note, context, artifact_dir, config_digest, excluded_count,
            )
        else:
            report = self._writeRun(
                run_id, started, _now(), len(scoped), topK, "measured", "",
                metrics, note, context,
            )
        if artifact_dir:
            self._writeJson(Path(artifact_dir) / "metrics.json", {
                "run_id": run_id,
                "config_digest": config_digest,
                "metrics": metrics,
                "baseline_metrics": baselineMetrics or None,
                "case_count": len(scoped),
                "excluded_count": excluded_count,
                "error_count": context["error_count"],
                "baseline_error_count": baselineErrorCount,
            })
            provenance = {
                "schema": "neurova.knowledge.evaluation.provenance/v1",
                "run_id": run_id,
                "config_digest": config_digest,
                "files": {},
            }
            for name in ("config.json", "cases.json", "details.jsonl",
                         "metrics.json", "baseline_results.json", "excluded.jsonl"):
                path = Path(artifact_dir) / name
                if path.is_file():
                    provenance["files"][name] = _sha256Text(path.read_text(encoding="utf-8"))
            self._writeJson(Path(artifact_dir) / "provenance.json", provenance)
        report["variant"] = variant
        report["artifact_dir"] = artifact_dir
        report["config_digest"] = config_digest
        return report

    @staticmethod
    def _detailMetricsRow(detail: Dict[str, Any]) -> Dict[str, Any]:
        """details 行 → 聚合函数所需的 metrics 行（离线数据与现跑同形）。"""
        return {
            "entry_recall": detail.get("entry_recall"),
            "fact_recall": detail.get("fact_recall"),
            "all_evidence": detail.get("all_evidence"),
            "span_recall": detail.get("span_recall"),
            "rr": float(detail.get("reciprocal_rank") or 0.0),
            "unhit": int(detail.get("unhit") or 0),
            "has_entry": bool(detail.get("expected_entry_ids")),
        }

    @staticmethod
    def _loadBaselineDetails(resumeState: Optional[Dict[str, Any]],
                             artifactDir: str) -> Dict[str, Dict[str, Any]]:
        """resume 时读既有 baseline_results.json；坏工件按缺口补齐，不静默混跑。"""
        if not resumeState or not artifactDir:
            return {}
        path = Path(artifactDir) / "baseline_results.json"
        if not path.is_file():
            return {}
        try:
            prior = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001 - 坏工件按缺口补齐
            logger.warning("resume baseline 工件不可解析，按缺口补齐: %s", exc)
            return {}
        cases = prior.get("cases") if isinstance(prior, dict) else None
        return {
            str(entry["case_id"]): entry
            for entry in (cases or [])
            if isinstance(entry, dict) and entry.get("case_id")
        }

    @staticmethod
    def _baselineRowFromDetail(detail: Dict[str, Any],
                               case: Dict[str, Any]) -> Dict[str, Any]:
        """复用行：error 状态的旧读数不参与均值（与现跑同口径）。"""
        if detail.get("status") == "error":
            return {"entry_recall": None, "fact_recall": None,
                    "all_evidence": None, "span_recall": None,
                    "rr": None, "unhit": None, "has_entry": False}
        return {
            "entry_recall": detail.get("entry_recall"),
            "fact_recall": detail.get("fact_recall"),
            "all_evidence": detail.get("all_evidence"),
            "span_recall": detail.get("span_recall"),
            "rr": detail.get("reciprocal_rank"),
            "unhit": detail.get("unhit"),
            "has_entry": bool(json.loads(case.get("expected_ids") or "[]")),
        }

    def _loadResumeState(
        self, runDir: str, scoped: List[Dict[str, Any]], topK: int,
        variant: str, tenant: str, agent: str,
    ) -> Dict[str, Any]:
        """读并校验 resume 工件；任一配置/身份不符直接 ValueError，不静默续跑。"""
        root = Path(runDir)
        configPath = root / "config.json"
        if not configPath.is_file():
            raise ValueError("resume 需要已有 run 工件的 config.json: %s" % configPath)
        try:
            config = json.loads(configPath.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001 - 坏工件按配置不符拒绝
            raise ValueError("resume config.json 不可解析: %s" % exc) from exc
        if not isinstance(config, dict):
            raise ValueError("resume config.json 不是对象")
        expected = {
            "schema": "neurova.knowledge.evaluation.run/v1",
            "tenant_id": tenant,
            "agent_id": agent,
            "top_k": int(topK),
            "variant": str(variant),
            "case_count": len(scoped),
        }
        for key, want in expected.items():
            got = config.get(key)
            if isinstance(want, int):
                try:
                    got = int(got)
                except (TypeError, ValueError):
                    got = None
            if str(got) != str(want):
                raise ValueError(
                    "resume 配置不一致: %s 期望 %r，工件为 %r" % (key, want, config.get(key)))
        caseDigest = _sha256Text(json.dumps([
            {
                "case_id": c["case_id"], "query": c["query"],
                "expected_ids": c.get("expected_ids"),
                "expected_fact_ids": c.get("expected_fact_ids"),
                "expected_spans": c.get("expected_spans"),
            }
            for c in sorted(scoped, key=lambda row: row["case_id"])
        ], ensure_ascii=False, sort_keys=True))
        if str(config.get("case_digest") or "") != caseDigest:
            raise ValueError(
                "resume 的 case 集与当前库不一致（case_digest 漂移）；拒绝混跑")
        runId = str(config.get("run_id") or "")
        with self._lock:
            runRow = self._conn.execute(
                "SELECT run_id, started_at FROM evaluation_runs"
                " WHERE run_id = ? AND tenant_id = ? AND agent_id = ?",
                (runId, tenant, agent)).fetchone()
        if runRow is None:
            raise ValueError("resume 的 run 行不存在: %s" % runId)
        caseMap = {str(c["case_id"]): c for c in scoped}
        details: List[Dict[str, Any]] = []
        seen: set = set()
        detailsPath = root / "details.jsonl"
        if detailsPath.is_file():
            for line in detailsPath.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    detail = json.loads(line)
                except Exception as exc:  # noqa: BLE001 - 坏 detail 按身份不符拒绝
                    raise ValueError("resume details.jsonl 不可解析: %s" % exc) from exc
                caseId = str(detail.get("case_id") or "")
                case = caseMap.get(caseId)
                if case is None:
                    raise ValueError("resume details 含当前 case 集之外的 case: %s" % caseId)
                if caseId in seen:
                    raise ValueError("resume details case 重复: %s" % caseId)
                if str(detail.get("query") or "") != str(case.get("query") or ""):
                    raise ValueError("resume 身份不一致（query）: %s" % caseId)
                if str(detail.get("external_id") or "") != str(case.get("external_id") or ""):
                    raise ValueError("resume 身份不一致（external_id）: %s" % caseId)
                seen.add(caseId)
                details.append(detail)
        return {
            "run_id": runId,
            "started_at": str(runRow["started_at"] or config.get("created_at") or _now()),
            "config": config,
            "config_digest": _sha256Text(
                json.dumps(config, ensure_ascii=False, sort_keys=True)),
            "artifact_dir": str(root),
            "details": details,
            "rows": [self._detailMetricsRow(d) for d in details],
            "completed": seen,
            "excluded": [],
            "excluded_count": int(config.get("excluded_count") or 0),
        }

    def _updateRun(
        self, runId: str, started: str, finished: str, caseCount: int,
        topK: int, metrics: Dict[str, float], note: str,
        context: Dict[str, Any], artifact_dir: str, config_digest: str,
        excluded_count: int,
    ) -> Dict[str, Any]:
        """resume 收尾：原地更新既有 run 行，不新开 run；返回与 _writeRun 同形。"""
        contextJson = json.dumps(context, ensure_ascii=False, sort_keys=True)
        with self._lock, self._conn:
            cursor = self._conn.execute(
                "UPDATE evaluation_runs SET finished_at = ?, case_count = ?,"
                " measure_state = 'measured', missing_reason = '', context_json = ?,"
                " recall_at_k = ?, mrr = ?, unhit_rate = ?, ndcg_at_k = ?,"
                " rerank_ndcg_at_k = ?, rerank_gain = ?, entry_recall_at_k = ?,"
                " fact_recall_at_k = ?, all_evidence_at_k = ?, span_recall_at_k = ?,"
                " artifact_dir = ?, config_digest = ?, excluded_count = ?, note = ?"
                " WHERE run_id = ?",
                (finished, caseCount, contextJson,
                 metrics.get("recall_at_k"), metrics.get("mrr"),
                 metrics.get("unhit_rate"), metrics.get("ndcg_at_k"),
                 metrics.get("rerank_ndcg_at_k"), metrics.get("rerank_gain"),
                 metrics.get("entry_recall_at_k"), metrics.get("fact_recall_at_k"),
                 metrics.get("all_evidence_at_k"), metrics.get("span_recall_at_k"),
                 artifact_dir, config_digest, int(excluded_count), note, runId),
            )
            if cursor.rowcount != 1:
                raise ValueError("resume 的 run 行不存在: %s" % runId)
        return {
            "run_id": runId,
            "case_count": caseCount,
            "top_k": topK,
            "measure_state": "measured",
            "missing_reason": "",
            "context": context,
            "recall_at_k": metrics.get("recall_at_k"),
            "mrr": metrics.get("mrr"),
            "unhit_rate": metrics.get("unhit_rate"),
            "ndcg_at_k": metrics.get("ndcg_at_k"),
            "rerank_ndcg_at_k": metrics.get("rerank_ndcg_at_k"),
            "rerank_gain": metrics.get("rerank_gain"),
            "entry_recall_at_k": metrics.get("entry_recall_at_k"),
            "fact_recall_at_k": metrics.get("fact_recall_at_k"),
            "all_evidence_at_k": metrics.get("all_evidence_at_k"),
            "span_recall_at_k": metrics.get("span_recall_at_k"),
            "tenant_id": str(context.get("tenant_id") or "default"),
            "agent_id": str(context.get("agent_id") or ""),
            "artifact_dir": artifact_dir,
            "config_digest": config_digest,
            "excluded_count": int(excluded_count),
            "variant": str(context.get("variant") or ""),
            "started_at": started,
        }

    def _artifactDir(self, tenant: str, agent: str, runId: str) -> str:
        if self._db_path == ":memory:":
            return ""
        root = Path(self._db_path).parent / "runs" \
            / _safePathSegment(tenant) / _safePathSegment(agent) / runId
        return str(root)

    @staticmethod
    def _writeJson(path: Path, value: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(
            json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2),
            encoding="utf-8",
        )
        temporary.replace(path)

    @staticmethod
    def _writeJsonl(path: Path, rows: List[Dict[str, Any]]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as stream:
            for row in rows:
                stream.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")

    @staticmethod
    def _ndcg(hitIds: List[str], expected: set, k: int) -> float:
        """二值相关度 NDCG@k；没有期望集合时返回 0（无依据不猜）。"""
        if not expected:
            return 0.0
        gains = [1.0 if hid in expected else 0.0 for hid in hitIds[:k]]
        dcg = sum(gain / math.log2(index + 2) for index, gain in enumerate(gains))
        ideal = sum(1.0 / math.log2(index + 2) for index in range(min(len(expected), k)))
        return dcg / ideal if ideal else 0.0

    def _writeRun(
        self, runId: str, started: str, finished: str, caseCount: int, topK: int,
        measureState: str, missingReason: str, metrics: Optional[Dict[str, float]], note: str,
        context: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        metrics = metrics or {}
        ctx = context or {}
        tenantId = str(ctx.get("tenant_id") or "default")
        agentId = str(ctx.get("agent_id") or "")
        contextJson = json.dumps(ctx, ensure_ascii=False, sort_keys=True)
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO evaluation_runs (run_id, started_at, finished_at, case_count,"
                " top_k, measure_state, missing_reason, context_json, recall_at_k, mrr,"
                " unhit_rate, ndcg_at_k, rerank_ndcg_at_k, rerank_gain, variant, note,"
                " entry_recall_at_k, fact_recall_at_k, all_evidence_at_k, span_recall_at_k,"
                " tenant_id, agent_id, artifact_dir, config_digest, excluded_count)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (runId, started, finished, caseCount, topK, measureState, missingReason,
                 contextJson,
                 metrics.get("recall_at_k"), metrics.get("mrr"), metrics.get("unhit_rate"),
                 metrics.get("ndcg_at_k"), metrics.get("rerank_ndcg_at_k"),
                 metrics.get("rerank_gain"), str(ctx.get("variant") or ""),
                 note, metrics.get("entry_recall_at_k"), metrics.get("fact_recall_at_k"),
                 metrics.get("all_evidence_at_k"), metrics.get("span_recall_at_k"),
                 tenantId, agentId, str(ctx.get("artifact_dir") or ""),
                 str(ctx.get("config_digest") or ""), int(ctx.get("excluded_count") or 0)),
            )
        return {
            "run_id": runId,
            "case_count": caseCount,
            "top_k": topK,
            "measure_state": measureState,
            "missing_reason": missingReason,
            "context": ctx,
            "recall_at_k": metrics.get("recall_at_k"),
            "mrr": metrics.get("mrr"),
            "unhit_rate": metrics.get("unhit_rate"),
            "ndcg_at_k": metrics.get("ndcg_at_k"),
            "rerank_ndcg_at_k": metrics.get("rerank_ndcg_at_k"),
            "rerank_gain": metrics.get("rerank_gain"),
            "entry_recall_at_k": metrics.get("entry_recall_at_k"),
            "fact_recall_at_k": metrics.get("fact_recall_at_k"),
            "all_evidence_at_k": metrics.get("all_evidence_at_k"),
            "span_recall_at_k": metrics.get("span_recall_at_k"),
            "tenant_id": tenantId,
            "agent_id": agentId,
            "artifact_dir": str(ctx.get("artifact_dir") or ""),
            "config_digest": str(ctx.get("config_digest") or ""),
            "excluded_count": int(ctx.get("excluded_count") or 0),
            "variant": str(ctx.get("variant") or ""),
            "started_at": started,
        }

    def _defaultSearch(self, repo, user, agentId, topK):
        def _search(query: str) -> List[Dict[str, Any]]:
            return hybrid_search_knowledge(repo, user or {}, query, limit=topK, agent_id=agentId)
        return _search

    # ── 基线 ──────────────────────────────────────────────────

    def freezeBaseline(
        self, report: Dict[str, Any], note: str = "",
        tenantId: Optional[str] = None, agentId: Optional[str] = None,
    ) -> None:
        tenant = str(tenantId or report.get("tenant_id") or "default")
        agent = str(agentId if agentId is not None else report.get("agent_id") or "")
        existing = self.baseline(tenantId=tenant, agentId=agent)
        if existing and existing["run_id"] != report["run_id"]:
            raise ValueError(
                "基线已冻结在 run %s（%s），不得被新 run 覆盖；要换尺子请先建新评测集版本"
                % (existing["run_id"], existing["frozen_at"])
            )
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE evaluation_runs SET is_baseline = 1, frozen_at = ?, note = ?"
                " WHERE run_id = ? AND tenant_id = ? AND agent_id = ?",
                (_now(), note, report["run_id"], tenant, agent),
            )

    def baseline(
        self, tenantId: str = "default", agentId: str = "",
    ) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM evaluation_runs WHERE is_baseline = 1"
                " AND tenant_id = ? AND agent_id = ?"
                " ORDER BY frozen_at LIMIT 1",
                (str(tenantId or "default"), str(agentId or "")),
            ).fetchone()
        return dict(row) if row else None

    def runCount(self) -> int:
        with self._lock:
            return int(self._conn.execute("SELECT COUNT(*) FROM evaluation_runs").fetchone()[0])

    def runById(
        self, runId: str, tenantId: Optional[str] = None,
        agentId: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM evaluation_runs WHERE run_id = ?", (runId,)
            ).fetchone()
        if row is None:
            return None
        run = dict(row)
        if tenantId is not None and str(run.get("tenant_id") or "default") != str(tenantId or "default"):
            return None
        if agentId is not None and str(run.get("agent_id") or "") != str(agentId or ""):
            return None
        run["context"] = json.loads(run.get("context_json") or "{}")
        run["by_domain"] = self.byDomain(runId)
        return run

    def compareVariants(
        self, runA: Dict[str, Any], runB: Dict[str, Any], minCases: int = 30,
        tolerance: float = 0.01, metric: str = "recall_at_k",
    ) -> Dict[str, Any]:
        """两个变体 run 的离线 A/B 对照：样本不足先报不足，不按均值判胜负。

        runA=control、runB=treatment；`metric` 选判胜负的主指标（条目可用
        recall_at_k，本体可用 fact_recall_at_k/all_evidence_at_k）。
        跨租户/跨 agent 的 run 不许比较——那不是变体，是两份语料。
        """
        tenantA = str(runA.get("tenant_id") or "default")
        tenantB = str(runB.get("tenant_id") or "default")
        agentA = str(runA.get("agent_id") or "")
        agentB = str(runB.get("agent_id") or "")
        if tenantA != tenantB or agentA != agentB:
            raise ValueError(
                "评测 run 跨租户/跨 agent：(%s,%s) vs (%s,%s)，拒绝比较"
                % (tenantA, agentA, tenantB, agentB)
            )
        countA = int(runA.get("case_count") or 0)
        countB = int(runB.get("case_count") or 0)
        if min(countA, countB) < max(1, int(minCases)):
            return {
                "verdict": "insufficient_sample",
                "min_cases": int(minCases),
                "case_count_a": countA,
                "case_count_b": countB,
                "metric": metric,
            }
        deltas: Dict[str, float] = {}
        for key in (
            "recall_at_k", "mrr", "ndcg_at_k", "unhit_rate",
            "entry_recall_at_k", "fact_recall_at_k", "all_evidence_at_k",
            "span_recall_at_k",
        ):
            if runA.get(key) is None or runB.get(key) is None:
                continue
            deltas[key] = round(float(runB[key]) - float(runA[key]), 6)
        if metric in deltas:
            improved = deltas[metric] > tolerance
            regressed = deltas[metric] < -tolerance
        else:
            improved = deltas.get("recall_at_k", 0.0) > tolerance or (
                deltas.get("ndcg_at_k", 0.0) > tolerance
                and deltas.get("unhit_rate", 0.0) <= 0.0
            )
            regressed = deltas.get("recall_at_k", 0.0) < -tolerance or (
                deltas.get("ndcg_at_k", 0.0) < -tolerance
            )
        verdict = "improved" if improved else ("regressed" if regressed else "inconclusive")
        return {
            "verdict": verdict,
            "metric": metric,
            "min_cases": int(minCases),
            "tolerance": float(tolerance),
            "case_count_a": countA,
            "case_count_b": countB,
            "variant_a": runA.get("variant", ""),
            "variant_b": runB.get("variant", ""),
            "deltas": deltas,
        }

    def gateNoRegression(
        self, runA: Dict[str, Any], runB: Dict[str, Any], minCases: int = 30,
        tolerance: float = 0.01, metric: str = "recall_at_k",
    ) -> Dict[str, Any]:
        """CI 回归门：样本不足或判定 regressed 直接失败，不放行。

        `inconclusive` 不算失败（没有证据变差），但会原样返回供人工看。
        """
        verdict = self.compareVariants(runA, runB, minCases=minCases,
                                       tolerance=tolerance, metric=metric)
        if verdict["verdict"] == "insufficient_sample":
            raise AssertionError(
                "评测样本不足（%d/%d < %d），不能放行"
                % (verdict["case_count_a"], verdict["case_count_b"], minCases)
            )
        if verdict["verdict"] == "regressed":
            raise AssertionError("检索变体回归: %s" % verdict.get("deltas", {}))
        return verdict

    def compareAgainstBaseline(self, report: Dict[str, Any]) -> Dict[str, Any]:
        """把这次 run 与已冻结基线逐案对账——台架此前只有"冻"与"看"，没有"退步了没有"。

        为什么硬判据落在**逐案**而不是平均值：`search.py` 在 jieba 不可用时会静默回退
        n-gram（中文 bm25/fts 精度降级，本机与 CI 可能不同），平均 recall 因此会随环境漂；
        而"某案例原本命中的条目现在一条都不剩"不是分词粒度问题，是管路断了。
        所以：`newlyUnhit`/`missingCases` 非空即回归；聚合读数一并回传，由调用方按
        容差自判，并且**只许往下比**——基线没冻时回 `unevidenced`，绝不回 `pass`
        （与 `run()` 里"没有任何评测案例"那一支同口径：没测过的事不能报成没退化）。
        """
        baseline = self.baseline(
            tenantId=str(report.get("tenant_id") or "default"),
            agentId=str(report.get("agent_id") or ""),
        )
        if baseline is None:
            return {"verdict": "unevidenced", "missing_reason": "尚未冻结基线",
                    "case_count": self.caseCount(
                        str(report.get("tenant_id") or "default"),
                        str(report.get("agent_id") or ""),
                    )}
        if baseline.get("run_id") == report.get("run_id"):
            return {"verdict": "self_reference",
                    "missing_reason": "本次 run 就是基线本身，无从对账",
                    "baseline_run_id": baseline.get("run_id")}

        before = {f["case_id"]: f for f in self.findings(baseline["run_id"])}
        after = {f["case_id"]: f for f in self.findings(report["run_id"])}
        newlyUnhit = sorted(cid for cid, f in after.items()
                            if cid in before and not before[cid]["unhit"] and f["unhit"])
        missingCases = sorted(set(before) - set(after))
        recovered = sorted(cid for cid, f in after.items()
                           if cid in before and before[cid]["unhit"] and not f["unhit"])
        deltas = {
            key: round(float(report.get(key) or 0.0) - float(baseline.get(key) or 0.0), 6)
            for key in ("recall_at_k", "mrr", "unhit_rate")
        }
        if report.get("ndcg_at_k") is not None and baseline.get("ndcg_at_k") is not None:
            deltas["ndcg_at_k"] = round(
                float(report["ndcg_at_k"]) - float(baseline["ndcg_at_k"]), 6
            )
        verdict = "regress" if (newlyUnhit or missingCases) else "pass"
        return {
            "verdict": verdict,
            "baseline_run_id": baseline["run_id"],
            "run_id": report.get("run_id"),
            "deltas": deltas,
            "baseline_readings": {k: baseline.get(k)
                                  for k in ("recall_at_k", "mrr", "unhit_rate")},
            "newly_unhit_cases": newlyUnhit,
            "recovered_cases": recovered,
            "missing_cases": missingCases,
        }

    def byDomain(self, runId: str) -> List[Dict[str, Any]]:
        """按案例 domain 切片读数；没有 domain 的案例单独归到空串组。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT c.domain AS domain, COUNT(*) AS case_count,"
                " AVG(f.recall_at_k) AS recall_at_k, AVG(f.reciprocal_rank) AS mrr,"
                " AVG(f.unhit) AS unhit_rate, AVG(f.ndcg_at_k) AS ndcg_at_k,"
                " AVG(f.rerank_ndcg_at_k) AS rerank_ndcg_at_k,"
                " AVG(f.fact_recall) AS fact_recall_at_k,"
                " AVG(f.all_evidence) AS all_evidence_at_k,"
                " AVG(f.span_recall) AS span_recall_at_k"
                " FROM evaluation_findings f JOIN evaluation_cases c ON c.case_id = f.case_id"
                " WHERE f.run_id = ? GROUP BY c.domain ORDER BY c.domain",
                (runId,),
            ).fetchall()
        return [
            {
                "domain": row["domain"],
                "case_count": int(row["case_count"]),
                "recall_at_k": round(float(row["recall_at_k"] or 0.0), 6),
                "mrr": round(float(row["mrr"] or 0.0), 6),
                "unhit_rate": round(float(row["unhit_rate"] or 0.0), 6),
                "ndcg_at_k": round(float(row["ndcg_at_k"] or 0.0), 6),
                "rerank_ndcg_at_k": (
                    round(float(row["rerank_ndcg_at_k"]), 6)
                    if row["rerank_ndcg_at_k"] is not None else None
                ),
                "fact_recall_at_k": (
                    round(float(row["fact_recall_at_k"]), 6)
                    if row["fact_recall_at_k"] is not None else None
                ),
                "all_evidence_at_k": (
                    round(float(row["all_evidence_at_k"]), 6)
                    if row["all_evidence_at_k"] is not None else None
                ),
                "span_recall_at_k": (
                    round(float(row["span_recall_at_k"]), 6)
                    if row["span_recall_at_k"] is not None else None
                ),
            }
            for row in rows
        ]

    def findings(self, runId: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT f.*, r.is_baseline FROM evaluation_findings f"
                " JOIN evaluation_runs r ON r.run_id = f.run_id WHERE f.run_id = ?"
                " ORDER BY f.rowid",
                (runId,),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["hit_ids"] = json.loads(d.get("hit_ids") or "[]")
            d["hit_fact_ids"] = json.loads(d.get("hit_fact_ids") or "[]")
            d["is_baseline"] = bool(d.get("is_baseline"))
            out.append(d)
        return out


_benchmark_singleton: Optional[RetrievalBenchmark] = None
_benchmark_lock = threading.Lock()


def get_retrieval_benchmark() -> RetrievalBenchmark:
    global _benchmark_singleton
    with _benchmark_lock:
        if _benchmark_singleton is None:
            _benchmark_singleton = RetrievalBenchmark(DEFAULT_EVAL_DB)
        return _benchmark_singleton


def reset_retrieval_benchmark() -> None:
    global _benchmark_singleton
    with _benchmark_lock:
        if _benchmark_singleton is not None:
            _benchmark_singleton.close()
        _benchmark_singleton = None
