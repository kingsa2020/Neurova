# -*- coding: utf-8 -*-
"""HS-17 记忆操作记录与 dry-run 预览 live-verify：真 create_app()+uvicorn+真 HTTP。

验证（隔离端口 9564 + 隔离数据根，不碰生产）：
1. 启动路由全量装载、启动 ERROR 日志 0；
2. 真 HTTP POST /api/v1/memory/admission/dry-run 写含手机号内容 → action=pending，
   响应不含原文；零状态变更（无新记忆/无待审/无操作记录）；
3. 真 HTTP POST /api/v1/memory 同内容 → 400 待审，待审队列 +1，dry-run 与真写动作一致；
4. 真 HTTP dry-run 凭据（AWS secret）→ redact；真写 → 落库脱敏；dry-run 与真写动作一致；
5. 真 HTTP GET /api/v1/memory/operations 读面可见 write skipped/ok 与 recall ok，
   作用域隔离（Bob 0 条）、非法 chat_scope 422、操作记录/审计不含原文；
6. 真 HTTP POST /api/v1/memory/refresh/dry-run 只读预览可用；
7. 操作记录 reason/审计载荷不含原文。

跑法：.venv/Scripts/python.exe scripts/diagnostics/_live_verify_hs17_operation_dryrun.py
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

DATA_ROOT = isolatedDataRoot("neurovaLiveMemoryOperations")
os.environ.setdefault(
    "NEUROVA_JWT_SECRET_KEY", "live_verify_hs17_secret_0123456789"
)
os.environ.setdefault("NEUROVA_MEMORY_SECURITY_WRITE_ACTION", "redact")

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
    if token:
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
from neurova.security.audit_logger import get_audit_logger  # noqa: E402

app = create_app()
import uvicorn  # noqa: E402

PORT = 9564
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
    "sub": "alice", "user_id": "alice", "neuser_id": "tenant-1", "tenant_id": "tenant-1",
    "username": "alice", "role": "admin",
})
tokenBob = create_access_token({
    "sub": "bob", "user_id": "bob", "neuser_id": "tenant-2", "tenant_id": "tenant-2",
    "username": "bob", "role": "admin",
})

PHONE = "13800138000"
AWS_SECRET = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"


def _ops(token: str) -> dict:
    st, body = http(
        "GET",
        f"{BASE}/api/v1/memory/operations?agent_id={urllib.parse.quote(agent_id)}&chat_scope=direct",
        token,
    )
    return {"status": st, "data": body.get("data") or {}, "raw": body}


def _pendingCount() -> int:
    st, body = http(
        "GET",
        f"{BASE}/api/v1/memory/pending?agent_id={urllib.parse.quote(agent_id)}&chat_scope=direct",
        tokenAlice,
    )
    if st != 200:
        return -1
    return len(((body.get("data") or {}).get("items")) or [])


try:
    params = f"agent_id={urllib.parse.quote(agent_id)}&chat_scope=direct"
    opsBefore = _ops(tokenAlice)
    pendingBefore = _pendingCount()
    statsBefore = http("GET", f"{BASE}/api/v1/memory/stats?{params}", tokenAlice)[1].get("data") or {}

    # 1. 手机号 dry-run：pending，零状态变更
    stDryPhone, bodyDryPhone = http(
        "POST", f"{BASE}/api/v1/memory/admission/dry-run?{params}", tokenAlice,
        {"content": f"用户手机号 {PHONE}"},
    )
    dryPhone = bodyDryPhone.get("data") or {}
    check(
        "真 HTTP dry-run 手机号 → action=pending 且响应不含原文",
        stDryPhone == 200 and dryPhone.get("dry_run") is True
        and dryPhone.get("action") == "pending"
        and PHONE not in json.dumps(bodyDryPhone, ensure_ascii=False),
        f"st={stDryPhone} body={bodyDryPhone}",
    )
    opsAfterDry = _ops(tokenAlice)
    pendingAfterDry = _pendingCount()
    statsAfterDry = http("GET", f"{BASE}/api/v1/memory/stats?{params}", tokenAlice)[1].get("data") or {}
    check(
        "dry-run 零状态变更（无操作记录/无待审/无新记忆）",
        opsAfterDry["data"].get("count") == opsBefore["data"].get("count")
        and pendingAfterDry == pendingBefore
        and statsAfterDry.get("total_memories") == statsBefore.get("total_memories"),
        f"ops {opsBefore['data'].get('count')}→{opsAfterDry['data'].get('count')} "
        f"pending {pendingBefore}→{pendingAfterDry} stats {statsBefore.get('total_memories')}→{statsAfterDry.get('total_memories')}",
    )

    # 2. 真写手机号 → 400 待审；动作与 dry-run 一致
    stWritePhone, bodyWritePhone = http(
        "POST", f"{BASE}/api/v1/memory?{params}", tokenAlice,
        {"content": f"用户手机号 {PHONE}", "auto_classify": False},
    )
    check(
        "真 HTTP 写手机号 → 400 待审且响应不含原文",
        stWritePhone == 400 and PHONE not in json.dumps(bodyWritePhone, ensure_ascii=False),
        f"st={stWritePhone} body={bodyWritePhone}",
    )
    check("真写后待审队列 +1（与 dry-run pending 一致）", _pendingCount() == pendingBefore + 1)
    opsAfterPhone = _ops(tokenAlice)
    phoneEntries = opsAfterPhone["data"].get("entries") or []
    skippedWrite = next(
        (e for e in phoneEntries
         if e.get("operation") == "write" and e.get("outcome") == "skipped"
         and "MemoryAdmissionPending" in str(e.get("reason"))),
        None,
    )
    check(
        "真写待审落操作记录 write/skipped（scope 正确、无原文）",
        skippedWrite is not None
        and skippedWrite.get("scope") == [agent_id, "tenant-1", "alice", "direct"]
        and PHONE not in json.dumps(phoneEntries, ensure_ascii=False),
        str(phoneEntries[:3]),
    )

    # 3. 凭据 dry-run redact 与真写 redact 一致
    stDryCred, bodyDryCred = http(
        "POST", f"{BASE}/api/v1/memory/admission/dry-run?{params}", tokenAlice,
        {"content": f"部署凭据 AWS_SECRET_ACCESS_KEY={AWS_SECRET}"},
    )
    dryCred = bodyDryCred.get("data") or {}
    check(
        "真 HTTP dry-run AWS secret → action=redact 且不含原文",
        stDryCred == 200 and dryCred.get("action") == "redact"
        and AWS_SECRET not in json.dumps(bodyDryCred, ensure_ascii=False),
        f"st={stDryCred} body={bodyDryCred}",
    )
    stWriteCred, bodyWriteCred = http(
        "POST", f"{BASE}/api/v1/memory?{params}", tokenAlice,
        {"content": f"部署凭据 AWS_SECRET_ACCESS_KEY={AWS_SECRET}", "auto_classify": False},
    )
    memoryId = str(((bodyWriteCred.get("data") or {}).get("memory_id")) or "")
    stReadMem, bodyReadMem = http(
        "GET", f"{BASE}/api/v1/memory/{urllib.parse.quote(memoryId)}?{params}", tokenAlice,
    )
    stored = str(((bodyReadMem.get("data") or {}).get("content")) or "")
    check(
        "真 HTTP 写 AWS secret → 落库脱敏（与 dry-run redact 一致）",
        stWriteCred == 200 and memoryId and AWS_SECRET not in stored
        and "[REDACTED:awsSecretAccessKey]" in stored,
        f"st={stWriteCred} stored={stored!r}",
    )

    # 4. 真 HTTP 搜索触发 recall 操作记录
    stSearch, bodySearch = http(
        "GET", f"{BASE}/api/v1/memory?query={urllib.parse.quote('部署凭据')}&{params}", tokenAlice,
    )
    opsAfterRecall = _ops(tokenAlice)
    entriesAll = opsAfterRecall["data"].get("entries") or []
    check(
        "真 HTTP 搜索后操作账本出现 recall/ok 与 write/ok",
        stSearch == 200
        and any(e.get("operation") == "write" and e.get("outcome") == "ok" for e in entriesAll)
        and any(e.get("operation") == "recall" and e.get("outcome") == "ok" for e in entriesAll),
        f"st={stSearch} ops={[ (e.get('operation'), e.get('outcome')) for e in entriesAll[:6] ]}",
    )
    check(
        "操作记录全程不含任何原文（手机号/AWS secret）",
        PHONE not in json.dumps(entriesAll, ensure_ascii=False)
        and AWS_SECRET not in json.dumps(entriesAll, ensure_ascii=False),
    )

    # 5. 审计同源（记忆准入拒收/脱敏审计存在且无原文）
    auditEntries = get_audit_logger().query(limit=500)
    dumpedAudit = json.dumps(
        [{"action": e.action, "details": e.details} for e in auditEntries],
        ensure_ascii=False, default=str,
    )
    check(
        "审计单源可见 memory_admission 条目且不含原文",
        any(e.action == "memory_admission.rejected" for e in auditEntries)
        and PHONE not in dumpedAudit and AWS_SECRET not in dumpedAudit,
    )

    # 6. refresh dry-run 只读可用
    stRefresh, bodyRefresh = http(
        "POST", f"{BASE}/api/v1/memory/refresh/dry-run?{params}", tokenAlice,
    )
    refreshData = bodyRefresh.get("data") or {}
    check(
        "真 HTTP POST /memory/refresh/dry-run 只读预览可用",
        stRefresh == 200 and refreshData.get("dry_run") is True
        and refreshData.get("operation") == "refresh",
        f"st={stRefresh} body={bodyRefresh}",
    )

    # 7. 作用域隔离 + 非法 chat_scope
    bobOps = _ops(tokenBob)
    check(
        "作用域隔离：Bob 读不到 Alice 作用域的操作记录",
        bobOps["status"] == 200 and bobOps["data"].get("count") == 0,
        f"bob={bobOps['status']} {bobOps['data'].get('count')}",
    )
    stBadOps, _ = http(
        "GET", f"{BASE}/api/v1/memory/operations?agent_id={urllib.parse.quote(agent_id)}&chat_scope=bad",
        tokenAlice,
    )
    stBadDry, _ = http(
        "POST", f"{BASE}/api/v1/memory/admission/dry-run?agent_id={urllib.parse.quote(agent_id)}&chat_scope=bad",
        tokenAlice, {"content": "hello"},
    )
    check("非法 chat_scope 返回 422（operations 与 dry-run）", stBadOps == 422 and stBadDry == 422,
          f"ops={stBadOps} dry={stBadDry}")
finally:
    server.should_exit = True
    thread.join(timeout=10)

if failures:
    print(f"\nFAILED {len(failures)} checks: {failures}")
    sys.exit(1)
print("\nHS-17 LIVE-VERIFY ALL PASS")