# -*- coding: utf-8 -*-
"""PostChatPipeline façade 与尺寸棘轮契约。"""
from contextvars import ContextVar
import copy
from importlib import import_module
import ast
import asyncio
import hashlib
import inspect
import json
from pathlib import Path
import textwrap
from types import SimpleNamespace
from typing import Any, Dict, Optional

from neurova.post_chat_contracts import StepStatus


REPO_ROOT = Path(__file__).resolve().parents[3]
BASELINE_PATH = REPO_ROOT / "tests/unit/agent/pipeline_size_baseline.json"
POST_CHAT_PATH = REPO_ROOT / "neurova/post_chat_pipeline.py"


def _lastSize():
    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    return int(baseline["history"][-1]["post_chat"])


def testPublicClassAndContractsRetainOriginalImportPath():
    module = import_module("neurova.post_chat_pipeline")
    assert module.PostChatPipeline.__name__ == "PostChatPipeline"
    assert module.PostChatPipeline.__module__ == "neurova.post_chat_pipeline"
    assert module.StepStatus.__name__ == "StepStatus"
    assert module.StepResult.__name__ == "StepResult"
    assert module.resolveSessionOwner.__module__ == "neurova.post_chat_pipeline"


def testStepResultsContextVarStaysOnFacade():
    pipeline = import_module("neurova.post_chat_pipeline").PostChatPipeline
    assert isinstance(pipeline.__dict__["_step_results_ctx"], ContextVar)


def testBackgroundStateStaysOnFacade():
    pipeline = import_module("neurova.post_chat_pipeline").PostChatPipeline
    instance = pipeline(SimpleNamespace())
    assert "_bg_tasks" in pipeline.__dict__
    assert "_bg_errors" in pipeline.__dict__
    tasks = instance._bg_tasks
    errors = instance._bg_errors
    assert tasks is instance._background_tasks
    assert errors is instance._background_errors
    assert tasks is instance._bg_tasks
    assert errors is instance._bg_errors


def testFacadeSizeNeverRaises():
    current = len(POST_CHAT_PATH.read_text(encoding="utf-8").splitlines())
    assert current <= _lastSize()


def _astDigest(node):
    dumped = ast.dump(node, include_attributes=False)
    return hashlib.sha256(dumped.encode("utf-8")).hexdigest()


class _NormalizeAgentLibrarySeam(ast.NodeTransformer):
    def visit_ImportFrom(self, node):
        if node.module == "neurova.skills.library_service" and any(
            alias.name == "agentLibrary" for alias in node.names
        ):
            return None
        return self.generic_visit(node)

    def visit_Call(self, node):
        node = self.generic_visit(node)
        if isinstance(node.func, ast.Name) and node.func.id == "_agentLibrary":
            node.func = ast.Name(id="agentLibrary", ctx=ast.Load())
        return node


def _astDigestWithoutAgentLibrarySeam(node):
    normalized = _NormalizeAgentLibrarySeam().visit(copy.deepcopy(node))
    return _astDigest(normalized)


def _moduleDefinitions(name):
    module = import_module(name)
    tree = ast.parse(inspect.getsource(module))
    definitions = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            definitions[node.name] = node
        elif isinstance(node, ast.ClassDef):
            definitions[node.name] = node
            if node.name.endswith("Mixin"):
                for method in node.body:
                    if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        definitions[method.name] = method
    return module, definitions


def testCoreStateStaysFacadeAndProcessMoves():
    pipeline = import_module("neurova.post_chat_pipeline").PostChatPipeline
    assert "_step_results_ctx" in pipeline.__dict__
    assert pipeline.process.__module__ == "neurova.post_chat_core"
    assert pipeline._step_generate_tts.__module__ == "neurova.post_chat_response"
    assert pipeline.background_enabled.__module__ == "neurova.post_chat_pipeline"


