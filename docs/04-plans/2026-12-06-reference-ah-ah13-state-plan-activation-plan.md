# AH-13 状态计划行载体与激活重校验（K2）立项 v2

> **状态：草案 v2（2026-12-07，待评审；本文件不实施代码）。**
> v1 经三路独立只读评审（语义/租户安全/可测实施），P0 共 9 项、P1 共 31 项；
> 本版按发现重写载体与触发设计。评审回执见 §0。
> 来源：AH-11 v14 §5/§7/§9 将 K1b（计划行载体、激活重校验、拒绝操作）
> 移出为 K2；主计划 §14.5 将本卡登记为 AH-13。

## 0. 评审回执（v1 → v2）

| 评审发现 | 处置 |
|---|---|
| P0 计划行仍是 active，到期从 50+ 处当前读面泄漏；冲突判官可先 supersede | **改载体**：计划行生命周期状态直接进 `status='planned'`，复用既有 `status='active'` 单一当前判据；不再新增第二套 `state_plan_status` 可见性过滤 |
| P0 写触达 sweep 落在本体校验/冲突/落库之后；content 折回不触达 | sweep 移到 `admit()` 主体消解后、内容判重与本体校验前；折回分支同触达 |
| P0 激活失败只置 rejected、行仍 active | 失败与显式拒绝共用 `rejectStatePlan`：`status='retracted'` + `state_plan_status='rejected'` 单事务 |
| P0 任一租户 admin 可跨租户激活 | v1 收紧为**仅登录租户**；跨租户需另立平台管理员能力卡，不在本卡开 |
| P1 单事务无实现机制 | 统一走 `batchScope` + 条件 UPDATE（CAS），新增 store 级 `activateStatePlan`/`rejectStatePlan` |
| P1 多到期计划无顺序 | 固定 `(valid_from, recorded_at, rowid)` 顺序；同槽至多一个 planned；逐条重读 current 后重校验 |
| P1 重校验可能复制迁移/guard 判据 | 抽出/复用 `validation` 的状态迁移求值，新模块只做生命周期/事务/审计 |
| P1 激活不重跑推导 | 激活后经既有 admission gate 的推导入口重跑；失败回执/活动显式带 `derivation` 结果，不回滚激活 |
| P1 TKG 过滤层级与 temporal 语义冲突 | `detect` 增加 `effectiveOnly`/tenant 参数，在候选进入分组前过滤；诊断口径与 `record` 对齐，`temporal` 不再由该诊断面产出 |
| P1 无计划列表/指标/活动 | 新增 admin `GET /ontology/state-plans`；定义 planned/activated/rejected 指标与 activity kind |
| P1 v1 回滚写“旧代码读取不受影响”不成立 | v64 前强制备份；回滚=停服恢复备份+旧二进制，不做原地降级 |
| P1 存量 K1 deferred 行无标记 | 不静默回填；提供候选列表 + admin `promote` 命令，确认后转 planned |
| P1 测试 A/B 清单含不存在的 `test_state_machine*` | 改为实际文件名，并纳入 currentFact 读面/导出/事务/MCP 套件 |
| P1 引用计数与落点不实 | 删除“66 处 activeFacts”说法；`currentFactWhere` 记为 50+ 处；v64 SQL 落 `knowledge_facts._SCHEMA_V64` + `foundation_schema._STEPS` |

## 1. 问题（代码证据）

K1 已让未来 `has_state` 写入返回 `state_transition_deferred` 且不 supersede 当前值，
但 defer 只存在于回执，计划行没有生命周期身份：

- `admission._supersedeStateTransition`（`knowledge/foundation/admission.py:574`）
  在 `valid_from > now` 时直接返回 `["state_transition_deferred"]`；
- `currentFactWhere`（`knowledge/foundation/knowledge_facts.py:1216`）只判
  `status='active'` + 窗口；计划行到期后与旧当前值同时 active；
- `StateMachineRegistry.currentState`（`state_machine_registry.py:166`）用
  `recorded_at DESC` 取最新，**tenantId 入参未进 SQL**；
- `activeFactsForPredicate`（`term_registry.py:793`）无 tenant 参数，状态迁移校验
  （`validation.py:252`）以它取当前状态；
- `TKGModule.detect_conflicts`（`tkg_module.py:150`）先 `judge.detect` 再过滤，
  没有 tenant 参数，且无法在分组前排除计划/未来/过期成员；
- `mcp_ontology_server` 的 `ontology_compute`（`mcp_ontology_server.py:793`）直接
  `status='active'`，不套 `currentFactWhere`；`ontology_query(as_of)` 另走 bitemporal；
