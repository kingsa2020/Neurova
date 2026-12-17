# -*- coding: utf-8 -*-
"""C3 剩余命中点：沙箱环境白名单、插件清单路径约束、浏览器上传工作区边界。

根因（2026-12-17 全仓审计 C3 / F-04 / F-06 / F-07）：
- `code_sandbox._executeOnPlatform` 把完整 `os.environ` 交给不可信代码执行进程；
- `plugin_manager` 的 manifest `name` 直接拼进插件根路径、`entry_point` 直接拼进
  `spec_from_file_location`，可为绝对路径或含 `..` 越出插件根执行/删除；
- `browser_upload` 只检查文件存在，任意本地可读文件（含 `.jwt_secret`）都能上传。
"""

from __future__ import annotations

import io
import json
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from neurova.plugins import plugin_sources
from neurova.plugins.plugin_errors import PluginError
from neurova.plugins.plugin_manager import PluginManager
from neurova.plugins.plugin_route_mount import resolveMountedPath
from neurova.sandbox import code_sandbox


class _RecordingBackend:
    def __init__(self):
        self.calls = []

    def backend_name(self) -> str:
        return "wrapped-probe"

    def enforced(self) -> bool:
        return True

    def execute_argv(self, argv, timeout=30.0, cwd=None, env=None):
        self.calls.append({"argv": list(argv), "timeout": timeout, "cwd": cwd, "env": env})
        return {
            "sandbox": "wrapped-probe",
            "sandbox_enforced": True,
            "success": True,
            "output": "ok",
            "error": "",
            "return_code": 0,
        }


class TestCodeSandboxEnvAllowlist:
    def testPlatformEnvExcludesHostSecrets(self, monkeypatch):
        backend = _RecordingBackend()
        monkeypatch.setattr(code_sandbox, "docker_available", lambda: False)
        monkeypatch.setattr(code_sandbox, "get_exec_sandbox", lambda severity: backend)
        monkeypatch.setattr(code_sandbox, "_resolveExecutable", lambda language: sys.executable)
        monkeypatch.setenv("NEUROVA_LLM_API_KEY", "sk-live-secret")
        monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-secret")
        monkeypatch.setenv("JWT_SECRET", "jwt-secret-value")

        session = code_sandbox.CodeSandboxSession(backend="auto")
        try:
            session.execute("print(os.environ)", "python", 5)
        finally:
            session.close()

        assert len(backend.calls) == 1
        env = backend.calls[0]["env"]
        upperKeys = {str(k).upper() for k in env}
        for forbidden in ("NEUROVA_LLM_API_KEY", "OPENAI_API_KEY", "JWT_SECRET"):
            assert forbidden not in upperKeys, f"宿主敏感变量 {forbidden} 泄露给沙箱代码"
        assert "sk-live-secret" not in env.values()
        assert "sk-openai-secret" not in env.values()
        assert env.get("PYTHONIOENCODING") == "utf-8"
        assert "PATH" in upperKeys, "最小环境仍须保留 PATH 供子进程/解释器工作"


