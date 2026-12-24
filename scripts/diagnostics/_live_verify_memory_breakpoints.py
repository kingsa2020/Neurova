# -*- coding: utf-8 -*-
"""四断点修复 live-verify：真 create_app() + uvicorn + 真 HTTP/真管线自证。

验证四件事（复评 §0.3 断点 1–4）：
1. C3/C4 常驻答案接活聊天（HTTP 写记忆 → 真 refresh → 真 ChatPipeline._retrieve_memories 短路）；
2. 版本快照生产落盘（post_chat 快照 → memory_versions DB 行 → HTTP 版本读面 → 新连接重载）；
3. D8 自动调参 HTTP 端点走冻结重放（evaluation=frozen_replay）；
4. RRF 次级通道参与排序（真引擎实例）。

隔离：isolatedDataRoot + 127.0.0.1:9539 + 真 token，不触碰生产数据/服务。
跑法：.venv/Scripts/python.exe scripts/diagnostics/_live_verify_memory_breakpoints.py
"""
from __future__ import annotations

import sys
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


import asyncio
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

DATA_ROOT = isolatedDataRoot("neurovaLiveBreakpoints")
os.environ.setdefault(
    "NEUROVA_JWT_SECRET_KEY", "live_verify_breakpoints_secret_0123456789"
)
os.environ["NEUROVA_STANDING_ANSWERS"] = "on"

failures: list = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  PASS " if cond else "  FAIL ") + name + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        failures.append(name)


startupErrors: list = []
providerRouteSeen = []
registeredLog = []


class _LogProbe(logging.Handler):
    def emit(self, record):
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001
            return
        if record.levelno >= logging.ERROR:
            startupErrors.append(msg)
        if "Registered router: /v1/providers" in msg or "providers" in msg and "Registered router" in msg:
            providerRouteSeen.append(msg)
        if "Registered " in msg and "endpoint routers" in msg:
            registeredLog.append(msg)


logging.getLogger().addHandler(_LogProbe())


def http(method: str, url: str, token: str, body=None, timeout: int = 300):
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

from neurova.api.app import create_app, get_app_state  # noqa: E402
from neurova.api.auth import create_access_token  # noqa: E402
from neurova.api.endpoints import (  # noqa: E402
    ENDPOINT_MODULES,
    defaultAgentId,
    get_agent_instance,
    registrationFailures,
)

app = create_app()
import uvicorn  # noqa: E402

PORT = 9539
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
print(f"agent_id={agent_id} agent={bool(agent)} memory_manager={bool(getattr(agent, 'memory_manager', None))}")
check("启动路由全量装载", not registrationFailures(), str(registrationFailures()))
check("启动 ERROR 日志为 0", not startupErrors, "\n".join(startupErrors[:5]))

TOKEN = create_access_token(
    data={
        "sub": "alice",
        "username": "alice",
        "role": "admin",
        "neuser_id": "alice",
        "tenant_id": "default",
    }
)

status_p, body_p = http("GET", f"{BASE}/api/v1/providers", TOKEN)
check(
    "providers 路由已注册（HTTP 可达）",
    status_p == 200,
    f"status={status_p} body={str(body_p)[:120]}",
)

print("\n[1] C3/C4 常驻答案接活聊天（HTTP 写入 → 真 refresh → 真 ChatPipeline._retrieve_memories）")
status, body = http(
    "POST",
    f"{BASE}/api/v1/memory?agent_id={agent_id}",
    TOKEN,
    {"content": "用户偏好使用暗色主题", "auto_classify": False},
)
print(f"  POST /api/v1/memory status={status} body_keys={sorted(body.keys()) if isinstance(body, dict) else body}")
mem_id = (((body or {}).get("data") or {}).get("memory_id")) if isinstance(body, dict) else None
check("HTTP 创建记忆 200 + memory_id", status == 200 and bool(mem_id), f"{status} {str(body)[:200]}")

from neurova.agent.chat_pipeline import ChatContext  # noqa: E402
from neurova.collaboration.memory_scope import turnScopeContext  # noqa: E402
from neurova.cognitive_layers.memory_layer import standing_answers as sa  # noqa: E402

