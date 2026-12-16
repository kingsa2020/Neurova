# reference_aj（本体自进化五工作）vs Neurova：本体演化能力对照、缺口与借鉴候选（2026-12-16）

> **性质**：外部文章/论文研读 + 本仓代码现状对照 + 借鉴候选备稿（研究参考，不作事实源；未过评审前不动生产代码）。
> **参照对象**：代号 `reference_aj` = 微信公众号文章《本体ontology自进化是否可行？3点结论、3个阶段及5个代表工作梳理》（2026-12-13，<https://mp.weixin.qq.com/s/8ieVdLsE9cFm1J4z0pPQ2A>）及其梳理的五个工作——EvoOntology（arXiv:2609.15779，<https://github.com/ruc-datalab/EvoOntology>）、AutoSchemaKG（arXiv:2505.23628，<https://hkust-knowcomp.github.io/AutoSchemaKG>）、Evo-DKD（arXiv:2507.21438）、OntoExtend（arXiv:2607.17963，<https://github.com/dersuchendee/OntoExtend>）、Evontree（arXiv:2510.26683）。
> **研读快照与基线**：外部侧＝文章正文转述与其所附链接（未逐篇下载/复现论文与项目代码）；本仓侧＝工作树 `main` 基线提交 `f8b08c69f`（2026-12-16）逐条 `file:line` 核验，未做运行时实测。工作树另有无关在途改动（NeurUI 图谱/i18n、2026-12-14 主文件审计报告与两份索引），本文不涉及其内容。
> **证据声明**：研究参考不作事实源；本文只做机制对照与候选登记，不搬运任何第三方代码/提示词/命名。引用改码须按 [`AGENTS.md`](../../AGENTS.md) §1 修复教义（R1–R8）与 §5 提交纪律另行立项。
> **结论先行**：文章讲的不是“怎么自动改本体”，而是“改动的验收判据从哪来”。五个工作都在验收侧给自己上锁，没有一家给出完整可回滚的自动演化闭环；本仓 `neurova/knowledge/ontology/` 的治理面（基线/回滚/semver/三臂门禁/dry-run/审批/推导撤销/质量门）总体强于它们的共同短板。真正值得借鉴的是 5 条补丁（AJ-1..AJ-5），优先 AJ-1 外部判据接门禁、AJ-2 审计账接通常规写面。**不照搬**任何自动改公理、双流解码、自蒸馏闭环或 web 规模一次性 schema 诱导。

---

## 0. 一页结论

### 0.1 总体判定

1. 文章三结论：① 现在多数“自进化”只是把标注成本换成验证成本，判据（fitness）不在本体内部；② 瓶颈不是“能不能自动改”，而是“改动判据从哪来”，可用判据只有三类——可执行反馈、任务成功率、人工审批，前两类会过拟合已见失败；③ 本体应被当“策略”而非知识库：版本化、可审计、可灰度、可回滚；本体越大收益边际递减、一致性维护成本线性上升。
2. 文章把“本体演化”分三层：实例层（实体/事实增删改与冲突消解，最成熟）、模式层（新概念/关系类型/层级调整，最含糊）、公理层（约束与推理规则，基本没有可靠方案）；并指出三个被混用的问题——经典受控变更、LLM 从文本长本体、工程 schema 适配数据。当前最大缺口是“逻辑后果推导 + 变更传播到依赖方”，因为本体不记录依赖，下游 SQL/规则引擎/检索索引/报表口径都不在本体登记。
3. 五个工作各有侧重、共同短板在验收与治理（文章侧）：EvoOntology 最接近工程闭环（MCP 语义层 + 五步生命周期 + 同条件配对评估），但其“本体”是类型化语义图、无公理；AutoSchemaKG 能规模化但不增量、无去重/合并、无结构度量；Evo-DKD 用双解码 + 验证解决“编辑必须自带理由”；OntoExtend 用 CQ 驱动检索最小片段做增量扩展；Evontree 反过来用本体规则进化模型，自生成/自打分/自回灌有闭合风险。
4. 本仓现状（基线 `f8b08c69f` 静态读数）：`neurova/knowledge/ontology/` 共 64 个 Python 文件 / 15,398 行（递归含 `export/` 子目录），`tests/unit/knowledge/ontology/` 下 118 个测试文件。已跨三层：实例层（admission 咽喉 + 事实/主体）、模式层（术语/关系/父子/形状/上层本体）、公理/规则层（前向链/反向链/溯因/函数/状态机/动作/时间代数/SHACL）。治理与评估面完整度高于文章所述五个工作的共同短板，不应被“自进化”叙事带偏去重造一套。
5. 现场核验发现三处“建了没接/口径漂移”的真缺口（见 §0.4），恰好对应文章“本体即策略”的审计与传播要求；其中 AJ-1、AJ-2 建议列为 P1。

### 0.2 借鉴候选总表

| 编号 | 优先级 | 候选 | 依据（文章/工作） | 本仓落点 | 默认姿态 |
|---|---|---|---|---|---|
| AJ-1 | P1 | 候选门禁接外部任务判据（CQ 正确率/掩码补全配对评估 + 多轮漂移） | 文章结论①②；EvoOntology 配对评估；OntoExtend CQ 驱动；文章转述 OntologyBenchT3 过拟合警示 | `pipeline.checkGate`、`neurova/benchmark/cq_accuracy.py`、`ontology_completion.py`、`cq_matrix.py` | 默认旁路，仅门禁请求启用 |
| AJ-2 | P1 | 本体变更审计账接通常规写面 | 文章结论③“可审计”；Evo-DKD 编辑留痕启发 | `change_log.py`、`pipeline.py`、`term_registry.py`、`schema_suggester.py`、`relation_candidates.py`、`prototype_queue.py`、写端点 | 直接接线（只增行） |
| AJ-3 | P2 | schema 层编辑自带理由 + 证据锚点 + 交叉验证 | Evo-DKD：编辑必须自带理由并经一致性/事实交叉验证；本仓事实面与候选面已有先例 | `pipeline.run` 术语/规则提案、`prototype_queue.py`、`prototype_approval.py` | 先影子校验，后强制 |
| AJ-4 | P2 | CQ 驱动的 TBox 片段扩展通道 | OntoExtend：CQ→检索最小片段→LLM 生成缺片段→合回重索引 | CQ 规格/`cq_matrix.py`、`ontology_vector_index.py` 原子件、`schema_suggester.py` 审批流 | 手动触发，候选入既有审批流 |
| AJ-5 | P2 | 规则外推缺口挖掘（只读产候选/CQ） | Evontree 的规则外推找 gap 部分（不学自蒸馏闭环） | `rule_engine.py`、`backward_chaining.py`、`abduction.py`、`quality.py`、`audit.py`、`ontology_completion.py` | 只读工具/手动跑 |

### 0.3 不照搬清单（摘要）

自由自动增删公理；EvoOntology 的 Content/Schema/Tool 三层图存储与“第二套语义层”；AutoSchemaKG 的 web 规模一次性 schema 诱导（无增量/无去重）；Evo-DKD 的解码层双流 + 注意力门控；Evontree 的“模型生成→模型打分→回灌模型”自蒸馏闭环；把向量索引或外部图库当第二事实源。详见 §6。

### 0.4 顺带核出的本仓漂移（按核心原则第 7 条写影响面）

1. **变更审计账只有 rollback 在写**：`change_log.py:1-6` 自称“本体写面（terms/rules/shapes/pipeline/rollback）的每一笔变更落一行 before/after 快照”。但生产代码（`neurova/`）中 `ChangeLog(` 构造点只有 `pipeline.py:401`（`rollback` 内），生产代码中的 `log.append` 调用只有 `pipeline.py:416/442/453/468/477/491` 六处；其中仅 `pipeline.py:443` 带 `beforeJson/afterJson`（测试另行直接构造 `ChangeLog` 验证 append 语义，不算生产写面）。`pipeline.run`（`pipeline.py:181`）的术语/规则 upsert、`term_registry.register/declarePartial/dropTerm`（`term_registry.py:228/427/646`）、schema 建议审批（`schema_suggester.py:369`）、关系候选审批（`relation_candidates.py:120`）、原型审批（`prototype_queue.py:126` → `prototype_approval.py:15`）均不写该账。端点写面有 `_landActivity`（`neurova/api/endpoints/knowledge_ontology_common.py:45`）活动留痕，但 `ontology_change_log` 的 before/after/reason/baseline_id 结构化审计缺常规写入；`accountabilityQuery`（`accountability.py:4-5` 五账聚合，`:35-37` 读 change_log，`:62` `_fromChangeLog`）因此只能在回滚场景看到 change_log 事件。**影响面**：追责读面 CQ-25（`docs/specs/2026-11-05-ontology-cq.md`）与“谁在什么时候把什么改成了什么”的可对账性。接通后写入路径会在同一写面记 actor/action/target/before/after/reason/baseline；不接通的代价是审计账名不副实、回滚外的变更只能从通用活动表间接查。**候选**：AJ-2。
2. **四态影响预标注零生产消费**：`semver.impactOfDiff`（`semver.py:65`）是纯函数，有单测（`tests/unit/knowledge/ontology/test_mappingTransformAndImpact.py`）与教程（`docs/03-user-guide/ontology-3-versioning.md:79-99`），但生产代码（`neurova/`）无调用；`GET /ontology/pipeline/diff`（`knowledge_ontology_pipeline.py:194`）返回 `pipeline.diff()` 原始结果，未附带 impact 字段。**影响面**：该函数本应把 terms/rules diff 翻译成 breaking / needs_remap / needs_reextraction / needs_rule_build，供审批与下游传播消费；不接线时变更审批与下游动作提示缺一层，只剩 `term_registry.impactOf`（`term_registry.py:665`，删除阻塞用）与 diff 原始差异。**候选**：随 AJ-1/AJ-2 一并接通，不另立新体系。
3. **CQ 规格静态列与动态读数不一致**：`docs/specs/2026-11-05-ontology-cq.md` 表内 CQ-01/02/03/05/10 五行 `accuracy_state=unevidenced`（`:35-39`、`:44`），而 O1 动态读面 `cqTraceRowsWithAccuracy`（`cq_matrix.py:438`）在生产 default 报 `measured 25/25`（提交 `06d74ca87` 提交信息与 `reference_ai` 报告 §10 记，本轮未复跑）；规格规则 5（`:72-73`）说该列与 `status` 分开维护但静态列未跟动态更新。**影响面**：仅文档/索引读者口径漂移，产品读数不受影响；按“本表是 CQ 唯一事实源”的定位应回填或显式标注“运行时覆盖”。**候选**：文档回填（非生产代码改动）。