- `pack_import` profile 跳过 `_supersedeStateTransition`（`admission.py:496`），
  包内未来 `has_state` 不会 defer；
- `status` 是当前可见性的唯一权威（`currentFactWhere`），但计划没有进入该枚举。

**结论**：计划态必须成为 fact 生命周期的一等状态，而不是新加一个只在三处读面
过滤的平行字段；否则 50+ 处 `currentFactWhere`/`status='active'` 读面都会泄漏。

## 2. 目标与非目标

**目标**

1. 计划行持久、可查询、租户隔离，并自动被所有当前读面排除；
2. 到期后按当前状态机/迁移/guard **重校验**，通过才激活并退旧值；
3. 管理员可拒绝计划（保留证据、原因、审计），可列出/巡检计划；
4. 状态读面与迁移校验显式租户过滤；TKG 诊断与 `record` 口径一致；
5. 兼容 K1：D-27 off 行为不变；不新造第二套状态机/冲突判据。

**非目标**

- 不实现后台调度器；v1 用「写入触达 + 管理员命令」；
- 不做 AH-12 查询面时序改写；不引入批次代际；
- 不支持“被拒绝/被取代/过期的同一目标状态再次计划”（见 D13-6，显式 4xx）；
- 不修 `bulk_load` 整批回滚、`dryRun` 不判 a0、enterprise 非逐行拒等 K1 已登记
  破坏面；pack import 的未来 `has_state` 在本卡显式拒收，不静默落 active。

## 3. 设计

### 3.1 生命周期载体（D13-1=A）

`knowledge_facts.status` 扩为闭集：
`active | superseded | retracted | expired | planned`。计划行：

- `status='planned'`：唯一“当前可见”判据 `currentFactWhere` 自然排除；
- `valid_from` 是计划生效时刻（唯一权威，不再设 due_at 副本）；
- 新增列 `state_plan_status TEXT NOT NULL DEFAULT ''`
  （`'' | planned | activated | rejected`，历史/列表口径）；
- 新增列 `state_plan_reason TEXT NOT NULL DEFAULT ''`（拒绝/失败原因）；
- 不变式：`status='planned'` ⇔ `state_plan_status='planned'`；
  激活后 `status='active'` + `state_plan_status='activated'`；
  拒绝后 `status='retracted'` + `state_plan_status='rejected'`。
  `currentFactWhere` 仍只认 `status='active'`，不读 `state_plan_status`（单一可见性源）。

v64 迁移（`knowledge_facts._SCHEMA_V64` + `foundation_schema._STEPS` 注册）：
两列 `NOT NULL DEFAULT ''`，同版部分索引
`idx_fact_state_plan_due(tenant_id, agent_id, valid_from) WHERE status='planned'`。
迁移前强制备份 `knowledge_facts.pre_v64.<date>.db`；旧二进制打开 v64 会触发
`SchemaVersionError`，回滚只能恢复备份，不做原地降级。

**存量 K1 行**：K1 deferred 未持久标记，不能安全自动识别；v64 不回填。提供
`GET /ontology/state-plans?candidates=true` 列出 `status='active'`、
`predicate='has_state'`、`valid_from>now`、主体挂启用状态机的候选；
管理员用 `POST /ontology/state-plans/{fact_id}/promote` 确认转换为 planned（写活动）。
不静默改存量。

### 3.2 计划创建（D13-2=A）

在 `admission.admit()` 完成主体消解后、内容判重与本体校验前判定：

- 条件：`predicate='has_state'`、`valid_from>now`、主体类型挂启用状态机、
  D-27 `on`、profile 非 `pack_import`；
- 前置检查同槽（subject+predicate，**不含 qualifier**，状态机口径）：
  已有 planned → 4xx `state_plan_already_pending`；
  目标三元组命中非 active（superseded/retracted/expired）→ 4xx
  `state_plan_target_not_replannable`（D13-6 终局语义）；
- 命中同三元组 active → 普通 dedupe，不新建计划；
- 新建：`upsertFact(..., initialStatus='planned')` 在同一 store 写事务落
  `status='planned'`；`_attachLineage` 活动 kind 置 `state_plan_created`；
  写 `state_plan_planned_total`；
- 回执 `segmentsApplied` 仍带 `state_transition_deferred`（K1 兼容），额外带
  `state_plan_created`；
- `_judgeConflicts`/`_derive`/`_supersedeStateTransition` 对 planned 行跳过；
- **D-27 off**：不创建 planned，保持 K1 旧行为（未来状态照旧 supersede 当前值），
  红绿同时跑 on/off；
