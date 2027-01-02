# -*- coding: utf-8 -*-
"""知识底座事实库 DDL 常量（v1 基线 + v2–v67 迁移 SQL）。

从 `knowledge_facts` 拆出的纯 SQL 常量表：迁移链唯一注册处是
`foundation_schema`，本模块只持有 SQL 文本，不注册、不执行、不依赖运行时状态。
"""

_SCHEMA = """
CREATE TABLE IF NOT EXISTS knowledge_subjects (
    subject_key TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    canonical_label TEXT NOT NULL,
    normalized_label TEXT NOT NULL,
    type_term_id TEXT,
    aliases_json TEXT NOT NULL DEFAULT '[]',
    first_seen_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    merged_into TEXT,
    status TEXT NOT NULL DEFAULT 'active'
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_subject_label ON knowledge_subjects(agent_id, normalized_label);

CREATE TABLE IF NOT EXISTS knowledge_facts (
    fact_id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    subject_key TEXT NOT NULL,
    predicate_term_id TEXT NOT NULL,
    object_term TEXT NOT NULL,
    relation_kind TEXT NOT NULL DEFAULT 'literal',
    content TEXT NOT NULL DEFAULT '',
    content_key TEXT,
    qualifier_hash TEXT NOT NULL DEFAULT '',
    qualifier_json TEXT NOT NULL DEFAULT '{}',
    confidence REAL,
    evidence_state TEXT NOT NULL DEFAULT 'unevidenced',
    status TEXT NOT NULL DEFAULT 'active',
    supersedes_fact_id TEXT,
    contradicted_by_json TEXT NOT NULL DEFAULT '[]',
    valid_from TEXT,
    valid_until TEXT,
    recorded_at TEXT NOT NULL,
    retracted_at TEXT,
    assertions_json TEXT NOT NULL DEFAULT '[]',
    source_turn_id TEXT NOT NULL DEFAULT '',
    assertion_count INTEGER NOT NULL DEFAULT 0,
    injected_count INTEGER NOT NULL DEFAULT 0,
    last_injected_at TEXT,
    adoption_outcome TEXT,
    latest_adoption_outcome TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_fact_triple
    ON knowledge_facts(agent_id, subject_key, predicate_term_id, object_term, qualifier_hash);
CREATE INDEX IF NOT EXISTS idx_fact_subject ON knowledge_facts(subject_key, status);
CREATE INDEX IF NOT EXISTS idx_fact_content ON knowledge_facts(agent_id, content_key);
"""

_SCHEMA_V2 = """
CREATE TABLE IF NOT EXISTS knowledge_conflicts (
    conflict_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    subject_key TEXT NOT NULL,
    predicate_term_id TEXT NOT NULL,
    member_fact_ids_json TEXT NOT NULL DEFAULT '[]',
    member_signature TEXT NOT NULL DEFAULT '',
    severity REAL NOT NULL DEFAULT 0.5,
    recommended_policy TEXT NOT NULL DEFAULT 'manual',
    policy_basis TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    detected_at TEXT NOT NULL,
    resolved_at TEXT,
    resolution TEXT,
    resolved_by TEXT NOT NULL DEFAULT '',
    winner_fact_id TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_conflict_members ON knowledge_conflicts(member_signature);
CREATE INDEX IF NOT EXISTS idx_conflict_status ON knowledge_conflicts(status, detected_at);
"""

# v1 发布之后补的结构必须另起版本：已存在的库 user_version 已经是 1，
# 再往 _SCHEMA 里加东西永远不会被重放（工单 011 首次真数据回填就是这样炸的）。
_SCHEMA_V3 = """
CREATE TABLE IF NOT EXISTS knowledge_activities (
    activity_id TEXT PRIMARY KEY,
    activity_kind TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL DEFAULT '',
    inputs_json TEXT NOT NULL DEFAULT '{}',
    outputs_json TEXT NOT NULL DEFAULT '{}',
    basis TEXT NOT NULL DEFAULT '',
    tool_version TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS knowledge_assertions (
    assertion_id TEXT PRIMARY KEY,
    fact_id TEXT NOT NULL,
    actor_type TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    activity_id TEXT,
    medium_ref TEXT NOT NULL DEFAULT '',
    statement_text TEXT NOT NULL DEFAULT '',
    statement_hash TEXT NOT NULL DEFAULT '',
    asserted_at TEXT NOT NULL,
    weight REAL NOT NULL DEFAULT 1.0,
    verification_state TEXT NOT NULL DEFAULT 'unverified'
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_assertion_identity
    ON knowledge_assertions(fact_id, actor_type, actor_id, medium_ref, statement_hash);
CREATE INDEX IF NOT EXISTS idx_assertion_fact ON knowledge_assertions(fact_id);

-- 内容去重是结构约束而不是"先查后插"：并发写同一内容会各插一行。
-- 空 content_key（无内容身份）不入索引，避免空写入互撞。
CREATE UNIQUE INDEX IF NOT EXISTS ux_fact_agent_content
    ON knowledge_facts(agent_id, content_key) WHERE content_key IS NOT NULL;
"""

