# Neurova 文档单一事实源（Documentation Single Source of Truth）

> 本文件是 Neurova 文档体系的**唯一权威入口**。所有文档的阅读顺序、归属领域、权威版本都以此为准。
> 新增或移动任何文档前，必须先更新本索引。

## 0. 阅读顺序（新人必读）

1. **[`docs/CONTEXT.md`](CONTEXT.md)** —— 项目总览、核心架构、ChatPipeline、记忆温度系统（最高权威，先于本目录）
2. **[`/AGENTS.md`](../AGENTS.md)** —— 开发者快速上手与关键约定（纪律唯一事实源）
3. **[本索引](INDEX.md)** —— 按领域定位详细文档
4. 进入具体领域后，只读该领域的 **[权威]** 文档，历史/对比类仅作参考

## 1. 文档归属领域与权威文档

每个领域只保留 **一个 [权威]** 文档作为事实源，其余为参考或历史归档。

| 领域 | 权威文档 | 说明 |
|------|----------|------|
| 整体架构 | [`docs/CONTEXT.md`](CONTEXT.md) + [`docs/INDEX.md`](INDEX.md) | 系统级事实源 |
| **架构模型（可视化）** | `docs/architecture-model/`（本地资料，未随仓库跟踪） | **证据接地的 C4/DOT 文本源与风险图，`CONTEXT.md` 的图文配套层**；图中每条结论带 `文件:行号`，与 CONTEXT.md 冲突时以本目录的实测证据提 issue 回修 CONTEXT.md |
| 架构决策(ADR) | `docs/01-architecture/adr/` | 已编号的决策记录，不可覆盖 |
| API 规范 | [`docs/02-api/`](02-api/) + [`API_REFERENCE.md`](02-api/API_REFERENCE.md) | 接口事实源；端点读数由生成器写入，不再手抄 |
| 记忆系统 | [`docs/01-architecture/02-memory-system.md`](01-architecture/02-memory-system.md)（架构）＋ [`docs/01-architecture/memory/retrieval-spine.md`](01-architecture/memory/retrieval-spine.md)（检索脊柱）＋ `docs/01-architecture/memory/`（专题与计划） | 记忆层事实源；两份 [权威] 各管一层，计划文档不是架构事实源 |
| 认知架构 | `docs/01-architecture/NEUROVA_CogArch_2.0.md` | **2026-05-12 设计快照（沿革）**；§8.2 状态列不可作事实源（D9，台账 §6-362）；**现行组件状态见 [`cognitive-component-table.md`](01-architecture/cognitive-component-table.md)（机器生成）** |
| 开发进度 | `docs/09-dev-progress/`（本地资料，未随仓库跟踪） | 迭代记录（历史） |
| Bug 修复史 | `docs/06-bugfix/`（本地资料，未随仓库跟踪） | 变更日志（历史，归档用） |
| 配置 | `docs/10-configuration/`（本地资料，未随仓库跟踪） | 部署/配置事实源 |
| 国际化 | `docs/03-user-guide/i18n/` | 多语言事实源 |
| 产品/品牌 | `docs/03-user-guide/PRODUCT_GUIDE.md` / `docs/03-user-guide/NEUROVA_BRAND.md` | 对外信息事实源 |
| 鸿蒙端 | `HARMONYOS_*.md` | Mobile/harmony 端事实源 |
| 发布与回滚 | [`docs/operations/release-rollback.md`](operations/release-rollback.md) | 回滚步骤、数据兼容校验与验证命令；发布说明模板 [`docs/operations/release-notes-template.md`](operations/release-notes-template.md)，发布说明目录 [`docs/releases/README.md`](releases/README.md) |

<!-- API-FACTS:BEGIN -->
> **API 读数（生成物）**：端点模块 101 个；OpenAPI 路径 1223 条；HTTP 操作 1430 个（DELETE 88 / GET 652 / PATCH 2 / POST 583 / PUT 105）。
> 事实源：`neurova.api.app.create_app().openapi()`；生成命令：`python scripts/generate_api_inventory.py --write`。
<!-- API-FACTS:END -->

## 2. 文档真实分布（当前计数为生成物；2026-08-23 搬迁前快照仅作历史对照）

<!-- DOCS-FACTS:BEGIN -->
> **文档计数（生成物）**：全仓 Markdown 文档 372 篇，其中 `docs/` 348 篇（`docs/` 根目录 15 篇，子目录 333 篇）。
> 事实源：仓库跟踪的 `*.md` 文件（`git ls-files`）；生成命令：`python scripts/ci/docs_facts_check.py --write`。
<!-- DOCS-FACTS:END -->

> **口径说明（2027-01-02）**：当前文档计数以本节顶部 `DOCS-FACTS` 生成区为准（CI `--check` 拦截漂移）。
> 下面 2.1/2.2 与表格是**搬迁前**的实测快照，正文按当时实况保留；旧目录路径（`docs/dev_progress/`、`docs/memory/`、`docs/reports/` 等）今天已按编号分层归位，当前归属一律以第 1 节表为准。保留原文是为了让重排前后可对照，不是当下导航。

> 说明：扫描时混入的 `.venv/`(102)、(22)、`flow-kb-sdk/`(18) 等是**虚拟环境/第三方工具缓存**，不属于项目文档，已排除；当前篇数以上方生成区为准，下表数字为 2026-08-23 快照。

| 位置 | 数量（2026-08-23 快照） | 性质 | 处置 |
|------|------|------|------|
| `docs/`（13 子目录 + 139 扁平文件） | 297 | **主文档库** | 单一事实源承载地，扁平文件需归类 |
| 根目录 `.md`（`CONTEXT.md`/`AGENTS.md`/`README.md`/`CHANGELOG.md` 等） | 52 | 项目入口 + 报告 | 入口保留，报告类下沉到 `docs/reports` |
| `tests/` `i18n/` `other/` 等其他项目目录 | ≤20 | 专题/测试文档 | 按领域归集到 `docs/` |

**核心问题不是"合并旧文档"，而是：`docs/` 有 139 个文件直接平铺在根（零层级），
且存在记忆升级 6 篇、竞品对标 16 篇、grilling 评审 10 篇等明显冗余簇。**
正确做法是**按主题移入已有子目录**（而非物理拼接成一个大文件，那会摧毁可检索性）。

`docs/` 现有子目录：`adr/ api/ architecture/ bug/ compose/ configuration/ dev_progress/ i18n/ memory/ plans/ reports/ research/ 用户指南/`

### 2.1 扁平 139 文件的主题分布（自动化归类依据）

| 目标子目录 | 命中数 | 来源关键词 |
|------------|--------|-----------|
| `docs/bug/` | 43 | bug / fix / 修复 |
| `docs/misc`（待细分） | 31 | 未匹配 |
| `docs/research/` | 16 | comparison / vs_ / 对标 / analysis |
| `docs/reports/` | 12 | report / 报告 / summary / 总结 |
| `docs/memory/` | 9 | memory / 记忆 |
| `docs/`（前端→`web/` 或新建 `frontend/`） | 7 | ui / frontend / 前端 |
| `docs/architecture/`（图谱） | 6 | graph / 图谱 / knowledge |
| `docs/architecture/` | 6 | architecture / 架构 / design |
| `docs/voice/`（新建） | 4 | voice / tts / audio / 语音 |
| `docs/plugins-skills/`（新建） | 3 | plugin / skill / 技能 |
| `docs/harmony/`（新建） | 2 | harmony / 鸿蒙 |

> 具体每篇文件的移动映射由 `scripts/reorg_docs.py --dry-run` 生成。

### 2.2 已识别的冗余簇（应删除/降级，非合并）

| 冗余簇 | 建议 | 动作 |
|--------|------|------|
| 记忆升级 6 篇：`memory-system-upgrade-plan-final.md`(权威) / `memory-system-upgrade-summary.md` / `neurova-memory-system-upgrade-technical.md` / `memory-nerf-upgrade-plan.md` / `nerf-memory-system-analysis.md` / `nerf-frontend-adaptation-summary.md` | 以 `-plan-final` 为 [权威]，其余标注"已被 final 取代"或删除 | 删除 4 篇重复，保留 final + 1 参考 |
| 竞品对标 16 篇（`*_vs_neurova_comparison.md` 等） | 全部为**研究参考**，不可作事实源 | 移入 `docs/research/`，不删 |
| grilling 评审 10 篇 | 架构评审轨迹 | 移入 `docs/architecture/grilling/`，结论回流权威文档 |
| `cognitive_graph_storage_architecture.md` ↔ `cognitive-graph-storage-architecture.md` | ⚠ 文件名仅连字符差异，但**内容不同**（一步到位 vs 分层设计），**不可合并** | 两篇均保留 |

### 2.1 主文档库 `docs/` 专题深潜（权威方向见第 1 节表）

