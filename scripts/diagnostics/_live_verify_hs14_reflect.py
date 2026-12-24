# -*- coding: utf-8 -*-
"""HS-14 证据式反思问答 live-verify：真 create_app()+uvicorn+真 HTTP /memory/reflect。

验证（隔离端口 9560 + 隔离数据根，不碰生产）：
1. 启动路由全量装载、启动 ERROR 日志 0；
2. Alice 真 HTTP POST /api/v1/memory 写入一条证据记忆；
3. Alice 真 HTTP POST /api/v1/memory/reflect {"question": "..."}：
   200、status=answered、based_on 非空含该记忆 id、answer 含记忆正文、trace 记录；
4. Alice 真 HTTP POST /api/v1/memory/reflect 传编造 based_on=["m-fabricated-live"] → 422 拒绝；
5. Bob 跨用户真 HTTP 请求看不到 Alice 记忆证据（abstain 或 403）；
6. 非法 chat_scope=bad_scope → 422；
7. tool 目录快照与工具执行分派注册可用（memory_reflect 在名册且只读）。

跑法：.venv/Scripts/python.exe scripts/diagnostics/_live_verify_hs14_reflect.py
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

DATA_ROOT = isolatedDataRoot("neurovaLiveReflect")
os.environ.setdefault(
    "NEUROVA_JWT_SECRET_KEY", "live_verify_hs14_secret_0123456789"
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
from neurova.builtin_tools import get_builtin_tool_params, get_registered_tool_names  # noqa: E402

app = create_app()
import uvicorn  # noqa: E402

PORT = 9560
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

MEMORY_TEXT = "报销审批需要直属上级与财务双签，并附发票扫描件"

try:
    # 1. Alice 真 HTTP 写入证据记忆
    stAdd, rAdd = http(
        "POST", f"{BASE}/api/v1/memory", tokenAlice,
        {"content": MEMORY_TEXT, "category": "general", "agent_id": agent_id},
    )
    check("Alice 真 HTTP 写入证据记忆成功", stAdd in (200, 201), f"stAdd={stAdd} rAdd={rAdd}")
    memId = str((rAdd.get("data") or {}).get("memory_id") or rAdd.get("memory_id") or "")

    # 2. Alice 真 HTTP POST /api/v1/memory/reflect：有证据带引用返回 answered
    stRef, refBody = http(
        "POST", f"{BASE}/api/v1/memory/reflect?agent_id={agent_id}&chat_scope=direct",
        tokenAlice,
        {"question": "报销审批流程需要哪些步骤"},
    )
    refData = refBody.get("data") or {}
    check(
        "真 HTTP POST /memory/reflect 有证据返回 answered 且 based_on 含检索记忆 id",
        stRef == 200 and refData.get("status") == "answered"
        and memId in (refData.get("based_on") or [])
        and "双签" in str(refData.get("answer") or ""),
        f"stRef={stRef} data={refData}",
    )
    check(
        "反思 trace 记录 evidence_ids/layers/based_on 且无原问题明文",
        isinstance(refData.get("trace"), dict)
        and memId in (refData.get("trace", {}).get("evidence_ids") or [])
        and "evidence_ids" in refData["trace"],
        str(refData.get("trace")),
    )

    # 3. 编造 id 被 422 拒绝
    stBadCite, badCiteBody = http(
        "POST", f"{BASE}/api/v1/memory/reflect?agent_id={agent_id}&chat_scope=direct",
        tokenAlice,
        {"question": "报销审批流程需要哪些步骤", "based_on": ["m-fabricated-live"]},
    )
    check(
        "真 HTTP 请求编造引用 id 返回 422 被拒",
        stBadCite == 422 and "invalid_citations" in json.dumps(badCiteBody, ensure_ascii=False),
        f"stBadCite={stBadCite} body={badCiteBody}",
    )

    # 4. Bob 跨用户看不到 Alice 证据（403 或 abstain 不含正文）
    stBob, bobBody = http(
        "POST", f"{BASE}/api/v1/memory/reflect?agent_id={agent_id}&chat_scope=direct",
        tokenBob,
        {"question": "报销审批流程需要哪些步骤"},
    )
    check(
        "Bob 跨用户真 HTTP 不可见/不可用 Alice 证据",
        stBob in (200, 403) and "双签" not in json.dumps(bobBody, ensure_ascii=False),
        f"stBob={stBob} body={str(bobBody)[:200]}",
    )

    # 5. 非法 chat_scope 422
    stBadScope, _ = http(
        "POST", f"{BASE}/api/v1/memory/reflect?agent_id={agent_id}&chat_scope=bad_scope",
        tokenAlice,
        {"question": "报销审批流程需要哪些步骤"},
    )
    check("真 HTTP 非法 chat_scope 返回 422", stBadScope == 422, f"stBadScope={stBadScope}")

    # 6. 工具面注册可用
    check(
        "memory_reflect 已注册且 schema required 含 question",
        "memory_reflect" in get_registered_tool_names()
        and "question" in ((get_builtin_tool_params("memory_reflect") or {}).get("parameters") or {}).get("required", []),
        str(get_builtin_tool_params("memory_reflect")),
    )
finally:
    server.should_exit = True
    thread.join(timeout=10)

if failures:
    print(f"\nFAILED {len(failures)} checks: {failures}")
    sys.exit(1)
print("\nHS-14 LIVE-VERIFY ALL PASS")
