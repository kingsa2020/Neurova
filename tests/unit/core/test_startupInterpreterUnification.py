# -*- coding: utf-8 -*-
"""启动环境与解释器口径统一守卫（AGENTS.md §0：解释器只用项目 .venv）。

背景：start.py 已有项目解释器重执行与自愈，但同一条纪律在入口之间并不齐：
- start.py 的重执行发生在 .env 加载与 scripts.* 导入之后；
- start_server.py / cli.py 直接以宿主 Python 启动时不会切到 .venv；
- start.sh 只找 .venv/bin/python（Windows Git Bash 下找不到 Scripts/python.exe）；
- start.bat / restart.bat 只看文件存在，损坏的 venv 会把自愈路径挡死；
- install.py 完成提示、运行时提示与文档仍散布裸 `python ...` 口径。

判据：
1. 项目 .venv 路径/探测/重执行判据只有一处定义（neurova.core.server_bootstrap）；
2. start.py 在 .env 加载与 scripts.config 导入之前完成解释器交接；
3. start_server.py / cli.py / setup_computer_use.py 在 .venv 可用时交接，
   无 .venv（容器/桌面运行时）则留在当前解释器；
4. start.bat / restart.bat / start.sh 的解释器探测为同一口径（可运行且 >= 3.10）；
5. 用户可见提示与文档指向项目 .venv 解释器。
"""
from __future__ import annotations

import ast
import importlib.util
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT))


def _ast(relative: str) -> ast.Module:
    return ast.parse((REPO_ROOT / relative).read_text(encoding="utf-8"))


def _firstMainGuard(tree: ast.Module):
    for node in tree.body:
        if isinstance(node, ast.If) and ast.unparse(node.test) == "__name__ == '__main__'":
            return node
    return None


def _callName(stmt: ast.AST) -> "str | None":
    if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
        func = stmt.value.func
        if isinstance(func, ast.Name):
            return func.id
        if isinstance(func, ast.Attribute):
            return func.attr
    return None


def _guardCalls(guard: ast.If, name: str) -> bool:
    return any(_callName(stmt) == name for stmt in guard.body)


def _callLine(tree: ast.Module, name: str) -> "int | None":
    lines = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == name
    ]
    return min(lines) if lines else None


def _importLine(tree: ast.Module, module: str) -> "int | None":
    lines = [
        node.lineno
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and node.module == module
    ]
    return min(lines) if lines else None


