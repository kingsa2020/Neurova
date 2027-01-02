# -*- coding: utf-8 -*-
"""发布最小闭环：候选清单生成器、发布说明模板渲染与回滚文档。

判据覆盖：
- 清单的版本/commit/tree 来自单一事实源（neurova.__version__ + git 对象）；
- 关键门禁清单从 `.github/workflows/ci.yml` 的 jobs 派生，未收集时以占位状态显式呈现；
- 产物 sha256 列表可复算、排序稳定、缺失文件失败；
- 发布说明由模板渲染（不调用 GitHub 写 API 也能本地演练）；
- 回滚文档与发布说明目录真实存在且关键命令齐全。
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

import neurova

PROJECT_ROOT = Path(__file__).resolve().parents[3]
MANIFEST_SCRIPT = PROJECT_ROOT / "scripts" / "generate_release_manifest.py"
RELEASE_SCRIPT = PROJECT_ROOT / "create_github_release.py"
TEMPLATE = PROJECT_ROOT / "docs" / "operations" / "release-notes-template.md"
ROLLBACK_DOC = PROJECT_ROOT / "docs" / "operations" / "release-rollback.md"
RELEASES_README = PROJECT_ROOT / "docs" / "releases" / "README.md"


def _load(path: Path, name: str):
    assert path.is_file(), f"脚本缺失：{path}"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _git(*args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert proc.returncode == 0, f"git {' '.join(args)} 失败：{proc.stderr.strip()}"
    return proc.stdout.strip()


class TestReleaseManifest:
    def testManifestMatchesGitCommitTreeAndVersion(self):
        module = _load(MANIFEST_SCRIPT, "generate_release_manifest")
        manifest = module.buildManifest(PROJECT_ROOT)
        assert manifest["version"] == neurova.__version__
        assert manifest["tag"] == f"v{neurova.__version__}"
        assert manifest["commit"] == _git("rev-parse", "HEAD^{commit}")
        assert manifest["tree"] == _git("rev-parse", "HEAD^{tree}")
        assert manifest["commitDate"]
        gates = module.canonicalGates(PROJECT_ROOT)
        assert "static-gate" in gates and "dependency-audit" in gates
        assert set(manifest["gates"]) == set(gates)
        assert all(entry["status"] == module.GATE_PLACEHOLDER for entry in manifest["gates"].values())
        assert manifest["gateSummary"] == {
            "total": len(gates),
            "collected": 0,
            "pending": len(gates),
        }
        assert manifest["artifacts"] == []

    def testGateResultsMergeAndUnknownGateRejected(self):
        module = _load(MANIFEST_SCRIPT, "generate_release_manifest")
        manifest = module.buildManifest(
            PROJECT_ROOT,
            gateResults={
                "static-gate": {
                    "conclusion": "success",
                    "runId": 7,
                    "url": "https://example.invalid/run/7",
                },
                "unit-tests": "success",
            },
        )
        assert manifest["gates"]["static-gate"]["status"] == "success"
        assert manifest["gates"]["static-gate"]["runId"] == 7
        assert manifest["gates"]["unit-tests"]["status"] == "success"
        assert manifest["gateSummary"]["collected"] == 2
        assert manifest["gateSummary"]["pending"] == len(manifest["gates"]) - 2
        with pytest.raises(ValueError, match="未知门禁"):
            module.buildManifest(PROJECT_ROOT, gateResults={"not-a-gate": "success"})

    def testArtifactSha256ListedAndSorted(self, tmp_path):
        module = _load(MANIFEST_SCRIPT, "generate_release_manifest")
        (tmp_path / "b.txt").write_bytes(b"second")
        (tmp_path / "a.bin").write_bytes(b"first")
        nested = tmp_path / "nested"
        nested.mkdir()
        (nested / "c.dat").write_bytes(b"third")
        artifacts = module.collectArtifacts(
            tmp_path,
            artifactPaths=["b.txt", "a.bin", "a.bin"],
            artifactDirs=["nested"],
        )
        assert [item["path"] for item in artifacts] == ["a.bin", "b.txt", "nested/c.dat"]
        byPath = {item["path"]: item for item in artifacts}
        assert byPath["a.bin"]["sha256"] == hashlib.sha256(b"first").hexdigest()
        assert byPath["a.bin"]["size"] == 5
        assert byPath["nested/c.dat"]["sha256"] == hashlib.sha256(b"third").hexdigest()
        with pytest.raises(FileNotFoundError):
            module.collectArtifacts(tmp_path, artifactPaths=["missing.bin"], artifactDirs=[])

    def testTagMismatchRejected(self):
        module = _load(MANIFEST_SCRIPT, "generate_release_manifest")
        with pytest.raises(ValueError, match="不一致"):
            module.buildManifest(PROJECT_ROOT, tag="v9.9.9")

    def testDirtySourceWorktreeRejected(self, tmp_path):
        module = _load(MANIFEST_SCRIPT, "generate_release_manifest")
        repo = tmp_path / "repo"
        (repo / "neurova").mkdir(parents=True)
        (repo / ".github" / "workflows").mkdir(parents=True)
        (repo / "neurova" / "__init__.py").write_text(
            '__version__ = "0.1.0"\n', encoding="utf-8"
        )
        (repo / ".github" / "workflows" / "ci.yml").write_text(
            "jobs:\n  static-gate:\n    runs-on: ubuntu-latest\n", encoding="utf-8"
        )
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True, timeout=30)
        subprocess.run(["git", "add", "."], cwd=repo, check=True, timeout=30)
        subprocess.run(
            [
                "git",
                "-c", "user.name=Test",
                "-c", "user.email=test@example.invalid",
                "commit", "-q", "-m", "init",
            ],
            cwd=repo,
            check=True,
            timeout=30,
        )
        (repo / "neurova" / "__init__.py").write_text(
            '__version__ = "0.2.0"\n', encoding="utf-8"
        )
        with pytest.raises(ValueError, match="未提交"):
            module.buildManifest(repo)

    def testCliWritesDeterministicManifestAndGateResults(self, tmp_path):
        module = _load(MANIFEST_SCRIPT, "generate_release_manifest")
        output = tmp_path / "release-manifest.json"
        gateResults = tmp_path / "gates.json"
        gateResults.write_text(
            json.dumps({"static-gate": {"conclusion": "success"}}),
            encoding="utf-8",
        )
        argv = [
            "--repo-root",
            str(PROJECT_ROOT),
            "--gate-results",
            str(gateResults),
            "--output",
            str(output),
        ]
        assert module.main(argv) == 0
        first = output.read_text(encoding="utf-8")
        payload = json.loads(first)
        assert payload["gates"]["static-gate"]["status"] == "success"
        assert payload["gateSummary"]["collected"] == 1
        assert module.main(argv) == 0
        assert output.read_text(encoding="utf-8") == first

    def testCliDryRunPrintsJsonToStdout(self, capsys):
        module = _load(MANIFEST_SCRIPT, "generate_release_manifest")
        assert module.main(["--repo-root", str(PROJECT_ROOT)]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["version"] == neurova.__version__
        assert payload["tag"] == f"v{neurova.__version__}"


class TestReleaseNotesTemplate:
    def testTemplateHasRequiredSectionsAndPlaceholders(self):
        text = TEMPLATE.read_text(encoding="utf-8")
        for heading in (
            "本次解决什么",
            "谁应升级",
            "破坏性变更",
            "验证命令",
            "安装",
            "贡献者",
            "对比与文档",
        ):
            assert heading in text, f"发布说明模板缺少章节：{heading}"
        for placeholder in (
            "{{VERSION}}",
            "{{CODE_VERSION}}",
            "{{DATE}}",
            "{{COMMIT}}",
            "{{SUMMARY}}",
            "{{UPGRADE_ADVICE}}",
            "{{BREAKING_CHANGES}}",
            "{{VERIFY_COMMANDS}}",
            "{{INSTALL_COMMAND}}",
            "{{CONTRIBUTORS}}",
            "{{COMPARE_URL}}",
        ):
            assert placeholder in text, f"发布说明模板缺少占位符：{placeholder}"
        assert "CONTEXT.md" not in text

    def testReleaseScriptRendersTemplateNotes(self):
        module = _load(RELEASE_SCRIPT, "create_github_release_notes")
        notes = module.render_release_notes(
            tag_name=f"v{neurova.__version__}",
            commit_sha="abc1234def5678",
            commit_message="feat(release): 示例变更\n\nBREAKING CHANGE: 配置键改名",
            release_date="2027-01-02",
            previous_tag="v1.0.0-beta15",
        )
        assert f"v{neurova.__version__}" in notes
        assert "abc1234" in notes
        assert "2027-01-02" in notes
        assert "示例变更" in notes
        assert "BREAKING CHANGE: 配置键改名" in notes
        assert "pip install -r requirements-full.lock" in notes
        assert "python scripts/ci/docs_facts_check.py --check" in notes
        assert "compare/v1.0.0-beta15...v" in notes
        assert "{{" not in notes
        assert "CONTEXT.md" not in notes
        noBreaking = module.render_release_notes(
            tag_name=f"v{neurova.__version__}",
            commit_sha="abc1234def5678",
            commit_message="fix(release): 常规修复",
            release_date="2027-01-02",
        )
        assert "无已知破坏性变更" in noBreaking

    def testRenderNotesCliDoesNotCallGitHub(self, capsys, monkeypatch):
        module = _load(RELEASE_SCRIPT, "create_github_release_render_only")
        monkeypatch.setattr(
            module,
            "get_github_token",
            lambda: (_ for _ in ()).throw(AssertionError("本地渲染不得索要 GitHub token")),
        )
        assert module.main(["--render-notes", "--previous-tag", "v1.0.0-beta15"]) == 0
        output = capsys.readouterr().out
        assert f"v{neurova.__version__}" in output
        assert "验证命令" in output


class TestReleaseDocs:
    def testRollbackRunbookCoversStepsCompatibilityAndVerification(self):
        text = ROLLBACK_DOC.read_text(encoding="utf-8")
        for keyword in (
            "generate_release_manifest.py",
            "backup_knowledge_db.py",
            "neurova.core.db_upgrade",
            "--dry-run",
            "SchemaVersionError",
            "user_version",
            "requirements-full.lock",
            "http://127.0.0.1:9527/health",
            "docs_facts_check.py --check",
            "start.py",
        ):
            assert keyword in text, f"回滚手册缺少关键命令或判据：{keyword}"

    def testRollbackComposeRebuildsBackendImage(self):
        text = ROLLBACK_DOC.read_text(encoding="utf-8")
        assert "docker compose build" in text, "Compose 回滚必须从旧 checkout 重建后端镜像"
        assert "docker compose up -d --force-recreate" in text, "Compose 回滚必须强制重建后端容器"
        assert "docker compose exec backend python -c" in text, "Compose 回滚后必须核对容器内代码版本"

    def testReleasesDirectoryAndRollbackAreRegistered(self):
        assert RELEASES_README.is_file(), "发布说明目录缺少 README"
        readme = RELEASES_README.read_text(encoding="utf-8")
        assert "release-notes-template.md" in readme
        assert "release-rollback.md" in readme
        for relative in ("docs/INDEX.md", "docs/0-index/README.md"):
            text = (PROJECT_ROOT / relative).read_text(encoding="utf-8")
            for name in (
                "operations/release-rollback.md",
                "operations/release-notes-template.md",
                "releases/README.md",
            ):
                assert name in text, f"{relative} 未登记发布文档：{name}"
