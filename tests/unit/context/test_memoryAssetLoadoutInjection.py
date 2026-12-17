# -*- coding: utf-8 -*-
"""P0-2 注入消费面测试：loadout_blocks 经 ContextAssemblyMixin 进入信封/候选池。"""

from __future__ import annotations

from neurova.context.orchestrator_assembly import ContextAssemblyMixin


class _AssemblyStub(ContextAssemblyMixin):
    """只装 mixin 方法的空宿主：不伪造业务对象，只验证装配契约。"""

    _unifiedInjector = None
    _last_folded_hashes = set()

    def _collect_pending_questions(self):
        return []


def testLoadoutBlocksReachPoolMemoryBlock():
    orch = _AssemblyStub()
    collected = orch._collectPoolBlocks(
        window_msgs=[],
        relevant_memories=[],
        experience_items=[],
        crystallized_patterns=[],
        citation_registry=None,
        loadout_blocks=["[记忆资产:skill] Team SOP：团队技能"],
    )
    assert "[记忆资产:skill] Team SOP：团队技能" in collected["blocks"]["memories"]


def testLoadoutBlocksReachCandidatePoolFallback():
    orch = _AssemblyStub()
    pool = orch._buildCandidatePool(
        system_instructions=[],
        developer_instructions=[],
        user_input="hi",
        conversation_context=[],
        retrieval_guidance="",
        relevant_memories=[],
        experience_items=[],
        crystallized_patterns=[],
        agent_emotion=None,
        voice_context=None,
        reflection_logs=[],
        loadout_blocks=["[记忆资产:skill] Team SOP：团队技能"],
    )
    assert any(
        "Team SOP" in str(getattr(item, "content", ""))
        and (getattr(item, "metadata", {}) or {}).get("kind") == "memory_asset"
        for item in pool
    )
