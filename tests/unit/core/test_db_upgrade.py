# -*- coding: utf-8 -*-
"""数据库自动升级（neurova.core.db_upgrade）守卫。

用户需求（2026-12-24）：升级安装新版后自动检测数据版本并升级数据库。
判据：
- 旧版用户库（PRAGMA user_version 低于迁移链最新版）能被检测出来并真正升级；
- 升级完成写版本标记，再跑走快路径跳过；
- dry-run 不动库、不写标记；
- 库版本高于迁移链（降级场景）如实报错且不写标记。
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from neurova.core import db_upgrade


def _make_db(path: Path, version: int = 0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.execute(f"PRAGMA user_version = {int(version)}")
    conn.commit()
    conn.close()


def testPlanFindsOldDatabase(tmp_path):
    _make_db(tmp_path / "memory_assets.db", 0)
    plan = db_upgrade.plan_upgrade(tmp_path)
    assert [p["domain"] for p in plan["pending"]] == ["memory_assets"]
    assert plan["pending"][0]["from"] == 0
    assert plan["pending"][0]["to"] >= 1


def testUpgradeAppliesPendingMigrations(tmp_path):
    db = tmp_path / "memory_assets.db"
    _make_db(db, 0)
    report = db_upgrade.upgrade_databases(tmp_path)
    assert report["errors"] == []
    assert any(item["domain"] == "memory_assets" for item in report["applied"])
    conn = sqlite3.connect(str(db))
    assert conn.execute("PRAGMA user_version").fetchone()[0] >= 1
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "memory_assets" in names
    conn.close()
    marker = json.loads((tmp_path / db_upgrade.MARKER_FILE).read_text(encoding="utf-8"))
    assert marker["app_version"] == db_upgrade.current_app_version()


def testSecondRunIsFastPathNoop(tmp_path):
    _make_db(tmp_path / "memory_assets.db", 0)
    db_upgrade.upgrade_databases(tmp_path)
    again = db_upgrade.ensure_data_upgraded(tmp_path)
    assert again.get("skipped") is True


def testDryRunDoesNotTouchDatabase(tmp_path):
    db = tmp_path / "memory_assets.db"
    _make_db(db, 0)
    report = db_upgrade.upgrade_databases(tmp_path, dry_run=True)
    assert any(item["domain"] == "memory_assets" for item in report["pending"])
    conn = sqlite3.connect(str(db))
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
    conn.close()
    assert not (tmp_path / db_upgrade.MARKER_FILE).exists()


def testDowngradeReportedAsErrorWithoutMarker(tmp_path):
    _make_db(tmp_path / "memory_assets.db", 99)
    report = db_upgrade.upgrade_databases(tmp_path)
    assert report["errors"], "user_version 高于迁移链应如实报错"
    assert not (tmp_path / db_upgrade.MARKER_FILE).exists()
