"""MemoryManager 存储、持久化、装载与索引工具族。"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from typing import Any, Dict, List, Optional, Set, Tuple

from neurova.cognitive_layers.memory_layer.manager_compat import resolveManagerSymbol
from neurova.cognitive_layers.memory_layer.models import (
    EmotionType,
    LifecycleStage,
    Memory,
    MemoryCategory,
    MemoryOrigin,
    MemoryType,
)
from neurova.cognitive_layers.memory_layer.temperature import apply_recall_gain
from neurova.core import sql_like
from neurova.core import vector_math
from neurova.core.db_migration import migrate as applyMigrations, register_migration
from neurova.core.logger import get_logger
from neurova.knowledge.foundation.storage_fence import assertNotUnderProductionMemory

logger = get_logger(__name__)

__all__ = ["MemoryStorageMixin", "MEMORY_BODY_DOMAIN", "sqlite3"]


def _memory_hot_limit() -> int:
    """热层装载上限（批二温度分层）：env `NEUROVA_MEMORY_HOT_LIMIT` 优先，
    其次记忆设置 `recall.hot_limit`（D7 自动调参可写），缺省 500；
    0 = 关闭分层（全量同步装载）。钳制 [0, 10_000_000]。
    """
    raw = (os.environ.get("NEUROVA_MEMORY_HOT_LIMIT") or "").strip()
    n: Optional[int] = None
    try:
        if raw:
            n = int(raw)
    except ValueError:
        n = None
    if n is None:
        try:
            from neurova.cognitive_layers.memory_layer.settings_config import (
                get_memory_settings,
            )

            n = int(get_memory_settings().get("recall.hot_limit", 500))
        except Exception:
            n = 500
    return max(0, min(int(n), 10_000_000))



def _row_origin(row) -> "MemoryOrigin":
    """从 SQLite 行安全读取 origin（P1-9）：列缺失（未迁移旧库快照）→ AGENT，
    值非法 → UNTRUSTED（fail-safe，绝不升权）。"""
    try:
        val = row["origin"]
    except (IndexError, KeyError):
        return MemoryOrigin.AGENT
    try:
        return MemoryOrigin(val)
    except (ValueError, KeyError):
        return MemoryOrigin.UNTRUSTED


def _row_embedding(row) -> "Optional[List[float]]":
    """从正文行安全取向量（v2 前的旧库无此列 → None，不炸装载路径）。"""
    try:
        raw = row["embedding"]
    except (IndexError, KeyError):
        return None
    if not raw:
        return None
    try:
        vector = json.loads(raw)
    except (ValueError, TypeError):
        return None
    # 存量行里可能躺着引擎缺档期写下的全零：那不是向量，是"当时没算出来"。当"有向量"
    # 交给召回，余弦恒 0、看上去只是"不相似"，缺陷在读数里再也看不见。
    return None if vector_math.isZeroVector(vector) else vector


#: 正文库的 schema 版本域（`core/db_migration.py` 的注册表域；引擎那份第二库已并入这里）
MEMORY_BODY_DOMAIN = "memory"


#: 正文全文影子的三条触发器。触发器是「索引跟着正文走」的唯一机制——
#: 少了它，写入侧照常落库而检索恒空，正是本轮之前那条「FTS 表存在但从不命中」的形态。
_MEMORIES_FTS_TRIGGERS = (
    """
    CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
        INSERT INTO memories_fts(rowid, content) VALUES (new.rowid, new.content);
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
        DELETE FROM memories_fts WHERE rowid = old.rowid;
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE ON memories BEGIN
        DELETE FROM memories_fts WHERE rowid = old.rowid;
        INSERT INTO memories_fts(rowid, content) VALUES (new.rowid, new.content);
    END
    """,
)



def _hasColumn(conn, table: str, column: str) -> bool:
    return any(row[1] == column for row in conn.execute('PRAGMA table_info("%s")' % table))



def _migrateBodyEmbedding(conn) -> None:
    """memory 域 v2：正文库补 embedding 列。

    向量此前只长在认知引擎自建的第二库里（实测 0 行），落盘即与正文无关。
    """
    if not _hasColumn(conn, "memories", "embedding"):
        conn.execute("ALTER TABLE memories ADD COLUMN embedding TEXT")



def _migrateBodyFulltext(conn) -> None:
    """memory 域 v3：正文库长出 trigram 全文影子、三条触发器，并回填存量行。

    分词器必须是 trigram：`unicode61` 把整段中文当一个 token，实测对文本里
    本来就存在的中文子串恒 0 命中——「建了 FTS 表」不等于「能检索」。
    回填不可省：触发器只管将来的写入，存量记忆若不一次入索引就永远检索不到。
    """
    try:
        conn.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5("
            "content, tokenize='%s')" % sql_like.FTS_TOKENIZER
        )
    except resolveManagerSymbol(globals(), "sqlite3").OperationalError as exc:
        logger.warning(
            "本 SQLite 无 FTS5 模块（%s）——正文检索恒走 LIKE 子串分支，全文排序不可用", exc
        )
        return
    for triggerSql in _MEMORIES_FTS_TRIGGERS:
        conn.execute(triggerSql)
    conn.execute(
        "INSERT OR IGNORE INTO memories_fts(rowid, content)"
        " SELECT rowid, content FROM memories"
    )
    indexed = conn.execute("SELECT COUNT(*) FROM memories_fts").fetchone()[0]
    logger.info("正文库全文影子就绪：%d 行已入索引（%s）", indexed, sql_like.FTS_TOKENIZER)



register_migration(2, _migrateBodyEmbedding, domain=MEMORY_BODY_DOMAIN)

register_migration(3, _migrateBodyFulltext, domain=MEMORY_BODY_DOMAIN)



def _migrateBodyAssociationCues(conn) -> None:
    """memory 域 v4：联想线索表 `memory_cues`（TM-2a，批 A）。

    与 `memories` 同库（persist 伴生库），不另起第六个存储；经 `register_migration`
    入册而非只写 `IF NOT EXISTS`（AGENTS.md §3 SQLite 条）——本域的迁移**确实在跑**：
    `_initPersistDb` 里 `applyMigrations(conn, MEMORY_BODY_DOMAIN)` 是唯一咽喉（实测新库
    user_version 由 0 升到 3，`memories_fts` 随之长出），v4 走同一条路。

    两条索引各有消费方：按 `memory_id` 取一条记忆的线索；按作用域三元组整片装载
    （重启重建倒排）。线索的**写入键** `(memory_id, norm_key)` 由存储层幂等保证，
    不靠 DB 唯一约束——同键重复派生必须无声收敛，而不是报错阻断记忆写入。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS memory_cues (
            cue_id TEXT PRIMARY KEY,
            memory_id TEXT NOT NULL,
            cue_text TEXT NOT NULL,
            cue_kind TEXT NOT NULL DEFAULT 'hypernym',
            cue_source TEXT NOT NULL DEFAULT 'rule',
            confidence REAL NOT NULL DEFAULT 0.0,
            norm_key TEXT NOT NULL,
            agent_id TEXT NOT NULL DEFAULT 'default',
            neuser_id TEXT NOT NULL DEFAULT 'default',
            user_id TEXT NOT NULL DEFAULT 'default',
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_cue_memory ON memory_cues(memory_id)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_cue_scope ON memory_cues(agent_id, neuser_id, user_id)"
    )



register_migration(4, _migrateBodyAssociationCues, domain=MEMORY_BODY_DOMAIN)