def _pluginZip(name: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr(
            "manifest.json",
            json.dumps({"name": name, "version": "1.0.0", "entry_point": "main.py"}),
        )
        archive.writestr("main.py", "VALUE = 1\n")
    return buf.getvalue()


def _writePlugin(root: Path, name: str, entry_point: str = "main.py") -> Path:
    pdir = root / name
    pdir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "name": name,
        "version": "1.0.0",
        "entry_point": entry_point,
        "permissions": {},
        "framework_surfaces": [],
    }
    (pdir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (pdir / "main.py").write_text("VALUE = 1\n", encoding="utf-8")
    return pdir


class TestPluginManifestPathConstraints:
    def testRemoteInstallRejectsTraversalNameBeforeMoving(self, tmp_path, monkeypatch):
        root = tmp_path / "plugins"
        root.mkdir()
        manager = PluginManager(str(root))
        payload = _pluginZip("../escaped_plugin")
        monkeypatch.setattr(
            plugin_sources,
            "fetchArchive",
            lambda rootDir, url: {
                "url": url,
                "host": "plugins.example.com",
                "bytes": payload,
                "size": len(payload),
                "fetched_at": 1.0,
            },
        )

        with pytest.raises(PluginError) as exc:
            manager.install_remote_plugin("https://plugins.example.com/x.zip")

        assert exc.value.reason == "invalid_name", f"穿越名应按 invalid_name 拒：{exc.value.reason}"
        assert not (tmp_path / "escaped_plugin").exists(), "穿越名不得被搬出插件根"
        assert not list(root.glob(".incoming_*"))

    def testInstallRejectsEntryPointOutsidePluginRoot(self, tmp_path):
        root = tmp_path / "plugins"
        root.mkdir()
        outside = tmp_path / "outside_entry.py"
        outside.write_text("VALUE = 1\n", encoding="utf-8")
        pdir = _writePlugin(root, "evil_entry", entry_point="../outside_entry.py")
        manager = PluginManager(str(root))

        with pytest.raises(PluginError) as exc:
            manager.install_plugin(pdir)

        assert exc.value.reason == "invalid_entry_point", f"越界入口应按 invalid_entry_point 拒：{exc.value.reason}"
        assert not manager.has_plugin("evil_entry")

    def testLoadRejectsTamperedEntryPointOutsideRoot(self, tmp_path):
        root = tmp_path / "plugins"
        root.mkdir()
        outside = tmp_path / "outside_entry.py"
        marker = tmp_path / "executed.mark"
        outside.write_text(
            f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\n",
            encoding="utf-8",
        )
        pdir = _writePlugin(root, "tampered")
        manager = PluginManager(str(root))
        record = manager.install_plugin(pdir)
        record.enabled = True
        record.entry_point = "../outside_entry.py"

        with pytest.raises(PluginError) as exc:
            manager.load_plugin("tampered")

        assert exc.value.reason == "invalid_entry_point"
        assert not marker.exists(), "越界入口脚本不得被执行"

    def testResolveMountedPathRejectsTraversalPluginId(self):
        with pytest.raises(PluginError) as exc:
            resolveMountedPath("../evil", "status")
        assert exc.value.reason == "path_out_of_namespace"


class _FakeBrowserManager:
    def __init__(self):
        self.calls = []

    async def browser_upload(self, role, paths, name=None, generation=None):
        self.calls.append((role, list(paths), name, generation))
        return {"success": True, "data": {"uploaded": [Path(p).name for p in paths]}}


@pytest.fixture()
def uploadExecutor(tmp_path, monkeypatch):
    from neurova.tool_executor import ToolExecutor

    ws = tmp_path / "workspace"
    ws.mkdir()
    inst = ToolExecutor.__new__(ToolExecutor)
    inst._agent = SimpleNamespace(workspace_path=str(ws), current_session_id=None)

    async def fake_emit(self, tool_name, params, result, screenshot_base64=None):
        return None

    monkeypatch.setattr(ToolExecutor, "_emit_computer_event", fake_emit)
    fake = _FakeBrowserManager()
    monkeypatch.setattr("neurova.computer_use.get_computer_use_manager", lambda: fake)
    return inst, fake, ws


class TestBrowserUploadWorkspaceBoundary:
    @pytest.mark.asyncio
    async def testUploadRejectsPathOutsideWorkspace(self, uploadExecutor, tmp_path):
        inst, fake, _ws = uploadExecutor
        outside = tmp_path / "outside.txt"
        outside.write_text("host-secret", encoding="utf-8")

        result = await inst._execute_browser_upload({"role": "file", "paths": [str(outside)]})

        assert result.get("success") is False
        assert "路径越界" in result.get("error", "")
        assert fake.calls == []

    @pytest.mark.asyncio
    async def testUploadRejectsProtectedSecretInsideWorkspace(self, uploadExecutor):
        inst, fake, ws = uploadExecutor
        secret = ws / ".env"
        secret.write_text("OPENAI_API_KEY=sk-secret", encoding="utf-8")

        result = await inst._execute_browser_upload({"role": "file", "paths": [str(secret)]})

        assert result.get("success") is False
        assert "敏感" in result.get("error", "")
        assert fake.calls == []

    @pytest.mark.asyncio
    async def testUploadResolvesRelativePathAgainstWorkspace(self, uploadExecutor):
        inst, fake, ws = uploadExecutor
        target = ws / "report.txt"
        target.write_text("data", encoding="utf-8")

        result = await inst._execute_browser_upload({"role": "file", "paths": ["report.txt"]})

        assert result.get("success") is True
        assert fake.calls and fake.calls[0][1] == [str(target.resolve())]

    @pytest.mark.asyncio
    async def testUploadAcceptsFileInsideWorkspace(self, uploadExecutor):
        inst, fake, ws = uploadExecutor
        target = ws / "ok.txt"
        target.write_text("data", encoding="utf-8")

        result = await inst._execute_browser_upload({"role": "file", "paths": [str(target)]})

        assert result.get("success") is True
        assert fake.calls and fake.calls[0][1] == [str(target.resolve())]
