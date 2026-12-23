# -*- coding: utf-8 -*-
"""未修复项清单 Knowledge / 记忆 / 认知 F-06～F-17 收口守卫。

覆盖：
- F-06 记忆层双持久化：manager 不再构造空 JSON MemoryStorage、compression 死 storage
  辅助退役、召回索引删除/改写统一同步；
- F-08 读面遗留：mergeIntoLegacy 与零调用 tenantDistribution 退役；
- F-14/F-15 死符号退役 + 擦除喉单点接线；
- F-16 性能：门禁按 store 缓存、投影条目锁分片有界、SPARQL 键在 store 锁内计算；
- F-17 卫生：密钥 chmod 失败诚实报错、knowledge 包文档、未用局部变量清理。
"""
from __future__ import annotations

import inspect
import pathlib

import pytest

REPO = pathlib.Path(__file__).resolve().parents[3]


def test_memory_manager_no_longer_builds_empty_json_storage(tmp_path):
    from neurova.cognitive_layers.memory_layer.manager import MemoryManager
    from neurova.mem_core import MemCore

    manager = MemoryManager(
        db_path=str(tmp_path / "main.db"),
        agent_id="knowledge-guard",
        enable_buffer=False,
    )
    try:
        assert not hasattr(manager, "storage"), "MemoryManager 不得再暴露空 JSON storage"
        assert not hasattr(manager, "_init_storage"), "_init_storage JSON 装配点必须退役"
        assert not (tmp_path / "memory_storage").exists(), (
            "manager 构造不得再创建空的 memory_storage JSON 目录"
        )
        assert manager.persistenceDbPath(), "SQLite 持久库仍是唯一正文落点"
    finally:
        manager.close()

    assert not hasattr(MemCore, "storage"), "MemCore 不得再代理空 JSON storage"
    agent_source = (REPO / "neurova" / "agent_core.py").read_text(encoding="utf-8")
    assert "storage=self.storage" not in agent_source, (
        "agent_core 不得再把空 storage 传给 SleepConsolidation"
    )


def test_memory_compressor_has_no_empty_storage_fallback():
    from neurova.cognitive_layers.memory_layer import compression

    initParams = inspect.signature(compression.MemoryCompressor.__init__).parameters
    assert "storage" not in initParams, "MemoryCompressor 不得再收空 storage 注入"
    assert "storage" not in inspect.signature(
        compression.get_memory_compressor
    ).parameters, "get_memory_compressor 不得再转发 storage"
    assert not hasattr(compression.MemoryCompressor, "_get_old_memories"), (
        "删空 JSON 库的旧记忆读取 helper 必须退役"
    )
    assert not hasattr(compression.MemoryCompressor, "_cleanup_compressed"), (
        "对空 JSON 库 delete 是空操作的清理 helper 必须退役"
    )


def test_memory_recall_indexes_sync_on_delete_and_content_change(tmp_path):
    from neurova.cognitive_layers.memory_layer.manager import MemoryManager

    class FakeVectorStore:
        def __init__(self):
            self.removed = []
            self.indexed = []

        def remove_documents(self, predicate):
            self.removed.append(predicate)

        def index_memories(self, items, incremental=True):
            self.indexed.extend(items)

    manager = MemoryManager(
        db_path=str(tmp_path / "index.db"),
        agent_id="index-guard",
        enable_buffer=False,
    )
    try:
        memId = manager.remember("唯一记忆 同步测试", importance=50.0)
        recallStore = FakeVectorStore()
        runtimeStore = FakeVectorStore()
        manager._vector_stores = {"scope": recallStore}
        manager._runtime_vector_store = runtimeStore

        assert manager.forget(memId, soft=False) is True
        assert recallStore.removed, "硬删必须从按作用域缓存的召回向量库摘除该 id"
        assert runtimeStore.removed, "硬删必须从运行期向量库摘除该 id"

        anotherId = manager.remember("原始内容 旧词面", importance=50.0)
        recallStore2 = FakeVectorStore()
        runtimeStore2 = FakeVectorStore()
        manager._vector_stores = {"scope": recallStore2}
        manager._runtime_vector_store = runtimeStore2

        assert manager.update_memory(anotherId, content="更新内容 新词面") is True
        assert recallStore2.removed, "内容变更必须摘除按作用域向量库的旧向量"
        assert runtimeStore2.removed and runtimeStore2.indexed, (
            "内容变更必须摘旧并重灌运行期向量库"
        )
    finally:
        manager.close()


