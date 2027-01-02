# -*- coding: utf-8 -*-
"""文档事实生成 + --check 守卫：版本 / 渠道 / 行数 / 文档计数 / API 读数。"""
from __future__ import annotations

import ast
import importlib
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import neurova  # noqa: E402
from neurova.channels.models import MessageChannel  # noqa: E402

generator = importlib.import_module("scripts.ci.docs_facts_check")


def _gitMarkdownFiles() -> list[str]:
    proc = subprocess.run(
        ["git", "-C", str(PROJECT_ROOT), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        capture_output=True,
        timeout=30,
    )
    assert proc.returncode == 0
    files = [item for item in proc.stdout.decode("utf-8").split("\0") if item]
    return sorted({item for item in files if item.endswith(".md")})


def _adapterClassNames() -> list[str]:
    names = []
    for path in sorted((PROJECT_ROOT / "neurova" / "channels").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if not isinstance(node, ast.ClassDef) or node.name == "ChannelAdapter":
                continue
            bases = set()
            for base in node.bases:
                target = base.value if isinstance(base, ast.Subscript) else base
                if isinstance(target, ast.Name):
                    bases.add(target.id)
                elif isinstance(target, ast.Attribute):
                    bases.add(target.attr)
            if "ChannelAdapter" in bases:
                names.append(node.name)
    return sorted(names)


class TestFactsFromSingleSources:
    def testCodeVersionMatchesPackageVersion(self):
        assert generator.codeVersion(PROJECT_ROOT) == neurova.__version__

    def testChannelFactsMatchEnumAndAdapterClasses(self):
        facts = generator.channelFacts(PROJECT_ROOT)
        assert facts["channelTypes"] == len(list(MessageChannel))
        assert facts["channelTypes"] > 0
        assert facts["adapterImplementations"] == len(_adapterClassNames())
        assert facts["adapterImplementations"] > 0
        rendered = generator.computeFacts(PROJECT_ROOT)
        assert rendered["channels_zh"] == (
            f"{facts['channelTypes']} 种渠道类型 / {facts['adapterImplementations']} 个适配器实现"
        )
        assert rendered["channels_en"] == (
            f"{facts['channelTypes']} channel types ({facts['adapterImplementations']} adapter implementations)"
        )

    def testLineFactsMatchSourceFiles(self):
        facts = generator.computeFacts(PROJECT_ROOT)
        agentCore = (PROJECT_ROOT / "neurova" / "agent_core.py").read_text(encoding="utf-8")
        lines = agentCore.splitlines()
        tree = ast.parse(agentCore)
        agentClass = next(
            node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Agent"
        )
        methods = [
            node for node in agentClass.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        ]
        assert facts["agent_core_lines"] == str(len(lines))
        assert facts["agent_class_line"] == str(agentClass.lineno)
        assert facts["agent_class_lines"] == str(len(lines) - agentClass.lineno + 1)
        assert facts["agent_methods"] == str(len(methods))
        for key, relative in (
            ("chat_pipeline_lines", "neurova/agent/chat_pipeline.py"),
            ("orchestrator_lines", "neurova/context/orchestrator.py"),
            ("post_chat_pipeline_lines", "neurova/post_chat_pipeline.py"),
        ):
            assert facts[key] == str(
                len((PROJECT_ROOT / relative).read_text(encoding="utf-8").splitlines())
            )

    def testDocsCountsMatchTrackedMarkdown(self):
        files = _gitMarkdownFiles()
        docsFiles = [item for item in files if item.startswith("docs/")]
        counts = generator.docsCounts(PROJECT_ROOT)
        assert counts["total"] == len(files)
        assert counts["docs"] == len(docsFiles)
        assert counts["docsRoot"] == len([item for item in docsFiles if item.count("/") == 1])
        assert counts["docsSubdirs"] == counts["docs"] - counts["docsRoot"]


class TestCheckAndWrite:
    def testCheckPassesOnRepo(self, capsys):
        assert generator.checkProblems(PROJECT_ROOT) == []
        assert generator.main(["--check"]) == 0
        output = capsys.readouterr().out
        assert "文档事实校验通过" in output
        assert neurova.__version__ in output

    def testTamperedInlineFactIsCaughtAndRepaired(self):
        facts = generator.computeFacts(PROJECT_ROOT)
        original = (PROJECT_ROOT / "docs" / "CONTEXT.md").read_text(encoding="utf-8")
        tampered = original.replace(
            f"<!-- FACT:channels_zh -->{facts['channels_zh']}<!-- /FACT -->",
            "<!-- FACT:channels_zh -->14 种平台接入<!-- /FACT -->",
            1,
        )
        assert tampered != original
        assert generator.inlineProblems("docs/CONTEXT.md", tampered, facts)
        assert generator.applyInlineFacts(tampered, facts) == original

    def testTamperedDocsIndexBlockIsCaught(self):
        counts = generator.docsCounts(PROJECT_ROOT)
        facts = generator.computeFacts(PROJECT_ROOT)
        original = (PROJECT_ROOT / "docs" / "INDEX.md").read_text(encoding="utf-8")
        tampered = original.replace(
            generator.renderDocsFactsBlock(counts),
            generator.renderDocsFactsBlock({**counts, "total": counts["total"] + 1}),
            1,
        )
        assert tampered != original
        problems = generator.blockProblems("docs/INDEX.md", tampered, facts, counts)
        assert any("DOCS-FACTS" in problem or "文档计数" in problem for problem in problems)
        stale = original.replace("<!-- DOCS-FACTS:BEGIN -->", "约 296 篇\n<!-- DOCS-FACTS:BEGIN -->", 1)
        assert any("过期" in problem for problem in generator.blockProblems("docs/INDEX.md", stale, facts, counts))

    def testWriteRepairsDriftedCopyPreservingProse(self, tmp_path):
        facts = {
            "version": "9.9.9-test",
            "channels_zh": "1 种渠道类型 / 1 个适配器实现",
            "channels_en": "1 channel types (1 adapter implementations)",
            "agent_core_lines": "10",
            "agent_class_line": "2",
            "agent_class_lines": "9",
            "agent_methods": "1",
            "orchestrator_lines": "3",
            "chat_pipeline_lines": "4",
            "post_chat_pipeline_lines": "5",
        }
        counts = {"total": 9, "docs": 7, "docsRoot": 1, "docsSubdirs": 6}
        targets = {
            "README.md": "前言\n版本 v<!-- FACT:version -->0.0.0<!-- /FACT --> 与 <!-- FACT:channels_en -->x<!-- /FACT -->\n结尾\n",
            "README_zh-CN.md": "| 状态 | v<!-- FACT:version -->0.0.0<!-- /FACT --> |\n| 渠道 | <!-- FACT:channels_zh -->x<!-- /FACT --> |\n",
            "docs/0-index/README.md": "> 版本: v<!-- FACT:version -->0.0.0<!-- /FACT -->\n",
            "docs/02-api/API_REFERENCE.md": "> **版本**: v<!-- FACT:version -->0.0.0<!-- /FACT --> |\n",
            "docs/CONTEXT.md": (
                "| 版本 | <!-- FACT:version -->0.0.0<!-- /FACT --> |\n"
                "| 通信渠道 | <!-- FACT:channels_zh -->x<!-- /FACT --> |\n"
                "agent_core <!-- FACT:agent_core_lines -->0<!-- /FACT --> 行 第 <!-- FACT:agent_class_line -->0<!-- /FACT --> 行 "
                "<!-- FACT:agent_class_lines -->0<!-- /FACT --> 行 / <!-- FACT:agent_methods -->0<!-- /FACT --> 方法\n"
                "<!-- FACT:orchestrator_lines -->0<!-- /FACT --> <!-- FACT:chat_pipeline_lines -->0<!-- /FACT --> "
                "<!-- FACT:post_chat_pipeline_lines -->0<!-- /FACT -->\n"
            ),
            "docs/INDEX.md": "前言\n<!-- DOCS-FACTS:BEGIN -->\n旧计数\n<!-- DOCS-FACTS:END -->\n结尾\n",
            "SECURITY.md": "前言\n<!-- SUPPORTED-VERSIONS:BEGIN -->\n旧表\n<!-- SUPPORTED-VERSIONS:END -->\n结尾\n",
        }
        for relative, content in targets.items():
            path = tmp_path / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8", newline="")
        changed = generator.writeFacts(tmp_path, facts=facts, counts=counts)
        assert len(changed) == len(targets)
        assert generator.writeFacts(tmp_path, facts=facts, counts=counts) == []
        readme = (tmp_path / "README.md").read_text(encoding="utf-8")
        assert readme.startswith("前言\n") and readme.endswith("\n结尾\n")
        assert "<!-- FACT:version -->9.9.9-test<!-- /FACT -->" in readme
        index = (tmp_path / "docs" / "INDEX.md").read_text(encoding="utf-8")
        assert "9 篇" in index and "旧计数" not in index and "结尾" in index
        security = (tmp_path / "SECURITY.md").read_text(encoding="utf-8")
        assert "`9.9.9-test`" in security and "旧表" not in security


class TestSecurityAndApiFacts:
    def testSecuritySupportedVersionMatchesCodeAndPipAuditIsBlocking(self):
        text = (PROJECT_ROOT / "SECURITY.md").read_text(encoding="utf-8")
        assert generator.renderSupportedVersionsBlock(neurova.__version__) in text
        assert "1.0.0-beta1" not in text
        assert "pip-audit" in text
        assert "非阻塞" not in text
        assert "阻塞" in text
        workflow = yaml.safe_load((PROJECT_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
        job = workflow["jobs"]["dependency-audit"]
        assert not job.get("continue-on-error")
        auditSteps = [
            step for step in job["steps"]
            if "pip_audit_gate.py" in str(step.get("run") or "")
        ]
        assert auditSteps
        assert all(not step.get("continue-on-error") for step in auditSteps)
        cnb = yaml.safe_load((PROJECT_ROOT / ".cnb.yml").read_text(encoding="utf-8"))
        pipe = next(item for item in cnb["main"]["push"] if item.get("name") == "dependency-audit")
        assert not pipe.get("allowFailure")
        assert any("pip_audit_gate.py" in str(stage.get("script") or "") for stage in pipe["stages"])

    def testApiFactsConsistencyCheckPassesAndCatchesDrift(self):
        assert generator.apiFactProblems(PROJECT_ROOT) == []
        good = (
            "<!-- API-FACTS:BEGIN -->\n"
            "> **API 读数（生成物）**：端点模块 1 个；OpenAPI 路径 2 条；HTTP 操作 3 个（GET 3）。\n"
            "<!-- API-FACTS:END -->"
        )
        bad = good.replace("端点模块 1 个", "端点模块 9 个")
        problems = generator.apiFactConsistencyProblems(
            {"docs/INDEX.md": good, "docs/CONTEXT.md": bad},
            "> **真实 API 读数**：端点模块 1 个；OpenAPI 路径 2 条；HTTP 操作 3 个（GET 3）。",
        )
        assert any("不一致" in problem for problem in problems)
        assert generator.apiFactConsistencyProblems(
            {"docs/INDEX.md": good, "docs/CONTEXT.md": good},
            "> **真实 API 读数**：端点模块 1 个；OpenAPI 路径 2 条；HTTP 操作 3 个（GET 3）。",
        ) == []

    def testContextAndReadmesCarryNoStaleHandCopiedReadings(self):
        context = (PROJECT_ROOT / "docs" / "CONTEXT.md").read_text(encoding="utf-8")
        for stale in ("2044 行", "第 966 行", "1079 行", "346 行", "423 行", "支持 14 种平台接入"):
            assert stale not in context, f"docs/CONTEXT.md 仍保留过期读数：{stale}"
        readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        assert "14 messaging channels" not in readme
        chinese = (PROJECT_ROOT / "README_zh-CN.md").read_text(encoding="utf-8")
        assert "等 14 种" not in chinese
        assert generator.computeFacts(PROJECT_ROOT)["channels_zh"] in chinese


class TestCiWiring:
    def testBothCiSurfacesRunDocsFactsCheckBlocking(self):
        command = "python scripts/ci/docs_facts_check.py --check"
        workflow = yaml.safe_load((PROJECT_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
        steps = [
            step for step in workflow["jobs"]["static-gate"]["steps"]
            if command in str(step.get("run") or "")
        ]
        assert steps, "ci.yml static-gate 未执行 docs_facts_check --check"
        assert all(not step.get("continue-on-error") for step in steps)
        cnb = yaml.safe_load((PROJECT_ROOT / ".cnb.yml").read_text(encoding="utf-8"))
        pipe = next(item for item in cnb["main"]["push"] if item.get("name") == "static-gate")
        stages = [
            stage for stage in pipe["stages"]
            if command in str(stage.get("script") or "")
        ]
        assert stages, ".cnb.yml static-gate 未执行 docs_facts_check --check"
        assert all(not stage.get("allowFailure") for stage in stages)
        parity = importlib.import_module("tests.unit.test_ci_parity_guard")
        assert command in parity.EXPECTED_CORE_COMMANDS["static-gate"]
