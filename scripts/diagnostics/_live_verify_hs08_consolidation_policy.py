# -*- coding: utf-8 -*-
"""HS-08 巩固策略配置面 live-verify：真 create_app()+uvicorn+真 HTTP/治理设置文件。

验证（隔离端口/数据根，不碰生产）：
1. 启动路由全量装载、ERROR 日志 0；
2. 真 HTTP GET 默认策略 = sleep_induction 具名常量（无覆写）；
3. 真 HTTP PUT 设 policy（mission/maxSchemasPerCycle/maxCandidates/tokenBudget）→
   GET 回读生效、跨用户 bob 仍为默认（作用域门）；非法配置 400；
4. 真 HTTP 设下的 policy 被归纳入口读取：runInductionPhase→runSleepInduction stats
   体现 maxSchemasPerCycle=2（10 簇只出 2 schema、顺延 8）、policies 记 source=override、
   mission 仅进本作用域提示词；
5. 真 HTTP DELETE 清空 → 回退默认常量。

跑法：.venv/Scripts/python.exe scripts/diagnostics/_live_verify_hs08_consolidation_policy.py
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

DATA_ROOT = isolatedDataRoot("neurovaLiveConsolidationPolicy")
os.environ.setdefault(
    "NEUROVA_JWT_SECRET_KEY", "live_verify_hs08_secret_0123456789"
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
    registrationFailures,
)

app = create_app()
import uvicorn  # noqa: E402

PORT = 9550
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
check("启动路由全量装载", not registrationFailures(), str(registrationFailures()))
check("启动 ERROR 日志为 0", not startupErrors, "\n".join(startupErrors[:5]))

ALICE = create_access_token(
    data={"sub": "alice", "username": "alice", "role": "admin",
          "neuser_id": "alice", "tenant_id": "default"}
)
BOB = create_access_token(
    data={"sub": "bob", "username": "bob", "role": "user",
          "neuser_id": "bob", "tenant_id": "default"}
)

from neurova.cognitive_layers.memory_layer import sleep_induction as si  # noqa: E402
from neurova.cognitive_layers.memory_layer.consolidation_policy import (  # noqa: E402
    scopePolicyKey,
)
from neurova.cognitive_layers.memory_layer.dependency_graph import DependencyGraph  # noqa: E402

scope = (agent_id, "alice", "alice", "direct")
key = scopePolicyKey(scope)
POLICY_URL = f"{BASE}/api/v1/memory/consolidation-policy?agent_id={agent_id}&chat_scope=direct"

print("\n[1] HTTP GET 默认策略 = 具名常量（无覆写）")
status, body = http("GET", POLICY_URL, ALICE)
data = (body or {}).get("data") or {}
policy = data.get("policy") or {}
check("GET 默认策略 200 且回退具名常量",
      status == 200 and policy.get("overridden") is False
      and policy.get("maxSchemasPerCycle") == si.INDUCTION_MAX_SCHEMAS_PER_CYCLE
      and policy.get("maxCandidates") == si.INDUCTION_MAX_CANDIDATES
      and policy.get("tokenBudget") is None and not policy.get("mission"),
      f"{status} {str(policy)[:220]}")

print("\n[2] HTTP PUT 设 policy（作用域门/非法 400/跨用户默认）")
newPolicy = {
    "mission": "只归纳部署与发布规范",
    "maxSchemasPerCycle": 2,
    "maxCandidates": 50,
    "tokenBudget": 10000,
}
statusPut, bodyPut = http("PUT", POLICY_URL, ALICE, newPolicy)
putData = (bodyPut or {}).get("data") or {}
putPolicy = putData.get("policy") or {}
check("PUT 策略 200 且生效值回传",
      statusPut == 200 and putPolicy.get("mission") == "只归纳部署与发布规范"
      and putPolicy.get("maxSchemasPerCycle") == 2
      and putPolicy.get("maxCandidates") == 50
      and putPolicy.get("tokenBudget") == 10000 and putPolicy.get("overridden") is True,
      f"{statusPut} {str(putPolicy)[:240]}")

statusGet, bodyGet = http("GET", POLICY_URL, ALICE)
getPolicy = ((bodyGet or {}).get("data") or {}).get("policy") or {}
check("GET 回读覆写一致",
      statusGet == 200 and getPolicy.get("maxSchemasPerCycle") == 2
      and getPolicy.get("mission") == "只归纳部署与发布规范",
      str(getPolicy)[:220])

BOB_URL = f"{BASE}/api/v1/memory/consolidation-policy?agent_id={agent_id}&chat_scope=direct"
statusBob, bodyBob = http("GET", BOB_URL, BOB)
bobPolicy = ((bodyBob or {}).get("data") or {}).get("policy") or {}
check("跨用户 bob 读到自己作用域默认（不见 alice 策略）",
      statusBob == 200 and bobPolicy.get("overridden") is False
      and bobPolicy.get("maxSchemasPerCycle") == si.INDUCTION_MAX_SCHEMAS_PER_CYCLE
      and not bobPolicy.get("mission"),
      f"{statusBob} {str(bobPolicy)[:200]}")

statusBad, _ = http("PUT", POLICY_URL, ALICE, {"maxSchemasPerCycle": 0})
check("非法配置写面 400", statusBad == 400, str(statusBad))

print("\n[3] 触发归纳（runInductionPhase→runSleepInduction）stats 体现 HTTP 设下的 cap")
rows = []
for idx in range(10):
    base = [1.0 if j == idx else 0.0 for j in range(10)]
    near = list(base)
    near[0] = 0.1 if idx != 0 else near[0]
    near[idx] = 0.99
    rows.append({
        "id": f"p{idx}a", "content": f"部署规范日常事实{idx}甲",
        "embedding": base, "lifecycle_stage": "active",
        "memory_type": "semantic", "category": "general",
        "agent_id": agent_id, "neuser_id": "alice", "user_id": "alice",
        "temperature": 50.0,
    })
    rows.append({
        "id": f"p{idx}b", "content": f"部署规范日常事实{idx}乙",
        "embedding": near, "lifecycle_stage": "active",
        "memory_type": "semantic", "category": "general",
        "agent_id": agent_id, "neuser_id": "alice", "user_id": "alice",
        "temperature": 50.0,
    })


class _FakeManager:
    def get_all_memories(self, scoped=False):
        return list(rows)


prompts: list = []


def _llm(prompt: str) -> str:
    prompts.append(prompt)
    idx = len(prompts)
    return json.dumps({"name": f"策略模式{idx}", "pattern": f"部署规律{idx}"}, ensure_ascii=False)


os.environ["NEUROVA_SLEEP_INDUCTION"] = "1"
phase = si.runInductionPhase(_FakeManager(), _llm, graph=DependencyGraph(), scope=scope)
induction = phase.get("induction") or {}
check("HTTP 设的 cap 在归纳 stats 生效（schemas=2/deferred=8/max_schemas=2）",
      induction.get("schemas") == 2 and induction.get("deferred") == 8
      and induction.get("max_schemas") == 2 and len(prompts) == 2,
      f"schemas={induction.get('schemas')} deferred={induction.get('deferred')} "
      f"max={induction.get('max_schemas')} calls={len(prompts)}")
statsPolicy = (induction.get("policies") or {}).get(key) or {}
check("stats.policies 记实际生效值（source=override/cap=2/tokenBudget=10000）",
      statsPolicy.get("source") == "override"
      and statsPolicy.get("maxSchemasPerCycle") == 2
      and statsPolicy.get("tokenBudget") == 10000
      and statsPolicy.get("missionSet") is True,
      str(statsPolicy))
check("mission 进入本作用域归纳提示词",
      len(prompts) == 2 and all("只归纳部署与发布规范" in p for p in prompts),
      str(prompts[:1])[:220])
check("token 预算使用被记录",
      (induction.get("token_used") or {}).get(key, 0) > 0,
      str(induction.get("token_used")))

print("\n[4] HTTP DELETE 清空 → 回退默认常量")
statusDel, bodyDel = http("DELETE", POLICY_URL, ALICE)
delPolicy = ((bodyDel or {}).get("data") or {}).get("policy") or {}
check("DELETE 清空 200 且回退默认",
      statusDel == 200 and delPolicy.get("overridden") is False
      and delPolicy.get("maxSchemasPerCycle") == si.INDUCTION_MAX_SCHEMAS_PER_CYCLE
      and not delPolicy.get("mission"),
      f"{statusDel} {str(delPolicy)[:220]}")

print("\n" + ("live-verify 全过" if not failures else f"live-verify FAIL: {failures}"))
if failures:
    sys.exit(1)