> **修复回执（2026-12-16，提交 `06014006b`）**：以上三处已按教义修复——写咽喉（`OntologyTermRegistry`/`ForwardChainingEngine`/`ShapeRegistry`）统一落 `ontology_change_log`（含 `pipeline.run` 已应用项与 `baseline_id`、`rollback` 全类型 before/after 快照、审批桥/写端点/导入透传 actor/reason，内置种子不落账）；`pipeline.diff` 附带 `impactOfDiff` 四态预标注（diff 端点自动回传）；CQ 规格五行回填 oracle 口径与 `measured` 并加守卫。红/绿灯、A/B 与真后端 live-verify 证据见该提交正文。

---

## 1. 文章要点梳理

> 以下外部侧事实全部来自文章正文（2026-12-13）的转述；文章提到但未展开的 SecureGARD、DIAL-KG、OntologyBenchT3 仅作旁证，本文未核原文、不作为借鉴依据。

### 1.1 三条结论

1. **“自进化”多数把标注成本换成了验证成本**：本体要改得有人判断改得对不对；若这个判断不比人工维护便宜，闭环在经济上不成立。EvoOntology 的配对评估、SecureGARD 的 held-out+冻结、DIAL-KG 的演化意图评估都在给自己上锁，没人敢做真正自由的本体演化，因为判据（fitness）不在本体内部。
2. **瓶颈是判据从哪来**：可用判据只有三类——可执行反馈（SQL 跑不跑得通、约束是否被违反）、任务成功率、人工审批。前两类会过拟合到已见失败（文章引 OntologyBenchT3），第三类没省成本。
3. **本体是策略而非知识库**：知识库可以长，策略必须版本化、可审计、可灰度、可回滚；“本体越大越好”是错误假设，实际收益边际递减、一致性维护成本线性上升。

### 1.2 三层演化与三个被混用的问题

| 层 | 对象 | 文章判断 |
|---|---|---|
| 实例层演化 | 实体、事实、关系增删改与冲突消解（KG evolution） | 技术最成熟，代表是 EvoKG/EvoReasoner 一条线 |
| 模式层演化 | 新概念、新关系类型、层级调整 | 这才是严格意义的“本体自进化”，也最含糊 |
| 公理层演化 | 约束与推理规则 | 基本没有可靠方案 |

文章另指出三个问题共用“ontology evolution”一个名词但互不回答：① 经典本体演化（2000 年代：变更发现、变更传播、版本一致性；LLM 只是把“发现变更/提出变更”自动化，治理问题没变）；② LLM 时代“如何从文本中长出本体”；③ 工程实践“schema 如何适配数据”。缺口集中在“逻辑后果推导”与“变更传播到依赖方”两格；传播几乎无人做，因为本体不记录依赖，下游 SQL、规则引擎、检索索引、报表口径不在本体登记，需先建跨系统依赖图（工程问题，不是模型问题）。

关键不对称：LLM 生成候选概念的成本趋近于零，判断一个概念该不该进本体的成本趋近于无穷大 → 系统瓶颈必然在验收环节，而非生成环节。

### 1.3 五个代表工作（文章转述摘要）

1. **EvoOntology**（《EvoOntology: A Self-Evolving Ontology Layer for Data Agents》，arXiv:2609.15779，<https://github.com/ruc-datalab/EvoOntology>）
   - 问题：data agent 面对异构表/文件/库时的 agent–data gap；人工 semantic layer 会过期，全量注入耗 context。
   - 机制：本体做成 MCP server，分三层——Content（Term/Mapping/Constraint/Evidence 四类节点的类型化语义图）、Schema（字段与允许关系模式）、Tool（browse_semantics / resolve_semantics 按需取，不整包注入）；生命周期五步 Build→Use→Evolve→Evaluate→Publish or reject；演化约束三件叠加——编辑必须 typed、必须经轨迹归因定位到 Content/Schema/Tool 之一、必须与 Parent 在同数据/同 agent/同解码参数/同交互预算下配对比较，赢了才发版。
   - 局限：类型化语义图无 DL 语义/公理/推理机，未碰公理层；评测是单轮演化后的终态，无连续 N 轮漂移曲线。
2. **AutoSchemaKG**（《AutoSchemaKG: Autonomous Knowledge Graph Construction through Dynamic Schema Induction from Web-Scale Corpora》，arXiv:2505.23628，<https://hkust-knowcomp.github.io/AutoSchemaKG>）
   - 机制：不预设 schema；两阶段——LLM 同时抽实体与事件三元组（事件当一等公民），再用 conceptualization 把实例归纳成语义类别反向生成 schema，并在看似无关的信息间建立语义桥。产物 ATLAS-Wiki / ATLAS-Pes2o / ATLAS-CC；文章称 5000 万+ 文档、9 亿+ 节点、59 亿边。
   - 局限：一次性诱导不是持续演化（语料变了要重跑）；无增量更新；schema 质量只能通过下游 QA 间接反映、无结构度量；产出轻量 schema（类别+关系）非 OWL 本体、逻辑一致性无从校验；概念归纳质量完全由 LLM 决定，没有去重/合并的独立机制。
3. **Evo-DKD**（《Evo-DKD: Dual-Knowledge Decoding for Autonomous Ontology Evolution in Large Language Models》，arXiv:2507.21438）
   - 机制：LLM 内设两个解码流——结构化流只输出本体元素（类插入、关系断言、OWL/RDF 公理，词表限制在本体元素内），非结构化流输出自然语言理由；注意力门控算权重 α_t 决定每步偏向；编辑连同理由进验证模块（一致性检查 + 理由与事实交叉验证），通过才写库，写库后再影响下一轮推理形成闭环。
4. **OntoExtend**（《OntoExtend: A Framework for Requirement-driven and Scalable Ontology Extension with LLMs》，arXiv:2607.17963，<https://github.com/dersuchendee/OntoExtend>）
   - 机制（CQ 驱动增量扩展）：OntologyRetriever 把本体拆成 OntologyElement（IRI、label、comment、domain/range、父子关系、Turtle 片段），向量化进 FAISS，按 CQ 检索最小相关片段；OntologyExtender 把 CQ+片段喂给 LLM 生成缺失片段；OntologyIntegrator 把片段合回本体，前一轮片段可重新索引供后续 CQ 复用。
5. **Evontree**（《Evontree: Ontology Rule-Guided Self-Evolution of Large Language Models》，arXiv:2510.26683）
   - 机制（反向：用本体规则进化模型）：把模型当“原始本体源”；15 个医学根概念自顶向下生成至少三层 subclass/synonym 树（文章称约 1 万条三元组）；困惑度置信 + Youden index 标定阈值；两条规则做一致性检测与外推（R1 synonym+subclass 传递、R2 subclass 传递）；外推后仍低于阈值的 gap 三元组自蒸馏成 QA 回灌微调。结果：Llama3-8B-Instruct 与 Med42-V2 医学 QA 最高 +3.7%。
   - 局限：只有 2 条规则、2 种关系，非分类关系未覆盖；单域验证；真值来自模型自己的输出经规则外推（生成—打分—回灌），无外部真值，存在自我强化错误的闭合风险。

---

## 2. 本仓本体栈现状（基线 `f8b08c69f` 代码实地盘点）

