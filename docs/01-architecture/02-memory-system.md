# 记忆系统架构设计

> **版本**: v1.0.0 (CogArch 2.0)
> **最后更新**: 2026-12-20（HS-19 文档与配置漂移收口：按当前代码刷新类型/作用域/存储/检索/安全/默认门控/持久化与评测事实）
> **最后核对日期**: 2026-12-20
> **状态**: **[权威] 记忆架构**（`docs/INDEX.md` 记忆层）；检索脊柱的逐环节证据见
> [`memory/retrieval-spine.md`](memory/retrieval-spine.md)

## 1. 概述

### 1.1 设计目标

记忆系统是 Neurova 的核心组件，采用 CogArch 2.0 架构。记忆层由 `manager.py` 的 `MemoryManager`
门面与 `manager_*.py` 组合 mixin（录入/召回/存储/统计/情感/图/生命周期等）组成；**检索**走
七通道引擎（`neurova_recall.py` 的 `NeurovaRecallEngine` + `channels/` 插件通道）与 expert MoE
（`memory_layer/moe_router.py`），逐环节见 [`memory/retrieval-spine.md`](memory/retrieval-spine.md)。

> 历史口径：`MemoryBus` 事件总线从未实装，现行结构不是消息总线驱动的 12 模块体系，而是
> `MemoryManager` 门面 + 多个具名 mixin 模块 + SQLite 持久层 + 进程内热层与向量库。

### 1.2 记忆分类体系

系统使用多维度分类，涵盖 **10 种记忆类型** × **7 种记忆分类** × **5 种生命周期阶段** ×
**4 种视角** × **9 种情感** = 多维记忆空间。值域唯一事实源 = `memory_layer/models.py`。

#### 记忆类型 (MemoryType) — 10 种

| 类型 | 说明 | 示例 |
|------|------|------|
| `semantic` | 语义记忆（事实知识） | "Python 是解释型语言" |
| `episodic` | 情景记忆（事件经历） | "昨天我们讨论了部署方案" |
| `procedural` | 程序记忆（技能操作） | "如何配置 Docker 部署" |
| `pattern` | 模式记忆（行为模式） | "用户总是在周一查看报表" |
| `emotional` | 情感记忆 | "那次失败让我很沮丧" |
| `working` | 工作记忆（临时上下文） | "当前正在处理的任务" |
| `workflow_experience` | 工作流经验（多步工具链打法） | "先抓取→汇总→导出" |
| `tool_memory` | 工具记忆（工具使用沉淀，原独立词表独有成员并入闭集） | "该命令需要先设置工作目录" |
| `asr_transcription` | 语音转写记录（语音记忆桥写入保留类型） | "用户语音转写片段" |
| `tts_usage` | TTS 使用统计（语音记忆桥写入保留类型） | "合成语音使用记录" |

#### 记忆分类 (MemoryCategory) — 7 种

`general`, `conversation`, `knowledge`, `experience`, `tool_usage`, `reflection`, `user_preference`

#### 生命周期阶段 (LifecycleStage) — 5 种

`active`（活跃）、`consolidated`（已巩固）、`archived`（已归档）、`forgotten`（已遗忘）、
`crystallized`（已结晶，温度冻结 100，不参与衰减）。温度分带与状态转换由 `temperature.py` /
`models.py` 驱动，软删/遗忘经 `freshness.py` 与生命周期字段表达。

#### 记忆视角 (MemoryPerspective) — 4 种

`first_person`, `second_person`, `third_person`, `system`

#### 情感类型 (EmotionType) — 9 种

`neutral`, `joy`, `sadness`, `anger`, `fear`, `surprise`, `disgust`, `trust`, `anticipation`

## 2. 存储架构

### 2.1 SQLite 主持久层（memory 域迁移 v17）

主记忆读写路径不是旧文档所说的独立 LSM-Tree 五层引擎，而是 **SQLite 持久层 + 进程内热层**：

- `manager_storage.py` 注册 memory 域迁移（当前到 **v17**），`memories` 主表承载正文、类型、
  分类、温度、重要性、四元作用域列、`valid_from`/`valid_until`、双时间戳与元数据；
  `memories_fts` 为正文全文影子索引。
