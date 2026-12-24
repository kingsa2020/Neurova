# -*- coding: utf-8 -*-
"""HS-04 召回过滤 live-verify：真 create_app() + uvicorn + 真 HTTP 检索。

验证（隔离端口/数据根，不碰生产）：
1. 启动路由全量装载、ERROR 日志 0；
2. HTTP 写入带 tags 的 alice 记忆（work+urgent / work / personal）；
3. 真 HTTP /api/v1/enhanced-memory-search/search：
   - tags_any=work 只回 work 标签行；
   - tags_all=work+urgent 只回同时具备两标签行；
   - tags_exclude=urgent 排除 urgent 行；
   - tags_any + tags_exclude 组合生效；
   - min_score 高于最高分 → 结果为空且 trace 记 min_score_filter；
   - 非法 filters（tags_any 非列表 / 未知键 / 负 min_score / 字符串 min_score）→ 4xx；
4. 跨用户：bob 搜不到 alice 带 work 标签的记忆。

跑法：.venv/Scripts/python.exe scripts/diagnostics/_live_verify_hs04_recall_filters.py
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

DATA_ROOT = isolatedDataRoot("neurovaLiveRecallFilters")
os.environ.setdefault(
    "NEUROVA_JWT_SECRET_KEY", "live_verify_hs04_secret_0123456789"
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

PORT = 9545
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

print("\n[1] HTTP 写入带 tags 的记忆")
items = [
    ("过滤验证方案甲 过滤验证", ["work", "urgent"]),
    ("过滤验证方案乙 过滤验证", ["work"]),
    ("过滤验证方案丙 过滤验证", ["personal"]),
]
ids = {}
for content, tags in items:
    status, body = http(
        "POST", f"{BASE}/api/v1/memory?agent_id={agent_id}", ALICE,
        {"content": content, "metadata": {"tags": tags}, "auto_classify": False},
    )
    mid = ((body or {}).get("data") or {}).get("memory_id") if status == 200 else None
    if mid:
        ids[tags[0] if tags[0] != "work" or len(tags) == 1 else "work+urgent"] = mid
check("写入 3 条带 tags 记忆", len(ids) == 3, f"{status} {str(body)[:200]}")
urgent_id = ids.get("work+urgent")
work_id = ids.get("work")
personal_id = ids.get("personal")
check("三条记忆 id 均获得", all((urgent_id, work_id, personal_id)),
      f"urgent={urgent_id} work={work_id} personal={personal_id}")

SEARCH_URL = f"{BASE}/api/v1/enhanced-memory-search/search"
QUERY = "过滤验证"


def search(token: str, **extra):
    payload = {"query": QUERY, "top_k": 10, "chat_scope": "direct"}
    if "filters" in extra:
        payload["filters"] = extra.pop("filters")
    payload.update(extra)
    return http("POST", SEARCH_URL, token, payload)


def result_ids(body):
    data = (body or {}).get("data") or {}
    return {r.get("memory_id") for r in (data.get("results") or [])}


print("\n[2] tags 过滤（any/all/exclude/组合）")
status, body = search(ALICE)
allIds = result_ids(body)
check("无过滤基线 200 且命中 ≥2 条", status == 200 and len(allIds) >= 2, f"{status} {allIds}")

status, body = search(ALICE, filters={"tags_any": ["work"]})
got = result_ids(body)
check("tags_any=work 只回 work 行（含甲/乙，不含丙）",
      status == 200 and bool(got) and got <= {urgent_id, work_id} and personal_id not in got,
      f"{status} got={got} work_ids={(urgent_id, work_id)} personal={personal_id}")

status, body = search(ALICE, filters={"tags_all": ["work", "urgent"]})
data = (body or {}).get("data") or {}
res = data.get("results") or []
check("tags_all=work+urgent 仅 1 条且为 urgent 行",
      status == 200 and len(res) == 1 and res[0].get("memory_id") == urgent_id,
      f"{status} {res} urgent={urgent_id}")

status, body = search(ALICE, filters={"tags_exclude": ["urgent"]})
exIds = result_ids(body)
check("tags_exclude=urgent 排除该行",
      status == 200 and urgent_id and urgent_id not in exIds,
      f"{status} {exIds} urgent={urgent_id}")

status, body = search(ALICE, filters={"tags_any": ["work"], "tags_exclude": ["urgent"]})
combIds = result_ids(body)
check("组合过滤：work 且非 urgent → 仅 work 行",
      status == 200 and combIds == {work_id},
      f"{status} {combIds} work={work_id}")

print("\n[3] minScore 过滤与 trace")
unfiltered = (search(ALICE)[1].get("data") or {})
scores = [float(r.get("score") or 0.0) for r in (unfiltered.get("results") or [])]
check("基线结果有分", bool(scores), str(scores))
if scores:
    threshold = max(scores) + 0.5
    status, body = search(ALICE, filters={"min_score": threshold})
    data = (body or {}).get("data") or {}
    trace = data.get("trace") or {}
    msf = trace.get("min_score_filter") or {}
    check("min_score 高于最高分 → 结果为空且 trace 记 before/after",
          status == 200 and not (data.get("results") or [])
          and msf.get("before") == len(scores) and msf.get("after") == 0,
          f"{status} msf={msf} results={len(data.get('results') or [])}")

status, body = search(ALICE, filters={"tags_any": ["work"]})
trace = ((body or {}).get("data") or {}).get("trace") or {}
check("tag 过滤 trace 记 before/after",
      bool((trace.get("tag_filter") or {}).get("before"))
      and (trace.get("tag_filter") or {}).get("after") is not None,
      str(trace.get("tag_filter")))

print("\n[4] 非法 filters 4xx 与跨用户隔离")
for bad in (
    {"tags_any": "work"},
    {"bogus": 1},
    {"min_score": -1},
    {"min_score": "0.5"},
):
    status, body = search(ALICE, filters=bad)
    check(f"非法 filters {bad} → 4xx", 400 <= status < 500, f"{status} {str(body)[:160]}")

status, body = search(BOB, filters={"tags_any": ["work"]})
check("跨用户：bob 搜不到 alice 记忆", status == 200 and not (body or {}).get("data", {}).get("results"),
      f"{status} {str((body or {}).get('data'))[:200]}")

print("\n" + ("live-verify 全过" if not failures else f"live-verify FAIL: {failures}"))
if failures:
    sys.exit(1)
