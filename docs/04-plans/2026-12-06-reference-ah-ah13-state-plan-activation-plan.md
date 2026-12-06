# AH-13 状态计划行载体与激活重校验（K2）立项 v3

> **状态：草案 v3（2026-12-07，待评审；本文件不实施代码）。**
> v1 → v2 经两轮三路只读评审：首轮 9 P0/31 P1；第二轮对 v2 新增 4 P0/26 P1
> （语义/租户/实施三路）。本版逐项收口第二轮发现，重点修 due 过滤、提前实际化、
> bitemporal、活动闭集、版本/复活守卫与激活 TOCTOU。
> 来源：AH-11 v14 §5/§7/§9 K1b；主计划 §14.5 AH-13。

## 0. 第二轮评审回执（v2 → v3）

| 发现 | 处置 |
|---|---|
| sweep 查询未按 `valid_from<=now` 过滤，会误杀未到期计划 | due 查询 SQL 加窗口；未到期行 skip，不 reject |
| 同目标 planned 被非未来实际写入折回，静默吞写 | 非未来 `has_state` 精确命中 planned → 4xx `state_plan_target_pending`；目标预检改用 status+窗口 |
| 到期 active 但窗口已过目标被当 dedupe，反向 supersede 当前值 | 精确目标预检改为 `currentFactWhere` 有效口径；非有效一律 `target_not_replannable` |
| `factsBitemporal(asOf/knownAt)` 泄漏 planned；MCP 行号指错 | 在 `factsBitemporal` 单一入口排除 planned；knownAt 用 `state_plan_activated_at` 作为计划行事务时间；更正 `ontology_derive`/`ontology_compute` 行号 |
| `reject` 用 retracted 可被 `reviveRetracted` 复活为 active+rejected | 生命周期入口（retract/revive/rollback）对 `state_plan_status != ''` 加守卫；拒绝终局 |
| 重校验与 CAS 两次加锁，writer 可插队 | 重读 current+重校验+CAS+supersede 全部放进同一 `batchScope`/store 锁 |
| 激活旧值查询 `factsForSubject` 无 tenant/agent | 新增 `activeStateFacts(agent,tenant,subject,predicate)`；激活与 `_supersedeStateTransition` 共用 |
| planned 跳过冲突判官，激活不重跑冲突 | 激活显式记 `conflictJudgement=skipped_state_plan_activation`，不假装跑过；推导照跑 |
| `detect(effectiveOnly)` 默认语义会打红 temporal 测试/断 record skip 审计 | `detect` 默认 `effectiveOnly=False`；仅 TKG 诊断传 True；`_record` 保留现有后过滤 |
| activity kind 是闭集，新增 kind 未登记会先落库后抛错 | `lineage.ACTIVITY_KINDS` 增四个 kind；计划创建仍在校验后落库 |
| 版本回滚/旧快照缺两列会造 active+planned 矛盾 | plan 行禁止通用 rollback/revive；新列进恢复清单；旧快照按 `''` 归一 |
| v64 SQL 字符串不可重放/无备份钩子 | v64 改 callable + `PRAGMA table_info` 判列；部署前 `scripts/backup_knowledge_db.py` 备份失败即阻断 |
| 同槽单计划与链式测试矛盾 | v3 明确**同槽至多一个 pending**；链式测试改为“激活后再计划下一条” |
| metric 自由文本 label 无界/泄文本 | 指标只用固定枚举 `manual/window_expired/illegal_transition/machine_missing/guard_missing/lifecycle_invalid` |
| pack_import 只拒 future has_state，current has_state 仍 bypass | 改为**所有 has_state** 导入显式拒收 |
| promote/详情缺租户与 CAS | promote 条件 UPDATE + 同槽/窗口/状态机检查；详情/候选跨租户 404 |
| TKG 只有参数没有 tenant 来源 | TKGModule `bindTenant`，manager/HTTP 从登录态透传 |
| 存量 K1 active 未来行到期后候选消失 | 候选视图分 `upcoming/overdue`；overdue 只告警/人工，不自动改 |
| 批 2 创建 planned 但批 3 才激活，不能独立部署 | 批 2+3 必须同批上线，或批 2 用关闭计划创建的临时开关（不新增 D 系） |
| `admitBatch` savepoint 会回滚激活但指标已加 | sweep 在 per-item savepoint 外；指标事务后置或接受 overcount 并写明 |

