from neurova.cognitive_layers.memory_layer.version_control import MemoryVersionControl


def _scope(user):
    return {
        "agent_id": "agent", "neuser_id": "tenant",
        "user_id": user, "chat_scope": "direct",
    }


def test_version_retention_never_evicts_another_scope():
    control = MemoryVersionControl(max_versions_per_memory=2, max_total_versions=2)
    alice1 = control.create_snapshot("same-id", "alice-1", _scope("alice"))
    bob1 = control.create_snapshot("same-id", "bob-1", _scope("bob"))
    control.create_snapshot("same-id", "alice-2", _scope("alice"))
    control.create_snapshot("same-id", "alice-3", _scope("alice"))

    aliceHistory = control.get_version_history("same-id", scope=tuple(_scope("alice").values()))
    bobHistory = control.get_version_history("same-id", scope=tuple(_scope("bob").values()))
    assert [version.version_id for version in bobHistory] == [bob1.version_id]
    assert len(aliceHistory) == 2
    assert alice1.version_id not in {version.version_id for version in aliceHistory}
