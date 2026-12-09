# reference_ah 本体知识单元与检索增强实施计划（2026-12-02）

> **性质**：实施计划（备稿待拍板，源自 2026-12-02 对参照系 ah 的源码级研读）。
> **对象**：用户投递的事件-实体 SQL-Retrieval 知识库参照系（应用壳 HEAD 2026-11-13；
> 引擎 sdist 0.15.0，MIT，源码可审计）。研究参考仅作背景，**不可作事实源**；
> 命名、结构与措辞全部本仓自造，不搬运对方代码或提示词（`AGENTS.md` §2 原创性条款）。
> **本仓基线**：`main` 分支当前工作树；本体域以 `neurova/knowledge/ontology/` 与
> `neurova/knowledge/foundation/` 为准。
> **纪律**：修复教义 R1–R7 全适用——每卡先红后绿、live-verify 真链路自证、
> 单一事实源（不建平行体系）、全命中点扫荡、净 LOC 去向逐条列明。
> **§3.1 租户隔离为全卡硬约束；§3.2 实施准出清单缺一不算完成。**
> **不重复立项**：2026-11-05 的
> [`reference_r_vs_neurova_event_graph_retrieval_comparison_2026-11-05.md`](../08-research/reference_r_vs_neurova_event_graph_retrieval_comparison_2026-11-05.md)
> 已覆盖「图影子路由/事实池/更新重抽/双向量」四项；本计划只做**本体域**的增量：
> 证据粒度、抽取契约、语义种子召回、共享实体扩展、本体检索评测。

---

## 0. 一页结论与卡片总表

**结论摘要**

1. 参照系 ah 的“本体”很轻：11 个内置实体类型 + event/entity 关联 + 自动抽取；其强项不在
   形式化，而在**把知识单元、证据、检索串成一条闭环**。
2. 本仓 ontology 的 TBox/治理/互操作远厚于对方，真正缺的是三段：
   **① 抽取产物的证据粒度（只到整条 entry，不到 chunk/字符区间）；
   ② 本体主体/事实的语义召回（锚点是子串匹配，事实只有默认关的 BM25）；
   ③ 共享实体的查询时扩展（走查是单向 subject→object，无兄弟事实通道）。**
3. 对方 0.15.0 源码里“每类型权重/相似度阈值”与 `scope=article` 实体类型是**死配置**
   （`EntityTypeRepository.get_type_info` 零调用方；抽取只加载 default+source 级类型）。
   所以不把这类字段当能力借鉴，避免在本仓制造“只写不读”的新断点。
4. 推荐顺序：**先评测、再契约、再证据、再召回、最后扩展**；事件个体（ABox Event）
   与批次代际、知识包均列为条件卡，不在首批默认实施。
5. 全部新能力默认关或影子态；每卡独立开关、可回退、跨租户用例必测。
6. **2026-12-02 已拍板**：P0 三卡全做 + AH-1b 复现纪律并入 P0（D-AH10）；
   抽取契约默认 shadow；本体索引按用户选择走
   **独立薄索引**（带 R7 偏离登记与 AH-4a-R 退役条件）；语义召回/共享扩展默认 shadow。
7. **租户隔离是全卡硬约束**：§3.1 的不变量 + 逐卡键/判据表；评测、证据、索引、
   扩展、批次、知识包都含 `tenant_id`（必要时含 `agent_id`），缺 tenant fail-closed，
   跨租户不读不写；§3.2 是 R1–R7 与 §2/§3/§4/§5 的实施准出对照。
8. **benchmark 对照（§1.7）**：对方把“分数可复现”做成 config 指纹 + 逐题工件 +
   离线复核 + 同跑基线 + 显式排除；本计划据此新增 AH-1b，**2026-12-02 拍板纳入 P0**
  （D-AH10=A）。不照搬其单用户/文件即真相/硬编码数据集/外部下载。

**卡片总表**

| 卡 | 批次 | 内容 | 默认态 | 依赖 | 预估生产 LOC 去向 |
|---|---|---|---|---|---|
| AH-1 | P0 | 本体检索评测扩展（R@k/AE@k/证据覆盖） | 手动跑 | 无 | `evaluation/` +180 |
| AH-1b | P0（2026-12-02 拍板） | 评测复现纪律（config/证据工件/离线复核/基线对照） | 手动跑 | AH-1 | `evaluation/` +120；脚本不计 |
| AH-2 | P0 | 抽取契约 V2（strict schema + 数字接地 + 指纹） | shadow（V1 prompt 不变，只记账） | AH-1 | `graph_bridge.py` + 新契约模块 +220 |
| AH-3 | P0 | chunk 级证据引用（references + sourceSpan + 水合） | 附加字段（无 refs 回退定位） | AH-2 | `graph_bridge.py` + `lineage.py` +120 |
| AH-4a | P1 | 本体向量索引（独立薄壳 + 原子件复用；拍板 B） | 行为不变（新索引未接排序） | 无 | 新索引模块 +200；IO 原子件 +60；`vector_index.py` +10 |
| AH-4b | P1 | 本体主体/事实索引 + 语义种子召回 | shadow（on 需判据） | AH-4a、AH-1 | 新索引 + 新召回模块 +260 |
| AH-5 | P1 | 共享实体扩展通道（查询时超边） | shadow（on 需判据） | AH-4b、AH-1 | `graph_walk.py` + 新扩展模块 +180 |
| AH-6 | P2 条件 | 事件个体（upper-lite Event 落地） | 未立项 | AH-3、稳定身份方案 | 待评估 |
| AH-7 | P2 条件 | 术语运营属性（recallWeight/linkThreshold） | 未立项 | AH-4b 实测 | 待评估 |
| AH-8 | P2 条件 | 抽取批次代际（最小批次组 + 原子可见） | 未立项 | AH-2、AH-3 | 待评估 |
| AH-9 | P3 条件 | 知识包/概览快照 | 未立项 | AH-1 | 待评估 |

**净 LOC 声明**：本计划是功能新增，生产池（仅 `neurova/`）为正；逐卡“LOC 去向”写明新增
文件与函数，提交说明按 `AGENTS.md` §5 同 line 列出。测试代码不计入生产池；`scripts/`
不计入生产池。

---

## 1. 参照系 ah 的可借鉴机制（源码级复核，非事实源）

### 1.1 数据模型：event 是检索单元，entity 只是索引

- `db/models.py`：`EntityType`（type/name/description/weight/similarity_threshold/scope/
  value_format/value_constraints）、`Entity`（name/normalized_name、类型化值列）、
  `EventEntity`（weight/description）、`SourceEvent`（title/summary/content/chunk_id）、
  `SourceChunk`。
- 一个 chunk → 一个语义完整 event；event 带原文与引用；entity 通过关联表挂到 event；
  **实体行本身的 description 在抽取入库时置空**（`modules/extract/parser.py:_new_entity`），
  角色描述落在 `EventEntity.description`。这印证其“实体只负责索引与扩展”的自述。
- 四个向量索引（`core/storage/index_schemas.py`）：entity（仅 name）、event（title+content）、
  event-entity（description）、chunk（heading+content）。**语义主要来自 event/关系文本，
  不是实体名**。

### 1.2 抽取契约：strict schema + references + 表格数字接地

- `modules/extract/schema.py`：minimal/rich 两套封闭 JSON 契约；rich 事件带
  `references`（1-based 输入片段 id）；`is_valid` 单条丢弃；`extra="forbid"`。
- `modules/extract/extractor.py`：仅当 chunk 带 `record_group_id`（表格记录组）时，
  用 `retain_numerically_grounded_events` 做数字接地——**不是通用文档抽取的默认门**。
- `prompts/extract_document.yaml`：明确“事项的每个事实/数字/结论必须在当前 items 中有直接
  依据”“禁止从全文摘要补入当前片段没有的事实”“实体 description 必须描述角色，不能重复名称”。

### 1.3 查询时超边：两条 SQL join，无全局图

- 召回：事件/实体的向量与词法种子。
- 扩展：`core/storage/repositories/search_scope.py:fetch_event_ids_for_entities` 以
  `event_entity` 为 join 表，从实体回到事件；`event_entity_relational_repository` 再从事件
  取回实体。**共享实体即超边，方向不敏感**。
- 生产策略（`modules/search/production.py`）走“关系向量扩展 + 阈值剪枝”；原子策略
  （`modules/search/atomic.py`）走关系表全量直取、不打分不截断。两者都只实例化当前查询的
  局部结构。

### 1.4 版本与可见性：generation + manifest

- `db/models.py` 的源清单/操作账本/栅栏三表：每次受管写入生成一个
  不可变 `generation_id`，完成后切换 manifest 的 `active_generation_id`；旧代清理与失败补偿
  走 operation 账本。解决“重抽取期间新旧行混杂”的可见性问题。
- 这是其工程上最扎实的一块，但与本仓已有的 validity window / supersede / 冲突裁决是
  两套语义；本计划只把“批次组”作为条件卡（AH-8），不引入完整代际体系。

### 1.5 实测死配置与不可借鉴项

- `EntityType.weight`/`similarity_threshold`：`EntityTypeRepository.get_type_info` 全仓零调用；
  `EntityRepository.search_similar(type_policies=...)` 也零调用。**死配置**。
- `EntityType.scope='article'`：schema 与模型有，抽取只加载 `is_default` 与
  `data_source_id` 两类（`modules/extract/extractor.py:_load_entity_types_for_chunk`）。
- 自定义类型只能配 type/name/description（`config.py:EntityTypeConfig`），不能配权重/阈值。
- 类型化值列（int/float/datetime/bool/enum + unit + confidence）：本仓由
  `ontology_terms.qualifier_schema` + `ontology/quantity.py` + admission 写入口归一承载，
  语义更强且已有消费方；**不另立实例值列**。
- 结论：**别把“类型级权重/阈值”当现成能力**；若本仓将来要做，必须有明确消费方与读数。

### 1.6 与本仓的映射（设计判断）

| 参照系 ah | 本仓对应物 | 本计划落点 |
|---|---|---|
| event（语义完整单元） | knowledge entry + chunk + 事实组 | AH-3 证据粒度；AH-6 事件个体仅条件立项 |
| entity（索引/扩展点） | `knowledge_subjects` | 已有；AH-4b 补语义索引 |
| event-entity 关联（角色描述） | `knowledge_facts` + assertions | 已有；不新增角色表，先复用 assertion/qualifier |
| 查询时共享实体超边 | `GraphFactWalker` 单向 CTE | AH-5 共享实体扩展通道 |
| references（片段 id） | chunk `index/char_start/char_end` + `source_span_json` | AH-3 接线 |
| 数字接地 | `ontology/quantity.py` + `verifiability.py` | AH-2 增数字判据 |
| generation/manifest | validity/supersede/冲突裁决 + 基线 | AH-8 仅条件评估 |

---

### 1.7 参照 benchmark 项目的复现纪律（2026-12-02 对照）

> 对象：同一参照系的 benchmark 复现仓（其检索复现目录，1,000 题 ×3 + EnterpriseRAG 470 题）。
> 它把“分数可复现”做成了工程：不是一张表，而是**可逐题复核的工件链**。

| 它做什么 | 本仓现状 | 采纳判断 |
|---|---|---|
| `config.json` 钉语料/题目/算法/切片四个 sha256；resume 配置不一致直接拒 | `evaluation_runs` 无 config/code 指纹；基线不可判“当时跑的是哪版代码” | **采纳**（AH-1b） |
| 题目用数据集原生 id；重复 id 拒绝；结果与源题目集必须**精确同集**（missing/extra 都报） | case 以 query+expected_ids 自增；无 external_id/覆盖校验 | **采纳**（AH-1b） |
| `details.jsonl` 逐题留检索结果+metrics+usage；`search_results.json`/`bm25_results.json` 可读 | findings 只留 hit_ids；无原始结果工件，复核必须重跑 | **采纳**（AH-1b，去敏+有界） |
| `provenance.json` 记每个结果文件的 `source_sha256` 与 `sha256` | 无工件清单 | **采纳**（AH-1b） |
| `verify_paper_results.py` 离线从逐题记录重算全部指标，零模型/零网络 | 无离线复核器 | **采纳**（AH-1b） |
| 同次运行并存 BM25 基线（`bm25_metrics`/`bm25_results`） | 只存本变体 | **采纳**（AH-1b 基线对照） |
| 匹配预算对照（基线+外部精排 与 主方法同判断预算） | 无预算匹配概念 | **部分采纳**：匹配 top-k/候选数/LLM token；不复制外部精排判断数 |
| 消融矩阵：H0/H1/H2、去上下文、仅最终精排、RM3/GAR-BM25 | 有命名配方，但评测不产出消融矩阵 | **采纳**：AH-1b 的 variant/group 读数 |
| 逐题 usage：requests/input/output tokens/provider cost；缺失不伪 0 | 条目评测无 usage；多 agent 评测已有 usage 账 | **复用人账**：`usage_accounting` 增量，不新造第二套 |
| 冻结 oracle：tokenizer/排名/payload 全逐值锁定；1/4 worker 参数化 | 有 golden 测试传统 | **采纳**：AH-4b/AH-5 落小型 seed/walk golden |
| EnterpriseRAG 500 题中 30 题无 gold，**显式排除**并报分母 | 无显式排除读数 | **采纳**（AH-1b 的 excluded 行） |

**不照搬**

- **单用户/无租户**：benchmark 仓是单机单用户；本仓 AH-1 必须按 `(tenant, agent)` 分区
  （§3.1），不能抄它的“全库一份结果”。
- **文件即真相**：它没有 cases/runs 数据库；本仓保留 DB 为权威，文件只作可移植工件，
  避免“两份真相”。
- **数据集硬编码**：它的 verify 脚本写死 1,000 题与数据集名；本仓复核器必须通用
  （读 case 集与 config），不把某数据集写进生产代码。
- **外部下载/大语料入仓**：它的 dataset 由 HF 下载；本仓测试/CI 不拉外部数据集，
  大语料只在本机 `data/` 下，不入 `tests/`。
- **把检索分与生成分混为“总分”**：它分检索/QA/Judge 三层；本仓 AH-1 只做检索证据层，
  生成质量另评，不合成单一分数。

## 2. 本仓现状与断点（file:line 现场核验）

### 2.1 抽取：整条 entry、无 references、无数字判据

- 入口 `neurova/knowledge/graph_bridge.py:416 extract_knowledge_to_graph`：读取
  `item["title"]/item["content"]`，prompt 截断 4000 字符（`:96-121`）。
- prompt 只要求 `entities[{label,type}]` 与 `relations[{source,target,type,qualifier?}]`
  （`:47-53`），**无 references、无 description、无数字约束**。
- 解析是容忍式 `_parse_llm_json`（`:63-78`），无契约校验；实体缺失字段手动跳过，
  未知关系进 `ontology_relation_candidates` 候选审批（`:322-350`，这点已优于对方）。
- 事实的断言 `mediumRef="entry:<knowledge_id>"`（`:209-218`），`sourceTurnId` 同样是
  `entry:<id>`；`evidenceText` 是整条 title+content（`:247-260`）。
- 更新重抽已存在但默认关：`neurova/api/endpoints/knowledge_common.py:362-393`
  （`NEUROVA_KB_EXTRACT_ON_UPDATE` / 设置项 `ontology_extract_on_update`，默认 false，
  `neurova/core/app_settings.py:78-79`）。

### 2.2 证据：能力通道已建成，生产未接线

- `knowledge_assertions.source_span_json` 由 v55 迁移加入
  （`knowledge_facts.py:171-176`）；`lineage.attach` 接受 `sourceSpan`
  （`foundation/lineage.py:46-78`），`traceLineage` 读回（`:97-121`）。
- 生产写入方目前只有企业源（`knowledge/enterprise/registry.py:383-395` 带
  `sourceSpan={"row": index}`）；文档抽取链不传。
- `splitter.build_entry_chunks` 已产出 `content/index/char_start/char_end/context_header/
  parent_index`（`knowledge/splitter.py:314-367`），条目 `chunks` 已入库并在更新时重切
  （`knowledge/repository.py:399-401`、`:1912-1925`）。**做 chunk 级证据不缺数据，只缺接线。**

### 2.3 检索：子串锚点 + 单向走查 + 默认关的事实池

- 锚点唯一判据是“主体名/别名被查询文本包含”（`foundation/temporal_facts.py:32-67`），
  大小写不敏感、短于 2 字不算；无向量/模糊/LLM 实体召回。
- 多跳走查 `GraphFactWalker`：先 `subjectsMentionedIn`，无锚点时走事实 BM25 种子
  （受 `NEUROVA_KB_FACT_SURFACE` 闸门控，默认 off，`foundation/read_surface.py:35-41`）；
  再沿 `subject → object` 递归 CTE 走 2–4 跳（`foundation/graph_walk.py:80-114`、
  `:241-282`、`:283-373`）。**没有反向/共享实体分支**。
- 图路由默认 on、权重 0.10，结果按 entry 映射进 RRF
  （`neurova/agent/knowledge_retriever_adapter.py:94-165`；`knowledge/search_recipes.py:70-79`）。
- `FactSurface.search` 是 BM25 + freshness/confidence 修正
  （`foundation/read_surface.py:73-130`），但排序池被 011 实验否证后改为治理富化
  （`knowledge_retriever_adapter.py:_enrich`）；事实级语义索引不存在。
- 本体术语与事实**不进入向量索引**；`vector_index.py` 的索引对象是知识条目
  （`visible_items`），双向量默认 off（`:50-62`）。

### 2.4 评测：条目级 recall@k/MRR/NDCG，无本体证据覆盖

- `knowledge/evaluation/retrieval_benchmark.py:32-68` 表结构只有 `expected_ids`（条目）；
  `run`（`:270-410`）按 `knowledge_id` 命中算 recall/MRR/NDCG；`freezeBaseline`（`:420`）、
  `compareVariants`（`:457`）。
- 没有 fact_id / evidence span / AE@k（全部证据是否召回）读数；无法回答
  “多跳链是否把该找的事实都找齐”。

### 2.5 事件：upper-lite 有词汇，无实例

- `ontology/upper_lite.py:38-62` 已有 `Event`（BFO Occurrent 映射）与
  `hasParticipant/hasTime/before/after/overlaps/during`。
- 全仓没有文档抽取写 Event 个体的路径；`Event` 目前只是导出/词汇。非 default 租户
  连 upper-lite 种子都未补（`term_registry.py:206-213` 只种 default；`admission.py`
  首跳只补 `is_a/documented_as` 两个谓词）。

### 2.6 治理红线（新能力必须沿用）

- 租户/agent：`tenant_sql_where`、`resolve_tenant`、`SubjectResolver` 的
  `(agent, tenant, label)` 维内唯一；任何新索引/扩展不得跨租户。
- 推导事实：`conditionClassRouteOn()` 观察态排除；图走查的锚点段与递归段都要应用
  `derivedExclusionClause`（`foundation/graph_walk.py:306-326`）。
- 时效：`currentFactWhere` 现行窗口；走查不按新近窗口筛，但只走当前有效窗口。
- 身份：`AGENTS.md` §3 唯一身份通道；新代码不从环境猜 user/tenant。

---

## 3. 设计原则与总纪律