## 1. 问题（代码证据，行号已按第二轮更正）

- `_supersedeStateTransition`（`knowledge/foundation/admission.py:574`）在
  `valid_from > now` 只 return `state_transition_deferred`，无持久载体；
- `currentFactWhere`（`knowledge_facts.py:1216`）只判 `status='active'` + 窗口；
- `currentState`（`state_machine_registry.py:166`）`tenantId` 未进 SQL；
- `activeFactsForPredicate`（`term_registry.py:793`）无 tenant；
- `validation._stateTransitionFindings`（`validation.py:252`）按 active 事实取当前；
- `factsBitemporal`（`knowledge_facts.py:1301-1320`）asOf/knownAt 分支不判 status；
- `TKGModule.detect_conflicts`（`tkg_module.py:150`）先 detect 再过滤，无 tenant；
  TKG query/stats 也固定 `searchableFacts()` 默认租户；
- `mcp_ontology_server`：`ontology_derive`（`:788-796`）直接 `status='active'`；
  `ontology_compute`（`:725-748`）走 `FunctionEngine.dryEval`→`function_eval` 的
  asOf 路径；`ontology_state` 走 `currentState`（`:706`）；
- `pack_import` 跳过本体校验与 `_supersedeStateTransition`（`admission.py:449,496`）；
- `upsertFact` 精确三元组/content 折回不看 status/窗口（`knowledge_facts.py:1102-1142`）；
- `lineage.ACTIVITY_KINDS` 是闭集（`lineage.py:13-15`）；
- `retract`/`reviveRetracted`/`rollback` 不维护 plan 列（`knowledge_facts.py:2695-2724`、
  `:2397-2499`）；`factsForSubject` 无 tenant/agent（`:1326-1338`）；
- `graph_backend.writeTriple` 是 gate 外直写 `upsertFact`（当前测试/rebuild 用）。

**结论**：计划态必须成为 fact 生命周期状态（`status='planned'`），但仅这样做还不够：
due 查询、精确目标折回、bitemporal、版本/复活、活动闭集与激活事务必须同批收口，
否则会把 K1 的双状态换成“静默吞写/历史泄漏/半事务”。

## 2. 目标与非目标

**目标**

1. 计划行持久、可查询、租户隔离，所有当前读面自动排除；
2. 到期按当前状态机/迁移/guard 重校验，通过才激活并退旧值；
3. 管理员可拒绝、列出、提升存量候选；拒绝保留证据与审计；
4. 状态读面、迁移校验、TKG 诊断显式租户；bitemporal/MCP 不泄漏 planned；
5. 兼容 K1：D-27 off 行为不变；不新造状态机/冲突判据。

**非目标**

- 不做后台调度器（v1 写入触达 + 管理员命令）；
- 不支持同目标被拒绝/取代/过期后再次计划（D13-6 终局 4xx）；
- 不做 AH-12 查询面时序改写、批次代际；
- 不修 bulk_load 整批回滚、dryRun 不判 a0、enterprise 非逐行拒；
- 不把 rejected 行复活；不删除计划证据。

## 3. 设计

### 3.1 生命周期载体（D13-1=A）

`knowledge_facts.status` 闭集扩为
`active | superseded | retracted | expired | planned`。计划行：

- `status='planned'`：`currentFactWhere`/所有 `status='active'` 读面自动排除；
- `valid_from` 是唯一到期时间（不设 due_at 副本）；
- 新增 `state_plan_status TEXT NOT NULL DEFAULT ''`
  （`'' | planned | activated | rejected`，历史/列表口径）；
