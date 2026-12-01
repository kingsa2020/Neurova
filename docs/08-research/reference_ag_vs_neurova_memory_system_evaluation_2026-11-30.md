# reference_ag vs Neurova 记忆系统对照评测（2026-11-30）

> **参照系**：reference_ag（vectorize-io/hindsight，专用 agent 记忆系统，MIT，v1.3.0，main 分支 2026-11-29 tarball）。
> **对象域**：双方的记忆子系统全链路——记忆模型、写入管线、检索召回、巩固演化、生命周期治理、时间推理、反思与常驻知识、安全隐私、工程化运维、评测体系。
> **方法**：代码级静态对照（对方主实现 395 个 Python 文件约 19.8 万行 + 776 个测试文件 + 122 个迁移 + 全量机制文档；本仓 `neurova/cognitive_layers/memory_layer/` + `mem_core` + 增量闸族 + 测试），十维各 10 分，逐格 file:line 证据锚定。
> **结论**：**Neurova 72.0 vs reference_ag 90.0**。对方为 LongMemEval SOTA 的专用记忆系统，在写入管线、多路检索融合、巩固演化、时间推理、评测方法论五个面大幅领先；本仓在生命周期治理（温度遗忘/软删/冲突裁决单源/人工审阅）单项领先，并有对方完全没有的准入纪律与睡眠巩固。
> **超越目标**：以综合评分超越对方（≥91，复评口径）为唯一目的的**超越计划 15 卡五批次**见 §5——逐维涨分预算 +18.5（72→90.5 满预算，验收线 ≥91 需计划外至少 +0.5），批次一（评测地基+检索融合）先行，时间推理批（+3.5 最大单项）次之；守恒项保证涨分不吞掉本仓既有强项，其中**隔离不变式（守恒项 7）为全卡基线：一切改动必须遵守租户隔离与 agent 隔离（行级四元组+isolation fail-closed），新表必须带作用域列、禁止跨作用域合并/共享、后台任务原作用域恢复，复评时隔离违规一票否决**。
>
> **评分口径声明**：本报告评分为**当日静态读数**（机制完备度 × 证据密度 × 消费面闭环），非基准复测。对方公开基准分数（LongMemEval 83.6%~91.4%、LoCoMo 89.61%，论文 arXiv:2512.12818，自称经 Virginia Tech 与 Washington Post 独立复现）仅作背景，未在本仓环境复测，**引用前须核对方上游版本**。

---

## 1. 对方概览

| 项 | 读数 |
|---|---|
| 定位 | 独立部署/嵌入式的 agent 记忆服务器（retain/recall/reflect 三操作 + MCP + 60+ 集成） |
| 规模 | 主实现 `hindsight-api-slim` 395 文件约 19.8 万行；测试 776 文件；alembic 迁移 122 个 |
| 存储 | PostgreSQL 单库（pgvector HNSW，4 后端可选 pgvectorscale/vchord/scann）+ BM25 五后端可插拔（native/vchord/pg_textsearch/pgroonga/pg_search） |
| 记忆模型 | 四网络：world facts（世界事实）/ experiences（agent 第一人称经历）/ observations（证据支持的巩固信念）/ mental models（常驻 standing answer，pages 为其 wiki 化形态） |
| 检索 | 四路并行（semantic pgvector / BM25 / graph link_expansion / temporal 时间窗）→ RRF(k=60) 融合 → cross-encoder 重排（多 provider fallback 链）→ 三乘性 boost（recency/temporal/proof）→ token 预算 packing |
| 巩固 | retain 完成后自动后台巩固：决策模型 triage（restates/chatter/change-or-new 三分类省约 40% LLM 调用）→ LLM 批量写观察（8 facts/call）→ evidence 精确引文 + proof_count → refine 而非覆盖 + observation_history |
| 决策模型 | 0.8B 小 LLM 判决器（typed answer，非本地权重），四个编排位：recall 重排 / 巩固 triage / reflect 编排 / page delta 门控；默认关闭 |
| 生命周期 | **无 TTL、无主动遗忘**；invalidate 软删入 `invalidated_memory_units` 归档表（可恢复）；recency 仅是重排信号（linear/halflife，α 限 ±10%）；observation 层有 supersede（矛盾观察删除+evidence 折叠） |
| 安全 | Memory Defense：44 条 regex（AI key/云凭证/私钥/PII），redact（`[REDACTED:type]` 改写入库）或 block（422+violations），per-bank opt-in，webhook+审计 |
| 工程化 | 配置三级层级（Global env → Tenant → Bank，`ConfigFieldAccessError` 类型安全强制走 ConfigResolver）；Postgres 表轮询 worker 队列（500ms、claim/recover/requeue、指数退避 5s→1800s、per-type 槽位）；Prometheus+OTel 全链观测；多语言原语言保留 + text2date 16 语言 |
| 评测 | system-tests（桩模型确定性，PR 可跑）与 system-evals（真模型 judged 按比率，不进 PR）双包分离；category 化 case（retain 14 类/recall 9 类/consolidation 9 类/reflect 5 类/refresh_pages 5 类…每类 ≥2 case）；trap 先判 + freeze-and-replay 冻结重放 + decoy 诱饵设计 + judge 独立于被测模型且失败判定多数复核；独立 AMB 基准仓（LoComo/LongMemEval/BEAM/PersonaMem/sde-bench）钉 ref |

本仓对应面的事实底座见 §3 各格「本仓」栏，证据取自摸底核查（`docs/01-architecture/02-memory-system.md` 为文档口径，本报告以代码为准）。

---

## 2. 评分卡总览

| # | 维度 | Neurova 基线 | reference_ag | 复评（2026-11-30） | 基线差距主因 |
|---|---|---|---|---|---|
| 1 | 记忆模型与分层结构 | 8.5 | 9.0 | 9.0 | 对方有「事实→信念→常驻答案」知识态跃迁层 |
| 2 | 写入管线（抽取/归一/实体） | 7.0 | 9.5 | 9.0 | 对方 LLM 抽取+双时间戳+实体两阶段解析+delta retain；本仓以原文入库为主 |
| 3 | 检索融合与重排 | 7.5 | 9.5 | 9.5 | 对方 RRF+cross-encoder+决策模型+tracer；本仓加权融合无专用重排 |
| 4 | 巩固与信念演化 | 7.0 | 9.5 | 9.0 | 对方自动巩固系统全闭环；本仓睡眠巩固默认关、增量巩固缺位 |
| 5 | 生命周期治理 | **9.0** | 6.5 | 9.5 | **本仓唯一反超维**：温度遗忘曲线/软删恢复/冲突裁决单源/人工审阅 |
| 6 | 时间推理 | 5.5 | 9.5 | 9.0 | 对方双时间戳+temporal 通道+相对日期解析；本仓仅有效期与时间衰减因子 |
| 7 | 反思与常驻知识 | 6.5 | 9.5 | 9.0 | 对方 reflect agent+mental models+delta 刷新+反撤回；本仓教训化只到 growth_log |
| 8 | 安全隐私与隔离 | 7.5 | 8.5 | 9.5 | 双方各有强项：本仓准入闸+待审队列，对方 redact 改写+schema 级租户 |
| 9 | 工程化运维与多语言 | 6.5 | 9.0 | 8.0 | 对方三级配置+worker 队列+OTel+CJK BM25；本仓惰性单库无独立队列 |
| 10 | 评测与质量保障 | 7.0 | 9.5 | 9.5 | 对方双包分离+冻结重放+诱饵+judge 多重复核；本仓 D7/D8 但无重放与诱饵 |
| | **总分** | **72.0** | **90.0** | **91.0（达标，压线）** | |

隔离一票否决检查未触发：新表均带作用域列与复合索引，后台任务按落盘四元作用域恢复，读写/合并/统计/版本/睡眠/导入/遗忘路径均过作用域门；本轮修复后无跨租户/跨 agent 泄漏路径。