| 文档 | 状态 | 归类 |
|------|------|------|
| `NEUROVA_CogArch_2.0.md` | **历史（2026-05-12 设计快照；§8.2 状态列不可作事实源，D9／§6-362）** | 认知层 |
| `docs/01-architecture/cognitive-component-table.md` | **[权威] 认知层现役组件表**（机器生成，逐格与生成器比对） | 认知层 |
| `docs/architecture/`（42 篇） | 参考 | 子系统设计集 |
| `认知_graph_storage_architecture.md` / `cognitive-graph-storage-architecture.md` | ⚠ 疑似重复，合并为 1 篇 | 知识图谱 |
| `cognitive-graph-one-step-design.md` | 参考 | 知识图谱 |
| `CONTEXT_CACHE_COMPRESSION.md` | 参考 | 上下文压缩 |
| `context_pool_settings_plan.md` | 参考 | 上下文池 |
| `living_context_pool_design.md` | 参考 | 上下文池 |
| `cross-channel-session-sync-design.md` | 参考 | 会话同步 |
| `session-sync-integration-complete.md` | 历史 | 会话同步 |
| `docs/01-architecture/02-memory-system.md` | **[权威] 记忆架构** | 记忆 |
| `docs/01-architecture/memory/retrieval-spine.md` | **[权威] 检索脊柱**（在服链路，逐环节 `file:line`） | 记忆 |
| `memory-system-upgrade-plan-final.md` | **[权威] 记忆升级计划**（计划口径，非架构事实源） | 记忆 |
| `memory-system-upgrade-summary.md` | 历史 | 记忆 |
| `neurova-memory-system-upgrade-technical.md` | 参考 | 记忆 |
| `memory-nerf-upgrade-plan.md` | 参考 | 记忆 |
| `nerf-memory-system-analysis.md` | 参考 | 记忆 |
| `nerf-frontend-adaptation-summary.md` | 参考 | 前端记忆 |
| `thought-memory-upgrade-dev-doc.md` | 参考 | Thought 记忆 |
| `neurova-evocate-implementation-summary.md` | 参考 | Evocate |
| `neurova-evocate-loop-diagnosis.md` | 历史 | Evocate |
| `plugin-architecture-design.md` | 参考 | 插件 |
| `unified-storage-format-discussion.md` | 参考 | 存储 |
| `meta-skill-integration-design.md` | 参考 | 技能 |
| `voice_system_architecture_overview.md` | **[权威] 语音** | 语音 |
| `initialization_manager_implementation.md` | 参考 | 初始化 |
| `iteration-plan-channel-plugin-moe.md` | 历史 | 渠道 |
| `moe-based-dependency-extraction.md` | 参考 | MoE |
| `workflow-editor-deep-integration.md` | 参考 | 工作流 |
| `evolution_init_order_fix.md` | 历史 | 进化 |
| `neurloop-integration-fixes.md` | 历史 | 闭环 |
| `api_architecture_analysis.md` / `api_architecture_fix_summary.md` | 参考 | API 架构 |
| `数据库图谱.md` / `源码图谱.md` | 参考 | 图谱 |

### 2.2 子系统深潜系列（grilling-*，架构评审留痕，全部为参考）

`grilling-context-deep.md`、`grilling-context-facade.md`、`grilling-evolution-deep.md`、
`grilling-evolution-facade.md`、`grilling-knowledge-bridge-deep.md`、`grilling-memory-knowledge-bridge.md`、
`grilling-memory-retrieval-facade-deep.md`、`grilling-memory-retrieval-facade.md`、
`grilling-tool-lifecycle-deep.md`、`grilling-tool-lifecycle-manager.md`

> 这些是对 context / evolution / knowledge-bridge / memory-retrieval / tool-lifecycle 的"深度 vs 门面"双视角评审。
> 结论应回流到对应子系统 [权威] 文档，本系列仅保留作评审轨迹。

### 2.3 Bug 修复史（变更日志，按时间归档，不合并）

- `bugfix-*.md`（约 30 篇）：逐次修复记录，命名 `bugfix-<模块>-<问题>.md`
- `bug-audit-report-2026-06-25.md`、`bugfix-report-2026-06-25.md`、`bugfix-p1-p2-report.md`
- `p1-fixes-summary.md`、`frontend-ui-bug-audit-2026-06-25.md`

> 规则：新修复追加新 `bugfix-*.md`，不得改写历史文件。

### 2.4 竞品 / 外部对标（研究参考，不可作为事实源）

