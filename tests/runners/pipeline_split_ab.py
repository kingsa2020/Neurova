# -*- coding: utf-8 -*-
"""三大管线拆分的可恢复 A/B 证据 runner（快照写本地忽略目录 artifacts/pipeline-split/，不入库）。"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys


REPO_ROOT = Path(__file__).resolve().parents[2]
ARTIFACT_ROOT = REPO_ROOT / "artifacts/pipeline-split"


def _projectPython() -> Path:
    """项目解释器：Windows 在 `.venv/Scripts/python.exe`，POSIX 在 `.venv/bin/python`。

    写死 Windows 一处会让 CI（Linux runner）把所有格判成"非项目解释器"——
    A/B 驱动在另一平台整档不可用，红因却指向被测管线。
    """
    for relative in (".venv/Scripts/python.exe", ".venv/bin/python"):
        candidate = REPO_ROOT / relative
        if candidate.exists():
            return candidate
    return Path(sys.executable)


PROJECT_PYTHON = _projectPython()
PROXY_KEYS = (
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy",
)


class StateConflict(RuntimeError):
    pass


def _utcNow():
    return datetime.now(timezone.utc).isoformat()


def _relativePath(repoRoot: Path, rawPath: str) -> Path:
    path = Path(rawPath)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError(f"只接受仓库内相对路径: {rawPath}")
    resolved = (repoRoot / path).resolve()
    if resolved != repoRoot and repoRoot.resolve() not in resolved.parents:
        raise ValueError(f"路径越出仓库: {rawPath}")
    return resolved


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def captureState(repoRoot: Path, paths: list[str]) -> dict[str, dict]:
    state = {}
    for rawPath in paths:
        path = _relativePath(repoRoot, rawPath)
        exists = path.is_file()
        state[rawPath] = {"exists": exists, "sha256": _sha256(path) if exists else None}
    return state


def saveSnapshot(repoRoot: Path, paths: list[str], snapshotDir: Path) -> dict:
    if snapshotDir.exists():
        raise FileExistsError(f"快照已存在，拒绝覆盖: {snapshotDir}")
    state = captureState(repoRoot, paths)
    snapshotDir.mkdir(parents=True)
    for rawPath in paths:
        source = _relativePath(repoRoot, rawPath)
        if source.is_file():
            target = snapshotDir / rawPath
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    manifest = {"created_at": _utcNow(), "python": sys.executable, "files": state}
    (snapshotDir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return manifest


def _loadManifest(snapshotDir: Path) -> dict:
    return json.loads((snapshotDir / "manifest.json").read_text(encoding="utf-8"))


def _preserveConflict(repoRoot: Path, paths: list[str], conflictDir: Path) -> None:
    conflictDir.mkdir(parents=True, exist_ok=True)
    for rawPath in paths:
        source = _relativePath(repoRoot, rawPath)
        if source.is_file():
            target = conflictDir / rawPath
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)


def restoreSnapshot(
    repoRoot: Path,
    paths: list[str],
    snapshotDir: Path,
    expectedState: dict[str, dict] | None = None,
    conflictDir: Path | None = None,
) -> None:
    manifest = _loadManifest(snapshotDir)
    current = captureState(repoRoot, paths)
    if expectedState is not None and current != expectedState:
        if conflictDir is not None:
            _preserveConflict(repoRoot, paths, conflictDir)
        raise StateConflict("恢复前磁盘哈希与预期状态不一致，已保留冲突内容")
    for rawPath in paths:
        expected = manifest["files"][rawPath]
        source = snapshotDir / rawPath
        actual = {"exists": source.is_file(), "sha256": _sha256(source) if source.is_file() else None}
        if actual != {"exists": expected["exists"], "sha256": expected["sha256"]}:
            if conflictDir is not None:
                _preserveConflict(repoRoot, paths, conflictDir)
                if source.is_file():
                    preserved = conflictDir / f"snapshot-{rawPath}"
                    preserved.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, preserved)
            raise StateConflict(f"快照哈希与 manifest 不一致，拒绝恢复: {rawPath}")
    for rawPath in paths:
        source = snapshotDir / rawPath
        target = _relativePath(repoRoot, rawPath)
        if source.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
        elif target.exists():
            target.unlink()
    restored = captureState(repoRoot, paths)
    if restored != manifest["files"]:
        if conflictDir is not None:
            _preserveConflict(repoRoot, paths, conflictDir)
        raise StateConflict("恢复后磁盘哈希与快照不一致，已保留冲突内容")


@contextmanager
def exclusiveLock(lockPath: Path):
    lockPath.parent.mkdir(parents=True, exist_ok=True)
    stream = lockPath.open("a+b")
    acquired = False
    try:
        if os.name == "nt":
            import msvcrt

            if stream.tell() == 0:
                stream.write(b"\0")
                stream.flush()
            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise RuntimeError(f"A/B 锁被占用: {lockPath}") from exc
            acquired = True
        else:
            import fcntl

            try:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise RuntimeError(f"A/B 锁被占用: {lockPath}") from exc
            acquired = True
        yield
    finally:
        try:
            if acquired and os.name == "nt":
                import msvcrt

                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            elif acquired:
                import fcntl

                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        finally:
            stream.close()


def parseFailedTests(output: str) -> list[str]:
    return sorted(set(re.findall(r"^FAILED\s+(tests/\S+)", output, flags=re.MULTILINE)))


def diffFailures(before: list[str], after: list[str]) -> tuple[list[str], list[str]]:
    beforeSet, afterSet = set(before), set(after)
    return sorted(afterSet - beforeSet), sorted(beforeSet - afterSet)


def _cleanEnv() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"  # 子件写侧同口径（半修棘轮）
    for key in PROXY_KEYS:
        env.pop(key, None)
    return env


def _cleanPytestArgs(arguments: list[str]) -> list[str]:
    return arguments[1:] if arguments[:1] == ["--"] else arguments


def _runPytest(arguments: list[str]) -> dict:
    pytestArgs = _cleanPytestArgs(arguments)
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", *pytestArgs],
        cwd=REPO_ROOT,
        env=_cleanEnv(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    output = completed.stdout + completed.stderr
    return {"returncode": completed.returncode, "output": output, "failed": parseFailedTests(output)}


def _writeJson(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _requireProjectPython() -> None:
    if Path(sys.executable).resolve() != PROJECT_PYTHON.resolve():
        raise RuntimeError(f"必须使用项目解释器: {PROJECT_PYTHON}")


def _snapshotCommand(args: argparse.Namespace) -> int:
    snapshotDir = ARTIFACT_ROOT / f"{args.phase}-before"
    saveSnapshot(REPO_ROOT, args.files, snapshotDir)
    print(json.dumps({"snapshot": str(snapshotDir), "files": args.files}, ensure_ascii=False))
    return 0


def _baselineCommand(args: argparse.Namespace) -> int:
    result = _runPytest(_cleanPytestArgs(args.pytest_args))
    payload = {"phase": args.phase, "created_at": _utcNow(), "python": sys.executable, **result}
    newFailures = []
    if args.against:
        baseline = json.loads(Path(args.against).read_text(encoding="utf-8"))
        newFailures, _ = diffFailures(baseline["failed"], result["failed"])
        payload["against"] = args.against
        payload["new_failures"] = newFailures
    _writeJson(Path(args.output), payload)
    print(json.dumps({key: value for key, value in payload.items() if key != "output"}, ensure_ascii=False))
    return 1 if newFailures or result["returncode"] not in (0, 1) else 0


def _compareCommand(args: argparse.Namespace) -> int:
    beforeDir = ARTIFACT_ROOT / f"{args.phase}-before"
    currentDir = ARTIFACT_ROOT / f"{args.phase}-current"
    conflictDir = ARTIFACT_ROOT / f"{args.phase}-conflict"
    marker = currentDir / "in_progress.json"
    if marker.exists():
        raise RuntimeError(f"存在未完成恢复标记，先人工恢复: {marker}")
    if currentDir.exists():
        raise FileExistsError(f"current 备份已存在，拒绝覆盖: {currentDir}")
    with exclusiveLock(ARTIFACT_ROOT / ".ab.lock"):
        saveSnapshot(REPO_ROOT, args.files, currentDir)
        currentState = captureState(REPO_ROOT, args.files)
        _writeJson(marker, {"created_at": _utcNow(), "files": args.files})
        restored = False
        conflict = None
        beforeResult = None
        afterResult = None
        try:
            restoreSnapshot(REPO_ROOT, args.files, beforeDir, expectedState=currentState, conflictDir=conflictDir)
            beforeResult = _runPytest(_cleanPytestArgs(args.pytest_args))
            beforeState = captureState(REPO_ROOT, args.files)
            restoreSnapshot(REPO_ROOT, args.files, currentDir, expectedState=beforeState, conflictDir=conflictDir)
            restored = True
            afterResult = _runPytest(_cleanPytestArgs(args.pytest_args))
        except StateConflict as exc:
            conflict = str(exc)
        finally:
            if restored:
                marker.unlink(missing_ok=True)
            else:
                _writeJson(marker, {"created_at": _utcNow(), "conflict": conflict, "files": args.files})
        newFailures, resolvedFailures = ([], [])
        if beforeResult and afterResult:
            newFailures, resolvedFailures = diffFailures(beforeResult["failed"], afterResult["failed"])
        payload = {
            "phase": args.phase,
            "created_at": _utcNow(),
            "python": sys.executable,
            "before": beforeResult,
            "after": afterResult,
            "new_failures": newFailures,
            "resolved_failures": resolvedFailures,
            "restored": restored,
            "conflicts": [conflict] if conflict else [],
        }
        _writeJson(Path(args.output), payload)
        print(json.dumps({key: value for key, value in payload.items() if key not in ("before", "after")}, ensure_ascii=False))
        return 1 if not restored or newFailures else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    snapshot = subparsers.add_parser("snapshot")
    snapshot.add_argument("--phase", required=True)
    snapshot.add_argument("--files", nargs="+", required=True)
    snapshot.set_defaults(handler=_snapshotCommand)
    baseline = subparsers.add_parser("baseline")
    baseline.add_argument("--phase", required=True)
    baseline.add_argument("--output", required=True)
    baseline.add_argument("--against")
    baseline.add_argument("pytest_args", nargs=argparse.REMAINDER)
    baseline.set_defaults(handler=_baselineCommand)
    compare = subparsers.add_parser("compare")
    compare.add_argument("--phase", required=True)
    compare.add_argument("--files", nargs="+", required=True)
    compare.add_argument("--output", required=True)
    compare.add_argument("pytest_args", nargs=argparse.REMAINDER)
    compare.set_defaults(handler=_compareCommand)
    args = parser.parse_args(argv)
    _requireProjectPython()
    return args.handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