def testTask4MechanicalMigrationKeepsAst():
    coreModule, core = _moduleDefinitions("neurova.post_chat_core")
    responseModule, response = _moduleDefinitions("neurova.post_chat_response")
    contractsModule, contracts = _moduleDefinitions("neurova.post_chat_contracts")
    facade = import_module("neurova.post_chat_pipeline")
    expected = {
        "StepStatus": "eaedeef03247e2be456d32f25c13e3c16edcfeb10cdd6cee1ede1069fb90f341",
        "StepResult": "2ac9d7f0e91e60475f5548a5b8b988dc3f8e8d2934d5c572046bdc23b06b9c65",
        "_elapsed_ms": "d45542d909d4daac5253ba1b03a70c7b9e80176abaed618426a1ed1a3571ab60",
        "_pipeline_metrics": "fe2cfdee9f9d14551f2a8dfd88c6e3cd18d8ab444e7fe9d6535a3c1b6fbc8ae6",
        "_record_step_metric": "ed65c953c17a22fe26da75d909b2ee8aea68929ccebcec33e24254c79d352ad6",
        "_record_run_metric": "dc778362aada0a6fefa71307c8f847130ddded19d315a50d14230c248c4823df",
        "_safe_step": "edb8e4c275662155c559ec64b43dc728beecb07b4f7afd9f8ff942c0d4b2049e",
        "_append_failed_step": "4a40d405987613f2f07bb71c4357c86ec2314a65c566c7d0660c6f1aad790fa1",
        "_record_step_metric_if_unlogged": "6322158742b139ce5861a468ceb9a506d73fec8888afc1afdc27b1b8f3ac2de0",
        "_safe_step_sync": "b755f2619397b81122f23302d655e8dbb6a649ffa0e58bb397a77ce3d8d815a1",
        "_spawn_background": "54ba16ee32611fcd7a78452482b1c68945ef4024ee23be48c9aa2111666d6258",
        "_background_task_done": "8ca7e05cdcb0074eb0a61a20593dd06744044d72ffca9d71087d544155d66ee5",
        "_background_failures": "42de6f89159f15f7511a4642a61438b68a068d22cfba0b58c9984a28bbcb448b",
        "drain_background": "51b0ef98fb47d6a827641d5e24b94359c5221fc3d7fa6ce99a01404c8ec4bb7f",
        # 2026-12-23 更新：F-19 退役恒 None 的 rsi_result 旧字段（返回值少一个键，语句骨架不变）
        "process": "9d3a1452bf807e693eaeab4ec24e7d5e30a8a0f0f5d96a29045cdc8a9cfa89c1",
        "_latest_rsi_summary": "b0b61d79d2188baad18313b38efe985d9116b46bfbbf89059341d207a2b88668",
        "_format_slowest_steps": "2bc40ae2405c7a1dbbf1c77ec6b1b46efbb6b58da6d96dc5023ed535e47add86",
        # 2026-12-23 更新（2a7fbae6a E-12）：process_tts 增 context_pool= 透传 agent 的
        # context_orchestrator.context_pool（语音注入元数据生产可达）；行为/归属未变。
        "_step_generate_tts": "8d0a8d54cf5932c3e35b863044d6717342102a7da03eab663bdaaab06e9be090",
        "_step_cognitive_analysis": "6032c5fa9403ea0970f60e6008daae0fdacc55551649df2448d47e1da09fb8da",
    }
    definitions = {**contracts, **core, **response}
    for name, digest in expected.items():
        assert _astDigest(definitions[name]) == digest, name
    assert facade.StepStatus is contractsModule.StepStatus
    assert facade.StepResult is contractsModule.StepResult
    for name in ("_pipeline_metrics", "_record_step_metric", "_record_run_metric", "_elapsed_ms"):
        assert getattr(facade, name) is getattr(coreModule, name)


def testSessionOwnerPatchStillReachesMixin(monkeypatch):
    facade = import_module("neurova.post_chat_pipeline")
    monkeypatch.setattr(facade, "resolveSessionOwner", lambda _metadata: "patched-owner")
    pipeline = facade.PostChatPipeline(SimpleNamespace())
    assert pipeline._resolveSessionOwner({}) == "patched-owner"
    assert pipeline._resolveSessionOwner({"session_owner_id": "explicit"}) == "patched-owner"