`bailongma_vs_neurova_comparison.md`、、
`mflow_vs_neurova_memory_comparison.md`、`sirchmunk_vs_neurova_comparison.md`、
`CODE_BASED_COMPARISON_ANALYSIS.md`、`CODE_BASED_COMPREHENSIVE_COMPARISON.md`、
`agent-memory-cutting-edge-research-2026.md`、`funasr-vs-moss-audio-comparison.md`、
`moss-audio-completeness-check.md`、`neurova_skill_vs_meta_skill_comparison.md`、
`docs/08-research/reference_w_vs_neurova_tool_loop_comparison_2026-09-26.md`（本地资料，未随仓库跟踪）（外部编码代理工具调用与迭代循环对标，含 G1–G8 缺口复验与本文自我更正记录）
`docs/08-research/reference_q_vs_neurova_rsi_comparison_2026-10-06.md`（本地资料，未随仓库跟踪）（外部 RSI 框架与 Neurova 演进系统代码级对比：十维加权评分 7.9 vs 6.7、习得点清单与本仓待修点登记，研究参考）
`docs/08-research/reference_t_vs_neurova_skill_consolidation_2026-10-07.md`（本地资料，未随仓库跟踪）（外部技能沉淀论文与 Neurova 技能域对比：吸收账本迁移、召回预检、全自动整合 commit gate 的落地登记与规则修订记录，研究参考）
`docs/08-research/designer_rsi_paper_vs_neurova_rsi_comparison_2026-10-08.md`（本地资料，未随仓库跟踪）（Designer-RSI 论文与 Neurova 程序性记忆对照：例级成对回放闸 P1-A、成败对照 P1-B、真轨迹核验面 P1-C 与「能不能撤掉人在环」的四条前置条件，研究参考）
`docs/08-research/reference_g_vs_neurova_aigc_pipeline_comparison_2026-10-08.md`（本地资料，未随仓库跟踪）（外部自托管短剧流水线 dramaclaw 与 Neurova AIGC 管线代码级对比：含整合否决裁决的三道闸取证，研究参考）
`docs/08-research/reference_s_vs_neurova_knowledge_graph_comparison_2026-10-09.md`（本地资料，未随仓库跟踪）（外部图谱工具链 Semantica 与 Neurova 知识库/知识图谱代码级对比：22.4 万行的「账面功能 vs 已接线」逐层清点、本仓五条自有断点 N1–N6 与候选 K1–K8，研究参考）
`docs/08-research/reference_m_paper_vs_neurova_harness_rsi_comparison_2026-10-15.md`（本地资料，未随仓库跟踪）（ModularRSI 论文与 Neurova harness 层自改进对照：可演化面覆盖面 M-A、联合轮归因 M-B、跨基座迁移 M-C、难度维只写不读 M-D、环节归因 M-E，只记两篇 RSI 前作未覆盖的增量，研究参考）
`docs/08-research/reference_j_vs_neurova_recursive_harness_comparison_2026-10-21.md`（本地资料，未随仓库跟踪）（google-research/harness2 与 Neurova 递归 harness 优化代码级对比：十维加权（权重 100% 归一）当前评估 7.8 vs 8.1、生产就绪度单列、本仓断点 N1–N8 与候选 C1–C8，N1–N8 已落地/部分落地、闭环 A–D 与 N6/C6/N8、完整工具 trace、跨域 UI、产物二进制证据与独立采纳流已落，研究参考）
`docs/08-research/reference_u_paper_vs_neurova_associative_memory_comparison_2026-10-21.md`（本地资料，未随仓库跟踪）（T-Mem 论文与 Neurova 记忆系统代码级对比：无表面重合联想召回的可达性上界、写入侧预演成本复算、本仓断点 D1–D7 与候选 TM-1..TM-6、不照搬清单，研究参考）
`docs/08-research/reference_l_vs_neurova_ontology_knowledge_base_comparison_2026-11-05.md`（本地资料，未随仓库跟踪）（爱数 KWeaver DIP 公开生态与 Neurova ontology 知识库代码级对比：主仓 kweaver/kweaver-core 均 404、公开五仓快照（decision-agent 已弃用/dolphin/dsg/studio/旧文档归档）；十维加权 7.5 vs 4.4（公开可得性折扣声明）；本仓新断点 N1–N2（cognitive_security/data_masking 零生产消费，主代理亲验）与候选 C1–C6（净接线二＋新能力四）＋不采纳两条，研究参考）
`docs/08-research/reference_r_vs_neurova_event_graph_retrieval_comparison_2026-11-05.md`（本地资料，未随仓库跟踪）（Zleap-AI SAG（SQL-Retrieval Augmented Generation，事件-实体索引＋查询时 SQL JOIN 动态超边）与 Neurova 知识检索代码级对比：应用壳 MIT 开源（v1.9.2/1030 后端测试）但论文核心引擎闭源（zleap-sag==0.15.0 PyPI wheel）；宣传数字对账——Recall@2 79.30/68.14 出自 v1 表 2 的相对提升换算、「数亿级生产验证」双零命中；检索子域八维加权 8.3 vs 6.6（黑盒折扣声明）；断点 N3 已接线（多跳事实种子锚点 1ff64cfe0）、候选 C1–C5 已全部落地（C1 实测转正 shadow→on 0416a9031；C2/C3 净接线 6632c6560；C4/C5 新能力 env 门控默认关 21732f012/9e4b0ad57）＋不采纳三条，研究参考）
`docs/08-research/reference_o_vs_neurova_knowledge_semantic_stack_comparison_2026-11-05.md`（本地资料，未随仓库跟踪）（视频号知识视频《Ontology 本体落地》参考架构与 Neurova 知识语义栈框架适配评测：对象为教学参考架构非产品，只评本方十维加权实现度 6.8/10（适用域折扣声明）——本体语义层与入库纪律超出参考架构（9 档），短板集中于 OWL 式条件类自动归入、标准栈互通、访问层统一四动词；候选 V1–V4＋缓办 V5＋不采纳三条，无新增断点，研究参考）
`docs/08-research/reference_p_survey_vs_neurova_rsi_evaluation_2026-11-10.md`（本地资料，未随仓库跟踪）（《Recursive Self-Improvement in AI: A Survey》preprints 202609.2680/v1 未评审综述与 Neurova RSI 对照：RSI 对标链第四档、对象为评测协议本身而非机制；八维加权 4.9/10（协议覆盖面口径，与前作完成质量口径分列不互比）——结构 RSI on S 成立/实证递归改进不成立（改进器 I 无自更新、无 Eq8 配对探针）、默认 phase=0 且前置 2 恒假复核未漂移、holdout≠heldout 四集语义澄清与密封集默认关；增量 S1–S6（配对探针/全成本/保留迁移/密封开默认/真实增益升判据/漂移对照）重叠项指回前作 P1-A..C 与 M-A..E 不另立号，不采纳四条；**§10 通往 9 分路线图**（逐维 9 分锚点＋30 单工项四行式含验收红灯判据＋四波次轨迹 5.4→7.3→8.95→≈9.1，候选清单非承诺），研究参考）
`docs/08-research/reference_k_vs_neurova_cost_aware_harness_rsi_comparison_2026-11-13.md`（本地资料，未随仓库跟踪）（HarnessPro（arXiv:2610.26770v2，清华/Z.AI 等，under review）与 Neurova 成本感知 harness 自改进对照：RSI 对标链第六档；十维加权（方法 70%＋工程 30%）7.5 vs 7.9、生产就绪度单列 4.0 vs 8.4——方法域对方领先 0.7，落在成本入目标函数＋Pareto 三档交付（lite/medium/heavy）、label-free 可执行测试合成（失败召回 41.7%→83.3%）、分档预算钩子（动态推理路由＋economy/strict/finalize 硬停＋RTK 压缩）三处；本仓运行时对应物盘点（effort_inference/四把门控/tool_offload/hooks_engine）与断点 HN1–HN6、候选 HC1–HC7（成本账+软门/可执行测试判据/档位工件/分段钩子），重叠项指回 harness² N 系与综述 S 系；外部仓 Windows 实跑 6 errors（fcntl/pier）如实记录，研究参考）
`docs/08-research/reference_n_vs_neurova_ontology_comparison_2026-11-15.md`（本地资料，未随仓库跟踪）（NVIDIA/auto-ontology（快照 9fba324，Apache-2.0）与 Neurova 本体代码级对照：定位互补不重叠——对方自下而上从数据库元数据自动构建语义目录 grounding text-to-SQL（物理目录+语义层双层模型、LLM 建议+值包含/join 探针数据证实、确定性 join 路径、answerability 预检、87→7 的 MCP curated 面、check_readiness 复合探针、查询历史回灌、Ossie 互操作、skills 打包），本仓自上而下治理型世界模型（admission 咽喉/前向链+推导账本/基线回滚/九格式导出/CQ 探针/GB/T 48000.3）但缺数据侧自动构建与问数 grounding；本仓关键断点=`describeSchema()` 五驱动已实现零生产调用；候选 P1-1 schema 目录摄取接线/P1-2 术语关系建议器接候选审批/P1-3 answerability 预检/P1-4 NL2SQL 大项待拍板＋P2×4＋P3×4 与不照搬六条，研究参考）
`docs/08-research/reference_b_vs_neurova_multi_agent_collaboration_evaluation_2026-11-17.md`（本地资料，未随仓库跟踪）（AutoSwarm 论文（arXiv:2610.33048）+开源实现（HKUDS/AutoSwarm，commit 96f0b026）+Mercor APEX 投行分析师基准与 Neurova 多 agent 协作综合评测：七维廿二子项等权 70/110 vs 84/110——Neurova 治理/记忆/观测三维领先（工具面收窄+治理三明治+三通道回流），协作形成/执行协调落后（任务单元非结构化、验收门未挂蜂群、无依赖门控、无监督评审相位；论文消融实证−4.27/−12.82）；G-1..G-13 改进点清单与三类基准（Plancraft/LongCLI/APEX 形态）评测执行方案；**2026-11-17 二次补充参照系 D**：lizhouai/multi-agent-practice 代码级研究（教学仓 42 文件 4886 行，类型化交接包/三态回执/乐观锁黑板/反思回炉/三维熔断/逐跳归因评测/消融对照/双人闸门的最小可行实现，支撑升级方案工程可行性，不参与评分）；姊妹实施计划见 `04-plans/2026-11-17-multi-agent-collaboration-upgrade-plan.md`，研究参考）
`docs/08-research/reference_a_vs_neurova_multi_agent_collaboration_evaluation_2026-11-17.md`（本地资料，未随仓库跟踪）（CoworkOS 论文（arXiv:2611.03178，RUC-NLPIR）+开源实现（commit baf03c3，约 6.8 万行 TS/JS Electron/CLI）与 Neurova 多 agent 协作**第二轮**对照评测——维度体系与评分锚点与 AutoSwarm 轮完全同框、分数可直接对比：**Neurova 84/110（P1–P3 升级批落地后，上轮 70）vs CoworkOS 95/110（迄今最强参照系）**；对方强在执行可靠性工程（持久化协调控制平面/CallState 迁移表/Inbox 租约两阶段确认/机械完成闸门/上下文压缩纪律/事件溯源+因果链/共享应用层 revision CAS+候选制集成），Neurova 仅存优势维=E 治理安全 13 vs 11（治理三明治硬闸+依赖门控为对方所无）；新差距清单 H-1..H-8（邮箱两阶段确认/机械闸门与质量验收分离/候选制集成/事件因果链/记忆准入纪律/压缩纪律/真模型基线/长程目标 park）与不可照搬四条，研究参考）
`docs/08-research/reference_c_vs_neurova_multi_agent_collaboration_evaluation_2026-11-17.md`（本地资料，未随仓库跟踪）（deepagents（LangChain 官方 agent harness，commit 7725f7b，核心包约 3.2 万行 Python/LangGraph）与 Neurova 多 agent 协作**第三轮**同框对照评测：**Neurova 84/110 vs deepagents 81/110**——对方强在上下文压缩纪律（非破坏性摘要事件/三层 offload/严格变小校验/DeltaChannel O(N) checkpoint）、评测体系（136 eval+轨迹效率断言+LLM-judge+25 模型矩阵+Harbor）与 HITL 按参数粒度审批（exact/bulk 双判定+封堵绕过），协作形成/依赖门控/资源治理缺位（自由文本委派、无任务单元、recursion_limit 9999 无并发上限、审批无审计持久化）；四轮座次 CoworkOS 95 > Neurova 84 = AutoSwarm 84 > deepagents 81；新差距 I-1..I-5（轨迹效率判据/HITL 参数粒度/技能渐进披露工具/压缩纪律旁证/checkpoint O(N)）并入既有登记，研究参考）
`docs/08-research/reference_ai_vs_neurova_brain_foundation_model_comparison_2026-12-12.md`（本地资料，未随仓库跟踪）（外部五模态脑信号基础模型（EEG/MEG/iEEG/fMRI/fNIRS，代码 MIT/权重 CC BY-NC）与 Neurova 的**单文档总报告**（2026-12-12 收口：原主报告+记忆/本体专项深挖+PHL+MIE 四份合并，旧四份已退役）：不作总分对比；四条可迁移方法论（各自编码+共享坐标/重建+预测双目标/四次根配比/评测有效性纪律）；记忆深挖 M1 共享召回坐标（代码级推断：外层 `_dedup_rank` raw-score 混排可能打穿内层 RRF，旧账 2026-09-21 已登记；待 M1 红灯实测证实或否证）+ M2 掩码重建 + M3 foresight 半空槽（零生产者 + 索引无验证过滤）+ M4 绝对强度 + M5 每源校准；本体深挖 O1 掩码事实补全/CQ 能力矩阵（`cq_matrix` 仅 hasattr 接线态；CQ 用 `expected`/`accuracy_state`）+ O2 共享实体坐标 + O3 结果接地（`adoption_outcome`）+ O4 源条件化 + O5 离散码本；PHL 框架原生预测/决策（零额外 LLM token）；MIE 推理即补全（四类算子 + 闭包子项：`proveGoal`/`explainGoal`/类比/反事实 + 闭包；`FactExclusion` 只读排除参数）；优先级 P0=M1+O1、P1=M2/M3/O2/O3、P2=M4/M5/O4/O5，D-11 降为 M1 子项；教义 R1–R8 实施门与提交自检；附套件宣称题数 vs 可执行题数、前端 `tests_count` 恒 0 两处漂移，研究参考）