1. **先评测后改动**：AH-1 先冻结基线；AH-2/3/4/5 每卡完成后跑同一套 case，读数入账。
2. **单一事实源**：
   - 数字解析/单位归一仍走 `ontology/quantity.py`；本计划只在 `verifiability.py` 增
     “数字是否在证据中出现”的判据，不复制单位表。
   - 嵌入引擎、ANN、分片/版本/压实仍走 `vector_index.py`/`vector_ann.py`/`onnx_embedding`；
     AH-4a 按拍板用独立薄壳，但只复用既有原子件、不复制整类实现；退役条件见
     AH-4a-R。
   - 锚点判据只保留一个“查询在问谁”的解析器（新 `subject_recall`），`TemporalFactReader`
     与 `GraphFactWalker` 同源消费；不允许两条分支各答一套。
3. **新能力默认关/影子**：抽取契约与数字接地默认 shadow（V1 prompt 不变、只记账）；
   语义召回/共享扩展默认 shadow（建索引/算候选但不改排序）；翻 on 须过 §9.2 判据。
4. **模型可见文本先 case 后修**：AH-2 的 prompt 改动先注册 `EvalCase` 并实测
   旧文本红、新文本绿（`neurova/benchmark/suite_eval.py` 的
   `registerEvalCase`/`validateCaseFirst`/`assertCaseRedGreen`），CI 只跑判据单测，
   不接付费模型。
5. **诚实形态**：抽不到 references 就留空 span，不猜；数字接地 shadow 只记账不丢，
   enforce 才逐条拒并计数；不用 `is_valid` 让模型自评代替本地校验。
6. **不照搬**：不引外部引擎/向量库/外部精排服务；不复制对方字段名、提示词、类型权重；
   事件模型只借“语义单元+证据”的思想，不照搬 event-entity schema。

### 3.1 租户隔离设计基线（全卡前置，无例外）

> 本节是硬约束：任何卡的设计与本节的键/边界/测试要求冲突时，先改设计，不得以
> “后续补”开工。

**不变量**

1. **边界取值**：`tenant_id`/`agent_id` 只从认证边界取——REST 的
   `get_current_user`、MCP 的 `_resolveIdentity`、条目 dict 的 `resolve_tenant(item)`；
   **不从 ContextVar/环境变量猜**。不得新增第二条装 `user_id` 的 ContextVar
   （`AGENTS.md` §3 身份纪律）。
2. **键必含租户**：新增的表列、索引分片、缓存键、指标分桶、评测 case/run、批次 ID、
   知识包 manifest，一律含 `tenant_id`；与 agent 相关的再含 `agent_id`。
   `(tenant, agent)` 是作用域键，不是可省略的过滤条件。
3. **`default` 是租户，不是通配符**：缺 `tenant_id` 的新路径 fail-closed
   （空结果或显式 4xx），**不得回退到全库/default 再搜一遍**。存量行迁移回填
   `default`，不写 NULL 通配。
4. **跨租户禁止面**：查询、图扩展、语义索引、评测、批次回滚、知识包导入导出，
   都不得读写他租户。跨租户请求要么 403/400，要么空结果并在指标里留痕；
   不允许“先查后滤”（top-k 已被他租户占满再筛 = 不可用的隐私旁路）。
5. **共享句柄无租户状态**：嵌入引擎、ANN 后端、SQLite 连接池可跨租户共享，但
   分片/缓存/记录必须按租户隔离；共享句柄不得携带“当前租户”字段。
6. **日志与指标**：不打印他租户内容；指标按租户/agent 分桶或去标识聚合。
7. **测试**：每卡至少一条“同 label/同 query 在两个租户，结果互不串”的用例；
   live-verify 用双租户账号证明互不串账（至少一条卡做双租户真后端）。

**逐卡租户键与判据**

| 卡 | 新增数据/键 | 边界取值 | 跨租户判据（必测） |
|---|---|---|---|
| AH-1 | `evaluation_cases/runs/findings` 增 `tenant_id/agent_id` | 跑评测的登录身份 / `--tenant` 参数 | 租户 A 的 case 不读租户 B 的 run；脚本经 `scopeCheck` 拒绝跨租户期望 id（未提供时记 `scope_verified=False`，不假装验过） |
| AH-2 | `activityInputs` 含 tenant/agent；允许类型清单按租户注册表取 | `resolve_tenant(item)` + `OntologyTermRegistry(tenant)` | 租户 A 登记的术语不进入租户 B 的 allowedTypes/contract |
| AH-3 | `source_span` 随 assertion；entry 水合 | `request.tenantId` / entry 的 `resolve_tenant` | 跨租户 entry_id 不水合证据（丢证据，不串读） |
| AH-4a/4b | 分片 `ontology_vectors_{tenant}_{agent}.json`；记录含 tenant/agent | `resolveQuerySubjects(..., tenantId)` | 同 label 在两租户，索引互不命中；缺 tenant → 空 |
| AH-5 | 反向/兄弟事实查询 | `GraphFactWalker` 的 tenantId + agentId | 同 label 在两租户，扩展只返回本租户事实 |
| AH-6（若立项） | Event 主体 + upper-lite 种子按租户 | 写入边界 / `ensureTenantSeeds` | 非 default 租户的 Event 词汇与实例互不可见 |
| AH-7（若立项） | `ontology_terms.recallWeight/linkThreshold` 按租户 | 注册表 tenantId | 租户 A 的权重不作用于租户 B |
| AH-8（若立项） | 批次 activity/回滚按租户 | 写入边界 tenantId | 跨租户回滚 403/拒 |
| AH-9（若立项） | 知识包 manifest 含 tenant；导入目标显式 | 导出身份 / 导入目标 | 不允许“包内 tenant 冒充导入目标”；跨租户导入需显式管理员映射 |

### 3.2 教义对照（实施硬门，逐条可判）

| 条款 | 本计划的落点 | 违反判据 |
|---|---|---|
| R1 根因处修复 | AH-2 在抽取生产端加契约/接地；AH-3 在 assertion 生产端写 span；AH-4b 在锚点生产端做召回；不在检索消费端补判空 | 撤销修复后，坏抽取/丢锚点/无证据仍复现 |
| R2 禁止表面抹除 | 校验 issue 逐条计数；shadow 只记账不丢；enforce 逐条拒并留名；数字接地不吞异常 | 出现 `except: pass`、失败改 warning 了事、删断言、跑不起来算过 |
| R3 先红后绿 | 每卡列红灯判据并在实施记录贴旧实现下的失败输出；契约/索引/评测均先红 | 先写实现再补绿灯；MagicMock 冒充业务对象；绕过装配点直接赋私有字段 |
| R4 live-verify | §9.1 命令模板；每卡真后端/真 store/真端点自证 | 只有单测输出，没有真链路证据 |
| R5 全命中点扫荡 | 每卡列 grep 清单（sourceSpan/subjectsMentionedIn/object_term/tenant_sql_where 等） | 只修报告的一条链，其余同契约消费方静默遗留 |
| R6 单一事实源 | 数字走 `quantity.py`/`verifiability.py`；索引 IO 走 `vector_shard_io.py`；锚点只留 `resolveQuerySubjects`；租户作用域走 `tenant_sql_where` | 第二份单位表/第二套锚点判据/第二套租户过滤 |
| R7 先比后合 | AH-4a 的 B 选择已登记偏离、对拍与 AH-4a-R；`_seedAnchors` 与语义召回二选一，由 benchmark 裁定 | 两份索引/两套种子长期并存且无退役条件 |
| §2 身份 | §3.1 第 1 条；新增代码不装第二个 user_id ContextVar | 出现 `set_request_identity(..., user_id=...)` 或新的 user ContextVar |
| §4 模型可见文本 | AH-2 prompt 先注册 EvalCase；旧文本红、新文本绿 | 直接改 prompt 无 case；或 case 旧文本已通过（没咬住） |
| §5 提交纪律 | 单卡单 commit；红/绿/live-verify 原文；净 LOC + 去向；`--only` 点名 | `git add -A`、无 live-verify、LOC 不写去向 |

**净 LOC 纪律**：本计划是功能新增，生产池为正；每卡提交说明按 `AGENTS.md` §5 同 line
列出 `净 LOC：生产池 +N/−M` 与「去向」逐条位置。禁止用删测试/删断言/降级校验来冲抵
LOC；若某卡无法以复用既有实现替代，必须在提交说明写明原因。

**实施准出清单（每卡逐项打勾，缺一不算完成）**

1. 红灯判据已在旧实现上实测失败，输出原文进提交说明。
2. 绿灯判据全过；相关测试逐文件单跑全绿。
3. 共享文件 A/B 失败集合零新增（回退/恢复同一套）。
4. live-verify 真链路通过；证据原文进提交说明。
5. 跨租户用例通过；边界取值不是“猜”的。
6. `grep` 扫荡清单逐条有结论（改/登记遗留）。
7. 开关/迁移/回滚路径写清；默认态符合本计划。
8. 净 LOC 与「去向」逐条列明；提交只 `--only` 本卡文件。

---

## 4. 批一 P0：可测性与抽取契约

### AH-1 本体检索评测扩展（P0）

**目标**：把“本体检索变好了”从主观判断变成可复跑的读数：条目召回、事实召回、
全证据覆盖（AE@k）、证据区间覆盖。

**非目标**：不做在线 A/B 服务；不接付费模型；不改现有条目评测的默认行为。

**现状证据**：`retrieval_benchmark.py:32-68`（表）、`:270-410`（run）、`:420`（freeze）、
`:457`（compare）；只有 `expected_ids` 与条目级指标。

**设计**

1. 评测库迁移 v3（域 `knowledge_evaluation`，在本模块 `register_migration`）：
   ```sql
   ALTER TABLE evaluation_cases ADD COLUMN case_kind TEXT NOT NULL DEFAULT 'entry';
   ALTER TABLE evaluation_cases ADD COLUMN expected_fact_ids TEXT NOT NULL DEFAULT '[]';
   ALTER TABLE evaluation_cases ADD COLUMN expected_spans TEXT NOT NULL DEFAULT '[]';
   ALTER TABLE evaluation_cases ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'default';
   ALTER TABLE evaluation_cases ADD COLUMN agent_id TEXT NOT NULL DEFAULT '';
   ALTER TABLE evaluation_runs ADD COLUMN entry_recall_at_k REAL;
   ALTER TABLE evaluation_runs ADD COLUMN fact_recall_at_k REAL;
   ALTER TABLE evaluation_runs ADD COLUMN all_evidence_at_k REAL;
   ALTER TABLE evaluation_runs ADD COLUMN span_recall_at_k REAL;
   ALTER TABLE evaluation_runs ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'default';
   ALTER TABLE evaluation_runs ADD COLUMN agent_id TEXT NOT NULL DEFAULT '';
   ALTER TABLE evaluation_findings ADD COLUMN hit_fact_ids TEXT NOT NULL DEFAULT '[]';
   ALTER TABLE evaluation_findings ADD COLUMN fact_recall REAL;
   ALTER TABLE evaluation_findings ADD COLUMN all_evidence INTEGER;
   ALTER TABLE evaluation_findings ADD COLUMN span_recall REAL;
   ALTER TABLE evaluation_findings ADD COLUMN tenant_id TEXT NOT NULL DEFAULT 'default';
   ALTER TABLE evaluation_findings ADD COLUMN agent_id TEXT NOT NULL DEFAULT '';
   ```
   旧 run 的新列为 NULL——没测过就是没测过，不写 0。迁移存量行回填 `default`，
   不写 NULL 通配；新索引 `(tenant_id, agent_id, created_at)` 支撑按租赁方读 run。
2. `addCase` 增关键字参数（向后兼容）：
   `caseKind="entry"|"fact"|"multi_hop"`、`expectedFactIds: List[str]`、
   `expectedSpans: List[Dict]`（`{"entry_id","start","end"}`）、
   `tenantId: str = "default"`、`agentId: str = ""`、
   `scopeCheck: Optional[Callable[[list[str], str, str], list[str]]] = None`。
   `scopeCheck` 由调用方（脚本/端点）用真实 store 提供：返回不属于该
   `(tenant, agent)` 的 id 列表；非空即 `ValueError`，不落 case。未提供
   `scopeCheck` 时如实记 `scope_verified=False`（不假装验过）；搜索函数仍按
   `(tenant, agent)` 收窄，未验证的跨租户期望只会变成 miss，不会串读数据。
3. 新增 `runOntology(cases, searchFn, *, tenantId, agentId, topK=5, variant="")`：
   - `searchFn(query) -> {"entry_ids": [...], "fact_ids": [...], "spans": [...]}`；
   - 指标：`entry_recall_at_k`、`fact_recall_at_k`、
     `all_evidence_at_k`（该 case 的期望 entry+fact 是否全部出现在 top-k，逐 case 0/1 后取均值）、
     `span_recall_at_k`（期望区间被返回区间覆盖的比例；按 entry+区间包含判定）。
   - 写入复用 `_writeRun`/`findings`；`_writeRun` 增
     `fact_recall_at_k/all_evidence_at_k/span_recall_at_k` 三个默认 `None` 的参数，
     以及必填 `tenantId/agentId`（旧调用方由本模块补 `default`/空串，语义为
     “按 default 租户的旧行为”）；`context` 记
     `{"case_kind":..., "variant":..., "tenant_id":..., "agent_id":...}`。
4. `compareVariants` 增可选 `metric` 参数（默认 `recall_at_k`），支持
   `fact_recall_at_k`/`all_evidence_at_k`；样本不足仍按既有纪律报不足，不按均值判胜负。
   比较前先校验两 run 的 `(tenant_id, agent_id)` 相同，不同租户的 run 直接拒绝比较。
5. 基线与 run 读面按租户收窄：`baseline(tenantId, agentId)`、
   `freezeBaseline(report, note, tenantId, agentId)`、`runById(runId, tenantId, agentId)`、
   `baselineSnapshot(tenantId, agentId)`；旧调用方不传时按 `default`/空串
   （语义是“default 租户的旧行为”），不返回跨租户汇总。
6. 手动 runner `scripts/knowledge_ontology_benchmark.py`：
   - 参数：`--data-dir`、`--tenant`、`--agent`、`--cases`（JSON 快照）、`--top-k`、
     `--variant`、`--freeze`；
   - `searchFn` 走**真实检索链**：`TemporalFactReader.forQuery`（1 跳）∪
     `GraphFactWalker.walkFromQuery`（≥2 跳），返回
     `entry_ids`（hop.entry_id 去重；1 跳事实经 assertion 的 `medium_ref` 解析
     entry_id，与 `_asHopDict` 同法）、`fact_ids`（hop.id）、`spans`（assertion
     `source_span`）；
   - 输出 `metrics.json` 与未命中清单；`--freeze` 写基线。
   - 不新增 REST 面；评测仍是管理员手动跑。

**改动文件**

- `neurova/knowledge/evaluation/retrieval_benchmark.py`：v3 迁移、`addCase` 扩展、
  `runOntology`、`compareVariants(metric=...)`、`baseline/runById` 租户收窄、
  `exportCases/loadCases` 增新字段。
- `neurova/api/endpoints/knowledge_core.py`：`/evaluation/baseline` 传
  `tenant_id/agent_id`（来自登录身份）；`/audit/evaluation/compare` 校验两 run 同租户。
- `scripts/knowledge_ontology_benchmark.py`（新，不计生产池）。
- `tests/unit/knowledge/test_ontologyRetrievalBenchmark.py`（新）、
  `tests/unit/api/test_evaluationTenantScope.py`（新）。

**红绿灯**

- 红灯（先实测红）：
  - `test_ontologyBenchmarkRequiresSchemaV3`：`runOntology` 不存在（AttributeError）；
  - `test_factRecallAndAllEvidence`：fake searchFn 返回期望 fact，读数应为
    `fact_recall_at_k=1.0`、`all_evidence_at_k=1.0`；
  - `test_missingCasesIsUnevidenced`：零 case 返回 `measure_state="unevidenced"`，
    `missing_reason` 非空，不回 0；
  - `test_oldRunsNewColumnsAreNull`：迁移后旧 run 的新列是 NULL；
  - `test_crossTenantCaseIsRejected`：租户 A 的 case 引用租户 B 的 expected id
    时 `addCase` 直接 `ValueError`；`runOntology` 只读本租户 run；
  - `test_baselineEndpointIsTenantScoped`：租户 A 登录只看到 A 的基线；
    `/audit/evaluation/compare` 对跨租户 run 返回 400/403。
- 绿灯：以上全绿 + 既有 `tests/unit/knowledge/test_retrieval_benchmark.py` A/B 零新增失败。
- A/B：动 `retrieval_benchmark.py` 前后各跑同一套条目评测测试，失败集合逐行比对。

**live-verify**

- 临时数据根（`NEUROVA_DATA_DIR` 指向新目录）建两个租户各 3 条事实与 3 条 case，
  分别跑 `scripts/knowledge_ontology_benchmark.py --tenant <t> --freeze`；输出
  `metrics.json` 中 `fact_recall_at_k`/`all_evidence_at_k` 非空，且未命中清单可读；
  两租户的 run 互不可见（`--tenant` 缺省不跨租户汇总）。
- 再用真后端（`.venv/Scripts/python.exe -m neurova.api.app --port 9571`，清空代理变量）
  以租户 X/Y 两套账号分别调 `/v1/knowledge/evaluation/baseline`：各看各的基线，
  互不包含对方 run；`/audit/evaluation/compare` 拿两租户 run 比较须被拒。

**风险与回滚**

- 风险：新列让旧评测 SQL 失败；所有读写都显式列名，禁止 `SELECT *` 之外的假设。
- 回滚：迁移只加列，不删不改；`runOntology` 是新增方法，旧路径零改动。

**LOC 去向**

- `retrieval_benchmark.py`：+60 迁移/字段、+90 `runOntology`、+30 compare 扩展；
- `scripts/` 不计；测试不计。

---

### AH-1b 评测复现纪律（P0 附加，待拍板 D-AH10）

**目标**：任何本体检索 run 都能从冻结工件离线复核，不重跑检索/模型；配置、数据或代码
漂移时拒绝把两次 run 混在一起比较。源自 §1.7 的基准复现纪律。

**非目标**：不引入外部数据集/下载；不把文件当权威（DB 仍是 cases/runs 的真相）；
不合成“检索+生成”单一总分。

**设计**

1. **run 工件目录**：`<evaluation_dir>/runs/<run_id>/`（与 `knowledge_evaluation.db`
   同根，不写生产 storage 外的路径）：
   - `config.json`：`tenant_id/agent_id`、case 文件 sha256、检索代码 sha256
     （`graph_walk.py`/`subject_recall.py`/`hybrid.py`/`vector_index.py` 等）、
     `top_k/k_list`、开关态（graph/seed/shared/dual）、索引指纹、算法/切片版本；
   - `details.jsonl`：逐 case 一行（见下）；
   - `metrics.json`：汇总（含分组与分母）；
   - `baseline_results.json`：同 case、同 top-k 的 BM25/精确锚点对照；
   - `provenance.json`：每个工件与源 case 文件的 `sha256`；
   - `verification.json`：离线复核结果。
2. **details 行**（去敏、有界）：
   `case_id/external_id/query/status/error_class`、`expected_entry_ids/
   expected_fact_ids/expected_spans`、`retrieved_entry_ids/retrieved_fact_ids/
   retrieved_spans`、`metrics`（逐 case）、`usage`（requests/tokens/elapsed，
   缺失写 null 不写 0）、`trace`（≤N 个阶段：seed/walk/shared，最多保留候选 id 截断）。
