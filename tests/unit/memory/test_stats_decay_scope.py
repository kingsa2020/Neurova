import pytest

from neurova.cognitive_layers.memory_layer.manager import MemoryManager
from neurova.core.turn_context import clear_turn_state, set_turn_chat_scope


def _manager(tmp_path):
    return MemoryManager(
        str(tmp_path / "scope.db"), agent_id="agent",
        neuser_id="tenant", user_id="alice", enable_buffer=False,
    )


def test_temperature_distribution_is_request_scoped(tmp_path):
    manager = _manager(tmp_path)
    aliceId = manager.remember("Alice direct", importance=50, auto_classify=False)
    with manager.request_scope(neuser_id="tenant", user_id="bob"):
        bobId = manager.remember("Bob direct", importance=50, auto_classify=False)
    with manager.request_scope(neuser_id="tenant", user_id="alice"):
        set_turn_chat_scope("room:r")
        try:
            roomId = manager.remember(
                "Alice room", importance=50, auto_classify=False,
                metadata={"chat_scope": "room:r"},
            )
        finally:
            clear_turn_state()

    distribution = manager.temperature_distribution()
    assert distribution["total"] == 1, distribution
    assert manager.temperature_distribution()["total"] == 1


def test_decay_scoped_mode_never_changes_foreign_rows(tmp_path):
    manager = _manager(tmp_path)
    aliceId = manager.remember("Alice direct", importance=50, auto_classify=False)
    with manager.request_scope(neuser_id="tenant", user_id="bob"):
        set_turn_chat_scope("direct")
        try:
            bobId = manager.remember("Bob direct", importance=50, auto_classify=False)
            beforeBob = manager._memories[bobId].temperature
        finally:
            clear_turn_state()
    with manager.request_scope(neuser_id="tenant", user_id="alice"):
        set_turn_chat_scope("room:r")
        try:
            roomId = manager.remember(
                "Alice room", importance=50, auto_classify=False,
                metadata={"chat_scope": "room:r"},
            )
            beforeRoom = manager._memories[roomId].temperature
        finally:
            clear_turn_state()

    assert manager.run_decay_cycle(scoped=True, min_interval_seconds=0) == 1
    with manager.request_scope(neuser_id="tenant", user_id="bob"):
        assert manager._memories[bobId].temperature == beforeBob
    with manager.request_scope(neuser_id="tenant", user_id="alice"):
        set_turn_chat_scope("room:r")
        try:
            assert manager._memories[roomId].temperature == beforeRoom
        finally:
            clear_turn_state()


def test_association_cue_stats_are_request_scoped(tmp_path):
    manager = _manager(tmp_path)
    aliceId = manager.remember("Alice cue host", auto_classify=False)
    with manager.request_scope(neuser_id="tenant", user_id="bob"):
        bobId = manager.remember("Bob cue host", auto_classify=False)
    store = manager._associationCues
    store.replaceForMemory(
        aliceId, [{"cue_text": "爱丽丝", "norm_key": "alice"}], ("tenant", "alice"),
        "2026-11-30T00:00:00+00:00",
    )
    aliceStats = manager.associationCueStats()
    store.replaceForMemory(
        bobId, [{"cue_text": "鲍勃", "norm_key": "bob"}], ("tenant", "bob"),
        "2026-11-30T00:00:00+00:00",
    )

    assert manager.associationCueStats() == aliceStats
    assert aliceStats["memoriesWithCues"] == 1
