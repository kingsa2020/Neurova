# -*- coding: utf-8 -*-
"""HS-03 持久检索追踪与读面 live-verify：真 create_app() + uvicorn + 真 HTTP。

验证（隔离端口/数据根，不碰生产）：
1. 启动路由全量装载、ERROR 日志 0；
2. HTTP 写记忆 → POST /api/v1/enhanced-memory-search/search（alice）→ 响应带 trace_id；
3. GET /api/v1/memory/recall-traces/{trace_id}（alice）→ 200 契约视图：
   query_hash（16 hex）、final_top、trace 节点；payload 不含 query 原文/记忆正文；
4. GET /api/v1/memory/recall-traces 列表含该 trace；bob 单个 404 / 列表为空；
   非法 chat_scope 422；
5. 落盘持久：新 sqlite 连接可查到该 trace 行；
6. 开关 NEUROVA_RECALL_TRACE_PERSIST=0 时再检索：响应无 trace_id 且不新增行。

跑法：.venv/Scripts/python.exe scripts/diagnostics/_live_verify_hs03_recall_trace.py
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

DATA_ROOT = isolatedDataRoot("neurovaLiveRecallTrace")
os.environ.setdefault(
    "NEUROVA_JWT_SECRET_KEY", "live_verify_hs03_secret_0123456789"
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

app = create_app()
import uvicorn  # noqa: E402

PORT = 9546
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
check("启动路由全量装载", not registrationFailures(), str(registrationFailures()))
check("启动 ERROR 日志为 0", not startupErrors, "\n".join(startupErrors[:5]))
check("agent 已装配", agent is not None)

ALICE = create_access_token(
    data={"sub": "alice", "username": "alice", "role": "admin",
          "neuser_id": "alice", "tenant_id": "default"}
)
BOB = create_access_token(
    data={"sub": "bob", "username": "bob", "role": "admin",
          "neuser_id": "bob", "tenant_id": "default"}
)

print("\n[1] HTTP 写记忆 → 检索 → trace_id")
secretContent = "追踪验证条目：发布窗口检查每周五执行 追踪验证"
status, body = http(
    "POST", f"{BASE}/api/v1/memory?agent_id={agent_id}", ALICE,
    {"content": secretContent, "metadata": {}, "auto_classify": False},
)
memId = ((body or {}).get("data") or {}).get("memory_id") if status == 200 else None
check("HTTP 写入记忆 200", status == 200 and bool(memId), f"{status} {str(body)[:200]}")

status, body = http(
    "POST", f"{BASE}/api/v1/enhanced-memory-search/search", ALICE,
    {"query": "追踪验证", "top_k": 5, "chat_scope": "direct"},
)
data = (body or {}).get("data") or {}
traceId = data.get("trace_id")
check("搜索 200 且响应带 trace_id", status == 200 and bool(traceId), f"{status} {str(body)[:240]}")
check("缺省落 trace 时结果有记忆", bool(data.get("results")), str(data.get("total")))

print("\n[2] GET /api/v1/memory/recall-traces/{trace_id}")
status, body = http(
    "GET",
    f"{BASE}/api/v1/memory/recall-traces/{traceId}?agent_id={agent_id}&chat_scope=direct",
    ALICE,
)
row = (body or {}).get("data") if isinstance(body, dict) else None
check("alice 读单条 trace 200", status == 200 and isinstance(row, dict), f"{status} {str(body)[:240]}")
if isinstance(row, dict):
    payload = row.get("payload") or {}
    dumped = json.dumps(payload, ensure_ascii=False)
    check("trace_id 一致", row.get("trace_id") == traceId, str(row.get("trace_id")))
    check("payload 含 query_hash(16 hex) 与 final_top",
          len(str(payload.get("query_hash") or "")) == 16 and isinstance(payload.get("final_top"), list),
          str(payload)[:240])
    check("payload 含 trace 节点", isinstance(payload.get("trace"), dict), str(payload)[:200])
    check("payload 不存 query 原文", "追踪验证" not in dumped, dumped[:200])
    check("payload 不存记忆正文", "发布窗口检查每周五执行" not in dumped, dumped[:200])
else:
    for name in ("trace_id 一致", "payload 含 query_hash(16 hex) 与 final_top",
                 "payload 含 trace 节点", "payload 不存 query 原文", "payload 不存记忆正文"):
        check(name, False, str(body)[:200])

print("\n[3] 列表 / 跨用户 / 非法作用域")
status, body = http(
    "GET", f"{BASE}/api/v1/memory/recall-traces?agent_id={agent_id}&chat_scope=direct", ALICE,
)
traces = ((body or {}).get("data") or {}).get("traces") or []
check("alice 列表含该 trace", status == 200 and any(t.get("trace_id") == traceId for t in traces),
      f"{status} count={len(traces)}")

statusBob, _ = http(
    "GET",
    f"{BASE}/api/v1/memory/recall-traces/{traceId}?agent_id={agent_id}&chat_scope=direct",
    BOB,
)
check("bob 读单条 404", statusBob == 404, str(statusBob))
statusBobList, bodyBobList = http(
    "GET", f"{BASE}/api/v1/memory/recall-traces?agent_id={agent_id}&chat_scope=direct", BOB,
)
check("bob 列表为空", statusBobList == 200 and not ((bodyBobList or {}).get("data") or {}).get("traces"),
      f"{statusBobList} {str(bodyBobList)[:160]}")
statusBad, _ = http(
    "GET",
    f"{BASE}/api/v1/memory/recall-traces/{traceId}?agent_id={agent_id}&chat_scope=bad-scope",
    ALICE,
)
check("非法 chat_scope 422", statusBad == 422, str(statusBad))

print("\n[4] 持久落盘 + 开关关闭")
from neurova.cognitive_layers.memory_layer.recall_trace_store import getRecallTraceStore  # noqa: E402

storePath = getRecallTraceStore().path
conn = sqlite3.connect(storePath)
try:
    cnt = conn.execute(
        "SELECT COUNT(*) FROM recall_traces WHERE trace_id=?", (traceId,),
    ).fetchone()[0]
finally:
    conn.close()
check("新连接可查到该 trace 行（持久）", cnt == 1, f"path={storePath} cnt={cnt}")

os.environ["NEUROVA_RECALL_TRACE_PERSIST"] = "0"
try:
    status, body = http(
        "POST", f"{BASE}/api/v1/enhanced-memory-search/search", ALICE,
        {"query": "追踪验证", "top_k": 5, "chat_scope": "direct"},
    )
finally:
    os.environ.pop("NEUROVA_RECALL_TRACE_PERSIST", None)
dataOff = (body or {}).get("data") or {}
check("开关关闭：搜索 200 且无 trace_id", status == 200 and "trace_id" not in dataOff,
      f"{status} trace_id={dataOff.get('trace_id')}")
conn = sqlite3.connect(storePath)
try:
    total = conn.execute("SELECT COUNT(*) FROM recall_traces").fetchone()[0]
finally:
    conn.close()
check("开关关闭：未新增 trace 行", total == 1, f"total={total}")

print("\n" + ("live-verify 全过" if not failures else f"live-verify FAIL: {failures}"))
if failures:
    sys.exit(1)
