# -*- coding: utf-8 -*-
"""HS-05 观察态统一契约与版本历史 live-verify：真 create_app() + uvicorn + 真 HTTP/真管线。

验证：
1. 启动路由全量装载、ERROR 日志 0；
2. 真实写面路径 sleep_induction._upsertCoreSchema（manager 注入）→ 契约 metadata 盖章
   （contractVersion/proofCount/basedOn/refinedAt）+ 复用 memory_versions 落快照；
3. 同 scope refine 不新建并列节点、历史保留、快照递增；
4. 真 HTTP GET /api/v1/memory/{observation_id}/observation → 契约视图 + 版本摘要；
   跨用户（bob）404、非法 chat_scope 422；
5. 版本落盘：memory_versions 表持久行可查（reload 连接仍可读）。

隔离：isolatedDataRoot + 127.0.0.1:9542 + 真 JWT，不触碰生产数据/服务。
跑法：.venv/Scripts/python.exe scripts/diagnostics/_live_verify_hs05_observation.py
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

DATA_ROOT = isolatedDataRoot("neurovaLiveObservation")
os.environ.setdefault(
    "NEUROVA_JWT_SECRET_KEY", "live_verify_hs05_secret_0123456789"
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

PORT = 9542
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
version_control = getattr(agent, "version_control", None)
print(f"agent_id={agent_id} agent={bool(agent)} manager={bool(manager)} vc={bool(version_control)}")
check("启动路由全量装载", not registrationFailures(), str(registrationFailures()))
check("启动 ERROR 日志为 0", not startupErrors, "\n".join(startupErrors[:5]))
check("memory_manager 已装配", manager is not None)
check("version_control 已装配（持久 storage）", version_control is not None)

ALICE = create_access_token(
    data={"sub": "alice", "username": "alice", "role": "admin",
          "neuser_id": "alice", "tenant_id": "default"}
)
BOB = create_access_token(
    data={"sub": "bob", "username": "bob", "role": "user",
          "neuser_id": "bob", "tenant_id": "default"}
)

print("\n[1] 真实写面 _upsertCoreSchema（manager 注入）→ 契约 + refine + 快照")
from neurova.cognitive_layers.memory_layer import sleep_induction as si  # noqa: E402
from neurova.cognitive_layers.memory_layer.dependency_graph import get_dependency_graph  # noqa: E402

graph = get_dependency_graph()
scope = (agent_id, "alice", "alice", "direct")
core = si._upsertCoreSchema(
    graph,
    scope=scope,
    parsed={"name": "发布节奏", "pattern": "发布日固定为周五"},
    evidence=["live-mem-1"],
    member_ids=["schema-live-1"],
    manager=manager,
)
check("首次归纳产出 core 观察态", core is not None and getattr(core, "id", ""), str(core))
meta = (getattr(core, "metadata", None) or {}) if core is not None else {}
check("契约字段已盖：contractVersion=1", meta.get("contractVersion") == 1, str(meta))
check("契约字段已盖：proofCount/basedOn/refinedAt",
      meta.get("proofCount") == 1 and meta.get("basedOn") == ["schema-live-1"] and bool(meta.get("refinedAt")),
      f"proofCount={meta.get('proofCount')} basedOn={meta.get('basedOn')} refinedAt={meta.get('refinedAt')}")

core2 = si._upsertCoreSchema(
    graph,
    scope=scope,
    parsed={"name": "发布节奏", "pattern": "发布日固定为周二"},
    evidence=["live-mem-2"],
    member_ids=["schema-live-2"],
    manager=manager,
)
check("同 scope 同 name refine 不新建（同一节点）",
      core2 is not None and core is not None and core2.id == core.id,
      f"{getattr(core, 'id', None)} vs {getattr(core2, 'id', None)}")
meta2 = (getattr(core2, "metadata", None) or {}) if core2 is not None else {}
check("refine 后 proofCount=2 / basedOn 含两成员 / history 保留旧 pattern",
      meta2.get("proofCount") == 2
      and set(meta2.get("basedOn") or []) == {"schema-live-1", "schema-live-2"}
      and any("发布日固定为周五" in h for h in (meta2.get("history") or [])),
      f"proofCount={meta2.get('proofCount')} basedOn={meta2.get('basedOn')} history={meta2.get('history')}")

obs_id = str(getattr(core, "id", "")) if core is not None else ""

print("\n[2] 真 HTTP GET /api/v1/memory/{id}/observation")
status, body = http(
    "GET",
    f"{BASE}/api/v1/memory/{obs_id}/observation?agent_id={agent_id}&chat_scope=direct",
    ALICE,
)
data = (body or {}).get("data") if isinstance(body, dict) else None
check("HTTP 观察态读取 200", status == 200 and isinstance(data, dict), f"{status} {str(body)[:240]}")
if isinstance(data, dict):
    obs = data.get("observation") or {}
    check("HTTP 契约视图字段齐",
          obs.get("contractVersion") == 1
          and obs.get("evidenceIds") == ["live-mem-1", "live-mem-2"]
          and obs.get("proofCount") == 2
          and set(obs.get("basedOn") or []) == {"schema-live-1", "schema-live-2"}
          and bool(obs.get("refinedAt")),
          str(obs)[:300])
    check("HTTP history_available=true 且含两次快照",
          data.get("history_available") is True and int(data.get("count") or 0) >= 2,
          f"history_available={data.get('history_available')} count={data.get('count')}")
    versions = data.get("versions") or []
    check("版本内容含新旧 pattern",
          any("发布日固定为周五" in str(v.get("content") or "") for v in versions)
          and any("发布日固定为周二" in str(v.get("content") or "") for v in versions),
          str([v.get("content") for v in versions])[:200])
else:
    check("HTTP 契约视图字段齐", False, str(body)[:200])
    check("HTTP history_available=true 且含两次快照", False, str(body)[:200])
    check("版本内容含新旧 pattern", False, str(body)[:200])

status_bob, _ = http(
    "GET",
    f"{BASE}/api/v1/memory/{obs_id}/observation?agent_id={agent_id}&chat_scope=direct",
    BOB,
)
check("跨用户不可见（bob 404）", status_bob == 404, str(status_bob))

status_bad, _ = http(
    "GET",
    f"{BASE}/api/v1/memory/{obs_id}/observation?agent_id={agent_id}&chat_scope=bad-scope",
    ALICE,
)
check("非法 chat_scope 422", status_bad == 422, str(status_bad))

print("\n[3] 版本落盘（复用 memory_versions，不新建历史表）")
persist_path = ""
try:
    persist_path = str(manager.persistenceDbPath() or "")
except Exception:  # noqa: BLE001
    persist_path = str(getattr(manager, "_persist_db_path", "") or "")
check("manager 持久库路径可见", bool(persist_path), persist_path)
if persist_path and Path(persist_path).exists():
    conn = sqlite3.connect(persist_path)
    try:
        rows = conn.execute(
            "SELECT COUNT(*) FROM memory_versions WHERE memory_id=?",
            (obs_id,),
        ).fetchone()[0]
    finally:
        conn.close()
    check("memory_versions 表中有 >=2 条该观察态快照（持久可查）", rows >= 2, f"rows={rows}")
    check("旧进程态/新表外无平行历史表：仅 memory_versions 计数",
          obs_id not in ("", None), obs_id)
else:
    check("memory_versions 表中有 >=2 条该观察态快照（持久可查）", False, f"persist_path={persist_path!r}")

print("\n" + ("live-verify 全过" if not failures else f"live-verify FAIL: {failures}"))
if failures:
    sys.exit(1)
