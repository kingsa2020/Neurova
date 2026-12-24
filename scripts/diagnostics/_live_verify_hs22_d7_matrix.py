# -*- coding: utf-8 -*-
"""HS-22 D7 评测矩阵 live-verify（本地手动、确定性、零模型费用）。

验证（隔离临时数据根；不读写生产记忆库；非 CI 付费路径）：
1. 12 类矩阵（24 case）两次独立运行逐字节一致（固定冻结时钟/固定 id/只读播种）；
2. per-category 表逐类输出 trap_fail/pass_rate/hit5/mrr，trap_fail == 0、pass_rate == 1.0；
3. E1 主 D7 固定时钟/固定 id 跑：trap_fail == 0（原 4 条常识关系诱饵已清偿）、
   hit5/mrr 可复现；
4. 成本口径：全部走本地 ONNX 嵌入 + jieba 词法 + 规则线索，零 LLM 调用、零费用。

跑法：.venv/Scripts/python.exe scripts/diagnostics/_live_verify_hs22_d7_matrix.py
"""
from __future__ import annotations

import sys
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


import json
import logging
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

for _proxy in (
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy",
):
    os.environ.pop(_proxy, None)

logging.disable(logging.CRITICAL)

from neurova.benchmark.recall_quality import (  # noqa: E402
    CATEGORY_CASES,
    CATEGORY_NAMES,
    DECOY_MAP,
    build_seeded_manager,
    evaluate_category_matrix,
    run_recall_queries,
    warmup_engine,
)
from neurova.cognitive_layers.memory_layer.neurova_recall import (  # noqa: E402
    NeurovaRecallEngine,
)

failures: list = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  PASS " if cond else "  FAIL ") + name + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        failures.append(name)


work_root = tempfile.mkdtemp(prefix="neurovaLiveHs22D7_")
print(f"work_root={work_root}")

first = evaluate_category_matrix(os.path.join(work_root, "matrix_a"))
second = evaluate_category_matrix(os.path.join(work_root, "matrix_b"))

check("矩阵覆盖 12 类且 case 数 = 24", set(first["per_category"]) == set(CATEGORY_NAMES)
      and first["n"] == len(CATEGORY_CASES) == 24, f"n={first['n']} cats={list(first['per_category'])}")
check("两次独立运行读数逐字节一致（固定时钟/固定 id）",
      json.dumps(first, ensure_ascii=False, sort_keys=True)
      == json.dumps(second, ensure_ascii=False, sort_keys=True))
check("per-category 每类 trap_fail == 0",
      all(cat["trap_fail"] == 0 for cat in first["per_category"].values()),
      str({k: v["trap_fail"] for k, v in first["per_category"].items() if v["trap_fail"]}))
check("12 类全部 pass_rate == 1.0",
      all(cat["pass_rate"] == 1.0 and cat["n"] >= 2 for cat in first["per_category"].values()),
      json.dumps(first["per_category"], ensure_ascii=False))

print("\n===== HS-22 D7 12 类 per-category 表 =====")
print(first["table"])

# 主 D7/E1：固定时钟 + 固定 id + RRF 默认（生产同源融合）
frozen_now = datetime(2026, 11, 1, 8, 0, 0, tzinfo=timezone.utc)
manager, role_to_id, queries = build_seeded_manager(
    os.path.join(work_root, "e1", "e1.db"), "C",
    now_override=frozen_now, fixed_ids=True,
)
manager._hit_writeback = False
engine = NeurovaRecallEngine(
    memory_manager=manager, use_plugins=False,
    clock=lambda: frozen_now, fusion_mode="rrf",
)
warmup_engine(engine, queries, role_to_id, rounds=1)
metrics, _ = run_recall_queries(engine, queries, role_to_id, decoy_map=DECOY_MAP)
print("\n===== E1 主 D7（C 态/fixed clock/fixed id/RRF）=====")
print(f"trap_fail={metrics['trap_fail']} hit5={metrics['hit5']:.4f} mrr={metrics['mrr']:.4f} n={metrics['n']}")
check("E1 主 D7 trap_fail == 0（残余常识诱饵清零）",
      metrics["trap_fail"] == 0 and metrics["trap_failures"] == [],
      str(metrics["trap_failures"]))
check("E1 主 D7 基本盘可读（hit5>=0.9, mrr>=0.8）",
      metrics["hit5"] >= 0.9 and metrics["mrr"] >= 0.8,
      f"hit5={metrics['hit5']} mrr={metrics['mrr']}")
manager.close()

print("\n成本口径：本地确定性评测（ONNX 嵌入 + jieba + 规则线索），零 LLM 调用、零费用；非 CI 付费路径。")
if failures:
    print(f"\nFAILED {len(failures)} checks: {failures}")
    sys.exit(1)
print("\nHS-22 LIVE-VERIFY ALL PASS")