> 路径约定：本节未写全路径的 `.py`，除注明外均位于 `neurova/knowledge/ontology/`；`/ontology/*` 端点模块位于 `neurova/api/endpoints/`；`admission.py`、`event_abox.py`、`ontology_vector_index.py` 等基础模块位于 `neurova/knowledge/foundation/`（首次出现时写全路径）。

### 2.1 规模与分层

- 规模：`neurova/knowledge/ontology/` 64 个 `.py` 文件、15,398 行（递归，含 `export/`）；`tests/unit/knowledge/ontology/` 118 个测试文件。
- 相关模块：`neurova/knowledge/foundation/`（admission、event_abox、ontology_vector_index、subject_recall 等）、`neurova/knowledge/verifiability.py`、`neurova/benchmark/cq_accuracy.py`、`neurova/benchmark/ontology_completion.py`、`neurova/mcp_ontology_server.py`。

按文章三层映射：

| 层 | 本仓主要落点 | 说明 |
|---|---|---|
| 实例层 | `neurova/knowledge/foundation/knowledge_facts.py`、`admission.py`、`event_abox.py`；`neurova/knowledge/ontology/relation_candidates.py`、`schema_suggester.py` | 事实/主体/事件 ABox、写入唯一咽喉、关系候选与 schema 建议 |
| 模式层 | `term_registry.py`、`upper_lite.py`、`shapes.py`、`shacl_runtime.py`、`validation.py`、`pipeline.py`、`semver.py`、`knowledge_pack*.py` | 术语/关系/父子/别名/定义域值域、upper-lite 七类、SHACL 形状、流水线与版本 |
| 公理/规则层 | `rule_engine.py`、`backward_chaining.py`、`abduction.py`、`rete_network.py`、`temporal_algebra.py`、`function_engine.py`/`function_registry.py`、`state_machine_registry.py`、`action_registry.py`/`action_runtime.py`、`simulation.py` | 前向链/传递闭包/semi-naive/Rete、反向链 missing premise、溯因、Allen 时间代数、函数层、状态机、动作前置、推演 |

### 2.2 写入咽喉、版本与治理

- **事实写入**：走 admission 唯一咽喉（`admission.py:256` `KnowledgeAdmissionGate`，`:366` `admit`，`:310` `_checkVerifiability`；逐字可核校验落 `verifiability.py:100` `find_violations` / `:110` `verifiabilityState`）。写入前结构校验 `validation.py:16` 六规则（`domain`/`range`/`parentConsistency`/`disjoint`/`cardinality`/`requiredProps`）；SHACL 语义走 `shapes.py:54` `ShapeRegistry` 与 `shacl_runtime.py:31/77/124`（`shaclMode` / `validateShapesRuntime` / `admissionShaclCheck`）。
- **模式写入/成版**：`pipeline.py:181` `OntologyPipeline.run`——先全量 dry-run（`dryRunFactCandidates`，`pipeline.py:67`），任一 violation 整批拒绝；再应用 termUpserts（`declarePartial`，`term_registry.py:427`）与 ruleRegistrations；最后写 `knowledge_baselines` 快照（terms/rules/shapes，`created_by`/`reason` 落库）。**注意**：事实本身不经 `run` 落库，只做 dry-run 门禁；事实写入仍走 admission 咽喉。
- **回滚**：`pipeline.py:378` `rollback`——按基线逐字恢复 terms/rules/shapes、删除快照外项（删除前过 `term_registry.impactOf`，被引用不删并进审计 reason）、`fireAll` 重推、按 `derivation_ledger` 精确撤销受影响推导；失败整批不落半态（`_rollbackApplied` 见 `pipeline.py` run 的异常分支）。
- **三臂门禁**：`pipeline.py:560` `checkGate`——臂1 基线在现库 dry-run；臂2 克隆副本（sqlite backup）内应用术语/规则假设、注入候选事实（`_CheckGateAdmission`，`pipeline.py:502`）、引擎到不动点、按同一验证器复验 post-state；臂3 基线重放（确定性对照，漂移即 fail）。门禁只读、零生产写、不落台账。端点：`POST /ontology/check-gate`（`knowledge_schema_suggester.py:235`，`agentId` 固定传 `"default"`，租户取 `_tenantOf(current_user)`，见 `:251-252`）。
- **审批与证据哈希**：关系候选 `relation_candidates.py`（`record:72`、`approve:120`、`reject:146`）与 schema 建议 `schema_suggester.py`（`SchemaSuggester:214`、`runForSource:242`、`decideSuggestion:369`）带 `evidence_hash`（v54；关系候选 `:50/161`，schema 建议 `:58/389-398`），审批请求须回带同一哈希。原型候选 `prototype_queue.py`（`enqueueCandidates:62`、`approveQueuedCandidate:126`、`rejectQueuedCandidate:224`）经 `prototype_approval.py:15` `approvePrototype` 落术语；候选字段含 `suggestedLabel/support/purity/source`（`:89-93`），无 evidence_hash/理由锚点。
- **版本与影响**：`semver.py:14` `isSemver`、`:31` `bumpVersion`（major/minor/patch）、`:65` `impactOfDiff`（四态预标注，见 §0.4 零生产消费）。`term_registry.py:665` `impactOf` 供删除阻塞与 `/ontology/impact`（`knowledge_ontology_write.py:132-140`、`:207`、`:427`）使用。
- **变更审计**：`change_log.py:34` `ChangeLog`（`:47` `append`，只追加、无 delete/purge）；读取方 `accountability.py:62` `_fromChangeLog`。写入覆盖缺口见 §0.4 第 1 条。

### 2.3 推理、ABox 与计算

- 规则引擎：`rule_engine.py:139` `ForwardChainingEngine`；策略闭集 `full_replay`/`rete`/`rete_network`（`:85`）；`fireAll:570`、`fireFor:635`、`transitiveClosure:1216`；Rete 网络在 `rete_network.py`。
- 反向链/溯因：`backward_chaining.py:58` `proveGoal` 返回 `proved/steps/missing`（缺前提 `missing` 契约见 `:69-72`；`_proveGround` 内 `:194` 记 `unproven`）；`abduction.py:85` `explainGoal`。
- 账本与撤销：`derivation_ledger.py:53` `DerivationLedger`（`retractAllDerivedFrom:229`、`retractRuleVersion:255`、`retractAllFromRule:272`）；`inference_ledger.py:34`（反事实回放 `replayCounterfact:98`）；`decision_ledger.py:80`（决策、链接、因果闭包 `traceDecisionChain:206`、判例 `findPrecedents:252`）。
- 数值/过程/推演：`function_engine.py`、`function_registry.py`、`state_machine_registry.py`、`action_registry.py`/`action_runtime.py`、`temporal_algebra.py`、`simulation.py:122` `runSimulation`（克隆副本、生产零写，台账一行可关 `recordLedger`）。
- 上层本体与事件：`upper_lite.py:24` `UPPER_LITE_TERMS`（`Event:40`、`hasParticipant:49`、`hasTime:51`，挂 BFO/OWL-Time 仅作 externalIris 导出映射）；事件 ABox 投影 `event_abox.py:49` `eventKeyFor`、`:113` `buildEventCandidates`、`:304` `projectEventAbox`，由 `graph_bridge.py:755` 接线；开关 D-24 默认 `on`（`defaultOffFlags.py:109-111`，2026-12-06 翻默认）；事件事实 `record_kind='event'`，普通读面默认排除（`knowledge_facts.py:1643`）。
- 互操作/导出：`export/`（graph_exchange、jsonld、owl、prov、shacl）、`turtle.py`、`rdf_import.py`、`sparql_query.py`、`ossie.py`；知识包格式与封包在 `knowledge_pack.py`（formatVersion 1/2、内容摘要、限额）与 `knowledge_pack_import.py`/`knowledge_pack_export.py`。

### 2.4 获取、归纳与候选

- 目录→术语/关系建议：`schema_suggester.py`（`runForSource:242`）从 schema 目录产 term 建议（规则基线 + 可选 LLM 精化，失败回退确定性）与外键边关系候选（复用 `relation_candidates` 审批面）；审批 `decideSuggestion:369` 写术语/回执（不写 change_log，见 §0.4）。
- 未登记关系词形：`relation_candidates.py`（抽取侧未登记关系只入候选、不写事实；批准走注册表回填 promoted_term_id）。
- 概念原型：`label_codebook.py`（本地嵌入 + 确定性 kmeans，高纯簇产出候选 → `prototype_queue`；`labelCodebookCandidates:131`、`buildLabelPrototypes:196`；端点 `knowledge_observability.py:281`）。
- 事件：`event_abox.py`（上文）；事件词表在上层本体；schema 归纳目前不消费事件三元组（文章 AutoSchemaKG 的可借鉴点之一，见 §3.2）。
- 知识包/领域包：`knowledge_pack.py`、`knowledge_pack_import.py`、`knowledge_pack_export.py`、`domain_pack.py`、`bulk_load.py`；开关 D-25（`defaultOffFlags.py:113-115`）默认 `off`。

### 2.5 读取与按需语义面