def _migrateBodyCueAttempts(conn) -> None:
    """memory 域 v5：联想线索**生成尝试账** `memory_cue_attempts`（批 C-2）。

    为什么必须有这张表：用户裁丙＝生成侧不设调用上限，那么「一轮做完」的判据
    不能是「写没写进线索」——模型合法地判断某行不值得给线索时（提示词第 5 条明令
    不要凑数），那一行若不算处理过，就会被每个空闲窗口重新捞出来重问，
    于是不设上限真的变成无界烧钱。记一次尝试即封账；只有**调用失败/坏输出/超时**
    的行才留队重来。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS memory_cue_attempts (
            memory_id TEXT PRIMARY KEY,
            agent_id TEXT NOT NULL DEFAULT 'default',
            attempted_at TEXT NOT NULL,
            cues_written INTEGER NOT NULL DEFAULT 0,
            outcome TEXT NOT NULL DEFAULT 'empty'
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_cue_attempt_agent ON memory_cue_attempts(agent_id)"
    )



register_migration(5, _migrateBodyCueAttempts, domain=MEMORY_BODY_DOMAIN)



def _migrateBodyShareGroups(conn) -> None:
    """memory 域 v6：`memories.share_group_ids` 列（P1-10 残留实装）。

    共享组可见性的持久化列（JSON 数组文本）：写入侧 `remember(shared=,
    share_group_ids=)` 落列；读侧仲裁器按"行共享组 ∩ 读者组"放行跨第 2/3 层
    可见。旧行缺列由 DEFAULT '[]' 兜底（无共享组＝原三层语义不变）。
    """
    try:
        conn.execute("ALTER TABLE memories ADD COLUMN share_group_ids TEXT NOT NULL DEFAULT '[]'")
    except resolveManagerSymbol(globals(), "sqlite3").OperationalError as exc:
        # 列已在（同批重跑/并发初始化）——幂等放行；其余错误如实上抛
        if "duplicate column" not in str(exc).lower():
            raise



register_migration(6, _migrateBodyShareGroups, domain=MEMORY_BODY_DOMAIN)



def _migrateBodyValidityWindow(conn) -> None:
    """memory 域 v7：`memories.valid_from/valid_until` 列（C6，对照批）。

    fact 级有效期窗口（可空 TEXT ISO 串）：NULL＝永远有效，旧行为零变化。
    判活谓词单点在 `Memory.isVisibleAt`——检索面（recall/全文）共用同一
    Python 谓词，不在 SQL 里各写一份时间判断（防口径漂移）。
    """
    for column in ("valid_from", "valid_until"):
        try:
            conn.execute("ALTER TABLE memories ADD COLUMN %s TEXT" % column)
        except resolveManagerSymbol(globals(), "sqlite3").OperationalError as exc:
            # 列已在（同批重跑/并发初始化）——幂等放行；其余错误如实上抛
            if "duplicate column" not in str(exc).lower():
                raise



register_migration(7, _migrateBodyValidityWindow, domain=MEMORY_BODY_DOMAIN)


def _migrateBodyEventTimestamps(conn) -> None:
    """memory 域 v8：`memories.occurred_at/mentioned_at` 双时间戳（T1）。

    occurred_at=事件发生时间（可空 TEXT ISO 串，T2 temporal 通道的时间窗
    基准、W1 抽取档写显式表述）；mentioned_at=记录时间（缺省=写入时刻）。
    存量回填退化形态：两列 COALESCE 到 created_at（逐行按行内数据补，
    不跨行聚合）。新列是行级属性，随三元组继承隔离。
    """
    for column in ("occurred_at", "mentioned_at"):
        try:
            conn.execute("ALTER TABLE memories ADD COLUMN %s TEXT" % column)
        except resolveManagerSymbol(globals(), "sqlite3").OperationalError as exc:
            if "duplicate column" not in str(exc).lower():
                raise
    conn.execute(
        "UPDATE memories SET mentioned_at = COALESCE(mentioned_at, created_at),"
        " occurred_at = COALESCE(occurred_at, created_at)"
    )


register_migration(8, _migrateBodyEventTimestamps, domain=MEMORY_BODY_DOMAIN)


def _migrateStandingAnswers(conn) -> None:
    """memory 域 v9：`standing_answers` 常驻答案表（C3）。

    主键=（agent_id, neuser_id, user_id, chat_scope, question_signature）五元组——
    缺任一作用域列即建表失败（本卡隔离基线）；无 shared 列（管理员/属主的常驻
    答案不自动共享，行级隔离）。读取路径是纯 DB read（C3 经济学）。
    """
    conn.execute(
        """CREATE TABLE IF NOT EXISTS standing_answers (
            agent_id TEXT NOT NULL,
            neuser_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            chat_scope TEXT NOT NULL,
            question_signature TEXT NOT NULL,
            question TEXT NOT NULL,
            answer TEXT NOT NULL,
            based_on TEXT NOT NULL DEFAULT '[]',
            refreshed_at TEXT,
            created_at TEXT,
            updated_at TEXT,
            PRIMARY KEY (agent_id, neuser_id, user_id, chat_scope, question_signature)
        )"""
    )


def _migrateStandingAnswersChatScope(conn) -> None:
    """memory 域 v10：旧常驻答案补 chat_scope 并收进复合主键。"""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(standing_answers)")}
    if "chat_scope" in columns:
        return
    conn.execute(
        """CREATE TABLE standing_answers_v10 (
            agent_id TEXT NOT NULL,
            neuser_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            chat_scope TEXT NOT NULL,
            question_signature TEXT NOT NULL,
            question TEXT NOT NULL,
            answer TEXT NOT NULL,
            based_on TEXT NOT NULL DEFAULT '[]',
            refreshed_at TEXT,
            created_at TEXT,
            updated_at TEXT,
            PRIMARY KEY (agent_id, neuser_id, user_id, chat_scope, question_signature)
        )"""
    )
    conn.execute(
        """INSERT INTO standing_answers_v10
           (agent_id, neuser_id, user_id, chat_scope, question_signature, question,
            answer, based_on, refreshed_at, created_at, updated_at)
           SELECT agent_id, neuser_id, user_id, 'direct', question_signature, question,
                  answer, based_on, refreshed_at, created_at, updated_at
           FROM standing_answers"""
    )
    conn.execute("DROP TABLE standing_answers")
    conn.execute("ALTER TABLE standing_answers_v10 RENAME TO standing_answers")


register_migration(9, _migrateStandingAnswers, domain=MEMORY_BODY_DOMAIN)
register_migration(10, _migrateStandingAnswersChatScope, domain=MEMORY_BODY_DOMAIN)


def _migrateBodyForesightCues(conn) -> None:
    """memory 域 v11：foresight 线索验证列（M3）。

    `predicted_for`＝预测指向的时间短语；`verified_at`＝最近一次验证时刻；
    `hit_count/miss_count`＝后续回合命中/未命中累计。未验证（两计数均 0）的
    foresight 不进索引，验证命中率由索引查询的同一 SQL 判据算，不新增冗余列。
    """
    for column in (
        "predicted_for TEXT NOT NULL DEFAULT ''",
        "verified_at TEXT NOT NULL DEFAULT ''",
        "hit_count INTEGER NOT NULL DEFAULT 0",
        "miss_count INTEGER NOT NULL DEFAULT 0",
    ):
        try:
            conn.execute("ALTER TABLE memory_cues ADD COLUMN " + column)
        except resolveManagerSymbol(globals(), "sqlite3").OperationalError as exc:
            if "duplicate column" not in str(exc).lower():
                raise


register_migration(11, _migrateBodyForesightCues, domain=MEMORY_BODY_DOMAIN)


def _migrateBodyProvenance(conn) -> None:
    """memory 域 v12：`memory_provenance` 溯源表（T2 溯源接线，原 DDL 搬入注册表）。"""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS memory_provenance (
            id TEXT PRIMARY KEY,
            memory_id TEXT NOT NULL,
            origin TEXT NOT NULL,
            original_content TEXT,
            transformations TEXT,
            creation_context TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            created_by TEXT,
            FOREIGN KEY (memory_id) REFERENCES memories(id) ON DELETE CASCADE
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_provenance_memory ON memory_provenance(memory_id)"
    )


register_migration(12, _migrateBodyProvenance, domain=MEMORY_BODY_DOMAIN)


def ensureMemoryVersionsSchema(conn) -> None:
    """memory_versions 表/索引的 DDL 单源（迁移 v13 与 SqliteVersionStorage 共用）。"""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS memory_versions (
            version_id TEXT PRIMARY KEY,
            memory_id TEXT NOT NULL,
            version_type TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            content TEXT NOT NULL,
            metadata TEXT,
            parent_version_id TEXT,
            changes TEXT,
            author TEXT,
            description TEXT
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_memory_versions_memory_id
        ON memory_versions(memory_id)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_memory_versions_timestamp
        ON memory_versions(timestamp)
    """)


def _migrateBodyMemoryVersions(conn) -> None:
    """memory 域 v13：`memory_versions` 版本快照表（生产已绑定伴生库，入注册表）。"""
    ensureMemoryVersionsSchema(conn)


register_migration(13, _migrateBodyMemoryVersions, domain=MEMORY_BODY_DOMAIN)


