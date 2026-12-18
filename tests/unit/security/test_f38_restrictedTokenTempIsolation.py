# -*- coding: utf-8 -*-
"""Core F-38：restricted_token 每次执行用 mkdtemp 唯一临时目录并在 finally 清理；并发同毫秒不串台。"""
from __future__ import annotations

import os
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows 专属语义")

from neurova.sandbox import restricted_token
from neurova.sandbox.restricted_token import RestrictedTokenSandbox


def testExecuteUsesUniqueTempDirAndCleansIt(monkeypatch):
    createdDirs = []
    realMkdtemp = tempfile.mkdtemp

    def recordingMkdtemp(*args, **kwargs):
        d = realMkdtemp(*args, **kwargs)
        createdDirs.append(d)
        return d

    monkeypatch.setattr(
        restricted_token, "tempfile",
        SimpleNamespace(gettempdir=tempfile.gettempdir, mkdtemp=recordingMkdtemp),
    )
    result = RestrictedTokenSandbox().execute("cmd /c echo temp-check", timeout=15)
    assert result["success"] is True, result["error"]
    assert len(createdDirs) >= 1, "未使用 tempfile.mkdtemp 唯一临时目录"
    assert all(not Path(d).exists() for d in createdDirs), "临时目录执行后未清理"


def testConcurrentExecutionsWithSameTimestampDoNotCollide(monkeypatch):
    fixedClock = SimpleNamespace(time=lambda: 1700000000.0)
    monkeypatch.setattr(restricted_token, "time", fixedClock)
    sandbox = RestrictedTokenSandbox()
    barrier = threading.Barrier(2)
    results = {}

    def run(index: int):
        barrier.wait(timeout=5)
        results[index] = sandbox.execute(f"cmd /c echo thread-{index}", timeout=20)

    threads = [threading.Thread(target=run, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    for i in range(2):
        assert results[i]["success"] is True, results[i]
        assert f"thread-{i}" in results[i]["output"], f"并发输出串台: {results[i]}"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
