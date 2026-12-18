# -*- coding: utf-8 -*-
"""版本快照生产落盘（断点 2）：wire_memory_guards 装配的 MemoryVersionControl 必须
绑定持久库连接，快照写进 memory_versions 并在重启后重载；淘汰同步删 DB 行。

断点（2026-12-19 复评 §0.3 #2）：
`agent_core.wire_memory_guards` 调 `get_version_control()` 无 storage 注入，
`_init_version_table` 因 storage 缺早退 → 生产不建 memory_versions 表，
lineage diff 恒回退 live memory_row，跨重启版本史/回滚不可用。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from neurova.cognitive_layers.memory_layer.manager import MemoryManager

pytestmark = pytest.mark.timeout(300)

SCOPE = ("vc-agent", "default", "default", "direct")
SCOPE_META = {
    "agent_id": SCOPE[0], "neuser_id": SCOPE[1], "user_id": SCOPE[2], "chat_scope": SCOPE[3],
}


def _wire(manager):
    import neurova.agent_core as ac

    agent = SimpleNamespace(
        config=SimpleNamespace(agent_id=SCOPE[0]),
        memory_manager=manager,
    )
    ac.wire_memory_guards(agent)
    return agent


def test_wireMemoryGuardsPersistsSnapshotsAcrossRestart(tmp_path):
    """生产装配后快照即落 memory_versions；重建 manager/wire 后历史可重载。"""
    from neurova.cognitive_layers.memory_layer.version_control import reset_version_control

    reset_version_control()
    try:
        db_path = str(tmp_path / "mem.db")
        manager = MemoryManager(db_path=db_path, agent_id=SCOPE[0], enable_buffer=False)
        agent = _wire(manager)
        snap = agent.version_control.create_snapshot(
            "mem-1", "第一版内容", metadata=dict(SCOPE_META), author="test",
        )
        conn = manager._persist_conn
        row = conn.execute(
            "SELECT content FROM memory_versions WHERE version_id = ?",
            (snap.version_id,),
        ).fetchone()
        assert row is not None, "生产装配后的版本快照未落 memory_versions"
        assert row[0] == "第一版内容"

        # 模拟重启：清进程单例 + 同库重建 manager + 重新装配
        reset_version_control()
        manager2 = MemoryManager(db_path=db_path, agent_id=SCOPE[0], enable_buffer=False)
        agent2 = _wire(manager2)
        hist = agent2.version_control.get_version_history("mem-1", scope=SCOPE)
        assert [v.content for v in hist] == ["第一版内容"], "重启后版本历史未从 memory_versions 重载"
        assert manager2._persist_conn.execute(
            "SELECT COUNT(*) FROM memory_versions"
        ).fetchone()[0] == 1
    finally:
        reset_version_control()


def test_prunedVersionsRemovedFromStorage(tmp_path):
    """保留淘汰同步删 DB 行：否则重启会把已淘汰版本重新加载回来。"""
    from neurova.cognitive_layers.memory_layer.version_control import (
        MemoryVersionControl,
        SqliteVersionStorage,
    )

    manager = MemoryManager(db_path=str(tmp_path / "mem2.db"), agent_id=SCOPE[0], enable_buffer=False)
    storage = SqliteVersionStorage(manager._persist_conn, manager._persist_db_lock)
    control = MemoryVersionControl(
        storage=storage, max_versions_per_memory=1, max_total_versions=10,
    )
    control.create_snapshot("mem-2", "旧版", metadata=dict(SCOPE_META))
    control.create_snapshot("mem-2", "新版", metadata=dict(SCOPE_META))
    rows = manager._persist_conn.execute(
        "SELECT content FROM memory_versions WHERE memory_id = 'mem-2'"
    ).fetchall()
    assert [row[0] for row in rows] == ["新版"]
    reloaded = MemoryVersionControl(storage=storage)
    assert [v.content for v in reloaded.get_version_history("mem-2", scope=SCOPE)] == ["新版"]
