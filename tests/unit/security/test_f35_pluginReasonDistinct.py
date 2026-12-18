# -*- coding: utf-8 -*-
"""F-35：plugin 重复 reason 拆分（远程同名冲突 vs 已装载需先停机），映射去重。"""
from __future__ import annotations

import pytest

from neurova.api.endpoints import plugin as pluginApi
from neurova.plugins import plugin_sources
from neurova.plugins.plugin_errors import PluginError
from neurova.plugins.plugin_manager import PluginManager


def testReasonMapSplitsCollisionAndActive():
    mapping = pluginApi._REASON_TO_STATUS
    assert mapping.get("remote_name_collision") == 409
    assert mapping.get("plugin_still_active") == 409
    assert "already_installed" not in mapping, "重复键 already_installed 未拆分"


def testRemoteNameCollisionUsesDedicatedReason(tmp_path, monkeypatch):
    root = tmp_path / "plugins"
    root.mkdir()
    manager = PluginManager(str(root))
    payload = b"zip"
    monkeypatch.setattr(
        plugin_sources, "fetchArchive",
        lambda rootDir, url: {"url": url, "host": "plugins.example.com",
                              "bytes": payload, "size": len(payload), "fetched_at": 1.0},
    )
    # 直接落到安装第二步：让解包器返回一个已有同名目录的包
    existing = root / "demo"
    existing.mkdir()
    (existing / "manifest.json").write_text(
        '{"name":"demo","version":"1.0.0","entry_point":"main.py"}', encoding="utf-8")
    (existing / "main.py").write_text("VALUE = 1\n", encoding="utf-8")

    # monkeypatch 解包与 manifest 读取链，让函数走到 final.exists() 同名冲突分支
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("manifest.json", '{"name":"demo","version":"1.0.0","entry_point":"main.py"}')
        archive.writestr("main.py", "VALUE = 1\n")
    monkeypatch.setattr(plugin_sources, "fetchArchive",
                        lambda rootDir, url: {"url": url, "host": "plugins.example.com",
                                              "bytes": buf.getvalue(), "size": len(buf.getvalue()),
                                              "fetched_at": 1.0})
    monkeypatch.setattr(plugin_sources, "registerSource", lambda *a, **k: True)
    monkeypatch.setattr(plugin_sources, "isAllowedSource", lambda *a, **k: True)

    with pytest.raises(PluginError) as exc:
        manager.install_remote_plugin("https://plugins.example.com/demo.zip")

    assert exc.value.reason == "remote_name_collision"
