# -*- coding: utf-8 -*-
"""HS-26 写后自动巩固批窗 live-verify：真 create_app()+uvicorn + 真 post_chat 步骤。

验证（隔离端口 9568 + 隔离数据根，不碰生产，不接付费模型）：
1. 启动路由全量装载、启动 ERROR 日志 0、真 HTTP 记忆统计端点可用；
2. 默认 off：真 post_chat 写后步骤返回 None/SKIPPED，零轮次、零账本、stats 未启用；
3. 显式开开关 + 每 3 轮：真 agent 记忆管理器写入同主题记忆 + 真依赖图近重复产物，
   真 post_chat 步骤连跑 3 轮 → 第 3 轮触发一次批窗：
   - stats triggers/runs=1、standingRefreshed≥1、reconcileMerged≥1、sourcesAlive>0；
   - 常驻答案自然问句可命中；近重复产物被合并（supersededBy 指回）；
4. 真 HTTP GET /api/v1/memory/operations 读面可见 consolidate/ok 条目且 reason 含
   write_after；4~6 轮受冷却/频率门约束不重复触发（cooldown 另跑一次验证）。

跑法：.venv/Scripts/python.exe scripts/diagnostics/_live_verify_hs26_write_after_consolidation.py
"""
from __future__ import annotations

import sys
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


import asyncio
import json
import logging
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

for _proxy in (
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy",
):
    os.environ.pop(_proxy, None)

from tests.manual._liveVerifyIsolation import isolatedDataRoot  # noqa: E402

DATA_ROOT = isolatedDataRoot("neurovaLiveWriteAfter")
os.environ.setdefault("NEUROVA_JWT_SECRET_KEY", "live_verify_hs26_secret_0123456789")
os.environ["NEUROVA_MEMORY_OPLOG_DB"] = str(DATA_ROOT / "memory_ops_live.db")
os.environ["NEUROVA_MEMORY_RECONCILE"] = "1"
os.environ.pop("NEUROVA_MEMORY_RECONCILE_LLM", None)
os.environ.pop("NEUROVA_MEMORY_WRITE_AFTER_CONSOLIDATION", None)
os.environ.pop("NEUROVA_MEMORY_WRITE_AFTER_EVERY_N", None)
os.environ.pop("NEUROVA_MEMORY_WRITE_AFTER_COOLDOWN_S", None)
os.environ.pop("NEUROVA_MEMORY_WRITE_AFTER_MAX_RUNS_PER_HOUR", None)
os.environ["NEUROVA_STANDING_ANSWERS"] = "on"
os.environ.pop("NEUROVA_STANDING_ANSWER_SYNTH", None)

failures: list = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  PASS " if cond else "  FAIL ") + name + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        failures.append(name)


startupErrors: list = []


class _LogProbe(logging.Handler):
    def emit(self, record):
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001
            return
        if record.levelno >= logging.ERROR:
            startupErrors.append(msg)


logging.getLogger().addHandler(_LogProbe())