manager = agent.memory_manager
manager.set_request_scope(neuser_id="alice", user_id="alice")
try:
    topics = sa.refreshStandingAnswers(manager, chat_scope="direct") if mem_id else []
    print(f"  refreshStandingAnswers topics={topics}")
    check("refresh 写出常驻答案", bool(topics), str(topics))

    def _run_chat_retrieve(query):
        ctx = ChatContext(user_input=query, metadata={"user_id": "alice"})
        asyncio.run(agent.chat_pipeline._retrieve_memories(
            ctx, turnScopeContext(ctx.metadata, ctx.session_id),
        ))
        return ctx

    ctx = _run_chat_retrieve("我的暗色主题偏好是什么")
    rows = ctx.relevant_memories or []
    text = rows[0].get("content", "") if rows else ""
    check(
        "真聊天检索链命中常驻答案（短路检索）",
        bool(rows) and rows[0].get("metadata", {}).get("standing_answer") is True
        and "暗色主题" in text and (ctx.metadata or {}).get("retrieval_source") == "standing_answer",
        f"rows={rows[:1]} meta={ctx.metadata}",
    )

    print("\n[2] 版本快照生产落盘 + HTTP 版本读面")
    step_result = asyncio.run(agent.post_chat_pipeline._step_version_snapshot("用户偏好使用暗色主题"))
    history = agent.version_control.get_version_history(mem_id) if mem_id else []
    print(f"  post_chat snapshot returned={step_result} in_memory_history={len(history)}")
    check("post_chat 快照写入 version_control", bool(history), str(step_result))
    db_rows = 0
    if mem_id:
        try:
            db_rows = manager._persist_conn.execute(
                "SELECT COUNT(*) FROM memory_versions WHERE memory_id = ?", (mem_id,)
            ).fetchone()[0]
        except Exception as exc:  # noqa: BLE001
            print(f"  DB query error: {exc}")
    check("memory_versions 行已落持久库", db_rows >= 1, f"db_rows={db_rows}")
    status_v, body_v = http(
        "GET",
        f"{BASE}/api/v1/memory/{mem_id}/versions?agent_id={agent_id}&chat_scope=direct",
        TOKEN,
    )
    print(f"  GET versions status={status_v} count={(body_v.get('data') or {}).get('count') if isinstance(body_v, dict) else None}")
    check(
        "HTTP 版本读面 200 且含快照",
        status_v == 200 and int(((body_v.get("data") or {}).get("count")) or 0) >= 1,
        f"{status_v} {str(body_v)[:200]}",
    )
    if mem_id:
        reloadConn = sqlite3.connect(manager._persist_db_path)
        from neurova.cognitive_layers.memory_layer.version_control import (
            MemoryVersionControl,
            SqliteVersionStorage,
        )

        reloaded = MemoryVersionControl(
            storage=SqliteVersionStorage(reloadConn, threading.RLock())
        )
        reloadedHistory = reloaded.get_version_history(mem_id)
        reloadConn.close()
        check(
            "重启语义：新连接重载 memory_versions 历史",
            len(reloadedHistory) >= 1 and reloadedHistory[0].content,
            f"reloaded={len(reloadedHistory)}",
        )

    print("\n[3] D8 自动调参真 HTTP 端点走冻结重放")
    status_t, body_t = http(
        "POST",
        f"{BASE}/api/v1/memory-settings/settings/tuning/auto",
        TOKEN,
        {"floors": [0.6], "apply": False},
        timeout=300,
    )
    data_t = (body_t or {}).get("data") if isinstance(body_t, dict) else None
    print(f"  tuning status={status_t} data={str(data_t)[:200]}")
    check(
        "调参 HTTP 200 且 evaluation=frozen_replay、候选 mrr 为 float",
        status_t == 200 and isinstance(data_t, dict)
        and data_t.get("evaluation") == "frozen_replay"
        and data_t.get("candidates") and isinstance(data_t["candidates"][0].get("mrr"), float),
        f"{status_t} {str(body_t)[:200]}",
    )

    print("\n[4] RRF 次级通道真引擎（生产类实例）")
    from neurova.cognitive_layers.memory_layer.neurova_recall import (
        NeurovaRecallEngine,
        RecallChannel,
        RecalledMemory,
    )

    rrfEngine = NeurovaRecallEngine(memory_manager=manager, use_plugins=False, fusion_mode="rrf")
    fused = rrfEngine._rrf_fusion(
        [
            RecalledMemory(memory_id="a", content="a"),
            RecalledMemory(memory_id="b", content="b"),
        ],
        {RecallChannel.TEMPERATURE: {"a": 2, "b": 1}},
        {RecallChannel.TEMPERATURE: 0.3},
        limit=5,
    )
    check(
        "次级通道 rank 参与排序（b rank1 在 a rank2 前且分数>0）",
        [m.memory_id for m in fused] == ["b", "a"] and fused[0].score > fused[1].score > 0,
        str([(m.memory_id, round(m.score, 8)) for m in fused]),
    )

    print("\n[5] C4 反撤回（HTTP 删除源 → 真聊天检索链带失效标记）")
    if mem_id:
        status_d, body_d = http(
            "DELETE",
            f"{BASE}/api/v1/memory/{mem_id}?agent_id={agent_id}",
            TOKEN,
        )
        print(f"  DELETE memory status={status_d}")
        ctx2 = _run_chat_retrieve("我的暗色主题偏好是什么")
        rows2 = ctx2.relevant_memories or []
        text2 = rows2[0].get("content", "") if rows2 else ""
        check(
            "源记忆失效后注入带「引用已失效」",
            bool(rows2) and rows2[0].get("metadata", {}).get("standing_answer") is True
            and "引用已失效" in text2,
            f"text={text2[:160]}",
        )
finally:
    try:
        manager.clear_request_scope()
    except Exception:  # noqa: BLE001
        pass
    server.should_exit = True
    thread.join(timeout=10)

print()
if failures:
    print(f"live-verify 未过：{len(failures)} 项")
    for item in failures:
        print(f"  - {item}")
    sys.exit(1)
print("live-verify 全过")
sys.exit(0)