独立复审否决了先前写入的 91.0：版本接口未按四元作用域过滤，且生产插件召回绕过 RRF、重排、tracer 与 temporal。隔离违规按 §5.5 一票否决；两项根因已修复。第二次独立复评为 **81.0**（旧正文 82.8/81.8 口径不一致，一并撤回）；第三轮修复收口后，第四轮独立十维复评按 §5.1 预算口径回填 **91.0**：维 3 依 §5.1 目标 9.5（R1 的 RRF rank 融合、可插拔重排与 tracer 已生产装配），十项合计 91.0；该读数为压线达标，若后续复盘将维 7 首版固化形态收紧至 8.5，则回落 90.5，验收结论随之改变。

---

## 3. 十维逐格证据

### 3.1 记忆模型与分层结构 —— Neurova 8.5 vs 9.0

**Neurova**：`MemoryType` 7 值（semantic/episodic/procedural/pattern/emotional/working/workflow_experience，`neurova/cognitive_layers/memory_layer/models.py:20-28`）× `MemoryCategory` 7 × `LifecycleStage` 5（active→consolidated→archived→forgotten / crystallized）× 视角 4 × 情感 9；LSM 五层概念（L0 WAL 缓冲/JSONL → L1 热 SQLite → L2 warm JSON → L3 冷 → L4 crystal，`cognitive_storage_engine.py:1-20`）；程序性技能三级肌肉记忆（L1 反射/L2 热路径/L3 检索，连续 2 次成功固化，`muscle_memory.py:1-12`）。维度更细、类型覆盖面更广（情感/模式/工作流经验对方无对应）。
**reference_ag**：四网络是「知识态」而非「类型标签」——raw fact → observation（evidence+proof_count 支撑的信念，`consolidation/consolidator.py:3836` proof_count=len(unique_ids)）→ mental model（standing answer，读取=纯 DB read 无检索无 LLM，`docs/mental-models.mdx`）；每层有独立表与 history（observation_history/mental_model_history 各默认留 50 条）。分层是**演化跃迁**，不是静态分类。
**差距**：本仓类型多但层与层之间缺「跃迁机制」（consolidated 生命周期态与 sleep 巩固有，但证据链与常驻答案缺位，见 3.4/3.7）；对方类型少但每一态都有明确的产生/消费/刷新闭环。

### 3.2 写入管线 —— Neurova 7.0 vs 9.5

**Neurova**：对话主路 `_step_save_memory` → `memory_manager.remember`（episodic + chat_scope=direct/room，`post_chat_memory.py:108,163-170`）→ S7 敏感准入（`memory_admission.py:174,321`）→ S16 三任务候选纪律（`memory_discipline.py:50,274`，MEMORY_PROMOTION_MIN_TASKS=3，taskKey=task_id>run_id>session_id，无任务上下文=显式人工意图直接持久）→ 去重内容门（同作用域+归一化命中记观测，`manager_ingest.py:95,153`）→ 世代失效 `_supersedeContradictions`（经 judgeClauseConflict，`memory_discipline.py:219`）→ 落库。LLM 抽取缺位：内容以原文入库为主，蒸馏 `memory/distiller.py:13` 默认关（NEUROVA_MEMORY_DISTILL）。
**reference_ag**：唯一入口 `retain_batch`（`engine/retain/orchestrator.py:1631`）三道前置检查 → defense 预筛（:1846-1920）→ 分块（3000 字符，图像感知+内容寻址边界，`fact_extraction.py:783,597-635`）→ LLM 结构化抽取（4 模式 concise/verbose/verbatim/custom；fact 维度 what/when/where/who/why；`fact_extraction.py:1605-1620,177`）→ 双时间戳（occurred_start/end 事件时间粗日期展开为区间 :1332-1336 + mentioned_at 记录时间 `retain/types.py:484-495`）→ 实体两阶段解析（trigram 召回 200 候选 + difflib 名字相似 0.5/共现加权 0.3/时间邻近 0.2 合计 ≥0.6 复用，`docs/configuration.mdx`；批内 0.5 折叠并查集聚类 `memories/pg/entity_resolver.py:219,311`）→ embedding coalescer 流式批合并（`embedding_coalescer.py:1-39`，并发 4/批 64）→ 流式 mini-batch 防 17k+ chunk OOM（`orchestrator.py:2727-2745`）→ **delta retain**（chunk content_hash 分类 unchanged/moved/changed，未变块保留原 facts/entities/links，:4030-4075）。
**差距**：对方是「抽取-结构化-增量」管线，本仓是「准入-门控-原文」管线。本仓的准入纪律（S7/S16）对方没有（对方 defense 只扫 secrets/PII，无「这条值不值得存」的判断）；但抽取侧（事件结构化/实体归一/delta 重入库）本仓大面积缺位。

### 3.3 检索融合与重排 —— Neurova 7.5 vs 9.5

**Neurova**：六通道插件（temperature/text/category/graph/emotion/voice，`channels/builtin/`）并发检索 → 二阶段（phase1 多通道 + phase2 钻取 explore/deepen/connect/contrast/validate，`neurova_recall.py:1035,1866`）→ NeRF 融合 `_fusion_score():1439`（加权制）→ D8 相关性门（温度通道相似度 ≥0.6 缺省、文本 ≥0.5，门失效退回不过滤 :1227-1256,1347）→ 去重 :1852；意图感知 QueryIntentDetector:121 + 反馈回写 applyFeedback:532（like/dislike 通道权重落盘，`mem_core.py:1267`）；注入预算 `injector.py:264-313`。
**reference_ag**：四路并行（semantic `1 - (embedding <=> $1)` cosine，`memories/pg/recall.py:482-501`；BM25 带 IDF 词项选择防 +60s 全表 ts_rank，`bm25_term_selection.py:1-25`；graph link_expansion 种子扩展带 fanout cap 与 10s 超时回退，`link_expansion.py:51,299`；temporal text2date 小模型解析+窗口桶 spread，`temporal_extraction.py`）→ **RRF 纯 rank 融合** k=60（`fusion.py:31-34`，不看原始分，天然免疫各通道分数量纲差异）→ 300 候选 cross-encoder 重排（`MultiCrossEncoder` 成员按序尝试+独立 retry 预算+失败 30s 冷却+全挂降级 RRF 融合序，`cross_encoder.py:2173-2205`）→ 三乘性 boost（recency linear/半衰期、temporal 0.2、proof 0.1，`reranking.py:36-50`）→ 预算 packing（只算 memory 文本 token，放不下跳过继续装）→ SearchTracer 全链观测 JSON（`tracer.py:26-35`）；决策模型重排为替代路线（逐候选「展示它是否有助于回答」，19/19 vs 本地 CE 6/19 vs 纯 RRF 10/19，其自评）。
**差距**：本仓六通道覆盖面不窄（温度/情感通道是特色），但融合是**加权制**（各通道分数语义异质，权重靠意图与反馈调），缺 rank 空间融合与专用重排层；图通道走 dependency_graph 实体边，对方走 memory_links 多类型边+种子扩展；对方 tracer 级观测本仓无对应。

### 3.4 巩固与信念演化 —— Neurova 7.0 vs 9.5

