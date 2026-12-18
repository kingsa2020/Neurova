# -*- coding: utf-8 -*-
"""知识 F-12：memory_provenance/memory_emotions/meta_* /memory_versions 入迁移注册表。"""
from __future__ import annotations

import sqlite3

from neurova.core.db_migration import registered_domains, latest_version


def _tables(dbPath: str) -> set:
    with sqlite3.connect(dbPath) as conn:
        return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _version(dbPath: str) -> int:
    with sqlite3.connect(dbPath) as conn:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])


def testMemoryCompanionSchemaRegistersProvenanceAndVersions(tmp_path):
    from neurova.cognitive_layers.memory_layer.manager import MemoryManager
    from neurova.cognitive_layers.memory_layer.persist_landing import persistCompanionPath

    manager = MemoryManager(db_path=str(tmp_path / "mem.db"), agent_id="f12", enable_buffer=False)
    try:
        companion = str(persistCompanionPath(manager._db_path))
        tables = _tables(companion)
        assert {"memory_provenance", "memory_versions"} <= tables, (
            f"memory 域注册表迁移后缺表，实有 {sorted(tables)}"
        )
        assert _version(companion) == latest_version("memory"), (
            "记忆持久库 user_version 未对齐 memory 域最新注册版本"
        )
    finally:
        manager.close()


def testEmotionTableUsesRegisteredDomain(tmp_path):
    from neurova.cognitive_layers.memory_layer.modules.emotion_module import EmotionModule

    assert "memory_emotions" in registered_domains(), (
        "memory_emotions 表必须登记为 db_migration 域名"
    )
    dbPath = str(tmp_path / "emotion.db")
    mod = EmotionModule(db_path=dbPath)
    try:
        assert "memory_emotions" in _tables(dbPath)
        assert _version(dbPath) == latest_version("memory_emotions")
    finally:
        if getattr(mod, "_conn", None) is not None:
            mod._conn.close()


def testMetaLedgerTablesUseRegisteredDomain(tmp_path):
    from neurova.cognitive_layers.meta_cognition_layer.ledger import MetaLedger

    assert "meta_ledger" in registered_domains(), (
        "meta_events/meta_records/meta_states 表必须登记为 db_migration 域名"
    )
    dbPath = str(tmp_path / "metacognition.db")
    ledger = MetaLedger(db_path=dbPath)
    try:
        assert {"meta_events", "meta_records", "meta_states"} <= _tables(dbPath)
        assert _version(dbPath) == latest_version("meta_ledger")
    finally:
        ledger.close()
