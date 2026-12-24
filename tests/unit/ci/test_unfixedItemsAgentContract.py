# -*- coding: utf-8 -*-
"""未修复项清单 Agent F-03～F-26 收口守卫。

覆盖：
- F-03 github_push 移出默认集 + 共享可变 repo_path 收敛 + 声明式权限；
- F-04 Agent.agent_id 属性与 config.agent_id 单源；
- F-05 ContextPool 作用域走请求边界 + 侧写/语音显式 scope；
- F-06 get_memory_manager 单一访问器、default_agent_id、幻影导入；
- F-09 SkillService 只经 library_service 单例构造；
- F-11 模板子系统退役、AgentRole 保留；
- F-13 市场适配器去伪别名、analyzer 真正拿到 importer/skill_registry；
- F-14 URL 安装清理旧目录/查询串后缀/未知后缀拒绝、卸载与归档清理；
- F-18/F-19/F-23/F-24/F-25/F-26 P3 残余。
"""
from __future__ import annotations

import ast
import asyncio
import inspect
import io
import json
import pathlib
import zipfile
from types import SimpleNamespace

import pytest

REPO = pathlib.Path(__file__).resolve().parents[3]


def _callNames(node: ast.AST):
    for inner in ast.walk(node):
        if isinstance(inner, ast.Call):
            func = inner.func
            if isinstance(func, ast.Name):
                yield inner, func.id
            elif isinstance(func, ast.Attribute):
                yield inner, func.attr