- 新增 `state_plan_reason TEXT NOT NULL DEFAULT ''`；
- 新增 `state_plan_activated_at TEXT NOT NULL DEFAULT ''`（knownAt 事务时间）；
- 不变式：`status='planned'` ⇔ `state_plan_status='planned'`；
  activated ⇒ `status='active'`；rejected ⇒ `status='retracted'`；
- `currentFactWhere` 仍只认 `status='active'`，**不读** plan_status（可见性单源）。

v64 迁移（callable，`PRAGMA table_info` 判列；`foundation_schema._STEPS` 注册）：

- 三列 `NOT NULL DEFAULT ''`；
- 部分唯一索引
  `ux_fact_planned_slot(tenant_id, agent_id, subject_key, predicate_term_id)
   WHERE status='planned'`（同槽至多一个 pending，存储层保证）；
- 部分索引 `idx_fact_state_plan_due(tenant_id, agent_id, valid_from)
   WHERE status='planned'`；
- 迁移前强制备份 `knowledge_facts.pre_v64.<date>.db`（`scripts/backup_knowledge_db.py`，
  备份失败不得启动）；旧二进制打开 v64 触发 `SchemaVersionError`，回滚=停服恢复
  备份+旧二进制，不做原地降级。

**存量 K1 行**：不自动回填。`GET /ontology/state-plans?candidates=true` 分
`upcoming`（`valid_from>now`）与 `overdue`（`valid_from<=now`）；overdue 只
告警/人工处置，不静默改；upcoming 可 `promote` 转 planned。存量 overdue 的
active 未来 has_state 仍可能已进入当前读面，登记为已知限制并要求运维巡检。

### 3.2 计划创建（D13-2=A）

在 `admission.admit()` 中分两段，**不得提前落库**：

1. **主体消解后、内容判重/本体校验前**：跑 subject 级 due sweep；判定是否
   plan intent（`has_state` + `valid_from>now` + 主体挂启用状态机 + D-27 on +
   非 pack_import）；做同槽/精确目标预检；只判定不 INSERT；
2. 通过 `_checkVerifiability`、ontology、SHACL、窗口判定后，才
   `upsertFact(..., initialStatus='planned')`（同一 store 写事务）；随后
   `_attachLineage` 活动 kind=`state_plan_created`；
3. 预检规则：
   - 同槽已有 planned（含不同 object）→ 4xx `state_plan_already_pending`；
   - 非未来 `has_state` 精确命中 planned → 4xx `state_plan_target_pending`
     （不能静默折回；用户先 activate/reject）；
   - 精确目标 active 且当前有效 → 普通 dedupe；
   - 精确目标 active 但窗口已过 / non-active → 4xx
     `state_plan_target_not_replannable`（D13-6 终局）；
   - 其他 content/triple 折回命中 planned → 4xx（不吞写）；
4. `upsertFact` 的 IntegrityError 竞态：回读 winner，只有 winner 为 planned 才
   回 `state_plan_created`；winner 为 active/其他 → 4xx `state_plan_target_raced`，
   不虚报计划；
5. `_judgeConflicts`/`_derive`/`_supersedeStateTransition` 对 planned 跳过；
   回执 `segmentsApplied` 带 `state_transition_deferred`+`state_plan_created`；
6. D-27 off：不创建 planned，保持 K1 旧行为；存量 planned 继续 pending，
   sweep no-op，需显式 activate/reject；
7. `pack_import`：预检拒收**所有** `predicate='has_state'` 事实（4xx
   `state_plan_import_unsupported`），因为该 profile 无状态机校验/supersede；
8. `graph_backend.writeTriple` 若用于生产未来 has_state，同样拒收或改走本入口；
   当前仅测试/rebuild 用，登记 R5。

### 3.3 到期激活（D13-3=A）

新模块 `knowledge/foundation/state_plan_activation.py`：

`activateDueStatePlans(store, agentId, tenantId, subjectKey=None, now=None)`：

- `requireTenant(tenantId)`、agent 非空；写触达传 subjectKey，admin 端点可全 agent；
- 查询 **仅 due**：`status='planned' AND valid_from<=now AND tenant/agent`
  （未到期不查、不 reject）；
