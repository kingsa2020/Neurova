# AH-13 状态计划行载体与激活重校验（K2）立项 v1

> **状态：草案（2026-12-06，待评审；本文件不实施代码）。**
> 来源：AH-11 v14 §5/§7/§9 将 K1b（计划行载体、激活重校验、拒绝操作）移出为 K2；
> 主计划 §7/§14 将本卡登记为 AH-13，归属主计划
> `2026-12-02-reference-ah-ontology-population-retrieval-plan.md`。
> 关联事实源：`2026-12-03-reference-ah-ah11-temporal-rewrite-plan.md`（v14 冻结）。

## 1. 问题（代码证据）

K1 已让未来 `has_state` 写入返回 `state_transition_deferred` 并**不** supersede 当前值，
但 defer 只存在于回执，没有持久载体：

- `admission._supersedeStateTransition`（`knowledge/foundation/admission.py:574` 起）
  在 `valid_from > now` 时直接 `return ["state_transition_deferred"]`，
  不写标记、不留计划身份；
- `currentFactWhere`（`knowledge_facts.py:1216`）只判 `status='active'` 与
  `valid_from<=now<valid_until`；计划行到期后与旧当前值**同时有效**；
- `StateMachineRegistry.currentState`（`state_machine_registry.py:166`）与
  `activeFactsForPredicate`（`term_registry.py:793`）按 `recorded_at DESC` 取最新，
  到期后会把计划行当当前值，但旧行仍 active；双状态窗口没有收敛动作；
- `validation._stateTransitionFindings`（`validation.py:252`）也按 active 事实取
  「当前状态」，没有计划状态概念；
- `TKGModule.detect_conflicts`（`cognitive_layers/memory_layer/modules/tkg_module.py:150`）
  走 `candidateFactsForConflict`，未按当前窗口过滤，未来/过期事实仍可能被报为冲突；
- `currentState` 接收 `tenantId` 但 SQL 未使用租户条件；`activeFactsForPredicate`
  没有 tenant 参数。当前依靠 `subject_key` 内含租户的哈希间接隔离，**不满足**
  §3.1「读路一律显式 tenant_sql_where」的硬约束。

后果：计划生效后没有可判定状态（planned/activated/rejected）、没有到期重校验、
没有拒绝入口，双状态窗口只能等下一次同槽写入偶然收敛；诊断读面与状态读面口径不一。

## 2. 目标与非目标

**目标**

1. 给计划行持久、可查询、租户隔离的载体；
2. 到期的计划行做**激活重校验**：状态机、迁移边、guard 仍成立才激活；
3. 提供管理员拒绝操作，留原因与审计，不删除证据；
4. 统一 `currentState` / 状态迁移校验 / TKG 诊断的「当前有效」口径；
5. 全程不新造第二套冲突裁决器、不改变 `fillValidityWindow` 既有语义。

**非目标**

- 不改 `currentFactWhere` 的普通事实语义（计划行是特例）；
- 不做 AH-12 查询面时序改写；不引入批次代际；
- 不实现后台调度器（若后续要定时激活，另立开关卡；v1 用「写入触达 + 显式运维命令」）；
- 不修 `bulk_load` 整批回滚、`dryRun` 不判 a0、enterprise 非逐行拒等 K1 已登记的
  破坏面；如需要，另开卡。

## 3. 推荐设计

### 3.1 载体（D13-1=B）

在 `knowledge_facts` 增三列（v64 迁移，只增不减）：

| 列 | 语义 |
|---|---|
| `state_plan_status` | `''` 非计划 / `planned` / `activated` / `rejected` |
| `state_plan_due_at` | 计划激活时刻（与 `valid_from` 同值，冗余为显式判据；空=非计划） |
| `state_plan_reason` | 拒绝/重校验失败原因（空=无） |

只对 `record_kind='triple'` 且 `predicate_term_id='has_state'` 的 deferred 写入置
`planned`；普通未来事实不动。`state_plan_status='planned'` 的行**不进入**当前态读面，
直到激活事务把它改成 `activated`。

### 3.2 激活重校验（D13-2=B）

新模块 `knowledge/foundation/state_plan_activation.py`（尺寸纪律：不塞 admission）：

- `activateDueStatePlans(store, agentId, tenantId, now=None)`：
  1. 读本租户本 agent 的 `planned` 且 `due_at<=now` 行（显式 tenant 过滤）；
  2. 以当前状态与状态机重校验 states/transitions/guard；
  3. 通过：单事务把该行置 `activated`，同槽其余 active `has_state` 走既有
     `supersede`，写 activity（`state_plan_activated`）；
  4. 失败：置 `rejected` + `state_plan_reason`，写 activity
     （`state_plan_rejected`），不 supersede 当前值；
- 触发点：
  - 下一次同主体状态写入前（`_supersedeStateTransition` 入口）先跑本主体 sweep；
  - 新增管理员端点 `POST /ontology/state-plans/activate`，参数
    `agent_id`/`tenant_id`（admin；tenant 取登录态，admin 可显式跨租户并审计），
    用于无后续写入时的显式收口；
- 不做后台调度：调度器可靠性尚未作为本卡判据；没有触达时计划保持
  `planned` 且当前读面继续读旧值（诚实限制，不自动把旧值藏起来）。

