# -*- coding: utf-8 -*-
"""HS-15 指令/使命硬规则 live-verify：真 create_app()+uvicorn+真 HTTP+真上下文构建。

验证（隔离端口 9559 + 隔离数据根，不碰生产）：
1. 启动路由全量装载、启动 ERROR 日志 0，主记忆库 v17 迁移含 agent_directives 表；
2. Alice 真 HTTP PUT /api/v1/memory/directives 写入一条硬规则与使命；
3. Alice 真 HTTP GET /api/v1/memory/directives 读回生效硬规则与使命；
4. 真 ContextOrchestrator.build_system_prompt 与 defaultSystemPipeline 装配结果可见
   「## 硬性指令」且位于「## 性格特征」之前；
5. Bob 跨用户真 HTTP GET 读不到 Alice 的硬规则；非法 chat_scope 返回 422；
6. Alice 真 HTTP PUT 空配置清空后，系统提示恢复不含「## 硬性指令」（清配置即回退）。

跑法：.venv/Scripts/python.exe scripts/diagnostics/_live_verify_hs15_directives_mission.py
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

DATA_ROOT = isolatedDataRoot("neurovaLiveDirectives")
os.environ.setdefault(
    "NEUROVA_JWT_SECRET_KEY", "live_verify_hs15_secret_0123456789"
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
from neurova.context.processor_pipeline import defaultSystemPipeline  # noqa: E402

app = create_app()
import uvicorn  # noqa: E402

PORT = 9559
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
orchestrator = getattr(agent, "context_orchestrator", None)
check("启动路由全量装载", not registrationFailures(), str(registrationFailures()))
check("启动 ERROR 日志为 0", not startupErrors, "\n".join(startupErrors[:5]))
check("agent memory_manager / context_orchestrator 就绪", manager is not None and orchestrator is not None)

conn = sqlite3.connect(manager._persist_db_path)
try:
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    ver = conn.execute("PRAGMA user_version").fetchone()[0]
finally:
    conn.close()
check("主记忆库完成 v17 迁移含 agent_directives 表", "agent_directives" in tables and ver >= 17, f"ver={ver}")

tokenAlice = create_access_token({
    "sub": "alice", "user_id": "alice", "neuser_id": "1", "tenant_id": "1",
    "username": "alice", "role": "admin",
})
tokenBob = create_access_token({
    "sub": "bob", "user_id": "bob", "neuser_id": "2", "tenant_id": "2",
    "username": "bob", "role": "user",
})

RULE_TEXT = "涉及财务转账时必须提示人工二次复核"

try:
    # 1. Alice 真 HTTP PUT 配置硬规则与使命
    stPut, putBody = http(
        "PUT", f"{BASE}/api/v1/memory/directives?agent_id={agent_id}&chat_scope=direct",
        tokenAlice,
        {"directives": [{"text": RULE_TEXT, "priority": 10}], "mission": "做可信赖的运维助手"},
    )
    check(
        "Alice 真 HTTP PUT /directives 配置成功",
        stPut == 200 and RULE_TEXT in json.dumps(putBody, ensure_ascii=False),
        f"stPut={stPut} body={putBody}",
    )

    # 2. Alice 真 HTTP GET 读回 + Bob 跨用户不可见 + 非法 chat_scope 422
    stGet, getBody = http(
        "GET", f"{BASE}/api/v1/memory/directives?agent_id={agent_id}&chat_scope=direct",
        tokenAlice,
    )
    stBob, bobBody = http(
        "GET", f"{BASE}/api/v1/memory/directives?agent_id={agent_id}&chat_scope=direct",
        tokenBob,
    )
    stBad, _ = http(
        "GET", f"{BASE}/api/v1/memory/directives?agent_id={agent_id}&chat_scope=bad_scope",
        tokenAlice,
    )
    check(
        "Alice GET 生效硬规则、Bob 跨用户不可见、非法 chat_scope 422",
        stGet == 200 and RULE_TEXT in json.dumps(getBody, ensure_ascii=False)
        and stBob in (200, 403) and RULE_TEXT not in json.dumps(bobBody, ensure_ascii=False)
        and stBad == 422,
        f"stGet={stGet} stBob={stBob} stBad={stBad}",
    )

    # 3. 真 ContextOrchestrator 构建系统提示可见硬规则且位于性格段之前
    with manager.request_scope(neuser_id="1", user_id="alice"):
        prompt = orchestrator.build_system_prompt()
        assembly = defaultSystemPipeline().assemble(orchestrator)
    check(
        "系统提示含硬规则段且位于性格段之前，pipeline 同源注入",
        "## 硬性指令" in prompt
        and RULE_TEXT in prompt
        and ("## 性格特征" not in prompt or prompt.index("## 硬性指令") < prompt.index("## 性格特征"))
        and RULE_TEXT in (assembly.sections.get("directives_mission") or ""),
        f"sections={list(assembly.sections.keys())}",
    )

    # 4. 清配置后系统提示回退（不含硬规则段）
    stClear, _ = http(
        "PUT", f"{BASE}/api/v1/memory/directives?agent_id={agent_id}&chat_scope=direct",
        tokenAlice,
        {"directives": [], "mission": ""},
    )
    with manager.request_scope(neuser_id="1", user_id="alice"):
        promptCleared = orchestrator.build_system_prompt()
    check(
        "清空配置后系统提示回退不含硬性指令段",
        stClear == 200 and "## 硬性指令" not in promptCleared,
        f"stClear={stClear}",
    )
finally:
    server.should_exit = True
    thread.join(timeout=10)

if failures:
    print(f"\nFAILED {len(failures)} checks: {failures}")
    sys.exit(1)
print("\nHS-15 LIVE-VERIFY ALL PASS")
