# -*- coding: utf-8 -*-
"""P0-3 L2 场景 / L3 画像轻量合成测试（先红后绿）。"""

from __future__ import annotations

from neurova.cognitive_layers.memory_layer.manager import MemoryManager
from neurova.memory.layered_digest import (
    DIGEST_PROMPT_VERSION,
    synthesizeLayeredDigest,
)


def _seed(manager, neuser, user):
    with manager.request_scope(neuser_id=neuser, user_id=user):
        manager.remember("用户偏好：回答用中文并给路径", category="user_preference",
                         memory_type="semantic", origin="owner")
        manager.remember("用户偏好：不要用表格", category="user_preference",
                         memory_type="semantic", origin="owner")
        manager.remember("项目约定：先读档再开工", category="knowledge",
                         memory_type="semantic", origin="owner")
        manager.remember("项目约定：发布前跑三道门", category="knowledge",
                         memory_type="semantic", origin="owner")
        manager.remember("用户: 随手一句原始对话", category="conversation",
                         memory_type="episodic", origin="owner")


def _digests(manager, scopeNeuser="alice", scopeUser="alice"):
    with manager.request_scope(neuser_id=scopeNeuser, user_id=scopeUser):
        rows = manager.get_all_memories(scoped=True) or []
    return [r for r in rows if (r.get("metadata") or {}).get("digest_layer")]


def testSynthesizeCreatesL2SceneAndL3PersonaWithProvenance(tmp_path):
    manager = MemoryManager(db_path=str(tmp_path / "mem.db"), agent_id="agt")
    _seed(manager, "alice", "alice")
    with manager.request_scope(neuser_id="alice", user_id="alice"):
        result = synthesizeLayeredDigest(manager, chat_scope="direct")
    assert result["scenesWritten"] >= 1 and result["personaWritten"] is True
    with manager.request_scope(neuser_id="alice", user_id="alice"):
        rows = manager.get_all_memories(scoped=True) or []
    layers = {(r.get("metadata") or {}).get("digest_layer") for r in rows}
    assert "L2_scene" in layers and "L3_persona" in layers
    for row in rows:
        meta = row.get("metadata") or {}
        if not meta.get("digest_layer"):
            continue
        assert meta.get("digest_prompt_version") == DIGEST_PROMPT_VERSION
        assert isinstance(meta.get("digest_sources"), list) and meta["digest_sources"]
        assert (row.get("content") or "").strip()
        assert len(row["content"]) <= 600
    persona = [r for r in rows if (r.get("metadata") or {}).get("digest_layer") == "L3_persona"]
    assert len(persona) == 1
    assert "中文" in persona[0]["content"] or "表格" in persona[0]["content"]


def testSynthesizeIsIdempotentAndUpdatesInPlace(tmp_path):
    manager = MemoryManager(db_path=str(tmp_path / "mem.db"), agent_id="agt")
    _seed(manager, "alice", "alice")
    with manager.request_scope(neuser_id="alice", user_id="alice"):
        first = synthesizeLayeredDigest(manager, chat_scope="direct")
    assert first["created"] >= 1
    with manager.request_scope(neuser_id="alice", user_id="alice"):
        before = manager.get_all_memories(scoped=True) or []
        ids_before = sorted(r["id"] for r in before)
        manager.remember("用户偏好：汇报先给结论", category="user_preference",
                         memory_type="semantic", origin="owner")
        second = synthesizeLayeredDigest(manager, chat_scope="direct")
    assert second["updated"] >= 1
    with manager.request_scope(neuser_id="alice", user_id="alice"):
        after = manager.get_all_memories(scoped=True) or []
    persona = [r for r in after if (r.get("metadata") or {}).get("digest_layer") == "L3_persona"]
    assert len(persona) == 1
    assert len([r for r in after if r["id"] in ids_before]) == len(ids_before)
    assert "结论" in persona[0]["content"]


def testSynthesizeIsScopeIsolated(tmp_path):
    manager = MemoryManager(db_path=str(tmp_path / "mem.db"), agent_id="agt")
    _seed(manager, "alice", "alice")
    with manager.request_scope(neuser_id="bob", user_id="bob"):
        manager.remember("bob 专用偏好：只用英文", category="user_preference",
                         memory_type="semantic", origin="owner")
    with manager.request_scope(neuser_id="alice", user_id="alice"):
        synthesizeLayeredDigest(manager, chat_scope="direct")
    with manager.request_scope(neuser_id="bob", user_id="bob"):
        bobRows = manager.get_all_memories(scoped=True) or []
    assert not [r for r in bobRows if (r.get("metadata") or {}).get("digest_layer")], (
        "alice 作用域触发的合成不得写入 bob"
    )
    with manager.request_scope(neuser_id="alice", user_id="alice"):
        aliceRows = manager.get_all_memories(scoped=True) or []
    joined = "\n".join(str(r.get("content") or "") for r in aliceRows)
    assert "只用英文" not in joined