- MCP：`mcp_surface.py:23` `CURATED_TOOLS`（24 条登记，allowlist + when_to_use）；`mcp_ontology_server.py` 工具：`ontology_query:202`、`ontology_validate:287`、`fact_submit:318`、`ontology_sparql:384`、`ontology_abduce:406`、`ontology_community_search:424`、`graph_search:453`、决策四件 `:504-576`、`ontology_simulate:592`、`ontology_act:632`、`ontology_state:685`、`ontology_compute:731`、`ontology_derive:758`、`ontology_answerability:829`、`ontology_readiness:854`（另有 team/project 工具）。形态上等价于 EvoOntology 的 Tool 按需取，但不是其 Content/Schema/Tool 三层模型。
- 覆盖预检与就绪：`answerability.py:106` `assessAnswerability`（词面匹配，LLM 实体抽取可选；向量召回未冒充）；`readiness.py:25` `knowledgeReadiness`（knowledge/data/model 三就绪，modelProbe 默认关）。端点 `knowledge_observability.py:559/637`。
- 向量索引：`neurova/knowledge/foundation/ontology_vector_index.py:57-61` 仅三个集合 `ontology_subjects` / `ontology_facts` / `ontology_historical`；`OntologyVectorIndex:110`；嵌入文本 `subjectEmbeddingText:79` / `factEmbeddingText:91`；同步 `:363-365`。接线 `neurova/knowledge/foundation/subject_recall.py:79/208`（语义种子召回，D-22 默认 `shadow`，`defaultOffFlags.py:99-102`）与 `neurova/knowledge/foundation/temporal_rewrite.py:93`（历史集合）。**未索引 TBox 术语/规则/形状**。

### 2.6 评估与读数

- CQ 规格：`docs/specs/2026-11-05-ontology-cq.md`（CQ 追溯矩阵在 `:31` 起，表头 `:33`，25 条 CQ；规则 5 在 `:72-73` 定义 `expected`/`accuracy_state` 与运行时口径）。元数据与产品探针在 `cq_matrix.py`（`CqTraceRow:287`，`cqTraceRowsWithAccuracy:438`，`cqTraceRows:477`）。
- O1 正确率 oracle：`neurova/benchmark/cq_accuracy.py:1895` `evaluateCqAccuracy`（独立 Python/SQL oracle 对拍；覆盖 25 条 CQ；生产 default `measured 25/25` 见提交 `06d74ca87` 提交信息，本轮未复跑）。掩码补全读数：`neurova/benchmark/ontology_completion.py:22/51/60`（`summarizeCompletion` / `reliabilityOf` / `derivedClosure`；指标 `exactRecall`/`partialRecall`/`missingPremiseRate`/`leakRate`）。
- 质量与缺口：`quality.py:35` `ontologyQualityReport`（OOPS 子集指标）、`:210` `qualityGateCheck`（阈值 `min_coverage`/`max_findings`/`max_orphan_rate`）；`audit.py:42` `auditOntologyCoverage`（覆盖/断引用/冲突/积压/歧义五类只读审计，端点 `knowledge_observability.py:583`）。
- 关键事实：以上评估读数**均未接入** `checkGate` 的发布判定；`checkGate` 目前只有结构违规/重放稳定性判定（§2.2）。

---

## 3. 逐工作对照

### 3.1 EvoOntology：运行期语义层自演化

- **对方机制**：MCP 语义层三层（Content/Schema/Tool）+ 五步生命周期 + typed edit + 轨迹归因 + 同条件配对评估后发布；本体是类型化语义图，无公理/推理。
- **本仓已有**：MCP 本体 server 与 curated allowlist（`mcp_surface.py:23`、`mcp_ontology_server.py:202+`）等价于“Tool 按需取”；类型化编辑走 `term_registry.register:228`（结构非法在写入处拒）+ `validation.py:16` 六规则 + shapes；发布治理有 dry-run 整批拒绝、基线快照、回滚、三臂门禁（§2.2）。事实写入有逐字可核闸与 assertions/activities 血缘（`admission.py:310/366`、`verifiability.py:100/110`）。
- **缺口/可借鉴**：
  1. **配对评估未进门禁**：`checkGate` 只验 violation/重放漂移，无“候选上线后任务成功率是否更好”的 fitness；本仓已有 CQ 正确率 oracle 与掩码补全指标，可接成同数据/同 agent/同预算的配对评估（AJ-1）。当前 `check-gate` 端点把 `agentId` 写死 `"default"`（`knowledge_schema_suggester.py:251`），接配对评估时需一并解决。
  2. **轨迹归因缺入口**：本仓候选来自 schema 目录、抽取关系词形、聚类（§2.4），没有从失败查询/低 coverage 轨迹反推候选的通道；`answerability.py:106` 与 `readiness.py:25` 的读数是现成归因入口，可把“低 coverage 的问题”记成带查询轨迹引用的候选（可与 AJ-4 合并）。
  3. 对方五步生命周期的 Evaluate 是单轮终态，无可借鉴的 N 轮漂移测量——本仓若做 AJ-1，应补该读数（文章亦点名此局限）。
- **不照搬**：三层图存储与另一套语义层；本仓 `ontology_terms`/`knowledge_facts` 已是唯一事实源，MCP 工具面只做转交（`mcp_ontology_server.py` 头部声明“接线不是第二实现”）。

### 3.2 AutoSchemaKG：从语料一次性长出 schema

- **对方机制**：无预设 schema；实体+事件三元组 → conceptualization 归纳语义类别反向生成轻量 schema；规模大，但一次性、无增量更新、无独立去重/合并、无结构度量；产出不是 OWL 本体。
- **本仓已有**：
  - 事件一等公民：`upper_lite.py:40/49/51` Event/hasParticipant/hasTime + `event_abox.py`（`eventKeyFor:49`、`buildEventCandidates:113`、`projectEventAbox:304`，`graph_bridge.py:755` 接线，D-24 默认 on）；事件事实 `record_kind='event'`。
  - 概念归纳半条：`label_codebook.py` 本地嵌入 + 确定性 kmeans 高纯簇 → 原型候选，审批才落本体（`labelCodebookCandidates:131`、`buildLabelPrototypes:196`）。
  - schema 建议：`schema_suggester.py:242` 吃表目录产术语建议与关系候选（LLM 可选精化、失败回退确定性）。
  - 去重/合并与结构质量强于对方：术语词形归一/别名唯一、`identityKeys`、主体合并/blocking（`neurova/knowledge/identity/entity_blocking.py` 等）、`quality.py` 的 OOPS 子集与质量门。
- **缺口/可借鉴**：① 把“事件实例 → 归纳概念/关系模式”接进 schema 归纳（当前 `event_abox` 只写事件事实，`schema_suggester` 只吃表目录）；② 开放文本上的概念归纳与跨域语义桥目前只有聚类 + LLM 命名，可评估是否值得做（先看 AJ-4 的 CQ 驱动扩展是否足够）；③ 概念去重/合并可复用现有 `relation_candidates`/`schema_suggester` 去重与别名口径，不另造。
- **不照搬**：web 规模一次性重跑与无增量设计；轻量 schema 代替 OWL 的做法（本仓已有上层本体与导出映射）；其无去重/无结构度量的缺陷无需重复。

### 3.3 Evo-DKD：编辑必须自带理由

- **对方机制**：双解码流（结构化本体元素 vs 自然语言理由）+ 注意力门控 α_t；编辑连同理由过验证模块（一致性检查 + 理由与事实交叉验证）才写库。
- **本仓已有**：
  - 事实面：admission 逐字可核闸（`verifiability.py:100/110`，`admission.py:310/326`）+ assertions/activities 血缘（`foundation/`，CQ-08 oracle）。
  - 候选面：`relation_candidates.py:50/161` 与 `schema_suggester.py:58/389-398` 已有 `evidence_hash` 审批绑定（v54）；`change_log.py:25` 有 `reason` 列；`decision_ledger.py:95` 记录决策依据/选项（`traceDecisionChain:206`、`findPrecedents:252`）。
  - 结构校验：`validation.py:16`、`shapes.py:54`、`shacl_runtime.py:77/124`。
- **缺口/可借鉴**：schema 层提案（`pipeline.run:181-190` 的 termUpserts/ruleRegistrations 只收 `createdBy`/`reason`；`prototype_queue.py:89-93` 只有 source/support/purity）没有强制 rationale + 证据锚点（源条目/事实 id/CQ id），也没有“理由与事实交叉验证”。可落 AJ-3：提案必带理由与证据引用，dry-run/门禁里做交叉校验，审批面展示；同时可把 `reason` 落进 `change_log`（与 AJ-2 合并设计）。`pipeline.run` 的 `reason` 只进基线表（`pipeline.py:276`），不逐一绑定到单个术语/规则变更。
- **不照搬**：解码层双流 + 注意力门控（模型训练/推理架构级改造，不在本仓问题域）；本仓是 prompt/验证链路线。

### 3.4 OntoExtend：用 CQ 驱动增量扩展