- 同库伴生持久表：`memory_versions`（v13 版本快照，跨重启可查可回滚）、`standing_answers` 与
  `standing_answer_versions`（v9/v10/v14 常驻答案及结构化版本）、`merge_review_queue`
  （v15 合并复核队列，替代进程内存列表）、`llm_request_ledger`（v16 LLM 调用账本）、
  `agent_directives`（v17 指令/使命硬规则）、`memory_cues`/`memory_cue_attempts`/
  `memory_provenance` 等线索与溯源表。
- 进程内热层：`MemoryManager._memories`（受 `recall.hot_limit` 装载上限控制）与按作用域索引；
  `UnifiedVectorStore`（ONNX/TF-IDF 双后端、质心初始化）承担向量检索；`cognitive_storage_engine.py`
  的 `UnifiedMemoryNode`/`StorageLayer` 仅保留给结晶/推理轨迹等节点投影，不是主记忆读写层。
- 检索 trace 独立落盘：`memory_recall_traces` 迁移域、表 `recall_traces`（四元作用域 +
  `payload_json`），`RecallTraceStore` 可查单条与按作用域列表。

### 2.2 统一记忆节点（节点投影）

`UnifiedMemoryNode` / `StorageLayer` 仍用于认知存储节点投影（例如模式结晶与推理轨迹），
主记忆行的权威字段以 `models.py` 的 `Memory` 与 SQLite `memories` 表为准。

## 3. MemoryManager — 门面与 mixin 模块

### 3.1 装配结构

`MemoryManager` 由 `manager.py` 与一组具名 mixin 组合：`manager_ingest.py`（写入咽喉）、
`manager_recall.py`（召回路径）、`manager_storage.py`（SQLite 持久化/迁移）、
`manager_scope.py`（请求作用域 ContextVar）、`manager_stats.py`、`manager_emotion.py`、
`manager_graph.py`、`manager_cognition.py`、`manager_lifecycle.py`、`manager_registry.py`。
不是通过 `MemoryBus` 事件总线注册 12 个独立模块。

### 3.2 写入咽喉顺序

`remember`（`manager_ingest.py`）统一串联：

1. `MemoryAdmission`（`memory_admission.py`）四态决策 allow / pending / block / redact，
   按四元作用域解析 `sensitive_policy` 覆写（`writeAction` + `excludedTags`）；
2. 认知安全门 `runMemoryWriteGuard`（默认 observe，可配 enforce/off）；
3. `MemorySecurity.screenForStorage(content, scope=...)`（`security.py`）按作用域规则投影
   检测与处置（默认 `DEFAULT_STORAGE_ACTION = "redact"`）；
4. 自动分类/情感标注（可关闭）、metadata 净化、SQLite 持久化与向量/线索索引；
5. 安装门包装（`installMemoryAdmission` / `installMemoryDiscipline`）在 `MemCore` 装配点
   幂等叠加，覆盖 API/技能/聊天/缓冲全部写入汇点。

### 3.3 核心接口

`remember` / `recall` / `recall_flat` / `get_memory` / `get_all_memories` / `update_memory` /
`forget` / `get_stats` / `run_decay_cycle` / `import_memories` / `close`。读面按作用域隔离，
他人用户域默认视同不存在（管理通道显式 `agent_wide` + 管理员门）。

## 4. 作用域与隔离机制

### 4.1 四元作用域 + chat_scope

记忆与相关持久表的唯一作用域口径是四元组
`(agent_id, neuser_id, user_id, chat_scope)`（`entity_normalization.normalizeScope`）：

| 维度 | 说明 |
|------|------|
| `agent_id` | Agent 隔离 |
| `neuser_id` | 系统用户/租户隔离 |
| `user_id` | 对话用户隔离 |
| `chat_scope` | 聊天作用域：`direct` / `room:<id>` / `run:<id>` / `chgrp:<...>` 等显式标签 |

`chat_scope` 由 `collaboration/memory_scope.py` 的 `scope_from_metadata` / `turnScopeContext`
解析；请求作用域由 `manager_scope.set_request_scope` 经 ContextVar 注入，不写共享单例状态。
共享组（`shared`/`share_group_ids`、`share_group.py`）在同一 agent/租户内扩展可见性；
新增持久表必须携带作用域列，行级隔离 fail-closed。

### 4.2 IsolationContext

