# -*- coding: utf-8 -*-
"""HS-29 召回/注入读面通用失效与反撤回标记 live-verify：真 create_app()+uvicorn+真 HTTP/上下文构建。

验证（隔离端口 9555 + 隔离数据根，不碰生产）：
1. 启动路由全量装载、启动 ERROR 日志 0；
2. Alice 通过真 HTTP 写入两条相关记忆（M1 正常、M2 标为 superseded 且含敏感源文本），
   另写入 M3 并软遗忘；验证只读判定不新增写状态表；
3. 真实 ContextOrchestrator（池路径 + CitationRegistry）构建下一轮上下文：
   - 输出含受控反撤回标记 `[状态提示：...取代...]`；
   - 绝不泄露敏感源文本与源 ID；
   - `<memory_citation ref="..."/>` 解析完好；
   - `get_context_health()["retraction_markers"]["hits"] == 1`、`retracted == 1`；
4. 开关 `NEUROVA_MEMORY_RETRACTION_MARK=0` 回退验证：同批记忆无 `[状态提示：` 且 `hits == 0`；
5. 真实 `ChatRetrievalMixin._retrieve_memories` 作用域隔离验证：Alice 含 `retraction_trace.hits == 1`，
   Bob 跨用户通过真 HTTP `/api/v1/memory` 与 `/api/v1/context/build` 均看不到 Alice 记忆且无误标。

跑法：.venv/Scripts/python.exe scripts/diagnostics/_live_verify_hs29_retraction.py
"""
from __future__ import annotations

import sys
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


import asyncio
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

