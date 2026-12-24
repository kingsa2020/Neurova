# -*- coding: utf-8 -*-
"""HS-02 检索预算打包与源块展开 live-verify：真 create_app() + uvicorn + 真 HTTP 检索。

验证：
1. 启动路由全量装载、ERROR 日志 0；
2. HTTP 写入带邻接上下文（metadata.context_before/after）的若干记忆；
3. 真 HTTP POST /api/v1/enhanced-memory-search/search：
   - 缺省调用：结果不含 context_before/after 键、响应无 budget 键（行为不变）；
   - include_context=true：结果展开邻接上下文并封顶 300 字符；
   - token_budget=50（小于 top1 自身）：top1 必回、后续跳过、budget 摘要如实；
   - token_budget=100000：全部装入、skipped 为空；
   - token_budget=0：请求边界 422 拒绝；
4. 跨用户：bob 搜不到 alice 的记忆（作用域隔离）。

隔离：isolatedDataRoot + 127.0.0.1:9543 + 真 JWT，不触碰生产数据/服务。
跑法：.venv/Scripts/python.exe scripts/diagnostics/_live_verify_hs02_budget_packing.py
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

DATA_ROOT = isolatedDataRoot("neurovaLivePacking")
os.environ.setdefault(
    "NEUROVA_JWT_SECRET_KEY", "live_verify_hs02_secret_0123456789"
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

PORT = 9543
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
engine = getattr(agent, "recall_engine", None) or getattr(
    getattr(agent, "memory_agent", None), "recall_engine", None
)
check("启动路由全量装载", not registrationFailures(), str(registrationFailures()))
check("启动 ERROR 日志为 0", not startupErrors, "\n".join(startupErrors[:5]))
check("recall_engine 已装配", engine is not None)

ALICE = create_access_token(
    data={"sub": "alice", "username": "alice", "role": "admin",
          "neuser_id": "alice", "tenant_id": "default"}
)
BOB = create_access_token(
    data={"sub": "bob", "username": "bob", "role": "user",
          "neuser_id": "bob", "tenant_id": "default"}
)

print("\n[1] HTTP 写入带邻接上下文的记忆（alice 作用域）")
written_ids = []
for idx in range(1, 4):
    status, body = http(
        "POST",
        f"{BASE}/api/v1/memory?agent_id={agent_id}",
        ALICE,
        {
            "content": f"发布窗口校验规则第{idx}条 发布窗口",
            "metadata": {
                "context_before": "前" * 450,
                "context_after": f"后文资料第{idx}条",
                "tags": ["hs02"],
            },
            "auto_classify": False,
        },
    )
    mid = ((body or {}).get("data") or {}).get("memory_id") if status == 200 else None
    if mid:
        written_ids.append(mid)
check("HTTP 写入 3 条带上下文记忆 200", len(written_ids) == 3, f"{status} {str(body)[:200]}")

SEARCH_URL = f"{BASE}/api/v1/enhanced-memory-search/search"
query = "发布窗口校验规则 发布窗口"


def search(token: str, **extra):
    payload = {"query": query, "top_k": 5, "chat_scope": "direct"}
    payload.update(extra)
    return http("POST", SEARCH_URL, token, payload)


print("\n[2] 缺省调用：结果与响应不凭空多键")
status, body = search(ALICE)
data = (body or {}).get("data") or {}
results = data.get("results") or []
check("缺省 HTTP 搜索 200 且命中记忆", status == 200 and len(results) >= 2, f"{status} {str(body)[:240]}")
check("缺省响应无 budget/include_context 键",
      "budget" not in data and "include_context" not in data, str(list(data.keys())))
check("缺省结果不含 context_before/context_after 键",
      all("context_before" not in r and "context_after" not in r for r in results),
      str(results[:1])[:200])

print("\n[3] include_context=true：邻接上下文展开并封顶 300 字符")
status, body = search(ALICE, include_context=True)
data = (body or {}).get("data") or {}
results = data.get("results") or []
with_ctx = [r for r in results if r.get("context_before")]
check("include_context 搜索结果 200", status == 200 and bool(results), f"{status} {str(body)[:200]}")
check("include_context 响应显式标记", data.get("include_context") is True, str(data.get("include_context")))
check("context_before 展开并封顶 300 字符（源 450）",
      bool(with_ctx) and len(with_ctx[0]["context_before"]) == 300
      and with_ctx[0]["context_before"] == "前" * 300,
      str(with_ctx[:1])[:200])
check("context_after 展开",
      bool(with_ctx) and str(with_ctx[0].get("context_after") or "").startswith("后文资料"),
      str(with_ctx[:1])[:200])

print("\n[4] token_budget：top1 必回、装不下跳过继续、摘要如实")
status, body = search(ALICE, include_context=True, token_budget=50)
data = (body or {}).get("data") or {}
results = data.get("results") or []
budget = data.get("budget") or {}
check("预算 50 搜索 200", status == 200 and len(results) >= 1, f"{status} {str(body)[:200]}")
check("预算 50：top1 必回（结果恰 1 条）", len(results) == 1 and results[0].get("memory_id") in written_ids,
      str([r.get("memory_id") for r in results]))
check("预算 50：top1 自身超预算仍保留（usedTokens>50）且 skipped 非空",
      int(budget.get("usedTokens") or 0) > 50 and bool(budget.get("skipped")),
      str(budget))

status, body = search(ALICE, token_budget=100000)
data = (body or {}).get("data") or {}
results = data.get("results") or []
budget = data.get("budget") or {}
check("预算 100000：全部装入且 skipped 为空",
      status == 200 and len(results) >= 2
      and int(budget.get("budgetTokens") or 0) == 100000
      and not budget.get("skipped")
      and len(budget.get("packed") or []) == len(results),
      f"results={len(results)} budget={budget}")

print("\n[5] 非法预算 4xx 与跨用户隔离")
status, body = search(ALICE, token_budget=0)
check("token_budget=0 请求边界 4xx", 400 <= status < 500, f"{status} {str(body)[:160]}")

status, body = search(BOB)
data = (body or {}).get("data") or {}
check("跨用户：bob 搜不到 alice 的记忆",
      status == 200 and not (data.get("results") or []),
      f"{status} total={data.get('total')} {str((data.get('results') or [])[:1])[:160]}")

print("\n" + ("live-verify 全过" if not failures else f"live-verify FAIL: {failures}"))
if failures:
    sys.exit(1)