def _methodTree(rel: str, className: str, methodName: str) -> ast.FunctionDef:
    tree = ast.parse((REPO / rel).read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == className:
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == methodName:
                    return item
    raise AssertionError(f"未找到 {rel}:{className}.{methodName}")


def _hasBareExceptPass(node: ast.AST) -> bool:
    for inner in ast.walk(node):
        if isinstance(inner, ast.ExceptHandler):
            if len(inner.body) == 1 and isinstance(inner.body[0], ast.Pass):
                return True
    return False


# ── F-03 github_push ────────────────────────────────────────────────


def test_github_push_removed_from_default_skills_and_hardened(tmp_path):
    from neurova.skills import create_default_skills
    from neurova.skills.builtin.github_push.skill import create_github_push_skill

    registry = create_default_skills()
    names = set(registry.get_skill_names())
    assert "github_push" not in names, "github_push 不得再默认装载进每个 Agent"
    assert names == {"memory", "web_search", "file_operation", "kb_builder"}

    skill = create_github_push_skill()
    info = skill.get_info()
    assert info.permissions, "github_push 必须声明 permissions"
    assert info.permissions.get("file") is True
    assert info.permissions.get("network") is True
    assert info.permissions.get("system") is True

    params = {p.get("name"): p for p in info.parameters}
    assert params["action"]["default"] != "full_push", "默认动作不得是直接 full_push"
    assert params["push_to_main"]["default"] is False, "默认不得推 main"

    root = tmp_path / "repo-root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    skill.repo_path = root
    result = asyncio.run(
        skill.execute({"action": "status", "repo_path": str(outside)})
    )
    assert result.success is False
    assert "仓库根" in (result.error or "")
    assert pathlib.Path(skill.repo_path).resolve() == root.resolve(), (
        "execute 不得改写共享实例的 repo_path"
    )

    inside = root / "sub"
    inside.mkdir()
    asyncio.run(skill.execute({"action": "status", "repo_path": str(inside)}))
    assert pathlib.Path(skill.repo_path).resolve() == root.resolve(), (
        "并发调用之间不得通过实例属性传递 repo_path"
    )


# ── F-04 Agent.agent_id ─────────────────────────────────────────────


def test_agent_identity_call_sites_resolve_config_agent_id(tmp_path, monkeypatch):
    from neurova.tool_layers.tool_governance import ToolGovernanceMixin

    # 仅带 config.agent_id 的真实形状（Agent 实例没有裸 agent_id 属性）
    governance = ToolGovernanceMixin()
    governance._agent = SimpleNamespace(
        config=SimpleNamespace(agent_id="cfg-agent", user_id="u1")
    )
    assert governance._agent_identity() == ("u1", "cfg-agent")

    import neurova.agent.prediction_ledger as pl

    monkeypatch.setattr(pl, "predictionsEnabled", lambda: True)
    executor = SimpleNamespace(
        _agent=SimpleNamespace(
            config=SimpleNamespace(agent_id="cfg-agent"),
            current_session_id="sess-1",
        )
    )
    ledger = tmp_path / "predictions.jsonl"
    pl.beginToolPrediction("memory_probe", {}, executor=executor, path=ledger, callId="call-1")
    assert "cfg-agent" in ledger.read_text(encoding="utf-8"), (
        "预测账本仍落 default：调用方未按 config.agent_id 收口"
    )


# ── F-05 ContextPool scope ──────────────────────────────────────────


def test_context_pool_scope_follows_turn_boundary_and_side_channels(tmp_path):
    from neurova.context_pool import ContextInput, ContextPool, ContextSource
    from neurova.core.turn_context import (
        set_turn_chat_scope,
        set_turn_identity,
    )
    from neurova.voice_context_module import VOICE_CONTEXT_KEY, VoiceContextModule, attachVoiceContext

    pool = ContextPool(user_id="u1", agent_id="a1", session_id=None)
    assert not hasattr(pool, "turn_scope"), "池级共享 turn_scope 字段已退役，改由请求边界 ContextVar 单源"

    try:
        set_turn_identity("hi", "sess-a")
        set_turn_chat_scope("room:project_roomB")
        pool.add_context(ContextInput(source=ContextSource.EXPERIENCE, content="swarm 子报告"))
    finally:
        set_turn_chat_scope(None)
        set_turn_identity("", None)

    chunk = [c for c in pool.get_contexts() if "swarm 子报告" in str(c.content)][0]
    assert chunk.metadata.get("chat_scope") == "room:project_roomB"
    assert chunk.metadata.get("session_id") == "sess-a"

    voice = object.__new__(VoiceContextModule)
    voice.inject_metadata(
        pool,
        {"text": "语音内容", "confidence": 0.9},
        session_id="sess-v",
        scope="room:project_roomC",
    )
    voiceChunk = [c for c in pool.get_contexts() if "语音内容" in str(c.content)][0]
    assert voiceChunk.metadata.get("chat_scope") == "room:project_roomC"
    assert voiceChunk.metadata.get("session_id") == "sess-v"

    metadata = {}
    attachVoiceContext(metadata, {"text": "统一写口", "engine": "test"})
    assert VOICE_CONTEXT_KEY in metadata
    assert metadata[VOICE_CONTEXT_KEY]["text"] == "统一写口"


# ── F-06 get_memory_manager ─────────────────────────────────────────


def test_memory_manager_single_accessor_and_phantom_import_removed(monkeypatch):
    from neurova.api.endpoints.memory import base as mem_base
    import neurova.api.deps as deps
    from neurova.api.endpoints import knowledge_common

    manager = SimpleNamespace(get_memory_count=lambda: 1)
    agent = SimpleNamespace(
        memory_manager=manager,
        config=SimpleNamespace(agent_id="a1", owner_user_id="u1"),
    )

    class _State:
        agents = {"a1": agent}

        def get_agent(self):
            return agent

    monkeypatch.setattr("neurova.api.app.get_app_state", lambda: _State())
    admin = {"user_id": "u1", "role": "admin", "neuser_id": "u1", "username": "admin"}
    assert mem_base.get_memory_manager(None, admin) is manager
    assert deps.get_memory_manager(None, admin) is manager, (
        "deps.get_memory_manager 必须委托唯一访问器（含 default agent 解析与属主门）"
    )
    assert not hasattr(knowledge_common, "get_memory_manager"), (
        "knowledge_common 的第二份 get_memory_manager 必须退役"
    )

    from neurova.api.endpoints import skill as skill_mod

    src = inspect.getsource(skill_mod.learn_from_conversation)
    assert "from neurova.mem_core" not in src, "幻影导入 neurova.mem_core.get_memory_manager 必须删除"


# ── F-09 SkillService 单例构造 ──────────────────────────────────────


def test_skill_service_only_constructed_by_library_service():
    from tests import ast_scan

    refs = ast_scan.sourceRefsUnder(REPO / "neurova", ".py", hints=("SkillService",))
    assert len(refs) > 10, f"扫描面现读 {len(refs)} 档（根/预筛写错时零命中不算干净）"
    offenders = []
    for ref in refs:
        rel = ref.path.relative_to(REPO).as_posix()
        if rel in {"neurova/skills/library_service.py", "neurova/skills/skill_service.py"}:
            continue
        try:
            tree = ast_scan.parseSource(ref.code, filename=str(ref.path))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for _call, name in _callNames(tree):
            if name == "SkillService":
                offenders.append(rel)
                break
    assert offenders == [], f"以下生产文件仍在绕过 library_service 直接构造 SkillService：{offenders}"


# ── F-11 模板子系统 ─────────────────────────────────────────────────


def test_template_subsystem_retired_while_agent_role_remains():
    import neurova.agent.templates as templates

    assert not (REPO / "neurova/agent/templates/preset_templates.py").exists()
    assert set(getattr(templates, "__all__", [])) == {"AgentRole"}
    assert not hasattr(templates, "get_template_manager")
    assert not hasattr(templates, "TemplateManager")
    assert not hasattr(templates, "CollaborationTemplate")
    assert templates.AgentRole.REVIEWER.value == "reviewer"


# ── F-13 / F-24 市场适配器与 analyzer 接线 ───────────────────────────


def test_market_registry_real_markets_and_analyzer_gets_importer(monkeypatch, tmp_path):
    from neurova.skills.market_adapters import SkillMarketRegistry

    markets = set(SkillMarketRegistry().list_markets())
    assert markets == {"skills_sh", "clawhub", "skillsmp", "lobehub"}, (
        f"伪别名市场（github/modelscope/skillhub_cn 指向 skills.sh）必须移除：{sorted(markets)}"
    )

    class _FakeHub:
        def __init__(self, *args, **kwargs):
            pass

    monkeypatch.setattr("neurova.skills.hub_client.SkillHubClient", _FakeHub)
    from neurova.skills.agent_skill_manager import AgentSkillManager

    registry = object()
    manager = AgentSkillManager(agent_id="a1", skill_registry=registry, auto_acquire=False)
    assert manager.analyzer is not None
    assert manager.analyzer.importer is manager.importer, "analyzer 未拿到 SkillHubClient"
    assert manager.analyzer.skill_registry is registry, "analyzer 未拿到 skill_registry"

    from neurova.skills.models import SkillSource
    from neurova.skills.skill_need_analyzer import SkillNeedAnalyzer

    seen = {}

    class _ContractImporter:
        def install_skill(self, skill):
            seen["name"] = skill.name
            seen["source"] = skill.source
            seen["download_url"] = skill.download_url
            return True

    analyzer = SkillNeedAnalyzer(importer=_ContractImporter(), auto_install=False)
    result = analyzer._install_skill(
        "demo",
        {
            "id": "demo",
            "name": "demo",
            "source": "github",
            "url": "https://github.com/o/r",
            "source_url": "https://github.com/o/r",
        },
    )
    assert result.get("success") is True, result
    assert seen["name"] == "demo"
    assert seen["source"] == SkillSource.GITHUB
    assert seen["download_url"]


# ── F-14 hub 下载与卸载/归档 ────────────────────────────────────────


def _zipBytes(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, body in files.items():
            zf.writestr(name, body)
    return buf.getvalue()


def test_hub_download_cleans_old_dir_handles_query_and_rejects_unknown(tmp_path, monkeypatch):
    import neurova.skills.hub_client as hub_mod

    payload = _zipBytes({"SKILL.md": "---\nname: demo\n---\n\n# v2\n"})
    monkeypatch.setattr(hub_mod, "_http_fetch", lambda url, *a, **k: payload)
    client = hub_mod.SkillHubClient(base_dir=str(tmp_path / "hub"))
    old_dir = tmp_path / "hub" / "installed" / "demo"
    old_dir.mkdir(parents=True)
    (old_dir / "stale.txt").write_text("old", encoding="utf-8")

    installed = client._download_and_extract_skill(
        "https://example.com/pkg.zip?token=abc", "demo"
    )
    assert installed == old_dir
    assert not (old_dir / "stale.txt").exists(), "重复下载未清理旧目录，新旧文件混装"
    assert "v2" in (old_dir / "SKILL.md").read_text(encoding="utf-8")

    with pytest.raises(ValueError):
        client._download_and_extract_skill("https://example.com/pkg.bin?x=1", "unknown-ext")
    assert not (tmp_path / "hub" / "installed" / "unknown-ext" / "skill.py").exists(), (
        "未知后缀不得把原始字节写成 skill.py"
    )


def test_uninstall_and_archive_clean_hub_installed_dir(tmp_path):
    from neurova.skills.skill_service import SkillService

    svc = SkillService(agent_id="a1", skills_dir=str(tmp_path / "skills"))
    hub_root = tmp_path / "hub" / "installed"
    var_dir = hub_root / "remote-1"
    var_dir.mkdir(parents=True)
    (var_dir / "SKILL.md").write_text("# remote", encoding="utf-8")
    svc._skills["remote-1"] = {
        "id": "remote-1",
        "path": str(var_dir),
        "managed_root": str(hub_root),
        "manifest": {"source": "remote"},
    }
    result = svc.uninstall_skill("remote-1")
    assert result.get("success") is True, result
    assert not var_dir.exists(), "hub 安装目录必须是卸载清理对象"

    arc_dir = hub_root / "remote-2"
    arc_dir.mkdir(parents=True)
    (arc_dir / "SKILL.md").write_text("# remote2", encoding="utf-8")
    svc._skills["remote-2"] = {
        "id": "remote-2",
        "path": str(arc_dir),
        "managed_root": str(hub_root),
        "manifest": {"source": "remote"},
    }
    archived = svc.archive_skill("remote-2")
    assert archived.get("success") is True and archived.get("moved") is True, archived
    assert not arc_dir.exists()
    assert (tmp_path / "skills" / ".archive" / "remote-2").is_dir()

    outside = tmp_path / "outside-skill"
    outside.mkdir()
    svc._skills["outside"] = {"id": "outside", "path": str(outside)}
    refused = svc.uninstall_skill("outside")
    assert refused.get("success") is False, "子树外路径必须诚实拒绝，而不是 warning 后报成功"
    assert outside.is_dir()


# ── F-23 web_search 失败诚实 ────────────────────────────────────────


def test_web_search_failure_is_reported_as_failure(monkeypatch):
    import neurova.skills.builtin.web_search_executor as wse

    def boom(*args, **kwargs):
        raise RuntimeError("search down")

    monkeypatch.setattr(wse, "web_search", boom)
    result = wse.WebSearchSkillExecutor().execute(params={"query": "x"})
    assert result.success is False, "搜索后端异常不得仍报 success=True"
    assert "搜索失败" in (result.error or "")

    from neurova.skills.runtime import WebSearchSkill

    def urlBoom(*args, **kwargs):
        raise RuntimeError("offline")

    monkeypatch.setattr("urllib.request.urlopen", urlBoom)
    fallback = asyncio.run(WebSearchSkill().execute({"query": "x"}))
    assert fallback.success is False
    assert "搜索失败" in (fallback.error or "")


# ── F-18/F-19 P3 残余 ───────────────────────────────────────────────


def test_constant_dead_fields_and_always_throw_helpers_retired():
    import neurova.builtin_tools as bt
    import neurova.context.compression_doctrine as doctrine
    import neurova.context.models as context_models
    import neurova.tool_layers.capability_graph as capability_graph

    assert not hasattr(bt, "listRuntimeDeclaredTools")
    assert not hasattr(bt, "register_builtin_exec")
    assert not hasattr(bt, "_BUILTIN_EXEC_MAP")
    assert not hasattr(bt.BuiltinToolRegistry, "execute_tool")
    assert not hasattr(doctrine, "defaultDoctrine")
    assert not hasattr(doctrine, "resolveDoctrine")
    assert not hasattr(context_models, "render_reflection_line")
    assert not hasattr(capability_graph, "resetRewardGuardSkips")

    from neurova.agent.chat_finalization import ChatFinalizationMixin
    from neurova.post_chat_core import PostChatCoreMixin

    process_src = inspect.getsource(PostChatCoreMixin.process)
    assert '"rsi_result"' not in process_src and "'rsi_result'" not in process_src, (
        "post_chat_core.rsi_result 恒 None 的死字段已退役"
    )
    final_src = inspect.getsource(ChatFinalizationMixin._step_post_processing)
    assert '"evolution_triggered"' not in final_src and "'evolution_triggered'" not in final_src, (
        "chat_finalization.evolution_triggered 恒 False 的死字段已退役"
    )


def test_cost_ledger_summary_reports_total_tokens():
    from neurova.evolution.eval.cost_ledger import EvalCostLedger

    ledger = EvalCostLedger()
    ledger.add(task_input="a", arm="baseline", tokens=10, cost_usd=0.01, score=1.0, failed=False)
    ledger.add(task_input="b", arm="candidate", tokens=20, cost_usd=0.02, score=1.0, failed=False)
    summary = ledger.summarize()
    assert summary.get("total_tokens") == 30, f"汇总缺总 token 字段：{summary}"


def test_logs_endpoint_filters_source_offset_and_reports_clear_failure(monkeypatch):
    from fastapi import HTTPException
    from neurova.api.endpoints import logs as logs_mod

    entries = [
        {"priority": "ERROR", "event": "e1", "source": "svc", "timestamp": 1.0},
        {"priority": "INFO", "event": "e2", "source": "svc", "timestamp": 2.0},
        {"priority": "ERROR", "event": "e3", "source": "other", "timestamp": 3.0},
        {"priority": "ERROR", "event": "e4", "source": "svc", "timestamp": 4.0},
    ]

    class _Bus:
        def get_event_log(self, limit=100):
            return entries[:limit]

        def clear_event_log(self):
            raise RuntimeError("bus down")

    monkeypatch.setattr("neurova.core.event_bus.get_event_bus", lambda: _Bus())
    request = SimpleNamespace(state=SimpleNamespace(request_id="r1"))
    listed = asyncio.run(
        logs_mod.list_logs(request, level="error", source="svc", limit=10, offset=1)
    )
    assert [e.message for e in listed] == ["Event: e4"], (
        f"source/offset/priority 字符串过滤不正确：{[e.message for e in listed]}"
    )
    with pytest.raises(HTTPException) as exc:
        asyncio.run(logs_mod.clear_logs(request))
    assert exc.value.status_code == 500


def test_two_loop_detectors_keep_distinct_contracts():
    """F-26：内容循环检测（回复文本）与 DoomLoopGate（工具轮签名）各司其职，不合并。"""
    from neurova.agent_loop_detection import detect_content_loop
    from neurova.agent.gates import DoomLoopGate, StopAction

    repeated = "同一段回复内容不断重复" * 8
    assert detect_content_loop([repeated, repeated], threshold=0.8) is True

    gate = DoomLoopGate(window_size=2, similarity_threshold=1.0, max_interrupts=2)
    first = gate.check({"round_signature": "tool:file_read:{p:a}"})
    second = gate.check({"round_signature": "tool:file_read:{p:a}"})
    assert first.action == StopAction.BYPASS
    assert second.action == StopAction.INTERRUPT_AND_CONTINUE


def test_funasr_transcribe_has_no_unused_event_loop_and_swallowed_sites_fixed():
    from neurova.asr.funasr_engine import FunASREngine
    from neurova.context.injector import UnifiedContextInjector
    from neurova.context_pool import ContextPool
    from neurova.agent.chat_finalization import ChatFinalizationMixin

    funasr_src = inspect.getsource(FunASREngine._transcribe_sync)
    assert "new_event_loop" not in funasr_src, "每次转写泄漏一个未使用的事件循环"

    assert not _hasBareExceptPass(
        _methodTree("neurova/context/injector.py", "UnifiedContextInjector", "retrieve_memories")
    )
    assert not _hasBareExceptPass(
        _methodTree("neurova/context_pool.py", "ContextPool", "get_token_budget_for_model")
    )
    assert not _hasBareExceptPass(
        _methodTree("neurova/agent/chat_finalization.py", "ChatFinalizationMixin", "_step_post_processing")
    )
    anthropic_src = (REPO / "neurova/agent/loops/anthropic_loop.py").read_text(encoding="utf-8")
    assert "except Exception:\n            pass" not in anthropic_src
    assert not hasattr(ContextPool, "__init__") or "new_event_loop" not in funasr_src
    # 去掉未使用的 computer_use 赋值（避免 flake 占位与 Manager 初始化假接线）
    agent_core_src = (REPO / "neurova/agent_core.py").read_text(encoding="utf-8")
    assert "computer_use = get_computer_use_manager()" not in agent_core_src
