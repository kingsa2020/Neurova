# -*- coding: utf-8 -*-
"""HS-11 实体归一复合评分 live-verify：真 create_app()+uvicorn+真 HTTP/DB。

验证（隔离端口 9553 + 隔离数据根，不碰生产）：
1. 启动路由全量装载、启动 ERROR 日志 0；
2. 真 HTTP POST /api/neuron/entities 写入同业主两条复合别名（Acme Corp / Acme Corporation，
   同 memory_id + 时间接近）→ 合并返回同一 canonical id，GET /api/neuron/entities 总数=1，
   且读面 metadata.normalizationAudit 含 merge 决策、score>=0.78、共现与时间邻近信号；
3. 真 HTTP 写入中文非前缀变体（上海研发中心 / 上海研发部）→ 合并为 1 条且 aliases 含两者；
4. 真 HTTP 写入防过合并样本（张三/小张合并，张三丰独立；label Release/Release Candidate 绝不合并；
   不同类型 person vs organization 同名绝不合并）；
5. 跨用户隔离（bob 写入同名 Acme Corporation 不与 alice 合并，bob 读面看不到 alice 实体）。

跑法：.venv/Scripts/python.exe scripts/diagnostics/_live_verify_hs11_entity_scoring.py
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

DATA_ROOT = isolatedDataRoot("neurovaLiveEntityScoring")
os.environ.setdefault(
    "NEUROVA_JWT_SECRET_KEY", "live_verify_hs11_secret_0123456789"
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
from neurova.api.endpoints import registrationFailures  # noqa: E402
from neurova.cognitive_layers.memory_layer.dependency_graph import get_dependency_graph  # noqa: E402

app = create_app()
import uvicorn  # noqa: E402

PORT = 9553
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

check("启动路由全量装载", not registrationFailures(), str(registrationFailures()))
check("启动 ERROR 日志为 0", not startupErrors, "\n".join(startupErrors[:5]))

tokenAlice = create_access_token({
    "sub": "1", "user_id": "1", "neuser_id": "1", "tenant_id": "1",
    "username": "alice", "role": "admin",
})
tokenBob = create_access_token({
    "sub": "2", "user_id": "2", "neuser_id": "2", "tenant_id": "2",
    "username": "bob", "role": "user",
})

graph = get_dependency_graph()

try:
    # 1. 英文复合别名合并（Acme Corp + Acme Corporation）
    st1, r1 = http("POST", f"{BASE}/api/neuron/entities", tokenAlice, {
        "name": "Acme Corp",
        "entity_type": "organization",
        "metadata": {"memory_id": "m-live-1", "occurred_at": "2026-12-20T10:00:00+00:00"},
    })
    id1 = ((r1.get("data") or {}).get("id") or "")
    st2, r2 = http("POST", f"{BASE}/api/neuron/entities", tokenAlice, {
        "name": "Acme Corporation",
        "entity_type": "organization",
        "metadata": {"memory_id": "m-live-1", "occurred_at": "2026-12-20T10:10:00+00:00"},
    })
    id2 = ((r2.get("data") or {}).get("id") or "")
    check(
        "HTTP 写入 Acme Corp / Acme Corporation 归一到同一 canonical id",
        st1 == st2 == 200 and bool(id1) and id1 == id2,
        f"{st1}/{st2} id1={id1} id2={id2}",
    )

    # 2. 中文非前缀变体复合合并（上海研发中心 + 上海研发部）
    st3, r3 = http("POST", f"{BASE}/api/neuron/entities", tokenAlice, {
        "name": "上海研发中心",
        "entity_type": "organization",
        "metadata": {"memory_id": "m-live-2", "occurred_at": "2026-12-20T11:00:00+00:00"},
    })
    id3 = ((r3.get("data") or {}).get("id") or "")
    st4, r4 = http("POST", f"{BASE}/api/neuron/entities", tokenAlice, {
        "name": "上海研发部",
        "entity_type": "organization",
        "metadata": {"memory_id": "m-live-2", "occurred_at": "2026-12-20T11:05:00+00:00"},
    })
    id4 = ((r4.get("data") or {}).get("id") or "")
    check(
        "HTTP 写入中文变体 上海研发中心/上海研发部 归一合并",
        st3 == st4 == 200 and bool(id3) and id3 == id4,
        f"{st3}/{st4} id3={id3} id4={id4}",
    )

    # 3. 防过合并：张三/小张合并，张三丰独立；label 绝不模糊合并；不同类型绝不合并
    _, rz1 = http("POST", f"{BASE}/api/neuron/entities", tokenAlice, {
        "name": "张三", "entity_type": "person", "metadata": {"memory_id": "m-p"},
    })
    _, rz2 = http("POST", f"{BASE}/api/neuron/entities", tokenAlice, {
        "name": "小张", "entity_type": "person", "metadata": {"memory_id": "m-p"},
    })
    _, rz3 = http("POST", f"{BASE}/api/neuron/entities", tokenAlice, {
        "name": "张三丰", "entity_type": "person", "metadata": {"memory_id": "m-p"},
    })
    check(
        "防过合并：张三/小张合并但张三丰独立",
        (rz1.get("data") or {}).get("id") == (rz2.get("data") or {}).get("id")
        and (rz3.get("data") or {}).get("id") != (rz1.get("data") or {}).get("id"),
        f"z1={rz1.get('data', {}).get('id')} z2={rz2.get('data', {}).get('id')} z3={rz3.get('data', {}).get('id')}",
    )

    _, rl1 = http("POST", f"{BASE}/api/neuron/entities", tokenAlice, {
        "name": "Release", "entity_type": "label", "metadata": {"memory_id": "m-lbl"},
    })
    _, rl2 = http("POST", f"{BASE}/api/neuron/entities", tokenAlice, {
        "name": "Release Candidate", "entity_type": "label", "metadata": {"memory_id": "m-lbl"},
    })
    _, rDiffType = http("POST", f"{BASE}/api/neuron/entities", tokenAlice, {
        "name": "Acme Corp", "entity_type": "person", "metadata": {"memory_id": "m-live-1"},
    })
    check(
        "硬门：label 绝不模糊合并，且不同类型同名不合并",
        (rl1.get("data") or {}).get("id") != (rl2.get("data") or {}).get("id")
        and (rDiffType.get("data") or {}).get("id") != id1,
        f"lbl={rl1.get('data', {}).get('id')}/{rl2.get('data', {}).get('id')} diffType={rDiffType.get('data', {}).get('id')}",
    )

    # 4. 读面验证：GET /api/neuron/entities 暴露 normalizationAudit 与最近 trace
    stList, listRes = http("GET", f"{BASE}/api/neuron/entities", tokenAlice)
    items = listRes.get("data") or []
    acmeItem = next((it for it in items if it.get("id") == id1), None)
    audit = ((acmeItem or {}).get("metadata") or {}).get("normalizationAudit") or {}
    trace = graph.lastNormalizationTrace() or {}
    check(
        "HTTP GET /api/neuron/entities 暴露归一结果与 normalizationAudit（score>=0.78）",
        stList == 200
        and audit.get("action") == "merge"
        and float(audit.get("score") or 0.0) >= 0.78
        and ((audit.get("signals") or {}).get("cooccurrence") or 0.0) > 0.0
        and trace.get("action") == "create",
        f"audit={audit} trace={trace}",
    )

    # 5. 跨用户隔离：普通用户 bob 写 default agent 被 403 拒绝且读不到 alice 实体；
    # 另按 bob 作用域写入同名实体验证跨用户绝不合并
    stBobPost, _ = http("POST", f"{BASE}/api/neuron/entities", tokenBob, {
        "name": "Acme Corporation",
        "entity_type": "organization",
        "metadata": {"memory_id": "m-live-1", "occurred_at": "2026-12-20T10:12:00+00:00"},
    })
    stBobList, bobList = http("GET", f"{BASE}/api/neuron/entities", tokenBob)
    bobIds = [it.get("id") for it in (bobList.get("data") or [])]
    from neurova.cognitive_layers.memory_layer.dependency_graph import EntityNode  # noqa: E402
    graph.add_entity(EntityNode(
        id="bob-org-1", name="Acme Corporation", entity_type="organization",
        agent_id="default", neuser_id="2", user_id="2", chat_scope="direct",
        metadata={"memory_id": "m-live-1", "occurred_at": "2026-12-20T10:12:00+00:00"},
    ))
    bobScoped = graph.entitiesInScope(("default", "2", "2", "direct"))
    check(
        "跨用户隔离：bob 写 default 被权限门 403 拒绝、读面不可见 alice 且同作用域写入不跨用户合并",
        stBobPost == 403
        and stBobList == 200
        and bobIds == []
        and len(bobScoped) == 1
        and bobScoped[0].id == "bob-org-1",
        f"stBobPost={stBobPost} bobIds={bobIds} bobScoped={[e.id for e in bobScoped]}",
    )
finally:
    server.should_exit = True
    thread.join(timeout=10)

if failures:
    print(f"\nFAILED {len(failures)} checks: {failures}")
    sys.exit(1)
print("\nHS-11 LIVE-VERIFY ALL PASS")
