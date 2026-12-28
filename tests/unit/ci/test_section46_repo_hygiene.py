# -*- coding: utf-8 -*-
"""§4.6 仓库卫生守卫：历史源码副本、死脚本、文档断链与本地大件。

判据只读仓库事实（git 已跟踪清单 / 配置文件 / 文档正文），不依赖本机未跟踪资料，
保证干净检出与 CI 上给出同一读数。
"""
from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

from tests import ast_scan

REPO_ROOT = Path(__file__).resolve().parents[3]
ARTIFACT_GUARD = REPO_ROOT / "scripts" / "ci" / "repository_artifact_guard.py"
ARTIFACT_BASELINE = REPO_ROOT / "scripts" / "ci" / "repository_artifact_baseline.json"
DIAGNOSTICS_DIR = REPO_ROOT / "scripts" / "diagnostics"
ADR_DIR = REPO_ROOT / "docs" / "01-architecture" / "adr"

#: 本批已清理的活跃层文档（不含 `docs/INDEX.md` / `docs/0-index/README.md` 两份并行会话在途文件）。
FIXED_DOC_FILES = (
    "docs/01-architecture/23-llm-provider-management.md",
    "docs/01-architecture/25-mcp-governance.md",
    "docs/01-architecture/INDEX.md",
    "docs/01-architecture/memory/auto-training-from-conversations.md",
    "docs/01-architecture/memory/integrated-memory-upgrade-with-training.md",
    "docs/01-architecture/memory/memo-fusion-network.md",
    "docs/01-architecture/memory/memo-memory-model-design.md",
    "docs/01-architecture/memory/memo-memory-retriever.md",
    "docs/01-architecture/memory/memo-query-encoder.md",
    "docs/01-architecture/memory/memo-technical-overview.md",
    "docs/01-architecture/memory/memo-training-strategy.md",
    "docs/01-architecture/memory/neRF-meMo-integration-analysis.md",
    "docs/01-architecture/memory/neurova-memory-system-complete-technical-guide.md",
    "docs/03-user-guide/MOBILE_EXECUTOR_PRODUCT_COPY_2026-11-19.md",
    "docs/03-user-guide/工作流调试指南.md",
    "docs/03-user-guide/触发器配置指南.md",
    "docs/specs/2026-09-21-context-persistence/tickets/000-索引.md",
    "docs/specs/2026-09-22-b6-deadline-and-fake-surfaces-audit.md",
    "docs/specs/2026-09-22-b6-deadline-and-fake-surfaces/tickets/000-索引.md",
    "docs/specs/2026-10-01-computer-use-perception-closure.md",
)


def _trackedFiles() -> list[str]:
    return ast_scan.trackedPaths()


def _loadArtifactGuard():
    spec = importlib.util.spec_from_file_location("repository_artifact_guard", ARTIFACT_GUARD)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _checkIgnore(path: str) -> bool:
    proc = subprocess.run(
        ["git", "check-ignore", "--no-index", "--quiet", path],
        cwd=str(REPO_ROOT),
        capture_output=True,
        timeout=15,
    )
    return proc.returncode == 0


def testArtifactsPipelineSplitIsNotTrackedAndBudgetCoversIt():
    tracked = [path for path in _trackedFiles() if path.startswith("artifacts/pipeline-split/")]
    assert tracked == [], f"历史源码快照仍在索引中（{len(tracked)} 个）：{tracked[:5]}"

    guard = _loadArtifactGuard()
    assert "artifacts/" in guard.ARTIFACT_PREFIXES, "仓库产物预算守卫未覆盖 artifacts/"

    baseline = json.loads(ARTIFACT_BASELINE.read_text(encoding="utf-8"))
    findings = guard.collectFindings(REPO_ROOT, int(baseline["max_tracked_bytes"]))
    assert findings == [], f"仓库产物预算守卫未通过：{findings}"


def testRetiredScriptsAreRemoved():
    for name in ("deploy_entry.py", "migrate_data_layout_namespaces.py"):
        assert not (REPO_ROOT / "scripts" / name).exists(), f"已退役脚本仍在：scripts/{name}"


def testDiagnosticsIndexEntriesExistAndAreUnique():
    text = (DIAGNOSTICS_DIR / "INDEX.md").read_text(encoding="utf-8")
    rows = re.findall(r"^\|\s*`([A-Za-z0-9_]+\.py)`\s*\|", text, re.M)
    assert rows, "诊断索引没有任何脚本登记行"
    names = re.findall(r"`([A-Za-z0-9_]+\.py)`", text)
    assert len(names) > 10, f"诊断索引脚本读数现读 {len(names)} 条（清单读空不算干净）"
    present = [name for name in names if (DIAGNOSTICS_DIR / name).is_file()]
    assert len(present) == len(names), (
        f"诊断索引登记了不存在的脚本：{sorted(set(names) - set(present))}"
    )
    duplicated = sorted({name for name in rows if rows.count(name) > 1})
    assert duplicated == [], f"诊断索引存在重复登记：{duplicated}"


