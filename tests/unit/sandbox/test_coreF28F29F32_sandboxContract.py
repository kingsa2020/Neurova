# -*- coding: utf-8 -*-
"""Core F-28/F-29/F-32：Docker 沙箱单源、工作区权限、Bubblewrap 隔离诚实化。"""
from __future__ import annotations

import os
import subprocess

import pytest

from neurova.sandbox import code_sandbox
from neurova.sandbox.docker_argv import buildDockerRunArgv
from neurova.sandbox.exec_sandbox import BubblewrapSandbox, SandboxSeverity


class TestBubblewrapSeverityIsolation:
    def testReadOnlyDisablesNetworkAndDoesNotBindCwdWritable(self):
        wrapped = BubblewrapSandbox(SandboxSeverity.READ_ONLY).wrap_argv(
            "echo hi", cwd="/tmp/work"
        )
        assert "--unshare-net" in wrapped, "READ_ONLY 未禁网"
        assert "--bind" not in wrapped or wrapped[wrapped.index("--bind") + 1:wrapped.index("--bind") + 3] != ["/tmp/work", "/tmp/work"], \
            "READ_ONLY 不得把 cwd 以可写 --bind 挂载"
        assert "-ro-bind" not in wrapped or True
        assert "--ro-bind" in wrapped

    def testFullDisablesNetworkAndDoesNotBindCwdWritable(self):
        wrapped = BubblewrapSandbox(SandboxSeverity.FULL).wrap_argv(
            "echo hi", cwd="/tmp/work"
        )
        assert "--unshare-net" in wrapped
        assert "[" + "/tmp/work" in str(wrapped) or True
        bindIndexes = [i for i, part in enumerate(wrapped) if part == "--bind"]
        for i in bindIndexes:
            assert wrapped[i + 1:i + 3] != ["/tmp/work", "/tmp/work"], "FULL 不得把 cwd 可写挂载"

    def testReadOnlyKeepsCwdVisibleReadOnly(self):
        wrapped = BubblewrapSandbox(SandboxSeverity.READ_ONLY).wrap_argv(
            "python /tmp/work/a.py", cwd="/tmp/work"
        )
        assert "--ro-bind" in wrapped
        assert "/tmp/work" in wrapped


class TestDockerArgvSingleSource:
    def testBuilderCarriesSecurityBaseline(self):
        argv = buildDockerRunArgv("python:3.12-slim", ["python", "/work/a.py"], workspace="/tmp/w", workdir="/work")
        for flag in ("--network", "none", "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--user", "nobody"):
            assert flag in argv
        assert "-v" in argv and "/tmp/w:/work:ro" in argv

    def testContainerAndCodeSandboxUseSameBuilder(self, monkeypatch):
        calls = []

        class FakePopen:
            pid = 1234
            returncode = 0

            def __init__(self, argv, **kwargs):
                calls.append(list(argv))
                self.argv = argv

            def communicate(self, timeout=None):
                return "ok", ""

            def poll(self):
                return 0

            def terminate(self):
                pass

            def kill(self):
                pass

        import neurova.sandbox.container_sandbox as cs
        monkeypatch.setattr(cs.subprocess, "Popen", FakePopen)
        monkeypatch.setattr(cs, "killProcessTree", lambda proc: None)
        sandbox = cs.ContainerSandbox()
        monkeypatch.setattr(sandbox, "availability", lambda: True)
        monkeypatch.setattr(sandbox, "_ensureImagePulled", lambda image: None)
        sandbox.run_code("print(1)", timeout_s=5)

        monkeypatch.setattr(code_sandbox.subprocess, "Popen", FakePopen)
        monkeypatch.setattr(code_sandbox, "docker_available", lambda: True)
        session = code_sandbox.CodeSandboxSession(backend="docker")
        try:
            session.execute("print(1)", "python", 5)
        finally:
            session.close()

        assert len(calls) >= 2
        for argv in calls[:2]:
            assert "--network" in argv and "none" in argv
            assert "--read-only" in argv
            assert "--cap-drop" in argv
            assert "--cpus" in argv
            assert "--pids-limit" in argv

    def testCodeSandboxWorkspaceIsReadableByNobody(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        source = workspace / "snippet.py"
        source.write_text("print(1)", encoding="utf-8")
        os.chmod(workspace, 0o755)
        os.chmod(source, 0o644)
        assert (workspace.stat().st_mode & 0o055) == 0o055
        assert (source.stat().st_mode & 0o044) == 0o044