3. **身份纪律**：`evaluation_cases` 增 `external_id`（可空）；导入 benchmark case 时
   必填；重复 `(tenant, agent, external_id)` 拒绝；`loadCases` 校验 missing/extra
   双向覆盖，不静默丢行。无 gold 的题显式进 `excluded.jsonl` 并写明原因，分母单列。
4. **基线对照**：同一次 run 额外跑 BM25-only（或 exact-anchor-only）`searchFn`，
   存 `baseline_results.json` 与 `baseline_metrics`；与主变体同 case/同 top-k。
   若主变体含 LLM 精排，再记 token 预算并做匹配预算对照（不复制外部精排判断数）。
5. **离线复核器** `scripts/knowledge_ontology_recheck.py`：
   读 `config.json`+`details.jsonl`+case 源文件，按指标定义重算全部读数；
   校验 identity 覆盖精确同集、artifact sha256、config 摘要；零网络/零模型；
   任一不符 → 非零退出，不写“通过”。
6. **resume**：`--resume <run_dir>` 读 `config.json`，与当前参数/数据/代码摘要不一致
   直接拒；跳过已完成 `case_id`；已有行必须通过 question/external_id 身份校验。
7. **分组与分母**：按 `case_kind`、`problem_hops`、`domain` 分组出 `n` 与指标；
   样本不足报不足，不按均值判胜负；排除项单独列计数。
8. **usage**：复用 `neurova.core.usage_accounting` 的进程级增量（多 agent 评测同一
   事实源），不新造第二套 token 账；每条 case 记 delta，汇总记总量；缺失维度 null。

**改动文件**

- `neurova/knowledge/evaluation/retrieval_benchmark.py`：`external_id`/工件目录/
  `details`/`baseline`/`resume`/`verify` 所需字段与写出；仍以 DB 为权威。
- `scripts/knowledge_ontology_recheck.py`（新，不计生产池）。
- `scripts/knowledge_ontology_benchmark.py`（增 `--resume`/`--artifact-dir`/
  `--baseline`/`--verify`）。
- 测试：`tests/unit/knowledge/test_ontologyBenchmarkProvenance.py`（新）。

**红绿灯**

- 红灯：
  - `test_identityCoverageRejectsMissingOrExtra`：结果少一题/多一题都报错；
  - `test_resumeRejectsConfigMismatch`：改 top_k/代码摘要后 `--resume` 拒绝；
  - `test_verifyRecomputesFromDetailsWithoutSearch`：禁用 searchFn 后复核仍通过；
    篡改一条 metrics 后复核失败；
  - `test_detailsPersistEvidenceIdsAndUsage`：details 含 entry/fact/spans；usage
    缺失为 null 不是 0；
  - `test_baselineControlUsesSameCasesAndTopK`：baseline 与主变体 case 集/top-k 相同；
  - `test_artifactProvenanceHashes`：每个工件有 sha256，篡改即校验失败；
  - `test_crossTenantRunDirIsolated`：租户 A 的 run 目录/复核器不读租户 B。
- 绿灯：以上全绿 + 既有 `test_retrieval_benchmark.py` A/B 零新增失败。
- A/B：动 `retrieval_benchmark.py` 前后逐文件单跑；旧 run 读面保持兼容。

**live-verify**

- 临时数据根跑 3 题 → 生成 run 工件；关闭检索/删除临时索引后运行
  `scripts/knowledge_ontology_recheck.py --run <run_dir>`：`status=passed`、
  `network_requests=0`；
- 手改 `details.jsonl` 一条 metric 再复核：必须失败并指出 case；
- 改 `--top-k` 后 `--resume`：必须拒绝并打印 config 差异。

**风险与回滚**

- 风险：工件目录占用磁盘/含证据文本；details 去敏、有界，run 目录可清理；
- 回滚：工件是附加产物；DB 旧路径零改动；不复核器可用时不影响主评测。

**LOC 去向**

- `retrieval_benchmark.py`：+120（external_id/工件/details/baseline/resume/verify 接口）；
- `scripts/` 不计；测试不计。

---

### AH-2 抽取契约 V2（P0）

**目标**：把 `graph_bridge` 的模型输出从“容忍式 JSON”升级为“封闭契约 + 数字接地 +
可复现指纹”，且不静默丢坏条目。

**非目标**：不引入对方的 `is_valid` 模型自评；不改变“未知关系进候选审批”的既有治理；
不做逐 chunk 多事件（那是 AH-6 的条件项）。

**现状证据**：`graph_bridge.py:47-53`（prompt）、`:63-78`（容忍解析）、
`:96-121`（prompt 构造）、`:209-218`（断言无 span）、`:240-270`（请求无 inputs）；
`verifiability.py:20-40` 只查 URL/路径/版本号/hash，不查数字。

**设计**

1. 新模块 `neurova/knowledge/graph_extraction_contract.py`（领域限定名，不用
   `util/helper/manager`）：
   ```python
   EXTRACTION_CONTRACT_VERSION = "v2"

   @dataclass(frozen=True)
   class ExtractionIssue:
       code: str          # schema_missing | schema_type | unknown_entity_type |
                          # unknown_relation_type | ref_out_of_range | ref_missing |
                          # description_missing | number_not_grounded | limit_exceeded
       path: str          # $.entities[0].references
       message: str

   def validateExtractionPayload(
       raw: Any, *,
       allowedEntityTypes: Collection[str],
       allowedRelationTypes: Collection[str],
       contentItemCount: int,
       limits: ExtractionLimits = ...,
   ) -> tuple[dict, list[ExtractionIssue]]:
       """封闭契约：未知顶层键/未知类型/越界引用/超限 → issue；
       逐条返回可落库的子集（实体与关系分开过滤）。"""
   ```
   `ExtractionLimits`：entities 1–12、relations 1–20、description ≤500、
   qualifier 键 ≤12；常量单点定义。
2. 数字接地判据放 `neurova/knowledge/verifiability.py`（共享门，不复制单位表）：
   ```python
   def extractNumericMentions(text: str) -> list[str]:
       """URL/路径/版本号/hash 之外的自然数/小数/百分比/千分位；
       不解析中文数词（诚实缺维，不猜）。"""
   def findUngroundedNumbers(statement: str, evidence: str) -> list[str]:
       """statement 中出现但 evidence 中逐字/数值归一后不存在的数字。"""
   ```
   归一化只做去千分位、去百分号、Decimal 比值；不跨单位换算（单位换算是
   `quantity.py` 的职责，不在接地判据里做第二次）。
3. `graph_bridge` 集成：
   - 解析后先 `validateExtractionPayload`；`allowed*Types` 取**本租户**注册表
     （`registeredNodeTypes`/`registeredRelationTypes`，与 prompt 同源）；
     **禁止进程级缓存跨租户复用**：类型清单按 `(tenant_id)` 现取或用带租户键的
     缓存（缓存键缺 tenant 即视为第二事实源，直接不采纳）；
   - 实体/关系逐条过滤：坏一条只退它自己，日志点名 `issue.code` 与 `path`；
   - 数字接地模式 `NEUROVA_KB_EXTRACT_GROUNDING=off|shadow|enforce`（默认 `shadow`）：
     - `shadow`：只把 `number_not_grounded` 计数写日志与 activity outputs，**不丢**；
     - `enforce`：丢掉该实体/关系，逐条计数；`off`：不跑判据。
   - 接地证据：若关系带 references，用被引用 chunk 文本；否则用整条 title+content
     （与现状一致）。
4. 可复现指纹：`AdmissionRequest` 增可选
   `activityInputs: Dict[str, Any] = field(default_factory=dict)`；
   `lineage._attachLineage` 把 `request.activityInputs` **合并**进
   `openActivity(inputs=...)`（不覆盖既有 `agent_id/tenant_id/subject_label` 等字段；
   同名键以既有字段为准，避免调用方用 inputs 改写租户归属）。
   `graph_bridge` 写入：
   `{"prompt": "graph_bridge.extractionPrompt", "prompt_version": "v2",
     "prompt_fingerprint": sha256(prompt)[:16],
     "entity_type_fingerprint": sha256(sorted(allowed types))[:16],
     "contract_version": "v2", "chunk_count": n, "grounding_mode": mode}`。
5. Prompt V2（模型可见文本，先 case 后修）：
   - 输入从 `title/content` 改为 `items: [{"id":1,"content":"..."}]`（由 AH-3 提供 chunk；
     AH-2 阶段先单 item，id=1）；
   - 实体必带 `description`（“该实体在片段中的角色/动作/关系，不得只重复名称”）；
   - 关系必带 `references`（1-based item id 列表）；
   - 明确“数字/结论必须在被引用 item 中出现”“不得从标题/摘要补入片段没有的事实”；
   - 输出仍是单一 JSON 顶对象，禁止 markdown/解释。
   - 开关 `NEUROVA_KB_EXTRACT_CONTRACT=off|shadow|on`（默认 `shadow`：
     不改变 prompt 与落库，只产出校验/接地读数）：
     - `off`：V1 prompt + 容忍解析（不跑校验）；
     - `shadow`：V1 prompt + V2 校验/接地只记账（不改变落库）；
     - `on`：V2 prompt + V2 校验/接地（enforce 由 grounding 开关决定）。

**改动文件**

- `neurova/knowledge/graph_extraction_contract.py`（新，契约与限额单源）。
- `neurova/knowledge/verifiability.py`（数字提及/接地判据）。
- `neurova/knowledge/graph_bridge.py`（prompt V2、校验、过滤、activityInputs、日志）。
- `neurova/knowledge/foundation/admission.py`（`activityInputs` 透传）。
- `neurova/knowledge/foundation/lineage.py`（inputs 合并）。
- `neurova/benchmark/ontology_extraction_cases.py`（新，EvalCase）。
- `neurova/knowledge/defaultOffFlags.py`（D-20 `NEUROVA_KB_EXTRACT_CONTRACT`、
  D-21 `NEUROVA_KB_EXTRACT_GROUNDING`；readout 委托到 `graph_bridge.py`）。
- `tests/unit/knowledge/test_defaultOffFlagRegistry.py`（在册清单由 9 项扩为 11 项；
  测试名/说明改为“在册项与当前清单一致”，注明本计划为新增理由）。
- 测试：`tests/unit/knowledge/test_graphExtractionContract.py`（新）、
  `tests/unit/knowledge/test_knowledge_to_graph.py`（补用例）。

**红绿灯**

- 红灯（先实测）：
  - `test_extractionPromptV2RequiresReferencesAndRoleDescription`：旧 prompt 不含
    `references`/角色描述要求（`assertCaseRedGreen` 旧文本 FAIL、新文本 PASS）；
  - `test_contractRejectsUnknownTypeAndOutOfRangeRef`：契约函数不存在/未拒；
  - `test_ungroundedNumberIsRecordedInShadowAndDroppedInEnforce`：数字判据未接；
  - `test_activityInputsCarryPromptFingerprint`：activity inputs 无指纹；
  - `test_offModeKeepsLegacyPromptByteForByte`：off 档 prompt 与旧文本逐字节一致；
  - `test_tenantTypeIsolation`：租户 A 登记的专用类型不出现在租户 B 的
    allowedTypes/contract/prompt 中（同 type 名也不跨租户复用缓存）；
  - `test_activityInputsCannotOverrideTenant`：`activityInputs` 里塞
    `tenant_id/agent_id` 不会改写 activity 的租户归属（以边界值为准）。
- 绿灯：以上全绿；`tests/unit/knowledge/test_knowledge_to_graph.py`、
  `tests/unit/api/test_graph_llm_bridge.py`、`test_extraction_lands_in_read_graph.py`
  A/B 零新增失败。
- A/B：动 `graph_bridge.py`/`admission.py`/`lineage.py` 三个共享文件，先回退本卡改动跑
  基线，再恢复跑同一套；失败集合逐行比对。

**live-verify**

- 临时数据根启动真后端（端口 9571，清空 `HTTP_PROXY/HTTPS_PROXY/ALL_PROXY/NO_PROXY`
  含小写），设 `NEUROVA_KB_EXTRACT_CONTRACT=on`、`NEUROVA_KB_EXTRACT_GROUNDING=shadow`；
- 用管理员令牌导入一篇含数字的短文档（走 `POST /v1/knowledge/...` 真实导入），等抽取完成；
- 查 `knowledge_activities.inputs_json`：`prompt_version=v2`、指纹非空；
- 查日志/审计读数：`number_not_grounded` 计数可见（shadow 不丢事实）；
- 把 grounding 改 `enforce` 重导同一文档，确认含幻觉数字的那条关系被拒且计数 +1，
  其余关系照常落库。

**风险与回滚**

- 风险：V2 prompt 改变产出率/延迟；`activityInputs` 变更影响所有 admit 调用。
  - `activityInputs` 默认空 dict，旧调用方零漂移；单测覆盖。
  - 默认 shadow：prompt 与落库都不变，只多一层校验读数；`on` 才换 prompt。
- 回滚：`NEUROVA_KB_EXTRACT_CONTRACT=off` 即回 V1 且不跑校验；数字接地只影响
  enforce 档。

**LOC 去向**

- 新契约模块 +120；`verifiability.py` +40；`graph_bridge.py` +60；`admission.py` +10；
  `lineage.py` +5；`defaultOffFlags.py` +12。合计约 +247。

---

### AH-3 chunk 级证据引用（P0）

**目标**：让每条抽取事实能回到“哪个 chunk、哪段字符”，并把证据水合到检索结果；
这是 AH-2 references 的落地承接，也是 AH-6 事件个体的前置。

**非目标**：不改 `medium_ref` 的 `entry:<id>` 语义（改格式会破坏 `_asHopDict` 的
`entry_id` 解析）；不新建证据表（复用 `knowledge_assertions.source_span_json`）。

**现状证据**：`splitter.py:314-367` 有 chunk 坐标；`repository.py:399-401/1912-1925`
存/重切 chunks；`lineage.py:46-78` 已支持 sourceSpan；`graph_bridge.py:209-218`
未传；`enterprise/registry.py:383-395` 是唯一生产写入方。

**设计**

1. `graph_bridge.extractionPrompt` 接受 `contentItems: list[{"id","content","char_start",
   "char_end","chunk_index"}]`；默认由 `item["chunks"]` 的 children 构造：
   - 取前 N 个 chunk（`NEUROVA_KB_EXTRACT_MAX_ITEMS`，默认 8），总字符 ≤4000；
   - 无 chunks 时退化为单 item（id=1，`content[:4000]`，span 全条），与旧行为一致。
2. `validateExtractionPayload` 的 `references` 是 1-based item id；越界即 issue；
   AH-2 已定义。
3. `_assertionFor(item, statement, refs)` 计算 span：
   - refs 非空：取被引用 items 的 `char_start` 最小、`char_end` 最大；
     若多 chunk 不连续，记 `{"start","end","chunks":[index...]}`；
   - refs 为空：在 `item["content"]` 中 `find(label/statement)` 回退；找不到就留空
     （诚实缺维，不猜）；
   - `sourceSpan` 随 assertion 落库；`mediumRef` 仍是 `entry:<id>`。
4. 证据水合：
   - `GraphFactWalker._asHopDict`（`:379-430`）读 assertion 时附带 `source_span`；
   - `knowledge_retriever_adapter._graphRoute` 的 `support` 增
     `source_span`（entry 级引用仍保留）；
   - `_graphRoute` 在映射 entry 时用 `repo.find_item(entry_id)` 取条目正文，
     按 span 截取 `evidence_text`（≤2000 字符）挂到 support；水合前必须校验
     `resolve_tenant(entry) == request.tenantId`，不一致就不取正文（丢证据，
     不串读），并在指标里记 `cross_tenant_evidence_dropped`；
   - `FactSurface.factToItem` 不承担正文水合——它只持有事实库句柄，拿不到条目正文；
     若调用方需要正文，由 adapter 层提供。
5. 读面：`traceLineage` 已透出 `source_span`；`/ontology/derivations` 无需改。
   Ontology Studio 证据视图如需高亮，前端另卡，不在本卡。

**改动文件**

- `neurova/knowledge/graph_bridge.py`（contentItems、span 计算、evidenceText）。
- `neurova/knowledge/foundation/lineage.py`（无需改，已有；补测试）。
- `neurova/knowledge/foundation/graph_walk.py`（`_asHopDict` 带 span）。
- `neurova/agent/knowledge_retriever_adapter.py`（support 透传 + evidence_text 水合）。
- 测试：`tests/unit/knowledge/ontology/test_assertionSourceSpan.py`（补抽取链用例）、
  `tests/unit/knowledge/test_graphWalkEvidenceSpan.py`（新）、
  `tests/unit/knowledge/test_fact_store_foundation.py`（补 span 读回）。

**红绿灯**

- 红灯：
  - `test_chunkReferenceProducesSourceSpan`：导入带 chunks 的条目，断言
    `knowledge_assertions.source_span_json` 非空且 `start/end` 落在原 chunk 区间；
  - `test_missingReferenceLeavesSpanEmpty`：模型不返回 refs 时 span 为空，不猜；
  - `test_walkHydratesEvidenceSpan`：`_asHopDict` 返回 `source_span`；
  - `test_graphRouteAttachesEvidenceSnippet`：有 span 时 graph support 的
    `evidence_text` 等于按 span 截取的条目正文；
  - `test_crossTenantEvidenceIsDropped`：断言里的 entry 属他租户时，不水合正文，
    `evidence_text` 为空且指标计数 +1。
- 绿灯：以上全绿；既有 `test_knowledge_to_graph.py`、`test_extraction_lands_in_read_graph.py`
  A/B 零新增失败；`test_assertionSourceSpan.py` 逐文件单跑全绿。
- 扫荡（R5）：`grep -rn "sourceSpan" neurova` 确认所有写入方/读面；
  `grep -rn "medium_ref" neurova/knowledge` 确认无第二套 entry 解析。

**live-verify**

- 真后端 9571 + 临时数据根，导入一篇有多段落的文档（确保 `chunks > 1`）；
- `GET /v1/knowledge/ontology/derivations/{fact_id}` 或直接读库确认
  `source_span` 非空；用 `GET /v1/knowledge/items/{id}` 对照原文区间，字符内容一致；
- 发一次知识检索请求，日志中 `support[].source_span` 可见。

**风险与回滚**

- 风险：chunk 选择改变 prompt 输入，可能影响抽取产出；span 计算按最小/最大区间，
  跨多 chunk 时是“包络”而非精确到每一句——在文档中注明，不宣称逐句精确。
- 回滚：`NEUROVA_KB_EXTRACT_CONTRACT=off` 回 V1 prompt；span 计算是附加字段，
  不改变事实语义。

**LOC 去向**

- `graph_bridge.py` +70；`graph_walk.py` +10；
  `knowledge_retriever_adapter.py` +25（support + 证据水合）。合计约 +105。

---

## 5. 批二 P1：语义种子召回

### AH-4a 本体向量索引（独立薄壳 + 原子件复用，P1；2026-12-02 拍板 D-AH3=B）

**目标**：实现 `OntologyVectorIndex`，为 `(tenant, agent)` 作用域的主体/事实提供
增量向量索引；按用户 2026-12-02 拍板采用**独立薄索引**，但只复用既有原子件，
不复制 `KnowledgeVectorIndex` 的整类实现。

**现状证据**：`vector_index.py:160-665` 一个类承担用户分片、文本构造、指纹、双向量、
ANN、搜索、drop、维护、健康；公开方法被 repository/retriever/测试多处消费。抽核重构
回归面大，故选择独立薄壳以降低风险。

**设计**

