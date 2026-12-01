import pytest

from neurova.cognitive_layers.memory_layer.manager import MemoryManager
from neurova.core.turn_context import clear_turn_state, set_turn_chat_scope


def test_traverse_endpoint_treats_foreign_start_as_absent(tmp_path, monkeypatch):
    import asyncio
    from neurova.api.endpoints.memory import crud
    from neurova.interfaces.api_standard import APIError, ErrorCodes

    manager, own, foreign = _scopedManager(tmp_path)
    monkeypatch.setattr(crud, "get_memory_manager", lambda *args, **kwargs: manager)
    with pytest.raises(APIError) as denied:
        asyncio.run(crud.traverse_relations(
            foreign, method="bfs", max_depth=3, target_id=None,
            include_loops=False, agent_id=None, user={"user_id": "alice"},
        ))
    assert denied.value.code == ErrorCodes.NOT_FOUND



def _scopedManager(tmp_path):
    manager = MemoryManager(
        str(tmp_path / "graph.db"), agent_id="graph",
        neuser_id="tenant", user_id="alice",
    )
    own = manager.remember("Alice 的起点", memory_type="semantic", category="knowledge")
    with manager.request_scope(neuser_id="tenant", user_id="bob"):
        set_turn_chat_scope("direct")
        try:
            foreign = manager.remember("Bob 的私密正文", memory_type="semantic", category="knowledge")
        finally:
            clear_turn_state()
    manager.add_relation(source_id=own, target_id=foreign, relation_type="related", strength=0.9)
    manager.add_relation(source_id=foreign, target_id=own, relation_type="cause", strength=0.9)
    with manager.request_scope(neuser_id="tenant", user_id="bob"):
        set_turn_chat_scope("direct")
        try:
            assert manager.get_memory(foreign)
        finally:
            clear_turn_state()
    return manager, own, foreign


def test_traverseNeverDisclosesForeignNodesOrEdges(tmp_path):
    manager, own, foreign = _scopedManager(tmp_path)
    result = manager.traverse_relations(foreign, method="bfs")
    assert result["nodes"] == []
    assert result["edges"] == []
    assert result["path_count"] == 0


def test_causalNeverDisclosesForeignNodesOrEdges(tmp_path):
    manager, own, foreign = _scopedManager(tmp_path)
    result = manager.analyze_causal(foreign, target_id=own)
    assert result["effects"] == []
    assert result["root_causes"] == []
    assert result["chains"] == []


def test_ownerTraversalDropsCrossScopeEdge(tmp_path):
    manager, own, foreign = _scopedManager(tmp_path)
    result = manager.traverse_relations(own, method="bfs")
    assert [row["id"] for row in result["nodes"]] == [own]
    assert result["edges"] == []
    assert foreign not in str(result)
