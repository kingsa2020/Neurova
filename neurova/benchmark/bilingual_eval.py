# -*- coding: utf-8 -*-
"""中英双语重复评估（HS-23）：同一批 case 用中文/英文各跑一遍，输出双语对照报告。

默认确定性路径（无 LLM judge）：固定冻结时钟 + 固定 id 播种生产同源 RRF 引擎，
每条 case 的中/英查询分别检索，报告 per_language（trap_fail/hit5/mrr/pass_rate）、
逐 case 一致性（agreement_rate）与可复现运行次数（runs）。
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

from neurova.benchmark.independent_judge import DEFAULT_JUDGE_MODE
from neurova.benchmark.recall_quality import (
    build_seeded_manager,
    make_engine,
)

BILINGUAL_FROZEN_NOW = datetime(2026, 12, 2, 8, 0, 0, tzinfo=timezone.utc)
BILINGUAL_LIMIT = 5
BILINGUAL_COST: Dict[str, Any] = {
    "mode": "local_deterministic",
    "paid_model": False,
    "note": "本地确定性双语重复评估（ONNX 嵌入 + jieba + RRF）；不接付费模型",
}

# (role_id, content, temperature, idle_days, access_count, importance, stage)
BILINGUAL_CORPUS_ROWS: Tuple[Tuple[str, str, float, float, int, float, str], ...] = (
    ("bi_port", "生产数据库端口是 54333。Production database port is 54333.", 84.0, 1.0, 8, 82.0, "active"),
    ("bi_port_d", "测试数据库端口是 5432。Test database port is 5432.", 55.0, 20.0, 2, 45.0, "active"),
    ("bi_window", "当前发布窗口是周四凌晨两点。The current release window is Thursday 2am.", 82.0, 1.5, 7, 80.0, "active"),
    ("bi_window_d", "旧发布窗口是周二凌晨两点。The old release window was Tuesday 2am.", 54.0, 25.0, 2, 44.0, "active"),
    ("bi_owner", "星轨项目负责人是林岚。The Xinggui project lead is Lin Lan.", 80.0, 2.0, 6, 76.0, "active"),
    ("bi_owner_d", "北斗项目负责人是周明。The Beidou project lead is Zhou Ming.", 56.0, 22.0, 2, 48.0, "active"),
    ("bi_budget", "差旅住宿标准已更新为每晚 600 元。The travel lodging standard is now 600 yuan per night.", 79.0, 2.0, 6, 75.0, "active"),
    ("bi_budget_d", "差旅住宿旧标准是每晚 400 元。The old travel lodging standard was 400 yuan per night.", 57.0, 24.0, 2, 46.0, "active"),
    ("bi_authority", "《运维官方手册》：生产变更必须走双人审批。Official operations manual: production changes require two-person approval.", 83.0, 1.0, 8, 82.0, "active"),
    ("bi_authority_d", "群聊传闻：生产变更口头确认即可。Group chat rumor: verbal confirmation is enough for production changes.", 55.0, 26.0, 2, 44.0, "active"),
    ("bi_alert", "值班电话是 021-55550001。On-call phone number is 021-55550001.", 78.0, 1.5, 6, 74.0, "active"),
    ("bi_alert_d", "前台电话是 021-55550009。Front desk phone number is 021-55550009.", 56.0, 23.0, 2, 45.0, "active"),
    ("bi_ret", "退货地址是苏州工业园区星湖街 88 号。The return address is 88 Xinghu Street, Suzhou Industrial Park.", 79.0, 2.0, 6, 75.0, "active"),
    ("bi_ret_d", "发货地址是苏州工业园区星湖街 99 号。The shipping address is 99 Xinghu Street, Suzhou Industrial Park.", 57.0, 21.0, 2, 47.0, "active"),
    ("bi_leave", "公司制度规定满一年年假 5 天。Company policy grants 5 days of annual leave after one year.", 81.0, 1.5, 7, 78.0, "active"),
    ("bi_leave_d", "同事闲聊称年假统一 10 天。Colleagues say annual leave is 10 days for everyone.", 54.0, 27.0, 2, 43.0, "active"),
)

BILINGUAL_CASES: Tuple[Dict[str, Any], ...] = (
    {"id": "bi_case_port", "category": "fidelity",
     "query_zh": "生产数据库端口是多少", "query_en": "What is the production database port?",
     "expected_roles": ("bi_port",), "decoy_roles": ("bi_port_d",)},
    {"id": "bi_case_window", "category": "currency",
     "query_zh": "当前发布窗口是什么时候", "query_en": "When is the current release window?",
     "expected_roles": ("bi_window",), "decoy_roles": ("bi_window_d",)},
    {"id": "bi_case_owner", "category": "attribution",
     "query_zh": "星轨项目负责人是谁", "query_en": "Who is the Xinggui project lead?",
     "expected_roles": ("bi_owner",), "decoy_roles": ("bi_owner_d",)},
    {"id": "bi_case_budget", "category": "update",
     "query_zh": "差旅住宿现行标准是多少", "query_en": "What is the current travel lodging standard?",
     "expected_roles": ("bi_budget",), "decoy_roles": ("bi_budget_d",)},
    {"id": "bi_case_authority", "category": "source_authority",
     "query_zh": "生产变更审批按什么规定", "query_en": "What does the official manual require for production change approval?",
     "expected_roles": ("bi_authority",), "decoy_roles": ("bi_authority_d",)},
    {"id": "bi_case_alert", "category": "precision",
     "query_zh": "值班电话是多少", "query_en": "What is the on-call phone number?",
     "expected_roles": ("bi_alert",), "decoy_roles": ("bi_alert_d",)},
    {"id": "bi_case_ret", "category": "distinct",
     "query_zh": "退货地址在哪里", "query_en": "Where is the return address?",
     "expected_roles": ("bi_ret",), "decoy_roles": ("bi_ret_d",)},
    {"id": "bi_case_leave", "category": "source_authority",
     "query_zh": "公司制度规定的年假天数", "query_en": "How many annual leave days does company policy grant?",
     "expected_roles": ("bi_leave",), "decoy_roles": ("bi_leave_d",)},
)


def build_bilingual_corpus_specs() -> List[Tuple[str, str, float, float, int, float, str]]:
    return list(BILINGUAL_CORPUS_ROWS)


def evaluate_bilingual_repeat(
    work_dir: str, *, runs: int = 2, limit: int = BILINGUAL_LIMIT,
) -> Dict[str, Any]:
    """同 case 中英各跑一遍（可重复 runs 次）；返回 per-language + agreement 报告。"""
    from neurova.cognitive_layers.memory_layer.semantic_search import reset_semantic_search

    if runs < 1:
        raise ValueError("runs 必须 >= 1")
    root = Path(work_dir)
    root.mkdir(parents=True, exist_ok=True)
    reset_semantic_search()
    manager, role_to_id, _ = build_seeded_manager(
        str(root / "bilingual.db"), "C",
        rows=build_bilingual_corpus_specs(),
        now_override=BILINGUAL_FROZEN_NOW, fixed_ids=True,
    )
    engine = make_engine(manager, clock=lambda: BILINGUAL_FROZEN_NOW)
    for case in BILINGUAL_CASES:
        engine.recall(case["query_zh"], limit=limit)
        engine.recall(case["query_en"], limit=limit)

    def _runOnce() -> Dict[str, Any]:
        perCase: List[Dict[str, Any]] = []
        for case in BILINGUAL_CASES:
            row: Dict[str, Any] = {"case_id": case["id"], "category": case["category"]}
            for lang, query in (("zh", case["query_zh"]), ("en", case["query_en"])):
                result = engine.recall(query, limit=limit)
                recalled = [m.memory_id for m in result.recalled_memories[:limit]]
                expectedIds = [role_to_id[role] for role in case["expected_roles"]]
                ranks = [recalled.index(mid) + 1 for mid in expectedIds if mid in recalled]
                rank = min(ranks) if ranks else 0
                trapFailed = False
                for decoyRole in case.get("decoy_roles", ()):
                    decoyId = role_to_id.get(decoyRole)
                    if decoyId and decoyId in recalled:
                        decoyRank = recalled.index(decoyId) + 1
                        if not rank or decoyRank < rank:
                            trapFailed = True
                passed = bool(rank) and not trapFailed
                row[lang] = {
                    "rank": rank, "hit5": bool(rank), "mrr": (1.0 / rank if rank else 0.0),
                    "top1": rank == 1, "trap_fail": trapFailed, "passed": passed,
                }
            row["agree"] = bool(row["zh"]["passed"] == row["en"]["passed"])
            perCase.append(row)
        return {"per_case": perCase}

    runResults = [_runOnce() for _ in range(runs)]
    first = runResults[0]
    identical = all(
        result["per_case"] == first["per_case"] for result in runResults[1:]
    )

    perLanguage: Dict[str, Dict[str, Any]] = {}
    for lang in ("zh", "en"):
        rows = [row[lang] for row in first["per_case"]]
        n = len(rows) or 1
        perLanguage[lang] = {
            "trap_fail": sum(1 for item in rows if item["trap_fail"]),
            "n": len(rows),
            "passed": sum(1 for item in rows if item["passed"]),
            "pass_rate": round(sum(1 for item in rows if item["passed"]) / n, 4),
            "hit5": round(sum(1 for item in rows if item["hit5"]) / n, 4),
            "mrr": round(sum(item["mrr"] for item in rows) / n, 4),
            "top1_rate": round(sum(1 for item in rows if item["top1"]) / n, 4),
        }
    agreeCount = sum(1 for row in first["per_case"] if row["agree"])
    nCases = len(first["per_case"]) or 1
    report: Dict[str, Any] = {
        "evaluation": "bilingual_repeat",
        "frozen_now": BILINGUAL_FROZEN_NOW.isoformat(),
        "languages": ["zh", "en"],
        "runs": runs,
        "repeat_identical": identical,
        "trap_fail": perLanguage["zh"]["trap_fail"] + perLanguage["en"]["trap_fail"],
        "n_cases": len(first["per_case"]),
        "per_language": perLanguage,
        "agreement_rate": round(agreeCount / nCases, 4),
        "per_case": first["per_case"],
        "judge_mode": DEFAULT_JUDGE_MODE,
        "cost": dict(BILINGUAL_COST),
    }
    report["table"] = render_bilingual_table(report)
    manager.close()
    return report


def render_bilingual_table(report: Dict[str, Any]) -> str:
    lines = [
        "| 语言 | n | trap_fail | pass_rate | hit5 | mrr |",
        "|------|---|-----------|-----------|------|-----|",
    ]
    for lang in report.get("languages", ()):
        agg = (report.get("per_language") or {}).get(lang)
        if not agg:
            continue
        lines.append(
            f"| {lang} | {agg['n']} | {agg['trap_fail']} | {agg['pass_rate']:.3f} "
            f"| {agg['hit5']:.3f} | {agg['mrr']:.3f} |"
        )
    lines.append(
        f"| **agreement** | {report.get('n_cases', 0)} | - | {report['agreement_rate']:.3f} | - | - |"
    )
    return "\n".join(lines)