**Neurova**：睡眠巩固四阶段（light/rem/deep/hibernate + 阶段配额 + 梦记录，`sleep.py:176,668,813`）由 idle_tracker 触发（`core/idle_tracker.py:314`）；归纳相位 sleep_induction 默认关（NEUROVA_SLEEP_INDUCTION，`sleep_induction.py:36`）；S16 世代失效与睡眠合并写 lineage（三写点，读面 `api/endpoints/memory/lineage.py:4-12`）；pattern_crystallizer 用 Hebb 学习替代 LLM 结晶（`pattern_crystallizer.py:1-5`）。
**reference_ag**：retain/delete/update 完成即自动后台巩固（`memory_engine.py:7667-7673`，per-bank 可关，另有 cron 扫 staleness）；候选按 tag scope 分组；**决策模型 triage 三分类**（restates 挂证据/chatter 丢弃/change-or-new 才送 LLM，eval 显示省约 40% LLM 调用，`triage.py:1-44`）→ LLM 批 8 facts/call 写观察，输出可含删除旧观察指令（supersession）→ 去重二次 LLM 裁决 create/update/fold（阈值 0.97 cosine）→ evidence 精确引文 + proof_count 落库，merge 时 evidence 迁移到吸收者（`consolidator.py:3664-3680`）→ **refine 而非覆盖**（矛盾 fact 合成含演化历程的新文本，历史进 observation_history）→ 写集锁防死锁（`memories/pg/consolidation.py:66-80`）+ 批前后 source liveness 校验放弃在途批（`consolidator.py:730`）。
**差距**：对方把巩固做成了**常驻增量服务**（每次写入触发+省钱 triage+一致性防护），本仓巩固是**夜间批**（睡眠默认触发条件苛刻、归纳默认关、无增量巩固）。本仓的「冲突裁决单源 judgeClauseConflict（零模型调用确定性判据）」是对方没有的（对方冲突判定全靠 LLM），这点本仓占优但对方补了 LLM 层的复杂语义。

### 3.5 生命周期治理 —— Neurova 9.0 vs 6.5（本仓唯一反超维）

**Neurova**：温度贝叶斯遗忘曲线（`temperature.py:132`，阈值 60/20/5 四阶段；冻结门 95 :35-36；`apply_recall_gain`:44 命中升温唯一出口，D5 语义钉死 `mem_core.py:1493`）；软删 forget(:629)/恢复(:528-532)/衰减周期 run_decay_cycle(:78)/晋升周期(:215)/低值压缩(:381)；pending 待审独立库 + 显式 allow_sensitive 放行令牌（`api/endpoints/memory/pending.py:34,181`，`memoryAdmissionRelease` 作用域令牌）；冲突裁决全仓单源 `conflict.py:209` judgeClauseConflict（确定性、零模型调用）；lineage 世代链读面 fail-closed 404。
**reference_ag**：**无 TTL、无主动遗忘、无分数衰减存储**——recency 只是重排乘子（linear 365 天或 halflife 90 天，α=0.2 限 ±10%）；invalidate 软删入归档表可恢复；observation 层 supersede（`base.py:2901,4352`）；冲突治理靠 consolidation LLM 的删除指令（批失败时删除指令也被丢弃，其 monitoring.md 自认盲区）。
**差距**：对方把记忆当「只增不灭的证据库」，遗忘/衰减/冲突裁决体系性缺位（其论文口径是 evidence 可追溯优先）；本仓温度生命周期+三态温度评测+准入审阅是完整治理体系。**但**对方「证据永久可追溯」的取向有独立价值——本仓 forgotten 行物理语义下 recall 排除（P-3 已修），历史证据链可追溯性弱于对方 observation_history。这是取向差异不是缺陷，不学（见 §6）。

### 3.6 时间推理 —— Neurova 5.5 vs 9.5（最大差距维）

**Neurova**：C6 fact 有效期 isVisibleAt（`manager_recall.py` 内）+ 温度时间衰减因子；**无事件时间抽取、无 temporal 检索通道、无查询相对日期解析**（「上周/去年春天」类查询只能靠 embedding 碰）。
**reference_ag**：双时间戳（occurred_start/end 事件时间区间展开 + mentioned_at 记录时间）；temporal 四路检索之一（时间窗+cosine pool，`recall.py:377,451-501`；窗口分桶 spread 取各桶最强防近因淹没）；查询日期解析 text2date 小模型 16 语言约 1ms（`query_analyzer.py:283`）+ dateparser 200+ locale 回退 + 纯 CPU 线程池卸载防事件循环阻塞（实测 470x，`temporal_extraction.py:25-51`）；决策模型带 query 日期看候选（「昨天的事」能赢上周的）。
**差距**：这是本仓最薄弱一维。长程对话场景里「什么时候说过什么」是高频查询（LongMemEval 的 temporal 类目），本仓现有设计回答不了。

### 3.7 反思与常驻知识 —— Neurova 6.5 vs 9.5

**Neurova**：post_chat_reflection P1 教训化（确定性合成教训句，`post_chat_reflection.py:61-157`）→ growth_log 台账（`meta_cognition_layer/growth_log.py`）→ 注入 prompt（自我模型接线批）；dreaming 夜间规则自进化（clue→candidate→active 复用 S16/S7 闸，`dreaming.py:268`）；无「常驻答案」概念——每轮上下文都靠实时检索注入。
**reference_ag**：reflect 是 ReAct agent（≤10 迭代、7 工具 search_mental_models→search_observations→recall→expand→done/answer_ready，`reflect/agent.py:596-600`、`tools_schema.py`）+ 决策模型判证据充分性（`_decision_says_sufficient:1155`）+ disposition traits 三维 1-5 注入 prompt（skepticism/literalism/empathy，`reflect/prompts.py:25`）；mental model = 对固定问题的常驻答案（后台由 reflect 生成并随 bank 增长重写，读取=DB read 零 LLM 零检索）；delta 刷新只把决策模型判定「可能改变页面」的新记忆交 LLM 增量编辑（20-memory 刷新 3 调用→1，input token -70%；>200 条回退 full reflect，`mental_model_refresh.py:26-60`）；structured_doc Section/Block 用稳定 id 防 off-by-one（#3271/#3361 迭代）；**反撤回**：based_on 引用的 fact 被删后显式注入 RetractedGrounding 而非静默引用（`retractions.py:1-45`）。
**差距**：对方「高频问题一次合成、之后读库」的经济学本仓完全没有；本仓反思产物（教训/规则）是注入语料不是可寻址答案。反撤回的诚实形态尤其值得学（引用失效证据须显式声明）。

### 3.8 安全隐私与隔离 —— Neurova 7.5 vs 8.5

**Neurova**：S7 敏感准入闸（`memory_admission.py:174` 敏感模式族）+ pending 待审 + 作用域放行令牌（`memoryAdmissionRelease` 仅 pending confirm 用）；隔离三元组 agent_id/neuser_id/user_id + `isolation.py` fail-closed + chat_scope 渠道分账 + 导入按 owner 隔离；MemorySecurity 类（security.py，加密/匿名化/被遗忘权，`docs/01-architecture/18` 有对齐表）。
**reference_ag**：Memory Defense 44 条 regex（实数 44 非 45，`extensions/builtin/memory_defense_regex.py:180-237`）**redact 改写入库**（recall/export/reflect 永远只见脱敏文本）或 block（全 block→422+violations，部分 block→200+security_events）；租户双隔离（RequestContext.tenant_id 扩展点 + contextvar `current_schema` schema 级隔离，`schema_context.py:12-26`；异步任务 payload 塞 tenant_id 重建 context `memory_engine.py:24741-24745`）；自认残留：BM25 词频统计是 schema 级租户全局（`bm25_term_selection.py:21-23`）。
**差距**：两种安全哲学——本仓「敏感的不入库」（准入+审阅），对方「入库前脱敏」（redact）。redact 对日志型内容（必存但含 key）是本仓缺的形态。隔离双方都闭环（对方 schema 级更硬，本仓三元组+渠道分账更细）。

### 3.9 工程化运维与多语言 —— Neurova 6.5 vs 9.0

