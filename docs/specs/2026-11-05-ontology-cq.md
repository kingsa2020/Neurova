# 本体能力问题目录（CQ）与需求追溯（B9 L0，2026-11-05）

> 定位：本文件是本体层**能力问题（Competency Questions）的唯一事实源**（升级计划 §12.1）。
> 每条 CQ 映射到查询与测试，做需求追溯；`test_cqTraceability.py` 按本表断言
> 零孤儿（引用的测试文件必须存在）、P1 必须有查询与测试、status 闭集。
> 术语表与领域边界随后附；CQ 的增删改必须连同查询与测试一同落，不许只有问题没有判据。

## 领域边界

| 维度 | 范围 |
|---|---|
| In scope | 企业/个人知识的三元组事实（主体-谓词-客体＋限定）、类型层级、关系特征、推导与溯源、多租户隔离、交换导出 |
| Out of scope | OWL DL 完整语义、SPARQL 文本查询、第三方 SHACL 引擎、真实企业源连接器（B14 只预留接口）、BFO/SUMO/DOLCE 整包 |
| 数据源 | 文档条目抽取（graph_bridge）、对话轮次、MCP 信息源、企业源接口（预留） |
| 租户 | 本体按租户分区（v25+）；种子按租户首跳补齐 |
| 语言 | 中文为主（label/别名/词形归一），导出带 `@zh` 语言标记 |
| 时效 | `valid_from/valid_until`（valid time）＋`recorded_at/retracted_at`（transaction time）；双时态查询归 B11 |

## 术语表（L0 随附）

| 术语 | 定义 | 别名 | 关联 term_id |
|---|---|---|---|
| 事实（Fact） | 一条主体-谓词-客体的断言行，带限定/置信/来源/时效 | 三元组 | `knowledge_facts` |
| 主体（Subject） | 规范化后的实体，canonical_label＋别名＋主类型 | 实体 | `knowledge_subjects` |
| 术语（Term） | 本体词表的一行：concept/relation/property | 词表项 | `ontology_terms` |
| 条件类（Condition Class） | 由基类＋属性条件合取定义的等价类，机器自动归入实例 | 高风险订单式类 | `ontology_rules(shape=conjunction)` |
| 关系特征（Relation Feature） | 逆/对称/传递/函数（cardinality=1）| 属性特征 | `ontology_terms` v29 列 |
| 推导（Derivation） | 由规则从前提事实推出的结论，账本可溯、可精确撤销 | 推理结论 | `knowledge_derivation_edges` |
| 候选（Candidate） | 抽取出的未登记关系词形，等人工批准/拒绝 | 未知关系 | `ontology_relation_candidates` |

## CQ 追溯矩阵

