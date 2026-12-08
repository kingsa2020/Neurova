# -*- coding: utf-8 -*-
"""start.py 首次启动自动补全与快速退出取证（2026-12-09 闪退事故回归）。

事故：主仓 ``.venv`` 被清空后，``python start.py`` 只打印三行「项目虚拟环境
缺失」就以 Exit 1 退出。该路径位于 ``_mirror_console_log()`` 之前，
``logs/launcher.log`` 全无记录，控制台一关现场不可归案。

契约：
1. venv 缺失/损坏 → 自动执行 ``install.py``（只补 venv 与 Python 依赖，
   不拉模型/前端/浏览器）→ 成功后重执行到项目解释器；
2. 自动补全失败 → 诚实 Exit 1，原因写入 ``logs/launcher.log``；
3. venv 正常 → 不得误触发安装；
4. 依赖缺失 → 按 MANIFEST 选中的锁安装，装后必须复探，失败如实返回 False；
5. 依赖探针清单取 MANIFEST 单源（与 install.py 同一份）。
"""
from __future__ import annotations

import json

import pytest


@pytest.fixture
def start_mod():
    import start

    return start


class TestVenvAutoRepair:
    def testMissingVenvRunsInstallerThenHandsOff(self, start_mod, tmp_path, monkeypatch):
        venv_python = tmp_path / ".venv" / "Scripts" / "python.exe"
        monkeypatch.setattr(start_mod, "ROOT_DIR", tmp_path)
        monkeypatch.setattr(start_mod, "VENV_DIR", tmp_path / ".venv")
        monkeypatch.setattr(start_mod, "get_venv_python", lambda: venv_python)
        monkeypatch.setattr(start_mod.sys, "executable", str(tmp_path / "system-python.exe"))
        monkeypatch.setattr(start_mod.sys, "argv", ["start.py", "--check"])
        monkeypatch.setattr(start_mod.sys, "platform", "linux")
        monkeypatch.setattr(start_mod.os.environ, "copy", lambda: {"PROBE": "1"})
        events = []

        def fakeProbe(path):
            events.append("probe")
            return venv_python.exists()

        def fakeInstaller(reason):
            events.append(("install", reason))
            venv_python.parent.mkdir(parents=True, exist_ok=True)
            venv_python.write_text("", encoding="utf-8")
            return True

        monkeypatch.setattr(start_mod, "_probeVenvInterpreter", fakeProbe)
        monkeypatch.setattr(start_mod, "_runProjectInstaller", fakeInstaller)
        monkeypatch.setattr(
            start_mod.os, "execve",
            lambda *args: events.append(("execve", args)),
        )

        start_mod._ensureProjectInterpreter()

        assert events[0] == "probe"
        assert any(isinstance(e, tuple) and e[0] == "install" for e in events), (
            f"venv 缺失未触发 install.py 自动补全: {events}"
        )
        execCalls = [e for e in events if isinstance(e, tuple) and e[0] == "execve"]
        assert len(execCalls) == 1, f"补全后未重执行到项目解释器: {events}"
        assert execCalls[0][1][0] == str(venv_python)
        log = (tmp_path / "logs" / "launcher.log").read_text(encoding="utf-8")
        assert "虚拟环境" in log, f"自动补全过程未落 launcher.log: {log!r}"

    def testInstallerInvocationAndLog(self, start_mod, tmp_path, monkeypatch):
        """真 install.py 调用形态：项目脚本 + 跳过可选资产 + 结果落盘。"""
        (tmp_path / "install.py").write_text("", encoding="utf-8")
        monkeypatch.setattr(start_mod, "ROOT_DIR", tmp_path)
        calls = []

        def fakeRun(cmd, **kwargs):
            calls.append((cmd, kwargs))
            return type("Result", (), {"returncode": 0})()

        monkeypatch.setattr(start_mod.subprocess, "run", fakeRun)

        assert start_mod._runProjectInstaller("项目虚拟环境缺失或不完整") is True
        argv = [str(part) for part in calls[0][0]]
        assert argv[1].endswith("install.py"), f"未执行项目 install.py: {argv}"
        assert "--skip-models" in argv and "--skip-frontend" in argv, (
            f"启动修复不得触发模型/前端下载: {argv}"
        )
        log = (tmp_path / "logs" / "launcher.log").read_text(encoding="utf-8")
        assert "install.py" in log and "退出码: 0" in log

    def testInstallerFailureExitsOneAndLogs(self, start_mod, tmp_path, monkeypatch):
        venv_python = tmp_path / ".venv" / "Scripts" / "python.exe"
        monkeypatch.setattr(start_mod, "ROOT_DIR", tmp_path)
        monkeypatch.setattr(start_mod, "VENV_DIR", tmp_path / ".venv")
        monkeypatch.setattr(start_mod, "get_venv_python", lambda: venv_python)
        monkeypatch.setattr(start_mod.sys, "executable", str(tmp_path / "system-python.exe"))
        monkeypatch.setattr(start_mod.sys, "platform", "linux")
        monkeypatch.setattr(start_mod, "_probeVenvInterpreter", lambda _path: False)
        monkeypatch.setattr(start_mod, "_runProjectInstaller", lambda _reason: False)
        monkeypatch.setattr(
            start_mod.os, "execve",
            lambda *args: pytest.fail("补全失败时不得重执行"),
        )

        with pytest.raises(SystemExit) as excInfo:
            start_mod._ensureProjectInterpreter()

        assert excInfo.value.code == 1
        log = (tmp_path / "logs" / "launcher.log").read_text(encoding="utf-8")
        assert "自动补全失败" in log, f"补全失败未落 launcher.log: {log!r}"

    def testHealthyVenvSkipsInstaller(self, start_mod, tmp_path, monkeypatch):
        venv_python = tmp_path / ".venv" / "Scripts" / "python.exe"
        venv_python.parent.mkdir(parents=True)
        venv_python.write_text("", encoding="utf-8")
        monkeypatch.setattr(start_mod, "ROOT_DIR", tmp_path)
        monkeypatch.setattr(start_mod, "VENV_DIR", tmp_path / ".venv")
        monkeypatch.setattr(start_mod, "get_venv_python", lambda: venv_python)
        monkeypatch.setattr(start_mod.sys, "executable", str(tmp_path / "system-python.exe"))
        monkeypatch.setattr(start_mod.sys, "argv", ["start.py", "--check"])
        monkeypatch.setattr(start_mod.sys, "platform", "linux")
        monkeypatch.setattr(start_mod.os.environ, "copy", lambda: {"PROBE": "1"})
        monkeypatch.setattr(start_mod, "_probeVenvInterpreter", lambda _path: True)
        monkeypatch.setattr(
            start_mod, "_runProjectInstaller",
            lambda _reason: pytest.fail("venv 正常时不得误触发 install.py"),
        )
        execCalls = []
        monkeypatch.setattr(start_mod.os, "execve", lambda *args: execCalls.append(args))

        start_mod._ensureProjectInterpreter()

        assert execCalls and execCalls[0][0] == str(venv_python)

    def testBrokenNonEmptyVenvIsQuarantinedBeforeRepair(self, start_mod, tmp_path, monkeypatch):
        venv_dir = tmp_path / ".venv"
        stale = venv_dir / "lib" / "stale.txt"
        stale.parent.mkdir(parents=True)
        stale.write_text("old", encoding="utf-8")
        venv_python = venv_dir / "Scripts" / "python.exe"
        monkeypatch.setattr(start_mod, "ROOT_DIR", tmp_path)
        monkeypatch.setattr(start_mod, "VENV_DIR", venv_dir)
        monkeypatch.setattr(start_mod, "get_venv_python", lambda: venv_python)
        monkeypatch.setattr(start_mod.sys, "executable", str(tmp_path / "system-python.exe"))
        monkeypatch.setattr(start_mod.sys, "argv", ["start.py", "--check"])
        monkeypatch.setattr(start_mod.sys, "platform", "linux")
        monkeypatch.setattr(start_mod.os.environ, "copy", lambda: {"PROBE": "1"})
        monkeypatch.setattr(
            start_mod, "_probeVenvInterpreter",
            lambda path: venv_python.exists(),
        )

        def fakeInstaller(_reason):
            venv_python.parent.mkdir(parents=True)
            venv_python.write_text("", encoding="utf-8")
            return True

        monkeypatch.setattr(start_mod, "_runProjectInstaller", fakeInstaller)
        monkeypatch.setattr(start_mod.os, "execve", lambda *args: None)

        start_mod._ensureProjectInterpreter()

        backups = list(tmp_path.glob(".venv.broken-*"))
        assert len(backups) == 1, f"损坏 venv 未改名保留现场: {backups}"
        assert (backups[0] / "lib" / "stale.txt").exists()

    def testQuarantineOnlyTouchesInterpretersInsideVenvDir(self, start_mod, tmp_path, monkeypatch):
        """安全闸：探测解释器不在 VENV_DIR 下时不得改名 .venv。

        实证：测试替换 get_venv_python 指向临时路径、而 VENV_DIR 仍是真实
        主仓时，无条件改名会把正在使用的 .venv 挪走（2026-12-09 实发）。
        """
        project_venv = tmp_path / "project-venv"
        (project_venv / "lib").mkdir(parents=True)
        (project_venv / "lib" / "keep.txt").write_text("keep", encoding="utf-8")
        monkeypatch.setattr(start_mod, "ROOT_DIR", tmp_path)
        monkeypatch.setattr(start_mod, "VENV_DIR", project_venv)

        start_mod._quarantineBrokenVenv(tmp_path / "elsewhere" / "python.exe")

        assert project_venv.exists() and (project_venv / "lib" / "keep.txt").exists()
        assert not list(tmp_path.glob("project-venv.broken-*"))
        log = (tmp_path / "logs" / "launcher.log").read_text(encoding="utf-8")
        assert "跳过改名" in log