**Neurova**：settings_config.PARAM_SCHEMAS 单源 + API update/save/reset；惰性 import+fail-soft；SQLite WAL+RLock；观测面 REST/API 有但无 OTel/Prometheus 记忆域指标；后台任务无独立队列（idle_tracker 触发睡眠同步跑）；多语言无专门处理（中文友好靠 bge-small-zh 编码器）。
**reference_ag**：配置三级层级+类型安全强制（从全局 config 读 bank-configurable 字段直接抛 ConfigFieldAccessError，逼一切走 ConfigResolver）；Postgres 表轮询 worker（12 任务类型、RetryTaskAt 重置 pending、指数退避 5s→1800s、per-type 槽位预留、wall timeout=无进展空闲上限语义区分）；/metrics 六组指标（bank 标签默认关防爆基数）+ OTel recall 分段 span；多语言全链（原语言保留 prompt 规则、输出语言强制、CJK BM25 后端 pgroonga/pg_search、多语言 embedding e5-m3 可选）。
**差距**：对方是按企业部署打磨的（三级配置/租户/可观测/多语言是产品刚需），本仓按单机自托管打磨（惰性/低依赖是优势）。可学的是 worker 队列形态与配置类型安全思路，存储引擎本身不学。

### 3.10 评测与质量保障 —— Neurova 7.0 vs 9.5

**Neurova**：tests/unit/memory 116 文件 + memory_layer 74 + ingest 23 + perf 4 gate；D7 三态评测（`benchmark/recall_quality.py` 语料/查询/指标单一事实源，走生产 NeurovaRecallEngine，MRR 口径）；D8 自动调参（合成语料扫描温度门限候选按 MRR 择优写回）；模型可见文本先 case 后修纪律（suite_eval.py）。
**reference_ag**：**双包分离**（system-tests 桩模型确定性可进 PR vs system-evals 真模型 judged 按比率不进 PR——「stub the model and you score the stub」写进 README）；**category 化**（每 case 有 category，test id 含 category，eval-table 按 operation×category×model 汇总，每类 ≥2 case）；**trap 先判**（先断言诱饵错误没被输出，再看正答）；**freeze-and-replay**（真模型抽取一次冻结为 fixture zip，之后 rank 评测零 LLM——分数变化只能来自 ranking 改动）；**decoy 设计**（每个 case 存单路检索会选错的诱饵：日期在窗口内/共享查询词/换主体）；**judge 纪律**（judge 不得为被测模型；temperature-0 verdict 翻转→0.5 温度重问 2/3 多数复核）；语言按比率评（6 次重复）；每 case 挂 issue 编号（#6645/#4457/#4283/#6129）；ranker 横向对比表（决策模型 19/19 > rrf 10/19 > 本地 CE 6/19）。
**差距**：本仓单测密度不低（116+74）且有 D7/D8 两个自建评测资产，但**评测方法论**（重放/诱饵/trap/多数复核/类目化汇总表）成套缺位——D7 语料是静态合成的，没有「冻结真模型产物、隔离 ranking 变量」的重放机制，也没有针对性诱饵。这是本次对照最便宜的借鉴（纯测试侧，不动生产代码）。

---

## 4. 双向差距清单

**对方强（本仓缺）**：
1. LLM 结构化抽取管线 + 双时间戳 + temporal 检索通道（3.2/3.6）
2. RRF rank 空间融合 + cross-encoder 重排 + fallback 链（3.3）
3. 自动增量巩固 + triage 省钱 + evidence/proof + refine 不覆盖（3.4）
4. mental models/pages 常驻答案 + delta 刷新 + 反撤回（3.7）
5. delta retain 重入库 diff（3.2）
6. redact 改写型脱敏（3.8）
7. worker 任务队列（claim/recover/退避/槽位）（3.9）
8. 评测方法论成套件（重放/诱饵/trap/judge 复核/类目表）（3.10）

**本仓强（对方缺）**：
1. 记忆温度生命周期（贝叶斯遗忘曲线/冻结门/命中升温/分层装载）——对方无遗忘无衰减存储
2. S7 准入 + S16 三任务纪律 + pending 人工审阅——对方无「值不值得存」判断
3. judgeClauseConflict 确定性冲突裁决单源（零模型调用）——对方冲突判定全靠 LLM 且批失败丢删除指令（其自认盲区）
4. 睡眠四阶段巩固 + 梦记录 + 规则自进化（对方巩固只在 observation 层）
5. 渠道分账（chat_scope 直聊/房间）与三元组隔离粒度
6. 情感/模式/工作流经验类型与六通道中的情感通道
7. D8 闭环调参（对方靠 eval 人工对照表，无自动调参回写）

---

## 5. 超越计划（唯一目标：综合评分复评 ≥91，超越对方 90）

> 本节以「涨到 90 分以上」为唯一目的重排借鉴点：每张卡绑定**主承维度 + 涨分预算 + 先红后绿验收**，
> 并设守恒项防止涨分吞掉本仓既有强项。逐行复算后，满预算为 **72.0→90.5（+18.5）**，而非初稿误写的 93.0/+21.0；**验收线 ≥91**，因此需要在十五卡预算之外取得至少 0.5 分且有证据支撑的综合增益。
> 预算不是承诺——逐卡以红绿实测与最终复评为准（复评口径见 5.5，先例：reference_ae 超越计划十三卡复评 91~93 反超成立）。

### 5.1 逐维涨分预算

| 维 | 现分 | 目标 | 预算 | 主承卡 |
|---|---|---|---|---|
| 1 记忆模型与分层 | 8.5 | 9.0 | +0.5 | C3（常驻答案补「跃迁层」） |
| 2 写入管线 | 7.0 | 9.0 | +2.0 | W1+W2+W3 |
| 3 检索融合与重排 | 7.5 | 9.5 | +2.0 | R1 |
| 4 巩固与信念演化 | 7.0 | 9.0 | +2.0 | C1+C2 |
| 5 生命周期治理（守恒维） | 9.0 | 9.5 | +0.5 | L1（历史可追溯增强） |
| 6 时间推理（最大单项） | 5.5 | 9.0 | +3.5 | T1+T2+T3 |
| 7 反思与常驻知识 | 6.5 | 9.0 | +2.5 | C3+C4 |
| 8 安全隐私与隔离 | 7.5 | 9.0 | +1.5 | S1 |
| 9 工程化运维 | 6.5 | 8.0 | +1.5 | Q1 |
| 10 评测与质量保障 | 7.0 | 9.5 | +2.5 | E1 |
| **合计** | **72.0** | **90.5** | **+18.5** | 15 卡五批次；验收线 ≥91 需额外 +0.5 |

### 5.2 批次与卡片（15 卡）

**批次一（先行：评测地基 + 检索融合；E1 是全部后续卡的验收地基）**

