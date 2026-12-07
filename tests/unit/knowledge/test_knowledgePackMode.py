# -*- coding: utf-8 -*-
"""AH-9 P4：D-25 知识包三态开关与导入/导出指标。"""

from __future__ import annotations

import pytest


def testModeDefaultsToOffAndRejectsIllegalValues(monkeypatch):
    from neurova.knowledge.ontology.domain_pack import knowledgePackMode

    monkeypatch.delenv("NEUROVA_ONTOLOGY_KNOWLEDGE_PACK", raising=False)
    assert knowledgePackMode() == "off"
    monkeypatch.setenv("NEUROVA_ONTOLOGY_KNOWLEDGE_PACK", "bogus")
    assert knowledgePackMode() == "off"


@pytest.mark.parametrize("value,expected", [
    ("export", "export"), (" FULL ", "full"), ("Off", "off"),
])
def testModeReadsLiveValue(monkeypatch, value, expected):
    from neurova.knowledge.ontology.domain_pack import knowledgePackMode

    monkeypatch.setenv("NEUROVA_ONTOLOGY_KNOWLEDGE_PACK", value)
    assert knowledgePackMode() == expected


def testGateMatrix(monkeypatch):
    from fastapi import HTTPException

    from neurova.api.endpoints.knowledge_ontology import _requireKnowledgePack

    monkeypatch.setenv("NEUROVA_ONTOLOGY_KNOWLEDGE_PACK", "off")
    for action in ("read", "import"):
        with pytest.raises(HTTPException) as caught:
            _requireKnowledgePack(action)
        assert caught.value.status_code == 403
        assert caught.value.detail == "knowledge_pack_disabled"

    monkeypatch.setenv("NEUROVA_ONTOLOGY_KNOWLEDGE_PACK", "export")
    _requireKnowledgePack("read")
    with pytest.raises(HTTPException):
        _requireKnowledgePack("import")

    monkeypatch.setenv("NEUROVA_ONTOLOGY_KNOWLEDGE_PACK", "full")
    _requireKnowledgePack("read")
    _requireKnowledgePack("import")


def testImportEndpointRejectsBeforeReadingBody(monkeypatch):
    import asyncio

    from fastapi import HTTPException
    from starlette.requests import Request

    from neurova.api.endpoints import knowledge_ontology as ko

    monkeypatch.setenv("NEUROVA_ONTOLOGY_KNOWLEDGE_PACK", "off")

    async def receive():
        raise AssertionError("mode off 不应读请求体")

    request = Request({"type": "http", "method": "POST", "path": "/",
                       "headers": [], "client": ("127.0.0.1", 1)}, receive)
    with pytest.raises(HTTPException) as caught:
        asyncio.run(ko.import_knowledge_pack(
            request, current_user={"role": "admin", "tenant_id": "default",
                                   "user_id": "1"}))
    assert caught.value.status_code == 403
    assert caught.value.detail == "knowledge_pack_disabled"


def _counterValue(counter) -> float:
    return float(counter._value.get())


def testImportExportAndChecksumMetrics(monkeypatch):
    from neurova.core.metrics import get_metrics

    metrics = get_metrics()
    exportsBefore = _counterValue(metrics.knowledge_pack_exports_total)
    importsBefore = _counterValue(metrics.knowledge_pack_imports_total)
    addedBefore = _counterValue(metrics.knowledge_pack_facts_added_total)
    dedupedBefore = _counterValue(metrics.knowledge_pack_facts_deduped_total)
    tripleBefore = _counterValue(metrics.knowledge_pack_triple_conflicts_total)
    contentBefore = _counterValue(metrics.knowledge_pack_content_conflicts_total)
    remapBefore = _counterValue(metrics.knowledge_pack_tenant_remaps_total)
    checksumBefore = _counterValue(metrics.knowledge_pack_checksum_failures_total)

    metrics.record_knowledge_pack_export()
    metrics.record_knowledge_pack_import({
        "factsAdded": 2, "factsDeduped": 3, "tripleConflicts": 1,
        "contentConflicts": 4, "remapped": True,
    }, int(metrics.knowledge_pack_bytes_in_max._value.get()) + 1024)
    metrics.record_knowledge_pack_rejected("checksum_mismatch:facts")
    metrics.record_knowledge_pack_rejected("tenant_mismatch")

    assert _counterValue(metrics.knowledge_pack_exports_total) == exportsBefore + 1
    assert _counterValue(metrics.knowledge_pack_imports_total) == importsBefore + 1
    assert _counterValue(metrics.knowledge_pack_facts_added_total) == addedBefore + 2
    assert _counterValue(metrics.knowledge_pack_facts_deduped_total) == dedupedBefore + 3
    assert _counterValue(metrics.knowledge_pack_triple_conflicts_total) == tripleBefore + 1
    assert _counterValue(metrics.knowledge_pack_content_conflicts_total) == contentBefore + 4
    assert _counterValue(metrics.knowledge_pack_tenant_remaps_total) == remapBefore + 1
    assert _counterValue(metrics.knowledge_pack_checksum_failures_total) == checksumBefore + 1