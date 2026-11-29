# -*- coding: utf-8 -*-
"""可恢复 A/B runner 的纯函数与安全契约。"""
from pathlib import Path

import pytest

from tests.runners import pipeline_split_ab
from tests.runners.pipeline_split_ab import (
    StateConflict,
    captureState,
    diffFailures,
    exclusiveLock,
    parseFailedTests,
    restoreSnapshot,
    saveSnapshot,
)


def testSnapshotRefusesOverwrite(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.txt").write_text("before", encoding="utf-8")
    snapshot = tmp_path / "before"
    saveSnapshot(repo, ["a.txt"], snapshot)
    with pytest.raises(FileExistsError):
        saveSnapshot(repo, ["a.txt"], snapshot)


def testSnapshotRestoresModifiedAndNewFiles(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.txt").write_text("before", encoding="utf-8")
    snapshot = tmp_path / "before"
    saveSnapshot(repo, ["a.txt", "new.txt"], snapshot)
    (repo / "a.txt").write_text("after", encoding="utf-8")
    (repo / "new.txt").write_text("new", encoding="utf-8")
    restoreSnapshot(repo, ["a.txt", "new.txt"], snapshot)
    assert (repo / "a.txt").read_text(encoding="utf-8") == "before"
    assert not (repo / "new.txt").exists()


def testHashConflictNeverOverwritesForeignChange(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    target = repo / "a.txt"
    target.write_text("before", encoding="utf-8")
    snapshot = tmp_path / "before"
    saveSnapshot(repo, ["a.txt"], snapshot)
    expected = captureState(repo, ["a.txt"])
    target.write_text("foreign", encoding="utf-8")
    conflict = tmp_path / "conflict"
    with pytest.raises(StateConflict):
        restoreSnapshot(repo, ["a.txt"], snapshot, expectedState=expected, conflictDir=conflict)
    assert target.read_text(encoding="utf-8") == "foreign"
    assert (conflict / "a.txt").read_text(encoding="utf-8") == "foreign"


def testCorruptSnapshotNeverOverwritesCurrentFile(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    target = repo / "a.txt"
    target.write_text("current", encoding="utf-8")
    snapshot = tmp_path / "before"
    saveSnapshot(repo, ["a.txt"], snapshot)
    (snapshot / "a.txt").write_text("corrupt", encoding="utf-8")
    with pytest.raises(StateConflict):
        restoreSnapshot(repo, ["a.txt"], snapshot)
    assert target.read_text(encoding="utf-8") == "current"


def testExclusiveLockRejectsSecondHolder(tmp_path):
    lockPath = tmp_path / "ab.lock"
    with exclusiveLock(lockPath):
        with pytest.raises(RuntimeError):
            with exclusiveLock(lockPath):
                pass


def testBaselineRemovesPytestOptionTerminator(tmp_path, monkeypatch):
    observed = []
    monkeypatch.setattr(pipeline_split_ab, "_runPytest", lambda args: observed.append(args) or {
        "returncode": 0, "output": "", "failed": [],
    })
    output = tmp_path / "baseline.json"
    assert pipeline_split_ab.main([
        "baseline", "--phase", "P0-test", "--output", str(output),
        "--", "tests/unit/agent", "-q",
    ]) == 0
    assert observed == [["tests/unit/agent", "-q"]]


def testMainRejectsNonProjectInterpreter(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline_split_ab, "PROJECT_PYTHON", tmp_path / "other-python")
    with pytest.raises(RuntimeError, match="必须使用项目解释器"):
        pipeline_split_ab.main(["snapshot", "--phase", "foreign", "--files", "a.txt"])


def testFailedTestDiffIsExact():
    before = parseFailedTests("FAILED tests/a.py::test_one - boom\nFAILED tests/b.py::test_two - boom\n")
    after = parseFailedTests("FAILED tests/b.py::test_two - boom\nFAILED tests/c.py::test_three - boom\n")
    assert diffFailures(before, after) == (["tests/c.py::test_three"], ["tests/a.py::test_one"])