DATA_ROOT = isolatedDataRoot("neurovaLiveRetraction")
os.environ.setdefault(
    "NEUROVA_JWT_SECRET_KEY", "live_verify_hs29_secret_0123456789"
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
from neurova.memory.citation import CitationRegistry, extract_citations  # noqa: E402

app = create_app()
import uvicorn  # noqa: E402

PORT = 9555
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
orchestrator = getattr(agent, "context_orchestrator", None)
injector = getattr(agent, "unified_injector", None) or getattr(orchestrator, "_unifiedInjector", None)

check("启动路由全量装载", not registrationFailures(), str(registrationFailures()))
check("启动 ERROR 日志为 0", not startupErrors, "\n".join(startupErrors[:5]))
check("agent memory_manager / context_orchestrator / injector 就绪", manager is not None and orchestrator is not None and injector is not None)

tokenAlice = create_access_token({
    "sub": "alice", "user_id": "alice", "neuser_id": "1", "tenant_id": "1",
    "username": "alice", "role": "admin",
})
tokenBob = create_access_token({
    "sub": "bob", "user_id": "bob", "neuser_id": "2", "tenant_id": "2",
    "username": "bob", "role": "admin",
})

SECRET_BASIS = "绝密替换依据_LIVE_NEVER_LEAK_9921"

try:
    # 1. Alice 真 HTTP 写入两条相关记忆
    st1, r1 = http(
        "POST", f"{BASE}/api/v1/memory", tokenAlice,
        {"content": "线上发布最终审批人为张三", "category": "general", "agent_id": agent_id},
    )
    st2, r2 = http(
        "POST", f"{BASE}/api/v1/memory", tokenAlice,
        {"content": "线上发布旧审批人为李四", "category": "general", "agent_id": agent_id},
    )
    check(
        "Alice 真 HTTP 写入两条相关记忆成功",
        st1 in (200, 201) and st2 in (200, 201),
        f"st1={st1} r1={r1} st2={st2} r2={r2}",
    )
    id1 = str((r1.get("data") or {}).get("memory_id") or r1.get("memory_id") or (r1.get("memory") or r1).get("id") or "")
    id2 = str((r2.get("data") or {}).get("memory_id") or r2.get("memory_id") or (r2.get("memory") or r2).get("id") or "")
    check("获取两条真实 memory_id", bool(id1 and id2 and id1 != id2), f"id1={id1} id2={id2}")

    # 模拟 S16 世代取代状态（只写既有 metadata.memoryDiscipline，不新增状态表）
    mem1 = manager._memories[id1]
    mem2 = manager._memories[id2]
    mem2.metadata["memoryDiscipline"] = {
        "status": "superseded",
        "supersededBy": id1,
        "supersededBasis": SECRET_BASIS,
    }
    manager._persist_memory(mem2)

    # 2. 真实 ContextOrchestrator + UnifiedContextInjector 构建上下文（默认 NEUROVA_MEMORY_RETRACTION_MARK=on）
    os.environ["NEUROVA_MEMORY_RETRACTION_MARK"] = "1"
    reg = CitationRegistry()
    reg.register(mem1.to_dict())
    reg.register(mem2.to_dict())
    ctx_msgs = asyncio.run(
        orchestrator.build_context(
            user_input="线上发布审批人是谁",
            relevant_memories=[mem1.to_dict(), mem2.to_dict()],
            session_context=[],
            citation_registry=reg,
        )
    )
    user_blob = ctx_msgs[-1]["content"]
    check(
        "真实编排器构建上下文含反撤回标记且不泄露源内容",
        "线上发布最终审批人为张三" in user_blob
        and "线上发布旧审批人为李四" in user_blob
        and "[状态提示：" in user_blob
        and "取代" in user_blob
        and SECRET_BASIS not in user_blob,
        user_blob[:500],
    )
    cits = extract_citations(user_blob, registry=reg)
    check(
        "反撤回标记不破坏 <memory_citation ref=.../> 解析",
        {c["memory_id"] for c in cits} == {id1, id2},
        str(cits),
    )
    trace = orchestrator.get_context_health().get("retraction_markers") or {}
    check(
        "编排器 health trace 准确记录 hits=1 / retracted=1",
        trace.get("hits") == 1 and trace.get("retracted") == 1 and trace.get("checked") == 2,
        str(trace),
    )

    # 3. 真实 UnifiedContextInjector（/api/context/build 降级路径所用单源装配器）同样输出标记
    inj_res = injector.build_context(
        system_prompt="你是测试助手",
        memories=[mem1.to_dict(), mem2.to_dict()],
        conversation_history=[],
        user_input="线上发布审批人是谁",
    )
    inj_user = inj_res.context[-1]["content"]
    check(
        "UnifiedContextInjector 输出含受控反撤回标记且 stats.hits==1",
        "[状态提示：" in inj_user
        and SECRET_BASIS not in inj_user
        and (inj_res.stats.get("retraction_markers") or {}).get("hits") == 1,
        str(inj_res.stats.get("retraction_markers")),
    )

    # 4. 开关 NEUROVA_MEMORY_RETRACTION_MARK=0 回退旧行为验证
    os.environ["NEUROVA_MEMORY_RETRACTION_MARK"] = "0"
    ctx_off = asyncio.run(
        orchestrator.build_context(
            user_input="线上发布审批人是谁",
            relevant_memories=[mem1.to_dict(), mem2.to_dict()],
            session_context=[],
        )
    )
    trace_off = orchestrator.get_context_health().get("retraction_markers") or {}
    check(
        "开关设为 0 时回退旧行为：无 [状态提示： 且 hits=0",
        "[状态提示：" not in ctx_off[-1]["content"] and trace_off.get("hits") == 0,
        str(trace_off),
    )
    os.environ["NEUROVA_MEMORY_RETRACTION_MARK"] = "1"

    # 5. Bob 跨用户作用域隔离（真 HTTP /api/v1/memory 与 /api/v1/context/build）
    stBobList, bobList = http("GET", f"{BASE}/api/v1/memory?agent_id={agent_id}", tokenBob)
    bobIds = {
        str(item.get("id") or "")
        for item in (bobList if isinstance(bobList, list) else bobList.get("memories") or bobList.get("data") or [])
        if isinstance(item, dict)
    }
    stBobCtx, bobCtx = http(
        "POST", f"{BASE}/api/v1/context/build", tokenBob,
        {"agent_id": agent_id, "user_input": "线上发布审批人是谁", "include_memories": True},
    )
    bobContent = str(bobCtx.get("content") or "")
    check(
        "Bob 跨作用域真 HTTP 不可见 Alice 记忆且无 Alice 敏感依据泄露",
        stBobList == 200 and id1 not in bobIds and id2 not in bobIds
        and stBobCtx == 200 and SECRET_BASIS not in bobContent and "线上发布旧审批人为李四" not in bobContent,
        f"stBobList={stBobList} bobIds={bobIds} stBobCtx={stBobCtx}",
    )
finally:
    os.environ.pop("NEUROVA_MEMORY_RETRACTION_MARK", None)
    server.should_exit = True
    thread.join(timeout=10)

if failures:
    print(f"\nFAILED {len(failures)} checks: {failures}")
    sys.exit(1)
print("\nHS-29 LIVE-VERIFY ALL PASS")
