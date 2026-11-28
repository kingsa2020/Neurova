# -*- coding: utf-8 -*-
"""MemoryManager 领域 mixin 布局契约。"""
import ast
from contextvars import ContextVar
from importlib import import_module
import importlib.util
from pathlib import Path
import sqlite3
import threading

import pytest

from neurova.cognitive_layers.memory_layer import manager as managerModule
from neurova.cognitive_layers.memory_layer.bus_event import MemoryEventName
from neurova.cognitive_layers.memory_layer.manager import MemoryManager
from neurova.memory_ingest.bundle.records import MemoryRecord


MANAGER_PATH = Path(__file__).resolve().parents[4] / "neurova/cognitive_layers/memory_layer/manager.py"
MANAGER_LINE_BUDGET = 300
EMOTION_CONSTANTS = {
    "_TIMELINE_RANGES": {
        "24h": ("hour", 24),
        "7d": ("day", 7),
        "30d": ("day", 30),
        "90d": ("week", 13),
    },
    "_TIMELINE_DEFAULT_RANGE": "7d",
    "_TIMELINE_EXCERPT_LIMIT": 80,
}
STORAGE_MODULE_SYMBOLS = {
    "_memory_hot_limit", "_row_origin", "_row_embedding", "MEMORY_BODY_DOMAIN",
    "_MEMORIES_FTS_TRIGGERS", "_hasColumn", "_migrateBodyEmbedding",
    "_migrateBodyFulltext", "_migrateBodyAssociationCues", "_migrateBodyCueAttempts",
    "_migrateBodyShareGroups", "_migrateBodyValidityWindow",
}

STAGE3_MODULE_SYMBOLS = {
    "manager_ingest": {
        "_ingest_memory_id", "_parse_import_ts", "_labelValue", "_coerce_validity_moment",
    },
    "manager_recall": {"_is_valid_category", "_filter_by_category"},
    "manager_lifecycle": {"_map_lifecycle_stage", "_STAGE_STRING_TO_ENUM"},
}
STAGE3_CLASS_CONSTANTS = {
    "manager_ingest": {"_CONTENT_GATE_STAGES"},
    "manager_recall": set(),
    "manager_lifecycle": set(),
}