# 工单 019b-1：条目（叙述记录）也经咽喉，但正文只有一份、留在叙述层，
# 事实行因此需要种类标记。默认 'triple' 让既有行与既有调用方一字不改。
# 版本号 5 与注册顺序由 foundation_schema 统一持有。
_SCHEMA_V5 = """
ALTER TABLE knowledge_facts ADD COLUMN record_kind TEXT NOT NULL DEFAULT 'triple';
"""

# 批次 K2（断点 N2）：条目被物理清除时，断言行不能跟着删——它是审计链上的一跳，
# 删行会让 `seq` 出空洞、`ActivityDigestChain.verify` 判"链被削过"，巡检面从此常红。
# 所以擦除的落点是**正文置空 + 这一栏打标记**：摘要吃 `statement_hash` 不吃
# `statement_text`，改写正文不动任何一跳。"曾是链上跳"与"现在还在主张"是两件事，
# 置信度按独立来源数聚合，必须只数后者——来源数里留一条已经不存在的说法，
# 等于让死者替活人抬轿。
_SCHEMA_V13 = """
ALTER TABLE knowledge_assertions ADD COLUMN erased_at TEXT NOT NULL DEFAULT '';
CREATE INDEX IF NOT EXISTS idx_assertion_erased ON knowledge_assertions(erased_at, fact_id);
"""

# v55（对照研究 P3-1b，2026-11-19）：断言证据的位置锚定——source_span_json
# 存 {"start","end"}（源文档内字符区间，可选）。能力面：存储＋溯源读面透出；
# 生产写入方（抽取链带位置信息时）按需接线，不携带时零漂移。
_SCHEMA_V55_ASSERTION_SPAN = """
ALTER TABLE knowledge_assertions ADD COLUMN source_span_json TEXT NOT NULL DEFAULT '';
"""

# 按知识命中的 token 归因（批次：反馈/评估剩余缺口）。一次回答命中多条事实时
# 按命中数均分；attribution 列把“均分估计”写成可读事实，不冒充逐条真实成本。
_SCHEMA_V14 = """
CREATE TABLE IF NOT EXISTS knowledge_fact_usage (
    usage_id TEXT PRIMARY KEY,
    fact_id TEXT NOT NULL,
    source_turn_id TEXT NOT NULL DEFAULT '',
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    attribution TEXT NOT NULL DEFAULT 'even_split',
    recorded_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_fact_usage_fact ON knowledge_fact_usage(fact_id, recorded_at);
CREATE INDEX IF NOT EXISTS idx_fact_usage_turn ON knowledge_fact_usage(source_turn_id);
"""

# v15：每轮唯一 turn_id + 成本阶段。v14 的 source_turn_id 是会话级，
# 同会话第二轮会被幂等跳过；turn_id 与 (turn_id, fact_id, phase) 取代它做轮级键。
_SCHEMA_V15 = """
ALTER TABLE knowledge_fact_usage ADD COLUMN turn_id TEXT NOT NULL DEFAULT '';
ALTER TABLE knowledge_fact_usage ADD COLUMN phase TEXT NOT NULL DEFAULT 'generation';
ALTER TABLE knowledge_fact_usage ADD COLUMN model TEXT NOT NULL DEFAULT '';
ALTER TABLE knowledge_fact_usage ADD COLUMN estimated INTEGER NOT NULL DEFAULT 0;
CREATE UNIQUE INDEX IF NOT EXISTS ux_fact_usage_turn_phase
    ON knowledge_fact_usage(turn_id, fact_id, phase) WHERE turn_id <> '';
CREATE INDEX IF NOT EXISTS idx_fact_usage_phase ON knowledge_fact_usage(phase, recorded_at);
"""

