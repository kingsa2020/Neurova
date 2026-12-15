# -*- coding: utf-8 -*-
"""M2 多跳检索评测 CLI（手工跑，零付费模型）。

三种输入：
- `--items`：知识条目 JSON，走 cross_entry 模板出题（确定性，不调 LLM）；
- `--dataset`：已保存的 cross_entry dataset JSON（`{"dataset": ...}` 或裸 dataset）；
- `--fixture`：`freezeMultihopFixture` 产出的冻结 fixture。

输出四臂（A memory / B adaptive / C graph / D oracle）指标与 adaptive_delta；
`--summary` 省略逐题明细。C 臂有 `graph_triples` 时自动构图，无需手工 fact id。
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

# 以文件路径执行时（`python scripts/benchmark_multihop.py`）没有仓库根在 sys.path，
# `from neurova...` 会 ModuleNotFoundError；放在所有 neurova 导入之前。
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _loadDataset(args: argparse.Namespace) -> Dict[str, Any]:
    if args.fixture:
        from neurova.benchmark.multihop_eval import loadMultihopFixture

        return loadMultihopFixture(args.fixture)
    if args.dataset:
        payload = json.loads(Path(args.dataset).read_text(encoding="utf-8"))
        return payload.get("dataset", payload) if isinstance(payload, dict) else payload
    if not args.items:
        raise ValueError("必须提供 --items / --dataset / --fixture 之一")
    items = json.loads(Path(args.items).read_text(encoding="utf-8"))
    from neurova.benchmark.rag_dataset_gen import generate_items

    out = generate_items(
        items=items,
        sample_n=args.sample_n,
        mode="cross_entry",
        rng_seed=args.rng_seed,
    )
    if out.get("error"):
        raise ValueError(str(out["error"]))
    return out["dataset"]


def _summary(report: Dict[str, Any], *, full: bool) -> Dict[str, Any]:
    arms: Dict[str, Any] = {}
    for name, arm in (report.get("arms") or {}).items():
        row = {
            "status": arm.get("status"),
            "metrics": arm.get("metrics"),
            "triggered": arm.get("triggered"),
        }
        if full:
            row["per_query"] = arm.get("per_query")
        arms[name] = row
    return {
        "n_items": report.get("n_items"),
        "k": report.get("k"),
        "graph_auto_built": report.get("graph_auto_built"),
        "adaptive_delta": report.get("adaptive_delta"),
        "arms": arms,
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="M2 多跳检索评测（四臂，零付费模型）")
    parser.add_argument("--items", help="知识条目 JSON（cross_entry 模板出题）")
    parser.add_argument("--dataset", help="cross_entry dataset JSON")
    parser.add_argument("--fixture", help="freezeMultihopFixture 冻结 fixture")
    parser.add_argument("--db", help="临时 SQLite 路径（默认临时目录）")
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--sample-n", type=int, default=10)
    parser.add_argument("--rng-seed", type=int, default=11)
    parser.add_argument("--summary", action="store_true", help="只输出臂指标，不带逐题明细")
    parser.add_argument("--out", help="把结果 JSON 写入文件")
    args = parser.parse_args(argv)

    try:
        dataset = _loadDataset(args)
        if not dataset.get("items"):
            raise ValueError("dataset 没有 items，无法评测")
        dbPath = args.db or str(Path(tempfile.mkdtemp(prefix="multihop-cli-")) / "multihop.db")
        from neurova.benchmark.multihop_eval import runMultihopEval

        report = runMultihopEval(dataset, dbPath, k=args.k)
        summary = _summary(report, full=not args.summary)
        text = json.dumps(summary, ensure_ascii=False, indent=2)
        print(text)
        if args.out:
            Path(args.out).write_text(text, encoding="utf-8")
        return 0
    except Exception as exc:  # noqa: BLE001 - CLI 诚实报错，不静默零分
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