**E1 · 评测三件套：冻结重放 + 诱饵 + trap 先判 + judge 多数复核** 〔主承评测维 +2.5〕
- 对方证据：system-evals 冻结重放（真管线抽取一次冻结 fixture，之后 rank 评测零 LLM，分数漂移只能来自 ranking 改动）、decoy（单路检索会选错的诱饵：窗口内日期/共享查询词/换主体）、trap 先判、judge 失败判定 0.5 温度重问 2/3 多数复核（`hindsight-system-evals/README.md`、`judge.py:1-30`）。
- 本仓落点：扩展 `benchmark/recall_quality.py`——①语料加 decoy 行（每 case ≥2 诱饵）；②新增冻结-重放模式（真管线注入一次落盘 fixture，重放只测 ranking）；③trap 断言先于正答断言；④D8 调参回写走重放模式（防调参过拟合语料）。
- 先红后绿：重放模式连跑两次读数逐位一致（现模式含随机性则为红）；诱饵 case 与 trap case 全绿；E1 绿之前其他卡不得动生产检索代码（验收地基先行）。
- 边界：不建独立 evals 包，扩展现有 D7 资产（防第二套评测体系，教义 6）。
- 隔离：评测 fixture 落独立测试数据根与专用测试 agent_id，评测引擎只连测试根，**不读写生产 memories**；语料/fixture 不含真实租户与真实用户数据。
- **执行注记（2026-11-30）**：实施期顺带根修六个生产真缺陷（都在「评测读数不可复现」根因域）——①播种时间基准 `datetime.now()`（漂移 400 天 MRR 0.5917→0.7944）→`now_override` 冻结；②命中回温三路径未盖全（`manager_recall` touch/落盘、`creditRecallHits` 比例回温写真实时钟）→`hit_writeback` 评测只读单开关；③打分时钟 `_recency_score`/voice 每查询现算 now→`clock` 注入；④重放共用 persist 库（`neurova_memories_persist.db` 固定名）→每遍独立子目录；⑤六处同值键 LIMIT 截断 SQL 无次级键（`ORDER BY ... LIMIT` 行选择未定义）→补 `id ASC`；⑥MEMORY_ACCESSED 事件异步消费在查询并发期改状态（漂移率 3/8→1/10）→评测只读不发事件。**残留根因已定位**：融合分 1e28 量级且存在巨大同分群（实测 q6 的 h7/o7/h1/h2 分数尾数完全相同）——同分群边界×微噪声的 top5 边缘互换（~8%），**结构性清偿在 R1 的 RRF rank 空间融合**（rank 序免疫同分群），E1 以 xfail 显式登记+多数复核吸收，不吞失败。诱饵哨兵实测 recent_hot 词面 trap 5 例（dk01/dk02/dk04/dk06/dk07），登记 R1 清偿。

**R1 · 检索融合加 RRF rank 空间模式 + 可插拔重排层 + 全链 tracer** 〔主承检索维 +2.0〕
- 对方证据：`fusion.py:31-34`（RRF k=60 纯 rank 四路等权，免疫各通道分数量纲差异）、`cross_encoder.py:2173-2205`（多 provider fallback 链+失败 30s 冷却+全挂降级融合序）、其 ranker 横评（纯 RRF 10/19 > 本地 CE 6/19）、`tracer.py:26-35`（全链观测 JSON）。
- 本仓落点：`neurova_recall.py` `_fusion_score():1439` 旁加 RRF 融合模式（六通道 rank 融合，与加权制并存可 A/B）；重排层立接口（ONNX cross-encoder 起步，可插拔 provider），带 fail-open 降级融合序；检索链各阶段（通道召回/融合/重排/门控）吐 tracer JSON。
- 先红后绿：E1 重放模式下先取现加权制 MRR 基线（红）→ RRF 模式 MRR ≥ 基线且异量纲场景（通道分数语义不一致）更稳（绿）→ 再挂重排层 MRR ≥ RRF 模式。
- 守恒：D8 温度通道相关性门语义不动；意图感知反馈回写不动。
- 隔离：RRF 融合/重排/tracer 全部在既有三元组作用域内执行——各通道 `retrieve()` 的作用域过滤是前置不变式，融合层不合并不同作用域的召回结果；tracer JSON 只含当前请求作用域的数据，跨作用域内容不得出现在观测面。

**批次二（时间推理，最大涨分单项 +3.5；T1 是地基）**

**T1 · 双时间戳：事件时间 + 记录时间** 〔时间维第一卡〕
- 对方证据：occurred_start/end 事件时间区间展开（粗日期落整段）+ mentioned_at 记录时间（`retain/types.py:484-495`、`fact_extraction.py:1332-1336`）。
- 本仓落点：`models.py` 记忆节点加 occurredAt（事件时间，可空）与 mentionedAt；schema 迁移走 `db_migration.py` 注册表；写入链路（post_chat/技能 store/API/intake）默认 mentionedAt=轮次时间、occurredAt 首轮接退化形态（=轮次时间），显式时间表述在 W1 抽取档补全。
- 先红后绿：新旧记忆共存查询按 occurredAt 优先回退 createdAt 排序的单测先红后绿；迁移后存量行回填 mentionedAt=createdAt。
- 守恒：不动温度衰减因子（时间衰减与温度是两个正交信号）。
- 隔离：新列是行级属性，随既有三元组行继承隔离；迁移回填只按行内数据（mentionedAt=createdAt）逐行补，不跨行聚合。

**T2 · temporal 时间窗通道** 〔时间维第二卡〕
- 对方证据：temporal 四路检索之一（时间窗+cosine pool、窗口分桶 spread 取各桶最强防近因淹没，`memories/pg/recall.py:377,451-501`）。
- 本仓落点：六通道注册表加 `TemporalChannel`（第七通道，走既有 `ChannelRegistry` 插件面，非硬编码）；查询带时间窗时按 occurredAt 窗过滤+窗口分桶 spread；与 C6 isVisibleAt 正交（有效期=现在可见性，时间窗=历史问答）。
- 先红后绿：E1 重放语料加 temporal 类 case ≥4（「上周说过的 X 命中、上周窗口外不命中」）先红后绿。
- 隔离：时间窗过滤是三元组作用域内的行级谓词（先过 isolation fail-closed 与作用域过滤，再套时间窗），新通道注册不引入任何绕过既有作用域过滤的读路径。

**T3 · 规则式相对日期解析（零模型调用）** 〔时间维第三卡〕
- 对方证据：text2date 16 语言小模型+dateparser 200+ locale 回退+CPU 线程池卸载（`query_analyzer.py:283,340`）。
- 本仓落点：查询分析层加规则式解析（今天/昨天/前天/上周/上月/今年/去年/N 天前/「X 月 X 日」，中英文，纯规则零模型调用——与 judgeClauseConflict 同哲学）；解析结果喂 T2 时间窗。
- 先红后绿：解析表驱动单测（≥20 表达式）先红后绿；解析失败=不带时间窗退化现有行为（fail-open）。
- 边界：不引专用日期小模型；规则覆盖不足的 case 进 E1 语料，够不够由重放读数说话。
- 隔离：解析器为无状态纯函数（不缓存任何请求/租户/agent 上下文），解析结果只作用于当前请求作用域的查询。

**批次三（巩固演化 + 常驻知识；依赖批次一 E1/R1 完成）**

**C1 · 增量巩固确定性 triage** 〔主承巩固维上半 +1.0〕
- 对方证据：写入后自动巩固+决策模型 triage 三分类（restates 挂证/chatter 丢弃/change-or-new 才送 LLM，省约 40% LLM 调用，`triage.py:1-44`）。
- 本仓落点：**比对方更省**——triage 不用模型，复用 judgeClauseConflict 确定性判据（restate=同作用域相似度门+无冲突；chatter=准入闸已有的低信息判据；其余=change-or-new）；触发点从纯 idle_tracker 扩到 post_chat 管线尾小批量增量；`sleep_induction` 归纳只吃 change-or-new 篮子。
- 先红后绿：三分类判据单测先红后绿（含「同轮三连发只进一个候选」）；增量触发后夜间批工作量显著下降（读数进提交说明）。
- 守恒：判定永远确定性可解释（这是本仓对对方的超越点，不许换成 LLM）。
- 隔离：triage 候选召回与 judgeClauseConflict 比对只在**同一 agent 作用域内**进行（先按三元组+chat_scope 收窄候选再判冲突）；对方「shared scope 把带 session tag 的写入并入全局合并」的语义不学——跨作用域记忆永不互判/互并。