# v16：每轮总量/已归因/未归因摘要。fact 行回答“分给谁”，这张表回答“这轮有多少没分出去”。
_SCHEMA_V16 = """
CREATE TABLE IF NOT EXISTS knowledge_turn_usage (
    turn_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    attributed_tokens INTEGER NOT NULL DEFAULT 0,
    unattributed_tokens INTEGER NOT NULL DEFAULT 0,
    attribution TEXT NOT NULL DEFAULT 'even_split',
    recorded_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_turn_usage_time ON knowledge_turn_usage(recorded_at);
"""

# v17：检索侧未归因 token。检索命中里能映射到 fact 的行走 knowledge_fact_usage；
# 映射不到的文档命中不能摊到任何 fact，但成本总数不能丢，落这一列。
_SCHEMA_V17 = """
ALTER TABLE knowledge_turn_usage ADD COLUMN retrieval_unattributed_tokens INTEGER NOT NULL DEFAULT 0;
"""

# v18：无 fact lineage 的文档条目 token 账；entry 级与 fact 级分开记，
# 但轮总量新增 entry_attributed_tokens，避免文档生成 token 被当成未归因。
_SCHEMA_V18 = """
CREATE TABLE IF NOT EXISTS knowledge_entry_usage (
    usage_id TEXT PRIMARY KEY,
    entry_id TEXT NOT NULL,
    source_turn_id TEXT NOT NULL DEFAULT '',
    turn_id TEXT NOT NULL DEFAULT '',
    phase TEXT NOT NULL DEFAULT 'generation',
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    attribution TEXT NOT NULL DEFAULT 'even_split',
    model TEXT NOT NULL DEFAULT '',
    estimated INTEGER NOT NULL DEFAULT 0,
    recorded_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_entry_usage_turn_phase
    ON knowledge_entry_usage(turn_id, entry_id, phase) WHERE turn_id <> '';
CREATE INDEX IF NOT EXISTS idx_entry_usage_phase ON knowledge_entry_usage(phase, recorded_at);
ALTER TABLE knowledge_turn_usage ADD COLUMN entry_attributed_tokens INTEGER NOT NULL DEFAULT 0;
"""

# v19：事实变更历史与业务基线。历史只追加不覆盖，回滚也记一行；
# 基线只存事实 id 引用，不复制正文（正文仍以 knowledge_facts 为唯一权威）。
_SCHEMA_V19 = """
CREATE TABLE IF NOT EXISTS knowledge_fact_versions (
    version_id TEXT PRIMARY KEY,
    fact_id TEXT NOT NULL,
    version_no INTEGER NOT NULL,
    change_type TEXT NOT NULL,
    snapshot_json TEXT NOT NULL DEFAULT '{}',
    operator TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    recorded_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_fact_version_no
    ON knowledge_fact_versions(fact_id, version_no);
CREATE INDEX IF NOT EXISTS idx_fact_version_fact
    ON knowledge_fact_versions(fact_id, version_no);
CREATE TABLE IF NOT EXISTS knowledge_baselines (
    baseline_id TEXT PRIMARY KEY,
    scope TEXT NOT NULL DEFAULT 'global',
    scope_key TEXT NOT NULL DEFAULT '',
    snapshot_json TEXT NOT NULL DEFAULT '{}',
    created_by TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_baseline_scope ON knowledge_baselines(scope, scope_key);
"""

# v20：租户分区。先做读隔离与写入归属；唯一索引也带 tenant，否则两个租户的
# 同一三元组会在同一 agent 下互相顶掉。活动（事件）同列，读侧按租户过滤。
_SCHEMA_V20 = """
ALTER TABLE knowledge_facts ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'default';
DROP INDEX IF EXISTS ux_fact_triple;
CREATE UNIQUE INDEX IF NOT EXISTS ux_fact_triple_tenant
    ON knowledge_facts(agent_id, tenant_id, subject_key, predicate_term_id, object_term, qualifier_hash);
DROP INDEX IF EXISTS ux_fact_agent_content;
CREATE UNIQUE INDEX IF NOT EXISTS ux_fact_agent_content_tenant
    ON knowledge_facts(agent_id, tenant_id, content_key) WHERE content_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_fact_tenant ON knowledge_facts(tenant_id, agent_id, status);
ALTER TABLE knowledge_activities ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'default';
"""

# v21：事实冲突账也按租户分区；检测候选与队列读取都带 tenant。
_SCHEMA_V21 = """
ALTER TABLE knowledge_conflicts ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'default';
CREATE INDEX IF NOT EXISTS idx_conflict_tenant
    ON knowledge_conflicts(tenant_id, status, detected_at);
"""

