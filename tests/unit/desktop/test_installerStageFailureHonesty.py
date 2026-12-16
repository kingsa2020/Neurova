# -*- coding: utf-8 -*-
"""A01-04：install.py 的 browser / ASR 引擎阶段失败必须返回 False（退出码携带事实）。"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_REPO = Path(__file__).resolve().parents[3]
_INSTALL = _REPO / "install.py"


def _installModule():
    root = str(_REPO)
    if root not in sys.path:
        sys.path.insert(0, root)
    spec = importlib.util.spec_from_file_location("neurova_install_entry_honesty", _INSTALL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestBrowserStageFailure:
    def testBrowserInstallFailureReturnsFalse(self, monkeypatch):
        mod = _installModule()
        monkeypatch.setattr(mod, "get_venv_python", lambda: Path("fake-python"))
        monkeypatch.setattr(mod.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0))
        import scripts.setup_computer_use as setup_cu

        monkeypatch.setattr(setup_cu, "chromium_installed", lambda: False)
        monkeypatch.setattr(mod, "installWithProgress", lambda *a, **k: False)

        assert mod.installBrowserEngine() is False, (
            "浏览器内核安装失败仍返回 True——退出码 0 + 安装完成横幅与结果相反"
        )


class TestAsrEngineStageFailure:
    @staticmethod
    def _manifest():
        return {"runtime": {"asr": {"enginePackages": [
            {"spec": "funasr>=1", "import": "funasr"},
        ]}}}

    def testPipFailureReturnsFalse(self, monkeypatch):
        mod = _installModule()
        monkeypatch.setattr(mod, "get_venv_python", lambda: Path("fake-python"))
        monkeypatch.setattr(mod, "pipIndexCandidates", lambda manifest: ["https://pypi.org/simple"])
        monkeypatch.setattr(mod, "installWithProgress", lambda *a, **k: False)

        assert mod.installAsrEnginePackages(self._manifest()) is False, (
            "ASR 引擎 pip 安装失败仍返回 True——完成横幅是假话"
        )

    def testProbeFailureReturnsFalse(self, monkeypatch):
        mod = _installModule()
        monkeypatch.setattr(mod, "get_venv_python", lambda: Path("fake-python"))
        monkeypatch.setattr(mod, "pipIndexCandidates", lambda manifest: ["https://pypi.org/simple"])
        monkeypatch.setattr(mod, "installWithProgress", lambda *a, **k: True)
        monkeypatch.setattr(mod.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1, stderr=b"ImportError"))

        assert mod.installAsrEnginePackages(self._manifest()) is False, (
            "ASR 引擎装完但探针失败仍返回 True"
        )
