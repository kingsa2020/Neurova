# -*- coding: utf-8 -*-
"""HS-13 合并复核队列持久化与作用域化 live-verify：真 create_app()+uvicorn+真 HTTP/DB。

验证（隔离端口 9554 + 隔离数据根，不碰生产）：
1. 启动路由全量装载、启动 ERROR 日志 0，且主记忆 DB 完成 v15 迁移含 merge_review_queue 表；
2. 触发高方差合并进入复核队列 → 新建 SleepConsolidation 实例（模拟重启）直接可读，
   且旧内存队列 _merge_review_queue 已彻底退役；
3. 真 HTTP GET /api/v1/sleep/{agent_id}/merge-reviews：alice 可见 1 条 pending，
   bob 跨用户不可见（[]），非法 chat_scope 返回 422；
4. Q1 租约语义：worker-1 认领（retry_count=1）→ 有效期内 worker-2 抢占失败 →
   过期后 worker-2 接管恢复（retry_count=2）→ worker-2 释放租约；
5. 真 HTTP POST /api/v1/sleep/{agent_id}/merge-reviews/{review_id}/resolve：
   bob 跨作用域 404 → alice resolve 200（resolved + decided_by + decided_at）→
   alice 重复同决议幂等 200 且 decided_at 不变 → 冲突决议 409；
6. 再次新建 SleepConsolidation 实例回读 DB，确认 resolved 状态跨重启保留。

跑法：.venv/Scripts/python.exe scripts/diagnostics/_live_verify_hs13_merge_queue.py
"""
from __future__ import annotations

import sys
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


import json
import logging
import os
import sqlite3
import sys
import threading
import time
import urllib.error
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