### 3.3 拒绝操作（D13-3=A）

`POST /ontology/state-plans/{fact_id}/reject`（admin）：

- 只允许 `state_plan_status='planned'`；已激活/已拒绝返回 409；
- 置 `state_plan_status='rejected'` + 原因，调用既有
  `KnowledgeFactStore.retract` 保留行与版本账（不物理删除）；
- 写 activity + security 审计；返回 fact_id/status/reason；
- 同租户校验：fact 不属于当前 tenant → 404（不暴露存在性）。

### 3.4 读面统一（D13-4=A）

- `currentState`：SQL 加 `tenant_sql_where`，并排除
  `state_plan_status='planned'`；取最新有效 `activated`/非计划行；
- `activeFactsForPredicate`：加可选 `tenantId`，状态迁移校验显式传入；
  默认空保持旧调用语义（兼容 66 处旧消费者），但状态机路径必须传；
- `TKGModule.detect_conflicts`：候选先用 `store.effectiveFactIds` 过滤，
  并排除 `planned`；仍复用 `KnowledgeConflictJudge.detect`，不新造判定；
- `mcp_ontology_server` 经 `currentState` 自动得到同一口径，不另写过滤。

### 3.5 版本与开关（D13-5=A）

- v64 迁移（`foundation_schema.py`，只增不减）；不引入 D 系开关：
  载体的 `planned` 状态是缺陷根修，不是可选行为；
- 拒绝/激活命令均 admin-only；失败显式 4xx，不静默降级；
- 回滚：保留列与行（只增不删）；旧代码读 `SELECT *` 不受新列影响。

## 4. 待裁定

| 编号 | 选项 | 推荐 |
|---|---|---|
| D13-1 载体 | A=qualifier 标记 / B=knowledge_facts 三列 / C=独立表 | **B** |
| D13-2 激活触发 | A=后台调度+命令 / B=写入触达+管理员命令 / C=仅管理员命令 | **B**（v1 不做后台调度） |
| D13-3 拒绝语义 | A=置 rejected+retract 保留证据 / B=直接删除 / C=仅忽略 | **A** |
| D13-4 读面 | A=currentState/迁移/TKG 统一排除 planned / B=只改 currentState | **A** |
| D13-5 版本 | A=v64 只增列 / B=复用 qualifier 不动 schema | **A** |

## 5. 红绿灯（先红后绿）

1. `test_planCarrierPersists`: 未来 has_state 写入后，行有
   `state_plan_status='planned'` 与 due_at；普通未来事实无标记；
2. `test_planReadExcludesPlanned`: 到期未激活时 currentState 仍读旧值，
   activeFacts 不含 planned；
3. `test_activationRevalidates`: 到期后迁移边/guard 失效 → rejected，不 supersede；
4. `test_activationSupersedesOld`: 合法到期 → activated + 旧行 superseded（单事务）；
5. `test_activationIdempotent`: 重复 sweep 不重复 supersede/重复 activity；
6. `test_rejectPlanned`: planned → rejected+retracted，行仍在、reason/activity 可读；
7. `test_rejectActivated409`: 非 planned 拒绝 409；
8. `test_tenantIsolation`: 双租户同 agent/同标签，计划与激活互不串；跨租户 reject 404；
9. `test_tkgDiagnosticEffectiveOnly`: 未来/过期/planned 不报冲突；
10. `test_noSecondJudge`: AST/结构守卫确认 TKG 仍复用 `KnowledgeConflictJudge`，
    没有第二份冲突判定。

A/B 面：状态机 7 套件 + `test_conflictTemporalWindow` + `test_tkg*` +
`test_state_machine*` + `test_ontology*`，失败集合零新增。

## 6. live-verify（模板）

真后端 + 临时数据根：建带状态机主体 → 写未来 has_state（planned）→ 读当前仍旧值
→ 显式 activate 到期后（或写入触达）→ 旧值 superseded/新值 currentState；
再写一个到期但迁移非法的计划 → rejected 且当前值不变；reject 端点 409/404/审计；
双租户互不可见；`/metrics`/activity 有激活/拒绝读数。

## 7. 影响面与风险

- `knowledge_facts` 所有 `SELECT *`/INSERT/迁移夹具需补三列默认值；
- `currentState` 的租户过滤是行为收紧，跨租户脏读将变空（应然）；
- 激活 sweep 与普通写入同事务边界：sweep 先于新状态校验，避免新旧计划竞争；
- 不改变 `fillValidityWindow`；双状态窗口的旧行由激活事务显式 supersede；
- 若不做后台调度，到期计划必须被下一次写入或运维命令触达——文档登记为已知限制。

## 8. 实施顺序

1. v64 迁移 + 载体写入（红灯 1/2）；2. activation 模块 + 写入触达（3/4/5）；
3. reject 端点 + 审计（6/7/8）；4. TKG/currentState 统一（9/10）；
5. A/B + 真后端 live-verify + 文档回填。

## 9. 不照搬清单

不引入第二套冲突裁决；不改普通事实窗口语义；不新增查询面时序改写；
不做第三方调度器依赖；不删除计划行证据；不把 `planned` 伪装成 active。