`docs/08-research/reference_aj_vs_neurova_ontology_evolution_evaluation_2026-12-16.md`（本地资料，未随仓库跟踪）（公众号文章《本体ontology自进化是否可行？3点结论、3个阶段及5个代表工作梳理》（2026-12-13）所述五个工作（EvoOntology / AutoSchemaKG / Evo-DKD / OntoExtend / Evontree）与 Neurova 本体演化域对照：不做总分；文章三结论＝判据在验收侧/本体当策略/收益边际递减；本仓 `neurova/knowledge/ontology/` 基线 `f8b08c69f` 逐条 file:line 核验（64 py / 15,398 行）；借鉴 AJ-1 外部任务判据进候选门禁（CQ accuracy/掩码补全配对评估+漂移）、AJ-2 变更审计账接通常规写面、AJ-3 schema 编辑理由+证据交叉验证、AJ-4 CQ 驱动 TBox 片段扩展、AJ-5 规则外推缺口挖掘；顺带核出 change_log 仅 rollback 写、impactOfDiff 零生产消费、CQ accuracy_state 静态列漂移三处；不照搬×7；研究参考）
`docs/08-research/reference_al_vs_neurova_memory_hub_evaluation_2026-12-17.md`（本地资料，未随仓库跟踪）（TencentCloud/TencentDB-Agent-Memory 团队级记忆枢纽与 Neurova 记忆系统**十维加权代码级对照评测**：**Neurova 8.28 vs TencentDB 7.35**——对方强在四类记忆资产统一化/Agent Loadout+ACL/透明 LLM 代理零改接入/L0→L3 自动抽取与溯源（D/F 领先）；本仓强在模型/生命周期/检索融合/时间推理/准入审阅/隔离/测试工程（A/C/G/H 领先）；核出对方测试极薄（13 文件/Proxy 0/Core 1）/CI 无测试/PersonaMem 不可复现/默认鉴权空/ACL 走样/存储型注入未封/去重仅 session 内/L1 溯源丢失/CodeGraph 为外部包桥接；借鉴 P0×3（透明代理接入、团队资产注册+Loadout、L2-L3 场景画像与旧件保护合并）+P1×5+P2×4、不照搬×10；静态读数、未实跑，研究参考）
`docs/08-research/reference_ak_vs_neurova_ontology_query_language_evaluation_2026-12-16.md`（本地资料，未随仓库跟踪）（OntoQL / OntoDB（`lias-laboratory/ontoql_v2` 主研，附 `ontoql_v1` 与 `ontodb` 平台；LIAS/ENSMA 学术工作，LGPL-3.0、Java 8 + ANTLR 2.7.7；v2 主源 30,504 行 / 测试 14,836 行 / 249 @Test）与 Neurova 本体域**本体数据库与查询语言专项对照评测**（8 维 20 子项等权 0–5，满分 100）：**OntoQL 64/100 vs Neurova 85/100**——对方=三层（实例/模型/元模型）×（定义/操作/查询）+ VDL 语言家族 + OntoDB 四部存储 + `CREATE EXTENT`/多态 `*` 投影/`typeOf`/`APPROX GEN·SIB` 松弛/三级缓存/三方言 SQL 生成/SPARQL 2006 子集翻译；本仓=治理型本体栈（准入咽喉/规则推理/推导撤销/审计账/租户隔离/九格式导出/MCP 24 curated/901 测试）。核心四维 A–D 40 vs 43 几乎打平，分差来自 E–H 平台治理工程（24 vs 42）；借鉴 AK-1（P1）查询期本体感知校验与诊断、AK-2（P1）多态查询与派生属性闭包、AK-3（P2）无结果松弛阶梯 GEN·SIB、AK-4（P2）多语言术语解析、AK-5（P3，观察）extent/视图映射档案、AK-6（P3，观察）可插拔方言；不照搬×9（用户改元模型/十二层语言家族/运行时物理 extent DDL/无界 SPARQL/无租户会话/字符串版本/硬编码多语言列/NYIE 占位/单次导入快照维护姿态）；静态读数、未跑 Java 侧；研究参考）
`docs/08-research/reference_am_vs_neurova_schema_mem_evaluation_2026-12-18.md`（本地资料，未随仓库跟踪）（微信文章所介 Schema-Mem（arXiv:2612.03541v4，中科大/电子科大/网易/IROOTECH；官方仓 `JiajunZhu530/Schema-Mem` @ `2e2b33b`，1 star，**无 LICENSE**）的**论文+官方仓代码级研究与 Neurova 记忆系统对照**（不做总分）：方法＝命题级图式抽取→混合检索+LLM 校验链接→批量融合更新→「图式+链接+原文」三路证据；官方仓 6 py/3,200 行、无测试、`requirements.txt` 第 1/3/7 行单等号非法且缺 `networkx`/`requests`、查询侧 `generate_query_llm` 返回 str 被当词列表用致查询 BM25 字符级退化（`schema_mem.py:142/173`、`memory_layer.py:569/570/1255`）、链接校验与更新合并为单次批处理调用、`update_neighbor` 改写不即时刷索引（每 100 次演化重建）、LongMemEval 判分为 `gpt-4o-mini` 与论文 GPT-4o 不符、表 3 后三行消融无法用发布开关复现、代码/prompt 与 A-Mem（MIT）高度同源；相关论文/仓核查 A-Mem、MemGPT→Letta、MemoryBank、Zep→Graphiti、ReadAgent、LoCoMo（CC BY-NC 4.0）、LongMemEval（MIT）、Mem0 等；本仓借鉴候选 AM-1（P1）抽取忠实度抽样审计+无据事实错误传播追踪（只读离线）、AM-2（P2）蒸馏候选增 `predicates`/`arguments` 先离线 A/B、AM-3（P2）写入期 LLM 校验显式关联+召回 1-hop 展开（先补关系持久化/单源，默认关 shadow）、AM-4（P2）LongMemEval 适配（本地手动、数据不入库；LoCoMo 仅本地非商用研究）；不照搬×8；顺带核出 `MemoryRelation` 三套类型并存、`RelationModule` 纯内存无持久化/无自动写入、`GraphTraversal` 未接主链路、无外部基准适配；静态读数、未实跑，研究参考）
`docs/08-research/reference_an_vs_neurova_multimodal_memory_evaluation_2026-12-18.md`（本地资料，未随仓库跟踪）（MMMem（arXiv:2611.30287v1，2026-11-23，北大/华南理工/南大/清华；官方仓 `ChenYX24/MMMem` @ `9b7df7d`，0 star、**无 LICENSE**，memorium 4,600 行/scripts 2,290 行/tests 8 模块 1,341 行；论文页无代码链接，经 HF papers 定位）的**论文 + 官方仓静态读码 + 与 Neurova 多模态记忆对照**（不做总分）：方法＝①源记录回指多视图记忆（T0/T1/V0/V1/V2 视图 + 源 ID + 内容哈希 + 版本补丁，segment/session/entity/timeline）②源头生成任务（不计分 warm-up + LoRA 自训练，训练单元与评测单元按来源隔离）③任务经验蒸馏（Task/Search/Outcome/Summary + 逐字证据行，staged→采纳→晋升/过期）④文本+视觉双路检索、查询图 RRF、零样本 Qwen3-Reranker 重排、预算内选视图；Qwen3.5-9B 三基准 65.84/77.21/29.97（相对最强基线 +36.9%/+17.6%/+15.2%），消融去训练 −11.61/−11.00/−5.46、去生成视图 −1.36/−3.12、去 warm-up −0.76/−2.40/−6.62、去经验 −0.98/−2.09/−5.76；仓内还有论文未写机制（查询图 sha256 准入 pointer-only、弃答校准、可训练 reranker 未接臂、证据编辑单）与口径小漂移（经验晋升默认 `promote_uses=3/promote_families=2` vs 论文 ≥2；manifest 把 base 零样本 reranker 标成 trained_reranker；A5 臂不在 ARMS）；本仓借鉴候选 MM-1（P1）多模态记忆视图+源回指（先收口媒体资产↔记忆单源、复用 files_api/内容寻址、不复制字节）、MM-2（P1）可选视觉检索通道+查询图参与 RRF+预算内视图选型（视觉路只重排池内、不引新证据；可选依赖 fail-soft 默认关）、MM-3（P1）经验源支持采纳—题族上限—晋升/过期—适用性前置（挂 EKB + `memory_discipline`，不造第五套）、MM-4（P2）经验携带原文证据行+未验证降权、MM-5（P2）源头生成任务做离线 warm-up/评测协议（默认 off、报重叠率）、MM-6（P2）多模态记忆评测本地适配（Mem-Gallery MIT；LooGLE v2 CC-BY-SA-4.0；LoCoMo 许可需另核）、MM-7（P3 观察）生成式场景视图+确定性校验（不默认开）；不照搬×11（含无 LICENSE 禁搬码/提示词、LoRA 训练不进主线、不生成默认配图、不建第五套经验存储）；顺带核出本仓断点：语音→记忆链五处断（桥无 memory_manager/`asr_transcription` 不在 `MemoryType` 闭集被降级/metadata 无 `record` 键/category 不符/`timestamp` 键错+两套语音通道并存）、媒体资产↔记忆无回指（`Attachment` 死模型、artifacts 无 memory_id、media.py memory_id 无人写）、图像只当轮存活（占位持久化+`image_retention` keep_last=4）、`context/converter.py` MULTIMODAL 图像分支无生产者、OCR 只在知识域单图不进记忆、导入包媒体只留 session/artifact 引用；静态读数、未实跑，研究参考）
`docs/08-research/reference_ag_vs_neurova_memory_system_evaluation_2026-12-19.md`（本地资料，未随仓库跟踪）（hindsightai/hindsight（原 vectorize-io/hindsight，MIT，v1.3.3 @ `54f9f7301`，74,791 stars，论文 arXiv:2512.12818）与 Neurova 记忆系统**十维加权代码级复评**：**Neurova 8.36 vs Hindsight 9.00**（核心记忆 65%／治理安全 17%／平台生态评测 18%；敏感度五口径 0.13–0.81 方向稳健）——对方强在知识态跃迁（fact→observation→mental model/page）、LLM 抽取+scan 切块+实体两阶段+delta 流式、四臂 RRF+默认 cross-encoder/fallback+token packing、写后自动巩固+决策 triage+0.97 对账+scope 策略+新鲜度、reflect agent+结构化 delta 页面+反撤回 unsay、text2date 16 语/时间扩散、主表 168 case/54 类评测矩阵+冻结重放/诱饵/judge 多数+BEIR 外校、PG/Oracle 多索引+worker+三级类型安全配置+49 集成；本仓强在温度生命周期/软删恢复/审阅、judgeClauseConflict 确定性单源+C1 确定性 triage、S7 四态准入+四元/chat_scope/tenant 隔离、睡眠四阶段+M1–M5、343 记忆测试文件/62.9k 行、SQLite 单机+中文优先；核出本仓断点：C3/C4 读面零生产调用（injector.retrieve_memories）、版本快照仅内存、D8 调参未走冻结重放、RRF 仅 3 通道计名次、S16/睡眠归纳/redact/重排默认 off、合并复核队列进程态、两份记忆架构文档过期；对方缺陷：无 TTL/衰减/遗忘、默认无鉴权/控制面开放/config fail-open/LLM trace 默认 full、defense 默认关且美式 PII、文档称 45 正则实读 46 标签/集成 50 实 49、死码与 trace 权重漂移、God file、PG/Oracle only；借鉴 AO-1..AO-13（AO-1 P0 常驻答案闭环+结构化增量刷新、AO-2/3 P1 scan 切块/抽取质量实体归一、AO-4 P1 检索分层/重排默认/预算追踪、AO-5 时间、AO-6 巩固新鲜度/并发、AO-7 评测外部基准/D8 重放、AO-8 证据式 reflect+directives、AO-9 类型化微判决、AO-10 观测/配置、AO-11 安全细节、AO-12 sessions 主动提示、AO-13 P3 知识面）；不照搬×12；静态读数、未实跑，研究参考）；**回填（§9，e960ec3cd）**：四处运行断点（C3/C4 读面接活聊天+主题匹配、版本快照 memory_versions 落盘、D8 调参走冻结重放、RRF 次级通道 0.25 降权参与排序）已按修复教义红→绿→live-verify 修复并推送双远端；**四卡默认姿态改进（§10，`7be1d112b`，2026-12-19，已推双远端）**：S16 默认 on + promoted/contested 召回消费 + 已转正事实两任务才失效、睡眠归纳默认 on + 无 LLM 短路 + 跨域质心缓存、S1 默认 redact + PII 分级（低风险脱敏/高风险待审）+ 聊天待审容错、重排默认本地 rank（weight 空转修复 + provider 自动切模型）；红 20→绿 20、相关 122 passed、提交后复跑 130 passed、A/B 零新增失败、live-verify 25/25；合并复核队列/文档漂移仍待拍板