def testOwnerResolverStaysSingleSourceWhileStepsMove():
    facade = import_module("neurova.post_chat_pipeline")
    contracts = import_module("neurova.post_chat_contracts")
    pipeline = facade.PostChatPipeline
    assert facade.resolveSessionOwner.__module__ == "neurova.post_chat_pipeline"
    assert pipeline._step_update_memory_temperature.__module__ == "neurova.post_chat_memory"
    assert pipeline._step_save_session.__module__ == "neurova.post_chat_session"
    assert pipeline._step_save_memory.__module__ == "neurova.post_chat_memory"
    assert facade.StepStatus is contracts.StepStatus
    assert facade.StepResult is contracts.StepResult


def testTask5MechanicalMigrationKeepsAst():
    sessionModule, session = _moduleDefinitions("neurova.post_chat_session")
    memoryModule, memory = _moduleDefinitions("neurova.post_chat_memory")
    expected = {
        "_landedEvidenceRows": "207ff8d15c60be0c4049f8bbf2058445b60020ba3670343b68ba4370274f78cf",
        "_detectAgainstEvidenceRows": "e241b09dc50dc56d86241f69881766a66d6358573357f8e0b772d86a7158c4a8",
        "_conflictsWithLocatableMembers": "00ca7b46295a433f3d9961b1b6a7eb0c3e1b9735594dfe0d6cb24bfd940d294b",
        "_step_update_memory_temperature": "cbbff1d76b57aad8222e8096b241a9811d5b7c7fcb30f26d92f7338ab69e0bb1",
        "_step_save_session": "49267cc5f9113faed421bfad4f0bc89f464dead3ee0f6379ee63da0f8a82bf20",
        "_recordTurnOutcome": "91cac4fcbb373ade18a2e51d93a15e1e8ea3dd5e701f04ef53b6e27f1f105eb8",
        "_recordKnowledgeTokenUsage": "6bf30b9d3023a709f193f6394dd98d1891b7304a72d4031a3cd427d187522d58",
        "_round_identity": "27b8bbe22ce3b178f3961ca6a3cb4da939bde2083e4630e49455c41d5712d6ca",
        "_capture_round_document": "e4113f6ec64636f06862d1660a2cbbbb2f8bff0b9d714f87c8cc4da13a9b5b9c",
        "_collect_round_artifacts": "095935cfd59e6d975365ac32a4ae0037b9ab2f3fa9e34cd745af041d4c59c761",
        # 2026-12-22 更新：媒体资产↔记忆回指（c0def2f7d）后，7be1d112b 的待审
        # 容错改造又改写了 _step_save_memory（rememberToleratingPending + DEGRADED
        # 投影）；补录当前 AST 摘要，布局守卫此前因此预存红灯。
        "_step_save_memory": "00a3730db2fdfc36ae8a4eaa8e620abfd5535c53f69215685da16af621a53ff3",
        "_save_emotion_to_memory": "e6230eae1b40814a3b737f9419325a8986423b215db61677ea9828d464279a6f",
        # 2026-12-27 更新：43a2d9c89 将同步 recall 移至 asyncio.to_thread
        # （done 收尾延迟），两方法语句形状变化；归属与语义未变，补录摘要。
        "_step_conflict_detection": "0a79991da5e62628fc864fdda7fc09aa1aaacb9e49481a31156fb06be8919be1",
        "_step_version_snapshot": "8309f5bddbf6634d41a170e54456468ad3cb91ac70a2c238bcb978c3111d69a2",
        "_step_memory_distill": "b15937013c43be75e627005eb10c6c6c87cbacc8e3e2027765b715a6033321de",
    }
    definitions = {**session, **memory}
    for name, digest in expected.items():
        assert _astDigest(definitions[name]) == digest, name
    assert sessionModule.PostChatSessionMixin
    assert memoryModule.PostChatMemoryMixin


def testReflectionAndExperienceMoveTogether():
    pipeline = import_module("neurova.post_chat_pipeline").PostChatPipeline
    assert pipeline._step_reflection.__module__ == "neurova.post_chat_reflection"
    assert pipeline._step_record_experience.__module__ == "neurova.post_chat_experience"
    assert pipeline._step_extract_conversation_rules.__module__ == "neurova.post_chat_experience"


