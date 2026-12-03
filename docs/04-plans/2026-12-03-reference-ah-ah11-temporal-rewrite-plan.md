# reference_ah AH-11 立项（拆卡版 v8）：冲突裁决时效窄修

> **状态：立项文档 v8（2026-12-04，七轮评审后范围再收口，待评审）。未过评审前不动生产代码。**
> 本卡＝**K1 窄修**：未来/已过期事实不参与当前值裁决（普通 `record` + 状态机
> `_supersedeStateTransition`），并修迁移门的 newest-state 口径。**K1b（计划行载体/
> 激活重校验/拒绝操作）移出到 K2（另立卡）**，本卡以已知限制诚实登记。
> 查询面移出 AH-12（挂起）；A1 窗口改写放弃。

## 0. 评审回执（v8 只写"改至何处"）

| 第七轮项 | v8 处置 |
|---|---|
| P1-A 拍板 A 未换迁移校验口径 | §3.2b：**newest 口径下沉到 `activeFactsForPredicate`（`ORDER BY recorded_at DESC, fact_id`）**，`_stateTransitionFindings` 直接受益；`currentState` 同口径；`validation.py`/`term_registry.py` 入 R5；红格 #11 保留 |
| P1-B K1b 无载体 | **移入 K2（另立卡）**；本卡 §5 登记"defer 计划行无独立载体、激活重校验未落地、双状态窗口持续到下一次裁决/人工"；删除 `state_transition_revalidated`/`state_activation_rejected` 等未落地命名 |
| P2 #7 旧契约 | §4 #7 按 v7 契约逐句重写（auditSink→receipt.auditIds→store.activity） |
| P2 主计划 §8.1 行错 | 本次提交修 D-23/D-27 两行 + 计数 14 + §1659 改 v8 |
| P2 auditIds 无读点 | §3.4：**2D admission 端点回执加 `audit_ids`**（一个生产读点）；action_runtime 消费登记后续 |
| P2 状态机无审计/命名乱 | §3.4：defer/过期两分支 `insertActivity`（kind=`state_transition`）；命名统一为 `state_transition_deferred`/`state_new_not_effective`；`state_old_not_effective` 防御性保留 |
| P2 policy_basis 无红格 | §4 #13 on/off 对照（legacy pending 含非有效成员 → on 追加 `policy_basis`、off 不写） |
| P2 D-27 文案落点 | §3.5 列全：`defaultOffFlags`、`knowledge_observability`、名册测试文档、`NeurUI/src/api/modules/ontology.ts:328`、`KnowledgeEvalPage.vue:187/334`、`_ontologySection.ts` 11 语言（过 locale-consistency） |
| P2 tkg 读面旧口径 | §5 已知限制：`TKGModule.detect_conflicts` 仍报未过滤诊断（写路径已新语义；读面另卡）；R5 补 `mcp_ontology_server` 一行 |
| P2 #12 无夹具 | #12 移入 K2（随 K1b）；本卡红格为 1–11 + 13 |
| P2 effectiveFactIds 三类空结果 | §3.2a：按 `fact.status` 三支分类（future→defer；expired/非 active→`state_new_not_effective`/`invalid_new_state` 不取代），不落"有效→上限"错支 |
| P2 fillValidityWindow 归因 | §5 修正：re-entry 抛错根因是 `upsertFact` 同三元组折回（`:975-1003`），非 fillValidityWindow 本身；排除仍成立 |
| P3 | `currentState`/`activeFactsForPredicate`/action 回读三处统一 `recorded_at DESC, fact_id` tie-break；LRU 只去重审计不压指标；§0 节号对齐 |

## 1. 目标与非目标

**目标**：当前值裁决与状态机写路径只以当前有效事实参与（未来 defer、过期/非 active 不
supersede）；有效成员不足或无真实差异时跳过并留可读审计；迁移门按 newest-state 识别当前状态。

**非目标**：查询面（AH-12）；`currentFactWhere` 读面；写窗口（A1 放弃）；复活既往
superseded；`detect`/`tkg` 读面契约；批次代际；`fillValidityWindow` 行为（§5 排除）；
**K1b（计划行载体/激活重校验/拒绝操作）——移 K2**。

## 2. 现状证据（七轮评审核实）