`docs/08-research/reference_ar_vs_neurova_remote_computer_use_comparison_2026-12-25.md`（本地资料，未随仓库跟踪）（kukuvm/kuku-remote（AGPL-3.0-only，浅克隆 @ `dd771162e`，VERSION 0.1.9.041，Rust/Tauri 远程桌面+持久终端+MCP 网关，源码实测 42 个 `kuku_*` 工具）与本仓 computer_use 远程控制面（guest agent 会话池/RDP-direct/SSH/设备桥/远程会话/operation_cache+tool_call_journal/desktop_pause/foreground_lease/delivery_policy/runtime_policy/CUA MCP 导出）的**机制深读对照**（不做总分）：对方可学=控制权三态 view/background/operate × 滑动 TTL 租约（fallback 禁 operate）× 人工暂停不可被模型解除（`ui_*` 禁模型、暂停递增 epoch、释放输入）、快照令牌 30s/300s 弹性 dhash64 续期+epoch+自适应 FRAME_STALE+坐标全绑定、幂等四态 Acked/Delivered/NotDelivered/Indeterminate+dirty+在途 BUSY+自动 idem_key、结构化错误 code/retryable/dirty+did_you_mean、审计 JSONL 键名打码、被控端分项 scope（默认关写/输入）+缺失权限提示+能力广告、输入 ACK 四状态、零密钥 schema 守卫+open_panel、持久 PTY 断线存活/双轨水化/信用背压；借鉴候选 RA-1（P0 快照令牌生命周期与覆盖面）、RA-2（P0 operation_cache 四态+dirty+在途 claim，与 tool_call_journal 边界写清）、RA-3（P0/P1 会话级三态模式+滑动租约降级）、RA-4（P1 暂停/急停扩到 shell/ssh/设备桥/remote_exec）、RA-5（P1 被控端输入 ACK）、RA-6（P1 被控端分项授权）、RA-7（P1 语义树口令字段打码）、RA-8（P2 观察持久远程 PTY）、RA-9（P2 CUA MCP 导出面 annotations/per-scope/限额收口）、RA-10（P2 schema 无密钥守卫等小件）；不照搬传输栈/九端矩阵/0..65535 坐标/工具命名/loopback-only 形态；**顺带核出本仓断点**（remote manager 方法面缺失且 launch_app/window_control 远程绑定落宿主、远程动作仍受本地在场/租约治理、computer_remote_open/close 误标 readOnly、guest 忽略 region/health 无鉴权/token 明文进 wsb、foreground_lease 无 TTL、frame_id 可选、WS terminal 与 journal 原始结果/verification 预览未脱敏、CUA MCP 全量导出、设备桥 screen_* 声明未落地、audit purge 未接线等，均未修，按 R5 登记）；静态读数、未编译未实跑；研究参考）

### 2.5 审计报告 / 验证（历史留痕）

`code-review-report.md`、`navigation-audit-report.md`、`navigation-fix-summary.md`、
`audit-skeleton-and-spec-compliance.md`、`external_cli_integration_report.md`、
`voice_system_cross_validation_report.md`、`voice_system_validation_summary.md`、
`voice-engine-integration-summary.md`、
`协作模块完整性检查报告.md`、`cache-cleanup-report.md`、`skeleton_files_implementation_progress.md`、
`docs/05-reports/全库代码审计报告_2026-11-14.md`（本地资料，未随仓库跟踪）（2026-11-14 全库审计：67 项发现＋七项拍板＋全部执行回执）
- `docs/05-reports/全仓逐文件审计报告_2026-11-25.md`（本地资料，未随仓库跟踪）（2026-11-25 全仓审计：7,394 文件逐文件台账、171 个发现编号、P0×12/P1×96/P2×31、安全复现与优化清单；固定基线 `9fa75e4f1`）
- `docs/05-reports/全仓主文件审计报告_2026-12-14.md`（本地资料，未随仓库跟踪）（2026-12-14 主文件深度审计：入口 + 导入图枢纽 + 119 个 ≥800 行大文件（156 py / 167,982 行 / 生产池 31.2%）；实测 main 三道门禁红（ruff F821×24、吞异常双棘轮、前端 vitest 台账过期）；**1 条 P0**（`/v1/sync` 借任意 agent_id 驱动他人在载 Agent）+ 15 条 P1（门禁红×2、元认知跨用户写、租户键错位、流式 reset、工具账本 call ID、审批重放身份、provider SSRF、AIGC 签名、换行绕过分段、上下文池串写、知识去重跨属主、RSI 自动档不落裁决、context 缺属主门、跨天恢复改属主）与 M-07/M-08 等 P2；10 分片完成/24 分片未启动；基线 `578117104`；**2026-12-16 复核见 §11**：M-01(F821)/M-03(vitest) 已修，棘轮恶化至 9/6 文件越线，1 P0+15 P1 仍在，新增 `/context/workspace` 跨用户读 P1）
- `docs/05-reports/全库文件扫描台账_2026-11-25.csv`（本地资料，未随仓库跟踪）（逐文件扫描深度、发现编号、严重度与结果；`static_scan_only` 不代表人工逐行审过）

### 2.6 产品 / 品牌 / 鸿蒙端