- **pack_import**：预检拒收 `predicate='has_state'` 且 `validFrom>now` 的事实，
  4xx `state_plan_import_unsupported`；导入器不静默落 active；
- `graph_backend.writeTriple` 若仍在生产写路径，未来 `has_state` 同样拒收或改走
  本入口；列入 R5 命中表。

### 3.3 到期激活（D13-3=A）

新模块 `knowledge/foundation/state_plan_activation.py`：

`activateDueStatePlans(store, agentId, tenantId, now=None)`：

1. `requireTenant(tenantId)` + `agentId` 非空；否则 ValueError（不落 default）；
2. 查本租户本 agent 的 `status='planned'` 行，按
   `(valid_from, recorded_at, rowid)` 升序；同槽多条在计划创建时应已拒绝，
   存量/竞态多条按序处理；
3. 每条：
   - 前置：`status='planned'`、`valid_from<=now`、`valid_until` 空或 `>now`；
     不满足 → `rejectStatePlan(reason='window_expired'/'lifecycle_invalid')`；
   - 重校验：复用 `validation` 的同一状态迁移求值（抽出公共函数），
     以**排除该计划行后的当前 active 状态**为 current，校验 states/transition/guard；
   - 失败 → `rejectStatePlan(reason='machine_missing'/'illegal_transition'/'guard_missing')`；
   - 通过 → store `activateStatePlan(factId)`：单 `batchScope` 内
     CAS `UPDATE ... SET status='active', state_plan_status='activated'
     WHERE fact_id=? AND status='planned'`;
     然后对同主体所有 active `has_state` 旧行走既有 `supersede`；
     写版本、activity `state_plan_activated`、指标；
   - 激活后经既有 admission gate 推导入口对 `has_state` 重跑规则/函数引擎
     （与写入同装配点）；推导失败不回滚激活，但 activity/回执显式带
     `derivation: failed`，不静默；
4. 返回逐条 `{fact_id, status, reason}`；无 due 行返回空列表（不是错误）。

**触发点**：
- `admission.admit()` 主体消解后、内容判重/本体校验前，对当前主体跑一次 sweep；
  内容折回分支同样已触达；
- `POST /ontology/state-plans/activate`（admin，agent_id 必填，仅登录租户）；
- 不做后台调度；无触达时计划保持 `planned`，读面继续读旧值（诚实限制）。

**并发**：两个 activate 或 activate/reject 用 CAS 条件更新，rowcount=0 返回
`409 state_plan_not_pending` 或幂等空结果；不双 supersede、不双 activity。

### 3.4 拒绝/列表（D13-4=A）

- `POST /ontology/state-plans/{fact_id}/reject`（admin，仅登录租户）：
  - 先取 fact；不存在或租户不符 → 404（不泄露存在性）；
  - 状态非 planned → 409；
  - `reason` 必填、长度 ≤200；store `rejectStatePlan` 单事务：
    `status='retracted'` + `state_plan_status='rejected'` + reason + retracted_at +
    版本 + activity；
  - 全局 security 审计只写 fact_id/tenant/actor/action，不写自由文本；
- `GET /ontology/state-plans`（admin）：tenant 取登录态，按 agent/status/due 过滤；
  `candidates=true` 展示存量未标记候选；`/{fact_id}` 详情；
- `POST /ontology/state-plans/{fact_id}/promote`（admin）：仅 active 未来 has_state
  且主体挂启用状态机；转 planned 并写 `state_plan_promoted`；
- 路由归属：若 `knowledge_ontology.py` 继续增大，新增独立叶子模块
  `knowledge_state_plans_api.py`，走既有 `knowledge.py` 聚合器；静态路径先于
  `/{fact_id}` 注册。

### 3.5 读面与租户（D13-5=A）

