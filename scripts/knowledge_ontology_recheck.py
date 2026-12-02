#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本体评测 run 的离线复核（AH-1b）。

只读 run 工件：重算逐题指标与汇总、校验 case 身份覆盖、config 摘要与文件哈希。
零网络、零模型、零检索；任一不符非零退出。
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

from neurova.knowledge.evaluation.retrieval_benchmark import (  # noqa: E402
    _sha256Text,
    aggregateCaseMetrics,
    computeCaseMetrics,
)


def _readJson(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _readJsonl(path: Path) -> List[Dict[str, Any]]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _caseDigest(cases: List[Dict[str, Any]]) -> str:
    return _sha256Text(json.dumps([
        {
            "case_id": c["case_id"], "query": c["query"],
            "expected_ids": c.get("expected_ids"),
            "expected_fact_ids": c.get("expected_fact_ids"),
            "expected_spans": c.get("expected_spans"),
        }
        for c in sorted(cases, key=lambda row: row["case_id"])
    ], ensure_ascii=False, sort_keys=True))


def _close(left: Any, right: Any, tolerance: float = 1e-9) -> bool:
    if left is None or right is None:
        return left is None and right is None
    return abs(float(left) - float(right)) <= tolerance


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", required=True)
    args = parser.parse_args()
    run_dir = Path(args.run_dir)
    failures: List[str] = []

    config = _readJson(run_dir / "config.json")
    cases_payload = _readJson(run_dir / "cases.json")
    metrics = _readJson(run_dir / "metrics.json")
    details = _readJsonl(run_dir / "details.jsonl")
    provenance_path = run_dir / "provenance.json"
    provenance = _readJson(provenance_path) if provenance_path.is_file() else {"files": {}}

    config_digest = _sha256Text(json.dumps(config, ensure_ascii=False, sort_keys=True))
    if config_digest != provenance.get("config_digest"):
        failures.append("config_digest mismatch: %s != %s"
                        % (config_digest, provenance.get("config_digest")))
    cases = list(cases_payload.get("cases") or [])
    if config.get("case_digest") != _caseDigest(cases):
        failures.append("case_digest mismatch")

    case_ids = {str(c.get("case_id") or "") for c in cases}
    detail_ids = {str(d.get("case_id") or "") for d in details}
    if case_ids != detail_ids:
        missing = sorted(case_ids - detail_ids)[:5]
        extra = sorted(detail_ids - case_ids)[:5]
        failures.append("case coverage mismatch: missing=%s extra=%s" % (missing, extra))
    external_ids = [str(c.get("external_id") or "") for c in cases]
    non_empty = [value for value in external_ids if value]
    if len(non_empty) != len(set(non_empty)):
        failures.append("duplicate external_id in cases.json")

    computed_rows: List[Dict[str, Any]] = []
    for detail in details:
        case = {
            "case_id": detail.get("case_id"),
            "query": detail.get("query"),
            "expected_ids": json.dumps(detail.get("expected_entry_ids") or [], ensure_ascii=False),
            "expected_fact_ids": json.dumps(detail.get("expected_fact_ids") or [], ensure_ascii=False),
            "expected_spans": json.dumps(detail.get("expected_spans") or [], ensure_ascii=False),
        }
        result = {
            "entry_ids": detail.get("retrieved_entry_ids") or [],
            "fact_ids": detail.get("retrieved_fact_ids") or [],
            "spans": detail.get("retrieved_spans") or [],
        }
        computed = computeCaseMetrics(case, result, int(config.get("top_k") or 5))
        computed_rows.append(computed)
        for key in ("entry_recall", "fact_recall", "all_evidence", "span_recall"):
            if not _close(computed[key], detail.get(key)):
                failures.append(
                    "case %s %s mismatch: %r != %r"
                    % (detail.get("case_id"), key, computed[key], detail.get(key))
                )
        if not _close(computed["rr"], detail.get("reciprocal_rank")):
            failures.append("case %s rr mismatch" % detail.get("case_id"))

    aggregate = {k: v for k, v in aggregateCaseMetrics(computed_rows).items() if v is not None}
    for key, value in aggregate.items():
        if not _close(value, (metrics.get("metrics") or {}).get(key)):
            failures.append("aggregate %s mismatch: %r != %r"
                            % (key, value, (metrics.get("metrics") or {}).get(key)))

    for name, expected_hash in (provenance.get("files") or {}).items():
        path = run_dir / name
        if not path.is_file():
            failures.append("artifact missing: %s" % name)
            continue
        actual = _sha256Text(path.read_text(encoding="utf-8"))
        if actual != expected_hash:
            failures.append("artifact hash mismatch: %s" % name)

    status = "passed" if not failures else "failed"
    report = {
        "status": status,
        "network_requests": 0,
        "run_dir": str(run_dir),
        "case_count": len(details),
        "failures": failures,
    }
    (run_dir / "verification.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