1. 新模块 `neurova/knowledge/foundation/ontology_vector_index.py`：
   - `OntologyVectorIndex(storage_dir, collection)`：两个集合
     `ontology_subjects`/`ontology_facts`；
   - `ensure_indexed(store, tenantId, agentId)`：读 `listSubjects` +
     `searchableFacts`，desired 集对比、文本指纹增量、删除行剔除；
   - `search(query, tenantId, agentId, limit)`：嵌入 + 余弦；ANN 由
     `vector_ann.resolveAnnBackend` 决定，未启用/失败时回退全量余弦。
     `tenantId` 为空/缺失 → 直接空结果 + 指标，**不默认 `default`、不跨租户回退**；
   - `dropScope`/`stats`/`health`；
   - 分片 `ontology_vectors_{tenant}_{agent}.json` + `.revision`；`tenant`/`agent`
     经安全字符化（复用 `_safeIdent` 同法）防路径穿越，文件名不取原始值；
   - 进程内缓存同样按 `(tenant, agent)` 分键，**不得**用单表缓存多租户记录。
2. 新模块 `neurova/knowledge/vector_shard_io.py`（**只抽 IO 原子件，不抽索引类**）：
   - 纯函数 `shardPath(dir, collection, scope)`、`loadShard`、`saveShard`、
     `recordsDigest`、`readRevision`/`stampRevision`（后两者可薄转发既有
     `vector_index` 实现）；
   - `KnowledgeVectorIndex` 的 `_load_user/_save_user` 改为调用这些函数（行为与
     分片格式不变，作为本卡 A/B 的回归面）；
   - `OntologyVectorIndex` 复用同一组 IO 函数；两个索引**只剩编排逻辑各自独立**，
     不复制 load/save 函数体；
   - 嵌入引擎经 `vector_index.resolveEmbeddingEngine()`（本卡新增的公开访问器，
     内部仍走既有 `_default_engine` 单例）。
3. **R7 偏离登记与补偿**（用户选择 B，必须写清）：
   - 对比：`KnowledgeVectorIndex`（条目/user 作用域、双向量、ANN、版本）与
     `OntologyVectorIndex`（主体/事实、tenant/agent 作用域、单词量、无双向量）——
     两者共有“分片/版本/ANN/增量”四件事，但领域语义不同；完全抽核需要改
     `KnowledgeVectorIndex` 的公共形状，风险高于收益。
   - 偏离：允许短期两份索引类；**不是终态**。
   - 补偿：① 只复用既有原子件（引擎/ANN/版本/摘要），不复制私有方法；② 增加
     `test_ontologyVectorIndexParity` 对拍同一语料下的向量、top-k 顺序、版本/删除
     语义；③ 登记退役条件 AH-4a-R：当 AH-4b/AH-5 连续 2 个发布周期无索引回归、
     且本体索引测试 ≥30 条全绿时，启动“抽 `VectorShardStore` 核心、两索引改薄壳”
     的收口卡；未触发前不得再复制第三份。
   - 该偏离与补偿必须同步写进 PR 描述（`AGENTS.md` §2 无例外条款的显式偏离流程）。
4. 验收判据：`test_knowledge_index_incremental.py`、`test_knowledge_vector_index.py`、
   `test_dualVectorIndex.py`、`test_vector_ann.py` 在改动前后逐文件单跑全绿；
   `test_ontologyVectorIndexParity` 通过；本体索引新增测试全绿。

**改动文件**

- `neurova/knowledge/foundation/ontology_vector_index.py`（新）。
- `neurova/knowledge/vector_shard_io.py`（新，IO 原子件）。
- `neurova/knowledge/vector_index.py`（`_load_user/_save_user` 改调 IO 原子件 +
  新增 `resolveEmbeddingEngine()` 公开访问器；公共行为不变）。
- 测试：`tests/unit/knowledge/test_ontologyVectorIndex.py`（新）、
  `tests/unit/knowledge/test_ontologyVectorIndexParity.py`（新）；既有 vector 测试
  作为 A/B。

**红绿灯**

- 红灯：先写 `test_ontologyVectorIndexParity` 与 `test_ontologyVectorIndexReusesAtomicHelpers`，
  在未实现时以 ImportError/AttributeError 红；守卫用 AST 检查新模块未出现
  `_load_user/_save_user` 的整段复制。
- 绿灯：对拍通过（同语料向量/排序/版本/删除语义一致，浮点容差 1e-9）；既有 vector
  测试 A/B 零新增失败；跨租户分片隔离、缺 tenant fail-closed、分片名安全字符化
  （`../` 不产生越界路径）用例全绿；引擎变更整片重建用例全绿。
- 性能门：`scripts/knowledge_vector_benchmark.py` 在新增索引前后同机同语料，条目
  检索延迟不回退超过 5%；本体索引自身 top-k ≤50ms（≤2 万行）。

**live-verify**

- 真后端 9571 + 临时数据根，写入 ≥50 条主体/事实，设
  `NEUROVA_ONTOLOGY_SEED_RECALL=shadow`；发一次知识检索，确认
  `ontology_vectors_{tenant}_{agent}.json` 生成、`/v1/knowledge/audit/retrieval-metrics`
  的 `seed_recall.index_rows>0`；条目向量路结果与改动前一致。

**风险与回滚**

- 风险：两份索引类造成维护双倍；用 R7 偏离登记 + 对拍 + 退役条件兜住。
- 回滚：删除本体索引文件、关开关即回旧行为；`vector_index.py` 的 IO 改写与访问器
  在同一提交内，可整笔 revert（分片格式不变，A/B 保证逐值一致）。

---

### AH-4b 本体主体/事实索引 + 语义种子召回（P1）

**目标**：查询不包含主体名/别名时，也能把“问的是谁”找出来；把本体事实纳入语义
召回，而不是只靠默认关的 BM25 种子。

**非目标**：不让语义召回覆盖精确锚点（精确锚点优先且零额外成本）；不改事实时效/
推导/租户过滤；不做全库事实向量化到外部服务。

**现状证据**：`temporal_facts.py:32-67` 子串锚点；`graph_walk.py:241-282`
事实 BM25 种子受 `NEUROVA_KB_FACT_SURFACE` 默认 off 控制；`read_surface.py:73-130`
BM25 排序；`vector_index.py` 只索引知识条目。

**设计**

1. `OntologyVectorIndex`（AH-4a 的独立薄壳，复用既有原子件）：
   - 两个集合：`ontology_subjects`、`ontology_facts`；
   - 作用域键 `(tenant_id, agent_id)`（不是 user）；分片文件
     `ontology_vectors_{tenant}_{agent}.json`（安全字符化）；
   - 主体文本：`canonical_label + aliases + 类型 label/definition`；
     事实文本：`statement(content) + qualifier 值 + predicate label`；
   - 指纹：文本 sha1 前 16 位（与条目索引同法）；引擎变更整片重建；
   - 懒增量：`ensure_indexed(store, tenant, agent)` 读 `listSubjects` +
     `searchableFacts`，desired 集对比；删除行自动剔除；
   - 行数上限 `NEUROVA_ONTOLOGY_VECTOR_MAX_ROWS`（默认 20000，超限截断并标
     `truncated`；不静默）。
2. 新模块 `neurova/knowledge/foundation/subject_recall.py`（“查询在问谁”的唯一解析器）：
   ```python
   @dataclass(frozen=True)
   class SubjectRecallResult:
       subjectKeys: tuple[str, ...]      # 调用方实际使用的锚点
       source: str                       # exact | semantic | semantic+bm25 | none
       wouldKeys: tuple[str, ...] = ()   # shadow 档“若开闸会用的锚点”
       latencyMs: float = 0.0
       truncated: bool = False

   def resolveQuerySubjects(
       store, query, *, agentId, tenantId, now=None,
       mode="shadow",   # off|shadow|on
       limit=3,
   ) -> SubjectRecallResult:
       """exact: subjectsMentionedIn（强判据，永远先跑）；
          fallback: 语义索引 top-k + 事实 BM25 的 RRF（仅 exact 为空时）；
          shadow: 计算但 subjectKeys 返回 exact（不改变调用方行为），
          wouldKeys 记录若开闸会用的锚点。
          tenantId 必填：空/缺失直接 ValueError（边界错误），
          不默认 default、不跨租户回退。"""
   ```
   - 语义阈值初始 0.5、单点常量；由 AH-1 的 case 标定后再定默认值，
     不在代码里散写多个阈值。
   - `TemporalFactReader.forQuery` 与 `GraphFactWalker.walkFromQuery` 改为调用
     `resolveQuerySubjects`；`subjectsMentionedIn` 保留为内部 exact 段，不再被两条
     分支各自直调（R6 单一“问的是谁”）。
   - `_expandedAnchors`（术语/类型扩展）保持在 exact/语义之后，仍只增补。
   - `_seedAnchors`（FactSurface BM25 种子）与本路径二选一：AH-4b 完成后以 benchmark
     对比，若语义召回 ≥ BM25，退役 `_seedAnchors` 与 `seed_anchors` 指标中“种子扫描”
     段（保留 FactSurface 的治理富化）；若不如，合并进 `resolveQuerySubjects` 的
     RRF，不保留两条独立分支。
3. 开关：`NEUROVA_ONTOLOGY_SEED_RECALL=off|shadow|on`（默认 shadow；D-22）。
   - shadow：建索引、算候选、记 `would_anchor`，但不改锚点；
   - on：exact 为空时用语义候选。
4. 指标（`retrieval_metrics.py` 扩展 `seed_recall` 段）：
   `triggers/exact_hits/semantic_candidates/would_anchors/used_anchors/latency_ms_max/
   index_rows/truncated`；影子态也记，便于决定默认态。

**改动文件**

- `neurova/knowledge/foundation/ontology_vector_index.py`（新，薄壳）。
- `neurova/knowledge/foundation/subject_recall.py`（新，唯一解析器）。
- `neurova/knowledge/foundation/temporal_facts.py`（改调解析器）。
- `neurova/knowledge/foundation/graph_walk.py`（改调解析器；`_seedAnchors` 处置）。
- `neurova/knowledge/retrieval_metrics.py`（`seed_recall` 段）。
- `neurova/knowledge/defaultOffFlags.py`（D-22；readout 委托 `subject_recall.py`）。
- `neurova/mcp_ontology_server.py` 的 `graph_search` 走同一个 `GraphFactWalker`，
  自动继承新锚点解析；默认 off/shadow 下行为逐位不变，on 档需在 MCP 契约测试里
  补一条“同查询命中与 chat 路一致”的判据（不新增工具名）。
- 测试：`tests/unit/knowledge/test_subjectRecallSemantic.py`（新）、
  `tests/unit/knowledge/test_goldenMultiHopGraphRoute.py`、
  `tests/unit/knowledge/test_graphWalkDerivationGovernance.py`、
  `tests/unit/knowledge/test_currentFactGraphWindows.py`（补影子/on 用例）、
  `tests/unit/knowledge/test_current_fact_visibility.py`、
  `tests/unit/knowledge/test_read_surface_agent_scope.py`
  （`TemporalFactReader` 同源判据）。

**红绿灯**

- 红灯：
  - `test_paraphraseQueryFindsSubjectWithoutSubstring`：查询与 subject label/alias
    无字面重叠，off 档零锚点；on 档语义召回命中（fake embedding 引擎返回固定向量）；
  - `test_exactAnchorStillWinsAndSkipsIndex`：精确锚点存在时不再构建/查询语义索引；
  - `test_crossTenantIsolation`：租户 A 的索引不被租户 B 查询命中（fail-closed）；
  - `test_shadowRecordsWouldHitsWithoutChangingAnchors`：影子态锚点与 off 逐值相等；
  - `test_offBuildsNoIndex`：off 档零索引文件、零扫描。
- 绿灯：以上全绿；`test_goldenMultiHopGraphRoute.py`、
  `test_graphWalkDerivationGovernance.py`、`test_currentFactGraphWindows.py`、
  `test_current_fact_visibility.py`、`test_read_surface_agent_scope.py`
  逐文件单跑 A/B 零新增失败。
- 扫荡（R5）：`grep -rn "subjectsMentionedIn" neurova` 确认全部消费方改走
  `resolveQuerySubjects`，只保留 exact 段内部调用。

**live-verify**

- 临时数据根 + 真后端 9571，设 `NEUROVA_ONTOLOGY_SEED_RECALL=on`（live-verify
  允许临时开 on；生产默认仍 shadow）；
- 租户 X 通过 API 写入 3 条主体与事实（含别名），租户 Y 写入同名主体但不同事实；
  用不含主体名的改写查询分别以 X/Y 账号发一次 `/v1/chat`（或知识检索端点），
  确认 X 命中 X 的 entry、Y 命中 Y 的 entry，二者互不串；
- 读 `/v1/knowledge/audit/retrieval-metrics` 的 `retrieval.seed_recall`：
  `triggers>0`、`used_anchors>0`；Y 的结果不包含 X 的 subject/entry（按
  `(tenant, agent)` 分桶读数核对）。

**风险与回滚**

- 风险：嵌入计算/存储成本、索引扫描延迟；语义误召回把噪声带进图走查。
  - 行数上限 + 截断标记；阈值单点；shadow 先测误召回。
- 回滚：关开关即回子串锚点；索引文件可删除重建，无迁移。

**LOC 去向**

- 新索引薄壳 +120；`subject_recall.py` +80；`temporal_facts.py` +10；
  `graph_walk.py` +20；`retrieval_metrics.py` +20。合计约 +250。

---

## 6. 批三 P1：共享实体扩展

### AH-5 共享实体扩展通道（P1）

**目标**：把“共享实体”的局部超边作为查询时扩展通道：从种子实体出发，找
**反向事实**（种子作为客体）与**兄弟事实**（与种子共同出现在事实中的其他实体），
补上单向走查看不到的证据。

**非目标**：不做全局图遍历；不做无界扩展；不改变推导/时效/租户过滤；不新增
第二套图数据库。

**现状证据**：`graph_walk.py:283-373` 递归 CTE 只在 `subject → object` 方向接力；
`graph_analytics.py:88+` 有无向 BFS，但只服务分析面、不进对话检索；
`temporal_facts.py` 的一跳面只处理“主体名/别名被查询包含”的正向一跳。

**设计**

1. `GraphFactWalker` 新增方法：
   ```python
   def expandSharedEntities(
       self, seedKeys: Sequence[str], *,
       limit: int = 8,
       maxFactsPerSeed: int = 20,
       includeReverse: bool = True,
       includeSiblings: bool = True,
       now=None, tenantId=None, allowedCategories=None,
   ) -> List[Dict[str, Any]]:
       """返回带 via='shared_entity' 的事实（含 source_span/entry_id）。
       过滤：record_kind='triple'、currentFactWhere、status、agent/tenant/category、
       推导排除（conditionClassRouteOn 观察态）。"""
   ```
2. SQL：
   - 取种子主体行（`subject_key, canonical_label`）。
   - `reverse`：`f.object_term` 与种子 label 归一后相等的事实（种子是客体）；
   - `siblings`：先取“与种子共同出现在一条事实中”的实体键（种子作为 subject 的
     `object_term` → 反查 subject；种子作为 object 的 `subject_key`），再取这些实体的
     事实（`subject_key IN (...)`）；限制每种子 `maxFactsPerSeed`。
   - **两个分支（reverse/siblings）都显式带 `tenant_id` + `agent_id`**；object 归一
     匹配只在同租户内进行，不允许“先跨租户取候选再过滤”。`tenantId` 为空直接返回空；
   - 归一比较用 `lower(trim(object_term))`，迁移 v60 加表达式索引：
     ```sql
     CREATE INDEX IF NOT EXISTS idx_fact_object_norm
       ON knowledge_facts(tenant_id, agent_id, lower(trim(object_term)))
       WHERE record_kind = 'triple';
     ```
     （SQL 放 `knowledge_facts.py`，注册在 `foundation_schema.py` v60；版本号只增不减。）
   - 复用 `_asHopDict` 的 assertion/span/entry 水合逻辑；不另写一套。
3. 排序：按“共享种子数降序 → confidence 降序 → recorded_at 降序 → fact_id”；
   去重与单向走查结果按 fact_id 合并。
4. 接线（`knowledge_retriever_adapter._graphRoute`）：
   - 先跑 `walkFromQuery`（方向性、带 path）；再按开关跑 `expandSharedEntities`；
   - 合并：entry 首次出现取更靠前的秩；support 同时记 `via="walk"` 与
     `via="shared_entity"`，并在 support 中带 `source_span`；
   - 复用 `graphRouteWeight`（0.10 配方），**不加第二权重**；若评测显示噪声，
     再在配方中加 `sharedWeight`（另卡）。
5. 开关：`NEUROVA_ONTOLOGY_SHARED_EXPANSION=off|shadow|on`（默认 shadow；D-23）。
   - shadow：计算候选、记指标，不并入 graphRanks；
   - on：并入。
6. 指标：`shared_expansion = {triggers, reverse_facts, sibling_facts, candidates,
   used_entries, latency_ms_max}`；影子态也记。

**改动文件**

- `neurova/knowledge/foundation/graph_walk.py`（新方法 + 合并辅助）。
- `neurova/agent/knowledge_retriever_adapter.py`（`_graphRoute` 接线）。
- `neurova/knowledge/foundation/knowledge_facts.py`（v60 SQL）。
- `neurova/knowledge/foundation/foundation_schema.py`（v60 注册）。
- `neurova/knowledge/defaultOffFlags.py`（D-23）。
- `neurova/knowledge/retrieval_metrics.py`（`shared_expansion` 段）。
- 测试：`tests/unit/knowledge/test_graphWalkSharedEntity.py`（新）、
  `tests/unit/knowledge/test_goldenMultiHopGraphRoute.py`、
  `tests/unit/knowledge/test_graphWalkDerivationGovernance.py`、
  `tests/unit/knowledge/test_currentFactGraphWindows.py`（回归）、
  `tests/unit/agent/test_knowledge_retriever_adapter.py`（接线回归）。

**红绿灯**

- 红灯：
  - `test_sharedEntityReachesReverseFact`：事实 `A located_in C`，查询锚定 C；
    单向走查从 C 出发不命中 A（C 是客体，无出边），共享扩展返回 A 的事实；
  - `test_sharedEntityReachesSiblingFact`：`A located_in C`、`B located_in C`；
    从 A 出发共享扩展返回 B 的事实；
  - `test_sharedExpansionRespectsValidityTenantDerived`：过期/观察态推导事实不返回；
    两租户存在同名主体 `A located_in C` 时，租户 X 的扩展只返回本租户事实，
    租户 Y 的同名事实不出现；
  - `test_shadowDoesNotChangeRanks`：shadow 档 graphRanks 与 off 逐值相等；
  - `test_budgetCaps`：`maxFactsPerSeed`/`limit` 生效，不无界扩展。
- 绿灯：以上全绿；`test_goldenMultiHopGraphRoute.py`、
  `test_graphWalkDerivationGovernance.py`、`test_currentFactGraphWindows.py`、
  `tests/unit/agent/test_knowledge_retriever_adapter.py` A/B 零新增失败；
  迁移 v60 在旧库上可重复应用（幂等 `IF NOT EXISTS`）。
- 扫荡（R5）：`grep -rn "deriveExclusionClause\|currentFactWhere\|tenant_sql_where"`
  在新增查询中逐项对齐既有走查的过滤段；`grep -rn "object_term"` 确认没有第二套
  归一比较。

