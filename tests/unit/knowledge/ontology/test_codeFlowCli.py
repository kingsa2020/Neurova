# -*- coding: utf-8 -*-
"""UO-8：本体即代码 CLI 流程（validate → diff → approve → export）判据。

- `buildOntologyPlan` 只读：产出计划摘要（64 位 hex）、变更清单与影响标注，零落库；
  摘要绑定「源文档 + 当前本体实况」——实况变了摘要随之变化；
- `applyOntologySource` 必须核对审批摘要：不匹配/预检不过一律拒且零落盘；
  匹配则走既有 `OntologyPipeline.run` 成版并写基线；
- CLI：`validate --file` 打印摘要；`approve --file --plan <digest> --reason` 落版；
  `diff --from <baseline>` 读 `OntologyPipeline.diff`；`export` 产出 Turtle；
- 官方 Ossie ontology 文档同样可作 `--file` 输入（复用标准兼容层）。
"""

from __future__ import annotations

import re

import pytest
import yaml

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology import cli, code_flow
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry


@pytest.fixture
def kb(tmp_path):
    db = str(tmp_path / "uo8_code_flow.db")
    store = KnowledgeFactStore(db)
    yield db, store
    store.close()


def _nativeDoc():
    return {
        "format": "neurova-ontology-ossie/1",
        "semantic_layer": {
            "terms": [
                {"id": "device", "kind": "concept", "name": "设备"},
                {"id": "router", "kind": "concept", "name": "路由器",
                 "parent": "device", "description": "网络路由器"},
            ],
            "rules": [],
        },
    }


def _officialDoc():
    return {
        "version": "0.3.0.dev0",
        "name": "code_flow_demo",
        "concepts": [
            {"name": "device", "type": "EntityType", "description": "设备"},
            {"name": "router", "type": "EntityType", "extends": ["device"]},
        ],
    }


def _digestFrom(output: str) -> str:
    match = re.search(r"[0-9a-f]{64}", output)
    assert match, "CLI 输出里必须打印 64 位计划摘要：%r" % output
    return match.group(0)


class TestOntologyPlan:
    def testPlanIsReadOnlyAndReportsPlannedChanges(self, kb):
        _db, store = kb
        plan = code_flow.buildOntologyPlan(store, _nativeDoc(), tenantId="default")
        assert plan["valid"] is True
        assert plan["preflight"] == []
        assert len(plan["digest"]) == 64
        assert plan["format"] == "ossie_native"
        assert set(plan["changes"]["terms"]["added"]) >= {"device", "router"}
        assert plan["changes"]["terms"]["removed"] == []
        assert OntologyTermRegistry(store).term("device") is None, "计划阶段零落库"

    def testDigestBindsLiveState(self, kb):
        _db, store = kb
        first = code_flow.buildOntologyPlan(store, _nativeDoc(), tenantId="default")
        OntologyTermRegistry(store).register("sensor", "concept", label="传感器")
        second = code_flow.buildOntologyPlan(store, _nativeDoc(), tenantId="default")
        assert first["digest"] != second["digest"], "实况变化后旧摘要必须失效"

    def testMissingParentAndKindFlipArePreflightFindings(self, kb):
        _db, store = kb
        registry = OntologyTermRegistry(store)
        registry.register("device", "concept", label="设备")

        orphan = {
            "format": "neurova-ontology-ossie/1",
            "semantic_layer": {"terms": [
                {"id": "ghost_child", "kind": "concept", "name": "孤儿",
                 "parent": "Ghost"},
            ]},
        }
        plan = code_flow.buildOntologyPlan(store, orphan, tenantId="default")
        assert plan["valid"] is False
        assert any("Ghost" in str(f.get("finding")) for f in plan["preflight"])

        flip = {
            "format": "neurova-ontology-ossie/1",
            "semantic_layer": {"terms": [
                {"id": "device", "kind": "relation", "name": "设备"},
            ]},
        }
        plan = code_flow.buildOntologyPlan(store, flip, tenantId="default")
        assert plan["valid"] is False
        assert any("kind" in str(f.get("finding")) for f in plan["preflight"])

    def testOfficialOssieDocumentAcceptedAsSource(self, kb):
        _db, store = kb
        plan = code_flow.buildOntologyPlan(store, _officialDoc(), tenantId="default")
        assert plan["format"] == "ossie_ontology"
        assert plan["valid"] is True
        assert set(plan["changes"]["terms"]["added"]) >= {"device", "router"}


