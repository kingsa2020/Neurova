# -*- coding: utf-8 -*-
"""真实活验 runner 的解析、隔离与错误分类契约。"""
import ast
from pathlib import Path
import runpy
import sys

import pytest

from tests.manual import pipelineSplitLive
from tests.manual.pipelineSplitLive import (
    attributeExternalChanges,
    buildIsolatedEnv,
    changedExternalPaths,
    classifyErrors,
    externalDataWriterSnapshot,
    externalChangeEvidence,
    parseSseFrames,
    parseWsFrame,
    requireSingleDone,
    requireConsoleTurn,
    treeState,
)


def testSseFramesKeepEventAndJsonPayload():
    frames = parseSseFrames(
        'event: start\ndata: {"session_id":"s1"}\n\n'
        'event: content\ndata: {"content":"ok"}\n\n'
        'event: done\ndata: {"reply":"ok"}\n\n'
    )
    assert frames == [
        ("start", {"session_id": "s1"}),
        ("content", {"content": "ok"}),
        ("done", {"reply": "ok"}),
    ]
    requireSingleDone(frames)


def testDuplicateDoneIsRejected():
    frames = [("done", {}), ("done", {})]
    with pytest.raises(AssertionError):
        requireSingleDone(frames)


def testIsolatedEnvClearsInheritedPathsAndProxies(tmp_path):
    inherited = {
        "NEUROVA_DATA_DIR": str(tmp_path / "real-data"),
        "NEUROVA_AGENT_WORKSPACES_DIR": str(tmp_path / "real-workspaces"),
        "NEUROVA_LLM_COST_DB": str(tmp_path / "real-cost.db"),
        "NEUROVA_RSI_RECEIPTS": str(tmp_path / "real-rsi.jsonl"),
        "NEUROVA_EVOLUTION_ROLLBACK": str(tmp_path / "real-rollback.json"),
        "NO_PROXY": "localhost,[::1]",
        "https_proxy": "http://proxy.invalid",
    }
    env = buildIsolatedEnv(inherited, tmp_path / "isolated", port=19527)
    assert env["NEUROVA_DATA_DIR"] == str(tmp_path / "isolated")
    assert env["NEUROVA_LLM_COST_DB"] == str(tmp_path / "isolated" / "llm_cost.db")
    assert env["NEUROVA_RSI_RECEIPTS"] == str(tmp_path / "isolated" / "evolution" / "rsi_receipts.jsonl")
    assert env["NEUROVA_EVOLUTION_ROLLBACK"] == str(tmp_path / "isolated" / "evolution" / "rsi_rollback.json")
    assert "NEUROVA_AGENT_WORKSPACES_DIR" not in env
    assert "NO_PROXY" not in env
    assert "https_proxy" not in env
    assert env["NEUROVA_PORT"] == "19527"
    assert env["NEUROVA_LLM_MOCK"] == "1"


def testWsPingPongFrameKeepsRealPayload():
    assert parseWsFrame('{"type":"pong","timestamp":123.5}') == {
        "type": "pong", "timestamp": 123.5,
    }


def testScriptAddsRepositoryRootBeforeDeferredImports(monkeypatch):
    path = Path(__file__).resolve().parents[3] / "tests/manual/pipelineSplitLive.py"
    repo = str(path.parents[2])
    monkeypatch.setattr(sys, "path", [entry for entry in sys.path if entry != repo])
    namespace = runpy.run_path(str(path), run_name="pipeline_split_live_probe")
    assert repo in sys.path
    assert namespace["REPO_ROOT"] == path.parents[2]