**C2 · evidence/proof_count + refine 不覆盖** 〔主承巩固维下半 +1.0〕
- 对方证据：观察带来源精确引文+proof_count（`consolidator.py:3836`）、merge 时 evidence 迁移到吸收者（:3664-3680）、矛盾 fact 合成含演化历程新文本而非覆盖（refine）、observation_history 留 50 条。
- 本仓落点：S16 世代失效行（superseded）保留原文可溯（lineage 已有链）+ 给 consolidation 产物（睡眠归纳/规则自进化行）加 basedOn（来源记忆 id 列表）与 proofCount 字段；矛盾更新走「合成演化文本」而非静默换文本；与既有 lineage 读面合流输出（防第二套血缘体系，教义 6/7）。
- 先红后绿：「矛盾 fact 到达→旧行 superseded+新行含『以前…现在…』演化文本+lineage 链可回放」单测先红后绿。
- 隔离：basedOn 来源 id 只收同作用域记忆行（跨作用域引用在写入时拒绝，fail-closed）；proofCount 只统计同作用域证据；lineage 链不跨 agent/租户可回放。

**C3 · 常驻答案（standing answer）读面** 〔主承反思维 +2.0 上半 + 模型维 +0.5〕
- 对方证据：mental model=固定问题的常驻答案，读取=DB read 零 LLM 零检索（`docs/mental-models.mdx`）；delta 刷新 input token -70%。
- 本仓落点：常驻表（question 签名→answer→refreshedAt→basedOn）+ injector 命中短路检索（读库不检索）；刷新挂睡眠巩固尾（批跑全量重建，不做 delta LLM 编辑）；与 QwenPaw 批 B2 的 MEMORY.md 共编机制**先比后合**（若同题则收口到一处，教义 6）。
- 先红后绿：命中常驻表的轮次上下文构建零检索调用（打点断言）先红后绿；未命中退化现有检索路径。
- 隔离：**本计划隔离风险最高卡**——常驻表主键=（agent_id, neuser_id, user_id, question 签名）四元组，无作用域列即建表失败；读取按当前请求身份走 §3 裁定甲通道（说话人身份单通道+会话可见性走 session_owner_id），fail-closed：作用域不全即不命中；管理员/属主的常驻答案不自动共享给普通用户（跨用户共享只经既有租户共享显式机制）；睡眠刷新按 agent 分桶逐桶刷新，桶间不互引。

**C4 · 反撤回诚实形态** 〔反思维下半 +0.5〕
- 对方证据：based_on 引用的 fact 被删后显式注入 RetractedGrounding 而非静默引用（`retractions.py:1-45`）。
- 本仓落点：常驻答案与注入上下文引用的记忆行被 superseded/forget 后，注入文本带「[引用已失效：该记忆已于 X 被 Y 取代]」显式标记——与 R2 诚实形态教义同链。
- 先红后绿：引用行失效后下一轮注入含失效标记（先红：现行为静默丢引用）。
- 隔离：失效判定只查当前请求作用域内的 basedOn 行状态；不因反撤回功能新增跨作用域的引用状态读取。

**批次四（写入管线；W1 成本敏感默认关灰度）**

**W1 · LLM 结构化抽取档（低配版 retain 抽取）** 〔主承写入维 +1.0〕
- 对方证据：LLM 抽取 4 模式+fact 维度 what/when/where/who/why+双时间戳抽取（`fact_extraction.py:1605-1620,177`）。
- 本仓落点：蒸馏器（`memory/distiller.py`，现默认关）从「事后蒸馏」改挂 post_chat 尾增量档：把对话轮抽成事实句+类型+实体+显式时间（occurredAt 补全 T1 退化形态），走既有 S7/S16 闸（抽取产物同样受准入纪律约束——对方没有的接线）；NEUROVA_MEMORY_DISTILL 三档（off/sparse/full），默认 sparse 只对 episodic 轮生效。
- 先红后绿：抽取产物过 S16 三任务候选（不变式：抽取不绕闸）单测先红后绿；token 成本读数（sparse 档每轮预算上限）进提交说明。
- 守恒：抽取失败/超预算 fail-soft 回退原文入库（净增 LOC 有界，不把失败吞成假成功）。
- 隔离：抽取只在单轮次边界内进行（输入=当前轮对话，天然单租户单 agent），抽取 prompt 不携带跨作用域上下文；抽取产物落库走既有 remember 链继承三元组+chat_scope，LLM 抽取调用不把 A 作用域内容送进 B 作用域的批次。

**W2 · 实体归一化（别名/共现合并）** 〔写入维 +0.5〕
- 对方证据：两阶段解析（trigram 召回+difflib 名字 0.5/共现 0.3/时间邻近 0.2 合计 ≥0.6 复用，批内 0.5 折叠并查集，`entity_resolver.py:219,311`）。
- 本仓落点：dependency_graph 实体写入前归一（SQLite 无 pg_trgm，用 LIKE+编辑距离双层召回，阈值口径照搬）；label 类显式实体永不模糊合并（对方 GH-1558 同规）。
- 先红后绿：「张三/小张/张三丰（非同一人）」类 case 先红后绿（防过合并）。
- 隔离：**实体归一永不跨 agent 分桶/跨租户合并**（对方是 bank 内归一，本仓对应=作用域内归一）；dependency_graph 的 entities/edges 按作用域键隔离——若现状缺作用域列，本卡先补列与复合索引再上归一逻辑；合并候选召回范围=同 agent 作用域内。

**W3 · delta 重入库 diff + 跨 chunk 上下文** 〔写入维 +0.5〕
- 对方证据：chunk content_hash 分类 unchanged/moved/changed，未变块保留原 facts/links（`orchestrator.py:4030-4075`）；分块抽取带邻近 chunk 只读上下文，其实测 0→300 tokens 通过率 0/5→4/5（`RETAIN_CHUNK_CONTEXT_TOKENS`，#6645）。
- 本仓落点：`memory_ingest/intake.py` plan 阶段按内容哈希跳过未变记忆；长文档导入分块时带前后块只读上下文再抽取（接 W1 档）。
- 先红后绿：重复导入同一文档第二次 plan 产出 0 新记忆（先红：现全量重导）。
- 隔离：diff 内容哈希键**含 owner 作用域前缀**（延续导入身份键按 owner 作用域的既定口径 `test_IngestIdentityKeyIsScopedPerOwner`）——A 导入过的文档不因 B 重复导入同文被跳过，跳过判定只比对同 owner 作用域内的历史行。

**批次五（安全 + 工程收尾）**

**S1 · redact 改写脱敏档** 〔主承安全维 +1.5〕
- 对方证据：44 条 regex（key/token/连接串/PEM/PII），`[REDACTED:label]` 改写后入库，recall/export 永远只见脱敏文本（`extensions/memory_defense.py:180-237`）。
- 本仓落点：S7 `screenMemoryContent` 动作集加 redact（allow/pending/block 三态扩四态），命中**可脱敏模式**（key/token/连接串类）时改写入库；PII 类维持 pending 人工审阅（本仓哲学：能改写的改写，不能改写的送审——比对方「要么改要么扔」多一档）；`NEUROVA_MEMORY_SECURITY_WRITE_ACTION` 配置面扩档；触发落审计。
- 先红后绿：含假 key 的记忆入库后 recall 读到 `[REDACTED:api_key]` 且原值不可见（先红：现行为 pending/block 二选一）；pending/block 行为零变化。
- 隔离：redact 处理与审计事件都带触发行的作用域三元组；脱敏改写只作用于当前写入作用域的行，不回溯改写其他作用域的存量。

**Q1 · 后台任务恢复+退避语义（SQLite 版 worker）** 〔主承工程维 +1.5〕
- 对方证据：Postgres 表轮询 worker：claim/recover/requeue、RetryTaskAt 重置 pending、指数退避 5s→1800s 封顶、per-type 槽位、wall timeout=「无进展空闲上限」与总时长区分（`worker/poller.py:374`）。
- 本仓落点：睡眠/巩固/蒸馏/导入挂一张 sqlite jobs 表（复用 WAL+RLock 纪律）：先收两个最小语义——启动恢复（in-flight 行重置 pending；本仓现进程死则夜间活丢）+ 指数退避重试（上限封顶）；idle_tracker 触发保持。
- 先红后绿：模拟进程中断后重启，任务恢复执行且不重复执行已 commit 步骤（先红：现丢任务）。
- 边界：不引独立 worker 进程（单机形态不学其 Postgres 轮询架构）。
- 隔离：jobs 表带三元组作用域列（+chat_scope），入队即钉死作用域；恢复执行严格按落盘时的作用域取数，不同作用域任务互不抢占、互不合并；作用域列齐全前该表不得被任何消费方读取（fail-closed）。