- **对方机制**：CQ 作为需求；OntologyRetriever 把 OntologyElement（IRI/label/comment/domain-range/父子/Turtle 片段）向量化，按 CQ 检索最小相关片段；Extender 生成缺失片段；Integrator 合回并重索引，供后续 CQ 复用。
- **本仓已有**：CQ 单一事实源（`docs/specs/2026-11-05-ontology-cq.md`，25 条；`cq_matrix.py` 探针与 O1 正确率读数）；向量索引与 ANN 原子件（`ontology_vector_index.py`、`vector_ann.py`、`vector_shard_io.py` 等）但只覆盖主体/事实/历史集合（`ontology_vector_index.py:57-61`），不覆盖术语/规则/形状；扩展路径是目录驱动（`schema_suggester.py`）、聚类驱动（`label_codebook.py`）与人工提案（`pipeline.run`）。
- **缺口/可借鉴**：新增 CQ 驱动的 TBox 片段扩展通道（AJ-4）：CQ → 检索最小术语/关系/规则/形状片段（带 domain/range/父子/定义）→ LLM 产缺片段 → 人工审批（复用现有候选表/审批流，不另造第二套）→ `pipeline.run` 合回 → 更新索引供后续 CQ 复用。这同时服务“本体超出上下文”的生成侧（读取侧已有 MCP curated 按需面）。
- **不照搬**：FAISS 具体实现（本仓有向量原子件）；把向量库当第二事实源（术语表仍是唯一事实源）。

### 3.5 Evontree：反过来用本体规则进化模型

- **对方机制**：模型当本体源生成 subclass/synonym 树；困惑度置信 + Youden 阈值；两条规则外推找 gap 三元组；自蒸馏成 QA 回灌微调；局限为 2 规则/2 关系、单域、自生成→自打分→自回灌闭合风险。
- **本仓已有**：规则引擎（`rule_engine.py:570/635/1216`）、反向链 missing premise（`backward_chaining.py:58/69-72`）、溯因（`abduction.py:85`）、推导账本（`derivation_ledger.py:53/229/255/272`）、推演（`simulation.py:122`）、质量/缺口审计（`quality.py:35`、`audit.py:42`）、掩码补全读数（`ontology_completion.py:22/51/60`，含 `missingPremiseRate`/`leakRate`）、独立 oracle（`cq_accuracy.py:1895`）。
- **缺口/可借鉴**：做“规则外推缺口挖掘”（AJ-5）——从低置信/不可推导/缺前提的三元组出发，产出候选事实/CQ/校验题（入既有 `prototype_queue`/`relation_candidates` 或 CQ 表，仍走人工审批）。置信阈值标定可参考 Youden（用已标注 oracle 数据校准），但须外部 oracle 守底。**反向用法**（用本体规则指导模型自进化）属于 RSI 域，不在 ontology 本体域内立项。
- **不照搬**：自蒸馏闭环（模型生成→模型打分→回灌）；本仓坚持独立 oracle + 人工审批。

---

## 4. 跨工作主线：文章三结论 × 本仓

### 4.1 判据从哪来（文章结论①②）

| 判据类 | 本仓现状 | 缺口 |
|---|---|---|
| 可执行反馈 | 强：`validation.py:16` 六规则、`shapes.py`/`shacl_runtime.py`、`quality.py:210` 质量门、`pipeline.py:560` 三臂门禁（violation/重放/后状态） | 仅验“不违规/不退步”，不验任务收益 |
| 任务成功率 | 有测量：`cq_accuracy.py:1895`（25 CQ 独立 oracle，生产 default 25/25，提交 `06d74ca87`）、`ontology_completion.py:22+`（掩码补全）、CQ 矩阵读数（`cq_matrix.py:438`） | 未接入任何候选发布判定；无多轮漂移曲线；`checkGate` 无 fitness 参数 |
| 人工审批 | 强：`prototype_queue.py`、`relation_candidates.py:120`、`schema_suggester.py:369`、`change_log` 只追加 | 常规写面审计账没接通（§0.4 第 1 条）；schema 提案缺强制理由/证据（AJ-3） |

**判断**：本仓天然站在“验收侧”，与文章第一结论同向。AJ-1 的关键不是再建评测，而是把既有读数接成门禁的一票，并防止过拟合（保独立 oracle、用 held-out/配对基线，不把“已见失败集”当 fitness）。

### 4.2 本体当策略（文章结论③）

| 策略属性 | 本仓现状（证据） | 备注 |
|---|---|---|
| 版本化 | `semver.py:14/31`；基线快照 `pipeline.py:181` 写 `knowledge_baselines`（terms/rules/shapes） | semver 是纯函数工具；`ontology_terms` 有 `version` 列（`term_registry.py:64`）但未见独立版本历史表；`impactOfDiff` 零生产消费（§0.4） |
| 可审计 | `change_log.py:34/47` 表结构含 before/after/reason/baseline_id；`_landActivity` 有活动留痕 | **常规写面未写 `ontology_change_log`**（§0.4 第 1 条） |
| 可回滚 | `pipeline.py:378` rollback：逐字恢复 + impact 阻塞删除 + 推导精确撤销 + `fireAll` 重推 | 强于文章五工作；回滚自身写 change_log（仅 term restore 带快照） |
| 可灰度 | `defaultOffFlags.py:91-115`：D-20/21 抽取契约/数字接地 shadow、D-22 种子召回 shadow、D-23 共享扩展 shadow、D-24 事件 ABox on、D-25 知识包 off | 能力级开关；**未见本体版本级灰度分流**（按版本/按租户比例路由新本体） |
| 控规模/一致性成本 | `quality.py:35/210`（一致性/简洁/孤儿/悬空引用/覆盖度）、`audit.py:42`（缺口审计） | 有门可作为“越大越差”的制衡，但未与发布硬挂钩 |

### 4.3 层与变更传播（文章的“第 4 格”）

- **层覆盖**：本仓跨实例/模式/公理三层（§2.1），比文章所述五个工作都深；但公理层只做规则/形状校验与推理，不做自动公理增删改——与文章“公理层基本没有可靠方案”一致，不应立项做自动公理演化。
- **变更传播已有件**：`term_registry.impactOf:665` 输出事实数/类型化主体数/子术语数，删除面用它阻塞（`knowledge_ontology_write.py:132-140/207`）；`semver.impactOfDiff:65` 四态预标注已实现但零生产消费；`derivation_ledger.py:229/255/272` 负责规则变更后的推导精确撤销；`pipeline.py:290` `_refreshCommunities` 在成版后维护社区图；`ontology_vector_index.py:105/363-365` 以文本 fingerprint 懒同步（自愈，非变更事件驱动）。
- **剩余缺口**：没有统一“谁依赖了这条公理/术语”的跨系统依赖图——向量索引、社区图、下游报表/视图、缓存各自处理或未登记；文章所说“变更传播需要先建依赖图”在本仓目前是“部分有（impactOf+推导账+索引自愈），未统一”。建议先接通 `impactOfDiff` 并作为传播提示（§0.4 第 2 条），不要另造大而全依赖图（R6/R8：先复用再收敛）。

### 4.4 规模与上下文

- 本仓读取侧已有按需工具面（MCP curated 24 条 + `ontology_answerability`/`ontology_readiness`），不会整包注本体；缺口在**扩展生成侧**没有“按 CQ 取最小 TBox 片段”（`ontology_vector_index.py` 只索引主体/事实）。AJ-4 用现有向量原子件补这一块，不引入第二套索引编排（R6/R7）。

---

## 5. 借鉴候选详设（均未实施，待拍板）

> 编号 `AJ-1..AJ-5` 仅用于本文登记；未立项、未改动任何生产代码。以下按“依据—现状—设计—影响面—验收判据—成本/不可逆—拍板项”给出，满足核心原则第 8 条的决策影响面要求。

### 5.1 AJ-1（P1）外部任务判据进候选门禁

- **依据**：文章结论①②；EvoOntology 的“同数据/同 agent/同解码参数/同预算配对比较、赢了才发版”；OntoExtend 的 CQ 驱动；文章转述 OntologyBenchT3“前两类判据会过拟合已见失败”。
- **现状**：`checkGate`（`pipeline.py:560`）只在克隆副本里比 violation、后状态、重放漂移，不测候选上线后 CQ/检索读数是否改善；`cq_accuracy.evaluateCqAccuracy:1895` 与 `ontology_completion.py:22+` 已有独立真值读数；`cqTraceRowsWithAccuracy:438` 已把正确率并回 CQ 矩阵；`/ontology/check-gate`（`knowledge_schema_suggester.py:235`）只传候选三件套，`agentId` 写死 `"default"`（`:251`）。
- **设计要点**：
  1. 在 `checkGate` 结果之外增加**可选的配对评估臂**（回调/依赖注入，缺省不跑）：同一库（或同一基线库与草稿副本）、同 agent、同预算下，对“基线 vs 草稿”跑选定评估器（首期只接规则可推导 CQ 子集 + O1 oracle，避免付费模型与过拟合）；
  2. 输出 `fitness` 回执：逐 CQ 的 accuracy delta、总体通过/退化、评估集标识（建议按 CQ 划分 held-out 子集，不把已见失败集当唯一判据）；不落生产表（checkGate 只读原则保持，结论随审批流记录）；
  3. 门禁判定增加可选硬条件：候选若导致 fitness 退化即 fail（默认不启用；先影子跑只记账，不改判定）；
  4. 接通 `semver.impactOfDiff` 到 diff 回执（或审批流），补齐“变更传播预标注”（可选并入本卡或 AJ-2）。
