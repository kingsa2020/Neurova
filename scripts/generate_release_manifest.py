#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""发布候选清单生成器（发布最小闭环的单一事实入口）。

输入 tag/版本（默认取 `neurova/__init__.py` 的 `__version__`，tag 必须等于 `v<version>`），
输出 JSON 清单：版本、tag、commit、tree、提交时间、关键门禁结果（未收集时为显式占位
`not_collected`）与产物 sha256 列表。

用法：
    python scripts/generate_release_manifest.py --tag v1.0.1-beta3
    python scripts/generate_release_manifest.py --output release-manifest.json
    python scripts/generate_release_manifest.py --gate-results gates.json --artifact dist/foo.tar.gz
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_VERSION = 1
GATE_PLACEHOLDER = "not_collected"
_GIT_TIMEOUT_SECONDS = 30


def _pinStdout() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def _versionFromSource(source: str, origin: str) -> str:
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
    raise RuntimeError(f"{origin} 缺少 __version__ 字符串常量")


def codeVersion(root: Path = PROJECT_ROOT) -> str:
    """从工作树 `neurova/__init__.py` 读取 `__version__`（单一事实源，不导入整包）。"""
    source = (Path(root) / "neurova" / "__init__.py").read_text(encoding="utf-8")
    return _versionFromSource(source, "neurova/__init__.py")


def codeVersionAtCommit(root: Path, commit: str) -> str:
    """从指定提交的 `neurova/__init__.py` 读取版本，确保版本与 commit/tree 同源。"""
    source = _git(root, "show", f"{commit}:neurova/__init__.py")
    return _versionFromSource(source, f"{commit}:neurova/__init__.py")


def canonicalGates(root: Path = PROJECT_ROOT) -> list[str]:
    """关键门禁清单：从 `.github/workflows/ci.yml` 的 jobs 键派生，不手抄第二份。"""
    workflow = Path(root) / ".github" / "workflows" / "ci.yml"
    text = workflow.read_text(encoding="utf-8")
    gates: list[str] = []
    inJobs = False
    for line in text.splitlines():
        if re.match(r"^jobs:\s*$", line):
            inJobs = True
            continue
        if not inJobs:
            continue
        match = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
        if match:
            gates.append(match.group(1))
            continue
        if line and not line.startswith(" "):
            break
    if not gates:
        raise RuntimeError(f"无法从 {workflow} 的 jobs 段读取门禁清单")
    return gates


