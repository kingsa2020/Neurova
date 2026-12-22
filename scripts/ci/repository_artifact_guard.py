# -*- coding: utf-8 -*-
from __future__ import annotations

import sys
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import argparse
import json
import subprocess
from pathlib import Path
from typing import List, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BASELINE = REPO_ROOT / "scripts" / "ci" / "repository_artifact_baseline.json"
MODEL_LFS_MIN_BYTES = 5 * 1024 * 1024
ARTIFACT_PREFIXES = ("audit-reports/", "gui-test-screenshots/", "artifacts/")


def _trackedBlobs(repoRoot: Path) -> List[Tuple[str, int]]:
    raw = subprocess.check_output(
        ["git", "-C", str(repoRoot), "ls-files", "--stage", "-z"]
    )
    records = [record.decode("utf-8").split("\t", 1) for record in raw.split(b"\0") if record]
    selected = [
        (metadata.split()[1], path)
        for metadata, path in records
        if len(metadata.split()) >= 3 and len(path) > 0
    ]
    if not selected:
        return []
    completed = subprocess.run(
        [
            "git",
            "-C",
            str(repoRoot),
            "cat-file",
            "--batch-check=%(objectsize)",
        ],
        input="".join(f"{objectId}\n" for objectId, _ in selected),
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=True,
    )
    sizes = [int(line) for line in completed.stdout.splitlines()]
    if len(sizes) != len(selected):
        raise RuntimeError("Git blob 数量与 ls-files 记录不一致")
    return [(path, size) for (_, path), size in zip(selected, sizes)]


def collectFindings(repoRoot: Path, maxArtifactBytes: int) -> List[str]:
    blobs = _trackedBlobs(repoRoot)
    findings: List[str] = []
    for path, size in blobs:
        if path.startswith("models/") and size >= MODEL_LFS_MIN_BYTES:
            findings.append(f"{path} 的 {size} 字节大模型产物未以 Git LFS 指针入库")

    artifacts = [(path, size) for path, size in blobs if path.startswith(ARTIFACT_PREFIXES)]
    artifactBytes = sum(size for _, size in artifacts)
    if artifactBytes > maxArtifactBytes:
        largest = sorted(artifacts, key=lambda item: item[1], reverse=True)[:8]
        details = ", ".join(f"{path}={size}B" for path, size in largest)
        findings.append(
            f"审计报告与截图共 {artifactBytes} 字节，超过只降不升基线 "
            f"{maxArtifactBytes} 字节；最大文件：{details}"
        )
    return findings


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="仓库大模型与审计产物预算守卫")
    parser.add_argument("--repo", type=Path, default=REPO_ROOT)
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    findings = collectFindings(args.repo, int(baseline["max_tracked_bytes"]))
    if args.json:
        print(json.dumps({"ok": not findings, "findings": findings}, ensure_ascii=False))
    else:
        for finding in findings:
            print(f"❌ {finding}")
        if not findings:
            print("✅ 模型 LFS 与审计产物预算通过")
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
