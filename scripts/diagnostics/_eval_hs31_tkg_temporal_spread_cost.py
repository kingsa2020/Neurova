# -*- coding: utf-8 -*-
"""HS-31 TKG/链接时间扩散成本评估（评估优先；不通过不实施）。

评估目标（计划 §HS-31）：
1. 链接数据模型/索引是否就绪（DependencyGraph 持久化、memory↔实体/事实映射、事件时间）；
2. TKG 查询代价、temporal 通道现有 p95 与作用域过滤成本、假想扩散算法的算法成本；
3. 与 D7 temporal 基线的关系（当前是否已有质量缺口可证）。

只读评估，不修改生产数据、不接付费模型、不产生生产代码改动。
跑法：.venv/Scripts/python.exe scripts/diagnostics/_eval_hs31_tkg_temporal_spread_cost.py
"""
from __future__ import annotations

import sys
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


import json
import os
import re
import shutil
import sqlite3
import statistics
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

for _proxy in (
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy",
):
    os.environ.pop(_proxy, None)

REPORT: dict = {}


def _p95(samples_ms: list) -> float:
    ordered = sorted(samples_ms)
    if not ordered:
        return 0.0
    return round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))], 3)


def _p50(samples_ms: list) -> float:
    return round(statistics.median(samples_ms), 3) if samples_ms else 0.0


def _measure_temporalChannel():
    from neurova.cognitive_layers.memory_layer.manager import MemoryManager
    from neurova.cognitive_layers.memory_layer.models import LifecycleStage, Memory
    from neurova.cognitive_layers.memory_layer.neurova_recall import (
        NeurovaRecallEngine,
        RecallChannel,
    )

    root = tempfile.mkdtemp(prefix="hs31-temporal-")
    manager = MemoryManager(
        db_path=os.path.join(root, "mem.db"), agent_id="agent-eval", enable_buffer=False,
    )
    now = datetime(2026, 11, 30, tzinfo=timezone.utc)
    start = now - timedelta(days=30)
    engine = NeurovaRecallEngine(memory_manager=manager, use_plugins=False)
    rows = []
    with manager.request_scope(neuser_id="tenant-eval", user_id="user-a"):
        for total in (1000, 5000, 20000):
            manager._memories.clear()
            inScope = max(1, int(total * 0.1))
            for index in range(total):
                isScoped = index < inScope
                mem = Memory(
                    id=f"m{index}",
                    content=f"部署评审记录 {index} 蓝绿发布",
                    agent_id="agent-eval",
                    neuser_id="tenant-eval" if isScoped else "tenant-other",
                    user_id="user-a" if isScoped else f"user-{index % 50}",
                    metadata={"chat_scope": "direct"},
                    lifecycle_stage=LifecycleStage.ACTIVE,
                    occurred_at=start + timedelta(days=(index % 40)),
                    created_at=now,
                )
                manager._memories[mem.id] = mem
            channelTimes = []
            for _ in range(50):
                t0 = time.perf_counter()
                hits = engine._channel_temporal("部署评审", 5, (start, now))
                channelTimes.append((time.perf_counter() - t0) * 1000.0)
            t0 = time.perf_counter()
            scoped = manager.scopedMemoryObjects()
            scopeMs = (time.perf_counter() - t0) * 1000.0
            row = {
                "total": total,
                "scoped": len(scoped),
                "hits": len(hits),
                "scopeScanMs": round(scopeMs, 3),
                "temporalChannelP50Ms": _p50(channelTimes),
                "temporalChannelP95Ms": _p95(channelTimes),
            }
            if total == 5000:
                flatTimes = []
                for _ in range(30):
                    t0 = time.perf_counter()
                    engine.recall_flat(
                        "部署评审记录 3", limit=5,
                        channels=[RecallChannel.TEXT, RecallChannel.TEMPORAL],
                        time_window=(start, now),
                    )
                    flatTimes.append((time.perf_counter() - t0) * 1000.0)
                row["recallFlatTextTemporalP50Ms"] = _p50(flatTimes)
                row["recallFlatTextTemporalP95Ms"] = _p95(flatTimes)
            rows.append(row)
    return rows