# v22：业务基线也按租户分区；基线只含引用，但引用本身也不得跨租户可读。
_SCHEMA_V22 = """
ALTER TABLE knowledge_baselines ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'default';
CREATE INDEX IF NOT EXISTS idx_baseline_tenant
    ON knowledge_baselines(tenant_id, scope, created_at);
"""

# v23：主体消解字典也按租户分区。主体表只有标签/别名，不含正文，但同名主体
# 跨租户共享会让图谱投影与消解候选串租户；唯一索引一并带上 tenant。
_SCHEMA_V23 = """
ALTER TABLE knowledge_subjects ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'default';
DROP INDEX IF EXISTS ux_subject_label;
CREATE UNIQUE INDEX IF NOT EXISTS ux_subject_label_tenant
    ON knowledge_subjects(agent_id, tenant_id, normalized_label);
CREATE INDEX IF NOT EXISTS idx_subject_tenant
    ON knowledge_subjects(tenant_id, agent_id, status);
"""

# v24：事实带条目分类，供业务基线按 category 冻结；未知分类留空，不猜。
_SCHEMA_V24 = """
ALTER TABLE knowledge_facts ADD COLUMN category TEXT NOT NULL DEFAULT '';
CREATE INDEX IF NOT EXISTS idx_fact_category
    ON knowledge_facts(tenant_id, category, status);
"""

# v25：本体按租户分区（已拍板：本体归属按租户隔离）。SQLite 改不了主键，
# 两表整体重建：存量行全部归 default 租户，各租户此后各自登记各自的
# 术语/规则——同 term_id/rule_id 跨租户不再冲突，读面也不再互见。
_SCHEMA_V25 = """
CREATE TABLE ontology_terms_t25 (
    tenant_id TEXT NOT NULL DEFAULT 'default',
    term_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    parent_term_id TEXT,
    domain_terms TEXT NOT NULL DEFAULT '[]',
    range_terms TEXT NOT NULL DEFAULT '[]',
    range_kinds TEXT NOT NULL DEFAULT '[]',
    cardinality INTEGER,
    disjoint_with TEXT NOT NULL DEFAULT '[]',
    required_props TEXT NOT NULL DEFAULT '[]',
    version TEXT NOT NULL DEFAULT 'v1',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, term_id)
);
INSERT INTO ontology_terms_t25 (tenant_id, term_id, kind, label, parent_term_id,
    domain_terms, range_terms, range_kinds, cardinality, disjoint_with,
    required_props, version, created_at, updated_at)
SELECT 'default', term_id, kind, label, parent_term_id, domain_terms,
    range_terms, COALESCE(range_kinds, '[]'), cardinality, disjoint_with,
    required_props, version, created_at, updated_at FROM ontology_terms;
DROP TABLE ontology_terms;
ALTER TABLE ontology_terms_t25 RENAME TO ontology_terms;
CREATE INDEX IF NOT EXISTS idx_ontology_parent ON ontology_terms(tenant_id, parent_term_id);
CREATE INDEX IF NOT EXISTS idx_ontology_kind ON ontology_terms(tenant_id, kind);

CREATE TABLE ontology_rules_t25 (
    tenant_id TEXT NOT NULL DEFAULT 'default',
    rule_id TEXT NOT NULL,
    head_predicate TEXT NOT NULL,
    head_subject_var TEXT NOT NULL,
    body_json TEXT NOT NULL DEFAULT '[]',
    negated_predicates TEXT NOT NULL DEFAULT '[]',
    stratification_level INTEGER NOT NULL DEFAULT 0,
    enabled BOOLEAN NOT NULL DEFAULT 1,
    version TEXT NOT NULL DEFAULT 'v1',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, rule_id)
);
INSERT INTO ontology_rules_t25 (tenant_id, rule_id, head_predicate, head_subject_var,
    body_json, negated_predicates, stratification_level, enabled, version,
    created_at, updated_at)
SELECT 'default', rule_id, head_predicate, head_subject_var, body_json,
    negated_predicates, stratification_level, enabled, version, created_at,
    updated_at FROM ontology_rules;
DROP TABLE ontology_rules;
ALTER TABLE ontology_rules_t25 RENAME TO ontology_rules;
CREATE INDEX IF NOT EXISTS idx_rule_head ON ontology_rules(tenant_id, head_predicate, enabled);
"""

