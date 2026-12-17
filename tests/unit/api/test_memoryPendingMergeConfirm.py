# -*- coding: utf-8 -*-
"""P0-3 待审 merge/update 确认闭环：新行落库 + 旧目标 supersede + metadata 透传。"""

from __future__ import annotations

import os

os.environ.setdefault("NEUROVA_JWT_SECRET_KEY", "test_secret_key_for_p0_fixes_0123456789")

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api import auth as memory_auth
from neurova.api.endpoints.memory import router as memory_router
from neurova.api.endpoints.memory import pending as pending_api
from neurova.api.error_handlers import register_error_handlers
from neurova.cognitive_layers.memory_layer.manager import MemoryManager
from neurova.memory.pending_memory import PendingMemoryStore
from tests.auth_headers import bearerHeaders

ALICE = {"user_id": "9", "username": "admin", "role": "admin", "neuser_id": "9"}


def testConfirmMergeProposalSupersedesTargetsAndCarriesMetadata(tmp_path, monkeypatch):
    store = PendingMemoryStore(db_path=str(tmp_path / "pending.db"))
    manager = MemoryManager(db_path=str(tmp_path / "mem.db"), agent_id="agent-a",
                            neuser_id="1", user_id="1")
    with manager.request_scope(neuser_id="1", user_id="1"):
        old = manager.remember("项目旧事实", category="knowledge", memory_type="semantic")
    scope = ("agent-a", "1", "1", "direct")
    rec = store.propose(
        "项目合并后的新事实", category="experience", memory_type="procedural",
        proposed_by="distiller", proposed_action="update", target_memory_id=old,
        merged_from=[old],
        metadata={"work_subtype": "work_method",
                  "distill_provenance": {"merge_prompt_version": "distill-merge-v1",
                                         "merge_prompt_sha256": "abc123"}},
        scope=scope,
    )
    monkeypatch.setattr(pending_api, "_get_store", lambda: store)
    monkeypatch.setattr(pending_api, "get_memory_manager", lambda agent_id, user: manager)

    app = FastAPI()
    app.include_router(memory_router, prefix="/api/v1/memory")
    register_error_handlers(app)
    app.dependency_overrides[memory_auth.get_current_user_or_default] = lambda: dict(ALICE)
    client = TestClient(app, headers=bearerHeaders("1"))
    resp = client.post(
        "/api/v1/memory/pending/%s/confirm" % rec["id"], json={},
        params={"agent_id": "agent-a"},
    )
    assert resp.status_code == 200, resp.text
    newId = resp.json()["data"]["memory_id"]
    assert newId and newId != old
    with manager.request_scope(neuser_id="1", user_id="1"):
        newRow = manager.get_memory(newId)
        oldRow = manager.get_memory(old)
    assert "项目合并后的新事实" in newRow["content"]
    meta = newRow.get("metadata") or {}
    assert meta.get("work_subtype") == "work_method"
    assert (meta.get("distill_provenance") or {}).get("merge_prompt_version") == "distill-merge-v1"
    assert oldRow["lifecycle_stage"] == "forgotten"
    disc = (oldRow.get("metadata") or {}).get("memoryDiscipline") or {}
    assert disc.get("supersededBy") == newId
    assert disc.get("supersededBasis") == "llm_update"
    # 待审记录已裁决
    decided = store.get(rec["id"])
    assert decided["status"] == "confirmed" and decided["memory_id"] == newId