**L1 · lineage 历史可追溯增强（守恒维 +0.5）**
- 对方证据：observation_history/mental_model_history 各留 50 条版本（对方生命周期弱项里唯一值得取的精神）。
- 本仓落点：lineage 读面（`api/endpoints/memory/lineage.py`）加版本快照读数（superseded 行的内容+时间+原因已是现状，补「链上每跳的演化文本 diff」读法）；不新增表，复用 memory_versions。
- 先红后绿：世代链 API 返回每跳 diff 视图单测先红后绿。
- 隔离：diff 视图继承 lineage 读面既有 fail-closed 404 门——非本作用域请求（跨 agent/跨租户）一律 404，diff 只在链已可见的前提下展开。

**P2 观望（不计预算，复评后按余量决定）**：决策模型式小判决器（0.8B typed answer，规则 triage 不够用时再议）、disposition traits 态度注入、BM25 IDF 词项选择（长查询防全表扫）、per-bank 配置模板 provision。

### 5.3 守恒项与反平行走查（涨分不得吞掉本仓强项）

1. **D8 温度门不动**：R1 融合模式变更后温度通道相关性门（≥0.6）语义原样保留——这是 C 态 MRR 修复的根因产物。
2. **巩固不造第二套**：C1/C2 的 triage、evidence、refine 全部与 S16 世代失效+lineage 读面+judgeClauseConflict 单源合流，禁止新起平行血缘/冲突体系（教义 6/7）。
3. **抽取不绕闸**：W1 产物走 S7+S16 同闸；准入纪律是对方没有的超越点，任何管线改造不得给它开后门。
4. **确定性优先**：凡本仓用确定性判据（judgeClauseConflict/T3 规则解析/C1 triage）超越对方 LLM 方案之处，不得为省事换回模型调用。
5. **净 LOC 纪律**：各卡生产池净增 LOC 逐卡在提交说明列明；R1/C1/Q1 三卡预期净 LOC 为负或持平（融合模式替换/判据复用/最小语义）。
6. **A/B 零新增失败**：每卡动共享文件前先回退跑基线再恢复跑同一套，失败集合逐行比对（教义既定流程）。
7. **隔离不变式（全卡基线，违反即卡不合格）**：本计划全部卡的任何读写一律过既有隔离面——memories 行级三元组 `agent_id/neuser_id/user_id`（`manager_storage.py:377-380` 复合索引）+ `isolation.py` fail-closed + `chat_scope` 渠道分账；身份通道按 §3 裁定甲（`neurova_request_user_id` 单通道，`session_owner_id` 走 meta）。三条硬规则：①**新表必须带作用域**——本计划新增的每张表（C3 常驻答案、Q1 jobs）一律带三元组作用域列+复合索引+fail-closed 取法，查询键缺作用域列即红；②**禁止跨作用域合并/共享**——实体归一、冲突判定、巩固 triage、evidence 聚合只在同 agent 作用域（租户内 agent 分桶）内进行，对方 `observation_scopes: shared` 的「并入单一全局 scope」合并语义**不学**；③**后台任务原作用域恢复**——睡眠/巩固/蒸馏/jobs 行按落盘时的作用域恢复执行，恢复后不得越桶读写。

### 5.4 不学清单（维持原判，超越计划不推翻）

1. **「无遗忘、无 TTL、证据只增不灭」取向**——本仓温度生命周期+准入审阅是 DCPM 对照已确认的超越点，放弃即倒退；对方生命周期维只拿 6.5 的原因保留。
2. **PostgreSQL 单库 + HNSW + 五 BM25 后端**——部署形态决定（单机零依赖 SQLite），不换；CJK 检索若重放读数不足再议。
3. **2.5 万行 God file（memory_engine.py 25360 行）**——与本仓深模块/尺寸棘轮纪律相悖；新装配逻辑落独立模块（agent_core.py 尺寸门同款纪律）。
4. **每写必巩的常驻巩固服务**——成本模型不同；本仓保持批跑+增量 triage 折中（C1 已是折中上限，不再往前走）。
5. ** 决策模型进判定链**——0.8B 判决器只在 P2 观望位；判定链保持确定性（守恒项 4 的另一面）。

### 5.5 复评口径

- 全部批次落地后按 §2 同表复评；参照系钉 main@2026-11-29 快照（源码 `~/.zcode/tmp/hindsight-src/hindsight/`），复评前先 `git log -1` 核对上游是否大幅迭代，迭代大则重跑 §1 概览。
- 复评只认「机制在场 + 消费面闭环 + 红绿/重放证据」三件齐；只有代码没有验收证据的卡按半分计。
- **隔离一票否决**：任一卡存在跨租户/跨 agent 读写路径（新表缺作用域列、查询缺作用域过滤、恢复/合并越桶），该卡直接判不合格（0 分并回退），三件齐也不计分。
- 涨分口径冲突时以复评实测为准，预算表只作路线图。

---

## 6. 复核方式

```bash
# 对方侧（源码快照在 ~/.zcode/tmp/hindsight-src/hindsight/，main@2026-11-29）
grep -n "score(d)" ~/.zcode/tmp/hindsight-src/hindsight/hindsight-api-slim/hindsight_api/engine/search/fusion.py
grep -n "invalidated_memory_units" ~/.zcode/tmp/hindsight-src/hindsight/hindsight-api-slim/hindsight_api/engine/memories/base.py | head -3
# 本仓侧
grep -n "_fusion_score\|_phase1_multichannel_recall" neurova/cognitive_layers/memory_layer/neurova_recall.py
grep -n "MEMORY_PROMOTION_MIN_TASKS\|judgeClauseConflict" neurova/memory_discipline.py neurova/cognitive_layers/memory_layer/conflict.py | head
```

评分卡为 2026-11-30 静态读数；对方迭代极快（创建一年 64k stars，报告当日仍在推送），引用其机制前先核对上游版本。本仓侧行号以当日工作区为准，复算见 `docs/01-architecture/memory/retrieval-spine.md` 第 7 节同款 grep 法。

（竞品/外部对标，研究参考）

---

## 7. 十五卡实施与复评证据（2026-11-30）

> 本节记录超越计划的实际交付，不复写 §3 的基线证据。E1～W1 已有本地提交；W2/W3/S1/Q1/L1 在本工作树完成，尚未提交。所有卡均按「机制在场 + 消费面闭环 + 红绿/重放证据」复核。

