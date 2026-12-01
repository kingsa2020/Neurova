import asyncio

import pytest
from fastapi import HTTPException

from neurova.api.endpoints import neuron


def test_plain_user_cannot_create_entity_in_foreign_agent(monkeypatch):
    monkeypatch.setattr("neurova.api.agent_access.agentOwnerById", lambda agentId: "bob")
    with pytest.raises(HTTPException) as denied:
        asyncio.run(neuron.create_entity(
            neuron.EntityCreate(name="越界实体", entity_type="concept"),
            agent_id="foreign", chat_scope="direct",
            current_user={"user_id": "alice", "role": "user"},
        ))
    assert denied.value.status_code == 403


def test_plain_user_cannot_create_dependency_in_foreign_agent(monkeypatch):
    monkeypatch.setattr("neurova.api.agent_access.agentOwnerById", lambda agentId: "bob")
    with pytest.raises(HTTPException) as denied:
        asyncio.run(neuron.create_dependency(
            neuron.DependencyCreate(
                source_id="a", target_id="b", dep_type="causal", confidence=1.0,
            ),
            agent_id="foreign", chat_scope="direct",
            current_user={"user_id": "alice", "role": "user"},
        ))
    assert denied.value.status_code == 403