**live-verify**

- 临时数据根 + 真后端 9571，两个租户各写入 `A located_in C`、`B located_in C`
  （同 label，不同租户）；
- 设 `NEUROVA_ONTOLOGY_SHARED_EXPANSION=on`，租户 X 发一次以 A 为主体的查询；
- 读 `/v1/knowledge/audit/retrieval-metrics`：`shared_expansion.sibling_facts>0`，
  且返回条目含**本租户** B 的条目；不出现租户 Y 的同名事实；租户 Y 账号同查询
  只返回 Y 的结果；关开关后同查询不再含 B（证明是通道生效，不是别路）。

**风险与回滚**

- 风险：共享扩展噪声大（同实体共现不等于相关）；查询成本。
  - 影子态先测；预算上限；复用图权重，不新造强权重。
- 回滚：关开关即回单向走查；v60 索引只加不删，可保留。

**LOC 去向**

- `graph_walk.py` +120；`knowledge_retriever_adapter.py` +30；
  `knowledge_facts.py` +8（SQL 常量）；`foundation_schema.py` +3；
  `defaultOffFlags.py` +6；`retrieval_metrics.py` +20。合计约 +187。

---

## 7. 批四 P2/P3：条件卡（2026-12-03 拍板：AH-6=B 立项准备、AH-7=B 条件立项、AH-8=A 暂不、AH-9=B 立项准备——AH-6/AH-9 未过立项文档评审前不动生产代码）

### AH-6 事件个体（ABox Event）——**2026-12-03 拍板 B：立项，先做稳定身份**

- **动机**：upper-lite 已有 `Event/hasParticipant/hasTime`，但无实例；若落地，可用
  `Event` 作为“文档片段发生了什么”的稳定单元，支持时间/参与者查询。
- **阻塞点**：主体身份是 `(agent, tenant, normalized_label)` 的哈希；事件需要稳定、
  可重建的身份（entry_id + chunk_index），而当前没有“显式 subject_key”入口；
  用标题/正文当 label 会随编辑漂移，开新主体。
- **前置方案**（未拍板）：给 `knowledge_subjects` 增可选 `external_key` 或
  `upsertSubject(subjectKey=...)` 的受控入口；或不做 Event 个体，改用“事实组 +
  chunk span”（AH-3 已覆盖检索证据）。**推荐后者**，除非出现明确的时间推理用例。
- **验收若立项**：非 default 租户 upper-lite 种子补齐、Event 身份稳定、推导/时效/
  租户过滤、TBox 校验（`hasParticipant` domain=Event）全绿。

### AH-7 术语运营属性——**2026-12-03 拍板 B：条件立项（benchmark 读数证明类型间差异后加列+消费方）**

**2026-12-03 前置读数（AH-1 harness 实跑，合成语料，N=32）**：4 类型（组织/地点/人员/事件）×4 主体×两查询风格（精确含主体名 / 改写不含主体名），真底座+真 admission+真检索链（TemporalFactReader ∪ GraphFactWalker），D-22 双跑对照——
- D-22 shadow：各类型条目召回均 0.5（精确 1.0 / 改写 0.0），**类型间 spread=0.0**；
- D-22 on：各类型均 1.0（语义兜底接住改写查询），**类型间 spread=0.0**。
结论：本读数下召回差异**全部由查询风格与 D-22 态解释，类型维度无差异**——AH-7 前置（「类型间召回差异显著」）**未满足**，D-AH7=B 继续挂起。另：计划未定义「显著」的数值阈值，触发前须补判据（建议 max−min ≥0.15 或顶/底比 ≥2，且固定在某一 D-22 态下测）并跑真语料；合成语料仅验证测量路径与差异形状，不作生产判定。
**2026-12-03 扩语料三连测（同 harness，真底座+真检索链）**：
- 复杂语料（N=136：4 类型×10 主体，含近名干扰对『远山能源/远山能源科技』、共享别名、园区 2 跳链）：D-22 on spread=**0.100**（0.833–0.933）、shadow spread=**0.083**（0.667–0.75），差异由改写风格驱动（on：地点 0.5 vs 事件 0.8；精确/别名全 1.0）。
- 时间变化语料（N=72：每主体过期旧值/当前值/未来计划三态——会议改期、岗位调动、场地搬迁、供应商变更）：on spread=**0.056**（人员 0.944，其余 1.0），精确/别名全 1.0，旧话题查询解析到当前值仅 1 例落空。**暴露治理行为**：未来 `validFrom` 事实在冲突裁决中仍按最近源钟胜出、把当前事实 supersede 成不可见（首轮全类型召回归零；未来事实改用独立谓词隔离后恢复）——「尚未生效的计划不参与当前值冲突裁决」目前不成立，登记待裁定。
- 生产+成本语料（加急 E201 vs 临期 D107 抢料、BOM 变更、库存时间变化、逾期订单、加急采购溢价、加班工时成本、插单取舍）：成本链三题（加急采购多花多少钱 / 加班成本多少 / 插单值不值得）entry/fact recall **全 1.0**，命中链 e_stock_B→e_short→e_cost→e_ot→e_trade 完整（库存不足→采购溢价→加班成本→插单代价/罚金）。
**结论：四组读数类型间 spread 均未达建议阈值 0.15（0/0.100/0.083/0.056），AH-7 前置仍未满足，D-AH7=B 继续挂起**；差异主体由查询风格与 D-22 态解释。若将来研究该阈值，须先定数值并固定在某一 D-22 态下测。扩语料为合成数据，不作生产判定。
**2026-12-03 糅合语料池复跑（N=111：组织/地点/人员/事件各 8 主体+订单 5，每主体过期旧值/当前值/未来计划三态，订单含 BOM/库存/加急/逾期/成本链；D-22 on）**：类型间 spread=**0.208**（人员 0.708、事件 0.875、订单 0.667，组织/地点见运行输出），**首次达到建议阈值 0.15**；差异集中在「旧话题解析到当前值」风格（人员 0.125 / 事件 0.625 / 订单 0.0），精确/别名风格全 1.0。成本链：加急采购/加班/插单代价三题 entry/fact recall 全 1.0；「库存够不够用」一题为语料构造缺陷（期望事实误指插单代价事实）记 0，不作检索能力判定。**判读：类型差异在含时序/成本变化的糅合语料上首次显著（spread 0.208≥0.15），但驱动因素是『旧话题→当前值』解析风格而非类型本身；AH-7 前置是否算满足需先裁定（纯合成语料 + 单 D-22 态），建议 D-AH7=B 仍挂起待真语料复核，或按用户拍板以本读数立项。**


**2026-12-07 AH-7 虚拟受控语料复评（用户允许虚拟数量）**：5 类型（组织/地点/人员/事件/订单）× 同主体结构 × 固定 D-22 `on` × 四种同构查询风格（精确/别名/时序旧话题/多跳），先跑 N=2000（5×100×4）再跑硬化共享别名 N=800（5×40×4，同类型共用一个别名）：
- N=2000：五类型逐项均 1.0，`spread=0.000`（天花板，区分度不足）；
- N=800 硬化：总体 0.7625，alias=0.05、exact/temporal/multihop=1.0，**五类型逐项完全相同**，`spread=0.000`（非饱和下仍无类型差异）。
判读：控制查询风格与数据结构后，类型本身没有可测的召回差异；此前 N=111 的 0.208 来自查询风格/时序解析混合，不是类型效应。因此 **AH-7 不立项**（不新增 `recallWeight/linkThreshold` 只写不读列）；仅当真语料在固定 D-22 态、同风格分层下再次跑出 `max−min≥0.15` 或顶/底比≥2 时再复评。虚拟语料脚本本次为临时 runner，不写入生产。

**2026-12-03 用户拍板：改立项——AH-7 维持挂起**（读数驱动为查询风格/时序解析，非类型本身；证据不足以立类型权重列）；**另立 AH-11（后拆卡为冲突裁决时效窄修，v7 待评审）+ AH-12（时序改写查询面，挂起，D-26 编号为其保留）**，立项文档见 `docs/04-plans/2026-12-03-reference-ah-ah11-temporal-rewrite-plan.md`。
**2026-12-03 五租户生产链读数（N=9，职责分租户：A 原料库存 / B 生产车间 / C 成品库存 / D 客户经理下单 / E 交付经理）**：各租户本域按「库存→加急采购→加班→交付→插单代价」检索，本域召回全部 **1.0**（A 库存/采购 2、B 车间/加班 2、C 成品 1、D 交付 2、E 逾期/插单代价 2）；跨租户探针（A 域查 E201）无论命中——首版探针把 A 本域事实误判 leak=true（命中 e_a_cost 是 A 自己的加急采购事实，语义腿因『加急』召回），**按『命中是否含他租户条目』口径复判：无任何他租户事实越界，租户隔离成立**。判读：多租户切分下本域召回不受影响；AH-7 前置结论不受本轮影响（本轮为链完整性/隔离读数，非类型差异维度）。

- **动机**：对方有类型级 weight/threshold，但 0.15.0 是死配置；本仓是否需要在
  `ontology_terms` 增 `recallWeight`/`linkThreshold`，取决于 AH-4b 实测是否出现
  “类型间召回差异显著”。
- **前置**：AH-4b 的 case 读数；新增列必须同时有消费方（锚点评分或 SubjectResolver），
  否则又是只写不读。未拍板不实施。
- **租户**：`ontology_terms` 本就按 `(tenant_id, term_id)` 分区；权重/阈值只能从
  本租户行读，**不得进程级缓存跨租户复用**；测试须有“租户 A 的权重不影响 B”。

### AH-8 抽取批次代际——**2026-12-03 拍板 A：暂不立项（沿用 activity_id + validity/supersede）**

- **动机**：对方 generation/manifest 解决重抽取期间可见性；本仓已有 validity/
  supersede/冲突裁决，直接引入会形成第二套版本语义。
- **最小形态**（若立项）：给 `knowledge_activities` 已有 `activity_id` 加“批次组”
  （同一抽取 run 共享一个父 activity），并提供按 activity 回滚/重放的管理面；
  不引入 manifest，不改 fact 表。
- **前置**：AH-2 的 activityInputs 落地后，确认现有 activity 粒度是否足够。
- **租户**：批次 ID 必须含 `tenant_id`（与 agent）；按批次回滚只在同租户内生效，
  跨租户请求 403/拒；活动表读面按租户过滤，不提供“全局批次列表”。

### AH-9 知识包/概览快照——**2026-12-03 拍板 B：立项，扩 domain pack 为知识包（须单独立项立项文档）**

- **动机**：domain pack 目前只装结构（`ontology/domain_pack.py:32-80`），若要企业源
  迁移，可扩成“术语+事实+向量清单+校验和”的知识包；Ontology Studio 可加原子切换的
  概览快照（图分析/社区已有只读面）。
- **优先级**：最低；不与上述卡同批。
- **租户**：包 manifest 必须含 `tenant_id`；导出按登录租户；导入目标租户显式声明，
  **不允许包内 tenant 冒充导入目标**，跨租户导入需管理员显式映射并留审计。

---

## 8. 跨批事项

### 8.1 开关注册与读数面

新增开关全部进 `neurova/knowledge/defaultOffFlags.py`：

| ID | env | 默认 | 归属/读数 |
|---|---|---|---|
| D-20 | `NEUROVA_KB_EXTRACT_CONTRACT` | shadow | `graph_bridge.extractionContractMode` |
| D-21 | `NEUROVA_KB_EXTRACT_GROUNDING` | shadow | `graph_bridge.extractionGroundingMode` |
| D-22 | `NEUROVA_ONTOLOGY_SEED_RECALL` | shadow | `foundation.subject_recall.seedRecallMode` |
| D-23 | `NEUROVA_ONTOLOGY_SHARED_EXPANSION` | shadow | `foundation.graph_walk.sharedExpansionMode` |
| D-27 | `NEUROVA_ONTOLOGY_TEMPORAL_CONFLICT_WINDOW` | on（AH-11；默认开属 D 组分类例外，D-19 legacy 先例）| `foundation.conflict_judge.temporalConflictWindowMode` |

- `tests/unit/knowledge/test_defaultOffFlagRegistry.py` 的 `TICKET_FLAG_IDS` 由 13 项扩为 14 项（含 D-27），测试名/说明改为“在册项与当前清单一致”；本次扩项的理由写进测试注释
  （该守卫的目的防“漏项静默”，不是禁止新增）。
- 前端读数面已动态取 `/v1/knowledge/observability/default-off`，无需静态表改动；
  但需确认 `NeurUI` 该页不假设固定行数（grep `DEFAULT_OFF`）。

### 8.2 指标与审计

- `retrieval_metrics.py` 增 `seed_recall`、`shared_expansion` 两段；出口复用既有
  `/v1/knowledge/audit/retrieval-metrics`，不新增端点。指标按 `(tenant, agent)`
  分桶（或去标识聚合）；不记录他租户查询文本/主体名。
- AH-1 的评测读数独立落 `knowledge_evaluation.db`，按 `(tenant, agent)` 分区；
  `/evaluation/baseline` 只回当前登录租户的基线，不回全库汇总。

### 8.3 测试矩阵（每卡最少）

- 单卡红→绿：新增判据单测（见各卡）。
- 跨租户：AH-1（评测 case/run）、AH-1b（run 工件/复核器）、AH-2（类型清单/activity）、
  AH-3（证据水合）、AH-4b（索引）、AH-5（扩展）各一条；AH-1 与 AH-5 的 live-verify
  用双租户真后端。
- 复现：AH-1b 的 identity 覆盖/重复 id/config 漂移/离线复核/工件哈希/usage null
  各至少一条；篡改工件必须复核失败。
- 时效/推导：AH-5 必测；AH-4b 的候选锚点不得绕过 `currentFactWhere`。
- A/B 共享文件：`graph_bridge.py`、`admission.py`、`lineage.py`、`graph_walk.py`、
  `vector_index.py`、`knowledge_retriever_adapter.py`、`retrieval_metrics.py`、
  `defaultOffFlags.py` 每卡前后逐文件单跑。
- 前端门（如触及 NeurUI）：`npm run test` + `npx vue-tsc --noEmit`；本计划预计
  NeurUI 零必改（观测面动态）。

### 8.4 性能预算

- AH-4b 索引构建：单租户/agent ≤20000 行，首建目标 ≤5s（本机 ONNX），查询 top-k
  ≤50ms；超限截断并标 `truncated`。
- AH-5 扩展：单次 ≤50ms（SQLite），预算上限 `maxFactsPerSeed=20`、`limit=8`；
  超时/行数上限如实记指标，不静默截断。
- AH-2 抽取：V2 prompt 的输入长度上限 4000 字符（与现状同），不因 references 扩量。

### 8.5 文档

- 实施完成后补 `docs/03-user-guide/ontology-*.md` 的“证据与检索”一节：
  source_span 的读法、语义召回/共享扩展开关、评测跑法。
- 研究背景与本计划互链；不在正文引用第三方名称（§2）。

---

## 9. 实施顺序、依赖与提交纪律

**顺序**

1. AH-1（评测指标）→ AH-1b（复现纪律，已拍板）→ 冻结基线。
2. AH-2（契约）→ AH-3（证据）。
3. AH-4a（独立薄索引 + 原子件复用）→ AH-4b（索引/召回）。
4. AH-5（共享扩展）。
5. 条件卡按拍板结果另起批次。

**依赖与不可并行点**

- AH-2 与 AH-3 同动 `graph_bridge.py`，必须串行提交；AH-3 依赖 AH-2 的 references
  契约。
- AH-4b 依赖 AH-4a 的索引；AH-5 依赖 AH-4b 的锚点解析（共享扩展的种子来自同一
  `resolveQuerySubjects`）。
- AH-1 的 case 集在 AH-2/3/4/5 完成前冻结；后续只增不改，避免“移动球门”。

### 9.1 A/B 与 live-verify 命令模板

**A/B（共享文件）**

```text
# 1) 先回退本卡改动（只回退本卡点名的文件，不裸 stash）
git diff -- <本卡文件> > /tmp/card.diff
git checkout -- <本卡文件>
.venv/Scripts/python.exe -m pytest <相关测试文件> -q > /tmp/ab-baseline.txt

# 2) 恢复本卡改动，跑同一套
git apply /tmp/card.diff
.venv/Scripts/python.exe -m pytest <相关测试文件> -q > /tmp/ab-card.txt

# 3) 失败集合逐行比对；只允许 card 侧失败集合 ⊂ baseline 侧
diff <(grep -E '^FAILED|^ERROR' /tmp/ab-baseline.txt | sort) \
     <(grep -E '^FAILED|^ERROR' /tmp/ab-card.txt | sort)
```

**live-verify（真后端）**

```text
# 清代理变量（含小写），用项目解释器与临时数据根
unset HTTP_PROXY HTTPS_PROXY ALL_PROXY NO_PROXY
unset http_proxy https_proxy all_proxy no_proxy
NEUROVA_DATA_DIR=<临时目录> NEUROVA_PORT=9571 \
  .venv/Scripts/python.exe -m neurova.api.app --host 127.0.0.1 --port 9571

# 启动日志判据：ERROR 计数为 0；注册行含 /v1/providers
# 评测类卡：跑 scripts/knowledge_ontology_benchmark.py --data-dir <临时目录> --tenant <t> --freeze
# 抽取类卡：POST /v1/knowledge/... 导入样例 → 查 knowledge_activities/assertions
# 检索类卡：GET /v1/knowledge/audit/retrieval-metrics 看 seed_recall/shared_expansion
# 租户类判据：同 label/同 query 用租户 X/Y 两套账号各跑一次，结果互不串；
#             缺 tenant 的请求 fail-closed（空/4xx），不回退 default 全库
```

### 9.2 批次验收门（决定能否进入下一批/翻默认）

| 批 | 验收门 | 不达标处置 |
|---|---|---|
| 批一（AH-1/1b/2/3） | 基线冻结且可复跑；若含 AH-1b，离线复核器 `network_requests=0` 且篡改可检出；AH-2 shadow 的 issue 按 code 分桶可见；AH-3 的 span 覆盖率≥80%；A/B 零新增失败；跨租户用例全绿 | 不达标不进入批二；先修判据/覆盖率/租户边界/复现工件，不把问题带进索引 |
| 批二（AH-4a/4b） | 独立薄壳对拍通过（向量/排序/版本/删除语义一致）+ 性能门≤5%；AH-4b shadow 的 `would_anchors` 有命中且延迟达标；跨租户用例全绿 | 对拍不达标则回退新索引并先修原子件复用；语义召回不达标保持 shadow/off |
| 批三（AH-5） | shadow 的 `reverse_facts/sibling_facts` 有量、延迟≤50ms；AH-1 的 AE@k 在 on 档较 off 有提升（样本足够）；同 label 双租户用例全绿 | 无提升或噪声大则保持 off/shadow，不翻 on；租户用例红则先修边界 |

**翻默认的判据**：每项从 shadow/off 翻 on 必须同时满足——① AH-1 的对应指标有提升；
② 跨租户/时效/推导用例全绿；③ 性能门达标；④ 实施记录写明翻默认的 commit 与读数。
不满足任一条即保持原默认态。

**提交纪律**

- 单卡单 commit；正文中文，含 `红灯：`/`绿灯：`/`live-verify：` 实测输出原文，
  同 line `净 LOC：生产池 +N/−M` + 字面「去向」清单。