- **影响面**：`pipeline.checkGate` 签名与返回、`tests/unit/knowledge/ontology/test_checkGate.py`、`knowledge_schema_suggester.py` 端点（新增可选请求字段与 agentId 处理）；`cq_accuracy.py`/`cq_matrix.py` 复用不复制；不新增表、不新增常驻后台任务。若不经端点调用则零变化。
- **验收判据（后立项时）**：红灯＝用例断言“候选使 CQ 正确率退化时门禁 fail / 提升时 pass”先红；绿灯＝最小接线转绿；live-verify＝真后端 `POST /ontology/check-gate` 带候选与评估开关返回 `fitness` 回执；现有测试零新增失败。须按 R3 先红后绿、R4 真链路自证、R8 写清与旧行为并存的退役条件（如评估器上线超时预算即回退旁路）。
- **成本/风险/不可逆**：评估运行时间（仅门禁请求时，按 CQ 子集限量）；过拟合风险（用独立 oracle + 划分评估集缓解）；默认关=零行为变化；**不可逆点**：无（只读门禁，克隆副本即删）；不得自动发布。
- **拍板项与推荐**：A（推荐）请求级开关、默认旁路，门禁回执附 fitness；B 管理员每次强制开；C 暂不做。选 A：代价最小、可先影子验证；选 B 会给每次审批增加时延且需先定预算；选 C 保留缺口（审批仍只看违规不看收益）。

> **实现回执（2026-12-16，提交 `74c325961`，按选项 A）**：`checkGate` 增 `fitnessMode`（off|shadow|enforce，默认 off 旁路）、`fitnessCqIds`（默认规则/推导/双时态 5 条 CQ 子集，可传 held-out）、`fitnessEvaluator`（依赖注入，默认接 O1 `evaluateCqAccuracy`）；shadow 回执含 `evaluationSetId`/逐 CQ delta/`summary`/`verdict` 且不改判定，enforce 退化即 fail；`evaluateCqAccuracy` 增可选 `cqIds` 过滤；端点 `/ontology/check-gate` 增 `fitness_mode`/`fitness_cq_ids`/`agent_id`。红/绿灯、A/B 与真后端 live-verify 证据见该提交正文。

### 5.2 AJ-2（P1）本体变更审计账接通常规写面

- **依据**：文章结论③“可审计”；`change_log.py:1-6` 自称覆盖 terms/rules/shapes/pipeline/rollback；本仓已有 `ontology_change_log` 表与 `accountabilityQuery` 读面。
- **现状证据**：§0.4 第 1 条（`ChangeLog(` 仅 `pipeline.py:401`；`log.append` 仅 rollback 六处；仅 `pipeline.py:443` 带 before/after；`pipeline.run`、`term_registry`、三类审批桥均不写；端点仅有 `_landActivity`）。
- **设计选项（必须先拍板，影响面不同）**：
  - **选项 A（端点/流水线写面逐点补账）**：在 `pipeline.run` 应用后的 term/rule 变更、`/ontology/terms` POST/PUT/DELETE（`knowledge_ontology_write.py:143/169/193`）、规则写端点（`:336/367/407`）、shapes 端点（`knowledge_ontology.py:432/457/484`，活动落账在 `:451/478/498`）、schema 建议审批、关系候选审批、原型审批写 `ChangeLog.append`，带 actor/action/target/before/after/reason（没有就空，不代编）。**影响面**：改动集中在写端点与 pipeline，低风险、可逐点加测试；但库内直调（如 `schema_suggester` 被脚本调用）可能漏账，需扫全部调用点。
  - **选项 B（注册表/引擎单写咽喉补账）**：把 append 下沉到 `OntologyTermRegistry.register/declarePartial/dropTerm`、`ForwardChainingEngine.registerRule/dropRule`、`ShapeRegistry` 等单点，所有调用方自然覆盖；**代价**：这些层当前无 actor 上下文，需新增可选 actor/reason 参数并逐级透传（影响面扩散到内部 API、批量导入/领域包/回滚自身避免二次记账），改动面大。
  - **选项 C（不改写入，只改文档自称）**：把 `change_log.py:1-6` 收窄为“仅回滚审计”，零风险但仍是“常规结构变更无可对账快照”。
- **推荐**：先 **A**（按写面逐一补、可测、风险可控），并把 `pipeline.py:443` 的 before/after 口径统一到术语/规则/形状（现在只有 term restore 有快照）；若后续发现遗漏调用方，再评估把关键部分下沉到 B 的注册表单点（R6 单一事实源：不要两套并行审计，追加前先确认单写面）。不推荐 C（不满足文章“本体即策略”的审计要求）。
- **影响面**：`change_log.py` 读写面不变；`accountabilityQuery`（`accountability.py:25/62`）的 `change_log` 事件数会增加；CQ-25 oracle（`cq_accuracy.py` 的 `_cq25Report`）需按新写入路径补/调测试；写端点回执可能新增 `changeId`（向后兼容追加字段）。**不可逆点**：审计账只追加，写入后不可删（既有设计）；先补测试与 A/B 再落。
- **验收判据**：红灯＝经 `POST /ontology/terms`、`pipeline.run`、`schema-suggestions approve`、关系候选 approve、原型审批后，断言 `ChangeLog.list` 有对应 before/after/reason 行（当前必红）；绿灯＝逐点接线后绿；live-verify＝真后端按路径各写一笔后查 `/ontology/accountability` 出现 change_log 行；`test_changeAudit.py`/`test_accountabilityQuery.py` 零新增失败。

> **实现回执（2026-12-16，提交 `06014006b`）**：写咽喉（`OntologyTermRegistry`/`ForwardChainingEngine`/`ShapeRegistry`）统一落 `ontology_change_log`；`pipeline.run` 为已应用项落账（含 `baseline_id`），`rollback` 全类型补 before/after 快照并修规则恢复的读面→写面形状转换；审批桥/写端点/领域包与知识包导入透传 actor/reason；内置种子不落账；`accountabilityQuery` CQ-25 可查常规写入。同时闭合 §0.4 第 2 条（`pipeline.diff` 附带 `impactOfDiff` 四态预标注）与第 3 条（CQ 规格五行回填 measured 并加守卫）。

### 5.3 AJ-3（P2）schema 层编辑自带理由 + 证据锚点 + 交叉验证

- **依据**：Evo-DKD 的“编辑必须自带理由，理由经一致性检查与事实交叉验证”；本仓事实面已有 admission 逐字可核（`admission.py:310/366`、`verifiability.py:100/110`），候选面已有 `evidence_hash`（`relation_candidates.py:50/161`、`schema_suggester.py:58/389-398`）。
- **现状**：`pipeline.run:181-190` 只收 `createdBy`/`reason`（基线级，不逐条绑定）；`prototype_queue.py:89-93` 候选只有 source/support/purity；`prototype_approval.py:15` 审批时无证据核验；`schema_suggester` 的 evidence_hash 仅绑定审批时读到的 payload 哈希，不等于“理由与事实交叉验证”。
- **设计要点**：给 schema 层提案（term/rule/shape upsert、原型候选、schema 建议）增加可选 `rationale` + `evidenceRefs`（源条目 id / 事实 id / CQ id）；dry-run/checkGate 做“引用是否存在、理由是否与证据一致”的确定性校验（首期只校验锚点存在与格式，语义校验不塞 LLM 硬门）；审批回执展示证据；默认 shadow（缺理由只记账不拒绝），稳定后升级 enforce。与 AJ-2 合并落账（同样 before/after/reason）。
- **影响面**：`pipeline.run` 参数与端点请求模型（`PipelineRunRequest`）、`prototype_queue` JSONL 行结构与审批函数、`schema_suggester` 审批端点；向后兼容（字段可选）；不影响事实 admission。
- **验收判据**：红灯＝提交无证据/坏证据引用的候选在 shadow 记数、在 enforce 被拒（按设计分两步测）；绿灯后单测 + 端点真链路（提交带证据的术语提议→审批→回执含证据摘要）。不引入付费模型调用（R2/成本纪律）。
- **成本/风险/不可逆**：校验确定性、成本低；enforce 会拒掉存量客户端→先 shadow；字段进 JSONL 需向后兼容；无不可逆点。
- **拍板项与推荐**：A（推荐）先 shadow 只记账；B 直接 enforce；C 不做。选 A。