FAMILIES = {
    "manager_emotion": (
        "MemoryEmotionMixin",
        {
            "emotion_module", "analyze_emotion", "get_emotion_summary",
            "get_emotion_distribution", "get_emotion_timeline", "_timeline_sample",
            "_to_local_time", "_timeline_bucket_starts", "_timeline_bucket_key",
            "_timeline_label", "_timeline_excerpt", "update_emotional_state",
            "get_emotional_state", "get_dominant_emotion", "get_emotion_bias",
            "apply_emotion_to_temperature", "apply_emotion_to_style",
            "get_emotion_history", "reset_emotion_to_baseline", "merge_with_user_emotion",
            "get_memories_by_emotion", "_ensure_emotion_conduction",
            "_emotion_conduction_snapshot_path", "flush_emotion_conduction",
            "_restore_emotion_conduction_snapshot", "set_memory_emotion",
            "get_memory_emotion", "add_memory_association", "conduct_memory_emotion",
            "getMemoryIdsByEmotionPolarity", "get_emotion_conduction_stats",
        },
    ),
    "manager_cognition": (
        "MemoryCognitionMixin",
        {
            "_ensure_self_model_module", "get_self_model", "update_self_model",
            "selfModelPromptSection", "assessTaskCapabilities", "update_user_profile",
            "get_user_profile", "_ensure_meta_cognition_module", "_resolve_meta_agent_id",
            "meta_monitor", "meta_reflect", "meta_optimize", "meta_evolve_skills",
            "meta_get_health_report", "meta_get_reflection_report", "meta_get_skill_stats",
            "meta_get_all_skills", "meta_match_skills", "meta_should_monitor",
            "meta_should_reflect", "meta_should_optimize", "meta_should_evolve_skills",
            "_ensure_eki_module", "eki_process_task", "eki_recommend_reinforcement",
            "eki_predict_decay", "eki_get_memory_strength", "eki_get_statistics",
            "eki_batch_update", "eki_update_memory_from_access", "eki_set_enabled",
            "eki_get_enabled", "eki_configure", "_ensure_tkg_module", "attachFactStore",
            "_tkgField", "tkg_add_fact", "_tkgQuery", "tkg_query",
            "tkg_query_current", "tkg_query_at_time", "tkg_get_history",
            "tkg_detect_conflicts", "tkg_get_stats", "_ensure_working_memory_module",
            "wm_add_turn", "wm_get_context", "wm_compress_turn", "wm_cache_plan",
            "wm_retrieve_plan", "wm_record_plan_result", "wm_get_stats", "wm_clear",
            "_ensure_self_manager_module", "self_get_commands", "self_add_command",
            "self_update_command", "self_delete_command", "self_get_heart_beat_tasks",
            "self_get_due_tasks", "self_add_heart_beat_task",
            "self_update_heart_beat_task", "self_record_task_run",
            "self_delete_heart_beat_task", "self_get_system_prompt_context",
            "self_get_status", "_ensure_auto_context_module", "start_auto_update",
            "stop_auto_update",
        },
    ),
    "manager_graph": (
        "MemoryGraphMixin",
        {
            "_conflictReading", "_ensure_conflict_module", "_ensure_relation_module",
            "get_traces_by_trigger", "record_conflicts", "detect_conflict",
            "detect_time_conflicts", "detect_all_conflicts", "get_conflict_summary",
            "add_relation", "get_relations", "delete_relation", "get_memory_graph",
            "_ensure_graph_traversal", "traverse_relations", "analyze_causal",
            "search_similar_memories", "_ensure_explainability_module",
            "explain_memory", "get_explanation_chain", "visualize_chain", "relate",
            "recall_with_associations", "recall_graph",
        },
    ),
    "manager_storage": (
        "MemoryStorageMixin",
        {
            "_init_storage", "_init_persistence_db", "_row_to_memory", "storage",
            "persistenceDbPath", "bodyMemoryCount", "searchMemoriesFulltext",
            "_findBodyRow", "creditRecallHits", "markSimulatedRecall",
            "temperature_distribution", "iterBodyMemories", "adjustBodyTemperature",
            "bodyMemoryById", "_merge_loaded_memory", "_already_loaded",
            "_seed_counter_from_db", "_load_from_db", "_load_cold_tier",
            "_absorb_loaded_rows", "reload_memories", "_drop_content_index",
            "_merge_content_index", "_index_reloaded_memory",
            "_loadAssociationCueIndex", "_plain_memory_id", "_persist_upsert",
            "_persist_row_params", "persist_memory_batch", "_persist_memory",
            "_delete_persisted_memory",
        },
    ),
    "manager_ingest": (
        "MemoryIngestMixin",
        {
            "_content_gate_key", "_gate_key", "_ensure_content_index",
            "_content_gate_lookup", "_sync_content_index", "_applyContentChange",
            "_dropFromRecallVectorStores", "_embeddingForNewRow", "remember",
            "_attachRuleAssociationCues", "_indexMemoryWithCues",
            "deriveRuleAssociationCues", "generateModelAssociationCues",
            "get_associationCues", "refresh_associationCues", "associationCueTexts",
            "associationCueAttemptedFor", "associationCueStats",
            "invalidateAssociationCueIndex", "associationCueChannelStats",
            "associationCueChannelCandidates", "associationCueIndexCapacity",
            "_extract_dependency_async", "import_memories", "_retireSuperseded",
            "_restoreSuperseded", "_build_imported_memory", "delete_ingested_memories",
            "_drop_from_recall_indexes", "update_memory", "force_write", "add_memory",
            "remember_with_trace", "_ensure_auto_classifier",
            "_ensure_classifier_module", "classify_memory",
            "_infer_and_apply_classification", "classify_and_remember",
        },
    ),
    "manager_recall": (
        "MemoryRecallMixin",
        {
            "recall", "_get_vector_store", "register_runtime_vector_store",
            "_sync_runtime_vector_store", "_semantic_recall", "get_memory",
            "search_memories", "get_memories", "get_top_memories_by_temperature",
            "get_all_memories", "get_average_temperature", "get_memory_count",
            "query_memories", "recall_with_trace",
        },
    ),
    "manager_lifecycle": (
        "MemoryLifecycleMixin",
        {
            "flush_buffer", "get_buffer_stats", "update_memory_temperature",
            "run_decay_cycle", "run_promotion_cycle", "get_crystallized",
            "get_hot_memories", "flush_all_pending_updates", "_ensure_buffer_module",
            "compress_low_value_memories", "_ensure_forgetting_recovery_module",
            "archive_memory", "delete_memory_soft", "_recover",
            "recover_from_archive", "recover_from_delete", "get_archived_memories",
            "get_deleted_memories", "cleanup_old_archived", "get_forgetting_statistics",
            "get_recovery_history", "permanently_delete_memory", "forget", "close",
        },
    ),
    "manager_scope": (
        "MemoryScopeMixin",
        {
            "memoryScope", "set_request_scope", "clear_request_scope", "request_scope",
            "_eff_neuser_id", "_eff_user_id", "effective_user_id",
            "isOwnedByRequestScope", "_rowSharedFlags", "_readerGroupIds",
            "set_shared_group_resolver", "_scoped_memories", "_agent_memories",
        },
    ),
    "manager_stats": (
        "MemoryStatsMixin",
        {"stats", "get_stats", "get_full_stats"},
    ),
    "manager_runtime": (
        "MemoryRuntimeMixin",
        {"_publishMemoryEvent", "_memoryBusHandlerCount", "agent_id", "neuser_id", "user_id"},
    ),
}