def testReflectionTypeAnnotationResolvesToSingleEnum():
    from typing import get_type_hints

    from neurova.cognitive_layers.meta_cognition_layer.growth_log import ReflectionType
    from neurova.post_chat_reflection import PostChatReflectionMixin

    assert get_type_hints(PostChatReflectionMixin._infer_reflection_type)["return"] is ReflectionType


def testTask8MechanicalMigrationKeepsAst():
    reflectionModule, reflection = _moduleDefinitions("neurova.post_chat_reflection")
    experienceModule, experience = _moduleDefinitions("neurova.post_chat_experience")
    expected = {
        "_step_reflection": "64d594d6a23e7e8f7638172d840df26ae149fe29b9097b3ebd9bc8e16e5a2347",
        "_compose_reflection_lesson": "f940895e1d83b26464c9bedeceebe8070bc4b2b9fb1896d5a3949706ce6508b8",
        "_should_reflect": "848a306a30c08b9eb361da75e1f3b46f6ece72b502caf12e72083729936a8c25",
        "_infer_reflection_type": "226cc6924547321045610ff935644b89fba49927c732fa417076a6ce15e196cd",
        "_get_reflection_trigger_reason": "14070de9a6ecc7fb9171918546a5f2e70ade37344bc598a9ac8ae80c33e5f78a",
        "_turn_structure_key": "9f6ccfd5b70c7318df533af9334de23e0324c5ce5749c55e7453d21a6ca5013d",
        # 2026-12-27 更新：43a2d9c89 将 record_experience 移出事件循环，
        # _step_record_experience 的 AST 形状随之变化；补录摘要。
        "_step_record_experience": "0823530e0b881b0bfa9c0638f110aeba096c806e0057bd8e23a437f90cbfd630",
        "_step_skill_funnel_flush": "995a57dfc4f1b985d254ce8033578339ad97cf709cbb00fb8832c0105e29155a",
        "_step_proactive_question": "cea959bb6eb3bcbd83292f0e7427fabbb3fa72378ad1bc5242481846744dc45a",
        "_step_motivation_observations": "56b22147e54b1c7db62964fc72466059fd8235b4cb4e210407c2b96ed65bc854",
        "_step_record_workflow_experience": "644cd3138c26cf7cf4f02d8054aca264d99497de9a4673f0aaf4313615fc9e60",
        "_step_extract_conversation_rules": "3090cdb1c31372b2b82c7e13734e6bb4e0e1bf1eb093551248006361a364c874",
    }
    definitions = {**reflection, **experience}
    for name, digest in expected.items():
        assert _astDigest(definitions[name]) == digest, name
    assert reflectionModule.PostChatReflectionMixin
    assert experienceModule.PostChatExperienceMixin


def testEvolutionAndRsiMethodsMoveWithoutBehaviorChange():
    pipeline = import_module("neurova.post_chat_pipeline").PostChatPipeline
    assert pipeline._step_rsi_iteration.__module__ == "neurova.post_chat_rsi"
    assert pipeline._step_p0_post_processing.__module__ == "neurova.post_chat_evolution"


def testMetaRetrievalFacadePatchReachesEvolution(monkeypatch):
    facade = import_module("neurova.post_chat_pipeline")
    evolution = import_module("neurova.post_chat_evolution")
    monkeypatch.setattr(facade, "_isMetaRetrievalTool", lambda _name: False)
    assert evolution._metaRetrievalToolBlocked("memory_search") is False


def testRewardRecorderFacadePatchReachesEvolution(monkeypatch):
    facade = import_module("neurova.post_chat_pipeline")
    evolution = import_module("neurova.post_chat_evolution")
    calls = []
    monkeypatch.setattr(facade, "_noteRewardGuardSkip", lambda *args: calls.append(args))
    evolution._noteMetaRewardSkip("memory_search", "genetic_reward")
    assert calls == [("memory_search", "genetic_reward")]


def testRsiBackoffFacadePatchReachesMixin(monkeypatch):
    facade = import_module("neurova.post_chat_pipeline")
    rsi = import_module("neurova.post_chat_rsi")
    monkeypatch.setattr(facade, "_rsi_backoff_every_turns", lambda: 7)
    assert rsi._rsiBackoffEveryTurns() == 7


