# -*- coding: utf-8 -*-
"""HS-14 生产入口 LLM 反思路径 live-verify：真 create_app()+uvicorn+HTTP reflect。

验证（隔离端口 9569 + 隔离数据根，不碰生产，不接付费模型）：
1. 启动路由全量装载、启动 ERROR 日志 0；
2. 真 HTTP 写入一条同作用域记忆；
3. 给真 agent 注入同步 chat 假客户端（返回合法 JSON 引用），真 HTTP
   POST /api/v1/memory/reflect → 200 answered 且答案来自 LLM（非确定性拼接）；
4. HS-16 LLM 账本出现 purpose=reflect 记录（默认 metadata-only 不存原文）；
5. 无 agent 回调时确定性证据拼接路径仍可用（不回归）。

跑法：.venv/Scripts/python.exe scripts/diagnostics/_live_verify_hs14_reflect_llm_wiring.py
"""
from __future__ import annotations

import sys
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


import json
import logging
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

for _proxy in (
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy",
):
    os.environ.pop(_proxy, None)

from tests.manual._liveVerifyIsolation import isolatedDataRoot  # noqa: E402

DATA_ROOT = isolatedDataRoot("neurovaLiveReflectLlm")
os.environ.setdefault("NEUROVA_JWT_SECRET_KEY", "live_verify_hs14_secret_0123456789")
os.environ["NEUROVA_LLM_LEDGER_DB"] = str(DATA_ROOT / "llm_ledger_live.db")
os.environ["NEUROVA_MEMORY_REFLECT"] = "on"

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
from neurova.cognitive_layers.memory_layer.llm_request_ledger import (  # noqa: E402
    getLlmRequestLedgerStore,
)

app = create_app()
import uvicorn  # noqa: E402

PORT = 9569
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
check("启动路由全量装载", not registrationFailures(), str(registrationFailures()))
check("启动 ERROR 日志为 0", not startupErrors, "\n".join(startupErrors[:5]))
check("真 agent 就绪", agent is not None)

token = create_access_token({
    "sub": "alice", "user_id": "alice", "neuser_id": "tenant-hs14",
    "tenant_id": "tenant-hs14", "username": "alice", "role": "admin",
})
params = f"agent_id={urllib.parse.quote(agent_id)}&chat_scope=direct"
scope = (str(agent_id), "tenant-hs14", "alice", "direct")

CALLS: list = []


class FakeReflectClient:
    async def chat(self, messages, **kwargs):
        prompt = messages[-1]["content"]
        CALLS.append(prompt)
        ids = re.findall(r"^- \[([^\]]+)\]", prompt, re.M)
        evidenceId = ids[0] if ids else "missing"
        return SimpleNamespace(content=json.dumps({
            "answer": "LLM 真链路反思答案：报销审批需要直属上级与财务双签",
            "based_on": [evidenceId],
            "abstain": False,
            "confidence": 0.93,
            "reason": "",
        }, ensure_ascii=False))


originalLlm = getattr(agent, "llm_client", None)
try:
    stWrite, bodyWrite = http(
        "POST", f"{BASE}/api/v1/memory?{params}", token,
        {"content": "报销审批需要直属上级与财务双签", "memory_type": "episodic"},
    )
    check(
        "真 HTTP 写入同作用域记忆",
        stWrite in (200, 201) and bodyWrite.get("code") == 0,
        f"st={stWrite} body={bodyWrite}",
    )

    agent.llm_client = FakeReflectClient()
    stReflect, bodyReflect = http(
        "POST", f"{BASE}/api/v1/memory/reflect?{params}", token,
        {"question": "报销审批流程是什么"},
    )
    data = bodyReflect.get("data") or {}
    check(
        "真 HTTP reflect 走 agent LLM 并返回合法引用答案",
        stReflect == 200 and data.get("status") == "answered"
        and "LLM 真链路反思答案" in str(data.get("answer") or "")
        and bool(data.get("based_on")) and len(CALLS) == 1,
        f"st={stReflect} data={data} calls={len(CALLS)}",
    )
    entries = getLlmRequestLedgerStore().listEntries(scope=scope, limit=20)
    reflectEntries = [e for e in entries if e.get("purpose") == "reflect"]
    check(
        "HS-16 账本出现 purpose=reflect 且默认无 prompt 原文",
        bool(reflectEntries)
        and all(not e.get("prompt") and not e.get("reply") for e in reflectEntries)
        and "报销审批" not in json.dumps(reflectEntries, ensure_ascii=False, default=str),
        str(reflectEntries[:2]),
    )

    # 无 LLM 回调时回落确定性证据拼接（不回归）
    agent.llm_client = None
    stDet, bodyDet = http(
        "POST", f"{BASE}/api/v1/memory/reflect?{params}", token,
        {"question": "报销审批流程是什么"},
    )
    det = bodyDet.get("data") or {}
    check(
        "无 LLM 回调确定性证据拼接仍可用",
        stDet == 200 and det.get("status") == "answered"
        and "直属上级" in str(det.get("answer") or ""),
        f"st={stDet} data={det}",
    )
finally:
    agent.llm_client = originalLlm
    try:
        server.should_exit = True
    except Exception:  # noqa: BLE001
        pass
    thread.join(timeout=10)

print(f"\n{'ALL PASS' if not failures else 'FAILED: ' + ', '.join(failures)}")
sys.exit(1 if failures else 0)
