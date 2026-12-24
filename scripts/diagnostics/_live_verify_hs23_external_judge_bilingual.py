# -*- coding: utf-8 -*-
"""HS-23 外部基准适配 / 独立 judge / 中英重复评估 live-verify（本地手动、零付费模型）。

验证：
1. 三个外部基准适配器（LongMemEval/LoCoMo/BEIR SciFact）归一化本地合成样本：
   行/问题/证据角色齐全；输出 local_only=True、commit_allowed=False、cost.paid_model=False；
2. 许可边界：LoCoMo/BEIR 默认拒绝加载（LicenseNotVerifiedError），显式确认后可本地加载；
   仓库内路径拒绝（ExternalDataInRepoError）；
3. 独立 judge：与被测同模型拒建；reasoning-first 提示；首判 uncertain 时升 0.5 温度
   重问两次，2/3 多数通过；确定性 majority 仍是默认路径；
4. 双语重复评估：同一 case 中/英各跑，per_language + agreement 表输出，两次独立运行
   逐字节一致；全程无 LLM 调用/网络/费用。

跑法：.venv/Scripts/python.exe scripts/diagnostics/_live_verify_hs23_external_judge_bilingual.py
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

from neurova.benchmark.bilingual_eval import (  # noqa: E402
    BILINGUAL_CASES,
    evaluate_bilingual_repeat,
)
from neurova.benchmark.external_benchmarks import (  # noqa: E402
    BeirSciFactAdapter,
    ExternalDataInRepoError,
    LoCoMoAdapter,
    LongMemEvalAdapter,
    REPO_ROOT,
    LicenseNotVerifiedError,
    listExternalBenchmarks,
)
from neurova.benchmark.independent_judge import (  # noqa: E402
    IndependentLlmJudge,
    JudgeNotIndependentError,
    JudgeResponseError,
    buildJudgePrompt,
)

failures: list = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  PASS " if cond else "  FAIL ") + name + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        failures.append(name)


work_root = Path(tempfile.mkdtemp(prefix="neurovaLiveHs23_"))
print(f"work_root={work_root}")

# 1. 适配器归一化本地合成样本（不携带真实外部语料）
lme_path = work_root / "longmemeval_sample.json"
lme_path.write_text(json.dumps([{
    "question_id": "q1", "question": "生产数据库端口是多少？", "answer": "54333",
    "question_type": "fidelity", "haystack_session_ids": ["s1"],
    "evidence_session_ids": ["s1"],
    "haystack_sessions": [[{"role": "user", "content": "生产数据库端口是 54333"}]],
}], ensure_ascii=False), encoding="utf-8")
lme = LongMemEvalAdapter().load(lme_path)
check("LongMemEval 本地样本归一化（rows/cases/证据角色/成本口径）",
      lme["benchmark"] == "longmemeval" and len(lme["rows"]) == 1
      and lme["cases"][0]["gold_answer"] == "54333"
      and lme["cases"][0]["evidence_roles"]
      and lme["local_only"] is True and lme["commit_allowed"] is False
      and lme["cost"]["paid_model"] is False,
      str(lme))

locomo_path = work_root / "locomo_sample.json"
locomo_path.write_text(json.dumps({
    "sample_id": "s1",
    "conversation": {"session_1": [{"dia_id": "D1", "speaker": "Alice", "text": "I moved to Paris."}]},
    "qa": [{"question": "Where did Alice move?", "answer": "Paris", "evidence": ["D1"]}],
}, ensure_ascii=False), encoding="utf-8")
licenseBlocked = False
try:
    LoCoMoAdapter().load(locomo_path)
except LicenseNotVerifiedError:
    licenseBlocked = True
check("LoCoMo 许可未核验默认拒绝加载", licenseBlocked)
locomo = LoCoMoAdapter().load(locomo_path, allowUnverifiedLicense=True)
check("LoCoMo 显式确认后归一化（仅本地研究）",
      locomo["cases"][0]["gold_answer"] == "Paris"
      and locomo["rows"][0]["role_id"] == "locomo:s1:D1"
      and locomo["license_status"] == "unverified")

beir_path = work_root / "beir_sample.json"
beir_path.write_text(json.dumps({
    "corpus": [{"_id": "d1", "title": "Port", "text": "Production port is 54333."}],
    "queries": [{"_id": "q1", "text": "What is the production port?"}],
    "qrels": {"q1": {"d1": 1}},
}), encoding="utf-8")
beir = BeirSciFactAdapter().load(beir_path, allowUnverifiedLicense=True)
check("BEIR SciFact 归一化（本地研究，证据角色）",
      beir["rows"][0]["role_id"] == "scifact:d1"
      and beir["cases"][0]["evidence_roles"] == ["scifact:d1"]
      and beir["commit_allowed"] is False)

repoBlocked = False
try:
    LongMemEvalAdapter().load(REPO_ROOT / "README.md")
except ExternalDataInRepoError:
    repoBlocked = True
check("适配器拒绝仓库工作树内路径（外部数据不入库）", repoBlocked)
listed = {item["name"]: item for item in listExternalBenchmarks()}
check("适配器清单登记许可/local_only/commit_allowed/cost",
      {"longmemeval", "locomo", "beir_scifact"} <= set(listed)
      and all(item["license"] and not item["commit_allowed"] for item in listed.values()))

# 2. 独立 LLM judge（注入确定性假的判官响应；无付费模型）
prompt = buildJudgePrompt("问题Q", "标准A", "候选B")
check("judge 提示 reasoning-first", "先写 reasoning" in prompt and prompt.index("reasoning") < prompt.index("verdict"))

sameModelBlocked = False
try:
    IndependentLlmJudge(
        judge_model="same-model", model_under_test="same-model",
        judge_fn=lambda prompt, temperature=0.0: json.dumps({"reasoning": "x", "verdict": "pass"}),
    )
except JudgeNotIndependentError:
    sameModelBlocked = True
check("judge 拒绝与被测同模型", sameModelBlocked)

replies = [
    json.dumps({"reasoning": "第一遍证据不足", "verdict": "uncertain"}, ensure_ascii=False),
    json.dumps({"reasoning": "第二遍逐条核对通过", "verdict": "pass"}, ensure_ascii=False),
    json.dumps({"reasoning": "第三遍复核通过", "verdict": "pass"}, ensure_ascii=False),
]
temps = []


def fakeJudge(jPrompt, *, temperature):
    temps.append(temperature)
    return replies[len(temps) - 1]


outcome = IndependentLlmJudge(
    judge_model="independent-judge", model_under_test="agent-model", judge_fn=fakeJudge,
).judge("问题Q", "标准A", "候选B")
check("judge uncertain 重问 2 次（0.5 温度）取 2/3 多数通过",
      outcome["verdict"] == "pass" and outcome["rounds"] == 3
      and outcome["votes"] == ["uncertain", "pass", "pass"]
      and temps == [0.0, 0.5, 0.5],
      str(outcome))

malformedCalls = {"n": 0}


def malformedJudge(jPrompt, *, temperature):
    malformedCalls["n"] += 1
    return "not-json"


malformedRaised = False
try:
    IndependentLlmJudge(
        judge_model="independent-judge", model_under_test="agent-model",
        judge_fn=malformedJudge,
    ).judge("问题Q", "标准A", "候选B")
except JudgeResponseError:
    malformedRaised = True
check("judge 三次全畸形显式报错（JudgeResponseError）",
      malformedRaised and malformedCalls["n"] == 3)

# 3. 双语重复评估
first = evaluate_bilingual_repeat(str(work_root / "bi_a"), runs=2)
second = evaluate_bilingual_repeat(str(work_root / "bi_b"), runs=2)
check("双语重复评估字段齐全且默认 deterministic_majority",
      first["evaluation"] == "bilingual_repeat"
      and first["languages"] == ["zh", "en"]
      and first["n_cases"] == len(BILINGUAL_CASES)
      and first["judge_mode"] == "deterministic_majority"
      and first["cost"]["paid_model"] is False
      and first["repeat_identical"] is True)
check("双语按语言 pass_rate=1.0 且 trap_fail=0、agreement_rate=1.0",
      all(first["per_language"][lang]["pass_rate"] == 1.0
          and first["per_language"][lang]["trap_fail"] == 0
          for lang in ("zh", "en"))
      and first["agreement_rate"] == 1.0,
      json.dumps(first["per_language"], ensure_ascii=False))
check("双语报告两次独立运行逐字节一致（固定时钟/固定 id）",
      json.dumps(first, ensure_ascii=False, sort_keys=True)
      == json.dumps(second, ensure_ascii=False, sort_keys=True))
print("\n===== HS-23 中英双语重复评估表 =====")
print(first["table"])
print("\n成本口径：适配器/独立 judge 注入/双语重复评估均为本地确定性路径，零 LLM 调用、零费用；外部数据不入库。")
if failures:
    print(f"\nFAILED {len(failures)} checks: {failures}")
    sys.exit(1)
print("\nHS-23 LIVE-VERIFY ALL PASS")