- 只 `git commit --only -- <逐文件路径>`；不碰其他会话在途文件。
- 共享文件 A/B 失败集合零新增；预存失败如实保留。
- 每卡完成更新本文件“实施记录”节（commit hash、红/绿/live-verify 摘要、偏离说明）。

---

## 10. 待拍板（决策影响面与推荐）

> 读法：每卡先给“选什么”，再给“分别导致什么”。所有选项都可回退，除非单列
> “不可逆点”。推荐项用粗体。拍板后由本表回填到 §10.10，并同步改各卡默认态。

### D-AH1 · P0 范围（先做哪些卡）

| 选项 | 包含 | 代价 | 得到什么 | 失去什么 |
|---|---|---|---|---|
| **A（推荐）** | AH-1 + AH-2 + AH-3 | 约 3–4 个工作日 | 可复跑的评测 + 封闭契约 + chunk 证据；后续 B/C 有判据 | 首批改动面最大（3 个共享文件） |
| B | 只 AH-1 | 约 0.5–1 日 | 先把“变没变好”量出来 | 抽取仍无契约/证据，后续仍需重做 |
| C | AH-1 + AH-2 | 约 2–3 日 | 有评测 + 契约读数 | references 无处落，证据粒度仍缺，AH-3 要再来一遍 |

**影响文件**：AH-1 只动评测模块；AH-2/3 动 `graph_bridge.py`、`admission.py`、
`lineage.py`、`graph_walk.py`、`knowledge_retriever_adapter.py`。
**不可逆点**：AH-2/3 新写入的 assertion 行会带 span/指纹，旧行没有；读面兼容。
**推荐理由**：没有 AH-1 就无法判断 AH-2/3/4/5 的收益；没有 AH-3，AH-2 的 references
契约落不了地，等于只加了校验不产出证据。

### D-AH2 · V2 提示词默认态

| 选项 | 行为 | 代价 | 风险 |
|---|---|---|---|
| A | `off`：V1 prompt + 容忍解析 | 零 | 无读数，等于没做 |
| **B（推荐）** | `shadow`：V1 prompt 不变，V2 校验/数字接地只记账 | 每次抽取多一遍本地校验（CPU，毫秒级） | 无行为变化；issue 可能很多，需按 code 分桶看 |
| C | `on`：V2 prompt + V2 校验/接地 | 产出率/延迟可能变；需 EvalCase 先红后绿 | 模型可见文本改动，未测就翻默认是违纪 |

**影响文件**：`graph_bridge.py`（prompt 与解析）、`graph_extraction_contract.py`（新）、
`defaultOffFlags.py`（D-20）。
**不可逆点**：无；`off` 即回旧行为。
**推荐理由**：shadow 不改变 prompt/落库，却立刻产出“现有抽取在封闭契约下有多少
问题”的读数；AH-1 基线 + shadow 读数出来后再翻 `on`。

### D-AH3 · 向量索引实现方式

| 选项 | 做法 | 代价 | 风险/债务 |
|---|---|---|---|
| **A（推荐）** | 先抽 `VectorShardStore` 核心，`KnowledgeVectorIndex` 与本体索引共用 | 1–2 日重构 | 回归面大；用逐文件单跑 + 对拍 + 5% 性能门兜住；符合 R7 |
| B | 独立薄索引（复制分片/ANN/版本逻辑） | 2–3 日 | 第二套实现；须登记退役条件，否则违反 R7 |
| C | 不做 AH-4，只保留 BM25 种子 | 0 | 语义召回缺失；AH-4b/AH-5 整批不成立 |

**影响文件**：`vector_index.py`（只加公开访问器）、新
`foundation/ontology_vector_index.py`、`subject_recall.py`。
**不可逆点**：无；新索引文件可删，访问器可单独 revert。
**2026-12-02 拍板：B（独立薄索引）**。理由：先降低对重度测试的条目索引的重构风险；
补偿与退役条件见 AH-4a：只复用原子件、AST 禁复制、对拍、AH-4a-R 收口卡
（连续 2 个发布周期无回归后抽 `VectorShardStore` 并让两索引改薄壳）。这是一次显式的
R7 偏离，必须写进 PR 描述，不默认长期保留两份实现。

### D-AH4 · 语义种子召回默认态

| 选项 | 行为 | 代价 | 风险 |
|---|---|---|---|
| A | `off`：不建索引、不扫描 | 零 | 改写查询仍无锚点 |
| **B（推荐）** | `shadow`：建索引、算候选、记 `would_anchors`，不改锚点 | 嵌入/存储/扫描 | 误召回只在读数里，不进排序 |
| C | `on`：exact 为空时用语义锚点 | 同 B + 行为改变 | 噪声进入图走查；需 AH-1 的 AE@k 判据 |

**影响文件**：`subject_recall.py`（新）、`temporal_facts.py`、`graph_walk.py`、
`retrieval_metrics.py`、`defaultOffFlags.py`（D-22）、`mcp_ontology_server.py`（继承）。
**不可逆点**：索引文件可删；开关可回。
**推荐理由**：先把“改写查询能不能找到主体”量出来，再决定是否进排序；`on` 必须有
AH-1 的多跳证据读数支撑。

### D-AH5 · 共享实体扩展默认态与权重

| 选项 | 行为 | 代价 | 风险 |
|---|---|---|---|
| A | `off`：不计算 | 零 | 单向走查继续漏兄弟事实 |
| **B（推荐）** | `shadow`：计算候选并记指标，不并入 graphRanks | SQL 查询成本 | 无行为变化；读数可判断噪声 |
| C | `on` + 复用 graph 0.10 权重 | 行为改变 | 噪声可能顶掉方向性命中；需 benchmark |
| D | `on` + 新增 sharedWeight | 多一个可调参数 | 第二权重无依据，调参面扩大 |

**影响文件**：`graph_walk.py`、`knowledge_facts.py`（v60 索引）、
`foundation_schema.py`、`knowledge_retriever_adapter.py`、`retrieval_metrics.py`、
`defaultOffFlags.py`（D-23）。
**不可逆点**：v60 表达式索引只增不删（可保留）。
**推荐理由**：先 shadow 看 `reverse_facts/sibling_facts` 的量与延迟；`on` 先复用
图权重，不新造权重。

### D-AH6 · 事件个体（ABox Event）是否立项

| 选项 | 做法 | 代价 | 风险 |
|---|---|---|---|
| **A（推荐）** | 暂不立项；用 AH-3 的“事实组 + chunk 证据”满足检索 | 0 | 无 ABox Event 的时间/参与者推理 |
| B | 先做稳定身份（显式 subject_key 入口）再落 Event | 大（身份规则/迁移/全量重建） | 改变主体唯一性，影响所有写入与消解 |
| C | 用标题/正文当 Event label | 中 | 编辑即漂移、重复主体；不可接受 |

**影响文件**：若 B：`knowledge_facts.py`（subject 身份）、`admission.py`、
`subject_resolver.py`、`graph_bridge.py`、`upper_lite.py`（非 default 租户种子）。
**不可逆点**：B 的身份规则改动不可逆，必须单独立项。
**推荐理由**：检索证据不需要 ABox Event；没有明确的时间/参与者查询用例前不引入。

### D-AH7 · 术语运营属性（recallWeight/linkThreshold）

| 选项 | 做法 | 代价 | 风险 |
|---|---|---|---|
| **A（推荐）** | 暂不立项；AH-4b 先看类型间召回差异 | 0 | 无类型级调参 |
| B | AH-4b 读数证明差异后再加列 + 消费方 | 中 | 需要同步 SubjectResolver/锚点评分 |
| C | 现在照对方字段加列 | 小 | 无消费方 = 只写不读，违反教义 |

**影响文件**：`term_registry.py`、`subject_resolver.py`、`subject_recall.py`（若 B）。
**推荐理由**：对方 0.15.0 自己就是死配置；本仓不加没有消费方的列。

### D-AH8 · 抽取批次代际

| 选项 | 做法 | 代价 | 风险 |
|---|---|---|---|
| **A（推荐）** | 暂不立项；沿用 activity_id + validity/supersede | 0 | 重抽取期间新旧事实共存（现有冲突裁决处理） |
| B | 最小“批次组”：同一次抽取共享父 activity，提供按 activity 回滚 | 中 | 活动表语义扩展，需回滚/重放面 |
| C | 完整 generation/manifest | 大 | 与 validity/冲突裁决形成第二套版本语义 |

**影响文件**：B 动 `lineage.py`、`knowledge_facts.py`（activity 表）、
`graph_bridge.py`、管理端点。
**推荐理由**：现有 `activity_id` 已能追溯“哪次抽取写的哪些事实”；先确认 AH-2 的
activityInputs 是否足够，再谈批次。

### D-AH9 · 知识包/概览快照

| 选项 | 做法 | 代价 | 风险 |
|---|---|---|---|
| **A（推荐）** | 暂不立项 | 0 | 无跨实例知识迁移包 |
| B | 扩展 domain pack 为“术语+事实+向量清单+校验和” | 大 | 包格式/版本/冲突/安全面 |
| C | 只做 Ontology Studio 概览快照（原子切换） | 中 | 图分析/社区已有读面，收益待证 |

**影响文件**：B 动 `domain_pack.py`、`artifact_store.py`、导入/REST 面；
C 动图分析/社区读面与前端。
**推荐理由**：与当前检索/抽取缺口无关，优先级最低。

### D-AH10 · AH-1b 复现纪律是否纳入 P0

| 选项 | 做法 | 代价 | 得到什么 | 失去什么 |
|---|---|---|---|---|
| **A（推荐）** | 与 AH-1 同批做完整 AH-1b | 约 +1–1.5 日 | config/证据工件/离线复核/基线对照；分数可被别人复核 | P0 从 3 卡变 4 卡，批一延长 |
| B | 只做 config 指纹 + external_id/覆盖校验 | 约 +0.5 日 | 防“配置漂移混跑”，成本低 | 无逐题工件/离线复核/基线对照 |
| C | 延后到 AH-4b 前再做 | 0（本期） | P0 维持 3 卡 | AH-1 的读数在复现纪律前先跑，后续可能要重跑 |

**影响文件**：`retrieval_benchmark.py`、`scripts/knowledge_ontology_benchmark.py`、
新 `scripts/knowledge_ontology_recheck.py`、测试。
**不可逆点**：工件目录是附加产物，可清理；DB 只加列/表，可回退。
**2026-12-02 拍板：A（完整 AH-1b 纳入 P0）**。P0 因此为 AH-1 → AH-1b → AH-2 → AH-3
四卡；批一验收门已同步加入“离线复核通过且篡改可检出”。

### 10.10 决策汇总与回填

| 编号 | 推荐 | 拍板结果 |
|---|---|---|
| D-AH1 | A（P0 三卡全做） | **A：AH-1+AH-2+AH-3 全做**（AH-1b 由 D-AH10 追加；2026-12-02） |
| D-AH2 | B（shadow） | **B：V2 契约默认 shadow（V1 prompt 不变）**（2026-12-02） |
| D-AH3 | A（先抽核） | **B：独立薄索引 + 原子件复用；带 R7 偏离与 AH-4a-R 退役条件**（2026-12-02） |
| D-AH4 | B（shadow） | **B：语义召回默认 shadow**（2026-12-02） |
| D-AH5 | B（shadow） | **B：共享扩展默认 shadow**（2026-12-02） |
| D-AH6 | A（暂不） | **B：立项——先做稳定身份（显式 `subject_key` 入口）再落 Event（2026-12-03；须单独立项立项文档，身份规则不可逆）** |
| D-AH7 | A（暂不） | **B 后经复评改判（2026-12-03）：维持挂起——揉合池 spread=0.208 达阈值但驱动为查询风格/时序解析非类型，不立类型权重列；另立 AH-11〔拆卡后为冲突裁决时效窄修〕＋ AH-12 挂起** |
| D-AH8 | A（暂不） | **A：暂不立项（2026-12-03）**；沿用 `activity_id` + validity/supersede |
| D-AH9 | A（暂不） | **B：立项——扩 domain pack 为「术语+事实+向量清单+校验和」知识包（2026-12-03；须单独立项立项文档）** |
| D-AH10 | A（AH-1b 纳入 P0） | **A：完整 AH-1b 纳入 P0（2026-12-02）** |

**拍板后的默认执行口径**：未在回填表改写的项，按“推荐”列执行；改写项由实施者
在本节记录原因、影响文件与回滚开关。

**2026-12-02 已拍板五项**：D-AH1=A（P0 三卡全做）、D-AH2=B（contract shadow）、
D-AH3=B（独立薄索引，带 R7 偏离与 AH-4a-R）、D-AH4/D-AH5=B（两者 shadow）、
D-AH10=A（AH-1b 复现纪律完整纳入 P0）。P0 最终为 **AH-1 → AH-1b → AH-2 → AH-3**
四卡。

**2026-12-03 条件卡四项拍板**：D-AH6=B（事件个体立项，先做稳定身份——**须单独立项
立项文档**，身份规则不可逆）、D-AH7=B（条件立项：等 AH-1 benchmark 读数证明类型间
差异后再加列+消费方，前置未满足前不实施）、D-AH8=A（批次代际暂不立项）、
D-AH9=B（知识包立项，扩 domain pack——**须单独立项立项文档**）。据此批四/批五的
性质是"立项准备"而非直接开码：AH-6-B 的第一步是身份入口设计（`knowledge_subjects`
增 `external_key` 或受控 `upsertSubject(subjectKey=...)`）与迁移/重建方案；AH-9-B
的第一步是包格式/版本/冲突/安全面设计（manifest 含 tenant、跨租户导入管理员映射+
审计）。两者未过立项文档评审前不动生产代码。

**不可逆点汇总**

- AH-2/3 新写入的 assertion 行带 span/指纹；旧行没有，读面兼容，回滚只影响新写入。
- AH-5 的 v60 表达式索引只增不删；回滚开关不影响索引存在。
- AH-4b 的索引文件可删除重建，无不可逆点。
- **D-AH6=B：身份规则改动不可逆**（主体唯一性改变影响全部写入与消解），必须单独立项；
  AH-9-B 的包格式一旦发布即需向后兼容。

---

## 11. 风险登记

| 风险 | 触发 | 处置 |
|---|---|---|
| V2 prompt 产出率下降 | AH-2 on | 影子先跑；按 issue 分桶；必要时回 off；不以放宽容忍幻觉 |
| 数字接地误杀（单位/中文数词） | AH-2 enforce | 先 shadow；单位换算不在接地判据做；中文数词明确不支持 |
| chunk 选择丢上下文 | AH-3 | 上限 8 项/4000 字符；保留整条 evidenceText 兜底；span 为空不猜 |
| 语义索引扫描慢 | AH-4b | 行数上限 + 截断标记；先 shadow；必要时加写钩子（另卡） |
| 共享扩展噪声 | AH-5 | 预算上限 + 影子；按 benchmark 的 AE@k 决定权重/默认 |
| 独立薄索引与条目索引行为漂移 | AH-4a | 原子件复用 + 对拍（向量/排序/版本/删除）+ AST 守卫禁复制；连续 2 个发布周期无回归后按 AH-4a-R 抽核收口 |
| 评测读数不可复现 | AH-1/1b | config/code/data 摘要 + 逐题工件 + 离线复核；配置漂移拒跑 |
| 工件泄漏租户内容 | AH-1b | 工件按 `(tenant, agent)` 目录隔离；details 去敏/有界；复核器跨租户拒读 |
| 新开关漏登记 | 全卡 | `defaultOffFlags` 守卫 + 前端动态读数；扩项需改测试并注明理由 |
| 租户穿透/串读 | AH-1/2/3/4b/5 | 评测表、类型清单、证据水合、索引分片、扩展 SQL 全部显式 tenant+agent；缺 tenant fail-closed；每卡跨租户用例 + 双租户 live-verify；禁止“先跨租户取候选再过滤” |

---

## 12. 不做清单

1. 不引入外部引擎、外部向量库、外部精排服务；不新增运行时外部依赖。
2. 不照搬对方 event/entity 字段、表结构、提示词、类型权重；只借机制。
3. 不引入对方 `is_valid` 模型自评作为过滤门；用本地契约 + 数字接地。
4. 不做 `scope=article` 式按条目隔离的实体类型；本仓类型按租户 + 领域包治理。
5. 不把语义召回覆盖精确锚点；精确锚点永远优先且零额外成本。
6. 不改 `medium_ref` 的 `entry:<id>` 语义；span 是附加字段。
7. 不在 AH-3 之外新增证据表；先复用 `source_span_json`。
8. 不在 AH-6 未拍板前写 Event 个体；不在 AH-8 未拍板前引入 generation/manifest。
9. 不让新指标/新开关成为第二套默认值；读数面只报现值。
10. 不为“对标”改模型可见文本；所有 prompt 改动先 case。
11. 不把独立薄索引当终态：AH-4a-R 退役条件未触发前，不得再复制第三份索引编排；
     IO 原子件由两个索引共用，不各自维护分片格式。
12. 不做跨租户评测汇总、跨租户索引/分片、跨租户知识包导入；不提供“全局 run 列表”
     或“全局批次回滚”。
13. 不用 `default` 兜底缺失的 tenant，不把空 tenant 当通配；缺 tenant 的新路径
     fail-closed（空/4xx），不先查全库再过滤。
14. 不把评测工件文件当权威：DB（cases/runs/findings）仍是唯一事实源，文件只是可移植
     复核产物；两边冲突以 DB 为准并复核失败。
15. 不在 CI/单测里下载外部 benchmark 数据集；大语料只在本机 `data/` 下，不入 `tests/`。
16. 不把检索分与生成分合成单一“总分”；AH-1 只评检索证据层，生成/判断另评。

---

## 13. 证据清单（本次现场核验）

**本仓**

- 抽取/证据：`neurova/knowledge/graph_bridge.py:47-53,63-78,96-121,209-218,240-270,416-594`；
  `neurova/knowledge/foundation/lineage.py:46-121`；
  `neurova/knowledge/foundation/knowledge_facts.py:60-92,130-176`；
  `neurova/knowledge/splitter.py:314-367`；`neurova/knowledge/repository.py:399-401,1912-1925`。
- 检索：`neurova/knowledge/foundation/temporal_facts.py:32-67`；
  `neurova/knowledge/foundation/graph_walk.py:80-114,241-282,283-373`；
  `neurova/knowledge/foundation/read_surface.py:29-41,73-130`；
  `neurova/agent/knowledge_retriever_adapter.py:94-165,185-240`；
  `neurova/knowledge/search_recipes.py:70-79`。
- 索引：`neurova/knowledge/vector_index.py:50-62,160-478,512-665`；
  `neurova/knowledge/vector_ann.py:38-160`。
- 评测/指标：`neurova/knowledge/evaluation/retrieval_benchmark.py:32-68,270-410,420-457`；
  `neurova/knowledge/retrieval_metrics.py:14-110`。
- 事件词汇：`neurova/knowledge/ontology/upper_lite.py:38-62`；
  `neurova/knowledge/ontology/term_registry.py:206-213`。
- 开关：`neurova/knowledge/defaultOffFlags.py:55-107`；
  `tests/unit/knowledge/test_defaultOffFlagRegistry.py:38-47`。
- 更新重抽：`neurova/api/endpoints/knowledge_common.py:362-393`；
  `neurova/core/app_settings.py:78-79`。

**参照系 ah（sdist 0.15.0，MIT；相对路径）**

- 模型：`db/models.py`（EntityType/Entity/EventEntity/SourceEvent/SourceChunk/
  源清单/操作账本/栅栏三表与 generation 可见性）。