class TestFlashExitForensics:
    def testMissingVenvErrorLandsInLauncherLog(self, start_mod, tmp_path, monkeypatch):
        monkeypatch.setattr(start_mod, "ROOT_DIR", tmp_path)
        monkeypatch.setattr(
            start_mod, "get_venv_python",
            lambda: tmp_path / ".venv" / "Scripts" / "python.exe",
        )

        with pytest.raises(SystemExit) as excInfo:
            start_mod._get_backend_python()

        assert excInfo.value.code == 1
        log = (tmp_path / "logs" / "launcher.log").read_text(encoding="utf-8")
        assert "项目虚拟环境缺失" in log, (
            f"venv 缺失的快速退出路径未落 launcher.log: {log!r}"
        )


class TestDepsAutoRepair:
    @staticmethod
    def _sandbox(start_mod, tmp_path, monkeypatch):
        (tmp_path / "models").mkdir()
        (tmp_path / "models" / "MANIFEST.json").write_text(
            json.dumps({
                "runtime": {
                    "pip": {
                        "requirements": "compiled.lock",
                        "probe": ["fastapi", "jwt"],
                    }
                }
            }),
            encoding="utf-8",
        )
        lock = tmp_path / "compiled.lock"
        lock.write_text("fastapi==0.0.0\n", encoding="utf-8")
        monkeypatch.setattr(start_mod, "ROOT_DIR", tmp_path)
        monkeypatch.setattr(start_mod, "_get_backend_python", lambda: ["fake-python"])
        return lock

    def testReProbesAfterInstallAndLogsSuccess(self, start_mod, tmp_path, monkeypatch):
        lock = self._sandbox(start_mod, tmp_path, monkeypatch)
        results = [1, 0, 0]  # 探针失败 → 安装成功 → 复探通过
        commands = []

        def fakeRun(cmd, **kwargs):
            commands.append(cmd)
            return type("Result", (), {"returncode": results.pop(0)})()

        monkeypatch.setattr(start_mod.subprocess, "run", fakeRun)

        assert start_mod.check_python_deps() is True
        assert len(commands) == 3, f"缺少装后复探: {commands}"
        assert "import fastapi, jwt" in " ".join(map(str, commands[0])), (
            f"探针清单未取 MANIFEST 单源: {commands[0]}"
        )
        assert commands[1][-2:] == ["-r", str(lock)], (
            f"未按 MANIFEST 选中的锁安装: {commands[1]}"
        )
        log = (tmp_path / "logs" / "launcher.log").read_text(encoding="utf-8")
        assert "依赖安装完成" in log, f"依赖补全未落 launcher.log: {log!r}"

    def testReturnsFalseWhenProbeStillFails(self, start_mod, tmp_path, monkeypatch):
        self._sandbox(start_mod, tmp_path, monkeypatch)
        results = [1, 0, 1]  # 装完复探仍失败
        commands = []

        def fakeRun(cmd, **kwargs):
            commands.append(cmd)
            return type("Result", (), {"returncode": results.pop(0)})()

        monkeypatch.setattr(start_mod.subprocess, "run", fakeRun)

        assert start_mod.check_python_deps() is False, "装后仍缺依赖必须如实返回 False"
        log = (tmp_path / "logs" / "launcher.log").read_text(encoding="utf-8")
        assert "仍失败" in log
