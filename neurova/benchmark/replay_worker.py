# -*- coding: utf-8 -*-
"""E1 冻结重放的子进程工作体（python -m neurova.benchmark.replay_worker）。

读 fixture → 固定时间基准+固定 id 播种 → 融合召回 → metrics JSON 打到
stdout 末行（前缀 METRICS_JSON:）。由 replay_fixture 以独立解释器进程
调用，env 钉 PYTHONHASHSEED=0——重放环境四源钉死（语料/时间戳/id/
hash seed），分数漂移只能来自检索代码改动。
"""
from __future__ import annotations

import sys
from datetime import datetime

import neurova.benchmark.recall_quality as rq


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print("usage: python -m neurova.benchmark.replay_worker <fixture.json> <db_path>",
              file=sys.stderr)
        return 2
    fixture_path, db_path = argv[1], argv[2]
    fixture = rq.load_fixture(fixture_path)
    frozen_now = datetime.fromisoformat(fixture["frozen_now"])
    # 冻结时间基准：播种的时间戳全部由 fixture 的 frozen_now 派生
    rows = [tuple(row) for row in fixture["rows"]]
    manager, role_to_id, queries = rq.build_seeded_manager(
        db_path, fixture["state"], rows=rows, now_override=frozen_now, fixed_ids=True,
    )
    engine = rq.make_engine(manager, clock=lambda: frozen_now)
    # 预热丢弃首跑懒初始化效应（评测协议：正式跑从稳态开始）
    rq.warmup_engine(engine, queries, role_to_id, rounds=1)
    metrics, _ = rq.run_recall_queries(
        engine, queries, role_to_id, decoy_map=fixture.get("decoy_map"),
    )
    verdicts = rq.collect_query_verdicts(
        engine, queries, role_to_id, decoy_map=fixture.get("decoy_map"),
    )
    import json

    print("METRICS_JSON:" + json.dumps(metrics, ensure_ascii=False, sort_keys=True))
    print("VERDICTS_JSON:" + json.dumps(verdicts, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