`BRAND_GUIDELINES.md`、`BRAND_UPDATE.md`、`NEUROVA_BRAND.md`、`NEUROVA_LAUNCH.md`、
`PRODUCT_GUIDE.md`、`UI_FRAMEWORK_GUIDE.md`（已归档至 `docs/11-legacy/`，2026-11-19）、
`HARMONYOS_DESIGN.md`、`HARMONYOS_PRIVACY_POLICY.md`、`HARMONYOS_RELEASE_CHECKLIST.md`、`HARMONYOS_SIGNING_GUIDE.md`

### 2.7 技能 / 插件实现

`plugins_modules_implementation_summary.md`、`skills_modules_implementation_summary.md`、
`SKILL_VERSION_MANAGEMENT.md`、`github_push_skill_summary.md`、`github_push_skill_usage.md`

### 2.8 前端 / UI

`FRONTEND_DEVELOPMENT_REPORT_2026-05-14.md`、`login-register-logo-replacement.md`、
`bugfix-card-text-clipping.md`、`bugfix-popup-container.md`、`nerf-frontend-adaptation-summary.md`

### 2.9 Neurflow 工作流

`neurflow-dev-spec.md`、`neurflow-medium-fixes-summary.md`、`neurflow-progress.md`

### 2.10 杂项 / 规划

`DOCS_ALIGNMENT_PLAN.md`、`docs-alignment-summary-2026-06-07.md`、`cli_usage.md`、
`jianying_comfyui_cli_integration.md`、`stub-cleanup-plan.md`、
`token-estimation-inconsistency-analysis.md`、`_git_automation.py`（脚本，非文档）

`specs/2026-11-29-chat-context-pipeline-decomposition-design.md`（聊天与上下文三大管线拆分设计：原实测 4746/3893/3926 行，公共 façade + 领域 mixin，锁定身份/owner/usage/ContextVar/顺序协议；已实施，façade 332/346/423 行）
`04-plans/2026-11-29-chat-context-pipeline-decomposition-plan.md`（三大管线拆分实施计划：Phase 0–13（含 9b/11b 巨方法独立拆分），逐阶段文件/方法/常量清单、可恢复 A/B runner、隔离 live runner、先红后绿、AST、静态门禁、真实 HTTP/stream/console/channel 活验、独立审查与审计回写；已实施并验证，未提交）

`specs/2026-11-05-ontology-cq.md`（本体能力问题目录（CQ）与需求追溯：P1×9 全部带查询与测试（追溯守卫 `test_cqTraceability.py` 零孤儿/状态闭集/P1 完整性）、P2×2 随 B10/B11 落；领域边界＋术语表随附；CQ 驱动是 L0 的立身判据）

`specs/2026-10-23-knowledge-governance-remaining-design.md`（知识治理四项缺口：人工接管／一般拒答／token 归因／大语料索引；设计、拍板与实施终态，含飞书服务台/微信客服/MQTT producer 与 ANN 1M 实测）

`specs/2026-10-23-knowledge-system-upgrade-design.md`（知识库系统升级：对照目标架构的差距矩阵、文档标准化/OCR、企微入站、冲突矩阵/精排/版本、存储与多 Agent 分期、验收与待拍板项）

`specs/2026-10-24-multiformat-kb-upgrade-plan.md`（多格式文档知识库升级计划：差距矩阵、去重/OCR provider/元数据过滤、图谱并入混合检索两阶段融合，以及 2D/3D 图谱建模工作台取代只读图谱页的分阶段设计）

`specs/2026-10-30-knowledge-retrieval-accuracy-upgrade-plan.md`（知识库检索准确性与事实守卫升级计划：查询侧别名归一、检索脱靶登记与审批闭环、图谱影子读数与转正判据、同名多口径主动澄清、生成后事实回查守卫；五批分期、每批红灯判据与拍板项；**已实施**，批次提交/偏差归一/live-verify 补证见文内 §11 实施台账）

`04-plans/2026-10-24-移动端扫码经中继连接无固定IP服务端设计方案.md`（移动端扫码经自研中继连无固定 IP 服务端：凭据与地址分离、中继控制面/数据面选型、四条互不合并的状态机与非法迁移矩阵、Web＋Harmony 两端 UI、代理头缺失致限流失明的实测现状、S0–S3 分期与每批红灯判据；设计已确认未开工）

`04-plans/2026-11-15-Neurova手机客户端设计方案.md`（手机客户端总体设计：基于现有 `/api/v1` 功能面零新建服务端协议，登录与租户（JWT `tenant_id`=部门根）只读呈现、三形态网络接入（内网直连／反代+TLS／自研中继）与客户端服务器档案、SSE 主＋移动 WS 备双通道对话、扫码配对辅助登录、凭证分层安全、服务端尾巴 S-1..S-4、M1–M4 分期判据；**四项已裁（2026-11-15）：两端=鸿蒙+安卓（安卓 Vue3+Capacitor，构建物统一 `Mobile/`：harmony/android/dist，Mobile/harmony 随迁）、离线推送做、租户切换=换账号、多服务器档案做；设计已确认未开工**；后续演进（2026-11-16）：安卓承载按 ADR 0024 转原生 Compose（`Mobile/android-native/`，已实施），Capacitor 工程 `Mobile/android/` 已退役删除）

`specs/2026-11-03-提示面资产化与出口审批收口升级设计.md`（提示面整面预算棘轮＋段单源扩展、审批等待双链收口（一次一问/线程不泄漏/未送达不计时/持久化复活）、出口禁拆与系统文案预算、入站队列不可用方向修正、deriveRunStage 钉格补齐、出口失败片归宿、渠道错误文案单源、统一指挥判据（单一判定落点＋判定台账＋渠道身份贯通）；八批分期、每批红灯判据与明确不做清单；六项拍板已裁（2026-11-03）；八批全部实施（E/A/F/G/B1/B2/C+D/B3/H），H3 身份贯通与 D 前端接线为在册尾巴格）

`specs/2026-11-04-知识库三时间戳与时间感知消费面设计.md`（知识库条目三时间戳细分（源创建/源修改/入库）与时间感知消费面：契约只增（`source_created_at/source_modified_at`，`created_at` 语义钉死＝入库时间）、同源更新重入库（覆盖＋revisions＋保留 knowledge_id）、冲突「新者胜」建议读数（不改判）、搜索时间范围过滤（repository 内存层，无源时间条目如实排除）；三拍板已裁（T-C/T-D/T-E）；TA/TB/TC/TD① 已实施，实施终态与设计偏差见文内 §5；TD② recency 打分可配默认关、FTS 源时间列、facts 层源钟为在册尾巴）

`specs/2026-11-05-ontology-capability-upgrade-plan.md`（本体语义栈能力升级计划：依据 08-research《Ontology 本体落地》评测（6.8/10）的七批改进方案——B1 条件类推导模板（新规则形状不破 Datalog 片段边界、观察态灰度、走 admission 咽喉与推导账本）/B2 validate dry-run 出口/B3 四动词统一门面 `/v1/knowledge/access/*` 纯转发/B4 推理结论溯源进对话/B5 Turtle 全库导出＋rdflib 可选对拍/B6 本体构建流水线（挂 knowledge_baselines）/B7 效率可用性实测先行＋图谱影子转正执行；分数投影 6.8→≈7.8（逐维明细）；四项拍板已裁（2026-11-05 全按推荐：条件类走 ontology_rules 形状枚举扩展、推导默认观察态灰度、四动词门面立项、溯源后端契约先行＋行内徽标）；不纳入 Planner 抽象、企业数据源、OWL DL/SPARQL/SHACL；每批红灯判据、live-verify 9527 验收门与台账落格约定）

`specs/2026-11-05-知识库未接线与默认关闭修复计划.md`（知识库未接线与默认关闭能力修复计划：AST 静态导入图＋环境变量默认值复算，4 处死代码（`knowledge/config.py`、联邦 KB／多库路由、`FoundationReconciler`；`LegacyFactBackfill` 判“保持不启用”）、4 处半接线（`memory_links` 只写不读、gaps/learn 恒 501、非飞书同步被拒、access/integration 仓内零消费者）、21 项默认关闭能力；逐项给出原功能／关键入口／来历／现役替代／判定三态、P0–P3 批次、红→绿与 live-verify 判据、七项拍板项及影响面（D-1 已裁 A：远程库进对话，D-3/D-5 为建议待确认）；明确不重开 011 已否证的“事实池＋叙述池秩交织”，`FactSurface` 只保留零锚点种子与治理富化）