def testAgentLibraryFacadePatchReachesRsi(monkeypatch):
    facade = import_module("neurova.post_chat_pipeline")
    rsi = import_module("neurova.post_chat_rsi")
    service = object()
    monkeypatch.setattr(facade, "agentLibrary", lambda agent_id: service)
    assert rsi._agentLibrary("kai") is service


def testAgentLibraryFacadePatchReachesEvolution(monkeypatch):
    facade = import_module("neurova.post_chat_pipeline")
    rsi = import_module("neurova.post_chat_rsi")
    evolution = import_module("neurova.post_chat_evolution")
    service = object()
    monkeypatch.setattr(facade, "agentLibrary", lambda agent_id: service)
    assert evolution._agentLibrary is rsi._agentLibrary
    assert evolution._agentLibrary("kai") is service
    passSource = inspect.getsource(evolution.run_skill_evolution_pass)
    assert "library = _agentLibrary(agent_id)" in passSource
    assert "from neurova.skills.library_service import agentLibrary" not in passSource
    assert "skill_service = _agentLibrary(agent_id)" in inspect.getsource(
        evolution.PostChatEvolutionMixin._step_genetic_evolution
    )


def testEvolutionOwnerAndFacadePatchSeam(monkeypatch):
    facade = import_module("neurova.post_chat_pipeline")
    evolution = import_module("neurova.post_chat_evolution")
    rsi = import_module("neurova.post_chat_rsi")
    assert facade.run_skill_evolution_pass is evolution.run_skill_evolution_pass
    calls = []

    async def fakePass(**kwargs):
        calls.append(kwargs)
        return 7

    monkeypatch.setattr(facade, "run_skill_evolution_pass", fakePass)
    pipeline = facade.PostChatPipeline(SimpleNamespace())
    result = asyncio.run(pipeline._run_skill_evolution_pass(
        improver=object(), growth_log_manager=None, skill_registry=None,
        skill_service=None, skill_text_loader=None, reflection_type=object(),
        agent_id="a1",
    ))
    assert result == 7
    assert calls[0]["agent_id"] == "a1"
    source = inspect.getsource(rsi.PostChatRsiMixin._runSkillEvolution)
    assert source.count("await self._run_skill_evolution_pass(") == 2
    assert "await run_skill_evolution_pass(" not in source


def testTask9MechanicalMigrationKeepsAst():
    evolutionModule, evolution = _moduleDefinitions("neurova.post_chat_evolution")
    rsiModule, rsi = _moduleDefinitions("neurova.post_chat_rsi")
    expected = {
        "_consolidation_plan_store": "5cc939ef72639241519cc1fccc3a5177f3bfa321ac52ada5921a892f6067aa5a",
        # 2026-12-12 更新：563d1f936 退役 post-chat 立即自动应用旁路
        # （提案一律 pending，自动应用单源执行点在 RSI autoApplyArms），
        # run_skill_evolution_pass 的 AST 形状随之变化；归属/步进语义未变。
        "run_skill_evolution_pass": "37ce565888c9b8f24e11bf3c34b2b419a60bab6cf1d7dd3008794ab9d0b72119",
        "_step_p0_post_processing": "ccc9819d366d324b5655a9d66bd9a7d33dfd639c9a72659387f99fb64953414e",
        # 2026-12-08 更新：ebdacd034/c8805b906 的 stdlib 局部导入清理（重定义棘轮）
        # 改写了该步的语句形状（import 语句移除），归一 AST 摘要随之更新；
        # 归属与步进语义未变，其余六格摘要不变。
        "_step_lifecycle_evaluate": "00cb648ba9d75d455d1afc9f9654c804c698f3ea10849a13a1780d8228e5e917",
        # 2026-12-27 更新：43a2d9c89 将 mine()/get_top_patterns() 移出事件循环，
        # 两步 AST 形状随之变化；归属与步进语义未变，补录当前摘要。
        "_step_pattern_mining": "27e5f5b980a3b31c763d6891d4638f86e3aaebe79d03a13cb503caecb2a7c6de",
        "_step_genetic_evolution": "cbe5f3bddcda4195bb5826867cc7861386b367465f212a3e0d7045a4596623fe",
        "_step_marketplace_publish": "28b504eb4aba5fcd2bd412219f065003f0b92c4f86378b8103b8cf0a3d403c30",
    }
    definitions = {**evolution, **rsi}
    for name, digest in expected.items():
        assert _astDigestWithoutAgentLibrarySeam(definitions[name]) == digest, name
    assert evolutionModule.PostChatEvolutionMixin
    assert rsiModule.PostChatRsiMixin


