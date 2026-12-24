# -*- coding: utf-8 -*-
"""HS-28 `/api/context/build` 降级面 live-verify：真 create_app() + uvicorn + 真 HTTP。

验证（隔离端口/数据根，不碰生产）：
1. 启动路由全量装载、ERROR 日志 0；
2. HTTP 写入 alice 作用域记忆；强制走降级分支（`_get_context_builder -> None`）；
3. POST /api/v1/context/build 与 /build/v2：
   - 200 且注入同作用域记忆正文（用户输入里没有记忆短语）；
   - sources 含 memories；degraded_reason 为空；
4. 跨用户：bob（admin 过属主门）拿不到 alice 的记忆正文；
5. 检索失败注入：degraded_reason 显式带 memory_retrieval_failed 与原因，不静默当无记忆。

跑法：.venv/Scripts/python.exe scripts/diagnostics/_live_verify_hs28_context_degraded.py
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

DATA_ROOT = isolatedDataRoot("neurovaLiveContextDegraded")
os.environ.setdefault(
    "NEUROVA_JWT_SECRET_KEY", "live_verify_hs28_secret_0123456789"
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

PORT = 9544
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

print("\n[1] HTTP 写入 alice 记忆 + 强制降级分支")
status, body = http(
    "POST",
    f"{BASE}/api/v1/memory?agent_id={agent_id}",
    ALICE,
    {"content": "发布窗口约定：每周五上午发布版本", "metadata": {}, "auto_classify": False},
)
check("HTTP 写入记忆 200", status == 200, f"{status} {str(body)[:200]}")

from neurova.api.endpoints import context as contextApi  # noqa: E402

contextApi._get_context_builder = lambda **kwargs: None  # 强制降级分支

for path in ("/api/v1/context/build", "/api/v1/context/build/v2"):
    print(f"\n[2] POST {path}（降级分支，真注入器）")
    status, body = http(
        "POST", f"{BASE}{path}", ALICE,
        {"agent_id": agent_id, "user_input": "发布窗口约定是什么"},
    )
    check(f"{path} 200", status == 200, f"{status} {str(body)[:240]}")
    content = str((body or {}).get("content") or "")
    check(f"{path} 注入同作用域记忆正文", "每周五上午发布版本" in content, content[:240])
    sources = (body or {}).get("sources") or []
    check(f"{path} sources 含 memories", "memories" in sources, str(sources))
    check(f"{path} degraded_reason 为空", (body or {}).get("degraded_reason") in (None, ""),
          str((body or {}).get("degraded_reason")))

print("\n[3] 跨用户隔离：bob 拿不到 alice 记忆")
status, body = http(
    "POST", f"{BASE}/api/v1/context/build/v2", BOB,
    {"agent_id": agent_id, "user_input": "发布窗口约定是什么"},
)
check("bob 请求 200", status == 200, f"{status} {str(body)[:200]}")
check("bob 上下文不含 alice 记忆正文",
      "每周五上午发布版本" not in str((body or {}).get("content") or ""),
      str((body or {}).get("content"))[:200])

print("\n[4] 检索失败显式暴露 degraded_reason")
builder = getattr(agent, "context_builder", None)
injector = getattr(builder, "_unified_injector", None) if builder is not None else None
check("真 Agent 注入器可经 context_builder._unified_injector 解析", injector is not None)
if injector is not None:
    original = injector.retrieve_memories

    def _boom(*args, **kwargs):
        raise RuntimeError("injected retrieval failure")

    injector.retrieve_memories = _boom
    try:
        status, body = http(
            "POST", f"{BASE}/api/v1/context/build/v2", ALICE,
            {"agent_id": agent_id, "user_input": "发布窗口约定是什么"},
        )
    finally:
        injector.retrieve_memories = original
    check("失败注入后仍 200（诚实降级）", status == 200, f"{status} {str(body)[:200]}")
    reason = str((body or {}).get("degraded_reason") or "")
    check("degraded_reason 带 memory_retrieval_failed 与原因",
          "memory_retrieval_failed" in reason and "injected retrieval failure" in reason,
          reason[:240])

print("\n" + ("live-verify 全过" if not failures else f"live-verify FAIL: {failures}"))
if failures:
    sys.exit(1)
