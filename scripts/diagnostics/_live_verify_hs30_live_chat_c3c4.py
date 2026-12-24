# -*- coding: utf-8 -*-
"""HS-30 C3/C4 活聊天端到端 live-verify：真 create_app()+uvicorn（隔离端口 9557）。

验证（隔离数据根 + 清代理环境变量）：
1. 启动路由全量装载、启动 ERROR 日志 0；
2. Alice 真 HTTP POST /api/v1/memory 写入一条同作用域记忆；
3. 真 HTTP POST /api/context/build 与 /api/context/build/v2：
   - 200 且 sources 含 "memories"，content 含该记忆正文，degraded_reason 为空；
4. Bob（非属主）真 HTTP POST /api/context/build 不可见 Alice 记忆正文；
5. 常驻答案短路与反撤回经真实 MemoryManager + 真实 ChatRetrievalMixin._retrieve_memories +
   真实 ContextOrchestrator 端到端校验（零 MagicMock，零付费模型）。

跑法：.venv/Scripts/python.exe scripts/diagnostics/_live_verify_hs30_live_chat_c3c4.py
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
import urllib.parse
import urllib.request
from datetime import datetime, timezone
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

DATA_ROOT = isolatedDataRoot("neurovaLiveChatC3C4")
os.environ.setdefault(
    "NEUROVA_JWT_SECRET_KEY", "live_verify_hs30_secret_0123456789"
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
    safeUrl = urllib.parse.quote(url, safe=":/?&=%")
    req = urllib.request.Request(safeUrl, method=method)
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

from neurova.agent.chat_pipeline import ChatContext  # noqa: E402
from neurova.agent.chat_retrieval import ChatRetrievalMixin  # noqa: E402
from neurova.agent.memory_retrieval_chain import MemoryRetrievalChain  # noqa: E402
from neurova.api.app import create_app  # noqa: E402
from neurova.api.auth import create_access_token  # noqa: E402
from neurova.api.endpoints import (  # noqa: E402
    defaultAgentId,
    get_agent_instance,
    registrationFailures,
)
from neurova.cognitive_layers.memory_layer import standing_answers as sa  # noqa: E402
from neurova.collaboration.memory_scope import turnScopeContext  # noqa: E402
from neurova.context.builder import ContextBuilder  # noqa: E402
from neurova.context.injector import UnifiedContextInjector  # noqa: E402
from neurova.context.orchestrator import ContextOrchestrator  # noqa: E402

app = create_app()
import uvicorn  # noqa: E402

PORT = 9557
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
    "sub": "alice", "user_id": "alice", "neuser_id": "1", "tenant_id": "1",
    "username": "alice", "role": "admin",
})
tokenBob = create_access_token({
    "sub": "bob", "user_id": "bob", "neuser_id": "2", "tenant_id": "2",
    "username": "bob", "role": "user",
})

MEMORY_TEXT = "发布窗口约定：每周五上午十点进行版本发布"
FROZEN_NOW = datetime(2026, 11, 30, 8, 0, 0, tzinfo=timezone.utc)

try:
    # 1. Alice 真 HTTP 写入记忆
    stAdd, rAdd = http(
        "POST", f"{BASE}/api/v1/memory", tokenAlice,
        {"content": MEMORY_TEXT, "category": "general", "agent_id": agent_id},
    )
    check("Alice 真 HTTP 写入记忆成功", stAdd in (200, 201), f"stAdd={stAdd} rAdd={rAdd}")

    # 2. 真 HTTP /api/context/build 与 /build/v2 返回带记忆来源
    st1, b1 = http(
        "POST", f"{BASE}/api/v1/context/build", tokenAlice,
        {"agent_id": agent_id, "user_input": "发布窗口约定是什么"},
    )
    st2, b2 = http(
        "POST", f"{BASE}/api/v1/context/build/v2", tokenAlice,
        {"agent_id": agent_id, "user_input": "发布窗口约定是什么"},
    )
    check(
        "真 HTTP /api/context/build 返回 sources 含 memories 且 content 含记忆正文",
        st1 == 200 and "memories" in (b1.get("sources") or [])
        and MEMORY_TEXT in str(b1.get("content") or "")
        and not b1.get("degraded_reason"),
        f"st1={st1} sources={b1.get('sources')} degraded={b1.get('degraded_reason')}",
    )
    check(
        "真 HTTP /api/context/build/v2 返回 sources 含 memories 且 content 含记忆正文",
        st2 == 200 and "memories" in (b2.get("sources") or [])
        and MEMORY_TEXT in str(b2.get("content") or "")
        and not b2.get("degraded_reason"),
        f"st2={st2} sources={b2.get('sources')} degraded={b2.get('degraded_reason')}",
    )

    # 3. Bob 跨用户不可见 Alice 记忆
    stBob, bBob = http(
        "POST", f"{BASE}/api/v1/context/build", tokenBob,
        {"agent_id": agent_id, "user_input": "发布窗口约定是什么"},
    )
    check(
        "Bob 跨用户真 HTTP 上下文不泄露 Alice 记忆",
        stBob in (200, 403) and MEMORY_TEXT not in str(bBob.get("content") or ""),
        f"stBob={stBob} content={str(bBob.get('content') or '')[:200]}",
    )

    # 4. 常驻答案短路 + 引用失效反撤回（真实 MemoryManager + 真实 ChatRetrievalMixin + 真实 ContextOrchestrator）
    class _ProbeChain(MemoryRetrievalChain):
        def __init__(self):
            super().__init__()
            self.called = 0

        async def retrieve(self, context):
            self.called += 1
            return await super().retrieve(context)

    class _Retriever(ChatRetrievalMixin):
        def __init__(self, mgr):
            self.chain = _ProbeChain()
            injector = UnifiedContextInjector(memory_manager=mgr, enable_cache=False)
            builder = ContextBuilder(unified_injector=injector)
            agent_obj = SimpleNamespace(
                agent_id=agent_id,
                config=SimpleNamespace(agent_id=agent_id, soul="测试", behavior_rules=[], max_context_tokens=16000, llm_model="test-model"),
                soul="测试",
                memory_manager=mgr,
                context_builder=builder,
                unified_injector=injector,
                growth_log_manager=None,
                current_session_id="sess-hs30-live",
                conversation_history=[],
            )
            self._agent = agent_obj
            self.memory_retrieval_chain = self.chain
            self.trace_manager = None
            self.context_orchestrator = ContextOrchestrator(agent_ref=agent_obj, use_pool=True)

        def _recordKnowledgeLineage(self, ctx, result):
            return None

        def _recordKnowledgeCostInputs(self, ctx):
            return None

    sa.setStandingGate(True)
    with manager.request_scope(neuser_id="1", user_id="alice"):
        src = manager.remember("报销流程旧口径：纸质单审批需财务盖章", memory_type="episodic")
        sa.upsertStandingAnswer(manager, "报销流程", "纸质单审批需财务盖章", [src], now=FROZEN_NOW)
        manager.forget(src)

    retriever = _Retriever(manager)
    ctx = ChatContext(
        user_input="报销流程是什么",
        metadata={
            "user_id": "alice", "neuser_id": "1", "tenant_id": "1",
            "memory_scope": {"neuser_id": "1", "user_id": "alice"}, "chat_scope": "direct",
        },
    )
    scopeCtx = turnScopeContext(ctx.metadata, ctx.session_id)
    with manager.request_scope(neuser_id="1", user_id="alice"):
        asyncio.run(retriever._retrieve_memories(ctx, scopeCtx))
        built = asyncio.run(
            retriever.context_orchestrator.build_context(
                user_input="报销流程是什么",
                relevant_memories=ctx.relevant_memories,
                session_context=[],
            )
        )
    blob = built[-1]["content"]
    hits = retriever.context_orchestrator.get_context_health()["retraction_markers"]["hits"]
    check(
        "真实常驻答案短路零检索 + 引用失效上下文反撤回标记 + health trace hits>=1",
        retriever.chain.called == 0
        and ctx.metadata.get("retrieval_source") == "standing_answer"
        and ("引用已失效" in blob or "[状态提示：" in blob)
        and hits >= 1,
        f"called={retriever.chain.called} src={ctx.metadata.get('retrieval_source')} hits={hits}",
    )
finally:
    sa.setStandingGate(False)
    server.should_exit = True
    thread.join(timeout=10)

if failures:
    print(f"\nFAILED {len(failures)} checks: {failures}")
    sys.exit(1)
print("\nHS-30 LIVE-VERIFY ALL PASS")