| 面 | 处置 |
|---|---|
| `currentFactWhere` / `searchableFacts` / 导出 / SPARQL / 规则 / 图走查 / temporal / baseline / action | **不改 SQL**：`status='active'` 已排除 planned/retracted；激活后 active 自然可见 |
| `currentState` | 加 `tenant_sql_where`；`tenantId` 空用 `requireTenant` 拒；仍 `recorded_at DESC,rowid DESC` |
| `activeFactsForPredicate` | `tenantId` 改为**必填关键字**，更新生产 5 处调用（validation 3、shapes 1、action_runtime 1）+ 测试；不保留“空=全租户” |
| `validation._stateTransitionFindings` | 抽出公共 `evaluateStateTransition(...)`；写入与激活共用；结构守卫禁止第二份 transitions/guard 遍历 |
| `TKGModule.detect_conflicts` | 加 `tenantId` 参数；`KnowledgeConflictJudge.detect` 加 `effectiveOnly`/tenant，在候选进入分组前过滤；诊断不再产出 temporal（与 `record` 对齐）；`candidateFactsForConflict` 仍保留未来/过期供其他历史查询 |
| `mcp_ontology_server` | `ontology_state` 经 `currentState`；`ontology_compute` 改走 `currentFactWhere`；`ontology_query(as_of)` 显式过滤 `status='planned'`；三面均补测试 |
| `pack_import` | 预检拒未来 has_state（§3.2）；导入行不再可能 bypass |
| `bulk_load`/enterprise | 经 gate.admit/admitBatch，确认未被 profile 跳过；列入 A/B |
| `fillValidityWindow` | 不改；planned 行 `valid_from` 在插入时写定，不靠补窗 |
| 版本账 | `_VERSION_RESTORE_FIELDS` 增 `state_plan_status/state_plan_reason`；插入/激活/拒绝/提升各记版本 |

### 3.6 指标/活动

- `neurova_state_plan_planned_total`（创建/提升）
- `neurova_state_plan_activated_total`
- `neurova_state_plan_rejected_total{reason}`
- activity：`state_plan_created` / `state_plan_activated` /
  `state_plan_rejected` / `state_plan_promoted`，`tenantId=目标租户`；
- 无计划名/主体/事实文本进指标；审计只留最小 ID。

## 4. 待裁定

| 编号 | 选项 | 推荐 |
|---|---|---|
| D13-1 载体 | A=status 增 planned + 两列 / B=原 v1 三列平行过滤 / C=独立表 | **A** |
| D13-2 创建 | A=admission 内统一判定 / B=外部命令显式创建 | **A** |
| D13-3 激活 | A=写入触达+admin 命令，不调度 / B=加后台调度 | **A**（v1） |
| D13-4 拒绝 | A=retracted+rejected 留证，终局 / B=仅 ignored | **A** |
| D13-5 TKG | A=诊断 effectiveOnly 与 record 对齐 / B=保持历史 temporal | **A** |
| D13-6 同目标再计划 | A=显式 4xx（终局）/ B=复用旧行 revive / C=新代际列 | **A**（v1；B/C 另卡） |
| D13-7 跨租户 | A=仅登录租户 / B=admin 任意跨租户 | **A**（B 需平台管理员能力卡） |
| D13-8 存量 K1 行 | A=候选列表+promote / B=自动回填 / C=不回填 | **A** |

## 5. 红绿灯（逐格写命令与断言）

1. `test_planCarrierPersists`：建 term+type+启用状态机 → 写未来 has_state；
   断言 `status='planned'`、`state_plan_status='planned'`、`valid_from` 未来、
   activity kind=`state_plan_created`；普通未来非 has_state 仍 active。
2. `test_planInvisibleToAllCurrentReads`：到期未激活时 `searchableFacts`/
   `currentState`/`activeFactsForPredicate`/`export`/SPARQL/规则 均不含计划；
   `currentFactWhere` 反向断言含 active 旧值。
3. `test_activationRevalidates`：到期后改状态机/guard/当前状态使迁移非法 →
   `status='retracted'`、plan rejected、currentState 仍旧值、再次 reject 409。
4. `test_activationSupersedesOldAtomic`：合法到期 → activated + 旧行 superseded；
   注入 supersede 失败 → 整事务回滚，无 activated 半状态。
5. `test_activationIdempotentAndCas`：重复 activate 返回 0/409；并发 activate/reject
   只有一个生效。
6. `test_activationOrderChain`：created→paid(1/1)→shipped(1/2) 按 valid_from 顺序，
   最终 shipped current；中间非法时后续按当前状态重校验。
7. `test_planReject`：planned→retracted+rejected+reason；行仍在、版本/activity 可读；
   跨租户/不存在均 404，非 planned 409。
8. `test_tenantIsolationExplicit`：直接造同 `subject_key`、不同 `tenant_id` 两行；
   `currentState(tenantB, keyA)` 空、`activeFacts(tenantB,keyA)` 空；
   非 admin activate/reject 403。
9. `test_tkgEffectiveOnly`：当前 A + 未来 B + 查询 C，B 不进入 judge 分组；
   `candidateFactsForConflict` 反向仍含 B（历史查询保留）。
10. `test_noSecondStateMachineEvaluator`：结构守卫确认激活与 validation 共用
    `evaluateStateTransition`，无第二份 transitions/guard 遍历。
11. `test_legacyCandidatesPromote`：active 未来 has_state 候选 → promote 后 planned；
    非候选 4xx；promote 活动有行。