def _loadInstallModule():
    spec = importlib.util.spec_from_file_location(
        "neurova_install_entry_for_startup_unification", REPO_ROOT / "install.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _venvPython(root: Path) -> Path:
    if sys.platform == "win32":
        return root / ".venv" / "Scripts" / "python.exe"
    return root / ".venv" / "bin" / "python"


class TestInterpreterSingleSource:
    def testServerBootstrapOwnsVenvPathsAndHandoff(self):
        from neurova.core import server_bootstrap as sb

        for name in (
            "projectVenvDir",
            "projectVenvPython",
            "projectVenvPip",
            "isSameInterpreter",
            "probeProjectInterpreter",
            "reexecIntoProjectInterpreter",
            "ensureProjectInterpreter",
        ):
            assert callable(getattr(sb, name, None)), (
                f"neurova.core.server_bootstrap 缺少解释器单源入口 {name}"
            )
        assert sb.projectVenvDir(REPO_ROOT) == REPO_ROOT / ".venv"
        venv = REPO_ROOT / ".venv"
        assert sb.projectVenvPython(venv) == _venvPython(REPO_ROOT)
        pipName = "pip.exe" if sys.platform == "win32" else "pip"
        assert sb.projectVenvPip(venv) == venv / ("Scripts" if sys.platform == "win32" else "bin") / pipName

    def testScriptsConfigDelegatesToSharedPaths(self):
        import scripts.config as cfg
        from neurova.core import server_bootstrap as sb

        assert cfg.get_venv_python() == sb.projectVenvPython(cfg.VENV_DIR)
        assert cfg.get_venv_pip() == sb.projectVenvPip(cfg.VENV_DIR)


class TestLenientHandoff:
    def testHandsOffWhenVenvAvailable(self, tmp_path, monkeypatch):
        from neurova.core import server_bootstrap as sb

        venv_python = _venvPython(tmp_path)
        venv_python.parent.mkdir(parents=True)
        venv_python.write_text("", encoding="utf-8")
        calls = []
        monkeypatch.setattr(sb.sys, "executable", str(tmp_path / "system-python.exe"))
        monkeypatch.setattr(sb, "probeProjectInterpreter", lambda *a, **k: True)
        monkeypatch.setattr(sb, "reexecIntoProjectInterpreter", lambda *a: calls.append(a))

        script = str(tmp_path / "start_server.py")
        handedOff = sb.ensureProjectInterpreter(script, ["--host", "127.0.0.1"], root=tmp_path)

        assert handedOff is True
        assert calls == [(venv_python, script, ["--host", "127.0.0.1"])]

    def testStaysOnCurrentInterpreterWithoutVenv(self, tmp_path, monkeypatch):
        from neurova.core import server_bootstrap as sb

        monkeypatch.setattr(sb.sys, "executable", str(tmp_path / "system-python.exe"))
        monkeypatch.setattr(
            sb,
            "reexecIntoProjectInterpreter",
            lambda *a: pytest.fail("没有 .venv 时不得交接（容器/桌面运行时没有 .venv）"),
        )

        assert sb.ensureProjectInterpreter(str(tmp_path / "start_server.py"), root=tmp_path) is False

    def testSkipsProbeWhenAlreadyProjectInterpreter(self, tmp_path, monkeypatch):
        from neurova.core import server_bootstrap as sb

        venv_python = _venvPython(tmp_path)
        venv_python.parent.mkdir(parents=True)
        venv_python.write_text("", encoding="utf-8")
        monkeypatch.setattr(sb.sys, "executable", str(venv_python))
        monkeypatch.setattr(
            sb,
            "probeProjectInterpreter",
            lambda *a, **k: pytest.fail("已处于项目解释器时不应再探测 .venv"),
        )

        assert sb.ensureProjectInterpreter(str(tmp_path / "start_server.py"), root=tmp_path) is False

    def testProbeFailureLeavesCurrentInterpreter(self, tmp_path, monkeypatch):
        from neurova.core import server_bootstrap as sb

        venv_python = _venvPython(tmp_path)
        venv_python.parent.mkdir(parents=True)
        venv_python.write_text("", encoding="utf-8")
        monkeypatch.setattr(sb.sys, "executable", str(tmp_path / "system-python.exe"))
        monkeypatch.setattr(sb, "probeProjectInterpreter", lambda *a, **k: False)
        monkeypatch.setattr(
            sb,
            "reexecIntoProjectInterpreter",
            lambda *a: pytest.fail("不可用的 .venv 不得交接"),
        )

        assert sb.ensureProjectInterpreter(str(tmp_path / "start_server.py"), root=tmp_path) is False


class TestEntryBootstrapOrder:
    def testStartPyHandsOffBeforeDotEnvLoadAndScriptsConfigImport(self):
        tree = _ast("start.py")
        guard = _firstMainGuard(tree)
        assert guard is not None, "start.py 缺少主入口解释器交接块"
        assert _callName(guard.body[0]) == "_ensureProjectInterpreter", (
            "start.py 主入口交接块第一条必须是 _ensureProjectInterpreter()"
        )
        env_line = _callLine(tree, "loadEnvFile")
        assert env_line is not None, "start.py 未调用 loadEnvFile"
        assert guard.lineno < env_line, (
            "start.py 的解释器交接晚于 .env 加载：宿主 Python 缺 python-dotenv 时"
            ".env 首轮不生效，且导入阶段就可能先炸"
        )
        scripts_config_line = _importLine(tree, "scripts.config")
        assert scripts_config_line is not None, "start.py 缺少 scripts.config 导入"
        assert guard.lineno < scripts_config_line, (
            "start.py 的解释器交接晚于 scripts.config 导入——BACKEND_PORT 等常量会先在宿主解释器求值"
        )

    def testStartBootstrapSkipsProbeWhenAlreadyProjectInterpreter(self, tmp_path, monkeypatch):
        import start

        venv_python = _venvPython(tmp_path)
        venv_python.parent.mkdir(parents=True)
        venv_python.write_text("", encoding="utf-8")
        monkeypatch.setattr(start.sys, "executable", str(venv_python))
        monkeypatch.setattr(start, "get_venv_python", lambda: venv_python)
        monkeypatch.setattr(
            start,
            "_probeVenvInterpreter",
            lambda _path: pytest.fail("已在项目 .venv 中运行时不应再起子进程探测"),
        )

        start._ensureProjectInterpreter()

    def testStartServerHandsOffAtModuleEntryBeforeEnvLoad(self):
        tree = _ast("start_server.py")
        guard = _firstMainGuard(tree)
        assert guard is not None, "start_server.py 缺少主入口解释器交接块"
        assert _guardCalls(guard, "ensureProjectInterpreter"), (
            "start_server.py 主入口块未调用 ensureProjectInterpreter"
        )
        env_line = _callLine(tree, "loadEnvFile")
        assert env_line is not None
        assert guard.lineno < env_line, (
            "start_server.py 的解释器交接晚于 .env 加载——宿主解释器下会先按错误环境装配"
        )
        config_line = _importLine(tree, "neurova.core.config")
        assert config_line is not None and guard.lineno < config_line, (
            "start_server.py 的解释器交接晚于项目模块导入"
        )

    def testCliHandsOffBeforeThirdPartyImports(self):
        tree = _ast("cli.py")
        guard = _firstMainGuard(tree)
        assert guard is not None, "cli.py 缺少主入口解释器交接块"
        assert _guardCalls(guard, "ensureProjectInterpreter"), (
            "cli.py 主入口块未调用 ensureProjectInterpreter"
        )
        httpxLine = min(
            node.lineno
            for node in tree.body
            if isinstance(node, ast.Import) and any(alias.name == "httpx" for alias in node.names)
        )
        assert guard.lineno < httpxLine, (
            "cli.py 的解释器交接晚于 httpx/rich 导入——宿主 Python 缺依赖时会在交接前 ImportError"
        )

    def testSetupComputerUseHandsOffToProjectInterpreter(self):
        tree = _ast("scripts/setup_computer_use.py")
        guard = _firstMainGuard(tree)
        assert guard is not None, "setup_computer_use.py 缺少主入口块"
        assert _guardCalls(guard, "ensureProjectInterpreter"), (
            "setup_computer_use.py 主入口块未调用 ensureProjectInterpreter——"
            "宿主 Python 下会把包装进系统解释器而不是后端使用的 .venv"
        )


class TestLaunchScriptProbeUnification:
    def testBatchScriptsProbeVenvRunnabilityWithVersionFloor(self):
        for name in ("start.bat", "restart.bat"):
            text = (REPO_ROOT / name).read_text(encoding="utf-8")
            assert "sys.version_info >= (3, 10)" in text, (
                f"{name} 未探测 .venv 可运行且 >= 3.10"
            )
            assert 'set "PYTHON_EXE=python"' in text, f"{name} 缺少宿主 Python 兜底变量"
            assert r'set "PYTHON_EXE=.venv\Scripts\python.exe"' in text, (
                f"{name} 未收口到单一 PYTHON_EXE 变量"
            )
            assert "if not errorlevel 1" in text, f"{name} 未依据探测结果选择解释器"
            assert '"%PYTHON_EXE%" start.py' in text, f"{name} 未用 PYTHON_EXE 启动 start.py"

    def testStartShFindsWindowsAndPosixVenvWithUnifiedProbe(self):
        text = (REPO_ROOT / "start.sh").read_text(encoding="utf-8")
        assert ".venv/bin/python" in text, "start.sh 丢了 POSIX .venv 候选"
        assert ".venv/Scripts/python.exe" in text, (
            "start.sh 未包含 Windows venv 解释器候选——Git Bash 下 .venv/bin/python 不存在"
        )
        assert "sys.version_info >= (3, 10)" in text, "start.sh 未使用版本下限探测"
        assert "-ge 3" not in text, "start.sh 仍用 major/minor 分开比较（Python 4.0 会误判）"


class TestUserFacingWordingPointsToProjectVenv:
    def testInstallCompletionMessagesUseVenvInterpreter(self):
        mod = _loadInstallModule()
        for lang, table in mod.TRANSLATIONS.items():
            assert ".venv" in table["complete_win"], f"install.py[{lang}].complete_win 未指向项目 .venv"
            assert ".venv" in table["complete_linux"], f"install.py[{lang}].complete_linux 未指向项目 .venv"
            assert ".venv" in table["complete_help"], f"install.py[{lang}].complete_help 未指向项目 .venv"

    def testRuntimeHintsDoNotSayBarePython(self):
        cli_text = (REPO_ROOT / "cli.py").read_text(encoding="utf-8")
        assert "python start_server.py" not in cli_text, (
            "cli.py 仍提示裸 python start_server.py（宿主解释器会静默降级）"
        )
        assert "start.py --backend" in cli_text, "cli.py 提示未指向项目启动入口"
        health_text = (REPO_ROOT / "scripts" / "health_check.py").read_text(encoding="utf-8")
        assert "python start_server.py" not in health_text, (
            "health_check.py 仍提示裸 python start_server.py"
        )

    def testDocsShowProjectVenvLaunchCommands(self):
        for relative in ("README.md", "README_zh-CN.md", "CONTRIBUTING.md"):
            text = (REPO_ROOT / relative).read_text(encoding="utf-8")
            assert ".venv/bin/python start.py --backend" in text, (
                f"{relative} 未给出项目 .venv（POSIX）启动命令"
            )
            assert r".venv\Scripts\python.exe start.py --backend" in text, (
                f"{relative} 未给出项目 .venv（Windows）启动命令"
            )
        cli_doc = (REPO_ROOT / "docs" / "03-user-guide" / "cli_usage.md").read_text(encoding="utf-8")
        assert ".venv/bin/python cli.py" in cli_doc, "CLI 使用文档未给出项目 .venv 启动命令"
