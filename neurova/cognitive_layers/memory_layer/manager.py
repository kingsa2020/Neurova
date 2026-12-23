from __future__ import annotations

"""MemoryManager 公共 façade：保留构造装配、旧导入与补丁接缝。"""

import datetime
import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager as contextmanager
from contextvars import ContextVar as ContextVar
from typing import Any, Dict, List, Optional, Tuple
from neurova.core.content_identity import normalized_key as normalized_key
from neurova.core.logger import get_logger
from neurova.knowledge.foundation.storage_fence import assertNotUnderProductionMemory
from neurova.cognitive_layers.memory_layer import (
    manager_cognition as _cognitionModule,
    manager_emotion as _emotionModule,
    manager_graph as _graphModule,
    manager_ingest as _ingestModule,
    manager_lifecycle as _lifecycleModule,
    manager_recall as _recallModule,
    manager_registry as _registryModule,
    manager_scope as _scopeModule,
    manager_storage as _storageModule,
)
from neurova.cognitive_layers.memory_layer.bus_event import MemoryEventName as MemoryEventName
from neurova.cognitive_layers.memory_layer.manager_compat import (
    ManagerLoggerProxy,
    resolveManagerSymbol,
)
from neurova.cognitive_layers.memory_layer.manager_cognition import MemoryCognitionMixin
from neurova.cognitive_layers.memory_layer.manager_emotion import MemoryEmotionMixin
from neurova.cognitive_layers.memory_layer.manager_graph import MemoryGraphMixin
from neurova.cognitive_layers.memory_layer.manager_ingest import (
    MemoryIngestMixin,
    _coerce_validity_moment as _coerce_validity_moment,
    _ingest_memory_id as _ingest_memory_id,
    _labelValue as _labelValue,
    _parse_import_ts as _parse_import_ts,
)
from neurova.cognitive_layers.memory_layer.manager_lifecycle import (
    MemoryLifecycleMixin,
    _STAGE_STRING_TO_ENUM as _STAGE_STRING_TO_ENUM,
    _map_lifecycle_stage as _map_lifecycle_stage,
)
from neurova.cognitive_layers.memory_layer.manager_recall import (
    MemoryRecallMixin,
    _filter_by_category as _filter_by_category,
    _is_valid_category as _is_valid_category,
)
from neurova.cognitive_layers.memory_layer.manager_registry import (
    _default_db_path_for as _default_db_path_for,
    _manager_lock as _manager_lock,
    _managers as _managers,
    get_memory_manager as get_memory_manager,
)
from neurova.cognitive_layers.memory_layer.manager_runtime import MemoryRuntimeMixin
from neurova.cognitive_layers.memory_layer.manager_scope import (
    MemoryScopeMixin,
    _scope_var as _scope_var,
    clear_memory_request_scope as clear_memory_request_scope,
)
from neurova.cognitive_layers.memory_layer.manager_stats import MemoryStatsMixin
from neurova.cognitive_layers.memory_layer.manager_storage import (
    MEMORY_BODY_DOMAIN as MEMORY_BODY_DOMAIN,
    MemoryStorageMixin,
    _MEMORIES_FTS_TRIGGERS as _MEMORIES_FTS_TRIGGERS,
    _hasColumn as _hasColumn,
    _memory_hot_limit as _memory_hot_limit,
    _migrateBodyAssociationCues as _migrateBodyAssociationCues,
    _migrateBodyCueAttempts as _migrateBodyCueAttempts,
    _migrateBodyEmbedding as _migrateBodyEmbedding,
    _migrateBodyFulltext as _migrateBodyFulltext,
    _migrateBodyShareGroups as _migrateBodyShareGroups,
    _migrateBodyValidityWindow as _migrateBodyValidityWindow,
    _row_embedding as _row_embedding,
    _row_origin as _row_origin,
)
from neurova.cognitive_layers.memory_layer.models import (
    EmotionType as EmotionType,
    LifecycleStage as LifecycleStage,
    Memory,
    MemoryCategory as MemoryCategory,
    MemoryOrigin as MemoryOrigin,
    MemoryPerspective as MemoryPerspective,
    MemoryType as MemoryType,
)
from neurova.core.event_bus import get_event_bus as get_event_bus
__all__ = (
    "MemoryManager", "get_memory_manager", "clear_memory_request_scope", "_ingest_memory_id",
    "_parse_import_ts", "_labelValue", "_coerce_validity_moment", "_is_valid_category",
    "_filter_by_category", "_map_lifecycle_stage", "_STAGE_STRING_TO_ENUM", "MEMORY_BODY_DOMAIN",
    "_MEMORIES_FTS_TRIGGERS", "_hasColumn", "_memory_hot_limit", "_migrateBodyAssociationCues",
    "_migrateBodyCueAttempts", "_migrateBodyEmbedding", "_migrateBodyFulltext", "_migrateBodyShareGroups",
    "_migrateBodyValidityWindow", "_row_embedding", "_row_origin", "_scope_var", "_default_manager",
    "_managers", "_manager_lock", "_default_db_path_for", "get_event_bus", "sqlite3", "json",
    "datetime", "time", "normalized_key", "contextmanager", "ContextVar", "Any", "MemoryEventName",
    "EmotionType", "LifecycleStage", "MemoryCategory", "MemoryOrigin", "MemoryPerspective", "MemoryType",
)
logger = get_logger(__name__)

