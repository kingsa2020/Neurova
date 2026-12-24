# -*- coding: utf-8 -*-
"""HS-10 写入质量六维与事件时间抽取 live-verify：真 create_app()+uvicorn+真 HTTP/DB。

验证（隔离端口 9552 + 隔离数据根，不碰生产）：
1. 启动路由全量装载、ERROR 日志 0；
2. HTTP 主写有明确事件日期 → GET /api/v1/memory/{id} 读回 occurred_at=事件日期、
   mentioned_at 未被覆盖、DB metadata 含 eventTimeConfidence>=0.7 与 eventTime.applied=True；
3. HTTP 主写无日期样本 → occurred_at == mentioned_at（不臆造日期）；
4. HTTP 主写模糊日期样本（「最近」）→ occurred_at == mentioned_at，
   DB metadata 含低置信 eventTimeConfidence<0.7 与 eventTime.applied=False；
5. HTTP 主写非法 occurred_at → 422 诚实拒绝；结构化低置信 event_time → 退化 mentioned_at；
6. 真实蒸馏全链（六维质量校验 + 结构化 eventTime + 防臆造门）→
   - 寒暄/原语言漂移丢弃（quality_dropped=2）；
   - 归属错位降级 pending_review（needsReview=True）；
   - 高置信事件时间进待审 → 真 HTTP POST /api/v1/memory/pending/{id}/confirm 入主库 →
     GET /api/v1/memory/{id} 读回 occurred_at=2026-11-20 且不覆盖 mentioned_at；
   - 无日期源对话被 LLM 臆造日期 → 防臆造门拦截（event_time=""，ungrounded_date）；
7. T2 temporal 通道闭环：按 2026-11-15..2026-11-25 事件窗检索命中目标记忆且排除窗外行。

跑法：.venv/Scripts/python.exe scripts/diagnostics/_live_verify_hs10_event_time.py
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

DATA_ROOT = isolatedDataRoot("neurovaLiveEventTime")
os.environ.setdefault(
    "NEUROVA_JWT_SECRET_KEY", "live_verify_hs10_secret_0123456789"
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
from neurova.cognitive_layers.memory_layer.neurova_recall import NeurovaRecallEngine  # noqa: E402
from neurova.memory import distiller  # noqa: E402
from neurova.memory.pending_memory import get_pending_memory_store  # noqa: E402

app = create_app()
import uvicorn  # noqa: E402

PORT = 9552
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
check("默认 agent 与 memory_manager 就绪", bool(agent_id and manager is not None), f"agent={agent_id}")

token = create_access_token({
    "sub": "1",
    "user_id": "1",
    "neuser_id": "1",
    "tenant_id": "1",
    "username": "admin",
    "role": "admin",
})


def getScopedMemory(memId: str) -> dict:
    with manager.request_scope(neuser_id="1", user_id="1"):
        return manager.get_memory(memId) or {}


try:
    # ── 1. HTTP 主写：明确事件日期 ────────────────────────────────────
    mentionedIso = "2026-12-20T10:00:00+00:00"
    st, res = http("POST", f"{BASE}/api/v1/memory?agent_id={agent_id}", token, {
        "content": "2026年11月20日架构评审会决定上线双时间戳方案",
        "memory_type": "episodic",
        "mentioned_at": mentionedIso,
    })
    check("HTTP 主写带日期 200", st == 200 and bool((res.get("data") or {}).get("memory_id")), str(res))
    absId = (res.get("data") or {}).get("memory_id", "")

    st, got = http("GET", f"{BASE}/api/v1/memory/{absId}?agent_id={agent_id}", token)
    gotData = got.get("data") or {}
    check(
        "HTTP 主写带日期 occurred_at=2026-11-20 且不覆盖 mentioned_at",
        st == 200
        and str(gotData.get("occurred_at") or "").startswith("2026-11-20")
        and str(gotData.get("mentioned_at") or "").startswith("2026-12-20"),
        str(gotData),
    )
    absRow = getScopedMemory(absId)
    absMeta = absRow.get("metadata") or {}
    check(
        "主写带日期 metadata 含 eventTimeConfidence>=0.7 与 applied=True",
        float(absMeta.get("eventTimeConfidence") or 0.0) >= 0.7
        and (absMeta.get("eventTime") or {}).get("applied") is True,
        str(absMeta),
    )

    # ── 2. HTTP 主写：无日期样本（绝不臆造） ──────────────────────────
    mentionedNoDate = "2026-12-20T10:05:00+00:00"
    st, res = http("POST", f"{BASE}/api/v1/memory?agent_id={agent_id}", token, {
        "content": "林峰写代码偏好深色主题",
        "memory_type": "semantic",
        "mentioned_at": mentionedNoDate,
    })
    noDateId = (res.get("data") or {}).get("memory_id", "")
    st, got = http("GET", f"{BASE}/api/v1/memory/{noDateId}?agent_id={agent_id}", token)
    gotNoDate = got.get("data") or {}
    check(
        "HTTP 主写无日期 occurred_at == mentioned_at（不臆造）",
        st == 200
        and str(gotNoDate.get("occurred_at") or "").startswith("2026-12-20T10:05:00")
        and str(gotNoDate.get("mentioned_at") or "").startswith("2026-12-20T10:05:00"),
        str(gotNoDate),
    )

    # ── 3. HTTP 主写：模糊日期样本 → 低置信退化 mentioned_at ──────────
    mentionedVague = "2026-12-20T10:10:00+00:00"
    st, res = http("POST", f"{BASE}/api/v1/memory?agent_id={agent_id}", token, {
        "content": "最近打算去上海出差，具体时间还没定",
        "memory_type": "episodic",
        "mentioned_at": mentionedVague,
    })
    vagueId = (res.get("data") or {}).get("memory_id", "")
    st, got = http("GET", f"{BASE}/api/v1/memory/{vagueId}?agent_id={agent_id}", token)
    gotVague = got.get("data") or {}
    vagueMeta = getScopedMemory(vagueId).get("metadata") or {}
    check(
        "HTTP 主写模糊日期退化 mentioned_at 且记低置信度",
        st == 200
        and str(gotVague.get("occurred_at") or "").startswith("2026-12-20T10:10:00")
        and float(vagueMeta.get("eventTimeConfidence") or 1.0) < 0.7
        and (vagueMeta.get("eventTime") or {}).get("applied") is False,
        f"got={gotVague} meta={vagueMeta}",
    )

    # ── 4. HTTP 主写：结构化低置信与非法 ISO 422 ─────────────────────
    st, res = http("POST", f"{BASE}/api/v1/memory?agent_id={agent_id}", token, {
        "content": "低置信结构化事件时间验证条目",
        "memory_type": "episodic",
        "mentioned_at": mentionedNoDate,
        "event_time": {"occurredAt": "2026-11-20", "confidence": 0.4},
    })
    lowEvId = (res.get("data") or {}).get("memory_id", "")
    lowEvMeta = getScopedMemory(lowEvId).get("metadata") or {}
    check(
        "HTTP 主写低置信结构化 event_time 不落 occurred_at",
        st == 200
        and lowEvMeta.get("eventTimeConfidence") == 0.4
        and (lowEvMeta.get("eventTime") or {}).get("applied") is False,
        str(lowEvMeta),
    )

    stBad, _ = http("POST", f"{BASE}/api/v1/memory", token, {
        "content": "非法时间校验",
        "occurred_at": "not-a-valid-date",
    })
    check("HTTP 主写非法 occurred_at 返回 422", stBad == 422, f"status={stBad}")

    # ── 5. 真实蒸馏全链（质量六维 + eventTime + 防臆造 + HTTP confirm） ──
    class _ScriptedLlm:
        def __init__(self, payload: str):
            self._payload = payload

        async def chat(self, messages, **kwargs):
            return SimpleNamespace(content=self._payload)

    distillScope = (agent_id, "1", "1", "direct")
    distiller.resetDistillerBreaker(agent_id)
    mixedPayload = json.dumps([
        # 丢弃 1：寒暄（低必然性）
        {"content": "好的收到", "category": "fact", "speaker": "user", "confidence": 0.9},
        # 丢弃 2：原语言漂移
        {"content": "Lin Feng prefers dark theme when coding", "category": "preference", "speaker": "user", "confidence": 0.9},
        # 降级 pending_review：把助手建议归成用户偏好
        {"content": "用户偏好蓝绿部署", "category": "preference", "speaker": "assistant", "confidence": 0.85},
        # 高置信事件时间：落 event_time + eventTimeConfidence
        {
            "content": "林峰在2026年11月20日完成了双时间戳评审",
            "category": "project",
            "memory_type": "episodic",
            "speaker": "user",
            "confidence": 0.94,
            "eventTime": {
                "occurredAt": "2026-11-20",
                "start": "2026-11-20",
                "end": "2026-11-20",
                "confidence": 0.95,
            },
        },
    ], ensure_ascii=False)

    distillAgent = SimpleNamespace(
        config=SimpleNamespace(agent_id=agent_id),
        memory_manager=manager,
        llm_client=_ScriptedLlm(mixedPayload),
    )
    distillOut = asyncio.run(distiller.distillTurnMemory(
        distillAgent,
        user_input="我在2026年11月20日完成了双时间戳方案评审，平时喜欢深色主题，好的收到。",
        reply="好的已记录；另外我建议你可以考虑蓝绿部署。",
        scope=distillScope,
    ))
    check(
        "蒸馏质量六维统计正确（drop=2, downgraded=1, submitted=2, event_time_applied=1）",
        distillOut.get("quality_dropped") == 2
        and distillOut.get("quality_downgraded") == 1
        and distillOut.get("submitted") == 2
        and distillOut.get("event_time_applied") == 1,
        str(distillOut),
    )

    st, pendRes = http("GET", f"{BASE}/api/v1/memory/pending?agent_id={agent_id}&chat_scope=direct", token)
    items = (pendRes.get("data") or {}).get("items") or []
    eventItem = next((it for it in items if "双时间戳评审" in str(it.get("content") or "")), None)
    attrItem = next((it for it in items if "蓝绿部署" in str(it.get("content") or "")), None)
    check(
        "HTTP GET /pending 读回高置信 event_time 与 pending_review 标记",
        st == 200
        and eventItem is not None
        and str(eventItem.get("event_time") or "").startswith("2026-11-20")
        and (eventItem.get("metadata") or {}).get("eventTimeConfidence") == 0.95
        and attrItem is not None
        and (attrItem.get("metadata") or {}).get("needsReview") is True,
        str(items),
    )

    st, confRes = http(
        "POST",
        f"{BASE}/api/v1/memory/pending/{eventItem['id']}/confirm?agent_id={agent_id}&chat_scope=direct",
        token,
        {"note": "hs10 live-verify"},
    )
    confirmedMemId = (confRes.get("data") or {}).get("memory_id", "")
    stGet, confGot = http("GET", f"{BASE}/api/v1/memory/{confirmedMemId}", token)
    confData = confGot.get("data") or {}
    check(
        "HTTP POST /pending/{id}/confirm 入主库并落 occurred_at=2026-11-20 不覆盖 mentioned_at",
        st == 200
        and stGet == 200
        and str(confData.get("occurred_at") or "").startswith("2026-11-20")
        and not str(confData.get("mentioned_at") or "").startswith("2026-11-20"),
        str(confData),
    )

    # 防臆造门：无日期对话被 LLM 臆造日期 → 拦截不落 event_time
    inventPayload = json.dumps([{
        "content": "林峰习惯每天早晨喝美式咖啡",
        "category": "preference",
        "memory_type": "semantic",
        "speaker": "user",
        "confidence": 0.9,
        "eventTime": {"occurredAt": "2026-12-20", "confidence": 0.92},
    }], ensure_ascii=False)
    inventAgent = SimpleNamespace(
        config=SimpleNamespace(agent_id=agent_id),
        memory_manager=manager,
        llm_client=_ScriptedLlm(inventPayload),
    )
    inventOut = asyncio.run(distiller.distillTurnMemory(
        inventAgent,
        user_input="我平时每天早上习惯喝一杯美式咖啡。",
        reply="好的，已记住您的咖啡习惯。",
        scope=distillScope,
    ))
    pendingStore = get_pending_memory_store()
    inventRow = next(
        (r for r in pendingStore.list_pending(scope=distillScope) if "美式咖啡" in r["content"]),
        None,
    )
    check(
        "无日期对话 LLM 臆造日期被防臆造门拦截",
        inventOut.get("event_time_rejected") == 1
        and inventRow is not None
        and inventRow.get("event_time") == ""
        and (inventRow.get("metadata") or {}).get("eventTime", {}).get("reason") == "ungrounded_date",
        f"out={inventOut} row={inventRow}",
    )

    # ── 6. T2 temporal 检索消费闭环 ──────────────────────────────────
    with manager.request_scope(neuser_id="1", user_id="1"):
        engine = NeurovaRecallEngine(memory_manager=manager)
        recalled = engine.recall(
            "双时间戳评审",
            limit=5,
            time_window=(
                datetime(2026, 11, 15, 0, 0, 0, tzinfo=timezone.utc),
                datetime(2026, 11, 25, 23, 59, 59, tzinfo=timezone.utc),
            ),
        )
        temporalIds = [
            m.memory_id
            for m in recalled.recalled_memories
            if "temporal" in (m.metadata.get("channel_scores") or {})
        ]
        check(
            "T2 temporal 通道按事件时间窗命中主写与确认入库记忆",
            absId in temporalIds and confirmedMemId in temporalIds and noDateId not in temporalIds,
            f"temporalIds={temporalIds} absId={absId} confirmed={confirmedMemId}",
        )
finally:
    server.should_exit = True
    thread.join(timeout=10)

if failures:
    print(f"\nFAILED {len(failures)} checks: {failures}")
    sys.exit(1)
print("\nHS-10 LIVE-VERIFY ALL PASS")