- 按 `(valid_from, recorded_at, rowid)` 排序；同槽唯一索引保证至多一条；
- 每条 `activateStatePlan`：
  1. `with store.batchScope():`（锁沿整段持有）；
  2. 读 plan 行；**前置**：tenant/agent 匹配、`status='planned'`、
     `valid_from<=now`、`valid_until` 空或 `>now`；不满足 → `rejectStatePlan`；
  3. 以 tenant/agent/subject/predicate 读 active 当前状态（排除自身），
     复用公共 `evaluateStateTransition`（states/transition/guard）；machine 缺失/
     停用显式 `machine_missing`；
  4. 失败 → `rejectStatePlan`（CAS `status='planned'` → `retracted` + plan rejected +
     reason + retracted_at + 版本 + `state_plan_rejected` 活动）；
  5. 通过 → CAS
     `UPDATE ... SET status='active', state_plan_status='activated',
      state_plan_activated_at=? WHERE fact_id=? AND status='planned'
      AND state_plan_status='planned'`；rowcount=0 → 409/幂等空；
     对同 tenant/agent/subject 所有 active `has_state` 旧行（排除新行）
     走 `activeStateFacts`+`supersede`；写版本/活动/指标；
  6. `conflictJudgement="skipped_state_plan_activation"` 显式写入 activity；
     推导在事务提交后经既有 admission gate 重跑（失败记 `derivation=failed`，
     不回滚激活；含 `_deriveState.inside` 时记 skipped，不冒充成功）；
- 返回逐条 `{fact_id,status,reason,derivation}`；无 due 返回 `[]`。

**并发/事务**：重校验与 CAS 在同一 `batchScope`/锁内，writer 无法插队；
activate/reject 均 CAS；`admitBatch` 的 per-item savepoint 外先跑 sweep，
避免某项失败回滚激活（指标可事务后置，接受 overcount 并写明）。

**触发**：`admission.admit()` 主体消解后（subject 级）；`admitBatch` 批前
（agent 级）；`POST /ontology/state-plans/activate`（admin，agent_id 必填，
仅登录租户）。不做后台调度；无触达时保持 planned，当前读旧值。

### 3.4 拒绝/列表/提升（D13-4=A）

- `POST /ontology/state-plans/{fact_id}/reject`（admin，仅登录租户）：
  先取 fact；不存在或 tenant/agent 不符 → 404（先于状态判断，避免泄露）；
  非 planned → 409；reason 必填 ≤200；`rejectStatePlan` 单事务；
  全局审计只写 fact_id/tenant/actor/action，不写自由文本；
- `GET /ontology/state-plans`（admin）：tenant 登录态、agent 可选；
  status/due/upcoming/overdue 过滤；候选/详情最小字段；
  跨租户 fact_id 详情 404；
- `POST /ontology/state-plans/{fact_id}/promote`（admin）：
  条件 UPDATE：`tenant/agent` 匹配、`status='active'`、`predicate='has_state'`、
  `valid_from>now`、机器启用、同槽无 planned、窗口未过；
  CAS 成功才转 `status='planned'`+`state_plan_status='planned'`+版本/活动；
  rowcount=0 → 409；
- rejected 为终局：`reviveRetracted`/`rollback`/通用 `retract` 对
  `state_plan_status != ''` 行拒绝（ValueError/409），只允许专用入口。

### 3.5 读面与租户（D13-5=A）