`IsolationContext`（`isolation.py`）不可变数据类承载 `agent_id`/`neuser_id`/`user_id`/
`shared`/`share_group_ids`，用于存储层守卫与共享组仲裁；`chat_scope` 在 metadata 与四元
规范化处解析，不另起第二套作用域键。

## 5. 多通道检索引擎

### 5.1 七通道

`RecallChannel` 共 **七通道**：六个插件通道（`channels/builtin/` 的 `BUILTIN_CHANNELS`：
`temperature` / `text` / `category` / `graph` / `emotion` / `voice`）加引擎内建的
`temporal` 时间窗通道（`_channel_temporal`，`time_window` 非空时自动启用）。插件通道经
`ChannelRegistry` 注册并在首次召回幂等初始化，按 `enabled_names` 并发采集。

| 通道 | 说明 |
|------|------|
| `temperature` | 温度/活跃度加权（受 D8 相关性门约束，非相关序通道） |
| `text` | 文本/向量相似度（相关性序主通道） |
| `category` | 分类匹配（过滤型通道） |
| `graph` | 图关系/关联线索检索（相关性序主通道） |
| `emotion` | 情感匹配 |
| `voice` | 语音记忆（`asr_transcription`/`tts_usage`） |
| `temporal` | 时间窗过滤与 `occurred_at` 分桶（相关性/时间序主通道） |

### 5.2 RRF 融合（默认）与次级通道系数

生产装配入口 `buildRecallEngine()` 默认 `fusion_mode="rrf"`（`mem_core.py` 构造只走该入口，
不再默认 legacy）：

- `RRF_K = 60`；加权 RRF 主项 `Σ w/(k+rank)` 只对相关序通道（`RRF_RANK_CHANNELS` =
  `text` / `graph` / `temporal`）计全额；
- 非相关序通道（`temperature` / `category` / `emotion` / `voice`）以
  `RRF_SECONDARY_SCALE = 0.25` 降权进入 rank 空间，保留意图权重/反馈语义但不主导相关性序；
- 同分按 `memory_id` 定序（跨引擎/跨进程可复现）；S16 纪律系数 `_disciplinePrior` 以
  promoted/contested 有界权乘入。

旧 `_fusion_score`（legacy 加权求和）仅在显式 `fusion_mode="legacy"` 时保留，不是生产默认路径。

### 5.3 重排（默认 auto + local_rank）

`memoryRerankMode()` 未设环境变量时返回 `auto`；`buildMemoryReranker()` 在 `auto` 下：
配置了 `NEUROVA_MEMORY_RERANK_PROVIDER` 自动切模型重排（成员链 + 冷却/降级 trace），
否则走 `local_rank`（`_buildLocalRankReranker`，通道分列内 min-max 归一 + 融合分 RRF 混合）。
显式 `NEUROVA_MEMORY_RERANK=off/0` 可关闭；`local/local_rank/hybrid/weight/model` 可显式指定。
重排失败 fail-open 回退融合序并记录 `reranker_failed`。

### 5.4 时间、新鲜度与反撤回

- 时间解析：`temporal_query_parser.py` 支持中英文相对/绝对/季度/季节/节假日表达式、非法日期
  不发明时间窗；`parseQueryDate` 允许查询基准日期；`computeDateBoostMultiplier` 做有界乘性
  boost（`DATE_BOOST_MAX=1.25`），`recall`/`recall_flat` 接受 `time_window` 与 `query_date`，
  融合后叠加并写 `last_trace["temporal_query"]`。
- 新鲜度与反撤回：`freshness.py` 的 `memoryFreshnessEnabled()` 默认 on（未设
  `NEUROVA_MEMORY_FRESHNESS` 即 on）；`retractionStatusOf` 统一判定
  retracted(superseded/forgotten/deleted) > invalid > stale > contested > active；
  `applyRetractionToMemories` / `applyRetractionMarkerToLine` 在召回与注入读面追加固定受控
  状态提示（`NEUROVA_MEMORY_RETRACTION_MARK` 默认 on，`_ACTION` 可选 mark/drop）。
- 召回 trace：每次检索写 `last_trace`（通道、融合、重排、时间窗、retraction 等）；
  `RecallTraceStore` 可持久化 `recall_traces`（独立 SQLite 域）供读面复核。

### 5.5 常驻答案与反思

