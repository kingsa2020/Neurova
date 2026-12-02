# -*- coding: utf-8 -*-
"""CLI 跨进程快照持久化（cli_session）契约。

判据：往返/缺失/损坏/键不符/最新一份/清理/过期回收；全部落在注入的数据根。
"""

import json
import os
import time

import pytest

from neurova.computer_use import cli_session


def _payload(key="win:notepad", generation=1):
    return {
        "schema": 1,
        "session_key": key,
        "generation": generation,
        "window": {"title": "Notepad", "hwnd": 100, "pid": 42, "kind": "window"},
        "elements": [
            {"index": 0, "role": "window", "name": "Notepad", "runtime_id": "42.1",
             "rect": [0, 0, 800, 600]},
            {"index": 1, "role": "menuitem", "name": "文件", "runtime_id": "42.7",
             "rect": [10, 10, 40, 20]},
        ],
    }


@pytest.fixture()
def store_root(tmp_path, monkeypatch):
    import neurova.core.data_root as data_root

    monkeypatch.setattr(data_root, "get_data_root", lambda: tmp_path)
    return tmp_path


class TestRoundTrip:
    def test_save_and_load(self, store_root):
        path = cli_session.saveSession(_payload())
        assert path is not None and path.exists()
        loaded = cli_session.loadSession("win:notepad")
        assert loaded is not None
        assert loaded["generation"] == 1
        assert loaded["elements"][1]["name"] == "文件"

    def test_missing_returns_none(self, store_root):
        assert cli_session.loadSession("win:never") is None

    def test_corrupt_file_returns_none(self, store_root):
        path = cli_session.saveSession(_payload())
        path.write_text("{not-json", encoding="utf-8")
        assert cli_session.loadSession("win:notepad") is None

    def test_key_mismatch_returns_none(self, store_root):
        cli_session.saveSession(_payload("win:a"))
        # 同一文件内容键不符（模拟手工改文件）——不得跨键复用
        path = cli_session.saveSession(_payload("win:a"))
        data = json.loads(path.read_text(encoding="utf-8"))
        data["session_key"] = "win:b"
        path.write_text(json.dumps(data), encoding="utf-8")
        assert cli_session.loadSession("win:a") is None

    def test_clear_removes_file(self, store_root):
        cli_session.saveSession(_payload())
        cli_session.clearSession("win:notepad")
        assert cli_session.loadSession("win:notepad") is None


class TestLatestAndPrune:
    def test_latest_returns_newest(self, store_root):
        first = cli_session.saveSession(_payload("win:a", 1))
        second = cli_session.saveSession(_payload("win:b", 1))
        os.utime(first, (time.time() - 100, time.time() - 100))
        os.utime(second, (time.time(), time.time()))
        latest = cli_session.loadLatestSession()
        assert latest is not None and latest["session_key"] == "win:b"

    def test_latest_skips_corrupt(self, store_root):
        good = cli_session.saveSession(_payload("win:good"))
        bad = cli_session.saveSession(_payload("win:bad"))
        bad.write_text("garbage", encoding="utf-8")
        os.utime(good, (time.time() - 100, time.time() - 100))
        os.utime(bad, (time.time(), time.time()))
        latest = cli_session.loadLatestSession()
        assert latest is not None and latest["session_key"] == "win:good"

    def test_expired_snapshot_is_pruned_on_save(self, store_root):
        old = cli_session.saveSession(_payload("win:old"))
        os.utime(old, (time.time() - cli_session.RETENTION_SECONDS - 10,) * 2)
        cli_session.saveSession(_payload("win:new"))
        assert not old.exists()
        assert cli_session.loadSession("win:new") is not None

    def test_latest_ignores_expired_snapshot(self, store_root):
        old = cli_session.saveSession(_payload("win:old"))
        os.utime(old, (time.time() - cli_session.RETENTION_SECONDS - 10,) * 2)
        assert cli_session.loadLatestSession() is None
