from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from neurova.knowledge.document_pipeline import ParsedDocument, addChunkContext
from neurova.memory.pending_memory import PendingMemoryStore
from neurova.memory import distiller


SCOPE_A = ("agent-a", "tenant-a", "user-a", "direct")
SCOPE_B = ("agent-a", "tenant-a", "user-b", "direct")


def test_chunk_context_is_bounded_and_never_crosses_document():
    parsed = ParsedDocument(
        doc_id="doc-a", source_type="md", source_path="a.md", ingest_time="",
        content="", metadata={}, chunks=[
            {"chunk_id": "a1", "doc_id": "doc-a", "content": "甲" * 500},
            {"chunk_id": "a2", "doc_id": "doc-a", "content": "乙" * 500},
            {"chunk_id": "b1", "doc_id": "doc-b", "content": "丙" * 500},
        ],
    )
    addChunkContext(parsed, contextChars=120)
    first, second, foreign = parsed.chunks
    assert first["context_before"] == ""
    assert first["context_after"] == "乙" * 120
    assert second["context_before"] == "甲" * 120
    assert second["context_after"] == ""
    assert foreign["context_before"] == foreign["context_after"] == ""
    assert "甲" * 120 in first["extraction_text"]
    assert "丙" not in first["extraction_text"]


def test_pending_fingerprint_is_scoped_per_owner(tmp_path):
    store = PendingMemoryStore(str(tmp_path / "pending.db"))
    try:
        first = store.propose("同一事实", proposed_by="distiller", scope=SCOPE_A)
        second = store.propose("同一事实", proposed_by="distiller", scope=SCOPE_B)
        assert first["id"] != second["id"]
        assert [row["id"] for row in store.list_pending(scope=SCOPE_A)] == [first["id"]]
        assert [row["id"] for row in store.list_pending(scope=SCOPE_B)] == [second["id"]]
    finally:
        store.close()


def test_document_distillation_scheduler_pins_owner_scope(monkeypatch, tmp_path):
    from neurova.evolution.job_queue import reset_evolution_job_queue
    from neurova.memory_jobs import getMemoryJob

    reset_evolution_job_queue()
    monkeypatch.setenv("NEUROVA_EVOLUTION_JOBS_DB", str(tmp_path / "jobs.db"))
    seen = {}

    async def fakeDistill(agent, document, *, scope, source_id=""):
        seen.update(scope=scope, source_id=source_id)

    monkeypatch.setattr(distiller, "distillEnabled", lambda: True)
    monkeypatch.setattr(distiller, "distillDocumentMemory", fakeDistill)
    import neurova.api.endpoints as endpoints
    monkeypatch.setattr(endpoints, "get_agent_instance", lambda agent_id: SimpleNamespace(agent_id=agent_id))
    document = SimpleNamespace(chunks=[])

    async def run():
        scheduled = distiller.scheduleDocumentMemory(
            "agent-a", document, {"user_id": "user-a", "neuser_id": "tenant-a"}, source_id="doc-a",
        )
        assert scheduled is not None
        await scheduled["task"]
        return getMemoryJob(scheduled["job_id"])

    try:
        job = asyncio.run(run())
        assert job["status"] == "done"
        assert tuple(job[key] for key in ("agent_id", "neuser_id", "user_id", "chat_scope")) == SCOPE_A
    finally:
        reset_evolution_job_queue()
    assert seen == {"scope": SCOPE_A, "source_id": "doc-a"}


def test_document_distillation_uses_neighbor_context_and_persists_scope(tmp_path, monkeypatch):
    store = PendingMemoryStore(str(tmp_path / "pending.db"))
    monkeypatch.setattr(distiller, "get_pending_memory_store", lambda: store)
    monkeypatch.setattr(distiller, "distillMode", lambda: "sparse")
    distiller.resetDistillerBreaker("agent-a")
    prompts = []

    class Llm:
        async def chat(self, messages, temperature=0.0, max_tokens=None):
            prompts.append(messages[-1]["content"])
            return SimpleNamespace(content=json.dumps([
                {"content": "项目使用蓝色发布", "category": "project", "memory_type": "semantic"}
            ], ensure_ascii=False))

    parsed = ParsedDocument(
        doc_id="doc-a", source_type="md", source_path="a.md", ingest_time="",
        content="", metadata={}, chunks=[
            {"chunk_id": "a1", "doc_id": "doc-a", "content": "发布流程必须经过预发布环境并完成检查。"},
            {"chunk_id": "a2", "doc_id": "doc-a", "content": "蓝色环境承载本次发布的最终验证。"},
        ],
    )
    addChunkContext(parsed, contextChars=120)
    agent = SimpleNamespace(config=SimpleNamespace(agent_id="agent-a"), llm_client=Llm())
    try:
        result = asyncio.run(distiller.distillDocumentMemory(
            agent, parsed, scope=SCOPE_A, source_id="doc-a",
        ))
        assert result["submitted"] >= 1, result
        assert any("发布流程" in prompt and "蓝色环境" in prompt for prompt in prompts)
        rows = store.list_pending(scope=SCOPE_A)
        assert rows
        assert {tuple(row[key] for key in distiller.PENDING_SCOPE_KEYS) for row in rows} == {SCOPE_A}
    finally:
        store.close()
