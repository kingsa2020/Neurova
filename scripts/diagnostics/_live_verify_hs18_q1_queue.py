# -*- coding: utf-8 -*-
"""HS-18 Q1 队列加固 live-verify：真 create_app()+uvicorn+真 HTTP 队列读面与 /metrics。

验证（隔离端口 9561 + 隔离数据根，不碰生产）：
1. 启动路由全量装载、启动 ERROR 日志 0；
2. 真实 EvolutionJobQueue（进程单例）入队一个带绝对超时的任务 → 领取并超时 →
   达 max_attempts 后 recover_stale 将其 poison 进 DLQ（failed + poison=1 + dlq_reason）；
3. 真 HTTP GET /api/v1/runtime/evolution-queue/stats：dlq >= 1、depth/retries 可读；
4. 真 HTTP GET /api/v1/runtime/evolution-queue/dlq：返回该 job（含 dlq_reason/dlq_at）；
5. 真 HTTP GET /metrics：可见 neurova_evolution_queue_depth / retries / dlq 指标且
   __all__ dlq 值 >= 1；
6. 非法 chat_scope（带 agent_id 查询）返回 422。

跑法：.venv/Scripts/python.exe scripts/diagnostics/_live_verify_hs18_q1_queue.py
"""
from __future__ import annotations

import sys
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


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

DATA_ROOT = isolatedDataRoot("neurovaLiveQ1Queue")
os.environ.setdefault(
    "NEUROVA_JWT_SECRET_KEY", "live_verify_hs18_secret_0123456789"
)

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


def http(method: str, url: str, token: str = "", body=None, timeout: int = 120):
    safeUrl = urllib.parse.quote(url, safe=":/?&=%")
    req = urllib.request.Request(safeUrl, method=method)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Content-Type", "application/json")
    data = json.dumps(body).encode("utf-8") if body is not None else None
    try:
        with urllib.request.urlopen(req, data, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, raw
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


print(f"data_root={DATA_ROOT}")

from neurova.api.app import create_app  # noqa: E402
from neurova.api.auth import create_access_token  # noqa: E402
from neurova.api.endpoints import registrationFailures  # noqa: E402
from neurova.evolution.job_queue import get_evolution_job_queue  # noqa: E402

app = create_app()
import uvicorn  # noqa: E402

PORT = 9561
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

check("启动路由全量装载", not registrationFailures(), str(registrationFailures()))
check("启动 ERROR 日志为 0", not startupErrors, "\n".join(startupErrors[:5]))

token = create_access_token({
    "sub": "alice", "user_id": "alice", "neuser_id": "1", "tenant_id": "1",
    "username": "alice", "role": "admin",
})

try:
    # 1. 入队一个带绝对超时的任务 → 领取并超时 → 连续尝试达 max_attempts → poison 进 DLQ
    queue = get_evolution_job_queue()
    job = queue.enqueue(
        "memory_distill",
        {"live": "hs18"},
        idempotency_key="hs18-live-timeout",
        absolute_timeout_seconds=0.05,
    )
    jobId = str(job["job_id"])
    for _ in range(int(queue.max_attempts) + 1):
        claimed = queue.claim("live-worker")
        if claimed is None:
            break
        time.sleep(0.06)
        queue.recover_stale()
    row = queue.get(jobId)
    check(
        "真队列入队带绝对超时任务并 poison 进 DLQ（failed + poison=1 + dlq_reason）",
        row is not None and row["status"] == "failed"
        and int(row["poison"]) == 1 and "timeout" in str(row["dlq_reason"]),
        str(row),
    )

    # 2. 真 HTTP GET /runtime/evolution-queue/stats
    stStats, rawStats = http("GET", f"{BASE}/api/v1/runtime/evolution-queue/stats", token)
    statsBody = json.loads(rawStats) if rawStats else {}
    check(
        "真 HTTP GET /evolution-queue/stats 可见 dlq>=1 与 depth/retries",
        stStats == 200 and int(statsBody.get("dlq", 0)) >= 1
        and "depth" in statsBody and "retries" in statsBody,
        f"stStats={stStats} body={rawStats[:300]}",
    )

    # 3. 真 HTTP GET /runtime/evolution-queue/dlq
    stDlq, rawDlq = http("GET", f"{BASE}/api/v1/runtime/evolution-queue/dlq", token)
    dlqBody = json.loads(rawDlq) if rawDlq else {}
    items = dlqBody.get("items") or []
    check(
        "真 HTTP GET /evolution-queue/dlq 返回该 poison 作业（含 dlq_reason/dlq_at）",
        stDlq == 200 and any(item.get("id") == jobId and item.get("dlq_reason") for item in items),
        f"stDlq={stDlq} body={rawDlq[:300]}",
    )

    # 4. 真 HTTP GET /metrics 暴露队列指标
    stMetrics, rawMetrics = http("GET", f"{BASE}/metrics")
    check(
        "真 HTTP GET /metrics 暴露 neurova_evolution_queue_depth/retries/dlq 且 __all__ dlq>=1",
        stMetrics == 200
        and "neurova_evolution_queue_depth" in rawMetrics
        and "neurova_evolution_queue_retries" in rawMetrics
        and "neurova_evolution_queue_dlq" in rawMetrics
        and 'neurova_evolution_queue_dlq{kind="__all__"} 1.0' in rawMetrics,
        f"stMetrics={stMetrics} snippet={rawMetrics[-400:]}",
    )

    # 5. 非法 chat_scope 422
    stBad, _ = http(
        "GET", f"{BASE}/api/v1/runtime/evolution-queue/stats?agent_id=default&chat_scope=bad_scope",
        token,
    )
    check("真 HTTP 非法 chat_scope 返回 422", stBad == 422, f"stBad={stBad}")
finally:
    server.should_exit = True
    thread.join(timeout=10)

if failures:
    print(f"\nFAILED {len(failures)} checks: {failures}")
    sys.exit(1)
print("\nHS-18 LIVE-VERIFY ALL PASS")