12. `test_d27OffMatrix`：D-27 off 时未来 has_state 不产生 planned，照旧 supersede；
    on 时 planned。
13. `test_packImportRejectsFutureState`：pack 内未来 has_state → 400
    `state_plan_import_unsupported`，零新增。
14. `test_v64MigrationAndRestore`：fresh DB/reopen/user_version=64；版本回滚恢复
    plan 两列；旧二进制打开 v64 的 SchemaVersionError 由迁移测试固定。

每格先提交红灯（断言失败原文），实现后转绿；红灯文件不进 protected_tests。

## 6. A/B 面（精确文件名）

`test_current_fact_visibility.py`、`test_currentFactGraphWindows.py`、
`test_currentFactReasoningWindows.py`、`test_currentFactActionWindows.py`、
`test_fact_lifecycle.py`、`test_foundation_write_transaction.py`、
`test_stateMachineValidation.py`、`test_stateEventBridge.py`、
`test_actionStateChange.py`、`test_actionPrecondition.py`、
`test_conflictTemporalWindow.py`、`test_conflict_single_implementation.py`、
`test_mcpOntologyServer.py`、`test_knowledgePackExport.py`、
`test_knowledgePackImport.py`、`test_fact_store_foundation.py`。
逐文件跑基线/改后，失败集合零新增；预存失败如实列。

## 7. live-verify（真后端 + 临时根）

启动（清代理、项目 `.venv`、临时 `NEUROVA_DATA_DIR`）：
`NEUROVA_PORT=959X ... scripts/deploy_entry.py`。步骤：

1. admin 建 term/type/状态机与主体；
2. 写未来 has_state → 200，回执 `state_transition_deferred`+`state_plan_created`；
   DB 行 `status='planned'`，普通检索/导出无该行；
3. 写当前状态或其他事实 → 计划未被当前读面看见；
4. 到期后 `POST /state-plans/activate` → 逐条 activated，旧行 superseded，
   currentState 新值；`/metrics` planned/activated 计数；
5. 非法计划 → rejected+retracted，currentState 不变；
6. reject 端点 404（跨租户/不存在）、409（已激活）、200（planned）；
7. 双租户同 label/同 subject_key 探针互不可见；非 admin 403；
8. pack import 未来 has_state 400；activity/版本/审计字段核对。
输出原文进提交说明；临时根删除。

## 8. R5 命中点清单

`currentFactWhere`（50+ 处，含 rules/function/graph/SPARQL/export/temporal/action）、
`status='active'` 直读（MCP compute、TKG query、action）、
`activeFactsForPredicate`（生产 5 处）、`currentState`、`_stateTransitionFindings`、
`candidateFactsForConflict`/`detect_conflicts`、`mcp_ontology_server` 三读面、
`pack_import`、`graph_backend.writeTriple`、`_VERSION_RESTORE_FIELDS`、
`foundation_schema` 版本链、测试夹具。

逐点处置：**改**（显式 tenant/current 判据）、**已自动覆盖**（status='active'
读面）、**登记遗留**（fillValidityWindow、bulk/dryRun/enterprise）。不得只改
三处读面就宣称闭环。

## 9. 影响面与风险

- v64 迁移后旧二进制不能打开库：部署前备份、回滚只能恢复备份；
- `status` 扩值会影响所有状态分支；需闭集常量/守卫，避免拼写自由；
- 激活与推导/冲突的顺序必须由测试钉住；推导失败不回滚状态；
- 不做调度时，未触达计划保持 planned（已知限制，列表端点可巡检）；
- 同目标再计划终局 4xx（D13-6=A），状态机回环另卡；
- pack import/直写 future has_state 显式拒收，可能改变现导入行为（诚实 4xx）。

## 10. 实施顺序与估算

1. v64 迁移 + status/两列/索引 + 共享判据/当前读面 A/B（约 1 日）；
2. admission 计划创建 + pack/graph 直写拒收 + 红 1/2/12/13（约 1 日）；
3. `state_plan_activation` + store CAS/事务/推导 + 红 3–6（约 1.5 日）；
4. reject/promote/list 端点 + TKG/MCP/租户收口 + 红 7–11/14（约 1 日）；
5. 全量 A/B + live-verify + 文档回填（约 0.5 日）。
约 5 日；每批可独立部署但第 1 批必须先于其它批。

## 11. 不照搬清单

不引入第二套冲突裁决器/状态迁移求值；不改普通事实窗口语义；不做查询面时序
改写；不依赖后台调度器；不删除计划行证据；不把 planned 伪装成 active；
不跨租户激活/拒绝（无平台能力前）。