def testScriptsReadmeDeclaresLifecycleCategories():
    text = (REPO_ROOT / "scripts" / "README.md").read_text(encoding="utf-8")
    for keyword in ("CI", "手动", "一次性", "退役", "diagnostics/INDEX.md", "frontend_gateway.py"):
        assert keyword in text, f"scripts/README.md 缺少生命周期说明或关键脚本登记：{keyword}"


def testReplayFixtureReadmeLinksToExistingRecorder():
    readme = REPO_ROOT / "tests" / "unit" / "agent" / "neuacp" / "replay_fixtures" / "README.md"
    text = readme.read_text(encoding="utf-8")
    match = re.search(r"\[[^\]]*\]\(([^)]*neuacp_record_fixture\.py)\)", text)
    assert match is not None, "replay fixtures README 未给出录制脚本链接"
    target = (readme.parent / match.group(1)).resolve()
    assert target.is_file(), f"replay fixtures README 相对路径错误：{match.group(1)} → {target}"


def testAdrLinksAreRelativeAndResolve():
    files = sorted(ADR_DIR.glob("*.md"))
    assert len(files) > 10, f"ADR 目录文档现读 {len(files)} 篇（根写错时零命中不算干净）"
    links = []
    for doc in files:
        text = doc.read_text(encoding="utf-8")
        assert "file:///" not in text, f"{doc.name} 仍含 Windows 绝对链接 file:///"
        for raw in re.findall(r"\[[^\]]*\]\(([^)]+)\)", text):
            if raw.startswith(("http://", "https://", "mailto:", "#")):
                continue
            target = raw.split("#", 1)[0].strip()
            if target:
                links.append((doc, raw, target))
    assert len(links) > 10, f"ADR 链接读数现读 {len(links)} 条（根写错时零命中不算干净）"
    resolved = [raw for doc, raw, target in links if (doc.parent / target).exists()]
    assert len(resolved) == len(links), (
        f"ADR 链接目标不存在：{sorted(set(raw for _, raw, _ in links) - set(resolved))[:5]}"
    )


def testApiArchitectureSummaryLinksResolve():
    summary = REPO_ROOT / "docs" / "api_architecture_summary.html"
    text = summary.read_text(encoding="utf-8")
    for raw in re.findall(r"""<a\b[^>]*\bhref\s*=\s*["']([^"']+)["']""", text, re.I):
        if raw.startswith(("http://", "https://", "mailto:", "#")):
            continue
        target = raw.split("#", 1)[0]
        assert (summary.parent / target).is_file(), f"HTML 链接目标不存在：{raw}"


def testFixedActiveDocsHaveNoLinksToUntrackedLocalDocs():
    tracked = set(_trackedFiles())
    trackedDirectories = set(tracked)
    for path in tracked:
        parts = path.split("/")
        for index in range(1, len(parts)):
            trackedDirectories.add("/".join(parts[:index]))

    offenders = []
    for relative in FIXED_DOC_FILES:
        doc = REPO_ROOT / relative
        if not doc.is_file():
            continue
        text = doc.read_text(encoding="utf-8")
        for raw in re.findall(r"\[[^\]]*\]\(([^)]+)\)", text):
            if raw.startswith(("http://", "https://", "mailto:", "#", "file:")):
                continue
            target = raw.split("#", 1)[0].strip()
            if not target:
                continue
            resolved = (doc.parent / target).resolve()
            try:
                repoRelative = resolved.relative_to(REPO_ROOT).as_posix()
            except ValueError:
                continue
            if repoRelative.startswith("docs/") and repoRelative not in trackedDirectories:
                offenders.append(f"{relative} -> {raw}")
    assert offenders == [], f"活跃文档仍链接未跟踪的本地资料：{offenders}"


def testUiLayoutDumpsAreRemovedFromTracking():
    tracked = _trackedFiles()
    for path in ("nv-hm-dl.json", "Mobile/harmony/nv-hm-dl2.json"):
        assert path not in tracked, f"调试 UI 转储仍在索引中：{path}"
    assert _checkIgnore("nv-hm-dl.json"), "nv-hm-dl*.json 未被忽略规则覆盖"


def testGithubCheckoutPullsLfsAssets():
    workflow = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    checkouts = re.findall(r"uses:\s*actions/checkout@v4", workflow)
    assert len(checkouts) >= 10, f"CI checkout 数量异常：{len(checkouts)}"
    assert workflow.count("lfs: true") >= len(checkouts), (
        "存在未开启 lfs: true 的 actions/checkout 步骤，clean clone 会拿到 LFS 指针"
    )


