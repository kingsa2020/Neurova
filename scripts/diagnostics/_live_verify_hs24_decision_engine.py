# -*- coding: utf-8 -*-
"""HS-24 类型化微判决接口 live-verify：真 create_app()+uvicorn + 真合并在刷新管线。

验证（隔离端口 9566 + 隔离数据根，不碰生产，不接付费模型）：
1. 启动路由全量装载、启动 ERROR 日志 0，真实 HTTP 记忆统计端点在位；
2. 真 agent 的 MemoryManager + 真 SQLite + 真全局依赖图：
   - 合并路径（HS-09）开 LLM adapter 跑一次真实冲突确认并完成合并；
   - 刷新路径（HS-06）开 LLM adapter 跑一次刷新 gate 判决 + 合成落常驻答案；
3. HS-16 账本落盘可见 purpose="decision" 的两次成功调用（reconcile_llm_confirm /
   decision_llm），默认 metadata-only 不含原始提示词/记忆原文；
4. 真审计可见近重复确认/合并记录；HTTP operations 读面可见 refresh 操作。

跑法：.venv/Scripts/python.exe scripts/diagnostics/_live_verify_hs24_decision_engine.py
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

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

for _proxy in (
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy",
):
    os.environ.pop(_proxy, None)

from tests.manual._liveVerifyIsolation import isolatedDataRoot  # noqa: E402

DATA_ROOT = isolatedDataRoot("neurovaLiveDecisionEngine")
os.environ.setdefault("NEUROVA_JWT_SECRET_KEY", "live_verify_hs24_secret_0123456789")
os.environ["NEUROVA_MEMORY_DECISION_ENGINE"] = "llm"
os.environ["NEUROVA_MEMORY_RECONCILE_LLM"] = "1"
os.environ["NEUROVA_MEMORY_RECONCILE"] = "1"
os.environ["NEUROVA_STANDING_ANSWERS"] = "on"
os.environ["NEUROVA_STANDING_ANSWER_SYNTH"] = "1"
os.environ["NEUROVA_LLM_LEDGER"] = "on"
os.environ.pop("NEUROVA_LLM_LEDGER_FULL", None)
os.environ["NEUROVA_LLM_LEDGER_DB"] = str(DATA_ROOT / "llm_ledger.db")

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
from neurova.cognitive_layers.memory_layer.dependency_graph import (  # noqa: E402
    EntityNode,
)
from neurova.cognitive_layers.memory_layer.evidence_reflect import (  # noqa: E402
    synthesizeReflectAnswer,
)
from neurova.cognitive_layers.memory_layer.llm_request_ledger import (  # noqa: E402
    getLlmRequestLedgerStore,
)
from neurova.cognitive_layers.memory_layer.near_duplicate_reconcile import (  # noqa: E402
    reconcileNearDuplicateObservations,
)
from neurova.cognitive_layers.memory_layer.observation_contract import (  # noqa: E402
    contractObservationMetadata,
)
from neurova.cognitive_layers.memory_layer.sleep_induction import (  # noqa: E402
    get_dependency_graph_safe,
)
from neurova.cognitive_layers.memory_layer.standing_answers import (  # noqa: E402
    _memoriesInScope,
    lookupStandingAnswer,
    refreshStandingAnswers,
)
from neurova.security.audit_logger import get_audit_logger  # noqa: E402

app = create_app()
import uvicorn  # noqa: E402

PORT = 9566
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

token = create_access_token({
    "sub": "alice", "user_id": "alice", "neuser_id": "tenant-hs24",
    "tenant_id": "tenant-hs24", "username": "alice", "role": "admin",
})
params = f"agent_id={urllib.parse.quote(agent_id)}&chat_scope=direct"
stStats, bodyStats = http("GET", f"{BASE}/api/v1/memory/stats?{params}", token)
check("真 HTTP 记忆统计端点可用", stStats == 200, f"st={stStats} body={bodyStats}")

NEAR_LEFT = "每次发布失败后必须回滚到上一版本并通知值班负责人"
NEAR_RIGHT = "每次发布失败后不能回滚到上一版本并通知值班负责人"
MEM_ONE = "用户偏好使用暗色主题且开启夜间模式"
MEM_TWO = "用户偏好使用暗色主题且开启护眼模式"
MERGE_CALLS: list = []
REFRESH_CALLS: list = []
RECONCILE_AUDITS: list = []
REFLECT_CALLS: list = []


def mergeLlm(prompt: str) -> str:
    MERGE_CALLS.append(prompt)
    if "同一事实" in prompt:
        return json.dumps({"same": True}, ensure_ascii=False)
    return json.dumps({"same": False}, ensure_ascii=False)


def refreshLlm(prompt: str) -> str:
    REFRESH_CALLS.append(prompt)
    if "类型化微判决器" in prompt:
        return json.dumps({"answer": True, "reason": "启用合成"}, ensure_ascii=False)
    if "记忆编译器" in prompt:
        ids = re.findall(r"^- \[([^\]]+)\]", prompt, re.M)
        return json.dumps(
            {
                "answer": "用户偏好使用暗色主题，并在夜间开启夜间模式与护眼模式。",
                "used_ids": ids[:4],
            },
            ensure_ascii=False,
        )
    return json.dumps({"answer": False}, ensure_ascii=False)


try:
    scope = None
    # 1. 合并路径：真 manager + 真全局依赖图 + LLM adapter 真判决
    with manager.request_scope(
        neuser_id="tenant-hs24", user_id="alice", tenantId="tenant-hs24",
    ):
        scope = (
            str(manager._agent_id), "tenant-hs24", "alice", "direct",
        )
        graph = get_dependency_graph_safe()
        check("真全局依赖图可用", graph is not None)
        if graph is not None:
            for obsId, pattern, evidence in (
                ("core_schema:hs24:1", NEAR_LEFT, ["m-hs24-1"]),
                ("core_schema:hs24:2", NEAR_RIGHT, ["m-hs24-2"]),
            ):
                meta = contractObservationMetadata({
                    "pattern": pattern,
                    "evidence": evidence,
                    "scope": list(scope[:3]),
                    "induced_at": "2026-12-20T08:00:00+00:00",
                    "name": f"HS24-{obsId}",
                }, scope=scope)
                graph.add_entity(EntityNode(
                    id=obsId,
                    name=f"HS24-{obsId}",
                    entity_type="core_schema",
                    agent_id=scope[0],
                    neuser_id=scope[1],
                    user_id=scope[2],
                    chat_scope=scope[3],
                    metadata=meta,
                ))
            mergeResult = reconcileNearDuplicateObservations(
                graph, scope, manager=manager, llm_fn=mergeLlm,
            )
            check(
                "合并路径 LLM adapter 真判定并确认合并",
                mergeResult.get("llm_confirmed") == 1
                and mergeResult.get("merged") == 1
                and len(MERGE_CALLS) == 1,
                f"result={mergeResult} calls={len(MERGE_CALLS)}",
            )
            mergedEntity = graph.get_entity("core_schema:hs24:1", scope=scope)
            loserEntity = graph.get_entity("core_schema:hs24:2", scope=scope)
            check(
                "合并结果两实体证据并集且被合并方保留指回",
                mergedEntity is not None and loserEntity is not None
                and set((mergedEntity.metadata or {}).get("evidence") or []) == {"m-hs24-1", "m-hs24-2"}
                and str((loserEntity.metadata or {}).get("mergedInto") or "")
                in {"core_schema:hs24:1", "core_schema:hs24:2"},
                f"winnerMeta={(mergedEntity.metadata if mergedEntity else {}).get('evidence')} "
                f"loserMeta={(loserEntity.metadata if loserEntity else {}).get('mergedInto')}",
            )

        # 2. 刷新路径：真 manager 写两行 change_or_new 证据，LLM adapter gate 真判决 + 合成
        manager.remember(
            MEM_ONE, memory_type="episodic",
            metadata={"_triage": {"kind": "change_or_new"}},
        )
        manager.remember(
            MEM_TWO, memory_type="episodic",
            metadata={"_triage": {"kind": "change_or_new"}},
        )
        rows = _memoriesInScope(manager, scope)
        check("刷新路径证据行已落真作用域", len(rows) >= 2, f"rows={len(rows)}")
        topics = refreshStandingAnswers(manager, llmFn=refreshLlm)
        check(
            "刷新路径 LLM adapter gate 真判决并写入常驻答案",
            bool(topics) and any("类型化微判决器" in p for p in REFRESH_CALLS),
            f"topics={topics} refreshCalls={len(REFRESH_CALLS)}",
        )
        hit = lookupStandingAnswer(manager, "我的暗色主题偏好是什么")
        check(
            "刷新生效：自然问句命中常驻答案",
            hit is not None and "暗色主题" in str(hit.get("answer") or ""),
            f"hit={hit}",
        )

        # 3. 证据充分性消费位（HS-14）：同一 LLM adapter 灰度下判决放行
        retrievedId = str(getattr(next(iter(rows.values())), "id", "")) if rows else "missing"
        def reflectLlm(prompt: str) -> str:
            REFRESH_CALLS.append(prompt)
            if "类型化微判决器" in prompt:
                return json.dumps({"answer": True, "reason": "证据充分"}, ensure_ascii=False)
            return json.dumps({
                "answer": "证据显示发布失败后需要回滚。",
                "based_on": [retrievedId],
                "abstain": False,
                "confidence": 0.9,
                "reason": "",
            }, ensure_ascii=False)

        reflect = synthesizeReflectAnswer(
            manager, "发布失败后应如何处理",
            scope=scope,
            retrieved_ids=[retrievedId],
            llm_fn=reflectLlm,
            evidence=[{
                "id": retrievedId,
                "kind": "memory",
                "content": "每次发布失败后必须回滚到上一个稳定版本。",
            }],
        )
        check(
            "证据充分性消费位走 LLM adapter 判决并作答",
            reflect.get("status") in ("ok", "answered")
            and bool(reflect.get("answer"))
            and any("检索证据是否足以回答" in p for p in REFRESH_CALLS),
            f"reflect={ {k: reflect.get(k) for k in ('status', 'reason', 'answer')} }",
        )

        # 4. 账本落盘可见、默认不存原文
        ledgerPath = Path(os.environ["NEUROVA_LLM_LEDGER_DB"])
        entries = getLlmRequestLedgerStore().listEntries(scope=scope, limit=100)
        decisionEntries = [
            e for e in entries if e.get("purpose") == "decision"
        ]
        models = {str(e.get("model") or "") for e in decisionEntries}
        check(
            "HS-16 账本落盘含合并/刷新两次判决",
            ledgerPath.exists()
            and len(decisionEntries) >= 2
            and "reconcile_llm_confirm" in models
            and "decision_llm" in models
            and all(e.get("status") == "ok" for e in decisionEntries[:2]),
            f"entries={len(decisionEntries)} models={models}",
        )
        ledgerDump = json.dumps(decisionEntries, ensure_ascii=False, default=str)
        check(
            "账本默认 metadata-only 不含提示词/记忆原文",
            NEAR_LEFT not in ledgerDump and NEAR_RIGHT not in ledgerDump
            and "暗色主题" not in ledgerDump
            and all(not e.get("prompt") and not e.get("reply") for e in decisionEntries),
            ledgerDump[:300],
        )

    # 5. 真审计可见确认/合并；HTTP 读面可见 refresh 操作
    audits = get_audit_logger().query(limit=300)
    auditActions = {str(row.action or "") for row in (audits or [])}
    check(
        "真审计含近重复 LLM 确认与合并动作",
        "memory_near_duplicate_llm_confirm" in auditActions
        and "memory_near_duplicate_merge" in auditActions,
        f"actions={sorted(a for a in auditActions if 'duplicate' in a)}",
    )
    stOps, bodyOps = http(
        "GET", f"{BASE}/api/v1/memory/operations?{params}", token,
    )
    opsEntries = ((bodyOps.get("data") or {}).get("entries")) or []
    check(
        "真 HTTP operations 读面可见 refresh 操作",
        stOps == 200
        and any(e.get("operation") == "refresh" for e in opsEntries),
        f"st={stOps} entries={opsEntries[:3]}",
    )
finally:
    try:
        server.should_exit = True
    except Exception:  # noqa: BLE001
        pass
    thread.join(timeout=10)

print(f"\n{'ALL PASS' if not failures else 'FAILED: ' + ', '.join(failures)}")
sys.exit(1 if failures else 0)