for _domainModule in (
    _emotionModule, _cognitionModule, _graphModule, _storageModule,
    _ingestModule, _recallModule, _lifecycleModule, _scopeModule,
):
    _domainModule.logger = ManagerLoggerProxy(_domainModule.logger)
_LEGACY_SYMBOL_ORIGINALS = {
    name: globals()[name]
    for name in (
        "_ingest_memory_id", "_parse_import_ts", "_labelValue",
        "_coerce_validity_moment", "_is_valid_category", "_filter_by_category",
        "_map_lifecycle_stage", "_STAGE_STRING_TO_ENUM", "_scope_var",
        "_managers", "_manager_lock", "_default_db_path_for",
        "get_event_bus", "sqlite3",
    )
}
_LEGACY_SYMBOL_ORIGINALS["_default_manager"] = _registryModule._default_manager
_default_manager: Optional["MemoryManager"]

_DEFAULT_DB_SENTINEL = "\x00__agent_workspace__"


def __getattr__(name: str):
    if name == "_default_manager":
        return _registryModule._default_manager
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class MemoryManager(
    MemoryEmotionMixin,
    MemoryCognitionMixin,
    MemoryGraphMixin,
    MemoryStorageMixin,
    MemoryIngestMixin,
    MemoryRecallMixin,
    MemoryLifecycleMixin,
    MemoryScopeMixin,
    MemoryStatsMixin,
    MemoryRuntimeMixin,
):
    """记忆管理器 Facade — 通过 EventBus 路由到各子模块"""

    def __init__(
        self,
        db_path: str = _DEFAULT_DB_SENTINEL,
        agent_id: str = "default",
        neuser_id: str = "default",
        user_id: str = "default",
        enable_buffer: bool = True,
    ):
        # 空路径仍是显式的非法输入（P-4 的判据不变），"没给"另由哨兵承载。
        if not db_path:
            raise ValueError("db_path must not be empty")
        # 裸文件名 `neurova_memory.db` 曾当默认值，persist 库随之随 CWD 散落五处
        # （仓库根那份攒了 71,831 行测试数据）。默认落点改为按 agent 工作区推导，
        # 与 `get_memory_manager` 同源——同一件事不允许有两套推导。
        if db_path == _DEFAULT_DB_SENTINEL:
            db_path = resolveManagerSymbol(globals(), "_default_db_path_for")(agent_id)
        assertNotUnderProductionMemory(db_path, "主记忆库")
        if not str(db_path).startswith(":memory:") and os.path.dirname(str(db_path)):
            os.makedirs(os.path.dirname(str(db_path)), exist_ok=True)
        self._db_path = db_path
        self._agent_id = agent_id
        self._neuser_id = neuser_id
        self._user_id = user_id
        self._enable_buffer = enable_buffer
        # 事件不再发进私有总线实例（§6-12）：投递走共享单例 `get_event_bus()`，
        # 这里只留本 manager 自己的发射计数，供 `get_stats()` 的 `bus_events` 读。
        self._memoryEventsPublished = 0
        self._started = False
        # P1-10 残留实装：共享组可见性的读者组解析器（core 不 import auth，
        # 由 API/agent 装配层注入；未接线＝无组＝共享组行不可见，fail-closed）
        self._shared_group_resolver = None

        # 内部存储（简易实现，子模块可覆盖）
        self._memories: Dict[str, Memory] = {}
        # 内容门索引（011）：作用域三元组 + 归一化内容键 → 既有记忆 id
        self._content_index: Dict[Tuple[str, str, str, str], str] = {}
        self._content_index_ready = False
        self._counter = 0
        self._embeddingAbsentWarned = False   # 引擎缺席只报一次，免得每条写入刷警告
        self._lock = threading.RLock()
        self._last_decay_at: Optional[float] = None   # 节流：上次 run_decay_cycle 的 monotonic 时间戳
        self._decay_cursor: int = 0                   # 轮询：有界衰减的游标
        # 联想线索（TM-2a）：存储只在 persist 库初始化成功后装配（见 _initPersistDb），
        # 这里先落 None，保证 remember / 统计面在库缺失时也不会撞 AttributeError。
        self._associationCues = None
        # 联想线索的向量通道（批 C-1）：与存储同时装配，缺库即整条通道不点火
        self._cueChannel = None
        # 重启重建倒排用的整片映射 `memory_id → [线索文本]`，装载一次即释放
        self._cueTextsByMemory: Dict[str, List[str]] = {}

        # 子模块引用（延迟初始化）
        # 运行期增量维护的向量库（MoE 路由器自建的那个，见
        # register_runtime_vector_store）；未起 MoE 时为 None
        self._runtime_vector_store = None
        self._emotion_analyzer = None
        self._auto_classifier = None
        self._conversation_buffer = None  # 受 enable_buffer 控制,下方按需初始化
        self._conflict_detector = None
        self._relation_manager = None
        self._sleep_consolidation = None
        self._explainability_manager = None
        self._forgetting_recovery = None
        self._emotion_conduction = None
        # Bug 5 修复: _write_queue 必须在 __init__ 中初始化为 MemoryWriteQueue 实例
        # 原代码 self._write_queue = None 后从未赋值, 导致 flush_buffer 永远返回 0
        try:
            from neurova.cognitive_layers.memory_layer.conversation_buffer import MemoryWriteQueue
            self._write_queue = MemoryWriteQueue(
                agent_id=agent_id, memory_manager=self,
            )
        except Exception as e:
            logger.warning("MemoryWriteQueue init failed (fallback to None): %s", e)
            self._write_queue = None
        # Bug 9 修复: 共享 ThreadPoolExecutor 限制并发线程数,
        # 原实现 _extract_dependency_async 每次 remember 都新建 Thread, 高频调用会创建无限线程
        from concurrent.futures import ThreadPoolExecutor
        self._dependency_executor = ThreadPoolExecutor(
            max_workers=min(4, (os.cpu_count() or 2)),
            thread_name_prefix="mem-dep",
        )
        # EKI 模块（阶段2委托）；Sleep 委托已随 SleepModule 退役（教义第 7 条）
        self._eki_module = None
        self._eki_enabled = False

        # 全量模块委托（阶段10）
        self._buffer_module = None
        self._classifier_module = None
        self._conflict_module = None
        self._explainability_module = None
        self._meta_cognition_module = None
        self._relation_module = None
        self._graph_traversal = None
        self._self_model_module = None
        self._self_manager_module = None
        self._tkg_module = None
        # 底座事实库句柄：时序事实的唯一权威（None = 用生产单例，见 TKGModule._store）
        self._factStore = None
        self._working_memory_module = None
        self._forgetting_recovery_module = None
        self._auto_context_module = None

        # 情感模块（立即初始化）
        from neurova.cognitive_layers.memory_layer.modules.emotion_module import EmotionModule

        self._emotion_module = EmotionModule(db_path=db_path)
        self._emotion_module.init()

        # SQLite 持久化（记忆跨重启保留）——正文唯一权威落点，
        # 不再旁挂空的 JSON MemoryStorage（审计 Knowledge F-06）。
        self._init_persistence_db()
        self._load_from_db()

        # ConversationBuffer (受 enable_buffer 控制; 关闭时跳过以降低开销/便于测试隔离)
        if self._enable_buffer:
            try:
                from neurova.cognitive_layers.memory_layer.conversation_buffer import ConversationBuffer

                self._conversation_buffer = ConversationBuffer()
                logger.debug("ConversationBuffer initialized")
            except Exception as e:
                logger.warning("ConversationBuffer init failed: %s", e)
                self._conversation_buffer = None

        # 统计
        self._stats = {
            "total_memories": len(self._memories),
            "recall_count": 0,
            "remember_count": 0,
            # 工单 012：未知类型写入的可见计数（0 才是正常态）
            "unknown_memory_type_count": 0,
            # Issue #68：分类闭环的可见计数。
            # auto_classified_count 长期为 0 = "自动分类没接线"（本次修复前的现状）；
            # unknown_category_count 与 unknown_memory_type_count 同纪律：非法分类
            # 回落 GENERAL 时留痕 + 计数，不静默换成 general。
            "auto_classified_count": 0,
            "auto_classify_declared_skipped_count": 0,
            "unknown_category_count": 0,
        }

        logger.info(
            f"MemoryManager initialized: agent_id={agent_id}, neuser_id={neuser_id}, "
            f"user_id={user_id}, enable_buffer={self._enable_buffer}, "
            f"memories_loaded={len(self._memories)}"
        )
    # 门面入参别名表：键是权威字段名，值是它被叫过的写法（端点/前端/旧桥各一种）。
    # 写成表而不是三串 if：加一个别名是加一行，不是加一个分支。
    _TKG_FIELD_ALIASES = {
        "subject": ("subject", "entity"),
        "predicate": ("predicate", "relation", "attribute"),
        "obj": ("obj", "object", "value"),
    }

    def __repr__(self) -> str:
        return f"MemoryManager(agent_id={self._agent_id!r}, memories={len(self._memories)})"
