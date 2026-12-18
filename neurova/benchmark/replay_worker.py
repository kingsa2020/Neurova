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


def _parseArgs(argv: list[str]):
    """兼容旧两位置参数 + 可选 --floor / --drop-temperature（D8 调参复用同一重放装置）。"""
    args = list(argv[1:])
    floor = None
    dropTemperature = False
    positional: list[str] = []
    index = 0
    while index < len(args):
        item = args[index]
        if item == "--floor":
            if index + 1 >= len(args):
                raise ValueError("--floor 缺少数值")
            floor = float(args[index + 1])
            index += 2
        elif item == "--drop-temperature":
            dropTemperature = True
            index += 1
        else:
            positional.append(item)
            index += 1
    if len(positional) != 2:
        raise ValueError("usage: python -m neurova.benchmark.replay_worker <fixture.json> <db_path> [--floor X] [--drop-temperature]")
    return positional[0], positional[1], floor, dropTemperature


def main(argv: list[str]) -> int:
    try:
        fixture_path, db_path, floor, dropTemperature = _parseArgs(argv)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    fixture = rq.load_fixture(fixture_path)
    frozen_now = datetime.fromisoformat(fixture["frozen_now"])
    if floor is not None:
        from neurova.cognitive_layers.memory_layer.settings_config import (
            get_memory_settings,
        )

        # 仅改进程内单例（不 save）：候选门限是本次重放的自变量
        get_memory_settings().update(
            {"recall.temp_channel_relevance_floor": float(floor)}
        )
    # 冻结时间基准：播种的时间戳全部由 fixture 的 frozen_now 派生
    rows = [tuple(row) for row in fixture["rows"]]
    manager, role_to_id, queries = rq.build_seeded_manager(
        db_path, fixture["state"], rows=rows, now_override=frozen_now, fixed_ids=True,
    )
    engine = rq.make_engine(manager, clock=lambda: frozen_now)
    channels = None
    if dropTemperature:
        from neurova.cognitive_layers.memory_layer.neurova_recall import RecallChannel

        channels = [c for c in RecallChannel if c != RecallChannel.TEMPERATURE]
    # 预热丢弃首跑懒初始化效应（评测协议：正式跑从稳态开始）
    rq.warmup_engine(engine, queries, role_to_id, rounds=1)
    metrics, _ = rq.run_recall_queries(
        engine, queries, role_to_id, channels=channels,
        decoy_map=fixture.get("decoy_map"),
    )
    verdicts = rq.collect_query_verdicts(
        engine, queries, role_to_id, channels=channels,
        decoy_map=fixture.get("decoy_map"),
    )
    import json

    print("METRICS_JSON:" + json.dumps(metrics, ensure_ascii=False, sort_keys=True))
    print("VERDICTS_JSON:" + json.dumps(verdicts, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