STAGE4_MODULE_SYMBOLS = {
    "manager_scope": ("_scope_var", "clear_memory_request_scope"),
    "manager_registry": (
        "_default_manager", "_managers", "_manager_lock",
        "_default_db_path_for", "get_memory_manager",
    ),
}
LEGACY_IMPORT_SURFACE = (
    "json", "datetime", "normalized_key", "sqlite3", "time",
    "contextmanager", "ContextVar", "Any", "MemoryEventName", "get_event_bus",
    "EmotionType", "LifecycleStage", "Memory", "MemoryCategory", "MemoryOrigin",
    "MemoryPerspective", "MemoryType",
)


def _loadModule(moduleName: str):
    assert importlib.util.find_spec(moduleName) is not None, f"缺少模块 {moduleName}"
    return import_module(moduleName)


def testMemoryDomainMethodsAreOwnedByDeclaredMixins():
    for moduleName, (className, methods) in FAMILIES.items():
        module = _loadModule(f"neurova.cognitive_layers.memory_layer.{moduleName}")
        mixin = getattr(module, className)
        assert mixin in MemoryManager.__mro__, f"MemoryManager 未继承 {className}"
        for methodName in methods:
            method = getattr(MemoryManager, methodName)
            ownerModule = method.fget.__module__ if isinstance(method, property) else method.__module__
            assert ownerModule == module.__name__, (
                f"{methodName} 仍由 {ownerModule} 提供，应迁入 {module.__name__}"
            )


def testEmotionConstantsMoveWithTheirMixin():
    module = _loadModule("neurova.cognitive_layers.memory_layer.manager_emotion")
    for constantName, expectedValue in EMOTION_CONSTANTS.items():
        assert constantName in module.MemoryEmotionMixin.__dict__
        assert constantName not in MemoryManager.__dict__
        assert getattr(MemoryManager, constantName) is getattr(module.MemoryEmotionMixin, constantName)
        assert getattr(module.MemoryEmotionMixin, constantName) == expectedValue


def testStorageSchemaSymbolsHaveSingleOwner():
    storageModule = _loadModule("neurova.cognitive_layers.memory_layer.manager_storage")
    managerModule = _loadModule("neurova.cognitive_layers.memory_layer.manager")
    for symbolName in STORAGE_MODULE_SYMBOLS:
        storageSymbol = getattr(storageModule, symbolName)
        assert getattr(managerModule, symbolName) is storageSymbol
        if callable(storageSymbol):
            assert storageSymbol.__module__ == storageModule.__name__


def testPersistUpsertSqlMovesWithStorageMixin():
    module = _loadModule("neurova.cognitive_layers.memory_layer.manager_storage")
    assert "_PERSIST_UPSERT_SQL" in module.MemoryStorageMixin.__dict__
    assert "_PERSIST_UPSERT_SQL" not in MemoryManager.__dict__
    assert MemoryManager._PERSIST_UPSERT_SQL is module.MemoryStorageMixin._PERSIST_UPSERT_SQL
    assert "ON CONFLICT(id) DO UPDATE" in MemoryManager._PERSIST_UPSERT_SQL
    assert "memories.neuser_id=excluded.neuser_id" in MemoryManager._PERSIST_UPSERT_SQL