def testGitignoreBlocksPrivateKeyMaterial():
    gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "*.key" in gitignore, ".gitignore 未声明私钥文件保护规则"
    assert _checkIgnore("deploy/fnos/signing/developer.key"), "部署签名私钥未被忽略"
    assert _checkIgnore("certs/server.key"), "仓内任意位置私钥文件未被忽略"


def testFreshnessGuardNoLongerPermanentlySkipped():
    target = REPO_ROOT / "tests" / "unit" / "test_api_inventory_freshness_guard.py"
    text = target.read_text(encoding="utf-8")
    assert "pytestmark = pytest.mark.skipif" not in text, "freshness 守卫仍被模块级 skip 永久关闭"
    assert "LEGACY_LAYOUT" not in text, "freshness 守卫仍依赖未跟踪的旧布局文档"


def testLegacyIndexIsMarkedAsArchive():
    text = (REPO_ROOT / "docs" / "11-legacy" / "INDEX.md").read_text(encoding="utf-8")
    head = "\n".join(text.splitlines()[:12])
    assert "归档" in head, "docs/11-legacy/INDEX.md 未标注历史归档"
    assert "docs/INDEX.md" in head, "docs/11-legacy/INDEX.md 未指向现行入口"
    assert "唯一权威入口" not in head, "docs/11-legacy/INDEX.md 仍自称唯一权威入口"


def testChineseReadmeUsesRealStartupCommandAndNoStaleCounts():
    text = (REPO_ROOT / "README_zh-CN.md").read_text(encoding="utf-8")
    assert "neurova.api.app:app" not in text, "中文 README 仍给出不存在的 uvicorn 目标"
    assert "start.py --backend" in text, "中文 README 缺少真实启动命令"
    for stale in ("846 个测试文件", "614 条用例", "42 个 Vitest", "六 job"):
        assert stale not in text, f"中文 README 仍保留过期规模读数：{stale}"


def testDocsReadmeUsesCommandsInsteadOfStaleCounts():
    text = (REPO_ROOT / "docs" / "README.md").read_text(encoding="utf-8")
    for stale in ("2817", "2684", "23546", "24807"):
        assert stale not in text, f"docs/README.md 仍手抄过期测试计数：{stale}"
    assert "find tests -name 'test_*.py'" in text, "docs/README.md 未给出实测命令口径"


def testActiveLayerHasNoLinksToUntrackedDocTargets():
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    scanner = importlib.import_module("scripts.scan_docs_refs")
    rows = scanner.activeLayerDangling()
    assert rows == [], f"活跃层仍有指向未跟踪 docs 的链接：{rows[:5]}"


def testChineseReadmeLinksResolveInTrackedTree():
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    scanner = importlib.import_module("scripts.scan_docs_refs")
    rows = scanner.scanDocumentLinks(
        REPO_ROOT / "README_zh-CN.md",
        scanner.indexByBasename(scanner.trackedFiles()),
    )
    assert rows == [], f"中文 README 仍有指向未跟踪目标的引用：{rows[:5]}"


def testActiveLayerScanIncludesChineseReadme():
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    scanner = importlib.import_module("scripts.scan_docs_refs")
    documents = scanner.activeLayerDocuments()
    assert "README.md" in documents, "活跃层扫描未覆盖英文 README"
    assert "README_zh-CN.md" in documents, "活跃层扫描未覆盖中文 README，悬空链接守卫仍有盲区"


def testEnglishReadmeUsesFactoryCommandAndNoStaleCounts():
    text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "neurova.api.app:app" not in text, "英文 README 仍给出不存在的 uvicorn 目标"
    assert "create_app --factory" in text, "英文 README 缺少工厂启动命令"
    for stale in ("846 backend", "614 frontend", "42 test files", "6 jobs"):
        assert stale not in text, f"英文 README 仍保留过期规模读数：{stale}"


def testDocsIndexResolvesAuthorityAndPrincipleCounts():
    text = (REPO_ROOT / "docs" / "0-index" / "README.md").read_text(encoding="utf-8")
    assert "核心原则 8 条" not in text, "0-index 仍写错纪律条数"
    assert "核心原则 9 条 + 修复教义 8 条" in text, "0-index 未给出 AGENTS 现行条数"
    assert "本索引是 `docs/` 目录的唯一入口" not in text, "0-index 仍自称唯一入口"
    assert "docs/INDEX.md" in text, "0-index 未指向权威文档入口"


def testContextDocUsesLiveCountsInsteadOfStaleNumbers():
    text = (REPO_ROOT / "docs" / "CONTEXT.md").read_text(encoding="utf-8")
    for stale in ("2817", "1188", "90 个页面组件"):
        assert stale not in text, f"docs/CONTEXT.md 仍手抄过期规模计数：{stale}"
    assert "find tests -name 'test_*.py'" in text, "docs/CONTEXT.md 未给出实测命令口径"
