# -*- coding: utf-8 -*-
"""HS-25 scan 任务感知切块 + mini-batch + 嵌入合并红灯/守卫测试。

钉住的契约：
1. 默认 off：开关未设/假值零行为变化，parse_document 与文档蒸馏逐位走旧路；
2. 非对话输入即使 scan 打开也回退固定切块，旧路结果无差异；
3. scan 切块：对话轮次 outline（每轮 1 行摘要 + 边界）→ piece 3 轮起、≤40k 字符、
   不可重叠/无缺口、char 切片与原文严格一致；
4. 对话蒸馏 scan 模式：1 次 outline + mini-batch 抽取（调用数/token 比固定切块降，
   关键事实保留）；超预算在调用前封口并如实标 budget_exhausted；
5. 候选嵌入合并：复用既有 embedding 客户端批量编码，近重复候选合并、非重复保留，
   引擎不可用时诚实降级不阻断；
6. outline prompt 模型可见文本先 case 后修（EvalCase 红→绿自检）。
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from neurova.knowledge import document_pipeline as dp
from neurova.knowledge.document_pipeline import ParsedDocument, addChunkContext
from neurova.memory import distiller
from neurova.memory.pending_memory import PendingMemoryStore

pytestmark = pytest.mark.timeout(300)

SCOPE = ("agent-scan", "tenant-scan", "user-scan", "direct")


def _conversation(turns: int = 12, *, body: str = "") -> str:
    filler = body or (
        "项目发布流程需要先完成预发布环境检查，并由值班负责人确认回滚方案与记录模板，"
        "每次变更都要写明验证结果与遗留风险；此外需要同步更新变更台账、通知相关干系人、"
        "完成灰度验证并保留回滚窗口，确认所有监控指标稳定后再继续推进到下一阶段。"
    )
    lines = []
    for index in range(turns):
        speaker = "用户" if index % 2 == 0 else "助手"
        lines.append(f"{speaker}：第{index + 1}轮 {filler}")
    return "\n".join(lines)


def _turns_for(text: str):
    return dp.splitConversationTurns(text)


def _outline(turn_count: int, boundaries=()):
    boundary_set = set(boundaries)
    return [
        {
            "turn": index,
            "summary": f"第{index + 1}轮摘要：任务{index // 3 + 1}",
            "boundary": index == turn_count - 1 or index in boundary_set,
        }
        for index in range(turn_count)
    ]


class FakeEmbeddingEngine:
    def __init__(self):
        self.batches = []

    def encode_batch(self, texts):
        self.batches.append(list(texts))
        vectors = []
        for text in texts:
            if "蓝色" in text or "蓝环境" in text:
                vectors.append([1.0, 0.0, 0.0])
            elif "绿色" in text:
                vectors.append([0.0, 1.0, 0.0])
            else:
                vectors.append([0.0, 0.0, 1.0])
        return SimpleNamespace(vectors=vectors)


class ScanLlm:
    """按提示词形态应答：outline 一次 + 每批抽取一次。"""

    def __init__(
        self,
        *,
        turn_count: int,
        boundaries=(2, 5, 8),
        candidates=None,
        outline_reply=None,
        candidate_reply=None,
    ):
        self.turn_count = turn_count
        self.boundaries = boundaries
        self.candidates = candidates
        self.outline_reply = outline_reply
        self.candidate_reply = candidate_reply
        self.prompts: list = []
        self.outline_prompts: list = []
        self.extract_prompts: list = []

    async def chat(self, messages, temperature=0.0, max_tokens=None):
        prompt = messages[-1]["content"]
        self.prompts.append(prompt)
        if "任务扫描器" in prompt:
            self.outline_prompts.append(prompt)
            if self.outline_reply is not None:
                return SimpleNamespace(content=self.outline_reply)
            return SimpleNamespace(content=json.dumps(
                _outline(self.turn_count, self.boundaries), ensure_ascii=False,
            ))
        self.extract_prompts.append(prompt)
        if self.candidate_reply is not None:
            return SimpleNamespace(content=self.candidate_reply)
        rows = self.candidates if self.candidates is not None else [
            {
                "content": "项目发布流程先完成预发布环境检查",
                "category": "project", "memory_type": "semantic",
                "speaker": "user", "confidence": 0.95, "entities": ["预发布环境"],
            }
        ]
        return SimpleNamespace(content=json.dumps(rows, ensure_ascii=False))


def _fakeAgent(llm, agent_id="agent-scan"):
    return SimpleNamespace(config=SimpleNamespace(agent_id=agent_id), llm_client=llm)


class TestScanChunkingDefaultOffAndFallback:
    def testDefaultOffConstantsAndEnv(self, monkeypatch):
        monkeypatch.delenv(dp.SCAN_CHUNKING_ENV, raising=False)
        assert dp.SCAN_CHUNK_MIN_TURNS == 3
        assert dp.SCAN_CHUNK_MAX_CHARS == 40000
        assert dp.scanChunkingEnabled() is False
        assert distiller.distillScanEnabled() is False
        assert distiller.SCAN_MINI_BATCH_PIECES >= 2

    def testNonConversationFallsBackToFixedCutWithoutDifference(self, monkeypatch, tmp_path):
        doc_text = (
            "普通业务文档第一段，说明部署纪律与审批流程。" * 8
            + "\n\n"
            + "普通业务文档第二段，说明验收口径与记录模板。" * 8
        )
        monkeypatch.delenv(dp.SCAN_CHUNKING_ENV, raising=False)
        fixed = dp.parse_document(doc_text.encode("utf-8"), "notes.txt")
        monkeypatch.setenv(dp.SCAN_CHUNKING_ENV, "1")
        scanned = dp.parse_document(doc_text.encode("utf-8"), "notes.txt")
        assert not dp.isConversationText(doc_text)
        def _stripDocId(chunks):
            return [{k: v for k, v in chunk.items() if k != "doc_id"} for chunk in chunks]

        assert _stripDocId(scanned.chunks) == _stripDocId(fixed.chunks)
        assert scanned.parents == fixed.parents
        assert scanned.content == fixed.content
        assert "chunk_mode" not in scanned.metadata

        # 文档蒸馏：非对话 scan 打开也逐位走旧路
        monkeypatch.setattr(distiller, "get_pending_memory_store",
                            lambda: PendingMemoryStore(str(tmp_path / "p-scan.db")))
        monkeypatch.setattr(distiller, "distillMode", lambda: "sparse")
        distiller.resetDistillerBreaker("agent-scan")

        def fixedDoc():
            parsed = dp.parse_document(doc_text.encode("utf-8"), "notes.txt")
            if not parsed.chunks:
                parsed.chunks = [{"chunk_id": "c1", "doc_id": parsed.doc_id, "content": doc_text}]
            addChunkContext(parsed, contextChars=120)
            return parsed

        promptsOff, promptsOn = [], []

        class EchoLlm:
            def __init__(self, sink):
                self.sink = sink

            async def chat(self, messages, temperature=0.0, max_tokens=None):
                self.sink.append(messages[-1]["content"])
                return SimpleNamespace(content="[]")

        monkeypatch.delenv(dp.SCAN_CHUNKING_ENV, raising=False)
        off = asyncio.run(distiller.distillDocumentMemory(
            _fakeAgent(EchoLlm(promptsOff)), fixedDoc(), scope=SCOPE, source_id="doc-f",
        ))
        monkeypatch.setenv(dp.SCAN_CHUNKING_ENV, "1")
        on = asyncio.run(distiller.distillDocumentMemory(
            _fakeAgent(EchoLlm(promptsOn)), fixedDoc(), scope=SCOPE, source_id="doc-f",
        ))
        assert on == off, f"非对话回退结果有差异: {on} vs {off}"
        assert promptsOn == promptsOff
        assert not any("任务扫描器" in p for p in promptsOn)

    def testDefaultOffDistillationDoesNotEmitOutlinePrompt(self, monkeypatch, tmp_path):
        store = PendingMemoryStore(str(tmp_path / "pending.db"))
        monkeypatch.setattr(distiller, "get_pending_memory_store", lambda: store)
        monkeypatch.setattr(distiller, "distillMode", lambda: "sparse")
        monkeypatch.delenv(dp.SCAN_CHUNKING_ENV, raising=False)
        distiller.resetDistillerBreaker("agent-scan")
        text = _conversation(6)
        parsed = dp.parse_document(text.encode("utf-8"), "chat.txt")
        llm = ScanLlm(turn_count=6)
        try:
            result = asyncio.run(distiller.distillDocumentMemory(
                _fakeAgent(llm), parsed, scope=SCOPE, source_id="doc-off",
            ))
        finally:
            store.close()
        assert set(result.keys()) == {
            "candidates", "submitted", "skipped_sensitive", "duplicates", "agent_id",
        }
        assert not llm.outline_prompts, "默认 off 不得发 outline 请求"
        assert len(llm.prompts) == len(parsed.chunks)


class TestScanChunkBoundaries:
    def testOutlinePromptEvalCaseRedGreen(self):
        from neurova.benchmark.suite_eval import EvalCase, assertCaseRedGreen

        turns = _turns_for(_conversation(6))
        prompt = dp.buildScanOutlinePrompt(turns)

        def check(answer):
            try:
                rows = json.loads(answer)
            except (TypeError, ValueError):
                return False, 0.0, {"reason": "not_json"}
            ok = (
                isinstance(rows, list) and len(rows) == len(turns)
                and all(isinstance(r, dict) and "summary" in r and "boundary" in r for r in rows)
                and isinstance(rows[0].get("boundary"), bool)
            )
            return ok, 1.0 if ok else 0.0, {"rows": len(rows) if isinstance(rows, list) else 0}

        case = EvalCase(
            case_id="hs25-scan-outline-001", suite_id="memory-distill-v1",
            prompt=prompt, check=check, subject_id="memory.distiller.scan_outline",
            source={"kind": "review", "ref": "HS-25"},
            cost_hint={"model": "deterministic", "est_tokens": 0},
        )
        oldAnswer = json.dumps([
            {"turn": i, "summary": "一句话摘要"} for i in range(len(turns))
        ], ensure_ascii=False)
        newAnswer = json.dumps(_outline(len(turns)), ensure_ascii=False)
        assertCaseRedGreen(case, lambda _p: oldAnswer, lambda _p: newAnswer)
        assert "任务扫描器" in prompt and "boundary" in prompt and "summary" in prompt
        assert "第1轮" in prompt and "禁止" in prompt

    def testParseOutlineAndInvalidFallback(self):
        turns = _turns_for(_conversation(5))
        parsed = dp.parseScanOutlineResponse(json.dumps(_outline(5, (2,)), ensure_ascii=False), turns)
        assert len(parsed) == 5
        assert [row["boundary"] for row in parsed] == [False, False, True, False, True]
        assert all(row["summary"] for row in parsed)
        # 缺失轮次补齐 / 畸形输入显式抛错
        partial = dp.parseScanOutlineResponse(json.dumps([{"turn": 0, "summary": "只有轮零", "boundary": False}]), turns)
        assert len(partial) == 5 and partial[0]["summary"] == "只有轮零" and partial[1]["summary"]
        with pytest.raises(ValueError):
            dp.parseScanOutlineResponse("not-json-at-all", turns)

    def testPiecesCoverFullContentNoOverlapNoGapAndBoundaries(self):
        turns = 9
        text = _conversation(turns)
        outline = _outline(turns, (2, 5, 8))
        pieces = dp.buildScanPieces(text, outline)
        assert len(pieces) == 3
        assert pieces[0]["char_start"] == 0
        assert pieces[-1]["char_end"] == len(text)
        for index, piece in enumerate(pieces):
            assert piece["index"] == index
            assert piece["content"] == text[piece["char_start"]:piece["char_end"]]
            assert piece["turn_count"] >= dp.SCAN_CHUNK_MIN_TURNS
            assert len(piece["content"]) <= dp.SCAN_CHUNK_MAX_CHARS
            if index:
                assert pieces[index - 1]["char_end"] == piece["char_start"], "存在缺口或重叠"
        assert [p["turn_count"] for p in pieces] == [3, 3, 3]
        assert "任务1" in pieces[0]["summary"] and "任务3" in pieces[2]["summary"]

    def testOversizedTurnSplitsUnderCapWithoutGaps(self):
        long_body = "超长单轮" + ("甲乙丙丁戊己庚辛壬癸" * 4500)  # > 40k chars
        text = f"用户：{long_body}\n助手：收到"
        turns = _turns_for(text)
        pieces = dp.buildScanPieces(text, _outline(len(turns), (0,)))
        assert len(pieces) >= 2
        assert pieces[0]["char_start"] == 0 and pieces[-1]["char_end"] == len(text)
        assert all(len(p["content"]) <= dp.SCAN_CHUNK_MAX_CHARS for p in pieces)
        for index, piece in enumerate(pieces):
            assert piece["content"] == text[piece["char_start"]:piece["char_end"]]
            if index:
                assert pieces[index - 1]["char_end"] == piece["char_start"]

    def testParseDocumentScanConversationShapeAndFallback(self, monkeypatch):
        text = _conversation(9)
        monkeypatch.setenv(dp.SCAN_CHUNKING_ENV, "1")
        parsed = dp.parse_document(text.encode("utf-8"), "chat.txt", scan_outline=_outline(9, (2, 5, 8)))
        assert parsed.metadata.get("chunk_mode") == "scan"
        assert len(parsed.chunks) == 3
        expected = dp.buildScanPieces(
            parsed.content, _outline(9, (2, 5, 8)),
            turns=dp.splitConversationTurns(parsed.content),
        )
        assert [c["content"] for c in parsed.chunks] == [p["content"] for p in expected]
        assert all(c["char_start"] < c["char_end"] for c in parsed.chunks)
        # 非对话回退不写 scan 元数据
        fallback = dp.parse_document(
            ("普通文档正文" * 100).encode("utf-8"), "doc.txt",
        )
        assert "chunk_mode" not in fallback.metadata


class TestDocumentDistillScanMode:
    def _runFixedAndScan(self, monkeypatch, tmp_path, *, storeName="pending.db"):
        holder = {}
        monkeypatch.setattr(distiller, "get_pending_memory_store", lambda: holder["store"])
        monkeypatch.setattr(distiller, "distillMode", lambda: "sparse")
        monkeypatch.setattr("neurova.embedding.get_embedding_engine", lambda: FakeEmbeddingEngine())
        distiller.resetDistillerBreaker("agent-scan")
        text = _conversation(12)
        monkeypatch.delenv(dp.SCAN_CHUNKING_ENV, raising=False)
        fixedDoc = dp.parse_document(text.encode("utf-8"), "chat.txt")
        fixedLlm = ScanLlm(turn_count=12)
        holder["store"] = PendingMemoryStore(str(tmp_path / f"fixed-{storeName}"))
        try:
            fixed = asyncio.run(distiller.distillDocumentMemory(
                _fakeAgent(fixedLlm), fixedDoc, scope=SCOPE, source_id="doc-fixed",
            ))
        finally:
            holder["store"].close()

        distiller.resetDistillerBreaker("agent-scan")
        monkeypatch.setenv(dp.SCAN_CHUNKING_ENV, "1")
        scanLlm = ScanLlm(turn_count=12)
        parsed = ParsedDocument(
            doc_id="doc-scan", source_type="txt", source_path="chat.txt",
            ingest_time="", content=fixedDoc.content, metadata={},
            pages=[{"page": 1, "text": fixedDoc.content}], chunks=fixedDoc.chunks,
        )
        holder["store"] = PendingMemoryStore(str(tmp_path / f"scan-{storeName}"))
        try:
            scan = asyncio.run(distiller.distillDocumentMemory(
                _fakeAgent(scanLlm), parsed, scope=SCOPE, source_id="doc-scan",
            ))
        finally:
            pass
        return holder["store"], text, fixedLlm, fixed, scanLlm, scan

    def testScanLowersCallsAndTokensAndKeepsKeyFacts(self, monkeypatch, tmp_path):
        from neurova.context.token_estimator import estimate_tokens

        store, text, fixedLlm, fixed, scanLlm, scan = self._runFixedAndScan(
            monkeypatch, tmp_path,
        )
        try:
            rows = store.list_pending(scope=SCOPE)
        finally:
            store.close()
        assert scan["scan"] is True and scan["chunk_mode"] == "scan"
        assert len(scanLlm.outline_prompts) == 1, "outline 应只调一次"
        assert len(scanLlm.prompts) < len(fixedLlm.prompts), (
            f"scan calls={len(scanLlm.prompts)} fixed={len(fixedLlm.prompts)}"
        )
        scanTokens = sum(estimate_tokens(p) for p in scanLlm.prompts)
        fixedTokens = sum(estimate_tokens(p) for p in fixedLlm.prompts)
        assert scanTokens < fixedTokens, f"scan tokens={scanTokens} fixed={fixedTokens}"
        assert scan["pieces"] >= 2 and scan["batches"] >= 1
        assert scan["outline_source"] == "llm"
        assert rows, "scan 应产出候选"
        assert any("预发布环境" in row.get("source_sentence", "") or
                   "预发布环境" in row.get("content", "") for row in rows)
        assert scan["submitted"] >= 1

    def testMiniBatchGroupsPieces(self, monkeypatch, tmp_path):
        store, _, _, _, scanLlm, scan = self._runFixedAndScan(monkeypatch, tmp_path)
        try:
            assert scan["pieces"] == 4  # 12 轮 / 每片 3 轮，边界 2,5,8,11
            assert scan["batches"] == 2  # 3 片/批 → 3+1
            assert scan["llm_calls"] == 2
            assert len(scanLlm.extract_prompts) == 2
        finally:
            store.close()

    def testScanBudgetGateBlocksCallsAndMarksExhausted(self, monkeypatch, tmp_path):
        store = PendingMemoryStore(str(tmp_path / "budget.db"))
        monkeypatch.setattr(distiller, "get_pending_memory_store", lambda: store)
        monkeypatch.setattr(distiller, "distillMode", lambda: "sparse")
        distiller.resetDistillerBreaker("agent-scan")
        monkeypatch.setenv(dp.SCAN_CHUNKING_ENV, "1")
        monkeypatch.setenv(distiller.SCAN_DOC_TOKEN_BUDGET_ENV, "5")
        text = _conversation(6)
        parsed = ParsedDocument(
            doc_id="doc-budget", source_type="txt", source_path="chat.txt",
            ingest_time="", content=text, metadata={},
            pages=[{"page": 1, "text": text}], chunks=[],
        )
        llm = ScanLlm(turn_count=6)
        try:
            result = asyncio.run(distiller.distillDocumentMemory(
                _fakeAgent(llm), parsed, scope=SCOPE, source_id="doc-budget",
            ))
        finally:
            store.close()
        assert result["budget_exhausted"] is True
        assert result["llm_calls"] == 0 and result["outline_calls"] == 0
        assert llm.prompts == [], "预算不足时必须在调用前封口"
        assert result["submitted"] == 0

    def testOutlineInvalidJsonFallsBackHonestly(self, monkeypatch, tmp_path):
        store = PendingMemoryStore(str(tmp_path / "fallback.db"))
        monkeypatch.setattr(distiller, "get_pending_memory_store", lambda: store)
        monkeypatch.setattr(distiller, "distillMode", lambda: "sparse")
        distiller.resetDistillerBreaker("agent-scan")
        monkeypatch.setenv(dp.SCAN_CHUNKING_ENV, "1")
        text = _conversation(6)
        parsed = ParsedDocument(
            doc_id="doc-bad-outline", source_type="txt", source_path="chat.txt",
            ingest_time="", content=text, metadata={},
            pages=[{"page": 1, "text": text}], chunks=[],
        )
        llm = ScanLlm(turn_count=6, outline_reply="not valid json")
        try:
            result = asyncio.run(distiller.distillDocumentMemory(
                _fakeAgent(llm), parsed, scope=SCOPE, source_id="doc-bad-outline",
            ))
        finally:
            store.close()
        assert result["outline_source"] == "deterministic_fallback"
        assert result["outline_calls"] == 1
        assert result["pieces"] >= 1, "outline 失败仍应确定性切块继续抽取"

    def testEmbeddingCoalescerMergesNearDuplicatesAndBatchesOnce(self, monkeypatch, tmp_path):
        store = PendingMemoryStore(str(tmp_path / "embed.db"))
        monkeypatch.setattr(distiller, "get_pending_memory_store", lambda: store)
        monkeypatch.setattr(distiller, "distillMode", lambda: "sparse")
        fakeEngine = FakeEmbeddingEngine()
        monkeypatch.setattr("neurova.embedding.get_embedding_engine", lambda: fakeEngine)
        distiller.resetDistillerBreaker("agent-scan")
        monkeypatch.setenv(dp.SCAN_CHUNKING_ENV, "1")
        text = _conversation(6)
        parsed = ParsedDocument(
            doc_id="doc-embed", source_type="txt", source_path="chat.txt",
            ingest_time="", content=text, metadata={},
            pages=[{"page": 1, "text": text}], chunks=[],
        )
        candidates = [
            {"content": "项目发布流程采用蓝色环境验证", "category": "project",
             "memory_type": "semantic", "speaker": "user", "confidence": 0.95,
             "entities": ["蓝色环境"]},
            {"content": "项目发布流程使用蓝环境验证", "category": "project",
             "memory_type": "semantic", "speaker": "user", "confidence": 0.95,
             "entities": ["蓝色环境"]},
            {"content": "用户偏好绿色主题界面", "category": "preference",
             "memory_type": "semantic", "speaker": "user", "confidence": 0.95,
             "entities": ["绿色主题"]},
        ]
        llm = ScanLlm(turn_count=6, candidates=candidates)
        try:
            result = asyncio.run(distiller.distillDocumentMemory(
                _fakeAgent(llm), parsed, scope=SCOPE, source_id="doc-embed",
            ))
            rows = store.list_pending(scope=SCOPE)
        finally:
            store.close()
        assert result["embedding"]["status"] == "ok"
        assert result["embedding"]["coalesced"] >= 1
        assert result["submitted"] == len(rows)
        assert len(rows) == 2, f"近重复候选应合并，实得 {[r.get('content') for r in rows]}"
        assert len(fakeEngine.batches) == 1, "候选嵌入应合并为一次批量编码"
        assert len(fakeEngine.batches[0]) == 3, "唯一文本一次编码不重复"

    def testEmbeddingUnavailableDoesNotBlock(self, monkeypatch, tmp_path):
        store = PendingMemoryStore(str(tmp_path / "noembed.db"))
        monkeypatch.setattr(distiller, "get_pending_memory_store", lambda: store)
        monkeypatch.setattr(distiller, "distillMode", lambda: "sparse")
        monkeypatch.setattr("neurova.embedding.get_embedding_engine", lambda: None)
        distiller.resetDistillerBreaker("agent-scan")
        monkeypatch.setenv(dp.SCAN_CHUNKING_ENV, "1")
        text = _conversation(6)
        parsed = ParsedDocument(
            doc_id="doc-noembed", source_type="txt", source_path="chat.txt",
            ingest_time="", content=text, metadata={},
            pages=[{"page": 1, "text": text}], chunks=[],
        )
        llm = ScanLlm(turn_count=6)
        try:
            result = asyncio.run(distiller.distillDocumentMemory(
                _fakeAgent(llm), parsed, scope=SCOPE, source_id="doc-noembed",
            ))
        finally:
            store.close()
        assert result["embedding"]["status"] == "unavailable"
        assert result["submitted"] >= 1, "嵌入不可用不得阻断抽取落候选"
