# -*- coding: utf-8 -*-
"""HS-12 时间解析扩展与 queryDate 有界乘性 boost live-verify：真 create_app()+uvicorn+真 HTTP/召回链。

验证（隔离端口 9556 + 隔离数据根，不碰生产）：
1. 启动路由全量装载、启动 ERROR 日志 0；
2. Alice 真 HTTP 写入两条记忆并设置不同 occurred_at（上周 2026-11-25 / 旧记录 2026-06-05）；
3. 真 HTTP GET /api/v1/memory：
   - query_date=2026-11-25 时排序命中上周记忆；
   - query_date=2026-06-06 时排序切换至 6 月记忆；
   - 非法 query_date=bad-date 返回 422；
4. 真实 NeurovaRecallEngine.recall 带时间词「上周」+ query_date=2026-11-30：
   - last_trace["temporal_query"] 含解析窗 2026-11-23..2026-11-29、boost_max=1.2、boosted_count>=1；
   - 带日期与不带日期排序差异可测（timed_top != plain_top）；
   - 持久 RecallTraceStore 读回同窗与 boost 值；
   - NEUROVA_MEMORY_DATE_BOOST=off 回退：enabled=False、boosted_count=0、无 date_boost；
5. D7 temporal cases（≥4）全通过；
6. Bob 跨用户真 HTTP 不可见 Alice 记忆且无串扰。

跑法：.venv/Scripts/python.exe scripts/diagnostics/_live_verify_hs12_temporal.py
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

from tests.manual._liveVerifyIsolation import isolatedDataRoot  # noqa: E402

DATA_ROOT = isolatedDataRoot("neurovaLiveTemporal")
os.environ.setdefault(
    "NEUROVA_JWT_SECRET_KEY", "live_verify_hs12_secret_0123456789"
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
    safeUrl = urllib.parse.quote(url, safe=":/?&=%")
    req = urllib.request.Request(safeUrl, method=method)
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
from neurova.benchmark.recall_quality import evaluate_temporal_cases  # noqa: E402
from neurova.cognitive_layers.memory_layer.neurova_recall import (  # noqa: E402
    NeurovaRecallEngine,
    RecallChannel,
)
from neurova.cognitive_layers.memory_layer.recall_trace_store import (  # noqa: E402
    getRecallTraceStore,
)

app = create_app()
import uvicorn  # noqa: E402

PORT = 9556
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
check("启动路由全量装载", not registrationFailures(), str(registrationFailures()))
check("启动 ERROR 日志为 0", not startupErrors, "\n".join(startupErrors[:5]))
check("agent memory_manager 就绪", manager is not None)

tokenAlice = create_access_token({
    "sub": "alice", "user_id": "alice", "neuser_id": "1", "tenant_id": "1",
    "username": "alice", "role": "admin",
})
tokenBob = create_access_token({
    "sub": "bob", "user_id": "bob", "neuser_id": "2", "tenant_id": "2",
    "username": "bob", "role": "user",
})

try:
    # 1. Alice 真 HTTP 写入两条相关记忆并设不同 occurred_at
    st1, r1 = http(
        "POST", f"{BASE}/api/v1/memory", tokenAlice,
        {"content": "线上发布审批意见：确定为张三终审并补充复核说明", "category": "general", "agent_id": agent_id},
    )
    st2, r2 = http(
        "POST", f"{BASE}/api/v1/memory", tokenAlice,
        {"content": "线上发布审批意见：确定李四终审", "category": "general", "agent_id": agent_id},
    )
    check("Alice 真 HTTP 写入两条记忆成功", st1 in (200, 201) and st2 in (200, 201), f"st1={st1} st2={st2}")
    id1 = str((r1.get("data") or {}).get("memory_id") or r1.get("memory_id") or "")
    id2 = str((r2.get("data") or {}).get("memory_id") or r2.get("memory_id") or "")
    mem1 = manager._memories[id1]
    mem2 = manager._memories[id2]
    mem1.occurred_at = datetime(2026, 11, 25, 10, 0, tzinfo=timezone.utc)
    mem1.temperature = 42.0
    mem2.occurred_at = datetime(2026, 6, 5, 10, 0, tzinfo=timezone.utc)
    mem2.temperature = 70.0
    manager._persist_memory(mem1)
    manager._persist_memory(mem2)

    # 2. 真 HTTP GET /api/v1/memory?query_date=...：带日期驱动排序切换 + 非法串 422
    stNearNov, bodyNov = http(
        "GET", f"{BASE}/api/v1/memory?query=线上发布审批意见&query_date=2026-11-25&limit=5", tokenAlice
    )
    stNearJun, bodyJun = http(
        "GET", f"{BASE}/api/v1/memory?query=线上发布审批意见&query_date=2026-06-06&limit=5", tokenAlice
    )
    stBad, _ = http(
        "GET", f"{BASE}/api/v1/memory?query=审批意见&query_date=bad-date", tokenAlice
    )
    topNov = ((bodyNov.get("data") or {}).get("memories") or [{}])[0].get("id")
    topJun = ((bodyJun.get("data") or {}).get("memories") or [{}])[0].get("id")
    check(
        "真 HTTP GET /api/v1/memory 带 query_date 排序切换有效（11月→id1，6月→id2）",
        stNearNov == 200 and stNearJun == 200 and topNov == id1 and topJun == id2,
        f"topNov={topNov} id1={id1} topJun={topJun} id2={id2} bodyNov={bodyNov.get('data')} bodyJun={bodyJun.get('data')}",
    )
    check("真 HTTP GET /api/v1/memory 非法 query_date 返回 422", stBad == 422, f"stBad={stBad}")

    # 3. 真 NeurovaRecallEngine.recall 带时间词「上周」+ query_date=2026-11-30
    engine = NeurovaRecallEngine(memory_manager=manager, use_plugins=False)
    with manager.request_scope(neuser_id="1", user_id="alice"):
        timed = engine.recall(
            "上周的线上发布审批意见", limit=5,
            channels=[RecallChannel.TEXT, RecallChannel.TEMPORAL],
            query_date="2026-11-30",
        )
        plain = engine.recall(
            "线上发布审批意见", limit=5, channels=[RecallChannel.TEXT],
        )
    timedTop = timed.recalled_memories[0].memory_id if timed.recalled_memories else None
    plainTop = plain.recalled_memories[0].memory_id if plain.recalled_memories else None
    tq = (timed.metadata.get("trace") or {}).get("temporal_query") or {}
    check(
        "真实 recall 带时间词解析窗 2026-11-23..2026-11-29 且 trace 记 boost_max=1.2",
        str(tq.get("window_start", "")).startswith("2026-11-23")
        and str(tq.get("window_end", "")).startswith("2026-11-29")
        and tq.get("boost_max") == 1.2
        and tq.get("boosted_count", 0) >= 1,
        str(tq),
    )
    check(
        "带日期与不带日期排序差异可测（timed_top != plain_top）",
        timedTop == id1 and plainTop == id2 and timedTop != plainTop,
        f"timedTop={timedTop} plainTop={plainTop}",
    )
    # 持久 trace 读回
    traceId = timed.metadata.get("trace_id")
    persisted = getRecallTraceStore().get(traceId, scope=(agent_id, "1", "alice", "direct")) if traceId else None
    persistedTq = ((persisted or {}).get("payload") or {}).get("trace", {}).get("temporal_query") or {}
    check(
        "持久 RecallTraceStore 读回同解析窗与 boost 值",
        persisted is not None and persistedTq.get("window_start") == tq.get("window_start"),
        f"persistedTq={persistedTq}",
    )

    # 4. 开关 NEUROVA_MEMORY_DATE_BOOST=off 回退
    os.environ["NEUROVA_MEMORY_DATE_BOOST"] = "off"
    with manager.request_scope(neuser_id="1", user_id="alice"):
        offRes = engine.recall(
            "上周的线上发布审批意见", limit=5,
            channels=[RecallChannel.TEXT, RecallChannel.TEMPORAL],
            query_date="2026-11-30",
        )
    offTq = (offRes.metadata.get("trace") or {}).get("temporal_query") or {}
    check(
        "开关 NEUROVA_MEMORY_DATE_BOOST=off 回退旧行为（enabled=False / boost=0）",
        offTq.get("enabled") is False and offTq.get("boosted_count") == 0
        and all("date_boost" not in (m.metadata or {}) for m in offRes.recalled_memories),
        str(offTq),
    )
    os.environ.pop("NEUROVA_MEMORY_DATE_BOOST", None)

    # 5. D7 temporal cases 全套通过
    d7 = evaluate_temporal_cases(str(Path(DATA_ROOT) / "d7_temporal_verify"))
    check(
        "D7 temporal cases（≥4）全部通过",
        d7["total"] >= 4 and d7["passed"] == d7["total"],
        str(d7),
    )

    # 6. Bob 跨用户隔离
    stBob, bobBody = http("GET", f"{BASE}/api/v1/memory?query=上线发布审批意见&limit=5", tokenBob)
    bobRows = (bobBody.get("data") or {}).get("memories") or []
    bobIds = {str(item.get("id") or "") for item in bobRows if isinstance(item, dict)}
    check(
        "Bob 跨用户真 HTTP 不可见/不可读 Alice 记忆",
        stBob in (200, 403) and id1 not in bobIds and id2 not in bobIds,
        f"stBob={stBob} bobIds={bobIds}",
    )
finally:
    os.environ.pop("NEUROVA_MEMORY_DATE_BOOST", None)
    server.should_exit = True
    thread.join(timeout=10)

if failures:
    print(f"\nFAILED {len(failures)} checks: {failures}")
    sys.exit(1)
print("\nHS-12 LIVE-VERIFY ALL PASS")