- 常驻答案（`standing_answers.py`）：`standing_answers` 表按四元/chat_scope 存结构化答案
  与 `standing_answer_versions` 历史；`standingGateEnabled()` 默认 on，命中时短路检索
  零检索返回，未命中回退常规检索；`standingSynthesisEnabled()` 合成门控默认 off（显式开启
  才调 LLM 合成）。聊天检索 `chat_retrieval.py` 已接通常驻答案读面与反撤回标记。
- 证据式反思（`evidence_reflect.py`）：`runEvidenceReflect` / `memory_reflect` 工具按
  常驻答案→观察图→原文召回分层取证据，必须检索后作答、编造引用拒绝、证据不足 abstain，
  结果写 `recall_traces`；环境门 `NEUROVA_MEMORY_REFLECT` 默认 on。
- 指令/使命硬规则（`directives_mission.py`）：`agent_directives` 表按作用域存硬性指令/使命，
  渲染在性格与软规则之前，冲突显式报告；API `GET/PUT /api/v1/memory/directives`。

## 6. 温度管理与生命周期

- 命中回温：比例式 `T += (100 − T) × k`，`k` 取 `NEUROVA_MEMORY_HIT_GAIN` > 设置
  `recall.hit_gain`（默认 0.25），封顶受 `temperature.max` 约束。
- 衰减：`run_decay_cycle` 按 `temperature.decay_rate` 与闲置天数走贝叶斯衰减曲线，
  下限受 `temperature.min` 约束；`crystallized` 固定 100 不衰减；`forgotten` 为软删/遗忘态。
- 设置项默认来自 `settings_config.py` 的单一 `PARAM_SCHEMAS`；已退役的无消费方预留键
  （`auto_context.*`/`activation.*`/`graph.time_decay`/`vector_search.max_*`）不再出现在
  读面与写面，读取/写入显式报错（HS-19）。

## 7. 巩固、纪律与队列

### 7.1 睡眠归纳与合并复核

- 睡眠归纳（`sleep_induction.py`）：治理设置 `sleep_induction_enabled` 默认 True
  （显式 env `NEUROVA_SLEEP_INDUCTION=0/1` 最优先）；LLM 缺席时短路并记
  `skipped_no_llm=True`（零选材/零质心扫描）；`consolidation_policy` 按四元作用域配置
  上限/token 预算/mission（治理设置 `consolidation_policies`）。
- 合并复核队列（`merge_review_queue.py`）：表 `merge_review_queue`（memory 域 v15）
  持久化取代旧进程内存列表，带四元作用域、状态、租约与过期回收；审批裁决落库可查。

### 7.2 记忆重纪律（S16）与版本

- `memory_discipline.py` 门控 `NEUROVA_MEMORY_DISCIPLINE` 默认 on（显式
  `0/off/false/no/disabled` 关闭）；候选跨 ≥3 个独立任务转 `promoted`，单次矛盾把已转正旧事实
  标 `contested`（跨 ≥2 独立任务仍矛盾或人工直写才 `superseded` + `forgotten`）。
- 召回消费：`promoted` 乘 `PROMOTED_RECALL_BOOST = 1.15`，`contested` 乘
  `CONTESTED_RECALL_PENALTY = 0.5`（门控关闭恒 1.0）。
- 版本持久化：`version_control.py` 绑定 `memory_versions` 表（memory 域 v13），
  生产快照跨重启可读；API `GET /api/v1/memory/{memory_id}/versions` 与
  `POST .../rollback` 已接线。

### 7.3 LLM 调用账本

`llm_request_ledger.py`（memory 域 v16，表 `llm_request_ledger`）记录蒸馏/重排/归纳/
常驻答案合成/反思等 LLM 调用（默认只存元数据，`NEUROVA_LLM_LEDGER_FULL=1` opt-in 脱敏
保留内容并有更短保留期）；API `GET /api/v1/memory/llm-ledger[/entries]` 只读聚合与明细。

## 8. 安全与准入

### 8.1 内容级规则单源

