# -*- coding: utf-8 -*-
"""A01-03：日志轮转跨满 backups 档且 Windows 覆盖语义一致，失败留痕 launcher.log。"""
from __future__ import annotations

import pytest


def testRotatesThroughAllBackups(tmp_path):
    from start import _rotate_log_file

    log = tmp_path / "server.log"
    log.write_text("current", encoding="utf-8")
    (tmp_path / "server.log.1").write_text("old1", encoding="utf-8")
    (tmp_path / "server.log.2").write_text("old2", encoding="utf-8")
    (tmp_path / "server.log.3").write_text("old3", encoding="utf-8")

    _rotate_log_file(log, max_bytes=1, backups=3)

    assert not log.exists()
    assert (tmp_path / "server.log.1").read_text(encoding="utf-8") == "current"
    assert (tmp_path / "server.log.2").read_text(encoding="utf-8") == "old1"
    assert (tmp_path / "server.log.3").read_text(encoding="utf-8") == "old2"


def testRotationFailureIsLoggedNotSwallowed(tmp_path, monkeypatch):
    import start

    messages = []
    monkeypatch.setattr(start, "_appendLauncherLog", messages.append)
    monkeypatch.setattr(start.os, "replace", lambda *a, **k: (_ for _ in ()).throw(OSError("disk-busy")))
    log = tmp_path / "server.log"
    log.write_text("current", encoding="utf-8")

    start._rotate_log_file(log, max_bytes=1, backups=3)

    assert any("日志轮转失败" in m and "disk-busy" in m for m in messages), (
        f"轮转失败被静默吞掉：{messages}"
    )