- `record` 唯一生产调用点 `admission._judgeConflicts`（`:604-613`，丢弃返回值）。
- 状态机新状态：`admission.py:522-531` 只校验新旧 active，未来/过期新状态都会 supersede 当前。
- **迁移门**：`validation.py:267-270` 取 `activeFactsForPredicate(...)[0]`；`term_registry.py:792-800` 无排序 → 双状态窗口取旧行（P1-A 根因）。`action_runtime.py:164` 已 `recorded_at DESC`（无 tie-break）。
- `factsForSubject` 已套 `currentFactWhere`（`knowledge_facts.py:1166-1175`，无 ORDER BY）。
- `insertActivity` 返回 id（`:1847-1861`）；`core/metrics.py` 指标单源；`/metrics` 在 `app.py:860`。
- `upsertFact` 同三元组/内容折回（`:964-1003`、`admission.py:342-372`）：re-entry 抛错根因。
- `productionAdmissionGate` 每次新建 judge（`:721`）→ LRU 必须模块级。

## 3. 设计（K1）

### 3.1 单点有效过滤与 record 数据流

`effectiveFactIds(factIds, *, now, tenantId)`：`currentFactWhere(now)` SQL 过滤，同租户、
不按 agent；空列表短路。`record(tenantId, auditSink=None)`：`conflict=detect()` →
`members=effectiveFactIds(...)` → `factsByIds` 复原 → `len>=2 且 _hasValueDistinct`
才成账；否则跳过（§3.4）。四件只接 members；`kind/severity` 按 members 重算；返回 dict
的 `member_fact_ids/cross_agent/subject_key` 重算；**`record` 不再产出 `temporal`**
（temporal 仅 detect/tkg 读面，已知限制）。返回形状保持 `List[Dict]`，`auditSink` 出参。

### 3.2 状态机 `_supersedeStateTransition`

**(a) 新状态三支分类**（按 `fact.status` + `effectiveFactIds([factId])`）：
- 未生效（`valid_from > now`，active）→ **defer**：不 supersede、返回
  `state_transition_deferred`、写 activity+指标；
- 已过期或非 active（expired/superseded/retracted）→ **`state_new_not_effective`**：
  不 supersede、写 activity+指标（诚实错误，不落"有效→上限"错支）；
- 有效 → 走 supersede 上限逻辑（旧状态经 `factsForSubject` 天然当前有效）。

**(b) newest-state 口径（P1-A 修法）**：`activeFactsForPredicate` 加
`ORDER BY recorded_at DESC, fact_id`（tie-break），`_stateTransitionFindings`/
`StateMachineRegistry.currentState`/action 回读三处同口径；`validation.py`/`term_registry.py`
入 R5。
**（c）K1b 移出**：defer 计划行无独立载体、激活重校验/拒绝操作未实现——§5 已知限制。
双状态窗口在计划生效后持续，直到下一次同槽 `record` 裁决（通常 auto_resolved；manual
时待人工）或人工处置。

### 3.3 `resolveConflict`

winner ∈ members ∩ effective（同租户）；非有效 loser 不 supersede；active 先判（保
`test_conflict_winner_lifecycle` 的 match="active"）。legacy＝pending 含非有效成员；
**on 档**事务内 `policy_basis` 追加 `legacy_non_effective_members`，**off 档不标注**；
不迁移/不关闭旧 pending（登记）。

### 3.4 指标与审计

- `core/metrics.py`：`neurova_knowledge_conflict_skipped_total{reason}`（member_lt_2|
  no_value_distinct|state_transition_deferred|state_new_not_effective；`state_old_not_effective`
  防御性保留）。
- 审计：`insertActivity` id → `record` 经 `auditSink`；`_judgeConflicts` 收集 →
  `AdmissionReceipt.auditIds`（尾部默认空）；**2D admission 端点回执加 `audit_ids`**
  （生产读点）；action_runtime 消费登记后续。状态机 defer/过期分支直接
  `insertActivity(kind="state_transition")` 返回 id（经 receipt 透出）。
- LRU：模块级 `OrderedDict`+`RLock`+上限 256，key=`(tenant, subject, predicate, reason,
  member_sig)`；**只去重审计，不压指标**；测试需提供 reset helper。

### 3.5 D-27（默认 on）

`NEUROVA_ONTOLOGY_TEMPORAL_CONFLICT_WINDOW`：unset/非法回落 on、call-time 读；名册登记
`declaredDefault="on"`+`envKey`；同步 `TICKET_FLAG_IDS`（14 项）与默认态参数表；主计划
§8.1 补 D-27 行（读数 `foundation.conflict_judge.temporalConflictWindowMode`，D-23 行
恢复原读数）；文案落点：`defaultOffFlags`、`knowledge_observability`、名册测试文档、
`NeurUI/src/api/modules/ontology.ts:328`、`KnowledgeEvalPage.vue:187/334`、
`_ontologySection.ts`（11 语言，过 locale-consistency）；on/off 矩阵四行（record/状态机/
resolveConflict/指标审计）。

