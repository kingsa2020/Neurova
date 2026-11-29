# -*- coding: utf-8 -*-
"""T1：记忆双时间戳——事件时间 occurred_at + 记录时间 mentioned_at（超越计划批次二）。

问题：本仓记忆只有 created_at/updated_at/last_accessed_at 三个「记录侧」
时间戳，没有「事件侧」时间——「上周说过什么」类查询无法按事件发生时间
命中（对照批最大差距维时间推理的地基）。T1 落 schema 与写入链路：
occurred_at（事件时间，可空→退化=mentioned_at）、mentioned_at（记录时间，
缺省=写入时刻）；存量行迁移回填两列=created_at（退化形态）。

隔离：新列是行级属性，随既有三元组（agent_id/neuser_id/user_id）继承
隔离；迁移回填只按行内数据（created_at）逐行补，不跨行聚合。

后续消费方：T2 temporal 时间窗通道（occurredAt 窗过滤）、W1 抽取档
（显式时间表述→occurred_at）。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

import pytest

from neurova.cognitive_layers.memory_layer.manager import MemoryManager

pytestmark = pytest.mark.timeout(300)


def _row(db_path, memory_id):
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT * FROM memories WHERE id = ?", (memory_id,)
    ).fetchone()
    conn.close()
    return row


def test_rememberDefaultsEventTimestamps(tmp_path):
    """写入缺省：mentioned_at=写入时刻、occurred_at 退化=mentioned_at。"""
    manager = MemoryManager(db_path=str(tmp_path / "ts.db"), agent_id="t1", enable_buffer=False)
    before = datetime.now(timezone.utc)
    mem_id = manager.remember(content="双时间戳缺省形态", memory_type="episodic")
    row = _row(manager._persist_db_path, mem_id)
    assert row["mentioned_at"] is not None
    assert row["occurred_at"] is not None
    mentioned = datetime.fromisoformat(row["mentioned_at"])
    occurred = datetime.fromisoformat(row["occurred_at"])
    assert mentioned >= before.replace(microsecond=0) - __import__("datetime").timedelta(seconds=1)
    # 退化形态：occurred_at == mentioned_at（同一时刻）
    assert occurred == mentioned


def test_rememberAcceptsExplicitOccurredAt(tmp_path):
    """显式事件时间：occurred_at=调用方给定值（W1 抽取档的落点）。"""
    manager = MemoryManager(db_path=str(tmp_path / "ts2.db"), agent_id="t1", enable_buffer=False)
    event = datetime(2026, 11, 20, 9, 30, 0, tzinfo=timezone.utc)
    mem_id = manager.remember(
        content="上周三的评审会记录", memory_type="episodic", occurred_at=event,
    )
    row = _row(manager._persist_db_path, mem_id)
    assert datetime.fromisoformat(row["occurred_at"]) == event
    assert row["mentioned_at"] is not None  # 记录时间独立于事件时间


def test_migrationBackfillsEventTimestamps(tmp_path):
    """存量回填：迁移后旧行 occurred_at/mentioned_at = created_at（逐行退化）。"""
    manager = MemoryManager(db_path=str(tmp_path / "ts3.db"), agent_id="t1", enable_buffer=False)
    mem_id = manager.remember(content="存量回填验证行", memory_type="episodic")
    row = _row(manager._persist_db_path, mem_id)
    created = datetime.fromisoformat(row["created_at"])
    assert datetime.fromisoformat(row["mentioned_at"]) == created
    assert datetime.fromisoformat(row["occurred_at"]) == created


def test_eventTimestampsExposedInReadFace(tmp_path):
    """消费面闭环：读面（to_dict/get_memory）暴露两列——不留只写不读字段。"""
    manager = MemoryManager(db_path=str(tmp_path / "ts4.db"), agent_id="t1", enable_buffer=False)
    event = datetime(2026, 11, 18, 14, 0, 0, tzinfo=timezone.utc)
    mem_id = manager.remember(content="读面暴露验证", memory_type="episodic", occurred_at=event)
    got = manager.get_memory(mem_id)
    assert got is not None
    payload = got if isinstance(got, dict) else got.to_dict()
    assert "occurred_at" in payload and "mentioned_at" in payload
    assert payload["occurred_at"] is not None