def testStage3ModuleSymbolsKeepOldImportsAndSingleOwner():
    managerModule = _loadModule("neurova.cognitive_layers.memory_layer.manager")
    for moduleName, symbolNames in STAGE3_MODULE_SYMBOLS.items():
        module = _loadModule(f"neurova.cognitive_layers.memory_layer.{moduleName}")
        for symbolName in symbolNames:
            symbol = getattr(module, symbolName)
            assert getattr(managerModule, symbolName) is symbol
            if callable(symbol):
                assert symbol.__module__ == module.__name__


def testStage3ClassConstantsHaveSingleOwner():
    for moduleName, constantNames in STAGE3_CLASS_CONSTANTS.items():
        module = _loadModule(f"neurova.cognitive_layers.memory_layer.{moduleName}")
        mixin = getattr(module, FAMILIES[moduleName][0])
        for constantName in constantNames:
            assert constantName in mixin.__dict__
            assert constantName not in MemoryManager.__dict__
            assert getattr(MemoryManager, constantName) is getattr(mixin, constantName)


def testFacadeKeepsAssemblyAndCompatibilitySurface():
    tree = ast.parse(MANAGER_PATH.read_text(encoding="utf-8"))
    manager = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "MemoryManager"
    )
    definedMethods = {
        node.name for node in manager.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert definedMethods == {"__init__", "__repr__"}, (
        f"façade 仍持有领域方法：{sorted(definedMethods - {'__init__', '__repr__'})}"
    )
    moduleNames = {
        node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.ClassDef))
    }
    movedModuleNames = {
        symbolName
        for symbolNames in STAGE4_MODULE_SYMBOLS.values()
        for symbolName in symbolNames
    }
    assert not (moduleNames & movedModuleNames), (
        f"模块级 scope/registry 实现仍在 façade：{sorted(moduleNames & movedModuleNames)}"
    )


def testFacadeKeepsLegacyImportSurface():
    for symbolName in LEGACY_IMPORT_SURFACE:
        assert hasattr(managerModule, symbolName), f"旧模块导入面丢失：{symbolName}"


def testStage4ModuleSymbolsKeepOldImportsAndSingleOwner():
    managerModule = _loadModule("neurova.cognitive_layers.memory_layer.manager")
    for moduleName, symbolNames in STAGE4_MODULE_SYMBOLS.items():
        module = _loadModule(f"neurova.cognitive_layers.memory_layer.{moduleName}")
        for symbolName in symbolNames:
            assert getattr(managerModule, symbolName) is getattr(module, symbolName), (
                f"旧入口 {symbolName} 与 {moduleName} owner 不再是同一对象"
            )


def testScopeAndRegistryStateHaveSingleOwner():
    managerModule = _loadModule("neurova.cognitive_layers.memory_layer.manager")
    scopeModule = _loadModule("neurova.cognitive_layers.memory_layer.manager_scope")
    registryModule = _loadModule("neurova.cognitive_layers.memory_layer.manager_registry")
    assert isinstance(scopeModule._scope_var, ContextVar)
    assert type(registryModule._manager_lock) is type(threading.RLock())
    assert managerModule._scope_var is scopeModule._scope_var
    assert managerModule._manager_lock is registryModule._manager_lock


def testFacadeBaseOrderStable():
    assert tuple(base.__name__ for base in MemoryManager.__bases__) == (
        "MemoryEmotionMixin", "MemoryCognitionMixin", "MemoryGraphMixin",
        "MemoryStorageMixin", "MemoryIngestMixin", "MemoryRecallMixin",
        "MemoryLifecycleMixin", "MemoryScopeMixin", "MemoryStatsMixin",
        "MemoryRuntimeMixin",
    )


def testMemoryDomainMethodsHaveExactlyOneOwner():
    for _className, methods in FAMILIES.values():
        for methodName in methods:
            providers = [owner for owner in MemoryManager.__mro__ if methodName in owner.__dict__]
            assert len(providers) == 1, f"{methodName} 存在重复实现: {providers}"