def _measure_tkgFacts():
    from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
    from neurova.knowledge.foundation.temporal_facts import TemporalFactReader

    prodDb = ROOT / "data" / "knowledge" / "knowledge_facts.db"
    info: dict = {"productionDb": str(prodDb), "exists": prodDb.exists()}
    tmp = Path(tempfile.mkdtemp(prefix="hs31-facts-"))
    dbPath = tmp / "knowledge_facts.db"
    if prodDb.exists():
        shutil.copy2(prodDb, dbPath)
        ro = sqlite3.connect(f"file:{prodDb}?mode=ro", uri=True)
        ro.row_factory = sqlite3.Row
        try:
            info["sizeMb"] = round(prodDb.stat().st_size / (1024 * 1024), 2)
            info["facts"] = ro.execute("SELECT COUNT(*) FROM knowledge_facts").fetchone()[0]
            info["activeTriples"] = ro.execute(
                "SELECT COUNT(*) FROM knowledge_facts WHERE status='active' AND record_kind='triple'"
            ).fetchone()[0]
            info["subjectsActive"] = ro.execute(
                "SELECT COUNT(*) FROM knowledge_subjects WHERE status='active'"
            ).fetchone()[0]
            info["memoryLinkColumns"] = [
                row[1] for row in ro.execute("PRAGMA table_info(knowledge_facts)")
                if any(token in row[1].lower() for token in ("memory_id", "memory_ref"))
            ]
            info["indexes"] = [
                row[0] for row in ro.execute(
                    "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='knowledge_facts'"
                )
            ]
            planSql = (
                "SELECT * FROM knowledge_facts WHERE tenant_id=? AND agent_id=?"
                " AND status='active' AND subject_key IN (?,?) AND record_kind='triple'"
                " AND COALESCE(NULLIF(valid_from,''),recorded_at) <= ?"
                " AND (valid_until IS NULL OR valid_until='' OR valid_until > ?)"
                " AND COALESCE(NULLIF(valid_from,''),recorded_at) >= ?"
                " ORDER BY (confidence IS NULL), confidence DESC,"
                " COALESCE(NULLIF(valid_from,''),recorded_at) DESC, fact_id LIMIT 10"
            )
            info["queryPlan"] = [
                tuple(row) for row in ro.execute(
                    "EXPLAIN QUERY PLAN " + planSql,
                    ("default", "default", "subj_a", "subj_b",
                     "2026-12-20T00:00:00+00:00", "2026-12-20T00:00:00+00:00",
                     "2026-11-20T00:00:00+00:00"),
                ).fetchall()
            ]
        finally:
            ro.close()
    if not dbPath.exists():
        info["skipped"] = "production facts db missing"
        return info
    store = KnowledgeFactStore(db_path=str(dbPath))
    try:
        with store._lock:
            row = store._conn.execute(
                "SELECT subject_key, canonical_label, agent_id, tenant_id FROM knowledge_subjects s"
                " WHERE status='active' AND EXISTS (SELECT 1 FROM knowledge_facts f"
                " WHERE f.subject_key=s.subject_key AND f.status='active' AND f.record_kind='triple')"
                " LIMIT 1"
            ).fetchone()
        if row is None:
            info["skipped"] = "no active triple subject"
            return info
        reader = TemporalFactReader(store, agentId=row["agent_id"])
        query = f"{row['canonical_label']} 哪些内容"
        now = datetime.now(timezone.utc)
        times = []
        hits = 0
        for _ in range(100):
            t0 = time.perf_counter()
            res = reader.forQuery(
                query, maxFacts=10, windowDays=3650, now=now,
                tenantId=str(row["tenant_id"] or "default"),
            )
            times.append((time.perf_counter() - t0) * 1000.0)
            hits = len(res)
        info.update({
            "sampleSubject": str(row["canonical_label"]),
            "hits": hits,
            "queryP50Ms": _p50(times),
            "queryP95Ms": _p95(times),
        })
    finally:
        store.close()
    return info


