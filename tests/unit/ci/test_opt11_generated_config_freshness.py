# -*- coding: utf-8 -*-
"""OPT-11 生成物与配置 freshness 守卫。

锁住三类可复算事实，避免文档/配置各自手抄后漂移：

1. API 读数与逐端点清单来自真实 ``create_app().openapi()``；
2. Node 运行大版本、npm 锁元数据、Helm provider 落点与死配置字段保持新鲜；
3. 两个文档索引的本地链接始终可达。

端点计数期望由独立装配的 OpenAPI 算出，不复用生成器自己的结果；负向控制
把生成区块改成陈旧值，验证检查入口确实会红。
"""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

import pytest
import yaml

import scripts.generate_api_inventory as generator

PROJECT_ROOT = Path(__file__).resolve().parents[3]
HTTP_METHODS = {"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS", "TRACE"}


@pytest.fixture(scope="module")
def realOpenApi():
    from neurova.api.app import create_app

    return create_app().openapi()


@pytest.fixture(scope="module")
def expectedFacts(realOpenApi):
    from neurova.api.endpoints import ENDPOINT_MODULES

    methods = Counter(
        method.upper()
        for pathItem in realOpenApi["paths"].values()
        for method in pathItem
        if method.upper() in HTTP_METHODS
    )
    return {
        "endpointModules": len(ENDPOINT_MODULES),
        "openapiPaths": len(realOpenApi["paths"]),
        "openapiOperations": sum(methods.values()),
        "methods": dict(sorted(methods.items())),
    }


