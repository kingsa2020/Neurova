# -*- coding: utf-8 -*-
"""Neurflow 存储层基础设施：连接、建表、迁移、关闭与跨域统计。"""
from __future__ import annotations

import sqlite3
import threading
from typing import Dict


class NeurflowStorageBase:
    """Neurflow SQLite 存储基础能力（表结构/迁移/连接生命周期）"""

    def __init__(self, db_path: str = ""):
        """
        初始化存储管理器

        Args:
            db_path: SQLite 数据库文件路径
        """
        # 落点：显式入参 > 数据根下的 `neurflow.db`。原默认值是裸文件名，
        # sqlite 会在**当前工作目录**建库（实测任意 CWD 都会造出 neurflow.db）。
        from neurova.core.data_root import dataLanding

        self.db_path = str(db_path or dataLanding("neurflow.db"))
        self._lock = threading.RLock()
        self._conn = None
        self._pooledWrites = False
        self._init_db()

    def _init_db(self):
        """初始化数据库连接和表结构"""
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False, detect_types=sqlite3.PARSE_DECLTYPES)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")

        # 创建表结构
        self._create_tables()

    def _create_tables(self):
        """创建数据库表结构"""
        with self._lock:
            # 工作流定义表
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS workflows (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    description TEXT,
                    version TEXT DEFAULT '1.0.0',
                    nodes_json TEXT DEFAULT '[]',
                    edges_json TEXT DEFAULT '[]',
                    variables_json TEXT DEFAULT '[]',
                    tags_json TEXT DEFAULT '[]',
                    category TEXT DEFAULT 'general',
                    author TEXT,
                    created_at REAL,
                    updated_at REAL,
                    status TEXT DEFAULT 'draft',
                    template INTEGER DEFAULT 0,
                    public INTEGER DEFAULT 0,
                    metadata_json TEXT DEFAULT '{}',
                    user_id TEXT,
                    project_id TEXT,
                    agent_id TEXT,
                    origin TEXT,
                    safe_version INTEGER,
                    safe_reason TEXT DEFAULT '',
                    safe_at REAL DEFAULT 0,
                    safe_evidence_json TEXT DEFAULT '{}'
                )
            """)
            # P0-1 属主隔离：旧库迁移补 user_id 列 + 存量回填（幂等）
            wf_cols = {
                r[1] for r in self._conn.execute("PRAGMA table_info(workflows)").fetchall()
            }
            if "user_id" not in wf_cols:
                self._conn.execute("ALTER TABLE workflows ADD COLUMN user_id TEXT")
            # B1 归属模型 v2：可空归属双列 + 来源列（旧库幂等补列）
            for col, ddl in (
                ("project_id", "ALTER TABLE workflows ADD COLUMN project_id TEXT"),
                ("agent_id", "ALTER TABLE workflows ADD COLUMN agent_id TEXT"),
                ("origin", "ALTER TABLE workflows ADD COLUMN origin TEXT"),
                ("safe_version", "ALTER TABLE workflows ADD COLUMN safe_version INTEGER"),
                ("safe_reason", "ALTER TABLE workflows ADD COLUMN safe_reason TEXT DEFAULT ''"),
                ("safe_at", "ALTER TABLE workflows ADD COLUMN safe_at REAL DEFAULT 0"),
                (
                    "safe_evidence_json",
                    "ALTER TABLE workflows ADD COLUMN safe_evidence_json TEXT DEFAULT '{}'",
                ),
            ):
                if col not in wf_cols:
                    self._conn.execute(ddl)
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_workflows_user ON workflows(user_id)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_workflows_project ON workflows(project_id)"
            )
            self._backfill_workflow_user_ids()

            # 节点定义表
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS node_definitions (
                    type TEXT PRIMARY KEY,
                    label TEXT NOT NULL,
                    icon TEXT,
                    category TEXT,
                    description TEXT,
                    sub_blocks_json TEXT DEFAULT '[]',
                    inputs_json TEXT DEFAULT '[]',
                    outputs_json TEXT DEFAULT '[]',
                    source TEXT DEFAULT 'builtin',
                    source_id TEXT,
                    version TEXT DEFAULT '1.0.0',
                    tags_json TEXT DEFAULT '[]',
                    deprecated INTEGER DEFAULT 0,
                    idempotent INTEGER DEFAULT 0,
                    tier TEXT,
                    executor_body_json TEXT,
                    status TEXT DEFAULT 'active',
                    created_by TEXT,
                    env_requirements_json TEXT DEFAULT '[]',
                    batch_id TEXT
                )
            """)

            # 旧库迁移：CREATE TABLE IF NOT EXISTS 不会给已存在的表补列，
            # 逐列检测并用静态 ALTER 语句补齐（列名为代码常量，无外部输入）
            self._migrate_node_definitions_columns()

            # 自定义节点版本快照表（更新前快照，供回滚/审计）
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS custom_node_versions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    node_type TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    snapshot_json TEXT NOT NULL,
                    created_by TEXT,
                    created_at REAL
                )
            """)
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_custom_node_versions_type "
                "ON custom_node_versions(node_type)"
            )

            # 工作流触发器表（P1 Step 2）
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS workflow_triggers (
                    id TEXT PRIMARY KEY,
                    workflow_id TEXT NOT NULL,
                    type TEXT NOT NULL,
                    enabled INTEGER DEFAULT 1,
                    config_json TEXT DEFAULT '{}',
                    secret_hash TEXT,
                    secret_encrypted TEXT,
                    rate_limit_per_minute INTEGER,
                    created_at REAL DEFAULT 0,
                    updated_at REAL DEFAULT 0,
                    FOREIGN KEY (workflow_id) REFERENCES workflows(id) ON DELETE CASCADE
                )
            """)
            # 旧库迁移：补 secret_encrypted 列（静态字面量 DDL）
            trigger_cols = {
                r[1]
                for r in self._conn.execute(
                    "PRAGMA table_info(workflow_triggers)"
                ).fetchall()
            }
            if "secret_encrypted" not in trigger_cols:
                self._conn.execute(
                    "ALTER TABLE workflow_triggers ADD COLUMN secret_encrypted TEXT"
                )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_workflow_triggers_wf "
                "ON workflow_triggers(workflow_id)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_workflow_triggers_type "
                "ON workflow_triggers(type)"
            )

            # 工作流版本快照表（P2-4.4）
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS workflow_versions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    workflow_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    snapshot_json TEXT NOT NULL,
                    commit_msg TEXT DEFAULT '',
                    created_by TEXT,
                    created_at REAL DEFAULT 0
                )
            """)
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_workflow_versions_wf "
                "ON workflow_versions(workflow_id)"
            )
            # B6：存量已发布工作流补安全基线（幂等；无版本快照的先补快照）
            self._backfill_workflow_safe_versions()

            # Webhook 投递记录表（P1 Step 7）
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS webhook_deliveries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    trigger_id TEXT NOT NULL,
                    signature_valid INTEGER DEFAULT 0,
                    execution_id TEXT,
                    status_code INTEGER DEFAULT 0,
                    latency_ms REAL DEFAULT 0,
                    created_at REAL DEFAULT 0
                )
            """)
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_webhook_deliveries_trigger "
                "ON webhook_deliveries(trigger_id)"
            )
            # P2 trigger 统一契约：投递重试三列（幂等迁移——老库自动补列）
            _existing_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(webhook_deliveries)").fetchall()}
            if "attempt" not in _existing_cols:
                self._conn.execute("ALTER TABLE webhook_deliveries ADD COLUMN attempt INTEGER DEFAULT 0")
            if "next_retry_at" not in _existing_cols:
                self._conn.execute("ALTER TABLE webhook_deliveries ADD COLUMN next_retry_at REAL DEFAULT 0")
            if "status" not in _existing_cols:
                # 存量行默认 delivered（历史记录不进重试队列）
                self._conn.execute("ALTER TABLE webhook_deliveries ADD COLUMN status TEXT DEFAULT 'delivered'")

            # 执行检查点表（Checkpoint 借鉴：与 workflows 解耦——画布运行时
            # 工作流定义在内存（DRAFT→PUBLISHED 不落库），executions FK 会拒，
            # 故检查点独立存储，支持失败续跑/Probe/审计）
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS execution_checkpoints (
                    execution_id TEXT PRIMARY KEY,
                    workflow_id TEXT NOT NULL,
                    status TEXT DEFAULT 'running',
                    inputs_json TEXT DEFAULT '{}',
                    outputs_json TEXT,
                    node_results_json TEXT DEFAULT '{}',
                    variables_json TEXT DEFAULT '{}',
                    error TEXT,
                    started_at REAL DEFAULT 0,
                    finished_at REAL,
                    duration REAL,
                    updated_at REAL DEFAULT 0
                )
            """)
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_execution_checkpoints_wf "
                "ON execution_checkpoints(workflow_id)"
            )

            # 执行实例表
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS executions (
                    id TEXT PRIMARY KEY,
                    workflow_id TEXT NOT NULL,
                    status TEXT DEFAULT 'draft',
                    inputs_json TEXT DEFAULT '{}',
                    outputs_json TEXT,
                    node_results_json TEXT DEFAULT '{}',
                    variables_json TEXT DEFAULT '{}',
                    started_at REAL,
                    finished_at REAL,
                    duration REAL,
                    error TEXT,
                    agent_id TEXT,
                    user_id TEXT,
                    metadata_json TEXT DEFAULT '{}',
                    FOREIGN KEY (workflow_id) REFERENCES workflows(id) ON DELETE CASCADE
                )
            """)

            # Agent 信息表
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS agents (
                    agent_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    role TEXT NOT NULL,
                    config_json TEXT DEFAULT '{}',
                    flow_id TEXT,
                    created_at REAL,
                    archived_at REAL,
                    status TEXT DEFAULT 'active',
                    capabilities_json TEXT DEFAULT '[]',
                    metadata_json TEXT DEFAULT '{}'
                )
            """)

            # 已连接店铺注册表（密钥不在此表 — SecretStore 按 STORE_{store_id}_* 命名空间）
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS connected_stores (
                    store_id TEXT PRIMARY KEY,
                    platform TEXT NOT NULL,
                    store_name TEXT NOT NULL,
                    user_id TEXT DEFAULT '',
                    seller_id TEXT DEFAULT '',
                    marketplace_id TEXT DEFAULT '',
                    region TEXT DEFAULT '',
                    status TEXT DEFAULT 'pending',
                    last_error TEXT DEFAULT '',
                    token_expires_at REAL DEFAULT 0,
                    extra_json TEXT DEFAULT '{}',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    last_used_at REAL DEFAULT 0
                )
            """)
            # 旧库迁移：CREATE TABLE IF NOT EXISTS 不会给已存在的表补列，
            # 而下方索引硬引用新列——旧库缺列会升级即崩。必须在建索引前执行。
            self._migrate_legacy_columns()

            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_connected_stores_platform "
                "ON connected_stores(platform)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_connected_stores_user "
                "ON connected_stores(user_id)"
            )

            # 创建索引
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_workflows_category ON workflows(category)")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_workflows_status ON workflows(status)")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_workflows_author ON workflows(author)")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_executions_workflow ON executions(workflow_id)")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_executions_status ON executions(status)")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_executions_user ON executions(user_id)")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_agents_flow ON agents(flow_id)")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_agents_status ON agents(status)")

            self._conn.commit()

    def _migrate_legacy_columns(self):
        """为旧库已存在的表补齐后加的列（索引硬引用这些列，缺列升级即崩）。

        仅在 _create_tables 持锁区间内调用。表名/列名为代码常量，
        DDL 全部使用静态字面量语句（逐表 PRAGMA 检测、按需 ALTER）。
        """
        # connected_stores（店铺连接后续新增列）
        cs_cols = {
            row[1]
            for row in self._conn.execute("PRAGMA table_info(connected_stores)").fetchall()
        }
        if cs_cols:
            if "user_id" not in cs_cols:
                self._conn.execute("ALTER TABLE connected_stores ADD COLUMN user_id TEXT DEFAULT ''")
            if "seller_id" not in cs_cols:
                self._conn.execute("ALTER TABLE connected_stores ADD COLUMN seller_id TEXT DEFAULT ''")
            if "marketplace_id" not in cs_cols:
                self._conn.execute("ALTER TABLE connected_stores ADD COLUMN marketplace_id TEXT DEFAULT ''")
            if "region" not in cs_cols:
                self._conn.execute("ALTER TABLE connected_stores ADD COLUMN region TEXT DEFAULT ''")
            if "last_error" not in cs_cols:
                self._conn.execute("ALTER TABLE connected_stores ADD COLUMN last_error TEXT DEFAULT ''")
            if "token_expires_at" not in cs_cols:
                self._conn.execute("ALTER TABLE connected_stores ADD COLUMN token_expires_at REAL DEFAULT 0")
            if "extra_json" not in cs_cols:
                self._conn.execute("ALTER TABLE connected_stores ADD COLUMN extra_json TEXT DEFAULT '{}'")
            if "last_used_at" not in cs_cols:
                self._conn.execute("ALTER TABLE connected_stores ADD COLUMN last_used_at REAL DEFAULT 0")

        # executions（多用户隔离新增列）
        ex_cols = {
            row[1]
            for row in self._conn.execute("PRAGMA table_info(executions)").fetchall()
        }
        if ex_cols:
            if "agent_id" not in ex_cols:
                self._conn.execute("ALTER TABLE executions ADD COLUMN agent_id TEXT")
            if "user_id" not in ex_cols:
                self._conn.execute("ALTER TABLE executions ADD COLUMN user_id TEXT")

        # workflows（模板/公开标记新增列）
        wf_cols = {
            row[1]
            for row in self._conn.execute("PRAGMA table_info(workflows)").fetchall()
        }
        if wf_cols:
            if "template" not in wf_cols:
                self._conn.execute("ALTER TABLE workflows ADD COLUMN template INTEGER DEFAULT 0")
            if "public" not in wf_cols:
                self._conn.execute("ALTER TABLE workflows ADD COLUMN public INTEGER DEFAULT 0")
            if "metadata_json" not in wf_cols:
                self._conn.execute("ALTER TABLE workflows ADD COLUMN metadata_json TEXT DEFAULT '{}'")

    def _migrate_node_definitions_columns(self):
        """为旧库的 node_definitions 补齐自定义节点新增列。

        仅在 _create_tables 持锁区间内调用。DDL 无法使用 ? 占位符，
        因此全部使用静态字面量语句，逐列检测按需执行。
        """
        cursor = self._conn.execute("PRAGMA table_info(node_definitions)")
        existing = {row[1] for row in cursor.fetchall()}
        if "tier" not in existing:
            self._conn.execute("ALTER TABLE node_definitions ADD COLUMN tier TEXT")
        if "executor_body_json" not in existing:
            self._conn.execute(
                "ALTER TABLE node_definitions ADD COLUMN executor_body_json TEXT"
            )
        if "status" not in existing:
            self._conn.execute(
                "ALTER TABLE node_definitions ADD COLUMN status TEXT DEFAULT 'active'"
            )
        if "created_by" not in existing:
            self._conn.execute(
                "ALTER TABLE node_definitions ADD COLUMN created_by TEXT"
            )
        # 节点级重试的幂等声明列（旧库补列，默认 0＝不声明＝不重试）
        if "idempotent" not in existing:
            self._conn.execute(
                "ALTER TABLE node_definitions ADD COLUMN idempotent INTEGER DEFAULT 0"
            )
        if "env_requirements_json" not in existing:
            self._conn.execute(
                "ALTER TABLE node_definitions ADD COLUMN env_requirements_json TEXT DEFAULT '[]'"
            )
        if "batch_id" not in existing:
            self._conn.execute(
                "ALTER TABLE node_definitions ADD COLUMN batch_id TEXT"
            )

    def close(self):
        """关闭数据库连接"""
        if self._conn:
            self._conn.close()
            self._conn = None
        if self._pooledWrites and not self.db_path.startswith(":memory:"):
            from neurova.core.connection_pool import get_connection_pool

            get_connection_pool(self.db_path).close_all()
            self._pooledWrites = False

    def get_statistics(self) -> Dict[str, int]:
        """
        获取存储统计信息

        Returns:
            统计信息字典
        """
        with self._lock:
            stats = {}

            # 工作流数量
            cursor = self._conn.execute("SELECT COUNT(*) FROM workflows")
            stats["workflows"] = cursor.fetchone()[0]

            # 节点定义数量
            cursor = self._conn.execute("SELECT COUNT(*) FROM node_definitions")
            stats["node_definitions"] = cursor.fetchone()[0]

            # 执行实例数量
            cursor = self._conn.execute("SELECT COUNT(*) FROM executions")
            stats["executions"] = cursor.fetchone()[0]

            # Agent 数量
            cursor = self._conn.execute("SELECT COUNT(*) FROM agents")
            stats["agents"] = cursor.fetchone()[0]

            return stats