DATA_ROOT = isolatedDataRoot("neurovaLiveMergeQueue")
os.environ.setdefault(
    "NEUROVA_JWT_SECRET_KEY", "live_verify_hs13_secret_0123456789"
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


def http(method: str, url: str, token: str, body=None, timeout: int = 120):
    req = urllib.request.Request(url, method=method)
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
from neurova.cognitive_layers.memory_layer.sleep import (  # noqa: E402
    MemoryRecord,
    SleepConsolidation,
)

app = create_app()
import uvicorn  # noqa: E402

PORT = 9554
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
sleep_mgr = getattr(agent, "sleep_consolidation", None) or getattr(agent, "sleep_manager", None)
check("启动路由全量装载", not registrationFailures(), str(registrationFailures()))
check("启动 ERROR 日志为 0", not startupErrors, "\n".join(startupErrors[:5]))
check("agent memory_manager 与 sleep_consolidation 就绪", manager is not None and sleep_mgr is not None)
check("旧进程内存队列 _merge_review_queue 已退役", not hasattr(sleep_mgr, "_merge_review_queue"))

conn = sqlite3.connect(manager._persist_db_path)
try:
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    ver = conn.execute("PRAGMA user_version").fetchone()[0]
finally:
    conn.close()
check("主记忆库完成 v15 迁移含 merge_review_queue 表", "merge_review_queue" in tables and ver >= 15, f"ver={ver}")

tokenAlice = create_access_token({
    "sub": "alice", "user_id": "alice", "neuser_id": "1", "tenant_id": "1",
    "username": "alice", "role": "admin",
})
tokenBob = create_access_token({
    "sub": "bob", "user_id": "bob", "neuser_id": "2", "tenant_id": "2",
    "username": "bob", "role": "admin",
})

try:
    # 1. 高方差合并入 DB 队列（alice 作用域）
    aliceScope = (agent_id, "1", "alice", "direct")
    rec1 = MemoryRecord(
        id="m-hs13-a", content="发布前需要执行数据库备份",
        embedding=[1.0, 0.0, 0.0, 0.0], categories=["conversation"],
        temperature=0.0, importance=60.0, recall_count=2,
        agent_id=agent_id, neuser_id="1", user_id="alice",
        metadata={"chat_scope": "direct"},
    )
    rec2 = MemoryRecord(
        id="m-hs13-b", content="发布前需要执行数据库备份，并验证回滚脚本",
        embedding=[1.0, 0.0, 0.0, 0.0], categories=["conversation"],
        temperature=40.0, importance=80.0, recall_count=5,
        agent_id=agent_id, neuser_id="1", user_id="alice",
        metadata={"chat_scope": "direct"},
    )
    sleep_mgr.consolidate([rec1, rec2])

    # 模拟重启：新建独立 SleepConsolidation 实例读同一份 DB
    restarted = SleepConsolidation(memory_manager=manager, archive_threshold=30.0)
    persisted = restarted.getMergeReviewQueue(scope=aliceScope, status="pending")
    check(
        "高方差合并落 DB 且重启新实例立即可读",
        len(persisted) == 1 and persisted[0]["merge_id"] == "merged_m-hs13-a_2",
        str(persisted),
    )
    reviewId = persisted[0]["review_id"] if persisted else ""

    # 2. HTTP GET 作用域隔离 + 非法 chat_scope 422
    stA, listA = http("GET", f"{BASE}/api/v1/sleep/{agent_id}/merge-reviews", tokenAlice)
    stB, listB = http("GET", f"{BASE}/api/v1/sleep/{agent_id}/merge-reviews", tokenBob)
    stBad, _ = http("GET", f"{BASE}/api/v1/sleep/{agent_id}/merge-reviews?chat_scope=bad_scope", tokenAlice)
    check(
        "HTTP GET merge-reviews 按 alice 作用域返回 1 条且 bob 不可见",
        stA == 200 and stB == 200
        and [r["review_id"] for r in listA] == [reviewId]
        and listB == [],
        f"listA={listA} listB={listB}",
    )
    check("HTTP 非法 chat_scope 返回 422", stBad == 422, f"status={stBad}")

    # 3. Q1 租约语义：claim / 互斥 / 过期恢复 / release
    t0 = time.time()
    c1 = restarted.claimMergeReview(reviewId, scope=aliceScope, lease_owner="worker-1", lease_ttl_seconds=60.0, now=t0)
    c2Blocked = restarted.claimMergeReview(reviewId, scope=aliceScope, lease_owner="worker-2", lease_ttl_seconds=60.0, now=t0 + 10.0)
    c2Recovered = restarted.claimMergeReview(reviewId, scope=aliceScope, lease_owner="worker-2", lease_ttl_seconds=60.0, now=t0 + 70.0)
    released = restarted.releaseMergeReviewLease(reviewId, scope=aliceScope, lease_owner="worker-2")
    check(
        "Q1 租约：认领/互斥/过期接管恢复/主动释放全部成立",
        c1 is not None and c1["lease_owner"] == "worker-1" and c1["retry_count"] == 1
        and c2Blocked is None
        and c2Recovered is not None and c2Recovered["lease_owner"] == "worker-2" and c2Recovered["retry_count"] == 2
        and released is True,
        f"c1={c1} c2Blocked={c2Blocked} c2Recovered={c2Recovered} released={released}",
    )

    # 4. HTTP POST resolve：bob 跨作用域 404 → alice resolve 200 → 幂等同 decided_at → 冲突 409
    stBobRes, _ = http(
        "POST", f"{BASE}/api/v1/sleep/{agent_id}/merge-reviews/{reviewId}/resolve",
        tokenBob, {"resolution": "accepted"},
    )
    stOk1, res1 = http(
        "POST", f"{BASE}/api/v1/sleep/{agent_id}/merge-reviews/{reviewId}/resolve",
        tokenAlice, {"resolution": "accepted"},
    )
    stOk2, res2 = http(
        "POST", f"{BASE}/api/v1/sleep/{agent_id}/merge-reviews/{reviewId}/resolve",
        tokenAlice, {"resolution": "accepted"},
    )
    stConf, _ = http(
        "POST", f"{BASE}/api/v1/sleep/{agent_id}/merge-reviews/{reviewId}/resolve",
        tokenAlice, {"resolution": "rejected"},
    )
    check(
        "HTTP resolve 跨作用域 404、幂等 200（decided_at 一致）、冲突 409",
        stBobRes == 404
        and stOk1 == 200 and res1.get("status") == "resolved" and res1.get("decided_by") == "alice"
        and stOk2 == 200 and res2.get("decided_at") == res1.get("decided_at")
        and stConf == 409,
        f"bob={stBobRes} ok1={res1} ok2={res2} conf={stConf}",
    )

    # 5. 再次重启新实例：确认 resolved 持久落盘且 pending 清零
    restarted2 = SleepConsolidation(memory_manager=manager, archive_threshold=30.0)
    check(
        "再次重启新实例后 pending 为空、resolved 保留 1 条",
        restarted2.getMergeReviewQueue(scope=aliceScope, status="pending") == []
        and len(restarted2.getMergeReviewQueue(scope=aliceScope, status="resolved")) == 1,
    )
finally:
    server.should_exit = True
    thread.join(timeout=10)

if failures:
    print(f"\nFAILED {len(failures)} checks: {failures}")
    sys.exit(1)
print("\nHS-13 LIVE-VERIFY ALL PASS")