内容级检测与脱敏唯一实装是 `security/sensitive_info.py` 的 `SENSITIVE_RULES`（覆盖云/CI/
通讯 token、AWS secret、DB URL 变体、密码赋值变体与中文 PII；每条规则带 severity/tags）。
`bank_card` 命中经 `passesLuhn` 校验（16/19 位合法卡号识别，非法 Luhn 不误报/不误脱）；
值形状使用 ASCII 邻接环视以兼容 CJK 邻接并避免内嵌误报。敏感值指纹 `sensitiveFingerprint`
与打码摘录 `buildRedactedExcerptSpan` 供审计复核，审计载荷不含原文。

### 8.2 写入处置与 PII 分级

- 默认写入动作 `DEFAULT_STORAGE_ACTION = "redact"`（`NEUROVA_MEMORY_SECURITY_WRITE_ACTION`
  可显式切换 `log_only/mask/encrypt/redact`）；
- 准入闸 `memory_admission.py` 四态：allow / pending / block / redact；凭据命中脱敏（PEM 私钥
  拒收），低风险 PII（邮箱/IP）就地脱敏，高风险 PII（手机号/身份证/银行卡）转待审队列
  `pending_memories`（人工确认 `allow_sensitive=True` 才放行并审计）；拒绝/待审均写脱敏审计。
- 作用域策略 `sensitive_policy.py` 复用治理设置 `sensitive_policies` 键：按四元作用域配置
  `writeAction` 覆写与 `excludedTags`（按规则 tags 排除），只影响当前作用域、清空回退全局；
  API `GET/PUT/DELETE /api/v1/memory/sensitive-policy`。

### 8.3 加密与遗忘

Fernet 对称加密（持久化密钥文件，缺库/密钥失败显式拒绝不回落一次性密钥）；被遗忘权经
`forget_memory` / 软删恢复与墓碑；审计走 `security/audit_logger.py` 单源。

## 9. 评测与落盘读面

- D7 召回质量：`benchmark/recall_quality.py` 提供固定语料、诱饵/`trap-first`、冻结 fixture
  （`freeze_fixture` / `replay_fixture`）；D8 自动调参 `benchmark/recall_auto_tune.py`
  复用同一冻结重放资产（`evaluation="frozen_replay"`），不在评测中接入付费模型。
- 版本/世代：`memory_versions` + `lineage.py` 谱系；常驻答案读面；`recall_traces` 读面
  （HS-03）；观察态契约（HS-05）；`memory_admission` / 审计复核面。

## 10. 核心文件

| 文件 | 职责 |
|------|------|
| `cognitive_layers/memory_layer/models.py` | 数据模型（`Memory`、`MemoryType` 等 10 类型） |
| `cognitive_layers/memory_layer/manager.py` | `MemoryManager` 门面 |
| `cognitive_layers/memory_layer/manager_ingest.py` | 写入咽喉与 `_writeScope` |
| `cognitive_layers/memory_layer/manager_storage.py` | SQLite 持久化与 memory 域迁移 v17 |
| `cognitive_layers/memory_layer/neurova_recall.py` | 七通道检索、RRF、重排、时间窗 |
| `cognitive_layers/memory_layer/channels/` | 六个插件通道与注册表 |
| `cognitive_layers/memory_layer/freshness.py` | 新鲜度/失效与反撤回标记 |
| `cognitive_layers/memory_layer/standing_answers.py` | 常驻答案读面与版本 |
| `cognitive_layers/memory_layer/version_control.py` | `memory_versions` 持久版本控制 |
| `cognitive_layers/memory_layer/merge_review_queue.py` | `merge_review_queue` 持久复核队列 |
| `cognitive_layers/memory_layer/sleep_induction.py` | 睡眠归纳（默认 on + `skipped_no_llm`） |
| `memory_discipline.py` | S16 候选/promoted/contested 与世代失效 |
| `cognitive_layers/memory_layer/sensitive_policy.py` | 作用域敏感策略（治理设置通道） |
| `security/sensitive_info.py` | 内容级敏感信息规则表/指纹/Luhn 单源 |
| `memory_admission.py` | 四态准入闸、审计指纹与 redactedExcerpt |
| `cognitive_layers/memory_layer/security.py` | `MemorySecurity`、`screenForStorage` |
| `cognitive_layers/memory_layer/recall_trace_store.py` | `recall_traces` 持久 trace |
| `cognitive_layers/memory_layer/llm_request_ledger.py` | `llm_request_ledger` 调用账本 |
| `benchmark/recall_quality.py` / `recall_auto_tune.py` | D7/D8 冻结重放评测 |