def test_knowledge_legacy_read_surface_removed():
    from neurova.knowledge.foundation import read_surface

    assert not hasattr(read_surface, "mergeIntoLegacy"), (
        "已被设计否证的两池交织入口 mergeIntoLegacy 必须退役"
    )


def test_quality_and_swarm_zero_call_tenant_distribution_retired():
    from neurova.agent.swarm_event_store import SwarmEventStore
    from neurova.quality.outcome_store import ConversationQualityStore

    assert not hasattr(ConversationQualityStore, "tenantDistribution"), (
        "零调用的会话质量租户分布读面必须退役"
    )
    assert not hasattr(SwarmEventStore, "tenantDistribution"), (
        "零调用的蜂群事件租户分布读面必须同批退役（R5）"
    )


def test_dead_knowledge_memory_symbols_retired():
    from neurova.cognitive_layers.growth_layer import analyzer
    from neurova.cognitive_layers.memory_layer import isolation, moe_router, models
    from neurova.knowledge import document_pipeline, share_segment
    from neurova.knowledge.ontology import accountability

    retired = {
        "growth_layer.get_growth_analyzer": (analyzer, "get_growth_analyzer"),
        "growth_layer.reset_growth_analyzer": (analyzer, "reset_growth_analyzer"),
        "growth_layer.reset_all_growth_analyzers": (analyzer, "reset_all_growth_analyzers"),
        "moe_router.QueryTags": (moe_router, "QueryTags"),
        "moe_router.ProcessedResults": (moe_router, "ProcessedResults"),
        "models.MetaTrace": (models, "MetaTrace"),
        "isolation.get_default_isolation": (isolation, "get_default_isolation"),
        "isolation.create_isolation": (isolation, "create_isolation"),
        "isolation.DEFAULT_ISOLATION": (isolation, "DEFAULT_ISOLATION"),
        "share_segment.tenantOfSegment": (share_segment, "tenantOfSegment"),
        "accountability._jsonSafe": (accountability, "_jsonSafe"),
        "document_pipeline._pageFor": (document_pipeline, "_pageFor"),
    }
    present = [name for name, (module, attr) in retired.items() if hasattr(module, attr)]
    assert present == [], f"零消费死符号仍可见：{present}"


def test_erasure_single_entrypoint_is_wired_in_repository(tmp_path, monkeypatch):
    from neurova.knowledge.foundation import erasure
    from neurova.knowledge import repository as repositoryModule

    assert hasattr(erasure, "eraseEntryInAuthority")
    assert hasattr(erasure, "isComplete")

    calls = []
    real = repositoryModule.eraseEntryInAuthority

    def spy(store, knowledgeId, reason=""):
        calls.append(knowledgeId)
        return real(store, knowledgeId, reason=reason)

    monkeypatch.setattr(repositoryModule, "eraseEntryInAuthority", spy)
    repo = repositoryModule.KnowledgeRepository(str(tmp_path / "kb"))
    created = repo.create_knowledge(
        "default", "擦除喉接线测试", "需要被擦除的正文", owner_user_id="u1"
    )
    knowledgeId = created["knowledge_id"] if isinstance(created, dict) else created
    report = repo.purge_knowledge("default", knowledgeId, reason="guard")
    assert calls == [knowledgeId], "repository 必须经唯一擦除喉 eraseEntryInAuthority"
    assert report["complete"] is True


def test_production_admission_gate_cached_per_store_and_profile():
    from neurova.knowledge.foundation.admission import productionAdmissionGate
    from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore

    store = KnowledgeFactStore(":memory:")
    try:
        first = productionAdmissionGate(store, toolVersion="guard")
        second = productionAdmissionGate(store, toolVersion="guard")
        assert first is second, "同一 store/toolVersion 不得每次重建整副门禁"

        packImport = productionAdmissionGate(
            store, toolVersion="guard", profile="pack_import"
        )
        assert packImport is not first, "不同 profile 仍需独立门禁"
    finally:
        store.close()


