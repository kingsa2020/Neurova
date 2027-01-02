#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""文档事实生成与校验（--check / --write）。

单一事实源：
- 版本：`neurova/__init__.py` 的 `__version__`
- 渠道：`neurova/channels/models.py` 的 `MessageChannel` 枚举 + `neurova/channels/` 的 `ChannelAdapter` 子类
- 行数：`neurova/agent_core.py`（含 Agent 类行号/行数/方法数）、`neurova/agent/chat_pipeline.py`、
  `neurova/context/orchestrator.py`、`neurova/post_chat_pipeline.py`
- 文档计数：仓库跟踪的 `*.md`（`git ls-files`）
- API 读数：各活跃文档的 API-FACTS 生成区与 `docs/02-api/api_inventory.md` 的真实读数一致

用法：
    python scripts/ci/docs_facts_check.py --check
    python scripts/ci/docs_facts_check.py --write
"""
from __future__ import annotations

import argparse
import ast
import io
import re
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts import generate_api_inventory as api_generator  # noqa: E402

DOCS_INDEX = "docs/INDEX.md"
SECURITY_DOC = "SECURITY.md"
DOCS_FACTS_BEGIN = "<!-- DOCS-FACTS:BEGIN -->"
DOCS_FACTS_END = "<!-- DOCS-FACTS:END -->"
SUPPORTED_VERSIONS_BEGIN = "<!-- SUPPORTED-VERSIONS:BEGIN -->"
SUPPORTED_VERSIONS_END = "<!-- SUPPORTED-VERSIONS:END -->"
INLINE_PATTERN = re.compile(r"<!-- FACT:([a-z0-9_]+) -->.*?<!-- /FACT -->", re.S)
API_SUMMARY_PATTERN = re.compile(r"^> \*\*API 读数（生成物）\*\*：(.+)$", re.M)
INVENTORY_SUMMARY_PATTERN = re.compile(r"^> \*\*真实 API 读数\*\*：(.+)$", re.M)
STALE_INDEX_LITERALS = ("约 296 篇", "约 377 篇")

INLINE_TARGETS = {
    "README.md": ("version", "channels_en"),
    "README_zh-CN.md": ("version", "channels_zh"),
    "docs/0-index/README.md": ("version",),
    "docs/02-api/API_REFERENCE.md": ("version",),
    "docs/CONTEXT.md": (
        "version",
        "channels_zh",
        "agent_core_lines",
        "agent_class_line",
        "agent_class_lines",
        "agent_methods",
        "orchestrator_lines",
        "chat_pipeline_lines",
        "post_chat_pipeline_lines",
    ),
}
LINE_SOURCES = {
    "orchestrator_lines": "neurova/context/orchestrator.py",
    "chat_pipeline_lines": "neurova/agent/chat_pipeline.py",
    "post_chat_pipeline_lines": "neurova/post_chat_pipeline.py",
}


def _pinStdout() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def readText(path: Path) -> str:
    with io.open(path, encoding="utf-8", newline="") as handle:
        return handle.read()


def writeText(path: Path, text: str) -> None:
    with io.open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(text)


def codeVersion(root: Path = PROJECT_ROOT) -> str:
    source = (Path(root) / "neurova" / "__init__.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "__version__":
                    value = ast.literal_eval(node.value)
                    if isinstance(value, str):
                        return value
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) \
                and node.target.id == "__version__" and node.value is not None:
            value = ast.literal_eval(node.value)
            if isinstance(value, str):
                return value
    raise RuntimeError("neurova/__init__.py 缺少 __version__ 字符串常量")


def channelFacts(root: Path = PROJECT_ROOT) -> dict:
    root = Path(root)
    modelsPath = root / "neurova" / "channels" / "models.py"
    tree = ast.parse(modelsPath.read_text(encoding="utf-8"))
    channelNames: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "MessageChannel":
            for item in node.body:
                if isinstance(item, ast.Assign):
                    channelNames.extend(
                        target.id for target in item.targets if isinstance(target, ast.Name)
                    )
                elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name) \
                        and item.value is not None:
                    channelNames.append(item.target.id)
            break
    adapterNames: list[str] = []
    for path in sorted((root / "neurova" / "channels").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if not isinstance(node, ast.ClassDef) or node.name == "ChannelAdapter":
                continue
            bases: set[str] = set()
            for base in node.bases:
                target = base.value if isinstance(base, ast.Subscript) else base
                if isinstance(target, ast.Name):
                    bases.add(target.id)
                elif isinstance(target, ast.Attribute):
                    bases.add(target.attr)
            if "ChannelAdapter" in bases:
                adapterNames.append(node.name)
    if not channelNames:
        raise RuntimeError("neurova/channels/models.py 缺少 MessageChannel 枚举成员")
    if not adapterNames:
        raise RuntimeError("neurova/channels/ 未发现 ChannelAdapter 子类")
    return {
        "channelTypes": len(channelNames),
        "adapterImplementations": len(adapterNames),
        "channelNames": channelNames,
        "adapterNames": sorted(adapterNames),
    }


def fileLineCount(path: Path) -> int:
    return len(path.read_text(encoding="utf-8").splitlines())


def agentMetrics(root: Path = PROJECT_ROOT) -> dict:
    path = Path(root) / "neurova" / "agent_core.py"
    source = path.read_text(encoding="utf-8")
    lines = source.splitlines()
    tree = ast.parse(source)
    agentClass = next(
        (node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Agent"),
        None,
    )
    if agentClass is None:
        raise RuntimeError("neurova/agent_core.py 缺少 class Agent")
    methods = [
        node for node in agentClass.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    return {
        "fileLines": len(lines),
        "classLine": agentClass.lineno,
        "classLines": len(lines) - agentClass.lineno + 1,
        "methods": len(methods),
    }


def trackedMarkdownFiles(root: Path = PROJECT_ROOT) -> list[str]:
    proc = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        capture_output=True,
        timeout=30,
    )
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git ls-files 失败：{detail}")
    files = {item for item in proc.stdout.decode("utf-8").split("\0") if item}
    return sorted(item for item in files if item.endswith(".md"))


def docsCounts(root: Path = PROJECT_ROOT) -> dict:
    files = trackedMarkdownFiles(root)
    docsFiles = [item for item in files if item.startswith("docs/")]
    docsRoot = [item for item in docsFiles if item.count("/") == 1]
    return {
        "total": len(files),
        "docs": len(docsFiles),
        "docsRoot": len(docsRoot),
        "docsSubdirs": len(docsFiles) - len(docsRoot),
    }


def computeFacts(root: Path = PROJECT_ROOT) -> dict:
    root = Path(root)
    version = codeVersion(root)
    channels = channelFacts(root)
    metrics = agentMetrics(root)
    lineFacts = {
        key: fileLineCount(root / relative) for key, relative in LINE_SOURCES.items()
    }
    return {
        "version": version,
        "channels_zh": (
            f"{channels['channelTypes']} 种渠道类型 / "
            f"{channels['adapterImplementations']} 个适配器实现"
        ),
        "channels_en": (
            f"{channels['channelTypes']} channel types "
            f"({channels['adapterImplementations']} adapter implementations)"
        ),
        "agent_core_lines": str(metrics["fileLines"]),
        "agent_class_line": str(metrics["classLine"]),
        "agent_class_lines": str(metrics["classLines"]),
        "agent_methods": str(metrics["methods"]),
        **{key: str(value) for key, value in lineFacts.items()},
    }


def renderDocsFactsBlock(counts: dict) -> str:
    lines = [
        DOCS_FACTS_BEGIN,
        (
            f"> **文档计数（生成物）**：全仓 Markdown 文档 {counts['total']} 篇，"
            f"其中 `docs/` {counts['docs']} 篇（`docs/` 根目录 {counts['docsRoot']} 篇，"
            f"子目录 {counts['docsSubdirs']} 篇）。"
        ),
        (
            "> 事实源：仓库跟踪的 `*.md` 文件（`git ls-files`）；"
            "生成命令：`python scripts/ci/docs_facts_check.py --write`。"
        ),
        DOCS_FACTS_END,
    ]
    return "\n".join(lines)


def renderSupportedVersionsBlock(version: str) -> str:
    lines = [
        SUPPORTED_VERSIONS_BEGIN,
        "| 版本 | 状态 |",
        "|---|---|",
        f"| `{version}`（main） | ✅ 接收安全报告 |",
        "| 其余版本 | ❌ 不再接收 |",
        SUPPORTED_VERSIONS_END,
    ]
    return "\n".join(lines)


def applyInlineFacts(text: str, facts: dict) -> str:
    def replace(match: re.Match) -> str:
        name = match.group(1)
        if name not in facts:
            raise KeyError(f"未知文档事实标记 FACT:{name}")
        return f"<!-- FACT:{name} -->{facts[name]}<!-- /FACT -->"

    return INLINE_PATTERN.sub(replace, text)


def _replaceBlock(text: str, begin: str, end: str, rendered: str) -> str:
    if text.count(begin) != 1 or text.count(end) != 1:
        return text
    start = text.index(begin)
    stop = text.index(end, start) + len(end)
    if "\r\n" in text:
        rendered = rendered.replace("\n", "\r\n")
    return text[:start] + rendered + text[stop:]


def inlineProblems(relative: str, text: str, facts: dict) -> list[str]:
    problems: list[str] = []
    try:
        updated = applyInlineFacts(text, facts)
    except KeyError as exc:
        return [f"{relative}：{exc}"]
    if updated != text:
        problems.append(
            f"行内生成事实漂移：{relative}（运行 python scripts/ci/docs_facts_check.py --write 修复）"
        )
    for name in INLINE_TARGETS.get(relative, ()):
        if f"<!-- FACT:{name} -->" not in text:
            problems.append(f"缺少生成标记 FACT:{name}：{relative}")
    if text.count("<!-- FACT:") != text.count("<!-- /FACT -->"):
        problems.append(f"生成标记未成对：{relative}")
    return problems


def blockProblems(relative: str, text: str, facts: dict, counts: dict) -> list[str]:
    problems: list[str] = []
    if relative == DOCS_INDEX:
        if text.count(DOCS_FACTS_BEGIN) != 1 or text.count(DOCS_FACTS_END) != 1:
            problems.append(f"DOCS-FACTS 生成区缺失或重复：{relative}")
        elif _replaceBlock(text, DOCS_FACTS_BEGIN, DOCS_FACTS_END, renderDocsFactsBlock(counts)) != text:
            problems.append(
                f"文档计数与仓库实况漂移：{relative}（DOCS-FACTS 生成区；运行 python scripts/ci/docs_facts_check.py --write 修复）"
            )
        for stale in STALE_INDEX_LITERALS:
            if stale in text:
                problems.append(f"docs/INDEX.md 仍保留过期手抄计数：{stale}")
    elif relative == SECURITY_DOC:
        if text.count(SUPPORTED_VERSIONS_BEGIN) != 1 or text.count(SUPPORTED_VERSIONS_END) != 1:
            problems.append(f"SUPPORTED-VERSIONS 生成区缺失或重复：{relative}")
        elif _replaceBlock(
            text,
            SUPPORTED_VERSIONS_BEGIN,
            SUPPORTED_VERSIONS_END,
            renderSupportedVersionsBlock(facts["version"]),
        ) != text:
            problems.append(
                f"支持版本表与 __version__ 漂移：{relative}（运行 python scripts/ci/docs_facts_check.py --write 修复）"
            )
    return problems


def apiFactConsistencyProblems(blocks: dict, inventoryText: str) -> list[str]:
    problems: list[str] = []
    summaries: dict[str, str] = {}
    for relative, block in blocks.items():
        matches = API_SUMMARY_PATTERN.findall(block.replace("\r\n", "\n"))
        if len(matches) != 1:
            problems.append(f"API 读数行缺失或重复：{relative}")
            continue
        summaries[relative] = matches[0].strip()
    if not summaries:
        return problems
    baselineRelative, baselineSummary = next(iter(summaries.items()))
    for relative, summary in summaries.items():
        if summary != baselineSummary:
            problems.append(f"API 读数跨文档不一致：{relative} 与 {baselineRelative}")
    inventoryMatches = INVENTORY_SUMMARY_PATTERN.findall(inventoryText.replace("\r\n", "\n"))
    if len(inventoryMatches) != 1:
        problems.append("docs/02-api/api_inventory.md 缺少唯一的真实 API 读数行")
    elif inventoryMatches[0].strip() != baselineSummary:
        problems.append("API 读数与 docs/02-api/api_inventory.md 不一致")
    return problems


def apiFactProblems(root: Path = PROJECT_ROOT) -> list[str]:
    root = Path(root)
    problems: list[str] = []
    blocks: dict[str, str] = {}
    begin, end = api_generator.API_FACTS_BEGIN, api_generator.API_FACTS_END
    for relative in api_generator.API_FACT_PATHS:
        path = root / relative
        if not path.is_file():
            problems.append(f"API 读数文档不存在：{relative}")
            continue
        text = readText(path)
        if text.count(begin) != 1 or text.count(end) != 1:
            problems.append(f"API 读数生成区缺失或重复：{relative}")
            continue
        start = text.index(begin)
        stop = text.index(end, start) + len(end)
        blocks[relative] = text[start:stop]
    inventory = root / "docs" / "02-api" / "api_inventory.md"
    if not inventory.is_file():
        problems.append("API 清单不存在：docs/02-api/api_inventory.md")
        inventoryText = ""
    else:
        inventoryText = readText(inventory)
    problems.extend(apiFactConsistencyProblems(blocks, inventoryText))
    return problems


def writeFacts(root: Path = PROJECT_ROOT, facts: dict | None = None, counts: dict | None = None) -> list[str]:
    root = Path(root)
    resolvedFacts = dict(facts) if facts is not None else computeFacts(root)
    resolvedCounts = dict(counts) if counts is not None else docsCounts(root)
    changed: list[str] = []
    for relative in list(INLINE_TARGETS) + [DOCS_INDEX, SECURITY_DOC]:
        path = root / relative
        if not path.is_file():
            continue
        original = readText(path)
        updated = original
        if relative in INLINE_TARGETS:
            try:
                updated = applyInlineFacts(updated, resolvedFacts)
            except KeyError:
                continue
        if relative == DOCS_INDEX:
            updated = _replaceBlock(
                updated, DOCS_FACTS_BEGIN, DOCS_FACTS_END, renderDocsFactsBlock(resolvedCounts)
            )
        elif relative == SECURITY_DOC:
            updated = _replaceBlock(
                updated,
                SUPPORTED_VERSIONS_BEGIN,
                SUPPORTED_VERSIONS_END,
                renderSupportedVersionsBlock(resolvedFacts["version"]),
            )
        if updated != original:
            writeText(path, updated)
            changed.append(relative)
    return changed


def checkProblems(root: Path = PROJECT_ROOT) -> list[str]:
    root = Path(root)
    facts = computeFacts(root)
    counts = docsCounts(root)
    problems: list[str] = []
    for relative in INLINE_TARGETS:
        path = root / relative
        if not path.is_file():
            problems.append(f"文档不存在：{relative}")
            continue
        problems.extend(inlineProblems(relative, readText(path), facts))
    for relative in (DOCS_INDEX, SECURITY_DOC):
        path = root / relative
        if not path.is_file():
            problems.append(f"文档不存在：{relative}")
            continue
        problems.extend(blockProblems(relative, readText(path), facts, counts))
    problems.extend(apiFactProblems(root))
    return problems


def main(argv=None) -> int:
    _pinStdout()
    args = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(description="文档事实生成与校验（版本/渠道/行数/文档计数/API 读数）")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="校验生成区与事实源是否一致（缺省）")
    group.add_argument("--write", action="store_true", help="把事实写入文档生成区")
    parsed = parser.parse_args(args)
    if parsed.write:
        changed = writeFacts()
        if changed:
            print("文档事实已写入：" + "、".join(changed))
        else:
            print("文档事实已是最新，无需写入")
    problems = checkProblems()
    if problems:
        print(f"文档事实校验失败（{len(problems)} 项）：")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    facts = computeFacts()
    counts = docsCounts()
    channels = channelFacts()
    print(
        "文档事实校验通过："
        f"版本 {facts['version']}；"
        f"渠道 {channels['channelTypes']} 种渠道类型 / {channels['adapterImplementations']} 个适配器实现；"
        f"文档 {counts['total']} 篇（docs/ {counts['docs']} 篇）；"
        f"行数读数 {len(LINE_SOURCES) + 4} 项；"
        f"API 读数 {len(api_generator.API_FACT_PATHS)} 处一致。"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