# v26：MCP 信息源配置（外部 MCP server 作为知识库信息源，B 方案）。
# 配置与事实同库同迁移链；auth_token 属凭据，读取面（列表）脱敏、单条编辑才回。
_SCHEMA_V26 = """
CREATE TABLE IF NOT EXISTS knowledge_mcp_sources (
    source_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    auth_token TEXT NOT NULL DEFAULT '',
    tool_name TEXT NOT NULL DEFAULT '',
    tool_args TEXT NOT NULL DEFAULT '{}',
    agent_id TEXT NOT NULL DEFAULT 'default',
    tenant_id TEXT NOT NULL DEFAULT 'default',
    created_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_pull_at TEXT,
    last_status TEXT NOT NULL DEFAULT 'never'
);
CREATE INDEX IF NOT EXISTS idx_mcp_source_tenant
    ON knowledge_mcp_sources(tenant_id, name);
"""

# v27：检索脱靶登记（specs/2026-10-30 W2）。0 命中查询的候选别名只进人工审批，
# 机器永不自动合并；同查询重复脱靶在 pending 行上累计 occurrences 不灌水；
# 唯一键带 status——结行后同查询再脱靶允许新起 pending 行，旧行留作审计。
_SCHEMA_V27 = """
CREATE TABLE IF NOT EXISTS knowledge_alias_candidates (
    candidate_id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    raw_query TEXT NOT NULL,
    normalized_query TEXT NOT NULL,
    proposed_subject_key TEXT,
    evidence TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'pending',
    occurrences INTEGER NOT NULL DEFAULT 1,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    decided_by TEXT NOT NULL DEFAULT '',
    decided_at TEXT,
    decide_reason TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_alias_candidate_query
    ON knowledge_alias_candidates(agent_id, tenant_id, normalized_query, status);
CREATE INDEX IF NOT EXISTS idx_alias_candidate_status
    ON knowledge_alias_candidates(tenant_id, status, last_seen_at);
"""

# v36：facts 侧源钟（K-09，台账 §6-570 三项裁定 2026-11-07）。源文档时间与入库钟
# 分离：回填一份"昨天修改的旧文档"，most_recent 裁决读源钟而不是入库钟。
# 无源时间回退 recorded_at（COALESCE 语义在读取侧，列保持可空）；valid_from
# 是业务生效窗，不参与排序。qualifier 是冲突分组键，源钟不进 qualifier。
_SCHEMA_V36 = """
ALTER TABLE knowledge_facts ADD COLUMN source_created_at TEXT;
ALTER TABLE knowledge_facts ADD COLUMN source_modified_at TEXT;
"""

#: v60：共享实体扩展的对象归一表达式索引（AH-5）——反向/兄弟事实按
#: `lower(trim(object_term))` 与主体 `normalized_label` 同口径比较（normalizeLabel
#: 就是 strip+lower，两处不许各写第二套归一）；部分索引限定三元组，叙述行不进。
_SCHEMA_V60_OBJECT_NORM = """
CREATE INDEX IF NOT EXISTS idx_fact_object_norm
  ON knowledge_facts(tenant_id, agent_id, lower(trim(object_term)))
  WHERE record_kind = 'triple';
"""

#: v66（OC-1）：多源外部身份坐标——一个规范 subject_key 可持多个源坐标
#: (source_scope, source_id)；external_key 列保持规范键，不改存量语义。
_SCHEMA_V66_SUBJECT_SOURCE_IDS = """
CREATE TABLE IF NOT EXISTS knowledge_subject_source_ids (
    tenant_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    source_scope TEXT NOT NULL,
    source_id TEXT NOT NULL,
    subject_key TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, agent_id, source_scope, source_id)
);
CREATE INDEX IF NOT EXISTS idx_subject_source_ids_subject
    ON knowledge_subject_source_ids(tenant_id, agent_id, subject_key);
"""

#: v67（OC-2）：事实侧低置信身份人工评审队列——left=新建主体、right=最近既有主体；
#: pending 对唯一；kept 的 pair 不再重提；merged 走 subject 合并原语。
_SCHEMA_V67_IDENTITY_REVIEWS = """
CREATE TABLE IF NOT EXISTS knowledge_identity_reviews (
    review_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    left_subject_key TEXT NOT NULL,
    right_subject_key TEXT NOT NULL,
    similarity REAL NOT NULL,
    origin TEXT NOT NULL DEFAULT 'admission',
    origin_ref TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    decision TEXT NOT NULL DEFAULT '',
    decided_by TEXT NOT NULL DEFAULT '',
    decided_at TEXT,
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_identity_review_pending_pair
    ON knowledge_identity_reviews(tenant_id, agent_id, left_subject_key, right_subject_key)
    WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS idx_identity_review_tenant_status
    ON knowledge_identity_reviews(tenant_id, agent_id, status, created_at);
"""
