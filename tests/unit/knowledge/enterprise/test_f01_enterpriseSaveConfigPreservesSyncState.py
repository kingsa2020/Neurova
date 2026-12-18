# -*- coding: utf-8 -*-
"""知识 F-01：saveConfig 的 INSERT OR REPLACE 不得清掉 sync_interval_seconds / cursor。"""
from __future__ import annotations

import pytest

from neurova.knowledge.enterprise.registry import EnterpriseIngestor, listSyncTenants
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry


@pytest.fixture()
def kb(tmp_path):
    store = KnowledgeFactStore(str(tmp_path / "kb.db"))
    yield store
    store.close()


def _descriptor(sourceId: str):
    return {
        "sourceType": "sql",
        "sourceId": sourceId,
        "dialect": "sqlite",
        "database": "legacy.db",
        "cursorColumn": "id",
        "columns": ["id"],
        "subject": {"column": "id"},
        "predicate": {"termId": "row"},
        "object": {"column": "id", "kind": "column"},
    }


def testSaveConfigPreservesSyncIntervalAndCursor(kb):
    OntologyTermRegistry(kb).register("row", "relation")
    ingestor = EnterpriseIngestor(kb)
    ingestor.saveConfig("default", "src_keep", _descriptor("src_keep"), enabled=True)
    ingestor.setSyncInterval("default", "src_keep", 3600)
    ingestor.saveCursor("default", "src_keep", "cursor-token-7")

    # 再次保存描述符/启用态（表单提交/重放场景）
    ingestor.saveConfig("default", "src_keep", _descriptor("src_keep"), enabled=True)

    config = ingestor.loadConfig("default", "src_keep")
    assert config.get("sync_interval_seconds") == 3600, "saveConfig 清掉了定时同步间隔"
    assert config.get("cursor") == "cursor-token-7", "saveConfig 清掉了增量游标"
    assert "default" in listSyncTenants(kb)


def testSaveConfigDoesNotReopenStaleCursorAfterWrite(kb):
    OntologyTermRegistry(kb).register("row", "relation")
    ingestor = EnterpriseIngestor(kb)
    ingestor.saveConfig("default", "src_cur", _descriptor("src_cur"), enabled=False)
    ingestor.saveCursor("default", "src_cur", "cursor-2")
    ingestor.saveConfig("default", "src_cur", _descriptor("src_cur"), enabled=True)

    assert ingestor.loadConfig("default", "src_cur").get("cursor") == "cursor-2"
