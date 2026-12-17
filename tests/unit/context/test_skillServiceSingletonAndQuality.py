# -*- coding: utf-8 -*-
"""B6：工具面装配每轮复用 library_service 的唯一缓存 SkillService 单例。

缺陷实形：`_build_tools_for_llm` 每轮为质量读数 `SkillService(agent_id=...)`
新建实例（每次构造都读盘并产生一份独立内存态），与 `library_service.get_library`
的同进程单例不是同一份账。

判据：
1. 连续两轮装配只构造一次 SkillService（走 `library_service` 缓存单例），
   每轮仍各自读取一次质量读数；
2. 质量读数语义等价：`usage.applications > 0` 才进 map；applications≥2 且
   零完成或 fallback 率>0.5 的技能被熔断，健康/冷启动技能留在工具面；
3. 既有测试的构造缝（patch `skill_service.SkillService`）保持可注入。
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from neurova.context import orchestrator_tools


class _FakeSkillService:
    constructed = 0
    iter_calls = 0
    instances = []

    def __init__(self, agent_id="", skills_dir=None, **kwargs):
        type(self).constructed += 1
        type(self).instances.append(self)
        self.agent_id = agent_id
        self.skills_dir = skills_dir
        self.kwargs = kwargs

    def iter_skills(self):
        type(self).iter_calls += 1
        yield "blocked_zero_completion", {
            "usage": {"applications": 2, "completions": 0, "fallbacks": 0},
        }
        yield "blocked_high_fallback", {
            "usage": {"applications": 2, "completions": 2, "fallbacks": 2},
        }
        yield "healthy_skill", {
            "usage": {"applications": 2, "completions": 2, "fallbacks": 0},
        }
        yield "cold_skill", {"usage": {"applications": 0, "completions": 0, "fallbacks": 0}}


def _skill(name: str):
    return SimpleNamespace(
        name=name,
        description=f"{name} 描述",
        config={},
        _get_parameters=lambda: {},
    )


def _make_orchestrator(agent_id="b6-agent"):
    names = (
        "blocked_zero_completion",
        "blocked_high_fallback",
        "healthy_skill",
        "cold_skill",
    )
    return SimpleNamespace(
        config=SimpleNamespace(
            agent_id=agent_id,
            user_id="u-b6",
            skill_semantic_recall_enabled=False,
            skill_schema_budget_enabled=False,
        ),
        tool_router=None,
        skill_registry=SimpleNamespace(
            skills={name: (_skill(name), "/tmp/placeholder") for name in names}
        ),
    )


def _patch_dependencies(monkeypatch):
    from neurova.skills import skill_service as ss_mod

    _FakeSkillService.constructed = 0
    _FakeSkillService.iter_calls = 0
    _FakeSkillService.instances = []
    monkeypatch.setattr(ss_mod, "SkillService", _FakeSkillService)
    # 工作流注入与本判据无关，避免触碰其它存储
    try:
        from neurova.api.endpoints import neurflow_api

        monkeypatch.setattr(neurflow_api, "_get_storage", lambda: object())
    except Exception:
        pass
    try:
        from neurova.collaboration.neurflow import workflow_as_tool

        monkeypatch.setattr(
            workflow_as_tool, "list_published_workflows_as_tools", lambda _store: []
        )
    except Exception:
        pass


class TestSkillServiceSingletonAndQuality:
    def test_rounds_reuse_cached_library_service(self, monkeypatch):
        _patch_dependencies(monkeypatch)
        orch = _make_orchestrator()

        asyncio.run(orchestrator_tools._build_tools_for_llm(orch))
        asyncio.run(orchestrator_tools._build_tools_for_llm(orch))

        assert _FakeSkillService.constructed == 1, (
            "连续两轮各自新建了 SkillService（应经 library_service 单例复用一次构造）："
            f"constructed={_FakeSkillService.constructed}"
        )
        assert _FakeSkillService.iter_calls == 2, (
            "每轮仍应读取一次质量读数："
            f"iter_calls={_FakeSkillService.iter_calls}"
        )
        assert len(_FakeSkillService.instances) == 1
        assert _FakeSkillService.instances[0].agent_id == "b6-agent"

    def test_quality_lookup_filters_blocked_while_keeping_healthy_and_cold(
        self, monkeypatch
    ):
        _patch_dependencies(monkeypatch)
        orch = _make_orchestrator()

        tools = asyncio.run(orchestrator_tools._build_tools_for_llm(orch))
        names = {t["function"]["name"] for t in (tools or [])}

        assert "blocked_zero_completion" not in names, (
            "applications≥2 且零完成应被质量熔断："
            f"names={sorted(names)}"
        )
        assert "blocked_high_fallback" not in names, (
            "applications≥2 且 fallback 率>0.5 应被质量熔断："
            f"names={sorted(names)}"
        )
        assert "healthy_skill" in names, names
        assert "cold_skill" in names, "applications=0 应不进 map（无数据不熔断）"