def testProductionImportsAreDeferredUntilAfterIsolation():
    path = Path(__file__).resolve().parents[3] / "tests/manual/pipelineSplitLive.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Import):
            assert all(not alias.name.startswith("neurova") for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert not (node.module or "").startswith("neurova")


def testExternalChangeAttributionRequiresSameForeignWriter():
    writer = {"pid": 123, "created_at": 10.0, "name": "python", "data_root": "data"}
    attributed, unattributed = attributeExternalChanges(
        ["data/neurova_memory.db-wal"], [writer], [writer],
    )
    assert attributed == [{"path": "data/neurova_memory.db-wal", "pid": 123}]
    assert unattributed == []
    attributed, unattributed = attributeExternalChanges(
        ["data/neurova_memory.db-wal"], [writer], [],
    )
    assert attributed == []
    assert unattributed == ["data/neurova_memory.db-wal"]


def testExternalChangeAttributionRejectsReusedPidAndWrongRoot():
    before = {"pid": 123, "created_at": 10.0, "data_root": "repo-data"}
    reused = {"pid": 123, "created_at": 20.0, "data_root": "repo-data"}
    wrongRoot = {"pid": 123, "created_at": 10.0, "data_root": "other-data"}
    for after in (reused, wrongRoot):
        attributed, unattributed = attributeExternalChanges(
            ["data/neurova_memory.db-wal"], [before], [after],
        )
        assert attributed == []
        assert unattributed == ["data/neurova_memory.db-wal"]
    attributed, unattributed = attributeExternalChanges(
        ["other/file.txt"], [before], [before],
    )
    assert attributed == []
    assert unattributed == ["other/file.txt"]


def testTreeStateReportsExactChangedPaths(tmp_path):
    root = tmp_path / "data"
    root.mkdir()
    (root / "same.txt").write_text("same", encoding="utf-8")
    (root / "changed.txt").write_text("before", encoding="utf-8")
    (root / "removed.txt").write_text("removed", encoding="utf-8")
    before = treeState(root)
    (root / "changed.txt").write_text("after", encoding="utf-8")
    (root / "removed.txt").unlink()
    (root / "added.txt").write_text("added", encoding="utf-8")
    assert changedExternalPaths({"repo_data": before}, {"repo_data": treeState(root)}) == {
        "repo_data": ["added.txt", "changed.txt", "removed.txt"],
    }


def testExternalWriterSnapshotExcludesSelfAndUsesProductionDefaultRoot(monkeypatch):
    observed = []

    class Process:
        def __init__(self, pid, cmdline, cwd, environ):
            self.pid = pid
            self.info = {
                "pid": pid,
                "name": "python.exe",
                "cmdline": cmdline,
                "cwd": cwd,
                "create_time": 10.0,
            }
            self._environ = environ

        def environ(self):
            return self._environ

    selfPid = pipelineSplitLive.os.getpid()
    processes = [
        Process(selfPid, ["python", "start_server.py"], str(pipelineSplitLive.REPO_ROOT), {}),
        Process(123, ["python", str(pipelineSplitLive.REPO_ROOT / "start_server.py")], str(pipelineSplitLive.REPO_ROOT), {}),
        Process(124, ["python", "start_server.py"], str(pipelineSplitLive.REPO_ROOT), {"NEUROVA_DATA_DIR": "relative"}),
        Process(125, ["python", "other.py"], str(pipelineSplitLive.REPO_ROOT), {}),
    ]
    monkeypatch.setattr(pipelineSplitLive.os, "getpid", lambda: selfPid)
    monkeypatch.setattr("psutil.process_iter", lambda attrs: observed.append(attrs) or processes)

    class CurrentProcess:
        def children(self, recursive=True):
            return []

    monkeypatch.setattr("psutil.Process", lambda pid: CurrentProcess())
    writers = externalDataWriterSnapshot()
    assert observed == [["pid", "name", "cmdline", "cwd", "create_time"]]
    assert writers == [{
        "pid": 123,
        "name": "python.exe",
        "created_at": 10.0,
        "cwd": str(pipelineSplitLive.REPO_ROOT),
        "data_root": str(pipelineSplitLive.REPO_ROOT / "data"),
        "workspace_root": str(pipelineSplitLive.REPO_ROOT / "data"),
        "cmdline": ["python", str(pipelineSplitLive.REPO_ROOT / "start_server.py")],
    }]


def testExternalChangeEvidenceKeepsUnattributedPathsFailClosed():
    writer = {
        "pid": 123,
        "created_at": 10.0,
        "data_root": str(pipelineSplitLive.REPO_ROOT / "data"),
        "workspace_root": str(pipelineSplitLive.REPO_ROOT / "data"),
    }
    evidence = externalChangeEvidence(
        {"repo_data": {"known.db": "before"}, "repo_agent_workspaces": {}},
        {
            "repo_data": {"known.db": "after"},
            "repo_agent_workspaces": {"unknown.db": "new"},
        },
        [writer],
        [writer],
        {},
    )
    assert evidence["changed_paths"] == ["agent_workspaces/unknown.db", "data/known.db"]
    assert evidence["attributed"] == [{"path": "data/known.db", "pid": 123}]
    assert evidence["unattributed"] == ["agent_workspaces/unknown.db"]


def testConsoleTurnAggregatesChunksAndRequiresSingleDone():
    frames = [
        ("message", {"type": "session", "session_id": "s1"}),
        ("message", {"type": "chunk", "content": "[mock-llm] echo: 真实 console"}),
        ("message", {"type": "chunk", "content": " SSE 活验"}),
        ("message", {"type": "done", "session_id": "s1"}),
    ]
    result = requireConsoleTurn(frames, "真实 console SSE 活验")
    assert result["content"] == "[mock-llm] echo: 真实 console SSE 活验"
    assert result["done"] == {"type": "done", "session_id": "s1"}
    with pytest.raises(AssertionError, match="恰好一个 done"):
        requireConsoleTurn([*frames, frames[-1]], "真实 console SSE 活验")


def testExpectedFailureSignatureIsClassifiedOnce():
    counts = classifyErrors(
        ["2026 [ERROR] Chat error: injected", "2026 [ERROR] unexpected"],
        expectedSignatures=("Chat error:",),
    )
    assert counts == {"expected": 1, "unexpected": 1}