class TestGeneratedApiFacts:
    def test_facts_match_independent_real_openapi(self, expectedFacts):
        assert hasattr(generator, "openApiFacts"), "生成器缺少真实 OpenAPI 读数入口"
        assert generator.openApiFacts() == expectedFacts

    def test_every_active_api_document_carries_the_generated_facts(self, expectedFacts):
        assert hasattr(generator, "API_FACT_PATHS"), "生成器未登记 API 读数的全部文档消费点"
        assert "README.md" in generator.API_FACT_PATHS, "README 的端点模块读数未纳入生成区"
        expected = generator.renderApiFactsBlock(expectedFacts)
        for relative in generator.API_FACT_PATHS:
            text = (PROJECT_ROOT / relative).read_text(encoding="utf-8")
            assert text.count(generator.API_FACTS_BEGIN) == 1, f"{relative} 缺少唯一生成区起点"
            assert text.count(generator.API_FACTS_END) == 1, f"{relative} 缺少唯一生成区终点"
            start = text.index(generator.API_FACTS_BEGIN)
            stop = text.index(generator.API_FACTS_END, start) + len(generator.API_FACTS_END)
            assert text[start:stop] == expected, f"{relative} 的 API 读数与真实 OpenAPI 漂移"

    def test_active_documents_do_not_keep_hand_copied_endpoint_counts(self):
        for relative in generator.API_FACT_PATHS:
            text = (PROJECT_ROOT / relative).read_text(encoding="utf-8")
            assert not re.search(r"端点模块[^\n]{0,40}\b96\b|端点总数[^\n]{0,40}\b1250\b", text), (
                f"{relative} 仍保留手抄端点计数"
            )

    def test_inventory_publishes_every_real_openapi_operation(self, realOpenApi):
        published = generator.INVENTORY_PATH.read_text(encoding="utf-8")
        assert published.count("> **真实 API 读数**") == 1, "清单头部生成读数重复"
        text = generator.renderInventory("2026-11-28")
        assert "## 六、OpenAPI 端点清单" in text, "清单没有逐端点生成区"
        section = text.split("## 六、OpenAPI 端点清单", 1)[1].split(generator.BLOCK_END, 1)[0]
        missing = []
        for path, pathItem in realOpenApi["paths"].items():
            methods = sorted(method.upper() for method in pathItem if method.upper() in HTTP_METHODS)
            if not methods or f"`{path}`" not in section or ", ".join(methods) not in section:
                missing.append((path, methods))
        assert not missing, f"真实 OpenAPI 端点未进入生成清单：{missing[:10]}"

    def test_report_names_a_drifted_generated_document(self, tmp_path, monkeypatch):
        drifted = tmp_path / "README.md"
        drifted.write_text(
            generator.API_FACTS_BEGIN + "\n陈旧读数\n" + generator.API_FACTS_END + "\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(generator, "API_FACT_PATHS", (str(drifted),))
        problems = generator.apiFactProblems()
        assert problems and str(drifted) in problems[0], "生成区块漂移未被检查入口点名"

    def test_writer_repairs_generated_document_without_touching_prose(self, tmp_path, monkeypatch):
        path = tmp_path / "README.md"
        path.write_text(
            "人工说明保留\n"
            + generator.API_FACTS_BEGIN + "\n陈旧读数\n" + generator.API_FACTS_END
            + "\n人工结尾保留\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(generator, "API_FACT_PATHS", (str(path),))
        assert generator.writeApiFacts() == [str(path)]
        text = path.read_text(encoding="utf-8")
        assert "人工说明保留" in text and "人工结尾保留" in text
        assert "陈旧读数" not in text
        assert generator.apiFactProblems() == []

    def test_report_names_a_drifted_inventory_machine_block(self, tmp_path, monkeypatch):
        source = generator.INVENTORY_PATH.read_text(encoding="utf-8")
        target = tmp_path / "api_inventory.md"
        target.write_text(
            source.replace(generator.BLOCK_END, "陈旧端点行\n" + generator.BLOCK_END),
            encoding="utf-8",
        )
        monkeypatch.setattr(generator, "INVENTORY_PATH", target)
        monkeypatch.setattr(generator, "apiFactProblems", lambda: [])
        problems = generator.report()
        assert any("机器区" in problem and str(target) in problem for problem in problems), (
            "清单端点行漂移未被检查入口点名"
        )

    def test_inventory_writer_preserves_manual_prose(self, tmp_path, monkeypatch):
        source = generator.INVENTORY_PATH.read_text(encoding="utf-8")
        target = tmp_path / "api_inventory.md"
        target.write_text(source + "\n人工尾注必须保留\n", encoding="utf-8")
        monkeypatch.setattr(generator, "INVENTORY_PATH", target)
        generator.writeInventory()
        assert target.read_text(encoding="utf-8").endswith("\n人工尾注必须保留\n"), (
            "生成器重写了机器区之外的人工正文"
        )

    def test_snapshot_date_advances_when_generated_inventory_changes(self, tmp_path, monkeypatch):
        source = generator.INVENTORY_PATH.read_text(encoding="utf-8")
        currentDate = generator.extractSnapshotDate(source)
        assert currentDate is not None, "清单快照日期缺失，日期推进判据无从作答"
        source = source.replace(currentDate.isoformat(), "2020-01-02", 1)
        source = source.replace(generator.BLOCK_BEGIN, generator.BLOCK_BEGIN + "\n陈旧行")
        target = tmp_path / "api_inventory.md"
        target.write_text(source, encoding="utf-8")
        monkeypatch.setattr(generator, "INVENTORY_PATH", target)
        generator.writeInventory()
        assert generator.extractSnapshotDate(target.read_text(encoding="utf-8")) == generator.datetime.date.today()


class TestNodeAndLockFreshness:
    def test_runtime_node_major_has_one_source_across_execution_surfaces(self):
        workflow = (PROJECT_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        ciMajor = re.search(r'node-version:\s*"(\d+)"', workflow).group(1)
        ide = (PROJECT_ROOT / ".ide/Dockerfile").read_text(encoding="utf-8")
        ideMajors = set(re.findall(r"setup_(\d+)\.x", ide))
        compose = yaml.safe_load((PROJECT_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
        composeMajor = re.match(r"node:(\d+)", compose["services"]["frontend"]["image"]).group(1)
        cnb = yaml.safe_load((PROJECT_ROOT / ".cnb.yml").read_text(encoding="utf-8"))
        frontendPipeline = next(
            pipeline for pipeline in cnb["main"]["push"] if pipeline.get("name") == "frontend"
        )
        cnbMajor = re.match(r"node:(\d+)", frontendPipeline["docker"]["image"]).group(1)
        assert ideMajors == {ciMajor}
        assert composeMajor == ciMajor and cnbMajor == ciMajor

    def test_package_engines_and_locks_follow_the_runtime_node_major(self):
        workflow = (PROJECT_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        major = re.search(r'node-version:\s*"(\d+)"', workflow).group(1)
        for base in (PROJECT_ROOT, PROJECT_ROOT / "NeurUI"):
            manifest = json.loads((base / "package.json").read_text(encoding="utf-8"))
            lockRoot = json.loads((base / "package-lock.json").read_text(encoding="utf-8"))["packages"][""]
            assert manifest.get("engines", {}).get("node", "").startswith(f">={major}."), (
                f"{base.name}/package.json 的 Node 下限未跟随 CI Node {major}"
            )
            for key in ("dependencies", "devDependencies", "engines"):
                assert lockRoot.get(key) == manifest.get(key), f"{base.name} 锁的 {key} 与清单漂移"

    def test_active_node_requirements_match_the_runtime_major(self):
        workflow = (PROJECT_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        major = re.search(r'node-version:\s*"(\d+)"', workflow).group(1)
        for relative in ("README.md", "README_zh-CN.md", "CONTRIBUTING.md", "docs/03-user-guide/UI实施指南.md"):
            text = (PROJECT_ROOT / relative).read_text(encoding="utf-8")
            assert re.search(rf"Node(?:\.js)?\s+{major}\+", text), f"{relative} 的 Node 要求仍过期"

    def test_active_ci_comments_do_not_declare_retired_node_major(self):
        for relative in (".cnb.yml", ".cnb/settings.yml"):
            text = (PROJECT_ROOT / relative).read_text(encoding="utf-8")
            assert "Node 20" not in text, f"{relative} 仍声明已退役的 Node 20"

    def test_python_locks_satisfy_every_declared_direct_constraint(self):
        from packaging.requirements import Requirement

        for declaration, lock in (
            ("requirements-ci.txt", "requirements-ci.lock"),
            ("requirements.txt", "requirements-full.lock"),
        ):
            pins = {
                re.sub(r"[-_.]+", "-", match.group(1)).lower(): match.group(2)
                for match in re.finditer(
                    r"(?m)^([A-Za-z0-9_.-]+)==([^\s;]+)",
                    (PROJECT_ROOT / lock).read_text(encoding="utf-8"),
                )
            }
            for raw in (PROJECT_ROOT / declaration).read_text(encoding="utf-8").splitlines():
                line = raw.split("#", 1)[0].strip()
                if not line or line.startswith("-"):
                    continue
                requirement = Requirement(line)
                name = re.sub(r"[-_.]+", "-", requirement.name).lower()
                assert name in pins, f"{lock} 缺 {declaration} 的直接依赖 {name}"
                assert pins[name] in requirement.specifier, (
                    f"{lock} 的 {name}=={pins[name]} 不满足 {declaration} 的 {requirement.specifier}"
                )


class TestHelmDefaultModelFreshness:
    def test_unread_default_model_fields_do_not_return_to_helm_values(self):
        values = yaml.safe_load((PROJECT_ROOT / "helm/neurova/values.yaml").read_text(encoding="utf-8"))
        assert not {"defaultModel", "defaultProvider"} & set(values.get("llm", {})), (
            "Helm 重新声明应用零读取的 defaultModel/defaultProvider"
        )

    def test_provider_storage_comments_follow_the_data_root_landing(self):
        for relative in (
            "helm/neurova/values.yaml",
            "helm/neurova/templates/secret.yaml",
            "neurova/llm/provider_manager.py",
        ):
            text = (PROJECT_ROOT / relative).read_text(encoding="utf-8")
            assert "~/.neurova/config/providers.json" not in text, f"{relative} 的 provider 落点注释已退役"
            assert "llm/providers.json" in text, f"{relative} 未指向现行数据根 provider 落点"


class TestCiGenerationGate:
    def test_openapi_snapshot_is_canonical_and_fresh(self):
        from scripts import export_openapi

        path = PROJECT_ROOT / "contracts" / "openapi.snapshot.json"
        serialized = path.read_text(encoding="utf-8")
        stored = json.loads(serialized)
        assert stored == export_openapi.buildSnapshot(), "OpenAPI 快照未跟随真实应用形状"
        assert serialized == export_openapi.serializeSnapshot(stored), "OpenAPI 快照不是规范序列化"

    def test_both_ci_surfaces_fail_on_openapi_snapshot_drift(self):
        cnb = (PROJECT_ROOT / ".cnb.yml").read_text(encoding="utf-8")
        workflow = (PROJECT_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        assert "python scripts/check_openapi_snapshot.py" in cnb
        assert "python scripts/check_openapi_snapshot.py" in workflow

    def test_both_ci_surfaces_fail_on_generated_doc_drift(self):
        cnb = (PROJECT_ROOT / ".cnb.yml").read_text(encoding="utf-8")
        workflow = (PROJECT_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        assert "git --no-pager diff --exit-code -- docs/" in cnb
        assert "git diff --exit-code -- docs/" in workflow
        assert "python scripts/generate_api_inventory.py --write" in workflow
    def test_both_ci_surfaces_fail_on_tool_catalog_drift(self):
        """工具目录快照门必须双侧 CI 同跑；只写单测不进 CI = 漂移仍可合并。"""
        cnb = (PROJECT_ROOT / ".cnb.yml").read_text(encoding="utf-8")
        workflow = (PROJECT_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        assert "python scripts/check_tool_catalog.py" in cnb, ".cnb.yml 未接工具目录快照门"
        assert "python scripts/check_tool_catalog.py" in workflow, "GitHub CI 未接工具目录快照门"

    def test_tool_catalog_snapshot_is_canonical_and_fresh(self):
        """工具目录快照 freshness：落盘必须与 wire 单源推导逐字节一致。"""
        from neurova.contracts.wire import toolCatalogSnapshot
        from neurova.tools.catalog import dump_snapshot

        snapshot = toolCatalogSnapshot()
        path = PROJECT_ROOT / "contracts" / "tool_catalog.json"
        assert snapshot["tool_count"] == len(snapshot["tools"])
        assert path.read_text(encoding="utf-8") == dump_snapshot(snapshot), (
            "contracts/tool_catalog.json 与当前工具目录推导漂移；"
            "修法：python scripts/check_tool_catalog.py --update"
        )

    def test_tool_catalog_gate_is_in_protected_subset(self):
        """守卫文件必须真的进入 CI 受保护子集（否则跑不跑取决于有没有人记得）。"""
        from neurova.core.ast_scan import protectedSubsetEntries

        entries = protectedSubsetEntries(PROJECT_ROOT, "protected_tests.txt")
        assert "tests/unit/tools/test_tool_catalog.py" in entries, (
            "tests/unit/tools/test_tool_catalog.py 不在 scripts/ci/protected_tests.txt"
        )


class TestDocumentLinksStayReachable:
    def test_index_local_links_resolve(self):
        pattern = re.compile(r"(?<!!)\[[^]]*\]\(([^)]+)\)")
        for relative in ("docs/INDEX.md", "docs/0-index/README.md"):
            source = PROJECT_ROOT / relative
            missing = []
            for lineNumber, line in enumerate(source.read_text(encoding="utf-8").splitlines(), 1):
                for reference in pattern.findall(line):
                    target = reference.split("#", 1)[0].strip().strip("<>")
                    if not target or "://" in target or target.startswith("mailto:"):
                        continue
                    if not (source.parent / target).resolve().exists():
                        missing.append((lineNumber, target))
            assert not missing, f"{relative} 存在不可达本地链接：{missing}"