def _git(root: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=_GIT_TIMEOUT_SECONDS,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise RuntimeError(f"git {' '.join(args)} 失败：{detail}")
    return proc.stdout.strip()


def _dirtySourcePaths(root: Path) -> list[str]:
    """返回 `neurova/` 下未提交的跟踪改动；发布清单必须对应可复原的提交。"""
    output = _git(root, "status", "--porcelain", "--untracked-files=no", "--", "neurova")
    return [line for line in output.splitlines() if line.strip()]


def sha256File(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _relativePath(root: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def artifactEntry(root: Path, path: Path) -> dict[str, Any]:
    resolved = path if path.is_absolute() else Path(root) / path
    if not resolved.is_file():
        raise FileNotFoundError(f"发布产物不存在：{path}")
    return {
        "path": _relativePath(root, resolved),
        "sha256": sha256File(resolved),
        "size": resolved.stat().st_size,
    }


def collectArtifacts(
    root: Path,
    artifactPaths: Sequence[str] | None = None,
    artifactDirs: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """展开产物路径与目录，按相对路径排序并去重；缺失文件直接失败。"""
    root = Path(root)
    entries: dict[str, dict[str, Any]] = {}
    for raw in artifactPaths or ():
        entry = artifactEntry(root, Path(raw))
        entries[entry["path"]] = entry
    for rawDir in artifactDirs or ():
        directory = Path(rawDir)
        resolvedDir = directory if directory.is_absolute() else root / directory
        if not resolvedDir.is_dir():
            raise FileNotFoundError(f"发布产物目录不存在：{rawDir}")
        for path in sorted(resolvedDir.rglob("*")):
            if path.is_file():
                entry = artifactEntry(root, path)
                entries[entry["path"]] = entry
    return [entries[key] for key in sorted(entries)]


def normalizeGateEntry(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        return {"status": value}
    if isinstance(value, Mapping):
        status = value.get("status") or value.get("conclusion") or "unknown"
        entry: dict[str, Any] = {"status": str(status)}
        for key in ("conclusion", "runId", "url"):
            if key in value and value[key] is not None:
                entry[key] = value[key]
        return entry
    raise ValueError(f"门禁结果格式非法（应为字符串或对象）：{value!r}")


def buildManifest(
    root: Path = PROJECT_ROOT,
    tag: str | None = None,
    gateResults: Mapping[str, Any] | None = None,
    artifacts: Iterable[str] | None = None,
    artifactDirs: Iterable[str] | None = None,
    commit: str | None = None,
) -> dict[str, Any]:
    root = Path(root)
    commitSha = commit or _git(root, "rev-parse", "HEAD^{commit}")
    dirtyPaths = _dirtySourcePaths(root)
    if dirtyPaths:
        raise ValueError(
            "工作树存在未提交的源码改动，拒绝生成发布清单：\n" + "\n".join(dirtyPaths)
        )
    version = codeVersionAtCommit(root, commitSha)
    expectedTag = f"v{version}"
    resolvedTag = tag or expectedTag
    if resolvedTag != expectedTag:
        raise ValueError(
            f"tag {resolvedTag!r} 与代码版本 {version!r} 不一致（应为 {expectedTag!r}）"
        )
    treeSha = _git(root, "rev-parse", f"{commitSha}^{{tree}}")
    commitDate = _git(root, "show", "-s", "--format=%cI", commitSha)
    gates: dict[str, dict[str, Any]] = {
        name: {"status": GATE_PLACEHOLDER} for name in canonicalGates(root)
    }
    supplied = dict(gateResults or {})
    unknown = sorted(set(supplied) - set(gates))
    if unknown:
        raise ValueError(f"未知门禁名：{unknown}")
    for name, value in supplied.items():
        gates[name] = normalizeGateEntry(value)
    collected = sum(1 for entry in gates.values() if entry.get("status") != GATE_PLACEHOLDER)
    return {
        "schemaVersion": SCHEMA_VERSION,
        "version": version,
        "tag": resolvedTag,
        "commit": commitSha,
        "tree": treeSha,
        "commitDate": commitDate,
        "gates": gates,
        "gateSummary": {
            "total": len(gates),
            "collected": collected,
            "pending": len(gates) - collected,
        },
        "artifacts": collectArtifacts(root, list(artifacts or ()), list(artifactDirs or ())),
    }


def renderManifest(manifest: Mapping[str, Any]) -> str:
    return json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    _pinStdout()
    parser = argparse.ArgumentParser(description="生成发布候选清单 JSON")
    parser.add_argument("--tag", default=None, help="发布 tag（缺省 v<neurova.__version__>）")
    parser.add_argument("--repo-root", type=Path, default=PROJECT_ROOT)
    parser.add_argument("--gate-results", type=Path, default=None, help="门禁结果 JSON 文件")
    parser.add_argument("--artifact", action="append", default=[], help="发布产物路径（可重复）")
    parser.add_argument("--artifact-dir", action="append", default=[], help="发布产物目录（可重复）")
    parser.add_argument("--output", type=Path, default=None, help="写入文件；缺省打印到 stdout")
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        gateResults = None
        if args.gate_results is not None:
            gateResults = json.loads(args.gate_results.read_text(encoding="utf-8"))
            if not isinstance(gateResults, dict):
                raise ValueError("门禁结果 JSON 顶层必须是对象")
        manifest = buildManifest(
            root=args.repo_root,
            tag=args.tag,
            gateResults=gateResults,
            artifacts=args.artifact,
            artifactDirs=args.artifact_dir,
        )
    except (ValueError, OSError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"发布清单生成失败：{exc}", file=sys.stderr)
        return 1
    rendered = renderManifest(manifest)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8", newline="\n")
        print(f"发布清单已写入：{args.output}")
    else:
        print(rendered, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