> **实现回执（2026-12-16，提交 `b8b7e8a57`，按选项 A 默认 shadow）**：新增 `schema_evidence.py` 确定性校验（`rationale` 非空 + `evidenceRefs` 闭集 `fact/term/rule/shape/cq` 存在性，零 LLM）；`pipeline.run`/`checkGate` 增 `evidenceMode`（off|shadow|enforce，默认 shadow）；`pipeline.run` 的 per-proposal `rationale` 落为该条 `change_log.reason`；`PipelineTermUpsert`/`PipelineRuleRegistration` 请求模型支持证据字段；原型候选队列/审批、schema 建议审批、shapes POST/PUT 端点回执展示 evidence，enforce 失败拒写零落盘。红/绿灯、A/B 与真后端 live-verify 见提交正文。

### 5.4 AJ-4（P2）CQ 驱动的 TBox 片段扩展通道

- **依据**：OntoExtend 的 CQ→检索最小片段→生成→合回重索引；文章“本体太大超出上下文”；本仓读取侧已有 MCP curated（§2.5），生成侧无 CQ 检索。
- **现状**：CQ 是能力验收表 + 正确率读数（`docs/specs/2026-11-05-ontology-cq.md`、`cq_matrix.py:438`）；`ontology_vector_index.py:57-61` 仅索引主体/事实/历史，不索引术语/规则/形状；`schema_suggester.py:242` 吃目录不吃 CQ；`label_codebook.py` 吃实例聚类。
- **设计要点**：
  1. 新增 TBox 元素检索（只读）：把 term（IRI/termId、label、definition、parent、domain/range、aliases、externalIris、Turtle 片段）、rule、shape 做成 `OntologyElement` 记录；首期可用现有 `ontology_vector_index.py`/`VectorShardStore` 原子件做独立薄集合（如果决定复用同一索引编排，需按 R7 做先比后合，不新造第三套索引类），或先用词面/关键词检索（零新索引）验证需求；
  2. 输入 CQ（可含低 coverage/未命中问题）；检索最小片段 → 喂 LLM 产出缺失片段候选（严格 JSON，失败回退不造空建议）；
  3. 候选入既有审批流（schema_suggestions 的 kind 扩展或新 kind；R6 单一审批体系，不建第二套审批表）；
  4. 审批通过走 `pipeline.run`（dry-run/整批拒绝/基线），再刷新 TBox 索引供后续 CQ 复用；
  5. 默认关（新能力开关，参考 `defaultOffFlags.py` 先例），手动触发，不自动写。
- **影响面**：新增检索/生成模块与端点（仅管理员）；`schema_suggester` 审批/扩展；`ontology_vector_index` 可能扩集合或新增独立薄壳（需拍板）；LLM 调用成本（仅在显式开启时）；模型可见文本改动须按 §4“先 case 后修”先落 eval case（红→绿）。
- **验收判据**：红灯＝CQ 扩展示例在基线无候选/无法答，接线后产出候选并过 dry-run；绿灯后跑 held-out CQ 正确率前后对比、零新增 violation、租户隔离用例；live-verify 真端点运行一次并回执审计。若选“先词面检索”则无向量依赖，成本更低。
- **成本/风险/不可逆**：LLM 幻觉与成本 → 严格候选+人工审批+默认关；索引若扩建需估性能预算；**不可逆点**：无（候选流可撤回/拒绝留审计）；不建议把生成结果直接写本体。
- **拍板项与推荐**：A（推荐）先做零新索引的词面检索版验证需求，再决定是否加向量集合；B 直接复用向量原子件建 TBox 索引；C 不做。选 A（最小切口、符合 R6/R7 先复用与禁止双源）。

> **实现回执（2026-12-16，提交 `2de23ae20`，按选项 A 零新索引词面检索）**：新增 `cq_extension.py`（`buildOntologyElements` / `retrieveOntologyFragment` 词面检索租户隔离 / `proposeOntologyExtension` 严格 JSON 候选入既有 `ontology_schema_suggestions` kind=`cq_term|cq_rule`、自动锚定 `cq:<id>`、幂等）；`decideSuggestion` 增 cq 分支走 `OntologyPipeline.run`（dry-run+基线）；端点 `POST /ontology/cq-extension/retrieve|propose` 管理员门 + D-28 默认关；prompt 先 case 后修落 `neurova/benchmark/ontology_extension_cases.py`（EvalCase 红→绿）；路由快照/在册清单同步补登记。红/绿灯、A/B 与真后端 live-verify 见提交正文。

### 5.5 AJ-5（P2）规则外推缺口挖掘（只读）

- **依据**：Evontree 的规则外推找 gap 三元组（只取可移植部分）；文章“判据从外部来”与“自蒸馏闭合风险”。
- **现状**：`rule_engine.py` 传递闭包/前向链（`:570/635/1216`）、`backward_chaining.py:58/69-72` missing premise、`abduction.py:85`、`derivation_ledger.py`、`ontology_completion.py:22/51/60`（`missingPremiseRate`/`leakRate`）、`quality.py:35`、`audit.py:42`。
- **设计要点**：离线只读任务：以既有规则/推理结论为外推器，枚举“应可推导但缺事实/缺前提”的三元组，按规则链与证据打分，输出缺口报告与候选（写入 `relation_candidates` / `prototype_queue` 或 CQ 缺口清单，绝不自动写事实/本体）；置信阈值可用已标注 oracle 校准（含 Youden 思路可选），但真值必须来自独立 oracle 或人工审批；与 O1 掩码补全指标对齐（gap 是否被重建）。
- **影响面**：只读任务/工具（可挂 MCP 只读工具或管理端点）；若写入候选队列会增加人工审核积压，需配合 `audit.py:42` 的 stale 信号与队列限额；不新增表（复用既有候选表）。
- **验收判据**：红灯＝在构造的缺边 fixture 上挖不出已知缺口/把已知事实误报为缺口；绿灯后准确率对拍独立期望；live-verify＝真库只读跑一次，零写入（除经审批的候选入队需人工触发或显式开关）。**不接入自动写入**。
- **成本/风险/不可逆**：纯本地计算/成本低；噪声导致审核积压 → 限量+去重（复用 `relation_candidates.normalizeSurface:54` 与去重口径）；无不可逆点。
- **拍板项与推荐**：A（推荐）只读报告先行，不写候选；B 直接写候选队列；C 不做。选 A 观察噪声与命中率后再决 B。

> **实现回执（2026-12-16，提交 `925bf177b`，按选项 A 只读报告）**：新增 `gap_mining.py`（关系公理 transitive/inverse/symmetric + 规则传递识别的独立读侧外推；`transitive_missing` 带路径与源 factIds、`confidence=1/跳数`；`inverse_missing`/`symmetric_missing` 带源 factId；全部 `queryReadOnly` 零写入、租户+agent 双隔离、limit 截断稳定排序）；`GET /ontology/gap-mining` 管理员只读端点；不写候选队列/不接自动写入。红/绿灯、A/B 与真后端 live-verify 见提交正文。

### 5.6 优先级与依赖建议

1. **AJ-2（P1）** 最便宜、无行为改变风险（只增审计行）、直接补“策略可审计”真缺口；建议先做。
2. **AJ-1（P1）** 与 AJ-2 可并行；先影子记录 fitness 不改判定，再按读数决定是否转硬条件。
3. **AJ-3（P2）** 与 AJ-2 共用落账口径（before/after/reason），可紧随其后。
4. **AJ-4（P2）→ AJ-5（P2）**：先有 CQ 检索与候选流，再做缺口挖掘；两者均默认关、手动触发。
5. 三处顺带漂移（§0.4）：第 3 条文档回填可随手做；第 2 条并入 AJ-1/AJ-2；第 1 条即 AJ-2。

---

## 6. 不照搬清单

1. **自由自动增删公理**：文章自述公理层基本没有可靠方案；本仓无 OWL DL 推理机，公理层只做规则/形状校验与推理，保持不自动改公理。
2. **EvoOntology 的 Content/Schema/Tool 三层图存储与第二套语义层**：本仓 `ontology_terms`/`knowledge_facts`/`shapes`/`rules` 已是唯一事实源，MCP 工具面只做转交（`mcp_ontology_server.py` 头部声明“接线不是第二实现”）；可借其“按需取语义 + 配对评估”的思想，不借其存储分层。
3. **AutoSchemaKG 的 web 规模一次性 schema 诱导**：无增量、无独立去重/合并、轻量 schema 非 OWL；与本仓多租户增量治理相反。事件一等公民本仓已有（`upper_lite.py` + `event_abox.py`，D-24 默认 on），不重造；可借“事件三元组参与 schema 归纳”这一小点。
4. **Evo-DKD 的解码层双流 + 注意力门控**：模型训练/推理架构级改造，不在本仓问题域；只取其“编辑自带理由 + 一致性/事实交叉验证”的校验机制（AJ-3）。
5. **Evontree 的“模型生成→模型打分→回灌模型”自蒸馏闭环**：缺少外部真值时会自我强化错误；本仓坚持独立 oracle（`cq_accuracy.py`）+ 人工审批（`prototype_approval.py` 等）。
6. **把向量索引/外部图库当第二事实源**：本仓术语表仍是唯一事实源（R6）；索引只做检索加速与自愈（`ontology_vector_index.py`）。
7. **新造大而全的跨系统依赖图**：文章指出的传播缺口成立，但本仓已有 `term_registry.impactOf`、`semver.impactOfDiff`（待接线）、`derivation_ledger` 精确撤销与索引 fingerprint 自愈；先接通现有件（§0.4 第 2 条、AJ-2），再评估是否需要登记式依赖图（R8 推倒重构前先比后合）。

