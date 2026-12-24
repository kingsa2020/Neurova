# -*- coding: utf-8 -*-
"""HS-16 统一 LLM 调用账本 live-verify：真 create_app()+uvicorn+真 HTTP 读面。

验证（隔离端口 9558 + 隔离数据根，不碰生产）：
1. 启动路由全量装载、启动 ERROR 日志 0，且主记忆库完成 v16 迁移含 llm_request_ledger 表；
2. 经真实记忆调用点（distiller._distillWindow 可控假 LLM + 睡眠归纳 induceSchemaForCluster）
   触发账本记录；
3. Alice 真 HTTP GET /api/v1/memory/llm-ledger 聚合读到记录且无 prompt 原文；
4. Alice 真 HTTP GET /api/v1/memory/llm-ledger/entries 读到 1 条明细且响应绝不含绝密原文；
5. Bob 跨用户真 HTTP 读不到 Alice 的账本记录（0 条）；
6. 开关 NEUROVA_LLM_LEDGER=off 回退：不落库。

跑法：.venv/Scripts/python.exe scripts/diagnostics/_live_verify_hs16_llm_ledger.py
"""
from __future__ import annotations

import sys
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


import asyncio
import json
import logging
import os
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

for _proxy in (
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy",
):
    os.environ.pop(_proxy, None)

from tests.manual._liveVerifyIsolation import isolatedDataRoot  # noqa: E402

DATA_ROOT = isolatedDataRoot("neurovaLiveLlmLedger")
os.environ.setdefault(
    "NEUROVA_JWT_SECRET_KEY", "live_verify_hs16_secret_0123456789"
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
from neurova.cognitive_layers.memory_layer import sleep_induction as si  # noqa: E402
from neurova.cognitive_layers.memory_layer.llm_request_ledger import (  # noqa: E402
    LLM_LEDGER_ENV,
    recordLlmRequest,
)
from neurova.memory import distiller as distMod  # noqa: E402

app = create_app()
import uvicorn  # noqa: E402

PORT = 9558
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

conn = sqlite3.connect(manager._persist_db_path)
try:
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    ver = conn.execute("PRAGMA user_version").fetchone()[0]
finally:
    conn.close()
check("主记忆库完成 v16 迁移含 llm_request_ledger 表", "llm_request_ledger" in tables and ver >= 16, f"ver={ver}")

tokenAlice = create_access_token({
    "sub": "alice", "user_id": "alice", "neuser_id": "tenant-1", "tenant_id": "tenant-1",
    "username": "alice", "role": "admin",
})
tokenBob = create_access_token({
    "sub": "bob", "user_id": "bob", "neuser_id": "tenant-2", "tenant_id": "tenant-2",
    "username": "bob", "role": "user",
})

SECRET_PROMPT_TEXT = "绝密测试提示词_LIVE_HS16_NEVER_LEAK_7731"

try:
    # 1. 经真实记忆调用点触发 2 条账本记录（alice 作用域）
    scopeAlice = (agent_id, "tenant-1", "alice", "direct")

    async def fakeChat(messages, **kwargs):
        return {
            "success": True,
            "response": {
                "content": json.dumps([{"content": "发布前需要直属上级和财务双签确认", "importance": 0.7, "category": "fact"}]),
                "usage": {"prompt_tokens": 55, "completion_tokens": 22},
            },
        }

    fakeAgent = SimpleNamespace(
        agent_id=agent_id,
        config=SimpleNamespace(agent_id=agent_id, user_id="alice", neuser_id="tenant-1"),
        memory_manager=None,
        llm_client=SimpleNamespace(chat=fakeChat),
    )
    asyncio.run(
        distMod._distillWindow(
            fakeAgent,
            f"今天会议确认发布前需要直属上级和财务双签才能上线，{SECRET_PROMPT_TEXT}",
            source_sentence="发布前需要直属上级和财务双签",
            scope=scopeAlice,
        )
    )
    si.induceSchemaForCluster(
        [{"id": "m1", "content": "发布前需要直属上级和财务双签"}],
        lambda prompt: json.dumps({"entity": "发布流程", "relation": "requires", "value": "双签", "confidence": 0.9}),
        scope=scopeAlice,
    )

    # 2. Alice 真 HTTP 读聚合与明细
    stAgg, agg = http(
        "GET", f"{BASE}/api/v1/memory/llm-ledger?agent_id={agent_id}&group_by=purpose",
        tokenAlice,
    )
    groups = (agg.get("data") or {}).get("groups") or []
    purposeKeys = {g["key"] for g in groups}
    check(
        "真 HTTP GET llm-ledger 聚合读到 distill 与 sleep_induction",
        stAgg == 200 and "distill" in purposeKeys and "sleep_induction" in purposeKeys,
        f"stAgg={stAgg} groups={groups}",
    )

    stEnt, ent = http(
        "GET", f"{BASE}/api/v1/memory/llm-ledger/entries?agent_id={agent_id}&limit=20",
        tokenAlice,
    )
    entries = (ent.get("data") or {}).get("entries") or []
    entJson = json.dumps(ent, ensure_ascii=False)
    check(
        "真 HTTP GET llm-ledger/entries 返回记录且默认不含任何 prompt 原文",
        stEnt == 200 and len(entries) >= 2
        and all(e.get("prompt") == "" and e.get("reply") == "" for e in entries)
        and SECRET_PROMPT_TEXT not in entJson,
        f"stEnt={stEnt} entries={entries[:2]}",
    )

    # 3. Bob 跨作用域不可见
    stBob, entBob = http(
        "GET", f"{BASE}/api/v1/memory/llm-ledger/entries?agent_id={agent_id}",
        tokenBob,
    )
    bobEntries = (entBob.get("data") or {}).get("entries") or []
    check(
        "Bob 跨用户不可见 Alice 的 LLM 账本记录",
        stBob == 200 and bobEntries == [],
        f"stBob={stBob} bobEntries={bobEntries}",
    )

    # 4. 开关 off 回退不落库
    os.environ[LLM_LEDGER_ENV] = "off"
    resOff = recordLlmRequest(scope=scopeAlice, purpose="distill", model="test-model")
    check("开关 NEUROVA_LLM_LEDGER=off 不落库返回 None", resOff is None, str(resOff))
finally:
    os.environ.pop(LLM_LEDGER_ENV, None)
    server.should_exit = True
    thread.join(timeout=10)

if failures:
    print(f"\nFAILED {len(failures)} checks: {failures}")
    sys.exit(1)
print("\nHS-16 LIVE-VERIFY ALL PASS")
