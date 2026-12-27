# -*- coding: utf-8 -*-
"""computer_shell 语义环境：工作区 cwd / 项目 venv PATH / 本地打开器。

事故出处（2026-12-14 面板）：agent 以为 shell 在 agent 工作区里跑（实际是后端
cwd），于是 `python intl-news\\fetch.py` 找不到文件；PATH 里的 `python` 是系统
解释器（缺 feedparser）；`explorer` 成功也返回 1，按 returncode 判成败必误报。

本文件钉住语义修复：
1. computer_shell 缺省 cwd = agent 工作区；相对 workdir 锚定工作区；
2. shell PATH 前置项目 .venv（python/pip 用项目环境）；
3. explorer/start 打开本地文件/URL 走系统打开 API，不再用 shell 退出码判成败；
4. exec_command 缺省 workdir 与其 schema 声明一致（工作区根）。
"""

import os
from types import SimpleNamespace

import pytest

from neurova.tool_layers.computer_tools import ComputerToolsMixin


class _FakeShellManager:
    def __init__(self, raw=None):
        self.raw = raw or {"returncode": 0, "stdout": "", "stderr": ""}
        self.calls = []

    async def shell(self, command, timeout=30, cwd=None, env=None):
        self.calls.append(
            {"command": command, "timeout": timeout, "cwd": cwd, "env": env}
        )
        return dict(self.raw)


class _FakeSessionManager:
    def __init__(self):
        self.kwargs = []

    async def start_session(self, command, **kwargs):
        self.kwargs.append({"command": command, **kwargs})
        return {"status": "completed", "exit_code": 0, "output": "ok"}


def _dummy(workspace: str):
    dummy = object.__new__(ComputerToolsMixin)
    dummy._agent = SimpleNamespace(
        workspace_path=workspace, current_session_id=None
    )
    dummy._agent_identity = lambda: ("u1", "a1")  # type: ignore[attr-defined]

    async def _emit(tool_name, params, result, **kwargs):
        return None

    dummy._emit_computer_event = _emit  # type: ignore[attr-defined]
    return dummy


def _patchManager(monkeypatch, fake):
    import neurova.computer_use as computerUse

    monkeypatch.setattr(computerUse, "get_computer_use_manager", lambda: fake)


class TestShellWorkdirAndPath:
    @pytest.mark.asyncio
    async def test_defaultWorkdirIsAgentWorkspace(self, monkeypatch, tmp_path):
        fake = _FakeShellManager()
        _patchManager(monkeypatch, fake)
        dummy = _dummy(str(tmp_path))

        result = await dummy._execute_computer_shell({"command": "echo hi"})

        assert result["success"] is True
        assert fake.calls[0]["cwd"] == str(tmp_path)

    @pytest.mark.asyncio
    async def test_relativeWorkdirAnchorsWorkspace(self, monkeypatch, tmp_path):
        fake = _FakeShellManager()
        _patchManager(monkeypatch, fake)
        dummy = _dummy(str(tmp_path))

        await dummy._execute_computer_shell(
            {"command": "echo hi", "workdir": "sub/dir"}
        )

        assert fake.calls[0]["cwd"] == os.path.join(str(tmp_path), "sub/dir")

    @pytest.mark.asyncio
    async def test_shellPathIsPrependedWithProjectVenv(self, monkeypatch, tmp_path):
        fake = _FakeShellManager()
        _patchManager(monkeypatch, fake)
        dummy = _dummy(str(tmp_path))

        await dummy._execute_computer_shell({"command": "python -V"})

        env = fake.calls[0]["env"]
        assert isinstance(env, dict)
        pathKey = next(key for key in env if key.upper() == "PATH")
        first = env[pathKey].split(os.pathsep)[0]
        assert first.endswith("Scripts") or first.endswith("bin"), first

    def test_nonDirectoryWorkspaceFallsBackWithoutInvalidCwd(self, tmp_path):
        """workspace_path 不是真实目录（mock/已删目录）→ 不得把它当 cwd 传给子进程。"""
        from neurova.execution_engine.shell_environment import resolveShellWorkdir

        bogus = str(tmp_path / "does-not-exist")
        assert resolveShellWorkdir(bogus, None) is None
        assert resolveShellWorkdir(bogus, "sub") == "sub"
        assert resolveShellWorkdir(bogus, str(tmp_path)) == str(tmp_path)

    @pytest.mark.asyncio
    async def test_execCommandDefaultsToWorkspaceAndVenvPath(
        self, monkeypatch, tmp_path
    ):
        from neurova.execution_engine import shell_sessions as sessionsModule

        fake = _FakeSessionManager()
        monkeypatch.setattr(
            sessionsModule, "get_shell_session_manager", lambda: fake
        )
        dummy = _dummy(str(tmp_path))

        await dummy._execute_exec_command({"command": "echo hi"})

        call = fake.kwargs[0]
        assert call["workdir"] == str(tmp_path)
        env = call["env"]
        pathKey = next(key for key in env if key.upper() == "PATH")
        first = env[pathKey].split(os.pathsep)[0]
        assert first.endswith("Scripts") or first.endswith("bin"), first