def _stripDocstring(body):
    body = copy.deepcopy(body)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        if isinstance(body[0].value.value, str):
            body = body[1:]
    return body


def _isStateValue(node, key):
    return (
        isinstance(node, ast.Subscript)
        and isinstance(node.value, ast.Name)
        and node.value.id == "state"
        and isinstance(node.slice, ast.Constant)
        and node.slice.value == key
    )


class _NormalizeRsiSeams(ast.NodeTransformer):
    def visit_Assign(self, node):
        for key in ("skill_registry", "skill_service"):
            if (
                any(isinstance(target, ast.Name) and target.id == key for target in node.targets)
                and _isStateValue(node.value, key)
            ):
                return None
        return self.generic_visit(node)

    def visit_Call(self, node):
        node = self.generic_visit(node)
        if isinstance(node.func, ast.Name) and node.func.id == "_rsiBackoffEveryTurns":
            node.func = ast.Name(id="_rsi_backoff_every_turns", ctx=ast.Load())
        if isinstance(node.func, ast.Name) and node.func.id == "_agentLibrary":
            node.func = ast.Name(id="agentLibrary", ctx=ast.Load())
        if (
            isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "self"
            and node.func.attr == "_run_skill_evolution_pass"
        ):
            node.func = ast.Name(id="run_skill_evolution_pass", ctx=ast.Load())
        return node


def _normalizedRsiBodies():
    _, definitions = _moduleDefinitions("neurova.post_chat_rsi")
    bodies = {}
    for name in (
        "_runSkillEvolution", "_runSkillMaintenance", "_runCrystallization",
        "_runMetaCognition", "_runRsiIteration",
    ):
        body = _stripDocstring(definitions[name].body)
        if name == "_runSkillEvolution":
            body = [
                node for node in body
                if not isinstance(node, ast.Return)
                and not (
                    isinstance(node, ast.Assign)
                    and len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name)
                    and node.targets[0].id == "state"
                    and isinstance(node.value, ast.Dict)
                )
            ]
        body = [_NormalizeRsiSeams().visit(node) for node in body]
        bodies[name] = ast.Module(body=body, type_ignores=[])
    skeleton = _stripDocstring(definitions["_step_rsi_iteration"].body)[:4]
    bodies["_skeleton"] = ast.Module(body=skeleton, type_ignores=[])
    return bodies


def testRsiSplitKeepsOriginalStatementAst():
    expected = {
        # 2026-12-23 更新：F-09 SkillService 全部经 _agentLibrary 取库（去直构三处），
        # seam 归一后语句骨架变化；反向锁仍咬合。
        "_runSkillEvolution": "038c59ab9fbed52ff2c1eab5159fd742e8307e4c96b4f9ecd0eee95138adf67a",
        "_runSkillMaintenance": "c8c3589cd2fca2c67a82c6e3658b0ac0897f10e834fc4fdbfc5bbc3daf838a89",
        "_runCrystallization": "edc7618e864be3fb098df8d4b05708fd5b4fb9247c1e5465068d4b0019490af4",
        "_runMetaCognition": "8c30cb942544e68b6f4733e266ffbbb190f80cad7c15ce7abf38b57a1a99062a",
        "_runRsiIteration": "74a4f246eae07822e2532a9841b744895713289c5a226f24628ed56a5cf4350d",
        "_skeleton": "f1793513adf8c745a38a713b04617fe3487d91d7a00ce6e7004120312e15693c",
    }
    bodies = _normalizedRsiBodies()
    for name, digest in expected.items():
        assert _astDigest(bodies[name]) == digest, name


