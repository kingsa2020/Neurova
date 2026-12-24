# -*- coding: utf-8 -*-
"""四张卡默认姿态改进 live-verify：真 create_app() + uvicorn + 真 HTTP/真管线。

验证：
1. S16 默认 on：HTTP 三任务写入 → promoted；真 manager.recall 消费 promoted 权重；
   已转正事实单次矛盾只 contested、跨两任务才 superseded；
2. 睡眠归纳默认 on：无 LLM 客户端时 run_induction_cycle 短路并记 skipped_no_llm；
   HTTP /inductions 可读；
3. S1 默认 redact：低风险 PII 脱敏落库、高风险 PII 转待审；聊天写入待审不丢同轮助手记忆；
4. 重排默认本地 rank：生产 recall_engine 装配 reranker，tracer method=local_rank。

隔离：isolatedDataRoot + 127.0.0.1:9540 + 真 token，不触碰生产数据/服务。
跑法：.venv/Scripts/python.exe scripts/diagnostics/_live_verify_memory_cards.py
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

DATA_ROOT = isolatedDataRoot("neurovaLiveCards")
os.environ.setdefault(
    "NEUROVA_JWT_SECRET_KEY", "live_verify_cards_secret_0123456789"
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

from neurova.api.app import create_app  # noqa: E402
from neurova.api.auth import create_access_token  # noqa: E402
from neurova.api.endpoints import (  # noqa: E402
    defaultAgentId,
    get_agent_instance,
    registrationFailures,
)

app = create_app()
import uvicorn  # noqa: E402

PORT = 9540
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
print(f"agent_id={agent_id} agent={bool(agent)} memory_manager={bool(manager)}")
check("启动路由全量装载", not registrationFailures(), str(registrationFailures()))
check("启动 ERROR 日志为 0", not startupErrors, "\n".join(startupErrors[:5]))
check("memory_manager 已装配", manager is not None)

TOKEN = create_access_token(
    data={
        "sub": "alice",
        "username": "alice",
        "role": "admin",
        "neuser_id": "alice",
        "tenant_id": "default",
    }
)


def add_memory(content: str, metadata: dict | None = None):
    return http(
        "POST",
        f"{BASE}/api/v1/memory?agent_id={agent_id}",
        TOKEN,
        {"content": content, "metadata": metadata or {}, "auto_classify": False},
    )


print("\n[1] S16 默认 on：promoted 召回消费 + 已转正事实两任务才失效")
plain = add_memory("用户喜欢深色主题")
plain_id = (((plain[1] or {}).get("data") or {}).get("memory_id")) if plain[0] == 200 else None
check("HTTP 写入普通记忆 200", plain[0] == 200 and bool(plain_id), str(plain)[:200])

promoted_id = None
for task in ("live-a", "live-b", "live-c"):
    status, body = add_memory(
        "用户住在上海", {"session_id": task},
    )
    if status == 200:
        promoted_id = ((body.get("data") or {}).get("memory_id")) or promoted_id
check("HTTP 三任务写入 200", bool(promoted_id), str(promoted_id))

with manager.request_scope(neuser_id="alice", user_id="alice"):
    row = manager.get_memory(promoted_id) if promoted_id else None
    disc = ((row or {}).get("metadata") or {}).get("memoryDiscipline") or {}
    check("跨三任务转正 promoted", disc.get("status") == "promoted", str(disc))

    recalled = manager.recall("", limit=10, use_semantic=False)
    ids = [item.get("id") for item in recalled]
    check(
        "promoted 在真 manager.recall 中排到普通行之前",
        promoted_id in ids and plain_id in ids and ids.index(promoted_id) < ids.index(plain_id),
        str(ids[:5]),
    )

    status, _ = add_memory("用户不住在上海", {"session_id": "live-fix-1"})
    row = manager.get_memory(promoted_id) if promoted_id else None
    disc = ((row or {}).get("metadata") or {}).get("memoryDiscipline") or {}
    check(
        "单次任务矛盾只标 contested、旧行仍 active",
        (row or {}).get("lifecycle_stage") == "active" and disc.get("status") == "contested",
        f"stage={(row or {}).get('lifecycle_stage')} disc={disc}",
    )

    add_memory("用户不住在上海", {"session_id": "live-fix-2"})
    row = manager.get_memory(promoted_id) if promoted_id else None
    disc = ((row or {}).get("metadata") or {}).get("memoryDiscipline") or {}
    check(
        "跨两任务矛盾后 superseded + forgotten",
        (row or {}).get("lifecycle_stage") == "forgotten" and disc.get("status") == "superseded",
        f"stage={(row or {}).get('lifecycle_stage')} disc={disc}",
    )

status_d, body_d = http("GET", f"{BASE}/api/v1/memory-settings/settings/discipline", TOKEN)
data_d = (body_d or {}).get("data") if isinstance(body_d, dict) else None
check(
    "HTTP discipline 读面 200 且 enabled=true",
    status_d == 200 and isinstance(data_d, dict) and data_d.get("enabled") is True,
    f"{status_d} {str(body_d)[:200]}",
)

print("\n[2] 睡眠归纳默认 on：无 LLM 短路 + HTTP /inductions")
sleep_consolidation = getattr(agent, "sleep_consolidation", None)
check("sleep_consolidation 已装配", sleep_consolidation is not None)
if sleep_consolidation is not None:
    # 隔离环境无 LLM key：显式把 provider 置空，验证"无 LLM 短路"这条真实分支
    sleep_consolidation.set_induction_llm_provider(lambda: None)
    stats = sleep_consolidation.run_induction_cycle(
        scope=(agent_id, "alice", "alice", "direct")
    )
    print(f"  run_induction_cycle stats={stats}")
    check(
        "默认开启 + 无 LLM 短路（skipped_no_llm）",
        stats.get("enabled") is True and stats.get("skipped_no_llm") is True,
        str(stats),
    )
status_i, body_i = http(
    "GET", f"{BASE}/api/v1/sleep/{agent_id}/inductions", TOKEN,
)
items = body_i if isinstance(body_i, list) else ((body_i or {}).get("data") or [])
check(
    "HTTP /inductions 可读且含 skipped_no_llm 记录",
    status_i == 200 and bool(items) and items[0].get("skipped_no_llm") is True,
    f"{status_i} {str(body_i)[:200]}",
)

print("\n[3] S1 默认 redact：低风险脱敏 / 高风险待审 / 聊天待审容错")
secret = "sk-live-1234567890abcdef"
status_s, body_s = add_memory(f"部署凭据 {secret}，请记住")
secret_id = ((body_s.get("data") or {}).get("memory_id")) if status_s == 200 else None
check("默认 redact：凭据写入 200", status_s == 200 and bool(secret_id), str(body_s)[:200])
with manager.request_scope(neuser_id="alice", user_id="alice"):
    stored = manager.get_memory(secret_id) if secret_id else {}
    check(
        "默认 redact：落库内容已脱敏",
        secret not in str((stored or {}).get("content")) and "[REDACTED:openaiStyleKey]" in str((stored or {}).get("content")),
        str((stored or {}).get("content"))[:160],
    )

status_e, body_e = add_memory("联系人邮箱 alice@example.com")
email_id = ((body_e.get("data") or {}).get("memory_id")) if status_e == 200 else None
check("低风险 PII（邮箱）脱敏后 200", status_e == 200 and bool(email_id), str(body_e)[:200])
with manager.request_scope(neuser_id="alice", user_id="alice"):
    stored = manager.get_memory(email_id) if email_id else {}
    check(
        "低风险 PII 落库已脱敏",
        "alice@example.com" not in str((stored or {}).get("content")),
        str((stored or {}).get("content"))[:160],
    )

status_p, body_p = add_memory("用户手机号 13800138000")
check(
    "高风险 PII（手机号）HTTP 返回 4xx 转待审",
    400 <= status_p < 500,
    f"{status_p} {str(body_p)[:200]}",
)
from neurova.memory.pending_memory import get_pending_memory_store  # noqa: E402

pending_rows = get_pending_memory_store().list_pending(
    scope=(agent_id, "alice", "alice", "direct")
)
check(
    "高风险 PII 已进四元作用域待审队列",
    any(row.get("sensitive_rule") == "phone" for row in pending_rows),
    str(pending_rows[:2]),
)

with manager.request_scope(neuser_id="alice", user_id="alice"):
    step = asyncio.run(
        agent.post_chat_pipeline._step_save_memory(
            "我的手机号是 13800138000", "好的，已记下", "live-session", save_memory=True,
        )
    )
result = agent.post_chat_pipeline._step_results[-1]
check(
    "聊天记忆待审：步骤 DEGRADED 而非 FAILED",
    str(getattr(result.status, "value", result.status)) == "degraded",
    f"{result.status} {result.data}",
)
check(
    "聊天记忆待审：同轮助手记忆继续落库",
    bool((result.data or {}).get("agent_memory_id"))
    and not (result.data or {}).get("user_memory_id"),
    str(result.data),
)

print("\n[4] 重排默认本地 rank：生产引擎装配 + tracer")
from neurova.cognitive_layers.memory_layer.neurova_recall import memoryRerankMode  # noqa: E402

check("默认 memoryRerankMode=auto", memoryRerankMode() == "auto", memoryRerankMode())
engine = getattr(agent, "recall_engine", None)
reranker = getattr(engine, "_reranker_fn", None) if engine else None
check("生产 recall_engine 已装配 reranker", callable(reranker))
with manager.request_scope(neuser_id="alice", user_id="alice"):
    recall_result = engine.recall("用户的项目代号", limit=5) if engine else None
trace = getattr(engine, "last_trace", {}) if engine else {}
check(
    "真召回 tracer 记录 local_rank 重排",
    (trace.get("reranker") or {}).get("method") == "local_rank",
    str(trace.get("reranker")),
)
check("真召回返回结果", bool(recall_result and recall_result.recalled_memories))

print("\n" + ("live-verify 全过" if not failures else f"live-verify FAIL: {failures}"))
if failures:
    sys.exit(1)