def _measure_dependencyGraph():
    from neurova.cognitive_layers.memory_layer.dependency_graph import (
        DependencyEdge,
        DependencyGraph,
        DependencyType,
        EntityNode,
    )
    from neurova.cognitive_layers.memory_layer.entity_normalization import normalizeScope

    graph = DependencyGraph()
    import ast

    callSites = 0
    dbPathCallSites = 0
    for file in (ROOT / "neurova").rglob("*.py"):
        text = file.read_text(encoding="utf-8", errors="ignore")
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)                     and node.func.id == "get_dependency_graph":
                callSites += 1
                if node.args or node.keywords:
                    dbPathCallSites += 1
    persisted = [
        str(path) for path in (ROOT / "data").rglob("*.db")
        if "dependency" in path.name.lower() or "graph" in path.name.lower()
    ] if (ROOT / "data").exists() else []
    info = {
        "defaultGraphDbPath": graph._db_path,
        "getDependencyGraphCallSites": callSites,
        "getDependencyGraphWithDbPath": dbPathCallSites,
        "persistedGraphDbFiles": persisted[:5],
        "edgeHasEventTimeField": False,
        "edgeFields": list(DependencyEdge.__dataclass_fields__.keys()),
    }
    rows = []
    for nEntities, nEdges in ((500, 1000), (2000, 10000), (5000, 50000)):
        g = DependencyGraph()
        scope = normalizeScope(("agent-eval", "tenant-eval", "user-a", "direct"))
        for index in range(nEntities):
            g.entities[f"e{index}"] = EntityNode(
                id=f"e{index}", name=f"实体{index}", entity_type="concept",
                agent_id=scope[0], neuser_id=scope[1], user_id=scope[2], chat_scope=scope[3],
            )
        for index in range(nEdges):
            source = index % nEntities
            target = (source + 1 + (index // nEntities)) % nEntities
            edge = DependencyEdge(
                id=f"d{index}", source_id=f"e{source}", target_id=f"e{target}",
                dep_type=DependencyType.TEMPORAL if index % 3 else DependencyType.CAUSAL,
                confidence=0.7, evidence=[f"m{index % 200}"],
                agent_id=scope[0], neuser_id=scope[1], user_id=scope[2], chat_scope=scope[3],
            )
            g.edges.append(edge)
            g._edge_index[edge.id] = edge
            g.adjacency[edge.source_id].append(edge)
            g.reverse_adjacency[edge.target_id].append(edge)
        t0 = time.perf_counter()
        reverseIndex: dict = {}
        for edge in g.edges:
            for memoryId in edge.evidence:
                reverseIndex.setdefault(memoryId, []).append(edge)
        buildMs = (time.perf_counter() - t0) * 1000.0
        seeds = ["e0", "e17", "e101", "e333", "e777"]

        def _bfs(seed: str, depth: int = 2, cap: int = 50) -> list:
            visited = {seed}
            frontier = [seed]
            found: list = []
            for _ in range(depth):
                nextFrontier = []
                for current in frontier:
                    for edge in g.adjacency.get(current, []):
                        other = edge.target_id if edge.source_id == current else edge.source_id
                        if other in visited:
                            continue
                        visited.add(other)
                        nextFrontier.append(other)
                        found.extend(edge.evidence)
                        if len(found) >= cap:
                            return found
                frontier = nextFrontier
            return found

        times = []
        for _ in range(200):
            t0 = time.perf_counter()
            for seed in seeds:
                _bfs(seed)
            times.append((time.perf_counter() - t0) * 1000.0)
        t0 = time.perf_counter()
        for _ in range(5):
            for edge in g.edges:
                _hit = "m10" in edge.evidence
        linearMs = (time.perf_counter() - t0) * 1000.0
        rows.append({
            "entities": nEntities,
            "edges": nEdges,
            "reverseIndexBuildMs": round(buildMs, 3),
            "bfs5xDepth2Cap50P50Ms": _p50(times),
            "bfs5xDepth2Cap50P95Ms": _p95(times),
            "linearEvidenceScan5xMs": round(linearMs, 3),
        })
    info["hypotheticalSpreadCost"] = rows
    return info


def _measure_d7Baseline():
    from neurova.benchmark.recall_quality import evaluate_temporal_cases

    root = Path(tempfile.mkdtemp(prefix="hs31-d7-"))
    report = evaluate_temporal_cases(str(root / "d7"))
    return {
        "passed": report["passed"],
        "total": report["total"],
        "passRate": report["pass_rate"],
    }


def main() -> int:
    REPORT["temporalChannel"] = _measure_temporalChannel()
    REPORT["tkgFacts"] = _measure_tkgFacts()
    REPORT["dependencyGraph"] = _measure_dependencyGraph()
    REPORT["d7Temporal"] = _measure_d7Baseline()
    print(json.dumps(REPORT, ensure_ascii=False, indent=2))
    print("\nHS-31 成本评估数据采集完成（只读评估，无生产改动）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