`specs/2026-11-04-agent-node-authoring-design.md`（Agent 自主节点编排与工作流修改能力设计：区分节点类型/节点实例/画布/工作流定义四层写入面；现状 10 个 canvas 工具、注册表 `sync_all` 缺口、`list_nodes` 缺参数契约、自定义节点仅 HTTP、已发布定义无 Agent 写口；拟新增 `canvas_list_nodes` 扩展/`node_schema`、`sync_nodes`、`custom_node_*`（L1/L2）、`workflow_definition_*`、环境预检与自愈闭环；含 RSI 复用边界（复用提案/回滚/评测与 EKB，不把 RSIOrchestrator 当节点修复调度器）、安全闸门、N0–N5 分期与每批红灯判据；**六项已拍板**：custom 默认 draft／已发布可直接改但先有安全版本可回滚／`env_requirements` 随 NodeDefinition／Agent 轮次编排／按任务批次一次审批／复用 RSI 基础设施与 EKB；**N0 交互门**：一句话需求先经 BuildSession 就绪门，缺信息/凭据走面板（secret 只写 SecretStore），构建中疑问/选择同样面板，未 ready 服务端拒绝写入；**N0/N1/N2/N3/N4/N5 已实施（2026-11-04：BuildSession/ask_user/构建门/面板/secret；节点参数与环境自描述；sync_nodes；node_schema；custom draft/批次激活；`workflows.safe_version` 基线/回填、`workflow_definition_get/update/duplicate`、`workflow_rollback/publish/execute`、定义校验与审计、DRAFT 草稿试跑；`node_env_preflight`、`workflow_repair` 自愈循环（DRAFT 隔离/RSI 快照与提案/EKB/5 轮/画布配置提交）、引擎内层 failed 不再假成功；B5 画布批量一次事务提交 `canvas_apply_batch`（失败整批不落盘/版本不变）；§12.4 交互回答后服务端自动拉起 Agent 回合（无聊天会话时降级前端提示）；批次补偿日志 + `build_batch_compensate`（跨 surface 半批可显式回滚）；换节点候选默认审批（`allow_replacements`））**；§9.1 实现细节已定（`safe_version` 走 workflows 加列／批次由 Agent 轮次创建／草稿用工作流 DRAFT 副本／自愈最多 5 轮／EKB 统一 `workflow_node_repair`）；§9.2 列 B1–B11 实施前阻塞点（BuildSession 触发、长等待 pending/resume、画布 staging、DRAFT 执行工具、批次原子性、迁移、前端 secret、权限、RSI 接线、真账号、分段提交））

`specs/2026-11-07-enterprise-source-connectors-plan.md`（企业源真连接器立项方案：兑现台账 §6-561/§6-564「另立项」——现状走查（REST 提交面→编译期校验→v34 配置表→映射→admission 唯一咽喉链路全景；`ingestBatch` 生产调用面为零、适配器注册表生产恒空，今天唯一喂行方式是 `FakeEnterpriseAdapter` 测试桩）；零第三方依赖约束下的候选取舍（以 `requirements.txt` 现值为准：CSV/TSV/JSON/JSONL 文件行源、目录轮询、SQLite 旁库只读挂接、HTTP 拉取（httpx 已在依赖清单且生产在用）进三批计划，Oracle/MSSQL/PG 直连、ERP SDK、Kafka/CDC 因驱动/外部服务违反六决策缓办并给未来放开约束的接法）；三批实施每批验收判据＋红绿落点 `tests/unit/knowledge/enterprise/`＋真后端 9527 活体验证路径；风险与回退（fail-soft 让路/大文件限流/编码方言不猜/增量重入幂等/与三时间戳 facts 源钟尾巴的对齐裁量）；三项待拍板各带影响面）

`specs/2026-11-07-wecom-chat-archive-history-source-plan.md`（企微聊天**历史消息**摄取方案，批 C7，**四项已裁：甲案＋A/B/C/D 各按推荐（2026-11-08），**C7a/C7b/C7c 已落格（台账 §6-584..588：凭据面/读取面与投影表/白名单与 worker 与水位读数/正文分档/媒体触发面）；页面读数与向导对齐＋统一私钥约定目录已落格（§6-589）、真 SDK 部署 live-verify 双态登记**：兑现 §2.4-3/C6 留下的「历史拉取缺口」一格——两条通道实状对照（现役捕获面只覆盖「机器人进群后回调可达」的消息 vs 会话内容存档按 `seq` 拉已购席位且已同意成员的会话）；唯一合规历史通道选型与明确不成立项（`get_groupmsg` 是应用群发记录不是成员历史、微信侧无官方通道；**HTTP/专区面已核**：ISV `chatdata/sync_msg` 对自建应用/代开发/第三方一律「暂不支持」，专区 `sync_msg` 官方写明「通过 SDK 调用」且只回元数据＋`service_encrypt_info` **不带正文** ⇒ 只有经典 C SDK 那一面能把正文带回本仓）；客户侧前置逐条给 health 可读形态（席位/**存档专用 Secret**（管理工具→聊天内容存档，非应用 Secret）/RSA **2048 位**密钥对与 `publickey_ver` 轮换/出口 IP 白名单/成员同意/**≤5 天窗口须定期拉**/专区 2026-06-15 起 90 天定期授权过期 errcode 48002——并写明「按席位与同意过滤的子集」不得报成全量）；架构**已裁甲案**：读取面与存档凭据归**通道层**、落 append-only 投影表、企业源侧仍零凭据只读（乙案适配器直持私钥被否，理由是复现第二套凭据生命周期线）；**解密链更正**：`GetChatData` 从 `seq+1` 起、`limit≤1000`、`≤4000 次/分钟`，`encrypt_random_key` base64→**RSA PKCS1**→交官方 `DecryptData` 出明文，**AES 半边在 SDK 内、本仓不实现**（初稿「扩展单源抄 AES」作废，只新增 RSA 半边落 `wechat_kf_crypto` 同模块）；`sdkfileid` 与捕获面 `media_id` 引用形态不同须点名、媒体走 `GetMediaData` 分片续传；**5 天硬窗口推翻「可回溯」前提** ⇒「历史」＝≤5 天＋本地累积、投影表从可选优化升为必需设施、`archive.backfill` 由「默认关」改**默认开**（不拉即永久丢）、隐私缓解只能靠落库前过滤、常驻周期须远小于 5 天且 health 报水位落后；量与节流（单轮 20×200＝4000 行是自我节流，与官方 4000 次/分钟不是一回事）；正文落点**已裁分档最小版**（facts 承结构化、条目链承正文——十万级行灌 facts 不可逆）；附件触发**已裁先只落引用**、媒体面另批；隐私/明文驻留/撤回不回改/删连接器不级联清除四风险与两挡回退；**§6.1 凭据面定形：配置只放指针**（`archiveSdkPath`/`archiveSecretEnv`/`archivePrivateKeys`＝版本→路径），理由是 `GET /v1/channel-config/{type}` 把 `extra` 原样回读、且新增封存键名要同步 `CREDENTIAL_KEY_NAMES`＋前端密码字段表＋11 语言（并发会话正在改 i18n）；私钥判据＝存在可读→RSA 2048→POSIX owner-only，**Windows 无权限位则如实点名 NTFS ACL 不假通过**；**退役恒假探测**：官方只分发 C 动态库（linux x86/arm、windows，v3.0 依赖 openssl 3.0）、**无官方 Python 包** ⇒ 仓内 `WeWorkFinanceSdk` 模块名不对应任何可安装件、那次 `importlib` 恒 ImportError，C7a 换原生库可达性探测并自写 `ctypes` 薄包装（仓内零先例、零新增 pip 件、不引第三方包装）；判据与假 SDK 夹具红绿落点按批分列＋无席位时双态登记；另顺手闭合 §6-576 留裁定项③（ingress env 名已在 `channel_ingress_queue.py:41` 常量化）、**撞车前置已解除**（`channels/wecom.py` 协议合规批落在 `534418c47`／台账 `353efcd50` §6-583）；**新增 §16 官方文档实证**（路径 91774/99968/97240/99670/101545，浏览器渲染取全文）＋**四条**被推翻前提的更正对照表）

`specs/2026-11-07-用户分组部门化与知识库分类隔离设计.md`（用户分组（`/v1/groups` 正主）部门化＋知识库自定义分类隔离：分类注册表 `knowledge_categories`、分组模型加 `allowed_categories/default_category/parent_group_id`（单亲树禁环）、分区停在部门根而子部门用分类路径并集收窄、登录签发 tenant claim 打通休眠的 tenant 分区键、执行点收在 `visible_items`/`can_view` 服务端单点（聊天召回与用户 API 双通道自动覆盖）、agent 绑组＋chat 部门根对账 403＋kb_builder 补 tenant 修断点、死端点 `/v1/user-groups` 退役、本体零 schema 改动＋三处既有 tenant 缺口顺手修、前端四页逐一对齐（GroupPage 树形＋分类绑定/EnhancedUserPage 所属分组/AgentFormPage 分组选择/KnowledgePage 分类源与导入分类）；六项拍板已裁（T-A..T-F，2026-11-07 全按推荐）；**A/B/C/D/E/F1/F2 七批已全部实施（2026-11-07），live-verify 发现并修复路由遮蔽与分类清单过滤两缺口，实施终态见文内 §7**）

