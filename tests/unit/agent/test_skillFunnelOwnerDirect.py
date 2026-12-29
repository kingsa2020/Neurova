# -*- coding: utf-8 -*-
"""R02：技能漏斗归属直接使用 owner，保留按库路由的既有行为。"""
from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from neurova import post_chat_experience as experience_module
from neurova.core import turn_context
from neurova.post_chat_experience import PostChatExperienceMixin
from neurova.skills import library_service, skill_service


def _skillFunnelMethod():
    tree = ast.parse(Path(experience_module.__file__).read_text(encoding="utf-8"))
    cls = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "PostChatExperienceMixin"
    )
    return next(
        node for node in cls.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "_step_skill_funnel_flush"
    )


def testSkillFunnelGetsLibraryWithOwnerDirectly():
    func = _skillFunnelMethod()
    getLibraryCalls = [
        node for node in ast.walk(func)
        if isinstance(node, ast.Call)
        and (
            (isinstance(node.func, ast.Attribute) and node.func.attr == "get_library")
            or (isinstance(node.func, ast.Name) and node.func.id == "get_library")
        )
    ]
    assert len(getLibraryCalls) == 1, "技能漏斗应只通过 lib.get_library 路由一次"
    ownerArg = getLibraryCalls[0].args[1]
    assert isinstance(ownerArg, ast.Name) and ownerArg.id == "owner", (
        f"get_library 第二参应直接为 owner，实际 {ast.unparse(ownerArg)}"
    )


@pytest.mark.asyncio
async def testSkillFunnelRoutesUserPoolWithOwner(monkeypatch):
    recorded = []

    class _Service:
        def record_skill_funnel(self, skill_id, **delta):
            recorded.append(("funnel", skill_id, delta))

        def record_trust_observation(self, skill_id, outcome, task_id=None):
            recorded.append(("trust", skill_id, task_id))

    libraryCalls = []

    def fakeGetLibrary(pool, owner):
        libraryCalls.append((pool, owner))
        return _Service()

    monkeypatch.setattr(turn_context, "get_turn_skill_funnel", lambda: [{"pool": "user", "owner_key": "u:7"}])
    monkeypatch.setattr(turn_context, "get_turn_count", lambda: 3)
    monkeypatch.setattr(
        skill_service,
        "compute_skill_funnel_update",
        lambda group, task_completed: {"deploy": {"selections": 1}},
    )
    monkeypatch.setattr(skill_service, "compute_trust_observations", lambda group, task_completed: {})
    monkeypatch.setattr(library_service, "get_library", fakeGetLibrary)

    pipeline = SimpleNamespace(
        _agent=SimpleNamespace(config=SimpleNamespace(agent_id="agent-1")),
        _step_results=[],
    )
    await PostChatExperienceMixin._step_skill_funnel_flush(pipeline, "完成", actual_session_id="s1")

    assert libraryCalls == [("user", "u:7")]
    assert recorded == [("funnel", "deploy", {"selections": 1})]