def testRsiAstDigestDetectsRemovedServiceStateWrite():
    """反向锁：删掉真实 state 回写后，归一 AST 摘要必须改变。"""
    _, definitions = _moduleDefinitions("neurova.post_chat_rsi")
    body = _stripDocstring(definitions["_runSkillEvolution"].body)
    body = [
        node for node in body
        if not isinstance(node, ast.Return)
        and not (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == "state"
            and isinstance(node.value, ast.Dict)
        )
    ]

    class DropServiceStateWrites(ast.NodeTransformer):
        def visit_Assign(self, node):
            if any(_isStateValue(target, "skill_service") for target in node.targets):
                return None
            return self.generic_visit(node)

    normalized = [
        _NormalizeRsiSeams().visit(DropServiceStateWrites().visit(copy.deepcopy(node)))
        for node in body
    ]
    assert _astDigest(ast.Module(body=normalized, type_ignores=[])) != (
        "3d2abcb021753fd5264f1f24b9477353734fd01c4a555455efc6db30c95ad23f"
    )


def _topLevelSelfCalls(source):
    tree = ast.parse(textwrap.dedent(source))
    expected = {
        "_runSkillEvolution", "_runSkillMaintenance", "_runCrystallization",
        "_runMetaCognition", "_runRsiIteration",
    }
    calls = []

    def visit(node):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            return
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "self"
            and node.func.attr in expected
        ):
            calls.append(node.func.attr)
        for child in ast.iter_child_nodes(node):
            visit(child)

    for statement in tree.body[0].body:
        visit(statement)
    return calls


def testRsiGiantMethodIsSplitInOrder():
    mixin = import_module("neurova.post_chat_rsi").PostChatRsiMixin
    source = inspect.getsource(mixin._step_rsi_iteration)
    assert len(source.splitlines()) <= 120
    assert _topLevelSelfCalls(source) == [
        "_runSkillEvolution", "_runSkillMaintenance", "_runCrystallization",
        "_runMetaCognition", "_runRsiIteration",
    ]
    maintenance = inspect.getsource(mixin._runSkillMaintenance)
    markers = (
        "run_skill_experience_maintenance", "plan_from_service",
        "run_sweep_if_due", "propose_evolution_prune_candidates",
    )
    positions = [maintenance.index(marker) for marker in markers]
    assert positions == sorted(positions)
    crystallization = inspect.getsource(mixin._runCrystallization)
    markers = (
        "attach_crystallization_leak_gate", "review_pending_with_llm",
        "reap_stale_patterns",
    )
    positions = [crystallization.index(marker) for marker in markers]
    assert positions == sorted(positions)


def testRsiSplitKeepsPublicSignatureAndReturnBoundary(monkeypatch):
    facade = import_module("neurova.post_chat_pipeline")
    pipeline = facade.PostChatPipeline(SimpleNamespace(config=SimpleNamespace(agent_id="a1")))
    signature = inspect.signature(pipeline._step_rsi_iteration)
    assert list(signature.parameters) == ["save_memory"]
    assert signature.parameters["save_memory"].default is True
    assert signature.return_annotation == Optional[Dict[str, Any]]

    skipped = asyncio.run(pipeline._step_rsi_iteration(save_memory=False))
    assert skipped is None
    assert pipeline._step_results[-1].step_name == "rsi_iteration"
    assert pipeline._step_results[-1].status is StepStatus.SKIPPED

    calls = []
    returned = {"status": "completed"}

    async def record(name, result=None):
        calls.append(name)
        return result

    for name in (
        "_runSkillEvolution", "_runSkillMaintenance", "_runCrystallization",
        "_runMetaCognition",
    ):
        async def helper(*args, _name=name):
            return await record(_name)
        monkeypatch.setattr(pipeline, name, helper)

    async def runIteration(*args):
        return await record("_runRsiIteration", returned)

    monkeypatch.setattr(pipeline, "_runRsiIteration", runIteration)
    assert asyncio.run(pipeline._step_rsi_iteration()) is returned
    assert calls == [
        "_runSkillEvolution", "_runSkillMaintenance", "_runCrystallization",
        "_runMetaCognition", "_runRsiIteration",
    ]
