# -*- coding: utf-8 -*-
"""D-24 shadow 报表 CLI：读 /metrics 文本 + 只读事实库，输出 G1–G8 现值。

    python scripts/event_abox_shadow_report.py \
        --metrics-url http://127.0.0.1:9527/metrics \
        --db data/knowledge/knowledge_facts.db

事实库以 `mode=ro` 打开，绝不触发迁移；G2/G6/G7/G8 为人工项，报表只给 unknown。
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import threading
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class _ReadOnlyStore:
    def __init__(self, path: str) -> None:
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            "file:%s?mode=ro" % Path(path).as_posix(), uri=True)
        self._conn.row_factory = sqlite3.Row


def _loadMetrics(url: str = "", file: str = "") -> str:
    if file:
        return Path(file).read_text(encoding="utf-8")
    if url:
        import urllib.request

        with urllib.request.urlopen(url, timeout=15) as response:
            return response.read().decode("utf-8")
    return ""


def main() -> int:
    parser = argparse.ArgumentParser(description="D-24 shadow G1-G8 报表")
    parser.add_argument("--metrics-url", default="http://127.0.0.1:9527/metrics")
    parser.add_argument("--metrics-file", default="")
    parser.add_argument("--db", default="data/knowledge/knowledge_facts.db")
    parser.add_argument("--min-items", type=int, default=30000)
    parser.add_argument("--min-days", type=float, default=30.0)
    parser.add_argument("--min-tenants", type=int, default=3)
    parser.add_argument("--mode", default="shadow", choices=("off", "shadow", "on"))
    args = parser.parse_args()

    from neurova.knowledge.foundation.event_abox_shadow import buildShadowReport

    store = _ReadOnlyStore(args.db)
    try:
        report = buildShadowReport(
            _loadMetrics(args.metrics_url, args.metrics_file), store,
            mode=args.mode, minItems=args.min_items, minDays=args.min_days,
            minTenants=args.min_tenants)
    finally:
        store._conn.close()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