## 4. 红绿灯（先红，逐格红字）

1–6、8–10 同 v7（#5 钉死无 cardinality 夹具；#9 未来状态、#10 过期状态）；
7 `test_skippedAuditDiscoverable`：`record(auditSink)` 收集 id、receipt.auditIds 携带、
`store.activity(id)` 可读、2D 端点回执含 `audit_ids`（今天红：无 auditSink/字段/端点）；
11 `test_legacyStateSuccessorAccepted`：双状态窗口下写合法后继，`activeFactsForPredicate`
返回最新（`paid`）→ 通过（今天红：取旧 `created` 拒）；
13 `test_legacyPolicyBasisAnnotatedOnOff`：on 追加 `policy_basis`、off 不写（今天红）。

回归守卫：`detect` 分类（`test_conflict_judge_kinds`）；读面逐位；`tkg_module` 输出不变
（已知限制）。

绿灯：全绿 + A/B（v7 清单 + `test_ontology_population_loop`、
`test_extraction_lands_in_read_graph`、`test_entry_erasure_faces`、
`test_defaultOffFlagRegistry`）。

## 5. 已知限制与排除项

- **K1b 未实现**：defer 计划行无独立载体/标记；无激活时重校验；"拒"无数据操作；
  双状态窗口持续到下一次同槽 record（通常 auto_resolved；manual 待人工）或人工处置。
- `fillValidityWindow` 不改；re-entry（A→B→A）抛错根因＝`upsertFact` 同三元组折回
  （`:975-1003`）/admission 折回（`:342-372`），非 fillValidityWindow 本身；另含
  content-key 折回。登记后续卡。
- `record` 不再产出 `temporal`（temporal 仅 detect/tkg 读面）。
- `TKGModule.detect_conflicts` 诊断读面仍报未过滤冲突（写路径已新语义）；R5 记
  `mcp_ontology_server`（currentState 消费方）不受语义变更影响（仅读最新）。

## 6. live-verify 模板

同 v7（库路径 `…\knowledge\knowledge_facts.db`、/metrics 860、双租户、D-27 off 复跑）；
新增断言：2D 回执 `audit_ids` 非空、状态机 defer 行 activity 可读。

## 7. AH-12（挂起）与编号

移出内容同 v7（historicalFactWhere/第三集合/D-26 保留/高精度触发集/external_id 标记/
30 天窗定策）；触发＝owner 书面需求；验收 ≥0.8 按类型。编号：D-24 AH-6、D-25 AH-9、
D-26 AH-12 保留、D-27 本卡；**K2（计划行载体/激活重校验）另立卡，编号待定（建议 AH-13）**。

## 8. 纪律/命中表

R1 两写路径+迁移门 newest 在生产点；R2 跳过/拒收有指标+审计（状态机分支也写 activity）；
R3 红格 1–11/13 先红；R4 §6；R5：`conflict_judge.record`、`admission._supersedeStateTransition`、
`knowledge_facts.activeFactsForPredicate`、`term_registry`（排序）、
`StateMachineRegistry.currentState`、`admission._judgeConflicts`/2D 端点（audit_ids）、
`insertConflict`（不改）、`resolveConflict`（加严+policy_basis）、`effectiveFactIds`/
`_hasValueDistinct`、`core/metrics.py`、`insertActivity`、`fillValidityWindow`（不改）、
`defaultOffFlags`+名册+前端文件、`mcp_ontology_server`（读最新）；R6 SQL/Python 单源、
distinct 单函数；R7 不新造裁决器/读路。

## 9. 决策与顺序

D11-C1（过滤 A）/C2（审计 A）/C3（D-27 on A）/C4（defer A）维持。
**K1（约 2 日）**：§3.1+§3.2(a)(b)+§3.3+§3.4+§3.5+红绿 1–11/13。
**K2（另立卡，建议 AH-13）**：计划行载体（事实行 qualifier/专用列/独立表）、激活重校验、
拒绝操作、tkg 读面口径统一。

## 10. 不照搬清单

不做查询面改写（AH-12）；不改 `currentFactWhere` 读面；不写窗口（A1 放弃）；不新增
Python 双谓词；不复用/不改 `factsBitemporal`；不改 `fillValidityWindow`（§5）；不引入
批次代际；不做 v5 迁移；K1 不实现计划行载体（K2）。
