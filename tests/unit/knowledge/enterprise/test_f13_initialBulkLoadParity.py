# -*- coding: utf-8 -*-
"""F-13：EnterpriseIngestor.initialBulkLoad 必须与持续同步对齐 entries 与共享投影。"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from neurova.channels.wecom_archive import ArchiveProjectionStore
from neurova.knowledge.enterprise.connectors_chat import (
    MEDIA_REF_COLUMN,
    ROW_COLUMNS,
    ChatChannelAdapter,
)
from neurova.knowledge.enterprise.protocols import ChangeBatch, SourceCursor
from neurova.knowledge.enterprise.registry import (
    EnterpriseIngestor,
    getSourceRegistry,
)
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry
from neurova.knowledge.repository import KnowledgeRepository

TARGET = "tenant-b"


def _storeRow(seq, msgid, **kw):
    row = {"seq": seq, "msgid": msgid, "publickey_ver": "v1", "action": "send",
           "msgtype": "text" if not kw.get("mediaRef") else "image",
           "from_id": "userid_a", "tolist": '["userid_b"]', "roomid": "wrRoom1",
           "msgtime_ms": 1700000000000 + seq, "text": "", "media_ref": ""}
    row.update(kw)
    return row


def _archiveDescriptor(dbPath):
    return {
        "sourceType": "chat", "vendor": "wecom", "chatSource": "archive",
        "columns": list(ROW_COLUMNS) + [MEDIA_REF_COLUMN],
        "logicalTable": "chat_archive",
        "subject": {"template": "chat:{chat_id}"},
        "predicate": {"termId": "spoke_in"},
        "object": {"kind": "column", "column": "sender"},
        "qualifiers": {}, "agentId": "default", "archiveDb": str(dbPath),
    }


def testInitialBulkLoadWritesArchiveEntriesOnlyOnRealRun(tmp_path, monkeypatch):
    dbPath = tmp_path / "archive.db"
    store = ArchiveProjectionStore(dbPath)
    try:
        store.appendBatch([
            _storeRow(1, "m1", text="正文一"),
            _storeRow(2, "m2", text="正文二"),
            _storeRow(3, "m3", msgtype="image", media_ref="sdkfileid_IMG_1"),
        ], nextSeq=3)
    finally:
        store.close()

    factStore = KnowledgeFactStore(str(tmp_path / "facts.db"))
    try:
        termRegistry = OntologyTermRegistry(factStore)
        termRegistry.registerMany([{"termId": "spoke_in", "kind": "relation"}])
        ingestor = EnterpriseIngestor(factStore, registry=termRegistry)
        testRepo = KnowledgeRepository(tmp_path / "knowledge")
        real = ChatChannelAdapter.writeArchiveEntries

        async def patched(self, rows, tenantId="default"):
            return await real(self, rows, tenantId=tenantId, repo=testRepo)

        monkeypatch.setattr(ChatChannelAdapter, "writeArchiveEntries", patched)
        ingestor.saveConfig("default", "src_archive", _archiveDescriptor(dbPath),
                            enabled=True)

        dry = asyncio.run(ingestor.initialBulkLoad(
            "default", "src_archive", dryRun=True))
        assert dry["dryRun"] is True
        assert testRepo.findBySource("default", "wecom_archive:m1", "default") is None

        result = asyncio.run(ingestor.initialBulkLoad(
            "default", "src_archive", dryRun=False))
        assert result["admitted"] == 3
        assert result["entries"] == {"written": 2, "duplicated": 0, "skipped": 1}
        entry = testRepo.findBySource("default", "wecom_archive:m1", "default")
        assert entry is not None and entry.get("content") == "正文一"
    finally:
        factStore.close()
        getSourceRegistry().unregister("src_archive")


class _RowsAdapter:
    def __init__(self, rows):
        self._rows = rows

    async def fetchBatch(self, cursor, limit):
        if cursor is not None and not cursor.isEmpty():
            return ChangeBatch(rows=[], nextCursor=None, hasMore=False)
        return ChangeBatch(rows=list(self._rows),
                           nextCursor=SourceCursor("2"), hasMore=False)

    async def health(self):
        from neurova.knowledge.enterprise.protocols import SourceHealth

        return SourceHealth(status="ok", reason="")


def testInitialBulkLoadProjectsShareTenants(tmp_path):
    store = KnowledgeFactStore(str(tmp_path / "kb.db"))
    try:
        OntologyTermRegistry(store).register("row", "relation")
        ingestor = EnterpriseIngestor(store)
        descriptor = {
            "sourceType": "sql", "sourceId": "src_share", "dialect": "sqlite",
            "database": "legacy.db", "cursorColumn": "id", "columns": ["id"],
            "subject": {"column": "id"}, "predicate": {"termId": "row"},
            "object": {"column": "id", "kind": "column"},
        }
        ingestor.saveConfig("default", "src_share", descriptor, enabled=True)
        ingestor.setShareTenants("default", "src_share", [TARGET])
        getSourceRegistry().register(
            "src_share", "sql", _RowsAdapter([{"id": "A"}, {"id": "B"}])
        )

        dry = asyncio.run(ingestor.initialBulkLoad(
            "default", "src_share", dryRun=True))
        assert dry["dryRun"] is True
        assert store.candidateFactsForConflict("A", "row", TARGET) == []

        result = asyncio.run(ingestor.initialBulkLoad(
            "default", "src_share", dryRun=False))
        assert result["admitted"] == 2
        assert result["projected"].get(TARGET) == 2
        targetFacts = store.candidateFactsForConflict("A", "row", TARGET)
        assert targetFacts, "共享租户分区必须收到投影事实"
        assert (targetFacts[0].get("qualifier") or {}).get("shared_from") == "default"
    finally:
        store.close()
        getSourceRegistry().unregister("src_share")