def _migrateStandingStructured(conn) -> None:
    """memory 域 v14：常驻答案结构化正文 + 版本历史（HS-06）。

    - ``standing_answers`` 增 ``structured_body``（JSON：sections/blocks 稳定 id）
      与 ``answer_version``（每次写入+1）；旧行两列默认空/1，读面虚拟构建兼容；
    - 新表 ``standing_answer_versions``：五元作用域 + question_signature + version
      主键的历史快照（answer/structured_body/based_on/created_at；≤50 环裁剪）。
    """
    columns = {row[1] for row in conn.execute("PRAGMA table_info(standing_answers)")}
    if "structured_body" not in columns:
        conn.execute(
            "ALTER TABLE standing_answers ADD COLUMN structured_body TEXT NOT NULL DEFAULT ''"
        )
    if "answer_version" not in columns:
        conn.execute(
            "ALTER TABLE standing_answers ADD COLUMN answer_version INTEGER NOT NULL DEFAULT 1"
        )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS standing_answer_versions (
            agent_id TEXT NOT NULL,
            neuser_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            chat_scope TEXT NOT NULL,
            question_signature TEXT NOT NULL,
            version INTEGER NOT NULL,
            question TEXT NOT NULL DEFAULT '',
            answer TEXT NOT NULL DEFAULT '',
            structured_body TEXT NOT NULL DEFAULT '',
            based_on TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL,
            PRIMARY KEY (agent_id, neuser_id, user_id, chat_scope, question_signature, version)
        )"""
    )


register_migration(14, _migrateStandingStructured, domain=MEMORY_BODY_DOMAIN)


def _migrateMergeReviewQueue(conn) -> None:
    """memory 域 v15：合并复核队列持久化与四元作用域表（HS-13）。"""
    from neurova.cognitive_layers.memory_layer.merge_review_queue import (
        ensureMergeReviewQueueSchema,
    )

    ensureMergeReviewQueueSchema(conn)


register_migration(15, _migrateMergeReviewQueue, domain=MEMORY_BODY_DOMAIN)


def _migrateLlmRequestLedger(conn) -> None:
    """memory 域 v16：统一 LLM 调用账本表（HS-16）。"""
    from neurova.cognitive_layers.memory_layer.llm_request_ledger import (
        ensureLlmRequestLedgerSchema,
    )

    ensureLlmRequestLedgerSchema(conn)


register_migration(16, _migrateLlmRequestLedger, domain=MEMORY_BODY_DOMAIN)


def _migrateAgentDirectives(conn) -> None:
    """memory 域 v17：指令/使命硬规则表（HS-15）。"""
    from neurova.cognitive_layers.memory_layer.directives_mission import (
        ensureAgentDirectivesSchema,
    )

    ensureAgentDirectivesSchema(conn)


register_migration(17, _migrateAgentDirectives, domain=MEMORY_BODY_DOMAIN)


class MemoryStorageMixin:

    # M-25: id 为全表主键, 原 INSERT OR REPLACE 按 id 覆盖 —— A 作用域自定义 id
    # 会被 B 作用域同 id 的写入直接覆盖（重启丢数据）。改为作用域三元组匹配的
    # UPSERT: 跨作用域冲突不落写（rowcount=0），由 _persist_upsert 落到带作用域
    # 前缀（\x1f 分隔）的行 id 重写；读路径剥前缀还原，无前缀旧行照读。
    _PERSIST_UPSERT_SQL = (
        """INSERT INTO memories
           (id, content, memory_type, category, lifecycle_stage, perspective, origin, emotion,
            temperature, importance, access_count, metadata, embedding, agent_id, neuser_id,
            user_id, shared, share_group_ids, created_at, updated_at, last_accessed_at,
            valid_from, valid_until, occurred_at, mentioned_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(id) DO UPDATE SET
             content=excluded.content, memory_type=excluded.memory_type,
             category=excluded.category, lifecycle_stage=excluded.lifecycle_stage,
             perspective=excluded.perspective, origin=excluded.origin, emotion=excluded.emotion,
             temperature=excluded.temperature, importance=excluded.importance,
             access_count=excluded.access_count, metadata=excluded.metadata,
             embedding=excluded.embedding,
             agent_id=excluded.agent_id, neuser_id=excluded.neuser_id, user_id=excluded.user_id,
             shared=excluded.shared, share_group_ids=excluded.share_group_ids,
             created_at=excluded.created_at,
             updated_at=excluded.updated_at, last_accessed_at=excluded.last_accessed_at,
             valid_from=excluded.valid_from, valid_until=excluded.valid_until,
             occurred_at=excluded.occurred_at, mentioned_at=excluded.mentioned_at
           WHERE memories.agent_id=excluded.agent_id
             AND memories.neuser_id=excluded.neuser_id
             AND memories.user_id=excluded.user_id"""
    )

    def _init_storage(self):
        """初始化 MemoryStorage 实例（提供 get_recent_memories / delete_memory 等接口）

        Bug 8 修复：原 __init__ 中 self._storage = None 后从未重新赋值，
        导致 mem_core.py / compression.py / memory_layer.py 共 8 处调用方
        在访问 storage.get_recent_memories / storage.delete_memory 时 AttributeError。
        """
        try:
            from neurova.cognitive_layers.memory_layer.storage import MemoryStorage

            # `db_path=":memory:"` / 纯文件名这类没有目录的库，`dirname` 是空串——
            # 旧写法 `or "."` 于是把 JSON 存储落进**进程 CWD**（跑测时即仓库根）。
            # 落点规则：有库目录就与库同目录（既有契约）；没有就由数据根推导
            # （与 `storage.defaultStorageDir()` 同一纪律：先有唯一的根，再谈根下叫什么）。
            db_dir = os.path.dirname(self._db_path)
            if not db_dir:
                from neurova.core.data_root import dataLanding

                storage_dir = str(dataLanding("memory_storage"))
            else:
                storage_dir = os.path.join(db_dir, "memory_storage")
            os.makedirs(storage_dir, exist_ok=True)
            self._storage = MemoryStorage(storage_dir=storage_dir)
            logger.debug("MemoryStorage initialized: %s", storage_dir)
        except Exception as e:
            logger.warning("MemoryStorage init failed: %s", e)
            self._storage = None

    def _init_persistence_db(self):
        """初始化 SQLite 持久化数据库"""
        try:
            if str(self._db_path).startswith(":memory:"):
                # 工单 011 顺带修根因：`db_path=":memory:"` 曾被"取同目录"规则
                # 落到仓库根的共享 neurova_memories_persist.db（实测攒进 7 万余行
                # 测试数据），于是"内存库"测试跨运行、跨用例互相读到对方的行。
                # 声明为内存库就不该落盘：持久层整条关闭，_persist_memory 静默跳过。
                self._persist_db_path = None
                self._persist_conn = None
                logger.debug("MemoryManager(db_path=':memory:') 不落盘持久库")
                return
            # 使用与 db_path 同目录的持久化文件（配对规则取单点，见 persist_landing：
            # 换锚救济按单文件语义工作，配对若在这里另拼一份，搬走的就只是壳）
            from neurova.cognitive_layers.memory_layer.persist_landing import persistCompanionPath

            self._persist_db_path = str(persistCompanionPath(self._db_path))
            # 主库被围栏守住之后，persist 库是同一目录下的第二个写面：
            # 只守一个等于留了侧门。
            assertNotUnderProductionMemory(self._persist_db_path, "持久记忆库")
            # 审计 P1-D1：常驻连接 + WAL + synchronous=NORMAL——原每条记忆一次
            # connect->INSERT->commit->close（DELETE journal 每次 commit fsync），
            # 写放大是数量级瓶颈；同项目 dependency_graph 等库早已 WAL。
            self._persist_db_lock = threading.RLock()
            self._persist_conn = resolveManagerSymbol(globals(), "sqlite3").connect(
                self._persist_db_path, check_same_thread=False
            )
            self._persist_conn.execute("PRAGMA journal_mode=WAL")
            self._persist_conn.execute("PRAGMA synchronous=NORMAL")
            self._persist_conn.execute("PRAGMA busy_timeout=4000")
            conn = self._persist_conn
            conn.execute("""
                CREATE TABLE IF NOT EXISTS memories (
                    id TEXT PRIMARY KEY,
                    content TEXT NOT NULL,
                    memory_type TEXT NOT NULL DEFAULT 'semantic',
                    category TEXT NOT NULL DEFAULT 'general',
                    lifecycle_stage TEXT NOT NULL DEFAULT 'active',
                    perspective TEXT NOT NULL DEFAULT 'first_person',
                    origin TEXT NOT NULL DEFAULT 'agent',
                    emotion TEXT NOT NULL DEFAULT 'neutral',
                    -- 出生温度 60（D5-R1）：与 models.BIRTH_TEMPERATURE 同源，
                    -- DDL 无法引用 Python 常量，改值须两处同步（判据
                    -- test_schema_default_is_60 双向钉住）
                    temperature REAL NOT NULL DEFAULT 60.0,
                    importance REAL NOT NULL DEFAULT 50.0,
                    access_count INTEGER NOT NULL DEFAULT 0,
                    metadata TEXT NOT NULL DEFAULT '{}',
                    embedding TEXT,
                    agent_id TEXT NOT NULL DEFAULT 'default',
                    neuser_id TEXT NOT NULL DEFAULT 'default',
                    user_id TEXT NOT NULL DEFAULT 'default',
                    shared INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_accessed_at TEXT
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_mem_agent ON memories(agent_id)")
            # P1-9 旧库迁移: origin 列幂等补齐（新库由上方 DDL 自带）
            try:
                conn.execute("ALTER TABLE memories ADD COLUMN origin TEXT NOT NULL DEFAULT 'agent'")
            except resolveManagerSymbol(globals(), "sqlite3").OperationalError:
                pass
            conn.execute("CREATE INDEX IF NOT EXISTS idx_mem_category ON memories(category)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_mem_type ON memories(memory_type)")
            # 审计修复 (P2-11): 三层复合索引, 隔离查询不再全表扫
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_mem_3tier ON memories(agent_id, neuser_id, user_id)"
            )
            # 性能修复: MoE 后台索引按 temperature DESC 分页全库排序,
            # 无此索引时每页都触发表扫描+排序（实测 232 万行库烧满 12 核 2 分钟）
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_mem_temperature ON memories(temperature)"
            )
            # T2 溯源表（memory_provenance）与版本表（memory_versions）分别由
            # memory 域 v12/v13 迁移建立，DDL 单源在注册表内，此处不再手写建表。
            applyMigrations(conn, MEMORY_BODY_DOMAIN)
            conn.commit()
            # 联想线索存储与 `memories` 共用这一条常驻连接（同库同锁；
            # persist 库初始化失败时整条线索面随之不启用，不另开第二只连接）
            from neurova.cognitive_layers.memory_layer.association_cues import (
                AssociationCueStore,
            )

            self._associationCues = AssociationCueStore(
                connGetter=lambda: self._persist_conn,
                lock=self._persist_db_lock,
                agentId=self._agent_id,
            )
            # 向量通道的两条依赖都取**既有单点**：取行走 AssociationCueStore，
            # 编码走 `_embeddingForNewRow` 那一个入口（它自带引擎缺席 fail-soft 与
            # 「只警告一次」），不在这里再造第二条编码路。
            from neurova.cognitive_layers.memory_layer.association_cue_index import (
                CueVectorChannel,
            )

            self._cueChannel = CueVectorChannel(
                cueRowsGetter=lambda maxEntries: self._associationCues.cueRowsForIndex(
                    scope=(self._eff_neuser_id(), self._eff_user_id()), maxEntries=maxEntries
                ),
                encodeOne=self._embeddingForNewRow,
            )
            logger.debug("Persistence DB initialized: %s", self._persist_db_path)
        except Exception as e:
            logger.warning("Persistence DB init failed: %s", e)
            self._persist_db_path = None
            self._persist_conn = None

    def _row_to_memory(self, row) -> "Memory":
        """把一篇持久行翻成 Memory（装载与 reload 共用的唯一构造处）。"""
        from datetime import datetime

        row_metadata = json.loads(row["metadata"]) if row["metadata"] else {}

        return Memory(
            # M-25: 作用域限定行 id 剥前缀还原业务 id（旧行无前缀原样）。
            # 但**行自带 id 必须同时留着**（`row_id`）——只留业务 id，下一次写回就会按业务 id
            # 另插一行，把同一条事实变成两行（§6-227 现量：14→16、四条产物两两同内容）。
            id=self._plain_memory_id(row["id"]),
            row_id=row["id"],
            content=row["content"],
            memory_type=MemoryType(row["memory_type"]),
            category=MemoryCategory(row["category"]),
            lifecycle_stage=LifecycleStage(row["lifecycle_stage"]),
            emotion=EmotionType(row["emotion"]),
            temperature=row["temperature"],
            importance=row["importance"],
            access_count=row["access_count"],
            metadata=row_metadata,
            embedding=_row_embedding(row),
            agent_id=row["agent_id"],
            neuser_id=row["neuser_id"],
            user_id=row["user_id"],
            shared=bool(row["shared"]),
            share_group_ids=json.loads(row["share_group_ids"]) if row["share_group_ids"] else [],
            # P1-9: origin 列旧库可能不存在（迁移前快照），按行键探测
            origin=_row_origin(row),
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
            last_accessed_at=(
                datetime.fromisoformat(row["last_accessed_at"]) if row["last_accessed_at"] else None
            ),
            # C6：窗口列旧库快照可能缺列——按行键探测，缺列视为 NULL（永远有效）
            valid_from=(
                datetime.fromisoformat(row["valid_from"])
                if "valid_from" in row.keys() and row["valid_from"] else None
            ),
            valid_until=(
                datetime.fromisoformat(row["valid_until"])
                if "valid_until" in row.keys() and row["valid_until"] else None
            ),
            # T1：双时间戳——旧库快照可能缺列，按行键探测，缺列视为 NULL
            occurred_at=(
                datetime.fromisoformat(row["occurred_at"])
                if "occurred_at" in row.keys() and row["occurred_at"] else None
            ),
            mentioned_at=(
                datetime.fromisoformat(row["mentioned_at"])
                if "mentioned_at" in row.keys() and row["mentioned_at"] else None
            ),
        )

    @property
    def storage(self):
        return self._storage

    def persistenceDbPath(self) -> Optional[str]:
        """正文库落点（主库同目录的配对库）；持久层关闭时为 None。

        需要"正文在哪儿"的一方（认知引擎的崩溃恢复文件、删除端）取这一处，
        不要再自己按 agent 目录推第二遍。
        """
        return getattr(self, "_persist_db_path", None) or None

    def bodyMemoryCount(self) -> int:
        conn = getattr(self, "_persist_conn", None)
        if conn is None:
            return 0
        with self._persist_db_lock:
            return int(conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0])

    def searchMemoriesFulltext(
        self, query: str, limit: int = 10, scope_override: Optional[Tuple[str, str, str]] = None
    ) -> List[Memory]:
        """在正文库上按**生效三元组**做全文召回；**不做记账**（记账另有一句）。

        `scope_override`（P1-10 残留实装：检索链身份形参透传）：调用方显式
        传入 (agent_id, neuser_id, user_id) 时覆盖生效作用域——缺省仍走
        ContextVar 唯一通道（显式形参是覆盖位，不是第二身份通道）。

        三条口径都是被动的，不能省：

        - 作用域与 `_scoped_memories` 同源——正文库合并后读侧若不带三元组，
          收口本身就成了跨用户泄漏；
        - 短查询（< `sql_like.MATCH_MIN_CHARS`）trigram 索引不到，强行 MATCH 是假阴性，
          必须落 LIKE 子串；
        - FTS 零命中也补跑一次 LIKE：分词边界（标点邻接、全半角）造成的漏召回
          不该让"这条记忆存在"变成"这条记忆不存在"。

        不把调用方的过滤条件下进 SQL：`memory_type`/`category` 在正文闭集里
        没有对应值时，节点原值活在 `metadata.cse_*` 里（见认知层的 `META_CATEGORY`），
        按列筛会把它们整批筛掉。过滤归读方，记账归本行的 `creditRecallHits`——
        先记账再过滤会让冷档被自己这次命中复活（工单 017）。
        """
        conn = getattr(self, "_persist_conn", None)
        text = (query or "").strip()
        if conn is None or not text:
            return []
        # P1-10 残留实装：显式作用域覆盖位（检索链身份透传；缺省走 ContextVar）
        scope = scope_override or (self._agent_id, self._eff_neuser_id(), self._eff_user_id())
        with self._persist_db_lock:
            cur = conn.cursor()
            cur.row_factory = resolveManagerSymbol(globals(), "sqlite3").Row
            rows: List[resolveManagerSymbol(globals(), "sqlite3").Row] = []
            # P1-10 残留实装：取数含共享行（shared=1 或带共享组），跨第 2/3 层
            # 的可见性由唯一仲裁器按组交集裁决——SQL 只负责把候选捞出来。
            # 注意两查询的表别名不同（FTS 别名 m，LIKE 直查无别名），条件各自拼写。
            if sql_like.shouldMatch(text):
                try:
                    rows = cur.execute(
                        "SELECT m.* FROM memories m JOIN memories_fts f ON m.rowid = f.rowid"
                        " WHERE memories_fts MATCH ?"
                        " AND ((m.agent_id = ? AND m.neuser_id = ? AND m.user_id = ?)"
                        " OR m.shared = 1 OR m.share_group_ids != '[]')"
                        " ORDER BY rank, m.id LIMIT ?",
                        (sql_like.matchQuery(text), *scope, int(limit)),
                    ).fetchall()
                except resolveManagerSymbol(globals(), "sqlite3").OperationalError as exc:
                    logger.info("FTS MATCH 不可用（%s）——同查询降级 LIKE 子串匹配", exc)
            if not rows:
                rows = cur.execute(
                    "SELECT * FROM memories"
                    " WHERE ((agent_id = ? AND neuser_id = ? AND user_id = ?)"
                    " OR shared = 1 OR share_group_ids != '[]') AND "
                    + sql_like.likePredicate("content")
                    + " ORDER BY temperature DESC, id ASC LIMIT ?",
                    (*scope, sql_like.likePattern(text), int(limit)),
                ).fetchall()
            # 唯一仲裁器裁决：本作用域行照常放行，共享行按组交集放行
            memories = [self._row_to_memory(row) for row in rows]
            # C6：fact 级有效期——窗口外行不进全文召回（与 recall 同一谓词单点）
            memories = [m for m in memories if m.isVisibleAt()]
            return [m for m in memories if self.isOwnedByRequestScope(m) and self._isChatScopeVisible(m)]

    def _findBodyRow(self, memoryId: str):
        """按业务 id 找一行正文（作用域限定行带前缀也认）；找不到回 None。

        读一行与记一笔账都只经这一处——剥壳规则写两遍就会各自漂移。
        """
        conn = getattr(self, "_persist_conn", None)
        if conn is None or not memoryId:
            return None
        with self._persist_db_lock:
            cur = conn.cursor()
            cur.row_factory = resolveManagerSymbol(globals(), "sqlite3").Row
            row = cur.execute(
                "SELECT * FROM memories WHERE id = ? AND agent_id = ?",
                (memoryId, self._agent_id),
            ).fetchone()
            if row is not None:
                return row
            scope = (self._agent_id, self._eff_neuser_id(), self._eff_user_id())
            for candidate in cur.execute(
                "SELECT * FROM memories WHERE agent_id = ? AND neuser_id = ? AND user_id = ?",
                scope,
            ):
                if self._plain_memory_id(candidate["id"]) == memoryId:
                    return candidate
        return None

    def creditRecallHits(self, memoryIds: List[str]) -> int:
        """对本轮**真正回给调用方**的记忆记账：`access_count + 1`、比例回温、
        刷新 `updated_at`/`last_accessed_at`；返回被记了账的行数。

        D5-R2：回温改比例式 `T += (100−T)×k`（k 默认 0.25，env
        `NEUROVA_MEMORY_HIT_GAIN`）——旧"固定 +10 封顶 100"对已≥90° 的记忆是
        空操作，100° 大平票毁掉温度通道的排序区分度。

        D5-R5 同轮去重：同一轮会话内同一条记忆只记一次命中。轮身份复用取消
        令牌 ContextVar（turn_context 轮首换新对象，`id(token)` 即轮键）；
        无轮次上下文（管理端/巡检等）保持直接记账。

        记账只此一处实现，且由读方**过滤之后**调用——先记账再过滤，被排除的行也已经
        挨过一次回温，冷档就被自己这次命中复活（工单 017 的淘汰因此永不成立）。

        计数走 DB 侧读出后按比例回写：更新按**行自带 id**（M-25 后作用域限定行带
        `\x1f` 前缀，按业务 id 更新会插出重复行）。未 flush 的 L0 节点在库里没有行，
        不计入返回值，其内存值由调用方自己 touch 并随 flush 落盘（契约 006 第 3 条）。

        评测只读模式（`_hit_writeback=False`，E1）：记账直接跳过——ranking 评测
        不得改变被测系统状态（回温写真实时钟会让跑序影响读数）。
        """
        if not getattr(self, "_hit_writeback", True):
            return 0
        conn = getattr(self, "_persist_conn", None)
        if conn is None or not memoryIds:
            return 0
        from datetime import datetime, timezone

        from neurova.core.cancel_token import getTurnCancelToken

        now = datetime.now(timezone.utc).isoformat()
        token = getTurnCancelToken()
        turn_key = id(token) if token is not None else None
        seen_map = getattr(self, "_turn_credit_seen", None)
        if seen_map is None:
            seen_map = {}
            self._turn_credit_seen = seen_map
        credited = 0
        credited_business: List[str] = []
        with self._persist_db_lock:
            seen: Optional[set] = None
            if turn_key is not None:
                seen = seen_map.get(turn_key)
                if seen is None:
                    seen = set()
                    seen_map[turn_key] = seen
                # 只保留最近 8 轮的台账，防长会话进程内无限累积
                while len(seen_map) > 8:
                    oldest = next(iter(seen_map))
                    if oldest == turn_key:
                        break
                    seen_map.pop(oldest)
            for memoryId in memoryIds:
                row = self._findBodyRow(memoryId)
                if row is None:
                    continue
                if seen is not None:
                    if row["id"] in seen:
                        continue
                    seen.add(row["id"])
                current = conn.execute(
                    "SELECT temperature FROM memories WHERE id = ?", (row["id"],)
                ).fetchone()
                if current is None:
                    continue
                conn.execute(
                    "UPDATE memories SET access_count = access_count + 1,"
                    " temperature = ?,"
                    " updated_at = ?, last_accessed_at = ? WHERE id = ?",
                    (apply_recall_gain(float(current[0])), now, now, row["id"]),
                )
                credited += 1
                credited_business.append(memoryId)
            conn.commit()
        for memoryId in credited_business:
            cached = self._memories.get(memoryId)
            if cached is not None:
                cached.access_count += 1
                cached.temperature = apply_recall_gain(cached.temperature)
        return credited

    def markSimulatedRecall(self, memoryId: str, boost: float = 5.0) -> bool:
        """定时回忆巩固的「模拟回忆」记账：比例回温、
        `last_accessed_at`/`updated_at` 刷新、`access_count + 1`。

        与 `creditRecallHits`（真实召回记账，k=0.25）语义不同：本方法是
        睡眠期定时巩固对久未访问记忆的"再次想起"，升温弱于真实访问——
        比例增益 k = boost/50（`proactive_recall.temperature_boost` 默认
        5.0 → k=0.1）。必须刷新 `last_accessed_at`——否则下轮扫描重复命中
        同一批，定时巩固退化成把全部记忆轮流顶满。
        """
        conn = getattr(self, "_persist_conn", None)
        if conn is None:
            return False
        from datetime import datetime, timezone

        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        sim_gain = max(0.0, min(float(boost) / 50.0, 0.9))
        with self._persist_db_lock:
            row = self._findBodyRow(memoryId)
            if row is None:
                return False
            current = conn.execute(
                "SELECT temperature FROM memories WHERE id = ?", (row["id"],)
            ).fetchone()
            if current is None:
                return False
            conn.execute(
                "UPDATE memories SET access_count = access_count + 1,"
                " temperature = ?,"
                " updated_at = ?, last_accessed_at = ? WHERE id = ?",
                (apply_recall_gain(float(current[0]), sim_gain), now, now, row["id"]),
            )
            conn.commit()
        cached = self._memories.get(memoryId)
        if cached is not None:
            cached.access_count += 1
            cached.temperature = apply_recall_gain(cached.temperature, sim_gain)
            cached.last_accessed_at = now_dt
            cached.updated_at = now_dt
        return True

    def temperature_distribution(self) -> Dict[str, Any]:
        """记忆温度分布统计（D5-R8，管理端只读面）。

        分带与冻结门对齐：<20（近归档）/ 20-49 / 50-79 / 80-94 / ≥95（冻结门，
        DECAY_FREEZE_TEMP）。直接查 persist 库——不依赖内存快照，未装载/冷层
        行同样计入。返回 {"total", "bands", "avg", "frozen"}；无 persist 库时
        返回空统计（total=0, avg=None）。
        """
        conn = getattr(self, "_persist_conn", None)
        bands = {"<20": 0, "20-49": 0, "50-79": 0, "80-94": 0, ">=95": 0}
        if conn is None:
            return {"total": 0, "bands": bands, "avg": None, "frozen": 0}
        from neurova.cognitive_layers.memory_layer.temperature import _freeze_threshold
        from neurova.collaboration.memory_scope import allowed_scopes_for_tag

        freeze = _freeze_threshold()
        scopePlaceholders = ",".join("?" for _ in allowed_scopes_for_tag(self._eff_chat_scope()))
        scopeParams = (
            self._agent_id, self._eff_neuser_id(), self._eff_user_id(),
            *sorted(allowed_scopes_for_tag(self._eff_chat_scope())),
        )
        scopeWhere = (
            " agent_id = ? AND neuser_id = ? AND user_id = ?"
            " AND CASE WHEN json_valid(metadata)"
            " THEN COALESCE(json_extract(metadata, '$.chat_scope'), 'direct')"
            " ELSE 'direct' END IN (" + scopePlaceholders + ")"
        )
        with self._persist_db_lock:
            rows = conn.execute(
                "SELECT CASE"
                " WHEN temperature < 20 THEN '<20'"
                " WHEN temperature < 50 THEN '20-49'"
                " WHEN temperature < 80 THEN '50-79'"
                " WHEN temperature < ? THEN '80-94'"
                " ELSE '>=95' END AS band, COUNT(*) AS c"
                " FROM memories WHERE" + scopeWhere + " GROUP BY band",
                (freeze, *scopeParams),
            ).fetchall()
            agg = conn.execute(
                "SELECT COUNT(*) AS n, AVG(temperature) AS a,"
                " SUM(CASE WHEN temperature >= ? THEN 1 ELSE 0 END) AS frozen"
                " FROM memories WHERE" + scopeWhere,
                (freeze, *scopeParams),
            ).fetchone()
        for row in rows:
            if row["band"] in bands:
                bands[row["band"]] = row["c"]
        total = agg["n"] or 0
        result = {
            "total": total,
            "bands": bands,
            "avg": round(agg["a"], 2) if agg["a"] is not None else None,
            "frozen": agg["frozen"] or 0,
        }
        # 批二：冷层补载状态（分层装载的可观测面）
        ev = getattr(self, "_cold_load_done", None)
        result["cold_load_done"] = bool(ev.is_set()) if ev is not None else True
        result["cold_load_ok"] = bool(getattr(self, "_cold_load_ok", True))
        return result

    def iterBodyMemories(self, limit: int = 500) -> List[Memory]:
        """按 `updated_at` 升序只读列举本 agent 的正文行，**不做访问记账**。

        巡检（结晶冷处理）走这里：走 `searchMemoriesFulltext` 会把"我在巡检"
        记成"这条被用了一次"，闲置判定因此永不成立。
        """
        conn = getattr(self, "_persist_conn", None)
        if conn is None:
            return []
        with self._persist_db_lock:
            cur = conn.cursor()
            cur.row_factory = resolveManagerSymbol(globals(), "sqlite3").Row
            rows = cur.execute(
                "SELECT * FROM memories WHERE agent_id = ? ORDER BY updated_at, id ASC LIMIT ?",
                (self._agent_id, int(limit)),
            ).fetchall()
        return [self._row_to_memory(row) for row in rows]

    def adjustBodyTemperature(self, row_id: str, delta: float) -> bool:
        """按**行自带 id** 调温度；返回是否真有一行被调（巡检要分得开"没这条"与"调了 0 度"）。

        必须带 agent_id 条件：正文库是配对库，历史上同目录可能留着别处的行。
        """
        conn = getattr(self, "_persist_conn", None)
        if conn is None:
            return False
        with self._persist_db_lock:
            cur = conn.execute(
                "UPDATE memories SET temperature = MAX(0.0, MIN(100.0, temperature + ?))"
                " WHERE id = ? AND agent_id = ?",
                (float(delta), row_id, self._agent_id),
            )
            conn.commit()
            return cur.rowcount > 0

    def bodyMemoryById(self, memoryId: str) -> Optional[Memory]:
        """按业务 id 取一行正文；找不到回 None（调用方分得开"没这条"与"那条是空的"）。"""
        row = self._findBodyRow(memoryId)
        return self._row_to_memory(row) if row is not None else None

    def _merge_loaded_memory(self, mem: "Memory") -> bool:
        """把一篇持久行并入快照；返回是否真的并入了（装载与 reload 共用一条口径）。

        M-25: 作用域限定行剥前缀后可能与普通行同 id（跨作用域自定义 id）。
        内存 dict 每 id 只能留一份 —— 当前生效作用域匹配的行优先，持久层两行
        均保留（重启不丢）。
        """
        existing = self._memories.get(mem.id)
        if existing is None:
            self._memories[mem.id] = mem
            return True
        new_match = (
            mem.neuser_id == self._eff_neuser_id()
            and mem.user_id == self._eff_user_id()
        )
        old_match = (
            existing.neuser_id == self._eff_neuser_id()
            and existing.user_id == self._eff_user_id()
        )
        if new_match or not old_match:
            self._memories[mem.id] = mem
            return True
        return False

    def _already_loaded(self, mem: "Memory") -> bool:
        """该持久行是否已在快照里（判据 = 业务 id + 行自带三元组）。"""
        existing = self._memories.get(mem.id)
        return existing is not None and (
            existing.agent_id, existing.neuser_id, existing.user_id
        ) == (mem.agent_id, mem.neuser_id, mem.user_id)

    def _seed_counter_from_db(self, conn) -> None:
        """审计修复 (P1-7): 计数器跨作用域取全局最大 id。

        原实现只按本作用域已加载行回填 _counter, 新作用域实例会重新从
        mem_000001 生成 id, 与其他作用域同 id 行 INSERT OR REPLACE 互踩。
        """
        try:
            row = conn.execute(
                "SELECT MAX(CAST(SUBSTR(id, 5) AS INTEGER)) FROM memories WHERE id LIKE 'mem\\_%' ESCAPE '\\'"
            ).fetchone()
            if row and row[0]:
                self._counter = max(self._counter, int(row[0]))
        except Exception as e:
            logger.debug("Seed counter from persist DB failed: %s", e)

    def _load_from_db(self):
        """从 SQLite 加载记忆到内存（D5 后批二：温度分层装载）。

        快照口径 = agent 全量(WHERE 仅 agent_id 一层): 视图层(_scoped_memories
        三层隔离 / agent_wide 浏览口径)再按调用语义过滤。早期按三元组加载会
        把其他用户域的记忆挡在快照外, 管理页永远看不全。

        分层（启动规模化批二）：热层（温度 Top-N，forgotten 不占名额）构造期
        **同步**装载保证召回即就绪；冷层由后台线程补载——启动关键路径不再随
        记忆总量线性变长。`NEUROVA_MEMORY_HOT_LIMIT=0` 关闭分层（全量同步，
        行为同旧）。冷层补齐后快照仍 = agent 全量（无静默失忆）。

        只在**构造期**跑一次。此后另一个进程写入的行要进门，走 `reload_memories()`
        （F-05：可见性条件是重启或显式 reload，二者不能各写一套装配）。
        """
        if not getattr(self, "_persist_db_path", None):
            return
        conn = None
        released = False
        try:
            # P1-D1：常驻连接读取（自持连接，不得归还——ADR 0014）
            conn = getattr(self, "_persist_conn", None)
            if conn is None:
                # 常驻连接缺席时的兜底：池化短连接（借出即用完归还）
                from neurova.core.database import get_short_connection

                conn = get_short_connection(self._persist_db_path)
                released = True
            conn.row_factory = resolveManagerSymbol(globals(), "sqlite3").Row

            self._cold_load_done = threading.Event()
            self._cold_load_ok = True
            hot_limit = _memory_hot_limit()
            if hot_limit > 0:
                rows = conn.execute(
                    "SELECT * FROM memories WHERE agent_id = ?"
                    " AND lifecycle_stage != 'forgotten'"
                    " ORDER BY temperature DESC, last_accessed_at DESC,"
                    " access_count DESC, id ASC LIMIT ?",
                    (self._agent_id, hot_limit),
                ).fetchall()
                self._absorb_loaded_rows(rows)
                self._seed_counter_from_db(conn)
                # 全量行数（含 forgotten）> 热层数 → 还有冷层余量，才起后台
                # 补载线程；小库一次装完即无线程——也避免线程持连接与 agent
                # 导入回滚的 rmtree 竞争（Windows 文件锁会卡住目录删除）。
                total_rows = conn.execute(
                    "SELECT COUNT(*) FROM memories WHERE agent_id = ?",
                    (self._agent_id,),
                ).fetchone()[0]
                if total_rows > len(rows):
                    threading.Thread(
                        target=self._load_cold_tier,
                        daemon=True,
                        name="memory-cold-load",
                    ).start()
                    logger.info(
                        "Memory snapshot: hot=%s (cold loading in background,"
                        " total=%s, hot_limit=%s)", len(self._memories),
                        total_rows, hot_limit,
                    )
                else:
                    self._cold_load_done.set()
                    logger.info(
                        "Memory snapshot: hot=%s (all rows, no cold tier)",
                        len(self._memories),
                    )
            else:
                rows = conn.execute(
                    "SELECT * FROM memories WHERE agent_id = ? "
                    "ORDER BY created_at DESC",
                    (self._agent_id,),
                ).fetchall()
                self._absorb_loaded_rows(rows)
                self._seed_counter_from_db(conn)
                self._cold_load_done.set()
                logger.info("Loaded %s memories from persistence DB", len(self._memories))
        except Exception as e:
            logger.warning("Failed to load memories from DB: %s", e)
            ev = getattr(self, "_cold_load_done", None)
            if ev is not None:
                ev.set()
        finally:
            if released and conn is not None:
                from neurova.core.database import release_short_connection

                release_short_connection(conn)

    def _load_cold_tier(self) -> None:
        """冷层后台补载（批二）：把热层之外的行分批并入内存快照。

        在**独立短连接**上分批读取（构造线程的常驻连接受 sqlite
        check_same_thread 约束不可跨线程用）；解析（解密）在锁外逐行做，
        合并持 `_persist_db_lock`。完成后置 `_cold_load_done`/`_cold_load_ok`；
        失败 ERROR 点名并可经 `reload_memories()` 手动补齐——不许静默半量。
        """
        import time as _time

        from neurova.core.database import get_short_connection, release_short_connection

        self._cold_load_ok = False
        try:
            conn = get_short_connection(self._persist_db_path)
            try:
                conn.row_factory = resolveManagerSymbol(globals(), "sqlite3").Row
                stubs = conn.execute(
                    "SELECT id, temperature FROM memories WHERE agent_id = ?"
                    " ORDER BY temperature ASC",
                    (self._agent_id,),
                ).fetchall()
                ids = [s["id"] for s in stubs]
                total = 0
                for chunk_start in range(0, len(ids), 500):
                    chunk = ids[chunk_start:chunk_start + 500]
                    placeholders = ",".join("?" for _ in chunk)
                    rows = conn.execute(
                        f"SELECT * FROM memories WHERE id IN ({placeholders})",
                        chunk,
                    ).fetchall()
                    with self._persist_db_lock:
                        self._absorb_loaded_rows(rows, seed_counter=False, skip_loaded=True)
                    total += len(rows)
                    _time.sleep(0.05)  # 让路：给服务中的读请求留出迭代窗口
                self._cold_load_ok = True
                logger.info(
                    "Memory snapshot: cold load done (%s rows merged,"
                    " total=%s)", total, len(self._memories),
                )
            finally:
                release_short_connection(conn)
        except Exception as e:
            logger.error(
                "冷层补载失败（快照暂时只有热层；可调 reload_memories() 手动补齐）: %s",
                e, exc_info=True,
            )
        finally:
            self._cold_load_done.set()

    def _absorb_loaded_rows(self, rows, seed_counter: bool = True, skip_loaded: bool = False) -> None:
        """把持久行并入内存快照（热/冷两层共用的单一吸收口径）。

        skip_loaded=True（冷层用）：已在快照里的行跳过，免重复解密与
        结晶收敛回写。
        """
        from neurova.cognitive_layers.memory_layer.security import MemoryDecryptError

        for row in rows:
            try:
                mem = self._row_to_memory(row)
                if skip_loaded and self._already_loaded(mem):
                    continue
                self._merge_loaded_memory(mem)
                # 存量迁移（2026-09-08 结晶闭环）：历史实现把 is_crystallized
                # 只落 metadata、stage 停在 active，读取端永远查不到。
                # 装载时按 metadata 标记收敛 stage 并回写。
                if (
                    mem.lifecycle_stage == LifecycleStage.ACTIVE
                    and (mem.metadata or {}).get("is_crystallized") is True
                ):
                    mem.lifecycle_stage = LifecycleStage.CRYSTALLIZED
                    self._persist_memory(mem)
                if seed_counter:
                    self._counter = max(
                        self._counter, int(mem.id.replace("mem_", "")) if mem.id.startswith("mem_") else 0
                    )
            except MemoryDecryptError as e:
                # U2：解密失败必须 ERROR 点名（教义第 2 条）——这条记忆还在盘上，
                # 只是密文读不回；吞成 debug 跳行等于「记忆消失」再现。
                logger.error(
                    "记忆行解密失败，跳过 id=%s（行仍在盘上，需恢复加密密钥后重载）: %s",
                    row["id"],
                    e,
                )
            except Exception as e:
                logger.debug("Skip invalid memory row %s: %s", row['id'], e)

    def reload_memories(self) -> Dict[str, int]:
        """与盘对账：并入盘上新增的行，回收盘上已消失的行（F-05 可见性补齐 + 断点①）。

        为什么需要它：快照只在构造期 `_load_from_db` 读一次盘，于是**另一个进程**
        （CLI 导入、备份恢复、多实例）写下的记忆，对运行中的服务一条都看不见——
        报告写着"已写入"、界面上却没有，是既非拒绝也非申报的假成功。可见性条件
        是"服务重启"或本方法，兑现手段只有这一处。

        对账是**双向**的（Issue #81 断点①，用户拍板）：只补缺无法兑现撤销——
        另一进程 `undo` 删掉的行在快照里既不会消失，还能被用户的一次强化经
        `update_memory` 写回盘上（实测 0 → 1 行、重开实例复活）。所以重读时以盘
        为准：盘上没有的行，快照里一并回收。回收后 `update_memory` 找不到该 id
        自然返回 False——**不在写路径加兜底判断**，复活路径断在上游。

        口径与 `_load_from_db` 同源（agent 全量，视图层再按调用语义过滤）：

        - **并入增量**：已有行（业务 id + 行自带三元组都在快照里）直接跳过，不重装、
          不覆盖本进程运行期对温度/访问计数的改变；
        - **回收消失行**：判据与并入对称（业务 id + 行自带三元组），盘上无此键即回收；
        - **召回面同步**：并入逐条 `upsert_memory_index`（**禁用** `build_keyword_index`
          ——它先 `clear()`，只喂缺失行会抹掉既有倒排）；回收经 `_drop_from_recall_indexes`
          摘除，不留指向不存在记忆的残留文档；
        - **内容门索引**：并入缺键才登记（否则 reload 之后同一句话会被门放过去、再写
          一条），回收同步撤键；
        - **不写盘**：这是读侧对账通道，不新增也不改写任何持久行。

        Returns:
            `{"reloaded": 并入条数, "reaped": 回收条数}`——两个数都只报真实发生量。
        """
        if not getattr(self, "_persist_db_path", None):
            return {"reloaded": 0, "reaped": 0}
        conn = None
        released = False
        loaded: List["Memory"] = []
        reaped: List["Memory"] = []
        try:
            conn = getattr(self, "_persist_conn", None)
            if conn is None:
                from neurova.core.database import get_short_connection

                conn = get_short_connection(self._persist_db_path)
                released = True
            conn.row_factory = resolveManagerSymbol(globals(), "sqlite3").Row
            rows = conn.execute(
                "SELECT * FROM memories WHERE agent_id = ? ORDER BY created_at DESC",
                (self._agent_id,),
            ).fetchall()

            # 盘上现存的全部行键（业务 id + 行自带三元组）。读盘成功之前不回收——
            # 读失败时"盘上没有"是未知，不是事实。
            on_disk: Set[Tuple[str, str, str, str]] = set()
            for row in rows:
                on_disk.add((
                    self._plain_memory_id(row["id"]),
                    str(row["agent_id"]), str(row["neuser_id"]), str(row["user_id"]),
                ))

            from neurova.cognitive_layers.memory_layer.security import MemoryDecryptError

            with self._lock:
                for row in rows:
                    try:
                        mem = self._row_to_memory(row)
                    except MemoryDecryptError as e:
                        # U2：与 _load_from_db 同口径——解密失败 ERROR 点名，不静默跳行。
                        logger.error(
                            "记忆行解密失败，跳过 id=%s（行仍在盘上，需恢复加密密钥后重载）: %s",
                            row["id"],
                            e,
                        )
                        continue
                    except Exception as e:
                        logger.debug("Skip invalid memory row %s: %s", row["id"], e)
                        continue
                    if self._already_loaded(mem):
                        continue
                    self._merge_loaded_memory(mem)
                    loaded.append(mem)
                    self._counter = max(
                        self._counter,
                        int(mem.id.replace("mem_", "")) if mem.id.startswith("mem_") else 0,
                    )
                for mem in list(self._memories.values()):
                    if (mem.id, mem.agent_id, mem.neuser_id, mem.user_id) in on_disk:
                        continue
                    del self._memories[mem.id]
                    reaped.append(mem)
                if loaded:
                    self._seed_counter_from_db(conn)
                    self._merge_content_index(loaded)
                if loaded or reaped:
                    self._stats["total_memories"] = len(self._memories)
        except Exception as e:
            logger.warning("Failed to reload memories from DB: %s", e)
            return {"reloaded": len(loaded), "reaped": len(reaped)}
        finally:
            if released and conn is not None:
                from neurova.core.database import release_short_connection

                release_short_connection(conn)

        # 线索整片装载必须在逐条并索引**之前**——否则重启后线索不在倒排里
        self._loadAssociationCueIndex()
        for mem in loaded:
            self._index_reloaded_memory(mem)
        for mem in reaped:
            self._drop_from_recall_indexes(mem.id)
            self._drop_content_index(mem)
        if loaded or reaped:
            logger.info("Reloaded %s memories from persistence DB (reaped %s)",
                        len(loaded), len(reaped))
        return {"reloaded": len(loaded), "reaped": len(reaped)}

    def _drop_content_index(self, mem: "Memory") -> None:
        """撤掉回收行的内容门键（只撤指向该行的那一条，不动别人的键）。"""
        self._ensure_content_index()
        key = self._content_gate_key(mem)
        if key is not None and self._content_index.get(key) == mem.id:
            del self._content_index[key]

    def _merge_content_index(self, mems: List["Memory"]) -> None:
        """把并入的行登记进内容门索引（缺键才登记，不抢已有键的归属）。

        `_content_index` 只收在服务期的行（与 `_ensure_content_index` 同一谓词），
        且同一键只留一条——直接赋值会把先到的行挤掉，故只补空缺。
        """
        self._ensure_content_index()
        for mem in mems:
            key = self._content_gate_key(mem)
            if key is not None:
                self._content_index.setdefault(key, mem.id)

    def _index_reloaded_memory(self, mem: "Memory") -> None:
        """把并入的行喂给召回面（关键词倒排逐条增量；索引维护失败不阻断并入）。

        线索必须一起并回来——否则重启后「写侧长了线索、读侧没有线索」，
        第二批起的所有读数都会假性回落。整片映射由 `_loadAssociationCueIndex` 一次取好，
        不在这里逐条查库（装载是 N 行，逐条查就是 N 次 SQL）。
        """
        try:
            from neurova.cognitive_layers.memory_layer.semantic_search import (
                get_semantic_search,
            )

            get_semantic_search().upsert_memory_index(
                mem.to_dict(), cues=self._cueTextsByMemory.get(mem.id, [])
            )
        except Exception:  # noqa: BLE001 - 与 remember 同口径：索引失败不阻断可见性
            logger.debug("关键词索引增量并入失败: %s", mem.id, exc_info=True)

    def _loadAssociationCueIndex(self) -> None:
        """装载本作用域的 `memory_id → [线索文本]`，供重启重建倒排一次批量取。"""
        store = self._associationCues
        if store is None:
            self._cueTextsByMemory = {}
            return
        try:
            self._cueTextsByMemory = store.cueTextsByMemory(
                scope=(self._eff_neuser_id(), self._eff_user_id())
            )
        except Exception as e:  # noqa: BLE001 - 缺线索只是回到改造前的可达性，不是故障
            logger.debug("联想线索整片装载失败: %s", e)
            self._cueTextsByMemory = {}

    @staticmethod
    def _plain_memory_id(row_id: str) -> str:
        """M-25: 作用域限定行 id 还原业务 id；无 \\x1f 前缀的旧行原样返回"""
        return row_id.rsplit("\x1f", 1)[-1] if "\x1f" in row_id else row_id

    def _persist_upsert(self, conn, mem: Memory) -> None:
        """执行作用域感知的持久化 upsert（M-25）

        正常路径: 插入 / 同作用域原位更新（rowcount=1）。
        跨作用域 id 冲突: rowcount=0 → 落为作用域限定行 id 重写（同前缀行
        幂等收敛），绝不覆盖他人作用域的行。
        """
        cur = conn.execute(self._PERSIST_UPSERT_SQL, self._persist_row_params(mem))
        if cur.rowcount == 0:
            logger.warning(
                "持久化 id 跨作用域冲突 (id=%s, scope=%s,%s,%s), 落为作用域限定行",
                mem.id, mem.agent_id, mem.neuser_id, mem.user_id,
            )
            scoped_id = "\x1f".join(
                (mem.agent_id, mem.neuser_id, mem.user_id, mem.id)
            )
            conn.execute(
                self._PERSIST_UPSERT_SQL,
                (scoped_id,) + self._persist_row_params(mem)[1:],
            )
            # 重写之后必须把这个身份记回对象上：不记，下一次写回又从业务 id 出发，
            # 一旦那个 id 空出来就插出重复行（§6-227 现网正是两轮之间多出一对）。
            mem.row_id = scoped_id

    @staticmethod
    def _persist_row_params(mem: Memory) -> tuple:
        return (
            # 写回落在**它自己那一行**上：行自带 id 存在就用它（M-25 作用域限定行），
            # 否则才是业务 id。按业务 id 写会把作用域限定行复制成第二行（§6-227）。
            mem.row_id or mem.id,
            mem.content,
            mem.memory_type.value,
            mem.category.value,
            mem.lifecycle_stage.value,
            mem.perspective.value,
            mem.origin.value,
            mem.emotion.value,
            mem.temperature,
            mem.importance,
            mem.access_count,
            json.dumps(mem.metadata, ensure_ascii=False),
            json.dumps(mem.embedding) if mem.embedding else None,
            mem.agent_id,
            mem.neuser_id,
            mem.user_id,
            int(mem.shared),
            json.dumps(list(mem.share_group_ids or []), ensure_ascii=False),
            mem.created_at.isoformat(),
            mem.updated_at.isoformat(),
            mem.last_accessed_at.isoformat() if mem.last_accessed_at else None,
            mem.valid_from.isoformat() if mem.valid_from else None,
            mem.valid_until.isoformat() if mem.valid_until else None,
            mem.occurred_at.isoformat() if mem.occurred_at else None,
            mem.mentioned_at.isoformat() if mem.mentioned_at else None,
        )

    def persist_memory_batch(self, mems: List[Memory]) -> bool:
        """批量持久化（审计 P1-D2：单事务 executemany，替代逐条
        connect+commit——recall 对 top-N touch 落盘曾致每轮 10 次 fsync）。

        返回值＝这批**到底落地了没有**。异常照旧只告警不抛（召回那侧的 touch 落盘是
        副作用，一次查询不该因为温度没写回而整条打回），但要保数据的调用方必须按
        返回值办：引擎的 flush 就是——它若把没落地的批次连同 L0 与恢复文件一起清掉，
        M-11 那条「写入失败不清缓冲」的承诺就是从下面被破掉的（§6-211 实测）。
        """
        if not getattr(self, "_persist_db_path", None):
            logger.warning("正文库路径未配置：%d 条批量持久化没有落地", len(mems))
            return False
        conn = getattr(self, "_persist_conn", None)
        try:
            if conn is not None:
                with self._persist_db_lock:
                    for m in mems:
                        # M-25: 逐行走作用域感知 upsert（单事务内, 提交次数不变）
                        self._persist_upsert(conn, m)
                    conn.commit()
            else:
                # 常驻连接不可用时降级：走池化短连接（ADR 0014：这是"兜底短连接"，
                # 不是常驻连接；池化后连接无需每个调用点自己 close 到真关闭）
                from neurova.core.database import short_transaction

                with short_transaction(self._persist_db_path) as conn:
                    for m in mems:
                        self._persist_upsert(conn, m)
        except Exception as e:
            logger.warning("Persist memory batch failed (%d mems): %s", len(mems), e)
            return False
        return True

    def _persist_memory(self, mem: Memory):
        """将单条记忆写入 SQLite 持久化（经常驻连接；批量入口见
        persist_memory_batch）"""
        strict = (mem.metadata or {}).get("type") == "question_queue"
        if not getattr(self, "_persist_db_path", None):
            if strict:
                raise OSError("Question queue requires durable memory storage")
            return
        try:
            conn = getattr(self, "_persist_conn", None)
            if conn is not None:
                with self._persist_db_lock:
                    self._persist_upsert(conn, mem)
                    conn.commit()
                return
            from neurova.core.database import short_transaction

            with short_transaction(self._persist_db_path) as conn:
                self._persist_upsert(conn, mem)
        except Exception as e:
            # 2026-09-07 修复（audit SUB-P2-18）：原 DEBUG 级吞掉 = 重启静默
            # 丢记忆且无从排查；升级 WARNING 并重试一次（写竞争场景）
            logger.warning("Persist memory failed (id=%s): %s", mem.id, e)
            try:
                from neurova.core.database import short_transaction

                with short_transaction(self._persist_db_path) as conn:
                    self._persist_upsert(conn, mem)
                logger.warning("Persist memory retry succeeded (id=%s)", mem.id)
            except Exception as e2:
                logger.error("Persist memory retry failed (id=%s): %s", mem.id, e2)
                if strict:
                    raise OSError("Question queue persistence failed") from e2

    # ── T2 溯源读写（2026-12-15）：来源与改写前原文的唯一写点/读点 ──

    def _recordProvenance(
        self, mem, *, transformations=None, originalContent=None
    ) -> bool:
        """落一条溯源行（fail-soft：溯源失败不阻断记忆写入）。

        口径：普通 `remember` 不存 `original_content`（NULL）；只有正文改写
        （`_applyContentChange`）存改写前原文并标 `content_update`。
        `creation_context` 固定落作用域三键，读侧据此对跨作用域同 id 行 fail-closed。
        """
        conn = getattr(self, "_persist_conn", None)
        lock = getattr(self, "_persist_db_lock", None)
        if conn is None or lock is None:
            return False
        import uuid as _uuid

        origin = getattr(mem, "origin", None)
        context = {
            "agent_id": str(getattr(mem, "agent_id", "") or ""),
            "neuser_id": str(getattr(mem, "neuser_id", "") or ""),
            "user_id": str(getattr(mem, "user_id", "") or ""),
        }
        try:
            with lock:
                conn.execute(
                    "INSERT INTO memory_provenance "
                    "(id, memory_id, origin, original_content, transformations, "
                    "creation_context, created_by) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        _uuid.uuid4().hex,
                        str(getattr(mem, "id", "") or ""),
                        str(getattr(origin, "value", origin) or "agent"),
                        originalContent,
                        transformations,
                        json.dumps(context, ensure_ascii=False),
                        context["user_id"],
                    ),
                )
                conn.commit()
            return True
        except Exception as e:  # noqa: BLE001 - 溯源是旁路，不阻断记忆写入
            logger.warning(
                "记忆溯源写入失败（不阻断写入）: id=%s: %s", getattr(mem, "id", ""), e
            )
            return False

    def provenanceRecordsFor(self, row, *, limit: int = 20) -> List[Dict[str, Any]]:
        """读一条记忆的溯源记录（新→旧，上限 `limit`）。

        作用域三键（agent/neuser/user）取自记录写入时的 `creation_context`；
        与当前行不一致或缺失的条目一律丢弃——M-25 允许自定义 id 跨作用域重号，
        只按 memory_id 读会把别的作用域的来源混进来。
        """
        conn = getattr(self, "_persist_conn", None)
        lock = getattr(self, "_persist_db_lock", None)
        if conn is None or lock is None or not isinstance(row, dict):
            return []
        memory_id = str(row.get("id") or "")
        if not memory_id:
            return []
        expected = (
            str(row.get("agent_id") or ""),
            str(row.get("neuser_id") or ""),
            str(row.get("user_id") or ""),
        )
        try:
            with lock:
                cursor = conn.execute(
                    "SELECT id, origin, original_content, transformations, "
                    "creation_context, created_by, created_at "
                    "FROM memory_provenance WHERE memory_id = ? "
                    "ORDER BY created_at DESC, rowid DESC LIMIT ?",
                    (memory_id, max(1, int(limit))),
                )
                rows = cursor.fetchall()
        except Exception as e:  # noqa: BLE001 - 读失败按无溯源处理
            logger.warning("记忆溯源读取失败: id=%s: %s", memory_id, e)
            return []
        records: List[Dict[str, Any]] = []
        for item in rows:
            rawContext = item[4] or ""
            try:
                context = json.loads(rawContext)
            except (TypeError, ValueError):
                context = {}
            if (
                str(context.get("agent_id") or ""),
                str(context.get("neuser_id") or ""),
                str(context.get("user_id") or ""),
            ) != expected:
                continue
            records.append(
                {
                    "id": str(item[0] or ""),
                    "origin": str(item[1] or ""),
                    "original_content": item[2],
                    "transformations": item[3],
                    "creation_context": rawContext,
                    "created_by": str(item[5] or ""),
                    "created_at": str(item[6] or ""),
                }
            )
        return records

    def _delete_persisted_memory(self, memory_id: str, owner=None):
        """从 SQLite 删除持久化记忆

        owner 是**行自带**的三元组 (agent_id, neuser_id, user_id)；缺省用当前生效三元组。

        审计修复 (P1-6): 原 DELETE 仅按 id, 知道对方 memory_id 即可越权删除
        任何作用域的持久化行。现强制附带三元组, 跨作用域删不掉。
        调用方若已确知目标行归属（如按批次撤销——批量标签就是授权凭据），
        必须显式传入，因为"行的归属"与"调用现场的归属"本就是两件事：
        按现场三元组删，跨上下文的撤销会删掉内存却留下盘上行，重启即复活。
        M-15: 连接必被归还，execute 抛错也不例外（原 execute 抛错即泄漏连接）。
        busy_timeout 不再在此逐条设置：走池后由池的 PRAGMA 基线统一提供
        （ADR 0014），且借用者本地改动会在归还时被复原。
        M-25: 自定义 id 跨作用域冲突时持久化为作用域限定行, 删除需同时命中。
        """
        if not getattr(self, "_persist_db_path", None):
            return
        from neurova.core.database import short_transaction

        agent_id, neuser_id, user_id = owner or (
            self._agent_id, self._eff_neuser_id(), self._eff_user_id()
        )
        try:
            with short_transaction(self._persist_db_path) as conn:
                scoped_id = "\x1f".join((agent_id, neuser_id, user_id, memory_id))
                conn.execute(
                    "DELETE FROM memories WHERE id IN (?, ?) "
                    "AND agent_id = ? AND neuser_id = ? AND user_id = ?",
                    (memory_id, scoped_id, agent_id, neuser_id, user_id),
                )
        except Exception as e:
            logger.debug("Delete persisted memory failed: %s", e)