class TestLocalLauncher:
    def test_explorerLocalFileIsIntercepted(self, tmp_path):
        if os.name != "nt":
            pytest.skip("explorer/start 是 Windows 命令")
        from neurova.computer_use.local_launcher import parseLocalLaunchCommand

        target = tmp_path / "report file.html"
        target.write_text("<html></html>", encoding="utf-8")

        assert parseLocalLaunchCommand(f'explorer "{target}"') == str(target)
        assert parseLocalLaunchCommand(f'start "" "{target}"') == str(target)
        assert (
            parseLocalLaunchCommand(f'explorer "{target}" && echo x') is None
        )
        assert parseLocalLaunchCommand("explorer /select,foo") is None

    def test_explorerMissingFileIsNotIntercepted(self, tmp_path):
        if os.name != "nt":
            pytest.skip("explorer/start 是 Windows 命令")
        from neurova.computer_use.local_launcher import parseLocalLaunchCommand

        assert parseLocalLaunchCommand('explorer "Z:/definitely/missing.html"') is None

    def test_openLocalTargetUsesSystemApiAndReportsHonestly(self, monkeypatch):
        if os.name != "nt":
            pytest.skip("os.startfile 仅 Windows")
        from neurova.computer_use import local_launcher

        calls = []
        monkeypatch.setattr(os, "startfile", lambda target: calls.append(target), raising=False)
        outcome = local_launcher.openLocalTarget(r"C:\tmp\a.html")
        assert outcome["success"] is True
        assert calls == [r"C:\tmp\a.html"]

        def _boom(target):
            raise OSError("no handler")

        monkeypatch.setattr(os, "startfile", _boom, raising=False)
        outcome = local_launcher.openLocalTarget(r"C:\tmp\a.html")
        assert outcome["success"] is False
        assert "no handler" in outcome["error"]

    @pytest.mark.asyncio
    async def test_explorerCommandBypassesShellExitCode(self, monkeypatch, tmp_path):
        from neurova.computer_use import local_launcher

        fake = _FakeShellManager()
        _patchManager(monkeypatch, fake)
        target = tmp_path / "report.html"
        target.write_text("<html></html>", encoding="utf-8")
        monkeypatch.setattr(
            local_launcher, "openLocalTarget", lambda path: {"success": True, "opened": path}
        )
        dummy = _dummy(str(tmp_path))

        result = await dummy._execute_computer_shell(
            {"command": f'explorer "{target}"'}
        )

        assert result["success"] is True
        assert result.get("launcher") == "open_local_target"
        assert fake.calls == []


def test_schemaAdvertisesWorkdir():
    from neurova.builtin_tools import _BUILTIN_SCHEMAS
    from neurova.tool_layers.computer_tools import _COMPUTER_TOOL_PARAM_KEYS

    properties = _BUILTIN_SCHEMAS["computer_shell"]["parameters"]["properties"]
    assert "workdir" in properties
    assert "workdir" in _COMPUTER_TOOL_PARAM_KEYS["computer_shell"]
