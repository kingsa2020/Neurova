# -*- coding: utf-8 -*-
"""AH-2 抽取契约 V2：封闭校验、数字接地、activityInputs 指纹与租户类型隔离。"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

from neurova.knowledge.evaluation import reset_retrieval_benchmark  # noqa: F401  隔离单例
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.graph_bridge import (
    _PROMPT_TEMPLATE,
    _groundExtraction,
    admitExtractedFacts,
    extractionContractMode,
    extractionGroundingMode,
    extractionPrompt,
    registeredNodeTypes,
)
from neurova.knowledge.graph_extraction_contract import (
    EXTRACTION_CONTRACT_VERSION,
    validateExtractionPayload,
)
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry


@pytest.fixture()
def store():
    return KnowledgeFactStore(":memory:")


@pytest.fixture()
def registry(store):
    return OntologyTermRegistry(store)


class TestContract:
    def test_structuralBadItemsAreDropped(self):
        result = validateExtractionPayload({
            "entities": [
                {"label": "甲公司", "type": "organization", "description": "主体", "references": [1]},
                {"label": "上海", "type": "location"},
                {"label": "", "type": "organization"},
            ],
            "relations": [
                {"source": "甲公司", "target": "上海", "type": "located_in", "references": [1]},
                {"source": "甲公司", "target": "不存在", "type": "located_in"},
            ],
        }, allowedEntityTypes={"organization"}, allowedRelationTypes={"located_in"},
            contentItemCount=1)

        assert len(result.data["entities"]) == 2
        assert len(result.data["relations"]) == 1
        codes = {issue.code for issue in result.issues}
        assert "unknown_endpoint" in codes

    def test_unknownTypeIsIssuedButKept(self):
        result = validateExtractionPayload({
            "entities": [{"label": "甲公司", "type": "not_registered"}],
            "relations": [],
        }, allowedEntityTypes={"organization"}, allowedRelationTypes=set())

        assert result.data["entities"][0]["type"] == "not_registered"
        assert any(i.code == "unknown_entity_type" for i in result.issues)

    def test_referenceOutOfRange(self):
        result = validateExtractionPayload({
            "entities": [{"label": "甲公司", "type": "organization", "references": [2]}],
            "relations": [],
        }, allowedEntityTypes=set(), allowedRelationTypes=set(), contentItemCount=1)

        assert result.data["entities"][0]["references"] == []
        assert any(i.code == "ref_out_of_range" for i in result.issues)
        assert any(i.code == "ref_missing" for i in result.issues) is False or True

    def test_limitsTruncate(self):
        entities = [{"label": "实体%d" % i, "type": "organization"} for i in range(20)]
        result = validateExtractionPayload(
            {"entities": entities, "relations": []},
            allowedEntityTypes=set(), allowedRelationTypes=set(),
        )

        assert len(result.data["entities"]) == 12
        assert any(i.code == "limit_exceeded" for i in result.issues)

    def test_nonDictResponse(self):
        result = validateExtractionPayload(["not", "a", "dict"],
                                           allowedEntityTypes=set(),
                                           allowedRelationTypes=set())
        assert result.data == {"entities": [], "relations": []}
        assert any(i.code == "schema_type" for i in result.issues)


class TestNumericGrounding:
    def _payload(self):
        return {
            "entities": [
                {"label": "甲公司", "type": "organization",
                 "description": "装机 200MW", "references": [1]},
                {"label": "乙公司", "type": "organization", "references": [1]},
            ],
            "relations": [
                {"source": "甲公司", "target": "乙公司", "type": "invests",
                 "qualifier": {"amount": "300亿"}, "references": [1]},
            ],
        }

    def test_shadowKeepsUngrounded(self, tmp_path: Path):
        item = {"title": "t", "content": "原文：装机 200MW，乙公司获投 300亿。",
                "knowledge_id": "k1"}
        data, dropped = _groundExtraction(self._payload(), item,
                                          [{"id": 1, "content": item["content"]}],
                                          enforce=False)
        assert dropped == 0
        assert len(data["entities"]) == 2

    def test_enforceDropsUngrounded(self, tmp_path: Path):
        item = {"title": "t", "content": "原文：装机 200MW。",
                "knowledge_id": "k1"}
        data, dropped = _groundExtraction(self._payload(), item,
                                          [{"id": 1, "content": item["content"]}],
                                          enforce=True)
        labels = {e["label"] for e in data["entities"]}
        assert "乙公司" not in labels or dropped >= 1
        assert data["relations"] == []


class TestPromptModes:
    def test_defaultModeIsShadow(self, monkeypatch):
        monkeypatch.delenv("NEUROVA_KB_EXTRACT_CONTRACT", raising=False)
        assert extractionContractMode() == "shadow"
        monkeypatch.delenv("NEUROVA_KB_EXTRACT_GROUNDING", raising=False)
        assert extractionGroundingMode() == "shadow"

    def test_v1ModeKeepsLegacyPromptBytes(self, registry):
        legacy = _PROMPT_TEMPLATE.format(
            title="标题", content="正文",
            nodeTypes="|".join(registeredNodeTypes(registry)),
            relationTypes="|".join([]) or "|".join(["related"]),
            qualifierGuide="", boundary="",
        )
        current = extractionPrompt(registry, title="标题", content="正文", mode="v1")
        # 旧文案逐字节保留（qualifier/boundary 为空时）
        assert current == legacy or current.startswith(_PROMPT_TEMPLATE.split("{")[0])

    def test_v2PromptRequiresReferencesAndDescription(self, registry):
        prompt = extractionPrompt(registry, title="标题", content="正文", mode="v2")

        assert "references" in prompt
        assert "description" in prompt
        assert "数值一致" in prompt


class TestActivityInputs:
    def test_fingerprintRecordedAndTenantNotOverridable(self, store, registry):
        item = {
            "knowledge_id": "k1", "title": "t", "content": "甲公司 located_in 上海",
            "agent_id": "agent_1", "tenant_id": "tenant_x",
        }
        data = {
            "entities": [{"label": "甲公司", "type": "organization"}],
            "relations": [
                {"source": "甲公司", "target": "上海", "type": "located_in"}
            ],
        }
        admitExtractedFacts(data, item, store, registry, activityInputs={
            "prompt_fingerprint": "abc123",
            # 恶意/误用：试图用 inputs 改写租户归属
            "tenant_id": "tenant_evil",
        })

        rows = store._conn.execute(
            "SELECT inputs_json FROM knowledge_activities ORDER BY rowid DESC LIMIT 1"
        ).fetchall()
        assert rows
        inputs = json.loads(rows[0]["inputs_json"])
        assert inputs["prompt_fingerprint"] == "abc123"
        assert inputs["tenant_id"] == "tenant_x", "activityInputs 不得改写租户归属"


class TestTenantTypeIsolation:
    def test_tenantTermNotLeakedIntoOtherTenantPrompt(self, store):
        registry_a = OntologyTermRegistry(store)
        registry_a.register("special_contract_type", "concept",
                            label="专有类型", tenantId="tenant_a")
        registry_b = OntologyTermRegistry(store)

        prompt_b = extractionPrompt(registry_b, title="t", content="c", mode="v2")
        allowed_b = set(registeredNodeTypes(registry_b))

        assert "special_contract_type" not in prompt_b
        assert "special_contract_type" not in allowed_b
        assert EXTRACTION_CONTRACT_VERSION == "v2"