| cq_id | question | actor | priority | query | test_id | status | expected | accuracy_state |
|---|---|---|---|---|---|---|
| CQ-01 | 哪些订单当前被归为高风险订单？ | 知识使用者 | P1 | `GET /v1/knowledge-graph/{agent_id}/knowledge-graph`（条件类推导实例，`HighRiskOrder`） | tests/unit/knowledge/ontology/test_conditionClassDerivation.py::TestConditionClassDerivation | implemented | oracle: 条件类 body 主体交集 == 规则推导实例 | measured |
| CQ-02 | 某主体与另一主体之间有哪些直接关系？ | 知识使用者 | P1 | `POST /v1/knowledge/access/query`（facts 检索，谓词过滤） | tests/unit/knowledge/ontology/test_ontology_gate.py::TestFiveRules | implemented | oracle: 直接关系 SQL 投影 == facts 检索读面 | measured |
| CQ-03 | 从某实体出发沿传递关系能到哪些实体？ | 知识使用者 | P1 | `ForwardChainingEngine.transitiveClosure(agentId, predicate)` | tests/unit/knowledge/ontology/test_forward_chaining.py::TestTransitiveClosure | implemented | oracle: 传递闭包 == 独立 BFS | measured |
| CQ-04 | 抽取出的未登记关系词形去了哪里、如何转正？ | 本体管理员 | P1 | `GET / POST /v1/knowledge/ontology/relation-candidates*` | tests/unit/knowledge/ontology/test_relationMapping.py::TestUnknownRelationCandidate | implemented | oracle: 未知关系候选队列不变量 == 账本行 | measured |
| CQ-05 | 一条推导结论由哪些规则与前提得出、如何精确撤销？ | 本体管理员 | P1 | `DerivationLedger.premisesOf(factId)`／`dropRule` | tests/unit/knowledge/ontology/test_derivation_retract.py | implemented | oracle: 推导账本前提集 == relay 规则独立推导 | measured |
| CQ-06 | 检索命中里哪些是推导事实、哪些是观察事实？ | 知识使用者 | P1 | 检索命中 `derivation` 标注（derivation_citation 单源） | tests/unit/knowledge/test_derivationCitation.py | implemented | oracle: 推导标注 == 推导账边非空 | measured |
| CQ-07 | 本体全库能否确定性交换导出、读回无损？ | 集成方 | P1 | `GET /v1/knowledge/ontology/export.ttl` | tests/unit/knowledge/ontology/test_turtleExport.py | implemented | oracle: rdflib 解析 facts 段 == DB active triple | measured |
| CQ-08 | 一条事实的说法来源与证据链是什么？ | 审计员 | P1 | `knowledge_assertions`/`knowledge_activities`（血缘段） | tests/unit/knowledge/test_digest_chain_integrity.py | implemented | oracle: trace 断言跳 == assertions/activities 原表 | measured |
| CQ-09 | 上层本体（实体/事件/代理）如何约束类型层级？ | 本体建模者 | P1 | upper-lite 种子（`seedUpperLite`）＋父链查询 | tests/unit/knowledge/ontology/test_upperLite.py::TestUpperLiteSeeds | implemented | oracle: upper-lite 七类父链 == 设计票面 | measured |
| CQ-10 | 某类事实在历史某时点是否成立（双时态）？ | 审计员 | P2 | asOf/knownAt 查询（B11 落地；W0-1 补 accessQuery 显式签名＋MCP 透传＋非法 4xx） | tests/unit/knowledge/ontology/test_bitemporalQuery.py | implemented | oracle: knownAt 双时态读面 == 裸窗口 SQL | measured |
| CQ-11 | 写入前能否按自定义形状（SHACL 语义）做完整性校验？ | 本体管理员 | P2 | shapes 注册表＋dry-run（B10 落地） | tests/unit/knowledge/ontology/test_ontologyShapes.py | implemented | oracle: shape pattern/in 独立判定 == evaluateForRequest | measured |
| CQ-12 | 数值属性能否参与计算（聚合/比较出结论）？ | 分析师 | P2 | 函数层（specs/2026-11-12 W2 落地：受限 AST＋selector 聚合＋咽喉入账） | tests/unit/knowledge/ontology/test_functionDerivationGovernance.py | implemented | oracle: sum(facts) 数值函数 == SQL 数值求和 | measured |
| CQ-13 | 对象当前处于什么状态、允许哪些迁移？ | 运维员 | P2 | 状态机（specs/2026-11-12 W3 落地：has_state＋迁移闭集＋事件桥） | tests/unit/knowledge/ontology/test_stateMachineValidation.py | implemented | oracle: orders 状态机 == 人工规范 | measured |
| CQ-15 | 动作的前置条件不满足时是否拒绝执行？ | 运维员 | P2 | 动作语义（specs/2026-11-12 W4 落地：precondition 不触工具＋单管道转交） | tests/unit/knowledge/ontology/test_actionPrecondition.py | implemented | oracle: 动作前置独立 SQL == evaluatePrecondition | measured |
| CQ-14 | 假设某状态变化后下游会受什么影响？ | 运维员 | P2 | 推演（specs/2026-11-12 W5 落地：副本隔离零生产写＋diff 报告） | tests/unit/knowledge/ontology/test_simulationDiff.py | implemented | oracle: 推演 diff == 独立期望 | measured |
| CQ-16 | 这个决定依据什么、导致了什么下游后果？ | 审计员 | P2 | 决策因果（specs/2026-11-12 W7 落地：决策台账＋caused 闭包 trace） | tests/unit/knowledge/ontology/test_decisionCausalChain.py | implemented | oracle: trace 因果链 == 独立 BFS | measured |
| CQ-18 | 同一篇文档能否按声明的策略切块？ | 知识管理员 | P2 | 切块策略（specs/2026-11-12 W8 落地：十三 kind 注册表＋单点分派） | tests/unit/knowledge/test_chunkStrategyRegistry.py | implemented | oracle: chunk 策略独立切片 == dispatchChunk | measured |
| CQ-19 | 整个语料库的社区结构与摘要能否检索？ | 知识使用者 | P2 | 社区检索（specs/2026-11-12 W8 落地：标签传播＋global/drift） | tests/unit/knowledge/test_communityGraphRAG.py | implemented | oracle: 社区分区 == 独立参考 label propagation | measured |
| CQ-20 | 消解候选对是否被 blocking 收敛？ | 知识管理员 | P2 | 消解补强（specs/2026-11-12 W8 落地：倒排桶 blocking＋近形守卫） | tests/unit/knowledge/test_resolutionBlocking.py | implemented | oracle: blocking 候选 == 暴力基线 | measured |
| CQ-21 | 递归推理在增量下结论还一致吗？ | 知识管理员 | P2 | 推理广度（specs/2026-11-12 W9 落地：semi-naive 增量＋rete 策略槽） | tests/unit/knowledge/ontology/test_semiNaiveEquivalence.py | implemented | oracle: 增量递归闭包 == 独立期望 | measured |
| CQ-22 | 能否用 SPARQL 查询/溯因解释一条事实？ | 集成方 | P2 | SPARQL/溯因（specs/2026-11-12 W9 落地：投影只读＋解释树） | tests/unit/knowledge/ontology/test_sparqlReadOnly.py | implemented | oracle: SPARQL 投影 == 同谓词 SQL active 行集 | measured |
| CQ-23 | 湖仓/HTTP 推送源能否进同一摄取管道？ | 集成方 | P2 | 摄取广度（specs/2026-11-12 W10 落地：三连接器＋http_pull 接线＋webhook 幂等） | tests/unit/knowledge/enterprise/test_lakehouseConnectors.py | implemented | oracle: 企业源映射 == 摄取事实 | measured |
| CQ-24 | 全库能否导出为外部图库可消化的格式？ | 集成方 | P2 | 多格式导出（specs/2026-11-12 W11 落地：GraphML/GEXF/Cypher/CSV 确定性） | tests/unit/knowledge/ontology/test_exportFormats.py | implemented | oracle: 四格式导出边集 == DB active triple | measured |
| CQ-25 | 谁→依据什么→做了什么→改了什么？ | 审计员 | P2 | 追责审计（specs/2026-11-12 W12 落地：跨五账聚合＋防篡改验证＋CSV） | tests/unit/knowledge/ontology/test_accountabilityQuery.py | implemented | oracle: 跨账 total == 事件行数/计数和 | measured |
| CQ-17 | 过去有没有同类场景的判例？ | 审计员 | P2 | 判例检索（specs/2026-11-12 W7 落地：词法混合计分，嵌入偏差登记） | tests/unit/knowledge/ontology/test_decisionPrecedents.py | implemented | oracle: 判例查询 top == 人工场景 gold | measured |
| CQ-26 | 查询里的未登记术语/类别错位能否在查询期被点名并给出建议？ | 知识使用者 | P2 | `POST /v1/knowledge/ontology/sparql`（diagnostics：未知术语 warning+建议、kind 错位 error） | tests/unit/knowledge/ontology/test_queryDiagnostics.py | implemented | oracle: diagnostics findings == 独立术语表比对 + 近似建议含正确 term_id | unevidenced |
| CQ-27 | 能否按父类查询到全部子类实例并读出术语派生属性？ | 知识使用者 | P2 | `GET /v1/knowledge/ontology/terms/{term_id}/derived`（ancestors/descendants/domain/range） | tests/unit/knowledge/ontology/test_queryPolymorphism.py | implemented | oracle: descendants == 独立父链 BFS + derivedAttributes 字段对拍 | unevidenced |
| CQ-28 | 精确查询无结果时能否按父关系/兄弟关系给出带相似度的松弛阶梯？ | 集成方 | P2 | `POST /v1/knowledge/ontology/query/relaxed`（GEN/SIB + MCP ontology_relax_query） | tests/unit/knowledge/ontology/test_queryRelaxation.py | implemented | oracle: 松弛步 == 层级独立遍历 + 零写入计数不变 | unevidenced |
| CQ-29 | 多语言 label/altLabel 能否参与术语解析与按语言查询？ | 本体管理员 | P2 | `OntologyTermRegistry.findTermsBySurface(lang=...)` + MCP ontology_query lang | tests/unit/knowledge/ontology/test_multilingualTermResolution.py | implemented | oracle: 语言词形命中 == labels/alt_labels 独立索引 | unevidenced |
| CQ-30 | 同一主体能否持有 CRM/ERP 多个源 ID，并按任一坐标解析到同一 subject_key？ | 本体管理员 | P2 | `knowledge_subject_source_ids` + POST/GET/DELETE `/subjects/{subject_key}/source-ids` | tests/unit/knowledge/test_multiSourceSubjectIds.py | implemented | oracle: 源坐标解析 == 独立坐标表查询 + 冲突拒绝 | unevidenced |
| CQ-31 | 事实侧低置信身份候选能否进入人工评审并合并/保持留痕？ | 知识管理员 | P2 | `knowledge_identity_reviews` + GET `/identity-reviews` + POST `/identity-reviews/{id}/resolve` | tests/unit/knowledge/test_identityReviewQueue.py | implemented | oracle: 独立计算灰区分数 + 合并前后事实归属 | unevidenced |
| CQ-32 | SPARQL 能否按有效期/置信度/限定条件过滤当前事实并回到事实血缘？ | 知识使用者 | P2 | `runSparqlQuery(includeMetadata=True)` reification 投影（REST include_metadata / MCP / CLI） | tests/unit/knowledge/ontology/test_sparqlFactMetadata.py | implemented | oracle: 独立 SQL 过滤行集 == SPARQL reification 行集 | unevidenced |
| CQ-33 | 概念级/关系级形状能否在 native 与 SHACL 导出路径上给出同一判定？ | 本体管理员 | P2 | `ShapeRegistry` concept path/datatype + `exportShaclShapes` PropertyShape 对齐 | tests/unit/knowledge/ontology/test_shapeSemanticsParity.py | implemented | oracle: 独立规则判定 vs native/pyshacl 三方对拍 | unevidenced |
| CQ-34 | 导出的 OWL 是否含 disjoint/单值 domain·range 且不误写多值并集？ | 集成方 | P2 | `exportOwlAxioms` + GET `/ontology/imports/{sha256}/preview`（inert 导入只读摘要） | tests/unit/knowledge/ontology/test_owlExportAndImportPreview.py | implemented | oracle: 术语表声明集生成期待公理 == OWL 导出集合；预览计数 == 独立解析计数 | unevidenced |

