# -*- coding: utf-8 -*-
"""HS-06 常驻答案结构化/delta/历史/反撤回改写 live-verify：真 create_app()+uvicorn+真 HTTP/DB。

验证（隔离端口/数据根，不碰生产）：
1. 启动路由全量装载、ERROR 日志 0；
2. HTTP 写入记忆（偏好主题）→ 真 manager 上 refreshStandingAnswers → lookup 得结构化正文
   （sections/blocks 稳定 blockId/sourceIds/updatedAt，answer_version=1，历史 1 版）；
3. 无变化再刷新 → 零写入（written=[]）且 DB 行逐列不变；
4. HTTP 写入同主题第二证据 → 刷新 → 答案更新、blockId 稳定、answer_version=2、历史 2 版；
5. HTTP 删除源记忆 → standingAnswerMemories 注入内容带「引用已失效」且保留原答案；
   结构化块 retracted=True、版本递增、历史含新版本；
6. 旧纯文本行（structured_body=''）读面虚拟构建兼容。

跑法：.venv/Scripts/python.exe scripts/diagnostics/_live_verify_hs06_standing_structured.py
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

DATA_ROOT = isolatedDataRoot("neurovaLiveStandingStructured")
os.environ.setdefault(
    "NEUROVA_JWT_SECRET_KEY", "live_verify_hs06_secret_0123456789"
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

PORT = 9548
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
check("memory_manager 已装配", manager is not None)

ALICE = create_access_token(
    data={"sub": "alice", "username": "alice", "role": "admin",
          "neuser_id": "alice", "tenant_id": "default"}
)

from neurova.cognitive_layers.memory_layer import standing_answers as sa  # noqa: E402

sa.setStandingGate(True)
sa.setSynthesisGate(False)


def addMemory(content: str):
    status, body = http(
        "POST", f"{BASE}/api/v1/memory?agent_id={agent_id}", ALICE,
        {"content": content, "metadata": {}, "auto_classify": False},
    )
    return status, ((body or {}).get("data") or {}).get("memory_id")


def rawRow(sig: str):
    conn = sqlite3.connect(str(manager._persist_db_path))
    try:
        return conn.execute(
            "SELECT * FROM standing_answers WHERE question_signature=?", (sig,),
        ).fetchone()
    finally:
        conn.close()


print("\n[1] HTTP 写记忆 → refresh → 结构化常驻答案 + 历史 1 版")
status, firstId = addMemory("偏好：用户喜欢高对比度主题")
check("HTTP 写入首条记忆 200", status == 200 and bool(firstId), f"{status} {firstId}")

with manager.request_scope(neuser_id="alice", user_id="alice"):
    written = sa.refreshStandingAnswers(manager)
    check("refresh 写下常驻答案", bool(written), str(written))
    question = written[0] if written else ""
    hit1 = sa.lookupStandingAnswer(manager, question) if question else None
    check("lookup 结构化正文（blockId/sourceIds/updatedAt/版本=1）",
          bool(hit1) and hit1.get("answer_version") == 1
          and hit1["structured_body"]["sections"][0]["blocks"][0]["blockId"] == sa.standingBlockId(question)
          and hit1["structured_body"]["sections"][0]["blocks"][0]["sourceIds"] == [firstId]
          and bool(hit1["structured_body"]["sections"][0]["blocks"][0].get("updatedAt")),
          str(hit1)[:300] if hit1 else "hit=None")
    hist1 = sa.getStandingAnswerHistory(manager, question) if question else []
    check("历史 1 版", len(hist1) == 1 and hist1[0]["version"] == 1, str(hist1)[:200])
    blockId = hit1["structured_body"]["sections"][0]["blocks"][0]["blockId"] if hit1 else ""
    sig = sa.questionSignature(question) if question else ""
    rowBefore = rawRow(sig) if sig else None

print("\n[2] 无变化再刷新：零写入、整行逐字节不变")
with manager.request_scope(neuser_id="alice", user_id="alice"):
    writtenNoop = sa.refreshStandingAnswers(manager)
check("无变化刷新 written=[]", writtenNoop == [], str(writtenNoop))
check("DB 行逐列不变", bool(rowBefore) and rawRow(sig) == rowBefore, "row changed")

print("\n[3] 同主题新增证据 → 刷新：块 id 稳定/版本=2/历史 2 版")
status, secondId = addMemory("偏好：用户喜欢高对比度主题并开启大字模式")
check("HTTP 写入第二条记忆 200", status == 200 and bool(secondId), f"{status} {secondId}")
with manager.request_scope(neuser_id="alice", user_id="alice"):
    written2 = sa.refreshStandingAnswers(manager)
    hit2 = sa.lookupStandingAnswer(manager, question)
    hist2 = sa.getStandingAnswerHistory(manager, question)
check("证据变化后刷新写入", written2 == [question], str(written2))
check("版本=2 且块 id 稳定、sourceIds 含两条证据",
      bool(hit2) and hit2.get("answer_version") == 2
      and hit2["structured_body"]["sections"][0]["blocks"][0]["blockId"] == blockId
      and set(hit2["structured_body"]["sections"][0]["blocks"][0]["sourceIds"]) == {firstId, secondId},
      str(hit2)[:300] if hit2 else "hit=None")
check("历史 2 版（最新在前）",
      len(hist2) == 2 and hist2[0]["version"] == 2 and hist2[1]["version"] == 1,
      str([h.get("version") for h in hist2]))

print("\n[4] HTTP 删除源记忆 → 反撤回改写块并持久化")
statusDel, bodyDel = http(
    "DELETE", f"{BASE}/api/v1/memory/{firstId}?agent_id={agent_id}", ALICE,
)
check("HTTP 删除首条源记忆 200", statusDel == 200, f"{statusDel} {str(bodyDel)[:200]}")
with manager.request_scope(neuser_id="alice", user_id="alice"):
    rows = sa.standingAnswerMemories(manager, question)
    hit3 = sa.lookupStandingAnswer(manager, question)
    hist3 = sa.getStandingAnswerHistory(manager, question)
content = (rows[0]["content"] if rows else "")
check("注入内容带「引用已失效」且保留原答案",
      "引用已失效" in content and "用户喜欢高对比度主题" in content, content[:240])
block3 = hit3["structured_body"]["sections"][0]["blocks"][0] if hit3 else {}
check("块 retracted=True 且 text 含失效说明",
      bool(block3.get("retracted")) and "引用已失效" in str(block3.get("text") or ""),
      str(block3)[:260])
check("改写后版本递增=3 且历史 3 版",
      bool(hit3) and hit3.get("answer_version") == 3
      and len(hist3) == 3 and hist3[0]["version"] == 3,
      f"ver={hit3.get('answer_version') if hit3 else None} hist={[h.get('version') for h in hist3]}")

print("\n[5] 旧纯文本行读面兼容（structured_body=''）")
conn = sqlite3.connect(str(manager._persist_db_path))
try:
    conn.execute(
        "UPDATE standing_answers SET structured_body='' WHERE question_signature=?", (sig,),
    )
    conn.commit()
finally:
    conn.close()
with manager.request_scope(neuser_id="alice", user_id="alice"):
    legacy = sa.lookupStandingAnswer(manager, question)
legacyBlock = legacy["structured_body"]["sections"][0]["blocks"][0] if legacy else {}
check("旧行虚拟构建结构化视图（blockId 稳定/文本存在）",
      bool(legacyBlock) and legacyBlock.get("blockId") == blockId
      and bool(str(legacyBlock.get("text") or "")),
      str(legacyBlock)[:240])

print("\n" + ("live-verify 全过" if not failures else f"live-verify FAIL: {failures}"))
if failures:
    sys.exit(1)
