# -*- coding: utf-8 -*-
"""HS-07 新鲜度/级联/源存活 live-verify：真 create_app()+uvicorn+真 HTTP/DB。

验证（隔离端口/数据根，不碰生产）：
1. 启动路由全量装载、ERROR 日志 0；
2. HTTP 写两条同主题记忆 → 受控归纳产出 core 观察态 + 常驻答案（结构化）；
3. HTTP 写同主题新事实 → 观察态与常驻答案均标 stale=true/新证据 + 读面带显式提示；
4. 真 HTTP GET /api/v1/memory/{id}/observation → stale/freshnessHint 可见；
5. HTTP 删除部分源记忆 → 观察态 stale（部分失效）；删尽全部源 → invalid+待重算；
   读面 observation/standing 同步带 invalid 提示；产物保留不物理删。

跑法：.venv/Scripts/python.exe scripts/diagnostics/_live_verify_hs07_freshness.py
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

DATA_ROOT = isolatedDataRoot("neurovaLiveFreshness")
os.environ.setdefault(
    "NEUROVA_JWT_SECRET_KEY", "live_verify_hs07_secret_0123456789"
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

PORT = 9549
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

from neurova.cognitive_layers.memory_layer import standing_answers as sa  # noqa: E402
from neurova.cognitive_layers.memory_layer import sleep_induction as si  # noqa: E402
from neurova.cognitive_layers.memory_layer.dependency_graph import get_dependency_graph  # noqa: E402

sa.setStandingGate(True)
sa.setSynthesisGate(False)
graph = get_dependency_graph()
SCOPE = (agent_id, "alice", "alice", "direct")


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
    return status, body


print("\n[1] HTTP 写两条同主题记忆 → 受控归纳 core 观察态 + 常驻答案")
status1, mem1 = addMemory("流程：部署失败后回滚到上一版本")
status2, mem2 = addMemory("流程：部署失败后回滚到上一版本并通知")
check("HTTP 写入两条首源记忆 200", status1 == 200 and status2 == 200 and bool(mem1) and bool(mem2),
      f"{status1}/{status2} {mem1}/{mem2}")

core = si._upsertCoreSchema(
    graph,
    scope=SCOPE,
    parsed={"name": "部署失败回滚纪律", "pattern": "部署失败后回滚到上一版本"},
    evidence=[mem1, mem2],
    member_ids=["schema-live-hs07"],
    manager=manager,
)
obsId = str(getattr(core, "id", "")) if core is not None else ""
check("受控归纳产出 core 观察态", bool(obsId), str(core))
with manager.request_scope(neuser_id="alice", user_id="alice"):
    written = sa.refreshStandingAnswers(manager)
    topic = written[0] if written else ""
    hitBase = sa.lookupStandingAnswer(manager, topic) if topic else None
check("常驻答案写入且基线无 stale", bool(topic) and hitBase is not None and not hitBase.get("stale"),
      f"written={written} hit={str(hitBase)[:180]}")

print("\n[2] HTTP 写同主题新事实 → 观察态/常驻答案标 stale + 读面显式提示")
status3, mem3 = addMemory("流程：部署失败后回滚到上一版本并保留日志")
check("HTTP 写入同主题新事实 200", status3 == 200 and bool(mem3), f"{status3} {mem3}")

node = graph.get_entity(obsId, scope=SCOPE)
meta = (getattr(node, "metadata", None) or {}) if node is not None else {}
check("观察态被标 stale（newEvidence，不改 evidence）",
      meta.get("stale") is True and meta.get("staleReason") == "newEvidence"
      and meta.get("staleSource") == mem3 and meta.get("evidence") == [mem1, mem2],
      f"stale={meta.get('stale')} reason={meta.get('staleReason')} src={meta.get('staleSource')} ev={meta.get('evidence')}")

statusObs, bodyObs = getObservation(obsId)
obs = ((bodyObs or {}).get("data") or {}).get("observation") or {}
check("GET observation 200 且带 stale/freshnessHint",
      statusObs == 200 and obs.get("stale") is True and obs.get("invalid") is False
      and "可能已过时" in str(obs.get("freshnessHint") or ""),
      f"{statusObs} {str(obs)[:260]}")

with manager.request_scope(neuser_id="alice", user_id="alice"):
    hitStale = sa.lookupStandingAnswer(manager, topic)
    rowsStale = sa.standingAnswerMemories(manager, topic)
check("常驻答案读面 stale + 提示",
      bool(hitStale) and hitStale.get("stale") is True
      and "可能已过时" in str(hitStale.get("freshnessHint") or ""),
      str(hitStale)[:240] if hitStale else "hit=None")
check("常驻答案注入内容带显式 stale 提示",
      bool(rowsStale) and "可能已过时" in rowsStale[0]["content"]
      and rowsStale[0]["metadata"].get("stale") is True,
      rowsStale[0]["content"][:200] if rowsStale else "rows=None")

print("\n[3] HTTP 删除部分源 → 级联 stale（部分失效）；删尽全部源 → invalid/待重算")
statusD1, _ = http("DELETE", f"{BASE}/api/v1/memory/{mem1}?agent_id={agent_id}", ALICE)
nodePartial = graph.get_entity(obsId, scope=SCOPE)
metaPartial = (getattr(nodePartial, "metadata", None) or {}) if nodePartial is not None else {}
check("删除部分源后观察态标 stale（evidenceInvalid）",
      statusD1 == 200 and metaPartial.get("stale") is True
      and metaPartial.get("staleReason") == "evidenceInvalid"
      and not metaPartial.get("invalid"),
      f"{statusD1} {metaPartial}")

statusD2, _ = http("DELETE", f"{BASE}/api/v1/memory/{mem2}?agent_id={agent_id}", ALICE)
nodeAll = graph.get_entity(obsId, scope=SCOPE)
metaAll = (getattr(nodeAll, "metadata", None) or {}) if nodeAll is not None else {}
check("删尽全部源后观察态标 invalid+needsRecompute 且产物保留",
      statusD2 == 200 and nodeAll is not None and metaAll.get("invalid") is True
      and metaAll.get("invalidReason") == "evidenceInvalid"
      and metaAll.get("needsRecompute") is True,
      f"{statusD2} meta={metaAll}")

statusObs2, bodyObs2 = getObservation(obsId)
obs2 = ((bodyObs2 or {}).get("data") or {}).get("observation") or {}
check("GET observation 读面 invalid + 已失效提示",
      statusObs2 == 200 and obs2.get("invalid") is True
      and "已失效" in str(obs2.get("freshnessHint") or ""),
      f"{statusObs2} {str(obs2)[:260]}")

with manager.request_scope(neuser_id="alice", user_id="alice"):
    hitInvalid = sa.lookupStandingAnswer(manager, topic)
check("常驻答案读面 invalid + 已失效提示",
      bool(hitInvalid) and hitInvalid.get("invalid") is True
      and "已失效" in str(hitInvalid.get("freshnessHint") or ""),
      str(hitInvalid)[:240] if hitInvalid else "hit=None")

print("\n" + ("live-verify 全过" if not failures else f"live-verify FAIL: {failures}"))
if failures:
    sys.exit(1)