| 面 | 处置 |
|---|---|
| `currentFactWhere`/searchable/export/SPARQL/rule/graph/action/baseline | 不改：`status='active'` 自动排除 planned/retracted |
| `factsBitemporal` | 单一入口加 `includePlanned=False`，默认只保留 `state_plan_status IN ('','activated')`（planned/rejected 不出现）；knownAt 的计划行事务时间用 `COALESCE(NULLIF(state_plan_activated_at,''), recorded_at)`；REST search/as_of、MCP query、function selector 自动覆盖 |
| `currentState` | `tenantId` 改必填 keyword + `requireTenant`；SQL 加 tenant |
| `activeFactsForPredicate` | `tenantId` 必填 keyword + `requireTenant`；更新 5 处生产调用（validation 3/shapes 1/action_runtime 1）+ 测试 |
| `factsForSubject` | 激活/`_supersedeStateTransition` 改走新 `activeStateFacts(agent,tenant,subject,predicate)`；`factsForSubject` 本身补 tenant 可选并用于内部时显式传 |
| `subjectType/assertedTypesOf/_subjectHasMachine` | 加 tenant 参数；状态机/验证路径显式传；不靠 subject_key 哈希隐式隔离 |
| `validation._stateTransitionFindings` | 抽出公共 `evaluateStateTransition`；写入/激活共用；结构守卫禁第二份 transitions/guard |
| TKG | `TKGModule.bindTenant`；`detect_conflicts(tenantId)`；`detect(effectiveOnly=False)` 默认不变，仅诊断传 True 在候选进分组前过滤；query/stats/history/retracted 全带 tenant/agent；manager/HTTP 从登录态透传 |
| MCP | `ontology_state` 经 currentState；`ontology_derive` 改 `currentFactWhere`；`ontology_compute`/`ontology_query` 的 asOf 经 `factsBitemporal`（已排除 planned） |
| pack_import | 拒所有 has_state；`_baseline` 精确命中 planned 当冲突/4xx，不静默 dedupe |
| graph_backend.writeTriple | 未来 has_state 拒收或改走 gate；当前测试/rebuild 用，登记 |
| bulk/enterprise | 经 gate；A/B 纳入 bulk/enterprise 文件；确认无 profile 跳过 |
| 版本/复活 | `_VERSION_RESTORE_FIELDS` 加三列；旧快照缺列按 `''` 归一；plan 行 rollback/revive 拒绝；`retract` 对 plan 行拒绝 |
| `fillValidityWindow` | 不改；planned `valid_from` 插入时写定，不靠补窗 |

### 3.6 指标/活动

- `neurova_state_plan_planned_total`
- `neurova_state_plan_activated_total`
- `neurova_state_plan_rejected_total{reason}`：reason 只用固定枚举
  `manual/window_expired/illegal_transition/machine_missing/guard_missing/lifecycle_invalid`；
- `neurova_state_plan_promoted_total`
- activity：`state_plan_created` / `activated` / `rejected` / `promoted`，
  `tenantId=目标租户`；`lineage.ACTIVITY_KINDS` 同步增四项；
- 不含包名/主体/事实/自由文本；审计最小字段（fact_id/tenant/actor/action）。

## 4. 待裁定

| 编号 | 选项 | 推荐 |
|---|---|---|
| D13-1 载体 | A=status planned + 三列 / B=平行状态字段 / C=独立表 | **A** |
| D13-2 创建 | A=admission 内统一 / B=外部命令 | **A** |
| D13-3 激活 | A=写入触达+admin 命令 / B=后台调度 | **A**（v1 不调度） |
| D13-4 拒绝 | A=retracted+rejected 终局 / B=ignored | **A** |
| D13-5 TKG | A=诊断 effectiveOnly / B=保持历史 temporal | **A** |
| D13-6 再计划 | A=4xx 终局 / B=revive / C=新代际 | **A**（B/C 另卡） |
| D13-7 跨租户 | A=仅登录租户 / B=平台管理员 | **A** |
| D13-8 存量 K1 | A=候选+promote / B=自动回填 / C=不回填 | **A**（overdue 只告警） |
| D13-9 同槽多计划 | A=至多一个 pending / B=允许排队 | **A**（链式=激活后再计划） |

## 5. 红绿灯（14 格，先红后绿）

落点固定 `tests/unit/knowledge/test_statePlanActivation.py`（新增）；每格给
`pytest` 命令与断言。

1. `test_planCarrierPersists`：建 term/type/启用状态机 → 写未来 has_state；
   断言 `status='planned'`、plan_status planned、valid_from 未来、活动
   `state_plan_created`；普通未来非 has_state 仍 active。