def http(method: str, url: str, token: str, body=None, timeout: int = 120):
    safeUrl = urllib.parse.quote(url, safe=":/?&=%")
    req = urllib.request.Request(safeUrl, method=method)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Content-Type", "application/json")
    data = json.dumps(body).encode("utf-8") if body is not None else None
    try:
        with urllib.request.urlopen(req, data, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except json.JSONDecodeError:
            return e.code, {"_raw": raw[:500]}


print(f"data_root={DATA_ROOT}")

from neurova.api.app import create_app  # noqa: E402
from neurova.api.auth import create_access_token  # noqa: E402
from neurova.api.endpoints import (  # noqa: E402
    defaultAgentId,
    get_agent_instance,
    registrationFailures,
)
from neurova.cognitive_layers.memory_layer import standing_answers as sa  # noqa: E402
from neurova.cognitive_layers.memory_layer import write_after_consolidation as wa  # noqa: E402
from neurova.cognitive_layers.memory_layer.dependency_graph import EntityNode  # noqa: E402
from neurova.cognitive_layers.memory_layer.observation_contract import (  # noqa: E402
    contractObservationMetadata,
)
from neurova.cognitive_layers.memory_layer.sleep_induction import (  # noqa: E402
    get_dependency_graph_safe,
)
from neurova.post_chat_contracts import StepStatus  # noqa: E402

app = create_app()
import uvicorn  # noqa: E402

PORT = 9568
BASE = f"http://127.0.0.1:{PORT}"
server = uvicorn.Server(
    uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning")
)
thread = threading.Thread(target=server.run, daemon=True)
thread.start()
for _ in range(2400):
    if server.started:
        break
    time.sleep(0.1)
if not server.started:
    print("FATAL: server failed to start")
    print("\n".join(startupErrors[-10:]))
    sys.exit(1)
print(f"server started on {BASE}")

agent_id = defaultAgentId()
agent = get_agent_instance(agent_id)
manager = getattr(agent, "memory_manager", None)
pipeline = getattr(agent, "post_chat_pipeline", None)
check("启动路由全量装载", not registrationFailures(), str(registrationFailures()))
check("启动 ERROR 日志为 0", not startupErrors, "\n".join(startupErrors[:5]))
check("真 agent/manager/post_chat_pipeline 就绪", manager is not None and pipeline is not None)

token = create_access_token({
    "sub": "alice", "user_id": "alice", "neuser_id": "tenant-hs26",
    "tenant_id": "tenant-hs26", "username": "alice", "role": "admin",
})
params = f"agent_id={urllib.parse.quote(agent_id)}&chat_scope=direct"
stStats, bodyStats = http("GET", f"{BASE}/api/v1/memory/stats?{params}", token)
check("真 HTTP 记忆统计端点可用", stStats == 200, f"st={stStats} body={bodyStats}")

scope = (str(getattr(manager, "_agent_id", "") or "default"), "tenant-hs26", "alice", "direct")
NEAR_A = "每次发布失败后必须立即回滚到上一个稳定版本并记录失败原因操作人以及发生时间"
NEAR_B = "每次发布失败后必须立即回滚到上一个稳定版本并记录失败原因操作人以及发生时段"

wa.resetWriteAfterConsolidationState()
sa.setStandingGate(True)
sa.setSynthesisGate(False)

try:
    # 1. 默认 off：真 step 跳过且零状态
    with manager.request_scope(neuser_id=scope[1], user_id=scope[2]):
        pipeline._step_results_store = []
        offResult = asyncio.run(pipeline._step_write_after_consolidation({}, "sess-off"))
    check(
        "默认 off：真写后步骤 SKIPPED 且零触发/零统计",
        offResult is None
        and pipeline._step_results[-1].status == StepStatus.SKIPPED
        and wa.writeAfterConsolidationStats()["runs"] == 0,
        f"result={offResult} stats={wa.writeAfterConsolidationStats()}",
    )

    # 2. 写入同主题记忆 + 真依赖图近重复产物（evidence 均存活）
    graph = get_dependency_graph_safe()
    with manager.request_scope(neuser_id=scope[1], user_id=scope[2]):
        m1 = manager.remember(
            "项目约定发布前需要完成预发布检查并记录验证结果", memory_type="episodic",
        )
        m2 = manager.remember(
            "项目约定发布前需要完成预发布检查并同步更新台账", memory_type="episodic",
        )
        for obsId, pattern, evidence in (
            ("core_schema:hs26:1", NEAR_A, [m1]),
            ("core_schema:hs26:2", NEAR_B, [m2]),
        ):
            meta = contractObservationMetadata({
                "pattern": pattern,
                "evidence": list(evidence),
                "scope": list(scope[:3]),
                "induced_at": "2026-12-20T08:00:00+00:00",
                "name": f"HS26-{obsId}",
            }, scope=scope)
            graph.add_entity(EntityNode(
                id=obsId,
                name=f"HS26-{obsId}",
                entity_type="core_schema",
                agent_id=scope[0], neuser_id=scope[1], user_id=scope[2], chat_scope=scope[3],
                metadata=meta,
            ))

    # 3. 开开关 + 每 3 轮：真 post_chat 写后步骤连跑 3 轮，第 3 轮触发一次批窗
    os.environ["NEUROVA_MEMORY_WRITE_AFTER_CONSOLIDATION"] = "1"
    os.environ["NEUROVA_MEMORY_WRITE_AFTER_EVERY_N"] = "3"
    os.environ["NEUROVA_MEMORY_WRITE_AFTER_COOLDOWN_S"] = "0"
    os.environ["NEUROVA_MEMORY_WRITE_AFTER_MAX_RUNS_PER_HOUR"] = "10"
    results = []
    with manager.request_scope(neuser_id=scope[1], user_id=scope[2]):
        for turn in range(3):
            pipeline._step_results_store = []
            outcome = asyncio.run(pipeline._step_write_after_consolidation(
                {}, f"sess-{turn}",
            ))
            results.append(outcome)
        hit = sa.lookupStandingAnswer(manager, "项目约定发布前需要完成预发布检查")
    stats = wa.writeAfterConsolidationStats()
    check(
        "N=3 轮前两轮不触发、第 3 轮触发一次批窗",
        results[0].get("triggered") is False and results[1].get("triggered") is False
        and results[2].get("triggered") is True
        and stats["triggers"] == 1 and stats["runs"] == 1,
        f"results={[r.get('triggered') for r in results]} stats={stats}",
    )
    check(
        "批窗真产出：常驻答案刷新 + 近重复产物合并 + 源存活统计",
        stats["standingRefreshed"] >= 1
        and stats["reconcileMerged"] >= 1
        and stats["sourcesAlive"] > 0
        and stats["sourcesChecked"] >= stats["sourcesAlive"],
        str(stats),
    )
    check(
        "常驻答案可由自然问句命中",
        hit is not None and "预发布检查" in str(hit.get("answer") or ""),
        str(hit),
    )
    loser = graph.get_entity("core_schema:hs26:2", scope=scope)
    check(
        "近重复产物被合并（supersededBy 指回存活方）",
        loser is not None and bool((loser.metadata or {}).get("supersededBy")),
        str((loser.metadata if loser else {}).get("supersededBy")),
    )
    stOps, bodyOps = http(
        "GET", f"{BASE}/api/v1/memory/operations?{params}", token,
    )
    opsEntries = ((bodyOps.get("data") or {}).get("entries")) or []
    consolidateEntries = [
        entry for entry in opsEntries
        if entry.get("operation") == "consolidate"
        and str(entry.get("outcome")) == "ok"
        and "write_after" in str(entry.get("reason") or "")
    ]
    check(
        "真 HTTP operations 读面可见写后 consolidate/ok 条目",
        stOps == 200 and bool(consolidateEntries),
        f"st={stOps} entries={[(e.get('operation'), e.get('outcome'), e.get('reason')) for e in opsEntries[:5]]}",
    )

    # 4. 冷却门：开冷却后紧邻轮次不重复触发
    wa.resetWriteAfterConsolidationState()
    os.environ["NEUROVA_MEMORY_WRITE_AFTER_EVERY_N"] = "1"
    os.environ["NEUROVA_MEMORY_WRITE_AFTER_COOLDOWN_S"] = "60"
    with manager.request_scope(neuser_id=scope[1], user_id=scope[2]):
        firstCool = wa.noteWriteAfterTurn(manager, scope, now=time.time())
        secondCool = wa.noteWriteAfterTurn(manager, scope, now=time.time() + 1)
    check(
        "冷却门生效：第二次不重复触发并计 skippedCooldown",
        firstCool.get("triggered") is True
        and secondCool.get("triggered") is False
        and secondCool.get("skipped") == "cooldown"
        and wa.writeAfterConsolidationStats()["skippedCooldown"] == 1,
        f"first={firstCool.get('triggered')} second={secondCool} stats={wa.writeAfterConsolidationStats()}",
    )
finally:
    try:
        server.should_exit = True
    except Exception:  # noqa: BLE001
        pass
    thread.join(timeout=10)

print(f"\n{'ALL PASS' if not failures else 'FAILED: ' + ', '.join(failures)}")
sys.exit(1 if failures else 0)