def test_graph_projection_cache_entry_locks_are_bounded():
    from neurova.knowledge.ontology.graph_projection_cache import (
        ENTRY_LOCK_SHARD_COUNT,
        GraphProjectionCache,
    )

    cache = GraphProjectionCache(capacity=4)
    for index in range(500):
        cache._entryLock(("tenant", f"agent-{index}", False))
    assert len(cache._entryLocks) == ENTRY_LOCK_SHARD_COUNT <= 128, (
        "条目锁必须固定分片，不能随 tenant/agent 组合无界增长"
    )


def test_sparql_cache_key_is_computed_under_store_lock(tmp_path, monkeypatch):
    from neurova.knowledge.foundation.admission import (
        AdmissionRequest,
        productionAdmissionGate,
    )
    from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
    from neurova.knowledge.ontology import sparql_query
    from neurova.knowledge.ontology.query_cache import SparqlProjectionCache
    from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

    class TrackingLock:
        def __init__(self, inner):
            self._inner = inner
            self.depth = 0

        def __enter__(self):
            self.depth += 1
            return self._inner.__enter__()

        def __exit__(self, excType, exc, tb):
            try:
                return self._inner.__exit__(excType, exc, tb)
            finally:
                self.depth -= 1

        def acquire(self, *args, **kwargs):
            return self._inner.acquire(*args, **kwargs)

        def release(self):
            return self._inner.release()

    store = KnowledgeFactStore(str(tmp_path / "sparql.db"))
    try:
        registry = OntologyTermRegistry(store)
        registry.register("linked", "relation")
        gate = productionAdmissionGate(store)
        content = "设备A linked 设备B"
        gate.admit(AdmissionRequest(
            agentId="default", subjectLabel="设备A", predicateTermId="linked",
            objectTerm="设备B", content=content,
            assertions=[{"actorType": "pipeline", "actorId": "unit",
                         "mediumRef": "unit:test", "statementText": content}],
        ))
        store._lock = TrackingLock(store._lock)
        depths = []
        original = SparqlProjectionCache.buildKey

        def traced(self, storeArg, *args, **kwargs):
            depths.append(getattr(storeArg._lock, "depth", 0))
            return original(self, storeArg, *args, **kwargs)

        monkeypatch.setattr(SparqlProjectionCache, "buildKey", traced)
        query = ("PREFIX kbg: <https://neurova.local/knowledge/>"
                 " SELECT ?s ?o WHERE { ?s kbg:linked ?o }")
        result = sparql_query.runSparqlQuery(
            store, query, agentId="default", tenantId="default"
        )
        assert result["rows"], "前提未成立：查询没有命中事实"
        assert depths and min(depths) > 0, (
            "SPARQL 缓存键必须在 store._lock 内计算，才能与图快照同一快照"
        )
    finally:
        store.close()


def test_memory_encryption_key_chmod_failure_is_honest(tmp_path, monkeypatch):
    from neurova.cognitive_layers.memory_layer import security
    from neurova.core.data_root import DATA_ROOT_ENV

    monkeypatch.setenv(DATA_ROOT_ENV, str(tmp_path))
    keyPath = tmp_path / security._ENCRYPTION_KEY_FILENAME

    def failChmod(*_args, **_kwargs):
        raise OSError("chmod denied")

    monkeypatch.setattr(security.os, "chmod", failChmod)
    with pytest.raises(RuntimeError) as excInfo:
        security._load_or_create_encryption_key()
    assert "权限" in str(excInfo.value) or "chmod" in str(excInfo.value), (
        f"chmod 失败必须点名原因，实际: {excInfo.value}"
    )
    assert not keyPath.exists(), "收紧权限失败后不得留下权限不安全的密钥文件"


def test_knowledge_package_docstring_is_real():
    import neurova.knowledge as knowledge

    doc = knowledge.__doc__ or ""
    assert doc.strip(), "knowledge 包必须有真实包文档"
    assert "Auto-restored" not in doc and ".pyc" not in doc, (
        "字节码恢复痕迹不得留在包文档里"
    )