2. `test_planInvisibleToCurrentAndBitemporal`：到期未激活时
   `searchableFacts/currentState/activeFacts/export/SPARQL/rule/factsBitemporal(asOf/knownAt)`
   均不含 planned；rejected 也不出现在 asOf/knownAt；旧 active 仍 current。
3. `test_activationRevalidates`：到期后改机器/guard/当前状态使迁移非法 →
   `status='retracted'`、plan rejected、currentState 仍旧值、再次 reject 409。
4. `test_activationAtomic`：合法到期 → activated + 旧行 superseded；注入
   supersede 失败 → 无 activated 半状态、旧值仍 active。
5. `test_activationCASAndConcurrency`：重复 activate 0/409；并发 activate/reject
   只一个生效；writer 在重校验窗口插入不改变结果（锁内重读）。
6. `test_activationChainSequential`：created→paid 激活后再计划 shipped 并激活，
   最终 shipped current；同槽第二条 pending 创建 4xx。
7. `test_planRejectAndLifecycleGuards`：planned→retracted+rejected+reason；
   rollback/revive/retract 被拒；跨租户/不存在 404，非 planned 409。
8. `test_tenantIsolationExplicit`：直接造同 subject_key、不同 tenant 的 fact；
   currentState(tenantB,keyA) 空、activeFacts(tenantB,keyA) 空；
   B 激活不 supersede A 的 has_state；非 admin 403。
9. `test_tkgEffectiveOnly`：detect 默认仍产 temporal；TKG 诊断传 effectiveOnly
   后当前 A+普通未来 B+查询 C 中 B 不进分组；candidateFacts 仍含普通 future/expired，
   但 planned 不在候选（计划态由 status 排除）。
10. `test_noSecondStateMachineEvaluator`：结构守卫确认激活与 validation 共用
    `evaluateStateTransition`，无第二份 transitions/guard 遍历。
11. `test_legacyCandidates`：upcoming 候选 promote → planned；overdue 候选只
    告警/不自动改；非候选 4xx；promote CAS/同槽冲突 409。
12. `test_d27OffMatrix`：off 不新建 planned、未来 has_state 照旧 supersede；
    存量 planned 保持 pending、sweep no-op；on 正常。
13. `test_packImportRejectsAllHasState`：包内 current/future has_state 均 400
    `state_plan_import_unsupported`，零新增。
14. `test_v64MigrationAndVersionRestore`：fresh/reopen/user_version=64；迁移
    重放不重复列；旧二进制 SchemaVersionError；旧快照缺列归一；rollback plan 行拒。

## 6. A/B 面（精确文件）

`test_current_fact_visibility.py`、`test_currentFactGraphWindows.py`、
`test_currentFactReasoningWindows.py`、`test_currentFactActionWindows.py`、
`test_fact_lifecycle.py`、`test_foundation_write_transaction.py`、
`test_stateMachineValidation.py`、`test_stateEventBridge.py`、
`test_actionStateChange.py`、`test_actionPrecondition.py`、
`test_conflictTemporalWindow.py`、`test_conflict_judge_kinds.py`、
`test_conflict_single_implementation.py`、`test_mcpOntologyServer.py`、
`test_bitemporalQuery.py`、`test_bitemporalRestWiring.py`、
`test_fact_versions.py`、`test_lineage_ledger.py`、
`test_tenant_isolation.py`、`test_bulkLoad.py`、
`test_enterpriseInitialBulkLoad.py`、`test_enterpriseIngestAdmission.py`、
`test_knowledgePackExport.py`、`test_knowledgePackImport.py`、
`test_fact_store_foundation.py`（版本钉值改 64/latest_version）。
逐文件跑基线/改后，失败集合零新增；预存失败如实列。

## 7. live-verify（可执行模板）

启动：清代理、项目 `.venv`、临时 `NEUROVA_DATA_DIR`、固定端口 9597、
`NEUROVA_ONTOLOGY_TEMPORAL_CONFLICT_WINDOW=on`；admin JWT 或 service token。