`specs/2026-11-12-agent-reach-cli-内置工具接入与social_search死门修复.md`（agent-reach CLI 内置工具接入实施记录：跨平台内容直达（GitHub/雪球/Boss直聘/LinkedIn/小宇宙/B站/V2EX/YouTube/小红书/Reddit）以 CLI 桥接接入（`agent_reach_cli.py` 唯一集成面：argv 直传＋envelope 归一＋SSRF 门＋未装诚实指引），内置工具 `agent_reach` 三 mode（channels/read/action）落 schema 单源＋分派/执行体＋超时表 240s；**social_search 死门修复**——`run_doctor` 从幽灵库 import（`agent_reach.core`/`agent_reach.config` 两模块不存在）换走 CLI doctor，social_search 阶梯（不可得/未接入/未登录三读数互不同形，⑥ 乙案延续）；`social_exec.py` 与 `credentials.user_config_path` 退役；能力 owner 对照表（web_fetch/bilibili_search/youtube_transcript/v2ex_hot 四零依赖自实现保 owner 不动）；红→绿→live-verify 9527 五面验收；**在册尾巴 §6-591 已闭环（2026-11-12 退役批：后端三端点＋存储社交段＋前端段＋10 键 i18n 全拆，缺席守卫钉格）；§6-592 已接通（2026-11-12 接通批：rdp::endpoint 专用访问器＋/rdp-credentials 三端点＋RDP 卡＋12 键 i18n，platform_credentials/注册表随批退役）**）

`specs/2026-11-10-GB48000-3-本体建模符合性评估与补齐设计.md`（GB/T 48000.3-2026《标准数字化 第 3 部分：本体建模要求》符合性评估：适用性判定（标准管"标准本体"内容建模，通用平台不在强制范围，合规命题不成立）＋14 项机制对照（8 符合/4 部分/2 差距，逐项带文件:行号）＋五项补齐设计 G1–G5（Definition 描述项/数据属性五类型枚举/等价类语义/IRI 命名空间/标准本体领域包）＋G6 待核（OWL 导出 property 分支缺失）；P1–P3 三批切分共 ≈4.5 人日、每批红绿判据与验收口径；四项待拍板（external_iris 键语义、导出替换改附加的行为变更、明确不做清单、正式版文本核对约定）；设计先行未实施，按批点单）

`specs/2026-11-10-Ontology接入Agent五步对照评估与补全设计.md`（Ontology 作为业务语义层/操作约束层接入 Agent 的五步对照评估：对象建模✅/关系与逻辑建模✅/动作与权限建模半缺（权限厚、动作登记缺）/封装成工具❌核心缺失（内置工具 91 个知识本体相关 0，四动词门面是 REST 而非 Agent 工具，推理结论不进运行时）/运行反馈部分（写回通道缺）；补全设计 A1–A5——本体查询/校验/写入/推理四工具化（经 A6 tool_search 目录＋治理链）＋动作建模最小面（ontology_actions 声明表绑工具与风险档，不越 NeurFlow 领地）＋反馈闭环走查；P1–P3 三批 ≈3 人日，四项拍板（fact_submit 默认审批档/bound_tool 粒度/启用范围/不做清单）；设计先行未实施，按批点单）

`specs/2026-12-31-租户与权限单一执行点设计.md`（多租户/多 agent/ontology 权限分级的执行点单源化设计稿：`TenantScope` 值对象让租户分区仓储/查询构造器构造期必传；`TENANT_TABLE_REGISTRY`＋`auditTenantSql`（sqlglot AST，运行时 `TenantConnection` 与静态守卫共用）＋allowlist 棘轮禁裸 SQL；`AccessPolicy.decideAccess` 纯函数统一部门根＋分类白名单并集＋admin/APIKey/agent 属主与部门门，输出复用 `GovernanceDecision` 的 `PolicyDecision`（reasonCodes），`permission_mode` 模式变换归位同模块；`GovernanceDecision`/`PermissionMode` 下沉叶子枚举、`rbac.py` 退役、两份 `Permission` 合并 `permission_catalog.py`；Batch 0–4 分批（先行为兼容接线再知识域 `TenantScope` 落地再余量收口）、§6 守卫/allowlist schema/行为矩阵与红绿灯、§9 四项待拍板（legacy fail-open 保持、rbac 退役、无跨租户 scope、SQL 校验式而非自动改写））

`specs/2026-11-12-Ontology可运行世界模型补全设计.md`（对照"六器官＋World Runtime＋Simulation"文章框架的 2026-11-12 水平判定补全设计：Operational Ontology 已立有缺、Runnable World Model 未进入；六器官三扎实/两半缺/一缺＋Simulation 空白；工作包 W0–W12——asOf/knownAt 接线与 query_expander 先比后合退役、数值 qualifier 结构化（quantity 单源）、函数层（受限 AST 求值器＋ontology_functions 登记＋observe/enforce 物化＋推导账本 source_kind）、状态机＋事件桥＋interval 持续同步（has_state 约定＋validation 第六判）、Action 补 Precondition/Impact/State Change（ontology_act 门面转交 ToolExecutor 单管道）、Simulation（store 注入隔离副本＋diff 影响报告＋先演后决审计互链）、决策智能（第二轮对照评估缺口、D7 裁定必选：决策一等对象＋因果链＋判例检索，decision_ledger 单源＋v47 两表＋MCP 四工具＋hybrid source_kind 扩展，影响图并入下游闭包、策略门复用既有治理）、第三轮用户点单五项扩展——GraphRAG 工艺（十三种切块策略注册表＋标签传播层级社区＋global/drift 检索＋消解 blocking/语义去重补强＋冲突策略 term 数据化，合并历史与四策略已立只补强）、推理广度（递归 Datalog 已立原位补强 semi-naive＋Rete 内部求值策略槽＋rdflib 解禁只读 SPARQL 投影端点＋溯因只读反向搜索，D9 单事实源＋策略槽）、摄取广度（Unity Catalog/Snowflake/SAP OData 三 REST 连接器零依赖＋http_pull 接线清批 C3 欠账＋入站 webhook 幂等直落 admission，D10）、多语言存储（SQLite 权威＋九格式导出投影，D11 可换读面不可换写底＋SQL 水位边界/ERP vendor 数据化升级）、事后追责审计（五本台账只读聚合＋digest_chain 验证端点＋CSV 导出，不建第二审计存储）、前端 UI 七落点面 U1–U7（Studio 运行时第八分区五 tab／推理分区 SPARQL·溯因·策略扩展／KnowledgePage 切块策略·消解·冲突·社区检索／图工作台社区 overlay／源向导五新卡／导出格式四新卡／审计追责聚合·验证·CSV，全部现有页面扩展不建第二工作台，i18n 单源＋主题令牌＋vitest/vue-tsc 两门，W6 ≈5.5 人日）；P0–P10 十一批 ≈30.5 人日（P5/P6/P7/P8 仅依赖 P0 可并行、P9 依赖 P8、P10 依赖 P5）、每包红绿/红自证/live-verify 口径与实施 agent 执行清单；十一项拍板已裁（D1–D6/D8–D11 采纳推荐、D7 决策智能必选；2026-11-12）；§18 另登记三项工艺候选（导入面无损往返与 inert 姿态／工件级内容地址溯源／本体图性能预算门，Ontology-Playground 对照评估背景、按本仓缺口立题，不在已裁预算、启用另点单）；P0–P10＋C1–C3＋收尾 8 项已全部实施并推双远端（b5c768eed），§18 工艺候选仍按点单启用）



> 说明：`04-plans/` 的逐条登记在 [`docs/0-index/README.md`](0-index/README.md) 的「04-plans 实施计划」节，本节只收录跨领域入口与本目录内已归集条目。

### 2.11 安全与成本 / 测试框架（2026-11-19 增补登记）

- `docs/security/THREAT-MODEL-ATLAS.md` — 威胁模型图集（安全事实源）
- `docs/LLM_COST_CONTROL_SYSTEM.md` — LLM 成本控制系统说明
- `docs/README.md` — Neutesting 测试框架说明（测试规模读数核对基准 2026-11-19）

## 3. 已识别的重复/待合并项（下一步清理）

| 重复簇 | 建议 | 动作 |
|--------|------|------|
| `cognitive_graph_storage_architecture.md`（一步到位方案）↔ `cognitive-graph-storage-architecture.md`（分层设计 v1.0） | ⚠ 文件名仅连字符差异，但**内容不同**：前者为单步替换方案，后者为分层深度设计（基于 unified-storage-format-discussion） | **两篇均保留**，不可合并/删除 |
| 记忆升级 6 篇（`memory-system-upgrade-*` / `neurova-memory-system-upgrade-*` / `memory-nerf-*` / `nerf-memory-*`） | 以 `memory-system-upgrade-plan-final.md` 为 [权威] | 其余标注"已被 final 取代" |
| `thought-memory-upgrade-dev-doc.md` 与 Evocate 集群 | 归入记忆领域参考 | 链接到 2.1 |
| 与 | 一篇集成、一篇对比，保留两者 | 已分类 |

## 4. 文档管理规则（保持单一事实源）

1. **每个领域只允许一个 [权威] 文档**。新增事实必须更新权威文档，而非新建平行文件。
2. **历史/评审/对标类**保留原文件，但不得被当作事实源引用。
3. **禁止同名近似文件**（如连字符差异）。新建前先检索本索引。
4. **根目录不再堆砌**：新文档按领域落入 `docs/<领域>/` 子目录，并在本索引登记。
5. 本索引由人工/脚本在每次文档变更时同步更新；[`docs/INDEX.md`](INDEX.md) 是文档体系的唯一导航事实源。

---
最后更新：2027-01-02（本轮修订索引指向与登记；文档计数见第 2 节 `DOCS-FACTS` 生成区，不再手抄）