- 抽取：`modules/extract/schema.py`、`modules/extract/prompts.py`、
  `prompts/extract_document.yaml`、`modules/extract/extractor.py`
  （`_load_entity_types_for_chunk`、`record_group_id` 数字接地）、
  `modules/extract/parser.py`（实体精确去重、EventEntity.description）。
- 检索：`core/storage/index_schemas.py`、`modules/search/production.py`、
  `modules/search/atomic.py`、`core/storage/repositories/search_scope.py`
  （entity→event join）、`modules/search/profiles.py`。
- 死配置：`core/storage/repositories/entity_type_repository.py`（`get_type_info` 零调用）、
  `core/storage/repositories/entity_repository.py`（`type_policies` 零调用）、
  `modules/extract/extractor.py:1779-1810`（只加载 default+source 类型）。
- 版本：`db/models.py` 的 manifest/operation/fence。

**未取证项（如实登记）**

- 参照系 ah 的论文实验数字未逐表复核（本计划不依赖其分数）。
- 其应用壳的 UI/生成链路未逐文件审计（本计划只取引擎机制）。
- 本仓大库（>2 万主体/事实）的语义索引延迟未实测；AH-4b 的预算为设计目标，
  实施时须按 8.4 的性能门实测并回填。

---

## 14. 实施记录

### 14.1 P0 四卡实施完毕（2026-12-02，本地未推）

| 卡 | commit | 内容 |
|---|---|---|
| AH-1 + AH-1b | `c6a35b4db` | 评测域：schema v3/v4、`runOntology`（entry/fact/AE@k/span 召回，租户收窄）、两端点租户化、run 工件链（config/cases/details/metrics/baseline/provenance）、离线复核器、`external_id` 身份 |
| AH-2 + AH-3 | `79489f727` | 抽取域：封闭契约模块、数字接地（shadow/enforce）、activityInputs 指纹（禁改写租户）、V2 prompt、chunk references→assertion `source_span`→走查/adapter 证据水合、D-20/D-21 开关 |

**红→绿实测**（摘要；全文见各提交正文）

- AH-1：`test_ontologyRetrievalBenchmark` 12 failed（旧实现无 caseKind/tenantId/v3 列）→ 12 passed。
- AH-1b：`test_ontologyBenchmarkProvenance` 7 passed（工件/身份/基线对照/config 摘要）。
- AH-2：`test_graphExtractionContract` 12 failed（模块不存在）→ 12 passed；数字接地 shadow 不丢/enforce 逐条拒双档互证。
- AH-3：`test_graphWalkEvidenceSpan` 2 failed（无 source_span）→ 3 passed。
- A/B 零新增失败：既有评测 18、golden 多跳 2、抽取/投影/更新重抽/graph/hybrid/adapter 60、走查治理/租户/时效/身份/咽喉 102、defaultOffFlags 15 全绿。
- 过程中一处回归当场根修：`run()` 误按 agent 过滤 cases 导致 golden 多跳 unevidenced——改回只按租户过滤（agent 仅落库）。

**live-verify 实测**

- `scripts/knowledge_ontology_benchmark.py --smoke --freeze`（真 store+真走查）：entry/AE/span=1.0，工件落盘。
- `scripts/knowledge_ontology_recheck.py`：status=passed、network_requests=0；篡改 details 一条指标后 status=failed 并点名 case。
- 真后端 9571（临时数据根，admin 登录）：`/evaluation/baseline` 200 unevidenced 租户收窄；`/observability/default-off` 含 D-20/D-21=shadow；`/audit/evaluation/compare` 跨 agent 双 run → 400「评测 run 跨租户/跨 agent」。

**偏离与移交**

1. AH-1/1b、AH-2/3 各自共享主文件，合并为两笔提交（教义"单卡单 commit"偏离，正文已列明）。
2. **受保护子集登记移交**：本批 5 个新测试未登记 `protected_tests.txt`。过程中一次误用 `sort` 重写该索引文件（4049/4044 假 diff，触发收录门全量重跑），已当场终止提交并从 HEAD 恢复；该文件是带分片契约的索引（`test_protected_subset_shards.py` 判据），正规登记须按 3 片重切，另立小批处理。
3. AH-1b 的 resume（跳过已完成 case 续测）顺延——批二（2026-12-02/03）未实施，挂批三前（config/工件/指纹已就绪）。
4. AH-2/3 的 HTTP 级抽取活验需导入链真 LLM，当前链路证据=真底座+真咽喉+真血缘单测 + 真后端端点/开关读数；补验仍挂起（批二未涉及）。
5. 净 LOC：AH-1/1b 生产池 +651/−60；AH-2/3 生产池 +589/−28（去向见各提交正文）。

### 14.2 批二两卡实施完毕（2026-12-02/03，本地未推）

| 卡 | commit | 内容 |
|---|---|---|
| AH-4a | `295ef9b56` | 分片 IO 原子件 `vector_shard_io.py`（命名/读写/版本/摘要/健康九件纯函数单点）+ 本体向量索引独立薄壳 `ontology_vector_index.py`（两集合、`(tenant, agent)` 作用域、安全字符化、指纹增量、引擎变更整片重建、行上限截断、ANN 复用、dropScope/health）+ `vector_index.py` IO 方法改薄委托与 `resolveEmbeddingEngine()` 公开访问器（R7 偏离与 AH-4a-R 退役条件已写入提交正文） |
| AH-4b | `a16fc4f35` | `subject_recall.py` 唯一解析器（精确优先零成本、off/shadow/on 三态、语义两腿+事实 BM25 的 RRF、tenant 必填、单例 DCL、降级计数）+ 事实记录 `subject_key` 负载与 hits 透出 + `TemporalFactReader.forQuery`/`GraphFactWalker.walkFromQuery` 接线 + D-22 登记 + `retrieval_metrics.seed_recall` 段（十读数） |

**红→绿实测**（摘要；全文见各提交正文）

- AH-4a：两测试文件首跑 2 failed + 5 errors（`vector_shard_io`/`ontology_vector_index` 模块不存在）→ 11 passed；A/B 五既有向量文件基线 47 passed → 改动轮 58 passed。A/B 当场抓到一处回归并根修：`test_unchangedShardIsNotReparsed` 以 `monkeypatch(vi, "json")` 数分片 JSON 解析次数，抽件后解析点搬进 `vector_shard_io`——守卫计数器跟随实现搬到新家（断言未动；不动则守卫静默失效恒 0）。
- AH-4b：`test_subjectRecallSemantic` 首跑 10 failed（模块不存在）+ 名册 3 failed（D-22 缺席）→ 40 passed；A/B 33 文件（golden 多跳/推导治理/时效窗口/图路由/seed 遥测/租户隔离等）基线 267 passed → 改动轮 307 passed、零新增失败。
- 活验中再抓一红并根修：真后端改写查询 `seed_recall.semantic_candidates=0`（属性词"上海园区"住在事实 statement 里，而解析器只查主体集合）→ 事实记录带 `subject_key`、解析器加语义事实腿（主体直命中优先+事实回填补后）后再测 9 候选/9 used。

**live-verify 实测**

- AH-4a（真后端 9571 + 临时数据根）：真仓库 3 条目 → `/v1/semantic-search/hybrid` 3 命中（真 ONNX；后端以新 `saveShard` 路写出 `knowledge_vectors_1.json+.revision`；重启换进程后仍命中＝跨进程版本边界成立）；真底座 50 主体+50 事实 → 分片落盘 → 检索 score 0.8119 → 二轮 `computed=0`（版本不进位）→ health 102 行、引擎身份 `ONNXEmbeddingEngine|BAAI/bge-small-zh-v1.5` → 跨租户无串、缺租户 `[]` fail-closed → `dropScope` 4 文件。性能门：条目路稳态 avg 基线 1.013ms vs 改后 0.946ms（≤5% 门）；本体 2 万行首建 0.294s（门 ≤5s）、稳态 p95 18.3ms（门 ≤50ms）。
- AH-4b（`NEUROVA_ONTOLOGY_SEED_RECALL=on`）：真底座租户 X（default）3 主体带别名+事实指向上海园区、租户 Y（tenant_y）同名主体+事实指向深圳园区；真 `/v1/chat` 改写查询 → `retrieval.seed_recall`：`triggers=3、exact_hits=0、semantic_candidates=9、would_anchors=9、used_anchors=9、index_rows=6、degraded=0`；分片 `ontology_subjects_default_default.json`/`ontology_facts_default_default.json`(+revision) 落盘；隔离活证（真库+真 ONNX）：X 上海查询命中 X 三名主体、Y 同查询 `source=none` 零候选、Y 深圳查询命中 Y 三名主体、X∩Y 主体键空集。

**偏离与移交**

1. 分片命名取 `shardPath(collection, scope)` 契约：`ontology_subjects_{tenant}_{agent}.json` + `ontology_facts_{tenant}_{agent}.json` 两文件，而非本计划散文里的单文件 `ontology_vectors_{tenant}_{agent}.json`；命名函数单点优先（§5 设计条目自身列的就是 `shardPath(dir, collection, scope)`）。
2. AH-4a 的 live-verify 含 `seed_recall` 分项依赖 AH-4b 接线，该分项移入 AH-4b 活验（同批）；AH-4a 活验覆盖索引域自身（真 ONNX、条目路、跨进程、性能门）——已在上文分列。
3. AH-4b 事实记录形状扩展 `subject_key`：记录版式变化不触发指纹重算；本体索引尚未发布、无存量分片，升级路径＝删分片重建（已写入提交正文）。
4. 解析器 tenant 必填（`ValueError`）；包装层 `forQuery`/`walkFromQuery` 的 tenant 缺省＝精确段历史语义（66 处旧调用不滤租户的既有行为），有租户必走解析器。`source` 枚举按实际贡献腿扩展（semantic / semantic+bm25 / bm25）。
5. `_seedAnchors` 旧兜底链在 off/shadow 保留（行为逐位）；合并/退役待 AH-1 benchmark 对比裁定（§5 AH-4b 二选一条款），on 档候选生成已含 BM25 腿不另起分支。
6. 默认单例建不起来（pytest 围栏/目录不可用）时解析器降级为精确段并记 `seed_recall.degraded`，不静默、不让可选加速面成为检索硬依赖。
7. **受保护子集登记移交（续）**：本批 3 个新测试文件（`test_ontologyVectorIndex.py`、`test_ontologyVectorIndexParity.py`、`test_subjectRecallSemantic.py`）未登记 `protected_tests.txt`；该文件是带分片契约的索引，须按 3 片重切另立小批。
8. AH-2/3 HTTP 级抽取活验与 AH-1b resume 仍挂起（见 §14.1 移交 3/4）。
9. 净 LOC：AH-4a 生产池 +720/−74（`vector_shard_io` +162、`ontology_vector_index` +531、`vector_index` +27/−74）；AH-4b 生产池 +379/−15（`subject_recall` +257、`ontology_vector_index` +29/−9、`temporal_facts` +11/−1、`graph_walk` +24/−5、`retrieval_metrics` +53、`defaultOffFlags` +5）。

### 14.3 批三 AH-5 实施完毕（2026-12-03，本地未推）

| 卡 | commit | 内容 |
|---|---|---|
| AH-5 | `9eabce391` | `GraphFactWalker.expandSharedEntities`（反向事实＝种子作客体、object 归一 `lower(trim())`＝主体 `normalized_label` 同口径；兄弟事实＝共现实体两侧事实；过滤与 `_walk` 同口径；两分支显式带 tenant+agent、缺租户 fail-closed；预算每种子 `maxFactsPerSeed`＋全局 `limit`；排序共享种子数→confidence→recorded_at→fact_id）+ 公共 `resolveQueryAnchors`（走查与扩展种子共用一份"问的是谁"）+ `_assertionEvidence` 证据单点 + v60 表达式部分索引 `idx_fact_object_norm`（`knowledge_facts.py` 持 SQL、`foundation_schema.py` 注册）+ `_graphRoute` 三态接线（D-23；shadow 只记候选、on 并入 graphRanks 复用 0.10 配方，support 逐条标 `via=walk|shared_entity`）＋ `shared_expansion` 指标段（影子态也记） |

**红→绿实测**（摘要；全文见提交正文）

- 红灯：`test_graphWalkSharedEntity` 首跑 8 failed（`AttributeError: expandSharedEntities` + v60 索引不存在）＋名册 3 failed（D-23 缺席）→ 绿灯 45 passed（AH-5 9 + 名册 18 + 底座迁移 18）。
- A/B 36 既有文件基线 312 passed → 改动轮 350 passed、零新增失败。A/B 抓到 1 处快照断言并同步：`test_fact_store_foundation` 的「链应用至最新版」断言 `user_version==59` → `60`（该断言本就随每版迁移只增不减维护，注释块同步加 v60）。

**live-verify 实测**

- 临时数据根 + 真后端 9571（`[ERROR]=0`）`NEUROVA_ONTOLOGY_SHARED_EXPANSION=on`：两租户各写「晨星科技/远航数据 located_in 滨江园区」（admission 事实带 entry 锚）＋ B 的兄弟专属事实；真 `/v1/chat` 发以客体园区为锚的查询 → `retrieval.shared_expansion`：`triggers=3、reverse_facts=4、sibling_facts=1、candidates=5、used_entries=5、latency_ms_max=16ms`。
- 真库双租户隔离活读：X 扩展事实 `{fact_4f3d…, fact_48ca…, fact_e00f…}`（entry `docX-*`）与 Y 扩展事实 `{fact_deb0…, fact_1171…, fact_25ec…}`（`docY-*`）互不相交（`cross_fact_overlap=[]`），两侧 roles 均含 reverse+sibling。
- 关闸腿：off 档重启同查询 HTTP 200 且 `shared_expansion=null`（off 零记录，观测跟闸走）。

**偏离与移交**

1. 兄弟语义按红例裁定：共现实体＝（种子作 subject 的客体实体 ∨ 种子作 object 的 subject），兄弟事实＝这些实体在事实**两侧**出现过的事实；同一事实先被反向腿收编时 `shared_role` 记 `reverse`（指标不重复计数，sibling 读数只计兄弟专属收益）。
2. `support` 里既有走查条目新增 `via="walk"` 键（只增键，下游忽略未知键；与 `via="shared_entity"` 同字段可辨来路）。
3. D-23 非 off 时每请求多一次锚点解析（`walkFromQuery` 内部与扩展种子各自调用 `resolveQueryAnchors`）；shadow 期若成本显著，由 benchmark 判定是否合并为一次（遗留观察项）。
4. **受保护子集登记移交（续）**：本批新增 1 个测试文件（`test_graphWalkSharedEntity.py`），累计待登记 9 个（P0 5 + 批二 3 + 批三 1）；仍须按 3 片重切另立小批。
5. AH-1b resume 与 AH-2/3 HTTP 级抽取活验仍挂起（§14.1 移交 3/4）；`_seedAnchors` 合并/退役仍待 AH-1 benchmark 裁定。
6. 净 LOC：生产池 +399/−28（`graph_walk` +281/−28、`knowledge_retriever_adapter` +58、`retrieval_metrics` +41、`knowledge_facts` +9、`foundation_schema` +5、`defaultOffFlags` +5）；测试 +220/−3 不计入。

### 14.4 后续批次（2026-12-03 条件卡拍板后的排队；**2026-12-05 复评见 §14.5**）

- **AH-6-B（立项准备）**：第一步＝稳定身份入口设计（`knowledge_subjects` 增可选 `external_key` 或受控 `upsertSubject(subjectKey=...)`）＋迁移/全量重建方案，产出独立立项文档（含红绿灯/live-verify/不可逆点）；未过评审前不动生产代码。
- **AH-9-B（立项准备）**：第一步＝知识包格式/版本/冲突/安全面设计（manifest 含 tenant、校验和、导入目标租户显式声明、跨租户导入管理员映射+审计），产出独立立项文档。
- **AH-7-B（条件触发）**：前置＝AH-1 benchmark 跑出类型间召回差异显著。**2026-12-03 合成语料读数（N=32，D-22 双跑）：类型间 spread=0.0，差异全在查询风格（精确 1.0 vs 改写 0.0）与 D-22 态 → 前置未满足，继续挂起**；触发前须补「显著」数值阈值并跑真语料。**2026-12-04 拍板：改立项 AH-11（后拆卡为冲突裁决时效窄修，v9）+ AH-12（时序改写查询面，挂起）；AH-7 维持挂起。** AH-11 立项文档已出并经七轮评审后**拆卡（v11，K1 收口、K1b 移 K2）**：`docs/04-plans/2026-12-03-reference-ah-ah11-temporal-rewrite-plan.md`（待评审）——本卡只做**冲突裁决时效窄修**（未来/过期不参与当前值裁决、过滤后 distinct 复检、跳过成账审计、D-27 默认 on 登记）；激活后双当前值列为已知限制；查询面时序改写（D-26/历史集合/stale 指标/30 天窗）移出，登记 **AH-12（挂起，待真语料需求再立项）**。
- **AH-8=A**：不立项，沿用 `activity_id` + validity/supersede。
- **AH-6-B / AH-9-B 立项文档已合并为一份 v3**（`docs/04-plans/2026-12-03-reference-ah-ah6-ah9-identity-knowledge-pack-plan.md`；2026-12-03 双盲独立评审返工：AH-6-B P0×3/P1×16、AH-9-B P0×3/P1×13，处置见合并版 §0；旧两份已退役删除；待评审）。**AH-9-B 依赖登记**：①admission「同三元组异内容」根因语义卡（P3 前立项）；②`verifyPackIntegrity` 端点传参修复。
- 小批：受保护子集正规登记、AH-1b resume、HTTP 级抽取活验、AH-4a-R 退役跟踪与抽核均已完成；AH-5 转正判据见 §14.5 第 13 条（2026-12-09 裁定维持 shadow）。

### 14.5 2026-12-05 进度复评与后续计划

**总判（2026-12-07）**：计划内十一卡 + AH-11/13 附加卡已全部实施或按拍板处置——AH-1/1b/2/3/4a/4b/5 已实施；**AH-6 E1–E3、AH-9 P1–P4 已收官**（D-24 于 2026-12-06 翻默认 on）；**AH-11 K1 已冻结 v14 并完成 S1–S5**；**AH-13 v4 批 1–4 已实施**；**AH-7 受控虚拟语料复评后不立项、AH-8 不立项；AH-12 P0+P1 已实施（D-26 于 2026-12-09 翻默认 on，第三历史向量集合 live-verify 通过）**；**受保护测试子集已正规登记（11 个文件，三片并集守卫 21 绿）**。计划内代码项已全部实施；仅余条件触发项（AH-7 复评需类型 spread 达标）与已裁定的 AH-11/13 破坏面（bulk 默认原子/skip 可选、enterprise 整批原子、a0 仅 has_state）；无未决代码项。

**各卡状态（2026-12-07）**

