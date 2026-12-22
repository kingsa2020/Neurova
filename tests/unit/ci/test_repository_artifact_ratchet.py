from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
GUARD_SCRIPT = REPO_ROOT / "scripts" / "ci" / "repository_artifact_guard.py"


pytestmark = pytest.mark.timeout(20)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
        cwd=repo,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=10,
    )


@pytest.fixture
def artifactRepo(tmp_path: Path) -> Path:
    _git(tmp_path, "init")
    return tmp_path


def _loadGuard():
    assert GUARD_SCRIPT.is_file(), "缺少仓库产物预算守卫"
    import importlib.util

    spec = importlib.util.spec_from_file_location("repository_artifact_guard", GUARD_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_large_model_blob_must_be_an_lfs_pointer(artifactRepo: Path) -> None:
    model = artifactRepo / "models" / "model.onnx"
    model.parent.mkdir(parents=True)
    model.write_bytes(b"x" * (6 * 1024 * 1024))
    _git(artifactRepo, "add", "models/model.onnx")
    _git(artifactRepo, "commit", "-m", "fixture")

    findings = _loadGuard().collectFindings(artifactRepo, maxArtifactBytes=0)

    assert any("models/model.onnx" in finding and "LFS" in finding for finding in findings)


def test_audit_artifact_growth_above_baseline_fails(artifactRepo: Path) -> None:
    report = artifactRepo / "audit-reports" / "report.json"
    report.parent.mkdir(parents=True)
    report.write_bytes(b"x" * 2048)
    _git(artifactRepo, "add", "audit-reports/report.json")
    _git(artifactRepo, "commit", "-m", "fixture")

    findings = _loadGuard().collectFindings(artifactRepo, maxArtifactBytes=1024)

    assert any("audit-reports/report.json" in finding and "2048" in finding for finding in findings)


def test_lfs_pointer_and_artifact_shrink_pass(artifactRepo: Path) -> None:
    model = artifactRepo / "models" / "model.onnx"
    model.parent.mkdir(parents=True)
    model.write_text(
        "version https://git-lfs.github.com/spec/v1\n"
        "oid sha256:" + "0" * 64 + "\n"
        "size 7340032\n",
        encoding="utf-8",
    )
    report = artifactRepo / "audit-reports" / "report.json"
    report.parent.mkdir(parents=True)
    report.write_bytes(b"{}")
    _git(artifactRepo, "add", "models/model.onnx", "audit-reports/report.json")
    _git(artifactRepo, "commit", "-m", "fixture")

    assert _loadGuard().collectFindings(artifactRepo, maxArtifactBytes=1024) == []


def test_generated_report_and_screenshot_paths_are_ignored() -> None:
    paths = (
        "audit-reports/pylint-report-new.json",
        "audit-reports/coverage-new.json",
        "audit-reports/repair-ledger-2026-11-16/S1-x.md",
        "audit-reports/arbitrary-report.txt",
        "gui-test-screenshots/new-run/dashboard.png",
        "artifacts/pipeline-split/P1-current/neurova/context/orchestrator.py",
    )
    completed = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "check-ignore", "--no-index", *paths],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=10,
    )

    assert completed.returncode == 0
    assert set(completed.stdout.splitlines()) == set(paths)


def test_both_ci_surfaces_run_the_artifact_budget_guard() -> None:
    command = "python scripts/ci/repository_artifact_guard.py --json"
    workflows = REPO_ROOT / ".github" / "workflows" / "ci.yml"
    cnb = REPO_ROOT / ".cnb.yml"

    assert command in workflows.read_text(encoding="utf-8")
    assert command in cnb.read_text(encoding="utf-8")