---

## 7. 局限、未验证项与诚实边界

1. **外部侧证据等级**：仅依据文章正文（2026-12-13）的转述与其所附链接；未逐篇下载论文、未复现任何外部项目代码，未运行其 MCP/benchmark。文中的规模/增益数字（50M+ 文档、9 亿+ 节点、59 亿边、+3.7% 等）均为文章转述，未经本仓核验。文章旁证的 SecureGARD、DIAL-KG、OntologyBenchT3 本文未展开、未核原文，不作借鉴依据。
2. **本仓侧证据等级**：全部为基线 `f8b08c69f` 工作树的静态代码/文档核验（`file:line` 已列 §8）；未运行 pytest，未做 live-verify；文中“生产 default 25/25 measured”引自提交 `06d74ca87` 提交信息与 `reference_ai` 报告，本轮未复跑。工作树另有无关在途改动，不影响 ontology 代码路径（`git status` 未见 `neurova/knowledge/` 改动）。
3. **不做总分对比**：与 reference_ae/y 的十维评分卡不同，本文对象是一篇二手综述及其提到的五个论文/项目，不是单一可运行、可逐文件评测的一套实现，故不给总分、不排名；只做机制对照与缺口/候选登记。
4. **未拍板即未实施**：AJ-1..AJ-5 均为候选；任何实施需另起计划并按 `AGENTS.md` §1（R1–R8）、§4 测试纪律（先红后绿、A/B 零新增失败）、§5（中文提交正文、红/绿/live-verify/净 LOC 去向）执行。

---

## 8. 附：证据索引

### 8.1 本仓关键证据表

| 主题 | 证据（file:line） | 事实 |
|---|---|---|
| 模块规模 | `neurova/knowledge/ontology/` 递归统计；`tests/unit/knowledge/ontology/` | 64 个 `.py` / 15,398 行；118 个测试文件（2026-12-16 静态计数） |
| 流水线成版 | `neurova/knowledge/ontology/pipeline.py:181` | `run`：dry-run 整批拒绝→应用 terms/rules→写基线快照；事实不写入 |
| 回滚 | `pipeline.py:378`；`derivation_ledger.py:229/255/272` | 逐字恢复 terms/rules/shapes + impact 阻塞删除 + 推导精确撤销 |
| 三臂门禁 | `pipeline.py:560`；`pipeline.py:502`；`knowledge_schema_suggester.py:235/251` | baseline/draft/replay 克隆副本只读门禁；端点 `agentId` 固定 `"default"` |
| 六规则校验 | `validation.py:16`；`shapes.py:54`；`shacl_runtime.py:31/77/124` | domain/range/parentConsistency/disjoint/cardinality/requiredProps；形状与 SHACL |
| 变更审计缺口 | `change_log.py:1-6/34/47`；`pipeline.py:401/416/442/443/453/468/477/491`；`accountability.py:4-5/35-37/62` | 只追加账；仅 rollback 写 6 处、仅 `:443` 带快照；读取方为追责聚合 |
| 写入活动留痕 | `neurova/api/endpoints/knowledge_ontology_common.py:45` | `_landActivity` 写活动表（非 ontology_change_log） |
| 影响预标注零消费 | `semver.py:31/65`；`neurova/api/endpoints/knowledge_ontology_pipeline.py:194`；`tests/unit/knowledge/ontology/test_mappingTransformAndImpact.py` | `impactOfDiff` 仅定义/单测/教程，无生产调用；diff 端点未附带 |
| 术语影响面 | `term_registry.py:665`；`knowledge_ontology_write.py:132-140/207` | `impactOf` 供删除阻塞与 `/ontology/impact` |
| 关系/Schema 候选 | `relation_candidates.py:50/72/120/146/161`；`schema_suggester.py:58/214/242/369/389-398` | 候选入审批；`evidence_hash` 绑定审批内容 |
| 原型候选 | `prototype_queue.py:62/89-93/126/224`；`prototype_approval.py:15` | 高纯簇候选→显式批准→注册术语；字段无证据锚点 |
| 概念码本 | `label_codebook.py:131/196`；`knowledge_observability.py:281` | 本地嵌入+kmeans 原型候选；审批才落本体 |
| 上层/事件 | `upper_lite.py:24/40/49/51`；`event_abox.py:49/113/304`；`graph_bridge.py:755`；`defaultOffFlags.py:109-111` | Event/hasParticipant/hasTime；事件 ABox 投影；D-24 默认 on |
| 推理与账本 | `rule_engine.py:85/139/570/635/1216`；`backward_chaining.py:58/69-72`；`abduction.py:85`；`inference_ledger.py:34/98`；`decision_ledger.py:80/95/206/252`；`simulation.py:122` | 前向/反向/溯因/推演/决策/反事实 |
| MCP 工具面 | `mcp_surface.py:23`；`mcp_ontology_server.py:202/287/318/829/854` | curated allowlist（24 条）+ 按需查询/校验/写入/覆盖/就绪 |
| 向量索引 | `ontology_vector_index.py:57-61/79/91/105/110/363-365`；`subject_recall.py:79/208`；`temporal_rewrite.py:93`；`defaultOffFlags.py:99-102` | 仅主体/事实/历史集合；语义种子召回 D-22 默认 shadow |
| 覆盖/就绪/审计 | `answerability.py:106`；`readiness.py:25`；`audit.py:42`；`knowledge_observability.py:559/583/637` | 词面覆盖预检、三就绪、五类缺口审计 |
| CQ 与 O1 | `docs/specs/2026-11-05-ontology-cq.md:31/33/35-59/72-73`；`cq_matrix.py:287/438/477`；`neurova/benchmark/cq_accuracy.py:1895`；`ontology_completion.py:22/51/60` | 25 条 CQ 追溯；O1 oracle 与掩码补全指标；5 行静态列漂移（§0.4） |
| 质量与默认开关 | `quality.py:35/210`；`defaultOffFlags.py:91-115` | OOPS 子集 + 质量门阈值；能力级 shadow/on/off 开关 |

### 8.2 外部来源

- 文章：《本体ontology自进化是否可行？3点结论、3个阶段及5个代表工作梳理》（2026-12-13），<https://mp.weixin.qq.com/s/8ieVdLsE9cFm1J4z0pPQ2A>（正文抓取于 2026-12-16）。
- 文章所列链接：EvoOntology <https://arxiv.org/abs/2609.15779>、<https://github.com/ruc-datalab/EvoOntology>；AutoSchemaKG <https://arxiv.org/abs/2505.23628>、<https://hkust-knowcomp.github.io/AutoSchemaKG>；Evo-DKD <https://arxiv.org/abs/2507.21438>；OntoExtend <https://arxiv.org/abs/2607.17963>、<https://github.com/dersuchendee/OntoExtend>；Evontree <https://arxiv.org/abs/2510.26683>。
- 以上外部链接均来自文章正文，未另行访问验证。

### 8.3 复算命令（静态核验，2026-12-16）

```bash
cd E:/Projects/Neurova

# 模块规模与测试文件数
find neurova/knowledge/ontology -name '*.py' | wc -l
find neurova/knowledge/ontology -name '*.py' -print0 | xargs -0 wc -l | tail -1
find tests/unit/knowledge/ontology -name 'test_*.py' | wc -l

# 审计账写面（ChangeLog 构造点 / targetType 调用点 / before_json 使用）
grep -rn "ChangeLog(" neurova --include='*.py'
grep -rn "targetType=" neurova --include='*.py'
grep -rn "beforeJson\|afterJson" neurova/knowledge/ontology/pipeline.py

# 四态影响预标注的生产消费
grep -rn "impactOfDiff(" --include='*.py' --include='*.ts' --include='*.vue' .

# 候选证据哈希与原型字段
grep -rn "evidence_hash" neurova/knowledge/ontology/*.py
grep -n "suggestedLabel\|\"support\"\|\"purity\"\|\"source\"" neurova/knowledge/ontology/prototype_queue.py

# CQ 规格行数与静态 accuracy_state
grep -c '^| CQ-' docs/specs/2026-11-05-ontology-cq.md
grep -n "unevidenced" docs/specs/2026-11-05-ontology-cq.md
```

---

**文档状态**：备稿（研究参考，未立项、未改生产代码）。后续若拍板实施，另起 `docs/04-plans/` 计划并按 `AGENTS.md` 修复教义走灯与提交门。