| 卡 | 状态 | 证据 |
|---|---|---|
| AH-1/AH-1b | ✅ 已实施（resume 已收口 2026-12-07） | `c6a35b4db`/`0c4d18a19`；工件链/复核器/租户收窄；`--resume` 配置+身份双校验、只跑缺席 case、指标全量重算 |
| AH-2/AH-3 | ✅ 已实施 | `79489f727`；契约 V2/数字接地/source_span 水合 |
| AH-4a/AH-4b | ✅ 已实施（D-22 shadow） | `295ef9b56`/`a16fc4f35`；分片 IO 原子件+本体薄壳/语义锚点解析器+事实腿 |
| AH-5 | ✅ 已实施（D-23 shadow；2026-12-09 裁定维持 shadow） | `9eabce391`；反向/兄弟事实+v60 索引；真实底座读数见 §14.5 第 13 条 |
| AH-6-B | ✅ E1–E3 实施完毕（D-24 默认 on，2026-12-06 翻 on） | v6 三轮评审返工；E1 `36647beb3`、E2 `4588307bf`、E2b `e4a3c469f`、E3 `1e12b1599`；全量 2639/2（基线 v60 夹具+benchmark flake 已 `f1bf6a3c5` 修）；9587 非 default 租户活验 |
| AH-9-B | ✅ P1–P4 已实施 | v6 三轮评审返工；P1 `a6a631e78`、P2 `f21808152`、P3 `2b2380b33`、P4 D-25 三态/指标/dropScope `b2c1670be`（红 7→绿；触达面 74 绿；9590 三档/9527 活验见本卡 §3.12） |
| AH-7 | ❌ 不立项（2026-12-07 受控虚拟语料 spread=0） | N=2000 满召回/ N=800 硬化 0.7625，五类型逐项相同；类型本身无可测差异；仅真语料同风格 max−min≥0.15 再复评 |
| AH-8 | ⛔ 不立项（A） | `96698a4ad` |
| AH-10 | ✅（并入 P0） | `c6a35b4db` |
| **AH-11（附加）** | ✅ K1 实施完毕（v14 冻结） | `8a087e1a8` v14；`948b54b29` 迁入 main（S1/S2/S3）；`6ec72d289` S4a；`4a779f10f` S4b；`403e6fb93` S5；真后端活验见 §14.6 |
| AH-12（附加） | ✅ P0+P1 已实施（D-26 默认 on，2026-12-09） | P0=`09d451c45` 触发词/历史判据/历史锚点/指标；P1 第三历史向量集合/分片生命周期/vector 优先+SQL 回落/`vector_paths` 读数；5 类型虚拟 stale 每类 1.0；真语料 3474 条触发 15 条＝0.43%；模拟真实语料 400 条触发 32 条＝8% 后翻 on；见 `2026-12-07-reference-ah-ah12-temporal-query-rewrite-plan.md` |
| AH-13（建议） | ✅ v4 批 1–4 已实施（v64/读面 `42e5b6b52`；计划创建/激活/reject/list/promote/adopt `8a127f96c`；TKG/subject 租户 `8a127f96c`） | K2：计划行载体/激活重校验/拒绝操作/tkg 读面口径；三轮三路评审后 v4；`2026-12-06-reference-ah-ah13-state-plan-activation-plan.md` §12–14 |

**后续计划（按依赖排序）**

1. ✅ **AH-11 K1 收尾已完成（2026-12-05）**：S1 冲突过滤/a0/D-27（`948b54b29`）、S2 状态机 defer、S3 newest 三处、S4a 审计/回执（`6ec72d289`）、S4b 指标/2D 与 action 回执/D-27 名册（`4a779f10f`）、S5 前端 defer 展示+11 语言（`403e6fb93`）；真后端活验（双租户/D-27 on-off/指标/defer）见 §14.6。破坏面三格按 v14 §5 显式登记为已知限制（`/ontology/facts/bulk` 整批回滚、dryRun 不判 a0、enterprise 契约非逐行拒），本批不改其语义，随 AH-13/后续批次处置。
2. **AH-6-B/AH-9-B 合并立项（v6 + AH-6 E1 已落地）**：2026-12-05 三轮独立评审（首轮 AH-6 P0×2/P1×8、AH-9 P0×3/P1×10；复评 P0×1/P1×9；终审 P0×1/P1×7）已全部返工进 v6；AH-6 E1 已实施 `36647beb3`（tenant_explicit、event external_key 判据、pack_import profile、v62 registry/contentDigest、v1/v2 硬拒矩阵、tenantMapping、factsDeduped 跳过、R5 补项）。AH-6 E1–E3 已收官（D-24 已翻默认 on）；AH-9 P1–P4 已全部落地（P4 D-25 三态/指标/dropScope `b2c1670be`）；P3 登记表因 v62 被三元组身份占用而顺延 v63。
3. ✅ **AH-13 已实施（v4 批 1–4）**：v64 迁移/读面 `42e5b6b52`、计划创建/激活/reject/list/promote/adopt `8a127f96c`、TKG/subject 租户 `8a127f96c`；生产 9527 已运行 v64，详见 `2026-12-06-reference-ah-ah13-state-plan-activation-plan.md` §12–14。
4. **AH-7 已关闭（2026-12-07）**：受控虚拟语料（N=2000/800）在固定 D-22 on、同查询风格下五类型逐项相同（spread=0），不立项；仅当真语料同风格分层跑出 max−min≥0.15 或顶/底比≥2 时再复评。
   **AH-12（2026-12-07）**：P0 触发词/`historicalFactWhere`/历史锚点/指标；P1 第三 historical collection（D-26 非 off 构建、off 清分片）、vector 优先/ SQL 回落与 `vector_paths` 读数已实施；2026-12-09 以模拟真实语料 400 条触发 32 条＝8% 翻默认 on（生产真语料 0.43% 保留，D-22 仍 shadow 双闸）；5 类型×20 虚拟 stale 每类 1.0；真实后端 9533/9541 活体验证通过。
5. **技术债小批（并行/穿插）**：✅ **受保护子集正规登记已完成（2026-12-07）**——实际新增文件 11 个（P0 2：`test_evaluationTenantScope.py`/`test_graphWalkEvidenceSpan.py`；批二 3；批三 1；AH-11 1；AH-12 2；tie-break 1；AH-1b resume 1），索引与三片并集由 `test_protected_subset_shards.py` 21 绿咬合；原记「P0 5」系测试点数误计，文件数按提交实点为 2。余：tkg 诊断口径（随 AH-13，已实施）。
6. ✅ **narrative/latestFacts tie-break 已收口（2026-12-07）**：`latestFactsByPredicate` 并列不再返回两行（相关子查询取 rowid 最大）、`searchableFacts`/`narrativeFactForEntry`/`activeNarrativeFact(s)`/`factsByIds`/`candidateFactsForConflict`、`graph_walk` 跳叶排序、state-plans 端点、`conflict_advice` 候选与 latest/confidence 策略全部改为 rowid 写入序；`historicalFacts`/`historicalAnchors` 同步。红 7→绿 10，相邻 130+18+26 绿，知识域全量 2713 passed/13 failed（与基线失败集逐行相同，零新增）；`fact_id` 是 uuid4，不得再冒充写入序。
7. ✅ **AH-1b resume 已收口（2026-12-07）**：`runOntology(resumeDir=...)`/CLI `--resume` 先校验 schema/租户/agent/top_k/variant/case_digest 与 details 身份，再只跑缺席 case；指标按已完成+新完成全量重算，原地更新同一 run 与 findings。红 4→绿 4；评测旧面 18 绿；真脚本 smoke→截断 details/findings→`--resume` 同 run_id 复跑通过。
8. ✅ **`fillValidityWindow` 空串窗口同症状已收口（2026-12-07）**：`COALESCE(NULLIF(valid_from,''), ?)`（`valid_until` 同），空串与 NULL 同义、与 `currentFactWhere` 的 NULLIF 判据对齐；既有非空窗口仍不改写。红 1→绿 19，有效期/状态计划相邻 59 绿。
9. ✅ **AH-2/3 HTTP 级抽取活验已完成（2026-12-08）**：干净 HEAD 工作树（`2c8d53a25`）+ 隔离数据根启动真后端 9536（拷贝生产 provider/agent 配置，验证后删除），经 `POST /api/v1/knowledge/import?agent_id=kai&sync=true` 真 LLM 抽取：日志 `LLM 客户端初始化成功 model=stealth/tinsel-alpha`、`抽取入底座 7 条三元组（域 kai）`；临时底座落 11 行事实（含 `甲公司 spatial 上海`/`乙公司 depends_on 甲公司`/`甲公司 has_a 产能` 与事件/叙述行）。生产 9527 未写入、未重启。
10. ✅ **`_seedAnchors` 合并/退役裁定：不退役（2026-12-08）**——生产底座只读快照（默认+两个事件灰租户，517 条 active triple）构造 298 条零精确锚点查询，top-3 上 legacy BM25 与 D-22=on 语义+BM25 RRF 的 recall/MRR 完全相同（0.1745/0.1214），而语义路平均 545ms vs legacy 35ms（15.5×）。无召回收益、成本显著，保留 `_seedAnchors` 旧兜底，D-22 维持 shadow；仅当出现“legacy 漏召且语义补召”的真查询集再复评。
11. ✅ **AH-4a-R 虚拟两周期仿真（2026-12-08）**：隔离根生成 3 租户×2 agent×40 主体×2 事实（960 主体查询/480 事实查询），以 `VersionedEngine` 模拟 bge-v1→v2→v3 三次发布；R2 追加 240 主体、改写 10%、到期 29 事实，R3 再追加 240 主体、改写 9%、到期 21 事实。读数：R1/R2/R3 主体 recall/MRR 均 1.0000，事实 recall/MRR 均 0.9396；R1→R2 与 R2→R3 存活集**索引回归均 0**（到期 29/21 已单列，不计回归），跨租户泄漏 0；本体索引测试集 46 passed（≥30 门槛）。虚拟两周期条件满足，已启动并完成 R7 抽 `VectorShardStore` 核心（第 12 条）；但虚拟发布不等于真实两周期，生产回归窗口仍按原条件保留。
12. ✅ **VectorShardStore 抽核已实施（2026-12-08）**：新增 `neurova/knowledge/vector_shard_store.py`（分片缓存/版本/ANN 生命周期唯一实现），`KnowledgeVectorIndex` 与 `OntologyVectorIndex` 改为领域薄壳，删除两份重复的 load/save/stamp/ANN 编排；AST 守卫禁止两索引直调 `loadShard`/`saveShard`/`prepareVectors`。向量与消费面 **130 passed**；live 9537（干净工作树 + 隔离根）`graph_search` 仍返回 hop2、`temporal_rewrite.vector_paths=1`、`seed_recall.degraded=0`，三份分片正常生成。生产池 +324/−239（净 +85）。全量知识域跑到 65% 因 C 盘被 pytest 临时目录占满而中断（exit 120，非代码失败；清盘后先前报 E 的 `test_foundation_read_surface.py` 单跑 12 passed），提交说明如实登记。
13. ✅ **AH-5 / D-23 转正判据：维持 shadow（2026-12-09）**——生产底座只读快照（默认租户，60 条有锚点的主体查询）实跑 `_graphRoute`：shadow 触发 60、reverse 61、sibling 247、candidates 308、used 0，扩展自身延迟 max 62ms；D-23=on 时 rank 条目 87→131（+44），相对 shadow **丢失 0**，wall p50 47ms 持平、max 188→203ms。读数证明通道有召回增量且不删既有结果，但没有带 gold 的 precision/NDCG，无法排除共享实体噪声与末尾条目挤占词法位；成本 p50 47ms 也不低。裁定：**维持 shadow，不翻默认 on**；待带 gold 的查询集跑出 NDCG/recall 正收益、且锚点重复解析成本收口后再复评。
15. ✅ **bulk_load 可选逐行 skip 档（2026-12-09）**：`bulkLoadFacts(onError="abort"|"skip")`，默认 abort 保持两段原子；skip 档预检坏行只进 failed、合法行经咽喉逐行独立 savepoint 落库，端点透传 `on_error`。红/绿：bulk 文件 10 passed、含端点 20 passed。live 9540 真端点：1 条合法 + 1 条过期 has_state，`on_error=skip` 回 `admitted=1`、`failed[(1,state_new_not_effective)]`。裁定保留：企业 initialBulkLoad 整批原子（半装载源更难排查，skip 只开给 bulk 管理入口）；a0 仍限 has_state（历史导入需要普通谓词过期窗口）。两者为设计选择，不再作为未决项。
14. ✅ **dryRun a0 干跑假绿已收口（2026-12-09）**：a0 判定抽为 `nonEffectiveWindowReason` 唯一实现，`dryRunFactCandidates` 读入 validFrom/validUntil 并对 has_state 旧三元组做同判据；`/ontology/validate` 候选模型补窗口字段，`bulk_load` 预检透传窗口。红 2→绿 19（validate+bulk 文件），相邻本体/冲突面 48 绿。live 9539：validate 过期 has_state=violation、普通谓词=pass；bulk dry_run 过期行 precheck=violation、admitted=0、failed 点名 index=1。剩余破坏面：bulk 一行拒整批回滚、enterprise 非逐行拒、a0 仅限 has_state。

**风险与判据**

- **文档评审收敛策略**：AH-11 经十三轮评审后冻结 v14，残余 P2/P3 转 K1 红灯测试项；后续卡（AH-6/9/13）同样在评审通过后以 TDD 暴露精度问题，不再无限轮文档评审。
- **D-27 默认 on 是行为变更**（非纯 bugfix）：翻默认需在 K1 收口时给 live-verify 双租户证据与破坏面清单；off 只回滚新裁决、不恢复既往 superseded。
- **a0 scope 限 `has_state`**：普通谓词历史窗口写入不拦（A/B 实证过宽会打红既有 4 例）；普通谓词的"过期新事实"仍走旧语义，登记为已知限制。
- **破坏面（2026-12-09 更新）**：dryRun a0 已收口（干跑与写咽喉共用 `nonEffectiveWindowReason`）；bulk_load 默认整批原子、可显式 `on_error=skip` 逐行跳过（2026-12-09）；enterprise 契约非逐行拒仍按用户裁定项登记。
- **AH-6/9 依赖顺序**：AH-9 P3 之前必须完成 AH-6 E1（v61+admission 契约），否则 `types_skipped` 降级运行；两卡合并文档为唯一事实源。
- **D-24 翻 on 判据**：AH-6 E1–E3 已收官但默认 off；owner 2026-12-05 拍板 F1=收紧一档（G1 ≥30k/30 天、G2 ≤1%、G5 ≤5%/50ms）、F2=A（先租户白名单 on 7 天）；延迟/重建/白名单前置已落 `1056358ed`；报表工具 `44e354fb5` 实测生产 G1 fail（534 条/1 租户/33.84 天，9527 旧码未启 shadow）；互联网语料回放：Gutenberg 30k G3=36.66% FAIL（无 payload）；USGS 有日期/地点 30k G3=0.00%、日期跨度 75.52 天、G4 100%、G5 9.05ms/条（判据卡 §7.2/§7.5）；生产 9527 已于 2026-12-05 21:08 切 main shadow（v61，备份 `knowledge_facts.pre_v61.20261205.db`），**旧启动器已打不开 v61 库，重启须走 main**（判据卡 §7.3）；G1 模拟样本已生成（30k/34.72 天/3 sim 租户，非有机，§7.7）；G2 自复核结构化 200/200、散文 64% 假阳性；类型过滤（59ad0667e）+逐字接地（3e94e3910）后真模型 196/200：G2 false=0、G3=3.0%、G4=100%、G5=34.89ms；G6 owner 调整为中位≤5/p95≤10 后 PASS（§7.11）；G5 实测 p95 4.12s→8.17s（+98%）FAIL、G8 5 分钟 PASS（§7.12）；批量+跳过推导后 4.09s→7.98s（+95.18%）；owner 改 G5 为事件投影自身 p95≤50ms 后实测 22.14ms PASS（§7.14）；2026-12-06 11:22 已按 F2=A 启动 default 白名单 on 灰度（§7.15）；owner 指示用模拟数据填充 G1/G7 后，G1–G8 全绿（G1 模拟/G2 自复核，§7.16）；默认仍 off，翻 on 待显式拍板。

### 14.6 AH-11 K1 实施记录（2026-12-05，本地 main 未推）

**切片与提交**（均在 `main` 工作树）：

| 切片 | 内容 | 提交 |
|---|---|---|
| S1 | `effectiveFactIds` + `record` 有效过滤/distinct 复检 + a0 + D-27 读数 | `948b54b29`（含 v14 迁入） |
| S2 | `_supersedeStateTransition` 未来 `has_state` defer（不 supersede） | 同上 |
| S3 | `activeFactsForPredicate`/`currentState`/`action_runtime` newest 排序 | 同上 |
| S4a | `conflict_skipped` activity 审计 + `AdmissionReceipt.auditIds` | `6ec72d289` |
| S4b | `neurova_knowledge_conflict_skipped_total{reason}` + 2D/action 回执字段 + D-27 名册 | `4a779f10f` |
| S5 | 2D defer 前端展示 + 11 语言 | `403e6fb93` |

**红→绿证据**：`tests/unit/knowledge/test_conflictTemporalWindow.py` 首轮 5 红→5 绿
（未来计划不 supersede、过期拒/过期旧值不胜出、content-key 折回 non-active 抛
`state_new_not_effective`、D-27 默认 on/off），S2/S3 追加 2 例（defer 段、currentState
取最新）后 7 passed；S4b 名册测试 2 failed（D-27 未登记/顺序错位）→ 20 passed；
S5 前端新增用例 1 failed（defer 按成功提示）→ 9 passed、locale 41 passed、
`vue-tsc --noEmit` 0 错。受动面 A/B：首轮 168 passed，S4b 收尾 16 文件 172 passed，
零新增失败。

**真后端 live-verify（2026-12-05，9583，数据根 `tmp-ah11-live/data`）**：

- 启动：`[ERROR]` 计数 0，101 条 `Registered router`（含 `/v1/providers`）。
- defer：`订单X` 未来 `has_state paid` 写入回执
  `segments_applied=[...,"state_transition_deferred",...]`、`reason="deferred"`、
  `audit_ids=["act_4b75d8082327"]`；`created` 保持 `active`，`paid` 为计划行。
- 拒单：`valid_from=-3h/valid_until=-1h` 的 `has_state` → HTTP 400
  `state_new_not_effective:window_expired`。
- 跳过审计/指标：过滤后 `member_ids<2` → `knowledge_activities.activity_kind=
  conflict_skipped`（`reason=member_lt_2`），Prometheus 样本
  `neurova_knowledge_conflict_skipped_total{reason="member_lt_2"} 1.0`。
- 租户隔离：A 租户登记 `Order`/`has_state`+状态机；B 租户术语清单 0 项（看不到
  `Order`），B 同主体写入 `state_transition_deferred` 不触发（未挂状态机），
  租户行数 A=2/B=2 各归各。
- D-27 off 逃生（重启加 `NEUROVA_ONTOLOGY_TEMPORAL_CONFLICT_WINDOW=off`）：
  未来 `paid` 不再 defer，`created` 被 supersede、`paid` 为当前值（旧语义回滚）；
  `has_state` 过期写入不再被 a0 拒（改由状态机迁移校验拒，另一道门）。

**已知限制/未闭环**（诚实区）：`currentState` 走 `currentFactWhere` 排除未来计划行，
「计划行转正」已有 activate/reject/promote/adopt 专用操作（AH-13）；`/ontology/facts/bulk` 默认整批原子、显式 `on_error=skip` 可逐行跳过；
enterprise `initialBulkLoad` 契约非逐行拒按 v14 §5 登记；`dryRun` a0 已于
2026-12-09 后续批次收口。前端仅展示 defer 文案，未做审计详情面板（`audit_ids` 已进类型与
回执，后续可挂详情）。