1. 建 term/type/状态机/主体；写未来 has_state → 200
   `segments_applied` 含 deferred+state_plan_created；sqlite 断言
   `status='planned'`、`state_plan_status='planned'`、`valid_from>now`。
2. 写一条无关事实 → 计划仍 planned（不得被 sweep 误拒）；
   `/knowledge/search`、`/facts/bitemporal?as_of=...` 不含该行。
3. 用 `POST /state-plans/activate`（未到期）→ 空列表；写一条 `valid_from=now+2s`
   的计划并等待 3s 后再 activate → activated，旧 has_state superseded，
   `ontology_state` 返回新值；`/metrics` planned/activated 增 1。
4. 构造到期但 guard 缺失的计划 → rejected+retracted，currentState 仍旧值、
   `state_plan_rejected_total{reason="guard_missing"}` 增 1。
5. reject 端点：跨租户/不存在 404、已激活 409、planned 200；activity/版本/
   security 审计字段核对。
6. 双租户（同 label 不同 subject_key，另用 store 级同 key 两行测 SQL）：
   B 查询/激活不读/不改 A；非 admin 403。
7. pack import 带 has_state → 400；bulk/enterprise 路径计划创建/失败 finding
   按各自语义。
8. 重启/迁移：`user_version=64`、备份文件存在、旧二进制打开失败；
   临时根删除。

## 8. R5 命中点清单

`currentFactWhere`（50+ 处）、`status='active'` 直读（MCP derive、TKG、
action）、`factsBitemporal`（REST/MCP/function selector）、
`activeFactsForPredicate`（5 处）、`currentState`、`factsForSubject`、
`subjectType/assertedTypesOf/_subjectHasMachine`、`_stateTransitionFindings`、
`candidateFactsForConflict/detect_conflicts`、`mcp_ontology_server` 三读面、
`pack_import`、`graph_backend.writeTriple`、`upsertFact` 折回、
`_rejectNonEffectiveWindow`、`lineage.ACTIVITY_KINDS`、`_VERSION_RESTORE_FIELDS`、
`retract/reviveRetracted/rollback`、`foundation_schema` 版本链、测试夹具。

处置标记：**改**（显式 tenant/窗口/计划守卫）、**自动覆盖**（status='active'）、
**登记遗留**（fillValidityWindow、bulk/dryRun/enterprise 既有破坏面）。
不得只改三处读面就宣称闭环。

## 9. 影响面与风险

- v64 旧二进制不能开库：备份/恢复是唯一回滚；
- `status` 扩值影响所有状态分支，需闭集常量/守卫；
- 激活与推导/冲突/写入顺序由锁+测试钉住；冲突在激活时显式 skipped，不假装跑；
- 不做调度时计划需写入/命令触达；overdue 存量 K1 行只告警；
- 同目标再计划 4xx（D13-6），状态机回环另卡；
- pack import 所有 has_state 拒收，可能改变现导入行为（诚实 4xx）；
- 批 2+3 必须同批上线，避免只积 planned 无激活。

## 10. 实施顺序与估算

1. v64 callable 迁移 + 备份 + status/三列/两索引 + 读面 A/B（约 1.5 日）；
2. admission 计划创建/预检/折回拒收 + pack/graph 拒收 + 红 1/2/13（约 1.5 日）；
3. 激活模块（锁内重校验/CAS/supersede/推导）+ 红 3–6（约 2 日）；
4. reject/promote/list + TKG/MCP/租户收口 + 红 7–12/14（约 1.5 日）；
5. 全量 A/B + live-verify + 文档/索引（约 1 日）。
约 7.5 日；批 2+3 同批上线，其余按依赖顺序。

## 11. 不照搬清单

不引入第二套冲突裁决/状态迁移求值；不改普通事实窗口；不做查询面时序改写；
不依赖后台调度；不删除计划证据；不把 planned 伪装成 active；不做跨租户
activate/reject（无平台能力前）；不把自由文本写进指标 label。