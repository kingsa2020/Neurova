# -*- coding: utf-8 -*-
"""HS-25 scan 任务感知切块 live-verify：真 create_app()+uvicorn + 真导入/蒸馏管线。

验证（隔离端口 9567 + 隔离数据根，不碰生产，不接付费模型）：
1. 启动路由全量装载、启动 ERROR 日志 0、真 HTTP 记忆统计端点可用；
2. 真 HTTP POST /api/v1/knowledge/import 导入对话文本 → scan 切块 4 片（默认 off 固定
   切块更多片），返回条目 chunk_count 与 scan 结果一致；
3. 真 parse_document 默认 off vs scan 对比表：块数、覆盖完整、非对话回退一致；
4. 真 agent + 真 PendingMemoryStore 跑固定 vs scan 文档蒸馏：outline 1 次 + mini-batch
   抽取，调用数/token 对比下降、关键事实仍在候选队列；嵌入合并复用既有客户端批量编码；
5. 预算门：极小预算零 LLM 调用且 budget_exhausted=true。

跑法：.venv/Scripts/python.exe scripts/diagnostics/_live_verify_hs25_scan_chunking.py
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

DATA_ROOT = isolatedDataRoot("neurovaLiveScanChunking")
os.environ.setdefault("NEUROVA_JWT_SECRET_KEY", "live_verify_hs25_secret_0123456789")
os.environ["NEUROVA_KB_SCAN_CHUNKING"] = "1"
os.environ["NEUROVA_MEMORY_DISTILL"] = "sparse"
os.environ["NEUROVA_LLM_LEDGER_DB"] = str(DATA_ROOT / "llm_ledger.db")
os.environ.pop("NEUROVA_LLM_LEDGER_FULL", None)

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


def _conversation(turns: int = 12) -> str:
    filler = (
        "项目发布流程需要先完成预发布环境检查，并由值班负责人确认回滚方案与记录模板，"
        "每次变更都要写明验证结果与遗留风险；此外需要同步更新变更台账、通知相关干系人、"
        "完成灰度验证并保留回滚窗口，确认所有监控指标稳定后再继续推进到下一阶段。"
    ) * 4
    return "\n".join(
        f"{'用户' if i % 2 == 0 else '助手'}：第{i + 1}轮 {filler}"
        for i in range(turns)
    )


def _outline(turns: int, boundaries=(2, 5, 8)):
    boundarySet = set(boundaries)
    return [
        {
            "turn": i,
            "summary": f"第{i + 1}轮摘要：任务{i // 3 + 1}",
            "boundary": i == turns - 1 or i in boundarySet,
        }
        for i in range(turns)
    ]


class FakeEmbeddingEngine:
    def __init__(self):
        self.batches = []

    def encode_batch(self, texts):
        self.batches.append(list(texts))
        return SimpleNamespace(vectors=[
            [1.0, 0.0, 0.0] if "蓝色" in text or "蓝环境" in text
            else ([0.0, 1.0, 0.0] if "绿色" in text else [0.0, 0.0, 1.0])
            for text in texts
        ])


class ScanFakeLlm:
    def __init__(self, *, turn_count: int, candidates=None):
        self.turn_count = turn_count
        self.candidates = candidates
        self.prompts: list = []
        self.outline_prompts: list = []
        self.extract_prompts: list = []

    async def chat(self, messages, temperature=0.0, max_tokens=None):
        prompt = messages[-1]["content"]
        self.prompts.append(prompt)
        if "任务扫描器" in prompt:
            self.outline_prompts.append(prompt)
            return SimpleNamespace(content=json.dumps(_outline(self.turn_count), ensure_ascii=False))
        self.extract_prompts.append(prompt)
        rows = self.candidates if self.candidates is not None else [
            {
                "content": "项目发布流程先完成预发布环境检查",
                "category": "project", "memory_type": "semantic",
                "speaker": "user", "confidence": 0.95, "entities": ["预发布环境"],
            }
        ]
        return SimpleNamespace(content=json.dumps(rows, ensure_ascii=False))


print(f"data_root={DATA_ROOT}")

from neurova.api.app import create_app  # noqa: E402
from neurova.api.auth import create_access_token  # noqa: E402
from neurova.api.endpoints import (  # noqa: E402
    defaultAgentId,
    get_agent_instance,
    registrationFailures,
)
from neurova.knowledge import document_pipeline as dp  # noqa: E402
from neurova.memory import distiller  # noqa: E402
from neurova.memory.pending_memory import PendingMemoryStore  # noqa: E402

app = create_app()
import uvicorn  # noqa: E402

PORT = 9567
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
check("agent 装配就绪", agent is not None and manager is not None)

token = create_access_token({
    "sub": "alice", "user_id": "alice", "neuser_id": "tenant-hs25",
    "tenant_id": "tenant-hs25", "username": "alice", "role": "admin",
})
import httpx  # noqa: E402

text = _conversation(12)
try:
    with httpx.Client(timeout=120.0) as client:
        statsResp = client.get(
            f"{BASE}/api/v1/memory/stats",
            params={"agent_id": agent_id, "chat_scope": "direct"},
            headers={"Authorization": f"Bearer {token}"},
        )
        check("真 HTTP 记忆统计端点可用", statsResp.status_code == 200, f"st={statsResp.status_code}")

        # 1. 真 HTTP 导入对话文本 → scan 切块
        resp = client.post(
            f"{BASE}/api/v1/knowledge/import",
            params={"agent_id": agent_id, "sync": "true"},
            headers={"Authorization": f"Bearer {token}"},
            files={"file": ("long_chat.txt", text.encode("utf-8"), "text/plain")},
        )
        body = resp.json() if resp.content else {}
        items = ((body.get("data") or {}).get("items")) or []
        chunkCount = int(items[0].get("chunk_count") or 0) if items else 0
        check(
            "真 HTTP 导入对话文本走 scan 切块（4 片，非固定多片）",
            resp.status_code == 200 and body.get("code") == 0
            and chunkCount == 4,
            f"st={resp.status_code} code={body.get('code')} chunk_count={chunkCount}",
        )

        # 2. 默认 off vs scan 对比 + 覆盖完整 + 非对话回退一致
        os.environ.pop(dp.SCAN_CHUNKING_ENV, None)
        fixedParsed = dp.parse_document(text.encode("utf-8"), "long_chat.txt")
        os.environ[dp.SCAN_CHUNKING_ENV] = "1"
        scanParsed = dp.parse_document(
            text.encode("utf-8"), "long_chat.txt", scan_outline=_outline(12),
        )
        fixedNonConv = dp.parse_document(("普通文档正文" * 100).encode("utf-8"), "doc.txt")
        os.environ.pop(dp.SCAN_CHUNKING_ENV, None)
        plainNonConv = dp.parse_document(("普通文档正文" * 100).encode("utf-8"), "doc.txt")
        os.environ[dp.SCAN_CHUNKING_ENV] = "1"
        check(
            "parse_document scan 切块片数下降且覆盖完整",
            scanParsed.metadata.get("chunk_mode") == "scan"
            and len(scanParsed.chunks) == 4
            and len(fixedParsed.chunks) > len(scanParsed.chunks)
            and scanParsed.chunks[0]["char_start"] == 0
            and scanParsed.chunks[-1]["char_end"] == len(scanParsed.content)
            and all(
                scanParsed.chunks[i]["char_end"] == scanParsed.chunks[i + 1]["char_start"]
                for i in range(len(scanParsed.chunks) - 1)
            ),
            f"fixed={len(fixedParsed.chunks)} scan={len(scanParsed.chunks)}",
        )
        check(
            "非对话输入回退固定切块与默认 off 一致",
            [{k: v for k, v in c.items() if k != "doc_id"} for c in fixedNonConv.chunks]
            == [{k: v for k, v in c.items() if k != "doc_id"} for c in plainNonConv.chunks]
            and "chunk_mode" not in fixedNonConv.metadata,
        )
        print(
            "  表: 文档切块对比 | fixed_chunks=%d scan_pieces=%d fixed_turns=- scan_turns=%d"
            % (len(fixedParsed.chunks), len(scanParsed.chunks), len(dp.splitConversationTurns(scanParsed.content)))
        )

        # 3. 真 PendingMemoryStore + 真 agent/管线：固定 vs scan 蒸馏对比
        pendingPath = DATA_ROOT / "pending_live_hs25.db"
        store = PendingMemoryStore(str(pendingPath))
        originalStoreFactory = distiller.get_pending_memory_store
        distiller.get_pending_memory_store = lambda: store
        import neurova.embedding as embeddingModule

        originalEngineFactory = embeddingModule.get_embedding_engine
        fakeEngine = FakeEmbeddingEngine()
        embeddingModule.get_embedding_engine = lambda: fakeEngine
        originalLlm = getattr(agent, "llm_client", None)
        try:
            scopeFixed = (agent_id, "tenant-hs25", "alice-fixed", "direct")
            scopeScan = (agent_id, "tenant-hs25", "alice-scan", "direct")

            os.environ.pop(dp.SCAN_CHUNKING_ENV, None)
            distiller.resetDistillerBreaker(agent_id)
            fixedLlm = ScanFakeLlm(turn_count=12)
            agent.llm_client = fixedLlm
            fixedDoc = dp.parse_document(text.encode("utf-8"), "long_chat.txt")
            fixedResult = asyncio.run(distiller.distillDocumentMemory(
                agent, fixedDoc, scope=scopeFixed, source_id="doc-fixed-live",
            ))

            os.environ[dp.SCAN_CHUNKING_ENV] = "1"
            distiller.resetDistillerBreaker(agent_id)
            scanLlm = ScanFakeLlm(turn_count=12, candidates=[
                {"content": "项目发布流程采用蓝色环境验证", "category": "project",
                 "memory_type": "semantic", "speaker": "user", "confidence": 0.95,
                 "entities": ["蓝色环境"]},
                {"content": "项目发布流程使用蓝环境验证", "category": "project",
                 "memory_type": "semantic", "speaker": "user", "confidence": 0.95,
                 "entities": ["蓝色环境"]},
                {"content": "用户偏好绿色主题界面", "category": "preference",
                 "memory_type": "semantic", "speaker": "user", "confidence": 0.95,
                 "entities": ["绿色主题"]},
            ])
            agent.llm_client = scanLlm
            scanDoc = dp.parse_document(
                text.encode("utf-8"), "long_chat.txt", scan_outline=_outline(12),
            )
            scanResult = asyncio.run(distiller.distillDocumentMemory(
                agent, scanDoc, scope=scopeScan, source_id="doc-scan-live",
            ))
            scanRows = store.list_pending(scope=scopeScan)
            fixedRows = store.list_pending(scope=scopeFixed)
            from neurova.context.token_estimator import estimate_tokens

            fixedTokens = sum(estimate_tokens(p) for p in fixedLlm.prompts)
            scanTokens = sum(estimate_tokens(p) for p in scanLlm.prompts)
            check(
                "真管线固定 vs scan：调用数下降（outline 1 次 + mini-batch）",
                len(scanLlm.outline_prompts) == 1
                and len(scanLlm.prompts) < len(fixedLlm.prompts)
                and scanResult["llm_calls"] == 2 and scanResult["batches"] == 2,
                f"fixed_calls={len(fixedLlm.prompts)} scan_calls={len(scanLlm.prompts)} "
                f"llm_calls={scanResult.get('llm_calls')} batches={scanResult.get('batches')}",
            )
            check(
                "真管线固定 vs scan：token 对比下降",
                scanTokens < fixedTokens,
                f"fixed_tokens={fixedTokens} scan_tokens={scanTokens}",
            )
            check(
                "scan 抽取关键事实落候选队列且闭合",
                bool(scanRows) and any("蓝色环境" in str(r.get("content") or "") for r in scanRows)
                and scanResult.get("submitted") == len(scanRows),
                f"rows={[r.get('content') for r in scanRows]}",
            )
            check(
                "嵌入合并复用既有客户端一次批量编码且近重复合并",
                scanResult["embedding"]["status"] == "ok"
                and scanResult["embedding"]["coalesced"] >= 1
                and len(fakeEngine.batches) == 1
                and len(fakeEngine.batches[0]) == 3
                and len(scanRows) == 2,
                f"embedding={scanResult['embedding']} batches={fakeEngine.batches} "
                f"rows={len(scanRows)}",
            )
            print(
                "  表: 文档蒸馏对比 | fixed_calls=%d fixed_tokens=%d fixed_submitted=%d | "
                "scan_calls=%d (outline=1 extract=%d) scan_tokens=%d scan_submitted=%d pieces=%d batches=%d rows=%d"
                % (
                    len(fixedLlm.prompts), fixedTokens, fixedResult.get("submitted", 0),
                    len(scanLlm.prompts), len(scanLlm.extract_prompts), scanTokens,
                    scanResult.get("submitted", 0), scanResult.get("pieces", 0),
                    scanResult.get("batches", 0), len(scanRows),
                )
            )

            # 4. 预算门：极小预算零调用且诚实标 exhausted
            distiller.resetDistillerBreaker(agent_id)
            os.environ[distiller.SCAN_DOC_TOKEN_BUDGET_ENV] = "5"
            budgetLlm = ScanFakeLlm(turn_count=12)
            agent.llm_client = budgetLlm
            scopeBudget = (agent_id, "tenant-hs25", "alice-budget", "direct")
            budgetResult = asyncio.run(distiller.distillDocumentMemory(
                agent, scanDoc, scope=scopeBudget, source_id="doc-budget-live",
            ))
            check(
                "预算门不足零 LLM 调用并标 budget_exhausted",
                budgetResult.get("budget_exhausted") is True
                and budgetResult.get("llm_calls") == 0
                and budgetResult.get("outline_calls") == 0
                and not budgetLlm.prompts
                and budgetResult.get("submitted") == 0,
                f"result={budgetResult} prompts={len(budgetLlm.prompts)}",
            )
        finally:
            os.environ.pop(distiller.SCAN_DOC_TOKEN_BUDGET_ENV, None)
            distiller.get_pending_memory_store = originalStoreFactory
            embeddingModule.get_embedding_engine = originalEngineFactory
            agent.llm_client = originalLlm
            store.close()
finally:
    try:
        server.should_exit = True
    except Exception:  # noqa: BLE001
        pass
    thread.join(timeout=10)

print(f"\n{'ALL PASS' if not failures else 'FAILED: ' + ', '.join(failures)}")
sys.exit(1 if failures else 0)
