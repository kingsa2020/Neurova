# -*- coding: utf-8 -*-
"""内容门与世代失效必须按完整四元作用域隔离。"""

from neurova.cognitive_layers.memory_layer.manager import MemoryManager


def test_sameContentInDirectAndRoomStaysSeparate(tmp_path):
    from neurova.core.turn_context import set_turn_chat_scope

    manager = MemoryManager(db_path=str(tmp_path / "mem.db"), agent_id="agent_scope")
    try:
        with manager.request_scope(neuser_id="tenant", user_id="alice"):
            set_turn_chat_scope("direct")
            direct = manager.remember("相同内容", metadata={"chat_scope": "direct"})
            assert manager.get_memory(direct)["content"] == "相同内容"
            set_turn_chat_scope("room:r")
            room = manager.remember("相同内容", metadata={"chat_scope": "room:r"})
            assert manager.get_memory(room)["content"] == "相同内容"
        assert direct != room
    finally:
        set_turn_chat_scope(None)


def test_directContradictionDoesNotRetireRoomMemory(tmp_path, monkeypatch):
    from neurova.core.turn_context import set_turn_chat_scope

    monkeypatch.setattr("neurova.memory_discipline.memoryDisciplineEnabled", lambda: True)
    manager = MemoryManager(db_path=str(tmp_path / "mem.db"), agent_id="agent_scope")
    from neurova.memory_discipline import installMemoryDiscipline

    installMemoryDiscipline(manager)
    try:
        with manager.request_scope(neuser_id="tenant", user_id="alice"):
            set_turn_chat_scope("room:r")
            old = manager.remember(
                "项目使用 PostgreSQL", metadata={"chat_scope": "room:r"},
            )
            set_turn_chat_scope("direct")
            manager.remember(
                "项目使用 MySQL", metadata={"chat_scope": "direct"},
            )
            set_turn_chat_scope("room:r")
            row = manager.get_memory(old)
        assert row["lifecycle_stage"] == "active", row
        assert "memoryDiscipline" not in (row.get("metadata") or {})
    finally:
        set_turn_chat_scope(None)