def testMemoryDomainMethodsAreNotRedefinedInManager():
    tree = ast.parse(MANAGER_PATH.read_text(encoding="utf-8"))
    manager = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "MemoryManager"
    )
    definedMethods = {
        node.name for node in manager.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    movedMethods = {name for _className, methods in FAMILIES.values() for name in methods}
    assert not (definedMethods & movedMethods)


def testMemoryManagerFileDoesNotGrow():
    assert len(MANAGER_PATH.read_text(encoding="utf-8").splitlines()) <= MANAGER_LINE_BUDGET


@pytest.fixture
def legacyManager(tmp_path):
    instance = MemoryManager(db_path=str(tmp_path / "legacy-patches.db"))
    try:
        yield instance
    finally:
        instance.close()


def _recordFacadeCalls(monkeypatch, symbolName: str, calls: list[str]) -> None:
    original = getattr(managerModule, symbolName)

    def wrapped(*args, **kwargs):
        calls.append(symbolName)
        return original(*args, **kwargs)

    monkeypatch.setattr(managerModule, symbolName, wrapped)


def testRememberUsesReboundLegacyFacadeLogger(legacyManager, monkeypatch):
    class LegacyLogger:
        def __init__(self) -> None:
            self.warnings: list[str] = []

        def debug(self, *args, **kwargs) -> None:
            pass

        def info(self, *args, **kwargs) -> None:
            pass

        def warning(self, message, *args, **kwargs) -> None:
            self.warnings.append(message)

        def error(self, *args, **kwargs) -> None:
            pass

        def exception(self, *args, **kwargs) -> None:
            pass

    def failEmotion(_text):
        raise RuntimeError("legacy logger probe")

    legacyLogger = LegacyLogger()
    monkeypatch.setattr(managerModule, "logger", legacyLogger)
    monkeypatch.setattr(legacyManager._emotion_module, "analyze_text_emotion", failEmotion)

    assert legacyManager.remember("旧 façade logger 重绑定兼容")
    assert legacyLogger.warnings


def testRememberUsesLegacyFacadeHelpers(legacyManager, monkeypatch):
    calls: list[str] = []
    _recordFacadeCalls(monkeypatch, "_labelValue", calls)
    _recordFacadeCalls(monkeypatch, "_coerce_validity_moment", calls)

    memoryId = legacyManager.remember(
        "旧 façade 写入辅助补丁兼容",
        valid_from="2026-01-01T00:00:00+00:00",
        valid_until="2027-01-01T00:00:00+00:00",
        auto_analyze_emotion=False,
    )

    assert memoryId
    assert "_labelValue" in calls
    assert "_coerce_validity_moment" in calls


def testImportUsesLegacyFacadeHelpers(legacyManager, monkeypatch):
    calls: list[str] = []
    _recordFacadeCalls(monkeypatch, "_parse_import_ts", calls)
    _recordFacadeCalls(monkeypatch, "_ingest_memory_id", calls)
    record = MemoryRecord(
        identity_key="legacy-facade-import",
        content="旧 façade 导入辅助补丁兼容",
        memory_type="semantic",
        category="general",
        origin="owner",
        importance=60.0,
        ts="2026-05-01T10:00:00+00:00",
    )

    outcome = legacyManager.import_memories([record], ingest_run_id="legacy-facade")

    assert outcome["added"] == 1
    assert "_parse_import_ts" in calls
    assert "_ingest_memory_id" in calls


def testRecallUsesLegacyFacadeCategoryHelpers(legacyManager, monkeypatch):
    calls: list[str] = []
    _recordFacadeCalls(monkeypatch, "_filter_by_category", calls)
    _recordFacadeCalls(monkeypatch, "_is_valid_category", calls)
    memoryId = legacyManager.remember("旧 façade 分类过滤补丁兼容", category="general")

    hits = legacyManager.recall(
        query=" façade ", category="general", use_semantic=False,
    )

    assert memoryId in [hit["id"] for hit in hits]
    assert "_filter_by_category" in calls
    assert "_is_valid_category" in calls


def testLegacyFacadeStageConstantPatchStillApplies(monkeypatch):
    monkeypatch.setattr(managerModule, "_STAGE_STRING_TO_ENUM", {})
    assert managerModule._map_lifecycle_stage("active") is None


def testDecayUsesLegacyFacadeStageMapper(legacyManager, monkeypatch):
    calls: list[str] = []
    _recordFacadeCalls(monkeypatch, "_map_lifecycle_stage", calls)
    legacyManager.remember("旧 façade 生命周期补丁兼容")

    assert legacyManager.run_decay_cycle() >= 1
    assert "_map_lifecycle_stage" in calls


def testScopeVarRebindingStillControlsRequestScope(legacyManager, monkeypatch):
    replacement = ContextVar("manager_stage4_scope_probe", default=None)
    monkeypatch.setattr(managerModule, "_scope_var", replacement)

    with legacyManager.request_scope(neuser_id="ne_probe", user_id="u_probe"):
        assert legacyManager.memoryScope() == ("ne_probe", "u_probe")
    assert legacyManager.memoryScope() == ("default", "default")

    replacement.set(("ne_stale", "u_stale"))
    managerModule.clear_memory_request_scope()
    assert replacement.get() is None


def testScopeUsesLegacyFacadeLogger(legacyManager, monkeypatch):
    class LoggerProbe:
        def __init__(self) -> None:
            self.messages: list[str] = []

        def debug(self, message, *args) -> None:
            self.messages.append(message % args if args else message)

        def info(self, _message, *args) -> None:
            pass

    loggerProbe = LoggerProbe()
    monkeypatch.setattr(managerModule, "logger", loggerProbe)

    def failResolver(_userId):
        raise RuntimeError("scope logger probe")

    legacyManager.set_shared_group_resolver(failResolver)
    with legacyManager.request_scope(neuser_id="ne_probe", user_id="u_probe"):
        assert legacyManager._readerGroupIds() == set()
    assert loggerProbe.messages


def testRemainingDomainLoggersUseLegacyFacade(legacyManager, monkeypatch):
    class LoggerProbe:
        def __init__(self) -> None:
            self.messages: list[str] = []

        def debug(self, message, *args) -> None:
            self.messages.append(message % args if args else message)

        def info(self, message, *args) -> None:
            self.messages.append(message % args if args else message)

        def warning(self, message, *args) -> None:
            self.messages.append(message % args if args else message)

        def error(self, message, *args) -> None:
            self.messages.append(message % args if args else message)

        def exception(self, message, *args) -> None:
            self.messages.append(message % args if args else message)

    loggerProbe = LoggerProbe()
    monkeypatch.setattr(managerModule, "logger", loggerProbe)

    def failEmotion(_text):
        raise RuntimeError("remaining logger probe")

    legacyManager._init_storage()
    monkeypatch.setattr(legacyManager._emotion_module, "analyze_text_emotion", failEmotion)
    legacyManager.analyze_emotion("remaining logger probe")
    legacyManager._ensure_self_model_module()
    legacyManager._ensure_relation_module()

    assert len(loggerProbe.messages) >= 4, loggerProbe.messages


def testSqliteWholeModuleRebindingStillControlsStorage(monkeypatch, tmp_path):
    class SqliteProbe:
        Row = object()
        OperationalError = sqlite3.OperationalError
        connect = staticmethod(sqlite3.connect)

    monkeypatch.setattr(managerModule, "sqlite3", SqliteProbe)
    reboundManager = managerModule.MemoryManager(
        db_path=str(tmp_path / "sqlite-probe.db"), enable_buffer=False
    )
    try:
        assert reboundManager.searchMemoriesFulltext("no-such-row") == []
        assert reboundManager._persist_conn.row_factory is SqliteProbe.Row
    finally:
        reboundManager.close()


def testRuntimeUsesLegacyFacadeEventBus(legacyManager, monkeypatch):
    class BusProbe:
        def __init__(self) -> None:
            self.published: list[tuple] = []

        def publish(self, *args, **kwargs) -> None:
            self.published.append((args, kwargs))

        def get_subscribers(self, _eventName):
            return (object(),)

    bus = BusProbe()
    monkeypatch.setattr(managerModule, "get_event_bus", lambda: bus)

    legacyManager._publishMemoryEvent("memory_probe", {"value": 1})
    assert bus.published == [
        (("memory_probe", {"value": 1}), {"source": "memory_manager"})
    ]
    assert legacyManager._memoryBusHandlerCount() == len(MemoryEventName.ALL)
