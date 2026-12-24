# -*- coding: utf-8 -*-
"""HS-20 安全模式库扩展、Luhn 与审计指纹 live-verify：真 create_app()+uvicorn+真 HTTP。

验证（隔离端口 9562 + 隔离数据根，不碰生产）：
1. 启动路由全量装载、启动 ERROR 日志 0；
2. 真 HTTP PUT/GET/DELETE /api/v1/memory/sensitive-policy 作用域门可用；
3. Alice 真 HTTP 写入含新凭据类型文本（AWS secret / GitHub fine-grained token /
   mssql DB URL）→ 落库已脱敏、原文片段不残留；真 HTTP 读回一致；
4. 高风险 PII（Luhn 合法 19 位银行卡）→ 真 HTTP 返回 400 待审，待审队列可见；
5. 审计条目使用指纹 + redactedExcerpt，整份审计载荷不含任何原文；
6. 作用域策略：Alice 排除 low-risk-pii 后邮箱原样落库；Bob 默认作用域仍脱敏；
   清空策略回退全局 redact，且写/清策略落审计；
7. 策略只影响当前作用域、不回溯改其他作用域。

跑法：.venv/Scripts/python.exe scripts/diagnostics/_live_verify_hs20_sensitive_rules.py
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

DATA_ROOT = isolatedDataRoot("neurovaLiveSensitiveRules")
os.environ.setdefault(
    "NEUROVA_JWT_SECRET_KEY", "live_verify_hs20_secret_0123456789"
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
from neurova.security.audit_logger import AuditEventType, get_audit_logger  # noqa: E402
from neurova.security.sensitive_info import sensitiveFingerprint  # noqa: E402

app = create_app()
import uvicorn  # noqa: E402

PORT = 9562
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

AWS_SECRET = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
GITHUB_TOKEN = "github_pat_11ABCDEFG0123456789_abcdefghijklmnopqrstuvwx"
DB_URL = "mssql://user:pass@db.example.com:1433/app"
CARD = "6222021234567890128"


def _memoryContent(token: str, memoryId: str) -> str:
    st, body = http(
        "GET",
        f"{BASE}/api/v1/memory/{memoryId}?agent_id={urllib.parse.quote(agent_id)}",
        token,
    )
    if st != 200:
        return ""
    return str(((body.get("data") or {}).get("content")) or "")


try:
    params = f"agent_id={urllib.parse.quote(agent_id)}&chat_scope=direct"

    # 1. 作用域策略 API：Alice 设置 low-risk-pii 排除标签
    stPut, putBody = http(
        "PUT", f"{BASE}/api/v1/memory/sensitive-policy?{params}", tokenAlice,
        {"writeAction": "redact", "excludedTags": ["low-risk-pii"]},
    )
    policyAlice = ((putBody.get("data") or {}).get("policy")) or {}
    check(
        "真 HTTP PUT /sensitive-policy 写入作用域策略",
        stPut == 200 and policyAlice.get("excludedTags") == ["low-risk-pii"]
        and policyAlice.get("overridden") is True,
        f"st={stPut} body={putBody}",
    )
    stGet, getBody = http("GET", f"{BASE}/api/v1/memory/sensitive-policy?{params}", tokenAlice)
    check(
        "真 HTTP GET /sensitive-policy 读回 Alice 覆写",
        stGet == 200
        and (((getBody.get("data") or {}).get("override") or {}).get("excludedTags") == ["low-risk-pii"]),
        f"st={stGet} body={getBody}",
    )
    stBob, bobBody = http("GET", f"{BASE}/api/v1/memory/sensitive-policy?{params}", tokenBob)
    bobPolicy = ((bobBody.get("data") or {}).get("policy")) or {}
    check(
        "作用域隔离：Bob 读不到 Alice 的策略覆写",
        stBob == 200 and bobPolicy.get("overridden") is False
        and bobPolicy.get("excludedTags") == [],
        f"st={stBob} body={bobBody}",
    )

    # 2. 写入新凭据类型文本 → 落库脱敏
    writes = (
        ("aws_secret", f"部署凭据 AWS_SECRET_ACCESS_KEY={AWS_SECRET}", AWS_SECRET,
         "[REDACTED:awsSecretAccessKey]"),
        ("github_pat", f"仓库令牌 {GITHUB_TOKEN}", GITHUB_TOKEN,
         "[REDACTED:githubFineGrainedPat]"),
        ("mssql_url", f"数据库连接 {DB_URL}", DB_URL,
         "[REDACTED:connectionString]"),
    )
    storedIds = {}
    for label, content, secret, expectedMarker in writes:
        st, body = http(
            "POST", f"{BASE}/api/v1/memory?{params}", tokenAlice,
            {"content": content, "auto_classify": False},
        )
        memoryId = str(((body.get("data") or {}).get("memory_id")) or "")
        stored = _memoryContent(tokenAlice, memoryId) if memoryId else ""
        check(
            f"真 HTTP 写入新凭据类型 {label} → 落库脱敏",
            st == 200 and memoryId and secret not in stored and expectedMarker in stored,
            f"st={st} id={memoryId} stored={stored!r} body={body}",
        )
        storedIds[label] = memoryId

    # 3. 高风险 PII（Luhn 合法 19 位银行卡）→ 真 HTTP 400 待审 + 待审队列可见
    stPii, piiBody = http(
        "POST", f"{BASE}/api/v1/memory?{params}", tokenAlice,
        {"content": f"用户银行卡 {CARD}", "auto_classify": False},
    )
    check(
        "真 HTTP 写高风险 PII 银行卡返回 400 待审（未直接落主库）",
        stPii == 400, f"st={stPii} body={piiBody}",
    )
    stPending, pendingBody = http(
        "GET", f"{BASE}/api/v1/memory/pending?{params}", tokenAlice,
    )
    pendingItems = ((pendingBody.get("data") or {}).get("items")) or []
    check(
        "真 HTTP GET /memory/pending 可见该待审记录（sensitive_rule=bank_card）",
        stPending == 200
        and any(item.get("sensitive_rule") == "bank_card" and CARD in str(item.get("content") or "")
                for item in pendingItems),
        f"st={stPending} items={len(pendingItems)} body={pendingBody}",
    )

    # 4. 作用域排除标签：Alice 邮箱原样，Bob 同邮箱仍脱敏；清空策略回退全局 redact
    emailText = "联系人邮箱 alice@example.com"
    stA, bodyA = http(
        "POST", f"{BASE}/api/v1/memory?{params}", tokenAlice,
        {"content": emailText, "auto_classify": False},
    )
    idA = str(((bodyA.get("data") or {}).get("memory_id")) or "")
    storedA = _memoryContent(tokenAlice, idA) if idA else ""
    check(
        "作用域策略生效：Alice 排除 low-risk-pii 后邮箱原样落库",
        stA == 200 and "alice@example.com" in storedA,
        f"st={stA} id={idA} stored={storedA!r}",
    )

    stB, bodyB = http(
        "POST", f"{BASE}/api/v1/memory?{params}", tokenBob,
        {"content": emailText, "auto_classify": False},
    )
    idB = str(((bodyB.get("data") or {}).get("memory_id")) or "")
    storedB = _memoryContent(tokenBob, idB) if idB else ""
    check(
        "作用域隔离：Bob 默认作用域同邮箱仍被脱敏",
        stB == 200 and "alice@example.com" not in storedB and "***" in storedB,
        f"st={stB} id={idB} stored={storedB!r}",
    )

    stDel, delBody = http(
        "DELETE", f"{BASE}/api/v1/memory/sensitive-policy?{params}", tokenAlice,
    )
    afterDelete = ((delBody.get("data") or {}).get("policy")) or {}
    check(
        "真 HTTP DELETE /sensitive-policy 清空覆写并回退全局红脱敏",
        stDel == 200 and afterDelete.get("overridden") is False
        and afterDelete.get("excludedTags") == []
        and afterDelete.get("writeAction") == "redact",
        f"st={stDel} body={delBody}",
    )
    stA2, bodyA2 = http(
        "POST", f"{BASE}/api/v1/memory?{params}", tokenAlice,
        {"content": "联系人邮箱 alice@example.com", "auto_classify": False},
    )
    idA2 = str(((bodyA2.get("data") or {}).get("memory_id")) or "")
    storedA2 = _memoryContent(tokenAlice, idA2) if idA2 else ""
    check(
        "清空策略后 Alice 邮箱恢复默认脱敏（NEUROVA 既有回退语义）",
        stA2 == 200 and "alice@example.com" not in storedA2 and "***" in storedA2,
        f"st={stA2} stored={storedA2!r}",
    )

    # 5. 审计条目：指纹 + redactedExcerpt，整份审计载荷不含任何原文
    entries = get_audit_logger().query(limit=1000)
    admissionEntries = [e for e in entries if e.action == "memory_admission.rejected"]
    auditDump = json.dumps(
        [{"action": e.action, "details": e.details, "resource_type": e.resource_type}
         for e in entries],
        ensure_ascii=False, default=str,
    )
    check(
        "审计含新凭据类型的拒收/脱敏条目（fingerprint 存在）",
        len(admissionEntries) >= 4
        and all("fingerprint" in (e.details or {}) for e in admissionEntries),
        f"entries={len(admissionEntries)}",
    )
    awsFp = sensitiveFingerprint(AWS_SECRET)
    check(
        "审计条目指纹与单源指纹函数一致（AWS secret）",
        any((e.details or {}).get("fingerprint") == awsFp for e in admissionEntries),
        str([(e.details or {}).get("fingerprint") for e in admissionEntries][:5]),
    )
    check(
        "审计载荷不含任何原文（AWS/GitHub/DB URL/银行卡）",
        all(raw not in auditDump for raw in (AWS_SECRET, GITHUB_TOKEN, DB_URL, CARD)),
        "审计载荷泄漏原文",
    )
    check(
        "审计摘录走 redactedExcerpt 打码片段（含 ***）",
        any("***" in str((e.details or {}).get("excerpt", "")) for e in admissionEntries),
        str([(e.details or {}).get("excerpt") for e in admissionEntries][:3]),
    )
    actions = {e.action for e in entries}
    check(
        "作用域策略写/清落审计（sensitive_policy_set/clear）",
        "sensitive_policy_set" in actions and "sensitive_policy_clear" in actions,
        str(sorted(actions)),
    )
finally:
    server.should_exit = True
    thread.join(timeout=10)

if failures:
    print(f"\nFAILED {len(failures)} checks: {failures}")
    sys.exit(1)
print("\nHS-20 LIVE-VERIFY ALL PASS")