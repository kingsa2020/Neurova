#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本体检索评测手动 runner（AH-1）。

只读事实库 + 评测库；不调模型、不写生产 data/（显式传两个库路径）。
searchFn 走真实检索链：TemporalFactReader（1 跳）∪ GraphFactWalker（≥2 跳），
事实经 assertion 的 medium_ref 映射回 entry，source_span 原样带回。

示例：
  .venv/Scripts/python.exe scripts/knowledge_ontology_benchmark.py \
    --fact-db <data>/knowledge/knowledge_facts.db \
    --eval-db <data>/knowledge/knowledge_evaluation.db \
    --tenant default --agent default --smoke --freeze
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _entryIdFromAssertions(assertions: List[Dict[str, Any]]) -> str:
    for assertion in reversed(assertions or []):
        medium = str(assertion.get("medium_ref") or "")
        if "entry:" in medium:
            return medium.partition("entry:")[2].split("#", 1)[0]
    return ""


def _spanFromAssertions(assertions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    for assertion in reversed(assertions or []):
        span = assertion.get("source_span") or {}
        if isinstance(span, dict) and span.get("start") is not None \
                and span.get("end") is not None:
            entryId = _entryIdFromAssertions([assertion])
            return [{
                "entry_id": entryId,
                "start": int(span["start"]),
                "end": int(span["end"]),
            }]
    return []


def _searchFactory(store: Any, tenantId: str, agentId: str, topK: int):
    from neurova.knowledge.foundation.graph_walk import GraphFactWalker
    from neurova.knowledge.foundation.temporal_facts import TemporalFactReader

    walker = GraphFactWalker(store, agentId=agentId or None)
    reader = TemporalFactReader(store, agentId=agentId or None)

    def _search(query: str) -> Dict[str, List[Any]]:
        rows: List[Dict[str, Any]] = []
        try:
            rows.extend(reader.forQuery(query, maxFacts=topK, tenantId=tenantId))
        except Exception:  # noqa: BLE001 - 1 跳面失败不挡多跳，按空处理并如实少证据
            pass
        try:
            rows.extend(walker.walkFromQuery(query, limit=topK, tenantId=tenantId))
        except Exception:  # noqa: BLE001 - 走查失败返回空，评测会显示为未命中
            pass
        entryIds: List[str] = []
        factIds: List[str] = []
        spans: List[Dict[str, Any]] = []
        for row in rows:
            factId = str(row.get("id") or row.get("fact_id") or "")
            if not factId:
                continue
            assertions = store.assertions(factId)
            entryId = str(row.get("entry_id") or "") or _entryIdFromAssertions(assertions)
            if factId not in factIds:
                factIds.append(factId)
            if entryId and entryId not in entryIds:
                entryIds.append(entryId)
            for span in row.get("source_span") and [row["source_span"]] \
                    or _spanFromAssertions(assertions):
                if isinstance(span, dict) and span.get("start") is not None:
                    spans.append({
                        "entry_id": entryId,
                        "start": int(span["start"]),
                        "end": int(span["end"]),
                    })
        return {"entry_ids": entryIds[:topK], "fact_ids": factIds[:topK], "spans": spans}

    return _search


def _seedSmoke(store: Any, tenantId: str, agentId: str) -> None:
    from neurova.knowledge.foundation.admission import (
        AdmissionRequest,
        productionAdmissionGate,
    )

    gate = productionAdmissionGate(store)
    facts = [
        ("甲公司", "located_in", "上海", "entry:e1", 0, 10),
        ("乙公司", "located_in", "上海", "entry:e2", 0, 10),
        ("甲公司", "has_capacity", "200MW", "entry:e3", 0, 12),
    ]
    for subject, predicate, obj, entryId, start, end in facts:
        statement = "%s %s %s" % (subject, predicate, obj)
        gate.admit(AdmissionRequest(
            agentId=agentId or "default",
            tenantId=tenantId,
            subjectLabel=subject,
            predicateTermId=predicate,
            objectTerm=obj,
            content=statement,
            assertions=[{
                "actorType": "pipeline",
                "actorId": "benchmark-smoke",
                "mediumRef": entryId,
                "statementText": statement,
                "sourceSpan": {"start": start, "end": end},
            }],
            sourceTurnId=entryId,
            evidenceText=statement,
            activityKind="extract",
            activityBasis="knowledge_ontology_benchmark smoke",
        ))


def _seedCases(bench: Any, tenantId: str, agentId: str) -> None:
    bench.addCase(
        "甲公司 上海",
        ["e1"],
        caseKind="multi_hop",
        expectedFactIds=[],
        expectedSpans=[{"entry_id": "e1", "start": 0, "end": 10}],
        tenantId=tenantId,
        agentId=agentId,
        labelingMethod="manual",
        createdBy="smoke",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fact-db", required=True, help="KnowledgeFactStore 的 sqlite 路径")
    parser.add_argument("--eval-db", required=True, help="评测库 sqlite 路径")
    parser.add_argument("--tenant", default="default")
    parser.add_argument("--agent", default="default")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--variant", default="ontology")
    parser.add_argument("--cases", help="cases v2 JSON 快照；不给则用 --smoke 种子")
    parser.add_argument("--smoke", action="store_true", help="建 3 条事实与 1 条 case")
    parser.add_argument("--resume", help="续跑已有 run 工件目录（config 不一致即拒绝）")
    parser.add_argument("--freeze", action="store_true", help="把本次 run 冻结为基线")
    args = parser.parse_args()

    from neurova.knowledge.evaluation.retrieval_benchmark import RetrievalBenchmark
    from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore

    store = KnowledgeFactStore(args.fact_db)
    bench = RetrievalBenchmark(args.eval_db)
    try:
        if args.cases:
            bench.loadCases(args.cases)
        elif args.smoke:
            _seedSmoke(store, args.tenant, args.agent)
            _seedCases(bench, args.tenant, args.agent)
        elif not args.resume:
            parser.error("需要 --cases 或 --smoke（--resume 从既有库/工件续跑）")

        cases = bench.cases(tenantId=args.tenant, agentId=args.agent)
        report = bench.runOntology(
            cases,
            _searchFactory(store, args.tenant, args.agent, args.top_k),
            tenantId=args.tenant,
            agentId=args.agent,
            topK=args.top_k,
            variant=args.variant,
            resumeDir=args.resume,
        )
        if args.freeze and report.get("measure_state") == "measured":
            bench.freezeBaseline(report)
        print(json.dumps({
            "run_id": report.get("run_id"),
            "measure_state": report.get("measure_state"),
            "case_count": report.get("case_count"),
            "entry_recall_at_k": report.get("entry_recall_at_k"),
            "fact_recall_at_k": report.get("fact_recall_at_k"),
            "all_evidence_at_k": report.get("all_evidence_at_k"),
            "span_recall_at_k": report.get("span_recall_at_k"),
            "unhit": [f["query"] for f in bench.findings(report["run_id"]) if f["unhit"]],
        }, ensure_ascii=False, indent=2))
        return 0
    finally:
        bench.close()
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