class TestOntologyApply:
    def testWrongDigestRefusedWithZeroWrites(self, kb):
        _db, store = kb
        with pytest.raises(ValueError, match="摘要"):
            code_flow.applyOntologySource(
                store, _nativeDoc(), approveDigest="0" * 64,
                tenantId="default", actor="cli", reason="错摘要")
        assert OntologyTermRegistry(store).term("device") is None

    def testApprovedDigestAppliesAndWritesBaseline(self, kb):
        _db, store = kb
        plan = code_flow.buildOntologyPlan(store, _nativeDoc(), tenantId="default")
        result = code_flow.applyOntologySource(
            store, _nativeDoc(), approveDigest=plan["digest"],
            tenantId="default", actor="cli", reason="评审通过")
        assert result["accepted"] is True
        assert result["baselineId"].startswith("kb_")
        assert result["digest"] == plan["digest"]
        registry = OntologyTermRegistry(store)
        assert registry.term("device") is not None
        assert registry.term("router")["parent_term_id"] == "device"

    def testStalePlanRefused(self, kb):
        _db, store = kb
        plan = code_flow.buildOntologyPlan(store, _nativeDoc(), tenantId="default")
        OntologyTermRegistry(store).register("sensor", "concept", label="传感器")
        with pytest.raises(ValueError, match="摘要"):
            code_flow.applyOntologySource(
                store, _nativeDoc(), approveDigest=plan["digest"],
                tenantId="default", actor="cli", reason="过期计划")


class TestCliOntologyAsCodeFlow:
    def testValidateDiffApproveExportChain(self, kb, tmp_path, capsys):
        db, store = kb
        docPath = tmp_path / "ontology.yaml"
        docPath.write_text(yaml.safe_dump(_nativeDoc(), allow_unicode=True,
                                          sort_keys=False), encoding="utf-8")

        rc = cli.main(["validate", "--file", str(docPath), "--db", db])
        validateOut = capsys.readouterr().out
        assert rc == 0
        digest = _digestFrom(validateOut)
        assert "device" in validateOut and "router" in validateOut
        assert OntologyTermRegistry(store).term("device") is None, "validate 只读"

        rc = cli.main(["approve", "--file", str(docPath), "--plan", digest,
                       "--reason", "单元测试评审", "--actor", "tester", "--db", db])
        approveOut = capsys.readouterr().out
        assert rc == 0
        assert "device" in approveOut or "已应用" in approveOut or "基线" in approveOut
        registry = OntologyTermRegistry(store)
        assert registry.term("device") is not None
        assert registry.term("router")["parent_term_id"] == "device"

        baseline = ""
        match = re.search(r"kb_[0-9a-f]{12}", approveOut)
        if match:
            baseline = match.group(0)
        assert baseline, "approve 输出应带回基线 id：%r" % approveOut

        rc = cli.main(["diff", "--from", baseline, "--db", db])
        diffOut = capsys.readouterr().out
        assert rc == 0
        assert "无差异" in diffOut or "差异" in diffOut

        registry.register("sensor", "concept", label="传感器")
        rc = cli.main(["diff", "--from", baseline, "--db", db])
        diffOut = capsys.readouterr().out
        assert rc == 0
        assert "sensor" in diffOut

        outFile = tmp_path / "onto.ttl"
        rc = cli.main(["export", "--format", "turtle", "--out", str(outFile), "--db", db])
        assert rc == 0
        assert "device" in outFile.read_text(encoding="utf-8")

    def testApproveRefusesBadDigest(self, kb, tmp_path, capsys):
        db, store = kb
        docPath = tmp_path / "ontology.yaml"
        docPath.write_text(yaml.safe_dump(_nativeDoc(), allow_unicode=True,
                                          sort_keys=False), encoding="utf-8")
        rc = cli.main(["approve", "--file", str(docPath), "--plan", "0" * 64,
                       "--reason", "错摘要", "--db", db])
        captured = capsys.readouterr()
        assert rc == 1
        assert "摘要" in captured.err
        assert OntologyTermRegistry(store).term("device") is None

    def testValidateRefusesInvalidPlan(self, kb, tmp_path, capsys):
        db, _store = kb
        bad = {
            "format": "neurova-ontology-ossie/1",
            "semantic_layer": {"terms": [
                {"id": "ghost_child", "kind": "concept", "name": "孤儿",
                 "parent": "Ghost"},
            ]},
        }
        docPath = tmp_path / "bad.yaml"
        docPath.write_text(yaml.safe_dump(bad, allow_unicode=True), encoding="utf-8")
        rc = cli.main(["validate", "--file", str(docPath), "--db", db])
        captured = capsys.readouterr()
        assert rc == 1
        assert "Ghost" in (captured.out + captured.err)

    def testDiffReportsMissingBaselineHonestly(self, kb, capsys):
        db, _store = kb
        rc = cli.main(["diff", "--from", "kb_missing", "--db", db])
        captured = capsys.readouterr()
        assert rc == 1
        assert "基准" in captured.err or "基线" in captured.err
        assert "kb_missing" in captured.err

    def testValidateAcceptsOfficialOssieFile(self, kb, tmp_path, capsys):
        db, store = kb
        docPath = tmp_path / "official.yaml"
        docPath.write_text(yaml.safe_dump(_officialDoc(), allow_unicode=True,
                                          sort_keys=False), encoding="utf-8")
        rc = cli.main(["validate", "--file", str(docPath), "--db", db])
        out = capsys.readouterr().out
        assert rc == 0
        digest = _digestFrom(out)
        assert "ossie_ontology" in out or "Ossie" in out
        rc = cli.main(["approve", "--file", str(docPath), "--plan", digest,
                       "--reason", "官方文档评审", "--db", db])
        assert rc == 0
        assert OntologyTermRegistry(store).term("router")["parent_term_id"] == "device"