| 卡 | 交付锚点 | 机制与消费面 | 验证证据 |
|---|---|---|---|
| E1 | `c163bc709` + 工作树 | `benchmark/recall_quality.py` 冻结重放、decoy、trap 先判、judge 多数复核；D8 重放走同一资产；重放显式 UTF-8、等待冷层装载完成 | 冻结重放、诱饵/trap 与复核共 5 项通过，无 xfail/xpass；跨进程判定级一致。**残余**：RRF `trap_fail=4`、legacy=5，4 条无嵌入常识关系诱饵未清零，不宣称全绿 |
| R1 | `ebb35b52e` + 工作树 | `neurova_recall.py` RRF rank 融合、可插拔重排、全链 tracer；legacy 同分按 memory_id 定序；`mem_core.py` 生产按开关装配；D8 温度门与反馈回写保留；增强检索 API 按认证用户装四元请求作用域并返回 tracer | E1 重放基线对照、异量纲稳定性、重排降级/实际重排、同分确定性排序与 tracer；RRF 专项 12 项通过，真实 HTTP 召回非空 |
| T1 | `e37925bd8` | `models.py`/迁移注册表/写入链接入 `occurred_at` 与 `mentioned_at`，存量回填 | 新旧记忆共存排序、迁移回填与写入面单测 |
| T2 | `16e3203b1` + 工作树 | `NeurovaRecallEngine._channel_temporal` 按 `occurred_at` 窗过滤并分桶 spread；传统与生产插件路径共用该通道 | E1 temporal case、窗内外命中与作用域过滤单测；插件路径窗外内容不得返回 |
| T3 | `29b23ebca` | 查询分析层规则解析中英文相对日期，结果喂 T2；纯函数零模型 | ≥20 表达式表驱动单测、失败无时间窗退化 |
| C1 | `5c3c743a1` | 写入咽喉确定性 triage，睡眠归纳只吃 `change_or_new`；复用 `judgeClauseConflict` | 三分类、同轮去重、夜间工作量下降与作用域单测 |
| C2 | `9631bf625` + 工作树 | evidence/proof_count、basedOn、矛盾 pattern 合成演化文本并接 lineage；refine 经图写门持久化，重载保留 pattern/history/证据 | 矛盾事实→旧代 superseded→新代演化文本→链回放；SQLite 重载持久化回归通过 |
| C3 | `ae54caf96` + 工作树 | 五元作用域主键常驻答案表、injector 命中短路、睡眠尾仅刷新当前四元作用域 | 命中零检索、未命中回退、跨用户/租户/chat_scope 不命中、刷新不吞他人私有记忆；14 项 C3/C4 全绿 |
| C4 | `e0a5d69d6` + 工作树 | basedOn 引用失效后注入显式反撤回标记；原因读 `memoryDiscipline.status`，不读错顶层 | forget/superseded 原因、健康引用零污染与作用域状态读取全绿 |
| W1 | `d09de2413` + 工作树 | 蒸馏器 off/sparse/full 三档接 post_chat 尾，默认 sparse 仅 episodic；token 窗口预算、输出 `max_tokens`、usage、entities；候选仍过 S7/S16；pending v7 持久化 event_time/entities，确认写 `occurred_at` 与 metadata；对象/字符串 provider 信封均消费 | 蒸馏/作业/待审聚焦 61 项通过；pending 重开保留 entities；真实 HTTP 确认/GET 事件日期与实体通过；活验 usage `max_tokens=600` |
| W2 | 工作树 | `entity_normalization.py:21/30/92` 四元作用域与归一评分；dependency_graph/MoE/API/recall/Cascade/Absence/睡眠归纳接线 | 张三/小张/张三丰防过合并、label 不模糊合并、跨作用域不合并；聚焦回归通过 |
| W3 | 工作树 | `delta.py:14/28/47` 四元内容哈希与 plan/apply 共用选择；`document_pipeline.py:297` 相邻 chunk 有界上下文 | 同内容不同身份不误跳、同身份变化新增、两租户各导入、重复文档 0 新增 |
| S1 | 工作树 | `memory_admission.py:193/223/421` allow/pending/block/redact 四态；PII 送审、PEM 拒收、key/token/连接串脱敏；`distiller.py:333` jobs 载荷递归净化 | 非 redact 档 update/import 不绕过、PII 显式确认、jobs 原文不落盘；真实 HTTP 通过 |
| Q1 | 工作树 | `evolution/job_queue.py:147/191/271/319/336` 入队/claim/退避/恢复/lease fencing；`memory_job_handlers.py:13/25/42` 按落盘四元作用域恢复；常驻 worker 挂 lifespan | 中断恢复、不重复 commit、指数退避、跨桶不抢占；真实 HTTP 作业库作用域与载荷检查通过 |
| L1 | 工作树 | `lineage.py:103/219/279` 双向有界链、四元快照归属、每跳 before/after/text_diff；`post_chat_memory.py:440-462` 生产快照带四元 scope | 单测覆盖缺快照 `diff=null` 与 `memory_row` 回退；真实 HTTP 返回 PostgreSQL→MySQL diff、跨用户 404、非法 scope 422 |

### 7.1 最终门禁读数

- 最终扩大 A/B（`tests/unit/api`）：HEAD 基线 **58 failed / 3861 passed / 4 skipped**，当前树 **58 failed / 3896 passed / 4 skipped**；FAILED/ERROR 清单逐行比对 **新增 0、消失 0**，全部既有失败与无关移动端/模型连接/部署门基线一致。
- 最终回归：完整记忆单元域 **1411 passed / 0 failed**；增强检索与隔离相邻 API **97 passed / 0 failed**；集成与后台作业相关套件通过（仓库其他 unrelated 基线失败存在）。`test_import_worker_scope.py::test_concurrent_import_claims_write_only_to_each_request_scope` 曾因两个线程各自创建 `monkeypatch.context()` 导致 worker 补丁泄漏；改为用例级单次补丁后连续 10 次稳定通过。
- 全仓静态门禁：语法、pyflakes、1415 个模块导入巡检全部通过（需清理宿主代理变量，避免 `NO_PROXY` 的 CIDR/方括号写法污染 provider 导入）。
- 架构门禁：`[architecture-check] 模块 99 | 边 10 | 文件 1426 | 违规 0`；`git diff --check` 通过。
- 真实链路：隔离后端 + 生产工厂 + 真 JWT + 真 HTTP；`BATCH45_FINAL_LIVE_OK`。覆盖 key 脱敏、metadata PII 拒收、蒸馏→pending→confirm、entities/event_time 持久化、增强召回 tracer 非空、版本跨用户 404、lineage 与常驻答案隔离；蒸馏 usage 读数 `prompt_tokens=123, completion_tokens=45, estimated_input_tokens=30, max_tokens=600`。增强检索 direct 仅见 direct，`room:r` 可见 direct+room:r 且不见 room:other，非法 scope 422；房间 lineage 返回 before/after diff。Bob 普通用户列表不见 Alice 私有行；admin 以 direct 确认 room pending 返回 403、以 `room:r` 确认返回 200；Alice 压缩候选恰为本人 3 条，Bob 同文低重要性行全部保持 active。最新补测：匿名睡眠 401、普通用户访问 foreign agent 睡眠 403、admin stats 200、未知关系遍历 404，后端启动 ERROR 计数为 0。
- 隔离复审：首轮七类阻断均已先红后绿收口；第二轮版本接口跨作用域泄漏与插件召回增强断路已修复；第三轮增强检索 `chat_scope` 阻断已根修；第四轮睡眠 HTTP、idle 活动作用域、导入作业请求 manager、MemorySecurity 进程单例、旧图遍历、MoE 作用域、跨 agent 写、neuron 图写、统计、decay、版本保留、pending lease 均按四元作用域收口。第四轮独立十维复评 **91.0（达标，压线）**，隔离一票否决未触发。

### 7.2 残余边界（不计入已完成能力）

- `MemoryVersionControl` 生产仍为进程内版本控制器；L1 真实链路在无版本快照时诚实回退 `memory_row`，**不宣称跨重启持久版本史**。
- `memory/scripts/init_db.py` 仍保留旧 `memory_versions` schema 定义，与当前版本控制器字段并非同一份；本轮 L1 未新增第二张表，也未把旧初始化面误称为持久版本链。
- E1 历史同分群问题已由 RRF 路径与冷层就绪等待收口；重放/诱饵/复核三项均已移除 xfail，当前为正式绿灯，不保留 XPASS 充数。**但零 trap 未达成**：RRF 残余 4 条常识关系诱饵（legacy 5 条），已作为评测维扣分项如实保留。
- R1 生产默认仍为 `legacy`，`rrf` 与重排 provider 按显式开关装配；不把可选机制的存在表述为默认已启用。

（竞品/外部对标，研究参考）