## 追溯规则

1. P1 CQ 的 `query` 与 `test_id` 不得为空；`test_id` 指向的文件必须真实存在（守卫：`test_referencedTestFilesExistZeroOrphan`）。
2. 新增能力必须先在此表补 CQ（或确认既有 CQ 覆盖），再落码——CQ 驱动、先红后绿。
3. `status` 闭集：`implemented`（查询与测试均已落）/ `partial`（部分落，注明缺口）/ `planned`（工作包待实施）。
4. **本表的 `status` 列是计划态（人管）**；产品页面的 CQ 表与通过率卡不再抄本表——
   元数据（问题/角色/优先级/查询/测试）由服务端名册
   `neurova/knowledge/ontology/cq_matrix.py` 照抄本票面（对拍守卫
   `test_cqMatrixReadout.py::test_registryMetadataMatchesSpecDocRowByRow` 钉漂移），
   `status` 由探针查产品面符号给**现值**（`GET /v1/knowledge/ontology/cq-matrix`，
   登录可读）：能力接线/退役自动翻转，不靠人改表。本表 status 变更时探针判据须同步对齐。
5. `expected` / `accuracy_state`（O1，2026-12-13）：`status` 仍只表示计划/接线态，
   正确率另列；未补域内 expected answer 时 `expected` 留 `—`、`accuracy_state=unevidenced`，
   不把“没测过”折成正确率，也不塞进 `status`。
