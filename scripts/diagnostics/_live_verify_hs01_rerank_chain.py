# -*- coding: utf-8 -*-
"""HS-01 重排降级链与本地词法开关 live-verify：真 create_app() + uvicorn + 真 HTTP。

验证（隔离端口/数据根，不碰生产；外部重排 provider 是注入扩展点，用脚本内确定性
桩 runner 模拟主/备成功与全挂——链路本身走真引擎/真 HTTP/trace）：
1. 启动路由全量装载、ERROR 日志 0；默认引擎重排为 local_rank（lexical=False）；
2. 写入记忆 → 默认 HTTP 搜索 200，trace.reranker.method=local_rank；
3. 成员链：env 配置 primary + backup，primary 抛错 → HTTP 仍 200，trace.reranker
   member=backup / failedMembers 含 primary / cooldownRemaining.primary>0；连续第二次
   搜索 primary 未重试（冷却生效）；
4. 全挂：primary+backup 都抛错 → HTTP 仍 200（退化融合序），trace.reranker
   method=degraded / note=all_members_failed；
5. 本地词法显式档：NEUROVA_MEMORY_RERANK_LEXICAL=1 → 重建默认重排器后 HTTP 搜索
   trace.reranker.lexical=True（默认 False，E1 门控 0 回归保持显式档）。

跑法：.venv/Scripts/python.exe scripts/diagnostics/_live_verify_hs01_rerank_chain.py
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

DATA_ROOT = isolatedDataRoot("neurovaLiveRerankChain")
os.environ.setdefault(
    "NEUROVA_JWT_SECRET_KEY", "live_verify_hs01_secret_0123456789"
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

PORT = 9547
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
engine = getattr(getattr(agent, "memory_agent", None), "recall_engine", None) or getattr(
    agent, "recall_engine", None
)
check("启动路由全量装载", not registrationFailures(), str(registrationFailures()))
check("启动 ERROR 日志为 0", not startupErrors, "\n".join(startupErrors[:5]))
check("recall_engine 已装配且有默认重排器", engine is not None and callable(getattr(engine, "_reranker_fn", None)))

ALICE = create_access_token(
    data={"sub": "alice", "username": "alice", "role": "admin",
          "neuser_id": "alice", "tenant_id": "default"}
)

print("\n[1] 写入记忆 + 默认 HTTP 搜索（local_rank / lexical=False）")
for content in ("重排测试方案甲：预算审批流程 重排测试", "重排测试方案乙：报销审批流程 重排测试"):
    status, body = http(
        "POST", f"{BASE}/api/v1/memory?agent_id={agent_id}", ALICE,
        {"content": content, "metadata": {}, "auto_classify": False},
    )
    check("HTTP 写入记忆 200", status == 200, f"{status} {str(body)[:200]}")

SEARCH_URL = f"{BASE}/api/v1/enhanced-memory-search/search"


def search():
    return http("POST", SEARCH_URL, ALICE, {"query": "重排测试", "top_k": 5, "chat_scope": "direct"})


status, body = search()
data = (body or {}).get("data") or {}
trace = data.get("trace") or {}
rerankerTrace = trace.get("reranker") or {}
check("默认搜索 200 且命中", status == 200 and bool(data.get("results")), f"{status} {str(body)[:220]}")
check("默认 trace.reranker.method=local_rank 且 lexical=False",
      rerankerTrace.get("method") == "local_rank" and rerankerTrace.get("lexical") is False,
      str(rerankerTrace))

print("\n[2] 成员链 failover + 冷却（外部 provider 为注入桩，链路走真引擎/HTTP）")
import neurova.knowledge.rerank.rerank_factory as rerankFactory  # noqa: E402
from neurova.cognitive_layers.memory_layer import neurova_recall as nr  # noqa: E402

originalBuildRunner = rerankFactory.buildRunner
originalReranker = engine._reranker_fn
calls = []
mode = {"allFail": False}


class _StubRunner:
    def __init__(self, name):
        self.name = name

    def rerank(self, query, docs):
        calls.append(self.name)
        if mode["allFail"] or self.name == "primary":
            raise RuntimeError(f"{self.name} down")
        return [
            {"index": int(doc.get("index", pos)), "score": float(len(docs) - pos), "doc": doc}
            for pos, doc in enumerate(docs)
        ]


def _fakeBuildRunner(config, providerResolver=None):
    name = str(config.get("rerank_provider") or "")
    return _StubRunner(name), "model", None


rerankFactory.buildRunner = _fakeBuildRunner
try:
    os.environ["NEUROVA_MEMORY_RERANK"] = "model"
    os.environ["NEUROVA_MEMORY_RERANK_PROVIDER"] = "primary"
    os.environ["NEUROVA_MEMORY_RERANK_FALLBACK_PROVIDERS"] = "backup"
    os.environ["NEUROVA_MEMORY_RERANK_COOLDOWN_SECONDS"] = "30"
    engine._reranker_fn = nr.buildMemoryReranker()

    status, body = search()
    data = (body or {}).get("data") or {}
    trace = data.get("trace") or {}
    rr = trace.get("reranker") or {}
    check("成员链 failover：搜索仍 200", status == 200 and bool(data.get("results")), f"{status} {str(body)[:200]}")
    check("trace.reranker member=backup / failedMembers 含 primary / 冷却记 primary",
          rr.get("method") == "model" and rr.get("member") == "backup"
          and "primary" in (rr.get("failedMembers") or [])
          and float((rr.get("cooldownRemaining") or {}).get("primary", 0)) > 0,
          str(rr)[:300])

    calls.clear()
    search()
    check("冷却期内不重打 primary（仅 backup 被调）", calls == ["backup"], str(calls))

    print("\n[3] 全挂降级：融合序 + degraded note")
    mode["allFail"] = True
    engine._reranker_fn = nr.buildMemoryReranker()  # 新链（旧冷却不影响结果判断）
    status, body = search()
    data = (body or {}).get("data") or {}
    trace = data.get("trace") or {}
    rr = trace.get("reranker") or {}
    check("全挂：搜索仍 200 且结果非空（退化融合序）",
          status == 200 and bool(data.get("results")), f"{status} {str(body)[:200]}")
    check("全挂：trace.reranker method=degraded / note=all_members_failed",
          rr.get("method") == "degraded" and "all_members_failed" in str(rr.get("note") or ""),
          str(rr)[:300])
finally:
    rerankFactory.buildRunner = originalBuildRunner
    mode["allFail"] = False
    for key in (
        "NEUROVA_MEMORY_RERANK", "NEUROVA_MEMORY_RERANK_PROVIDER",
        "NEUROVA_MEMORY_RERANK_FALLBACK_PROVIDERS", "NEUROVA_MEMORY_RERANK_COOLDOWN_SECONDS",
    ):
        os.environ.pop(key, None)
    engine._reranker_fn = originalReranker

print("\n[4] 本地词法显式档（默认 False，显式 1 生效）")
originalReranker = engine._reranker_fn
try:
    os.environ["NEUROVA_MEMORY_RERANK_LEXICAL"] = "1"
    engine._reranker_fn = nr.buildMemoryReranker()
    status, body = search()
    data = (body or {}).get("data") or {}
    rr = (data.get("trace") or {}).get("reranker") or {}
    check("显式词法档：搜索 200 且 trace.reranker.lexical=True",
          status == 200 and rr.get("method") == "local_rank" and rr.get("lexical") is True,
          str(rr))
finally:
    os.environ.pop("NEUROVA_MEMORY_RERANK_LEXICAL", None)
    engine._reranker_fn = originalReranker

print("\n" + ("live-verify 全过" if not failures else f"live-verify FAIL: {failures}"))
if failures:
    sys.exit(1)
