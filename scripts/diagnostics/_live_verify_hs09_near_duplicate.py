# -*- coding: utf-8 -*-
"""HS-09 近重复对账 live-verify：真 create_app()+uvicorn+真 HTTP/DB。

验证（隔离端口/数据根，不碰生产）：
1. 启动路由全量装载、ERROR 日志 0；
2. HTTP 写入两条源记忆（证据行）；
3. 受控写入两条近重复 core 观察态（各带 1 条证据，模式仅 1 字之差、相似度 0.973）；
4. 真归纳入口 runSleepInduction(scope) 触发对账（确定性零 LLM）：
   stats.reconciled.merged=1，LLM 未被调用；
5. 真 HTTP GET /api/v1/memory/{id}/observation → 存活方 evidenceIds 数=2、
   proofCount=2、mergedFrom 含被合并方；被合并方 supersededBy/mergedInto 指回存活方
   且原证据保留（不物理删除）。

跑法：.venv/Scripts/python.exe scripts/diagnostics/_live_verify_hs09_near_duplicate.py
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

DATA_ROOT = isolatedDataRoot("neurovaLiveNearDuplicate")
os.environ.setdefault(
    "NEUROVA_JWT_SECRET_KEY", "live_verify_hs09_secret_0123456789"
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

PORT = 9551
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
check("memory_manager 已装配", manager is not None)

ALICE = create_access_token(
    data={"sub": "alice", "username": "alice", "role": "admin",
          "neuser_id": "alice", "tenant_id": "default"}
)

from neurova.cognitive_layers.memory_layer import sleep_induction as si  # noqa: E402
from neurova.cognitive_layers.memory_layer.dependency_graph import get_dependency_graph  # noqa: E402

graph = get_dependency_graph()
SCOPE = (agent_id, "alice", "alice", "direct")
NEAR_A = "每次发布失败后必须立即回滚到上一个稳定版本并记录失败原因操作人以及发生时间"
NEAR_B = "每次发布失败后必须立即回滚到上一个稳定版本并记录失败原因操作人以及发生时段"


def addMemory(content: str):
    status, body = http(
        "POST", f"{BASE}/api/v1/memory?agent_id={agent_id}", ALICE,
        {"content": content, "metadata": {}, "auto_classify": False},
    )
    return status, ((body or {}).get("data") or {}).get("memory_id")


def getObservation(obsId: str):
    status, body = http(
        "GET",
        f"{BASE}/api/v1/memory/{obsId}/observation?agent_id={agent_id}&chat_scope=direct",
        ALICE,
    )
    return status, ((body or {}).get("data") or {}).get("observation") or {}


print("\n[1] HTTP 写入两条源记忆作为证据")
status1, mem1 = addMemory("发布失败必须回滚到上一稳定版本")
status2, mem2 = addMemory("发布条目失败时应回滚稳定版本")
check("HTTP 写入两条源记忆 200", status1 == 200 and status2 == 200 and bool(mem1) and bool(mem2),
      f"{status1}/{status2} {mem1}/{mem2}")

print("\n[2] 受控写入两条近重复 core 观察态（各带 1 条证据）")
obsA = si._upsertCoreSchema(
    graph, scope=SCOPE,
    parsed={"name": "发布回滚纪律甲", "pattern": NEAR_A},
    evidence=[mem1], member_ids=["schema:hs09:a"], manager=manager,
)
obsB = si._upsertCoreSchema(
    graph, scope=SCOPE,
    parsed={"name": "发布回滚纪律乙", "pattern": NEAR_B},
    evidence=[mem2], member_ids=["schema:hs09:b"], manager=manager,
)
idA = str(getattr(obsA, "id", "")) if obsA is not None else ""
idB = str(getattr(obsB, "id", "")) if obsB is not None else ""
check("两条近重复观察态已落图且 initially 各自证据数=1",
      bool(idA) and bool(idB) and idA != idB
      and len((graph.get_entity(idA, scope=SCOPE).metadata or {}).get("evidence") or []) == 1
      and len((graph.get_entity(idB, scope=SCOPE).metadata or {}).get("evidence") or []) == 1,
      f"{idA}/{idB}")

print("\n[3] 真归纳入口触发对账（确定性零 LLM）")
os.environ["NEUROVA_SLEEP_INDUCTION"] = "1"


class _EmptyManager:
    def get_all_memories(self, scoped=False):
        return []


def _mustNotCall(prompt):
    raise AssertionError("确定性对账不得调用 LLM")


stats = si.runSleepInduction(_EmptyManager(), _mustNotCall, graph=graph, scope=SCOPE)
reconciled = stats.get("reconciled") or {}
check("归纳入口触发对账 merged=1 且零 LLM 调用",
      reconciled.get("merged") == 1 and reconciled.get("enabled") is True,
      str(reconciled))

survivors = [
    e for e in graph.entitiesInScope(SCOPE)
    if e.entity_type == "core_schema"
    and e.id in (idA, idB)
    and not (e.metadata or {}).get("supersededBy")
]
losers = [
    e for e in graph.entitiesInScope(SCOPE)
    if e.entity_type == "core_schema"
    and e.id in (idA, idB)
    and (e.metadata or {}).get("supersededBy")
]
check("合并后存活方 1 / 被合并方 1 且被合并方保留",
      len(survivors) == 1 and len(losers) == 1,
      f"survivors={len(survivors)} losers={len(losers)}")
survivorId = survivors[0].id if survivors else ""
loserId = losers[0].id if losers else ""

print("\n[4] 真 HTTP GET observation 读合并后证据数=2 与 lineage")
statusS, obsS = getObservation(survivorId)
check("存活方 GET observation evidenceIds=2/proofCount=2/mergedFrom 含被合并方",
      statusS == 200 and len(obsS.get("evidenceIds") or []) == 2
      and obsS.get("proofCount") == 2
      and loserId in (obsS.get("mergedFrom") or []),
      f"{statusS} {str(obsS)[:300]}")

statusL, obsL = getObservation(loserId)
check("被合并方 GET observation supersededBy/mergedInto 指回存活方且原证据保留",
      statusL == 200 and obsL.get("supersededBy") == survivorId
      and obsL.get("mergedInto") == survivorId
      and len(obsL.get("evidenceIds") or []) == 1,
      f"{statusL} {str(obsL)[:300]}")

print("\n" + ("live-verify 全过" if not failures else f"live-verify FAIL: {failures}"))
if failures:
    sys.exit(1)
