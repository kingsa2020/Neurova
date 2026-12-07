# reference_ah AH-11 立项（拆卡版 v14，K1 实施基线）：冲突裁决时效窄修

> **状态：立项文档 v14（2026-12-05，十三轮评审后收口并冻结为 K1 实施基线）。**
> 冻结声明：v14 为 K1 开工基线；评审残余 P2/P3 转为 K1 红灯测试项（TDD 暴露），不再单独出文档版本。
> 本卡＝**K1 窄修**：未来/已过期事实不参与当前值裁决（普通 `record` + 状态机
> `_supersedeStateTransition`），并统一 newest-state 读口径。**K1b（计划行载体/激活重校验/
> 拒绝操作）移出 K2（建议 AH-13）**，本卡以已知限制诚实登记。查询面移出 AH-12（挂起）。

## 0. 评审回执（v9 只写"改至何处"）

| 第八轮项 | v9 处置 |
|---|---|
| P1 非 active/过期分支把诚实失败变静默成功 | §3.2a：**status∈superseded/retracted 的新状态仍抛 ValueError**（根因诚实）；仅 `status='active'` 且窗口已过 → `state_new_not_effective` 且 2D/action **显式失败**（回执带 reason）；#14 re-entry 红格 |
| P2-1 §8.1 计数未改 | 本次提交改为"由 13 项扩为 14 项"（现 `DEFAULT_OFF_FLAGS` 13 + D-27） |
| P2-2 currentState/action 无红格 | §3.2b 三处同口径（`recorded_at DESC, rowid DESC`）+ **#15 红格**（双状态窗口下 `currentState`/action 回读均最新；今天 `currentState` 红） |
| P2-3 tie-break 非写入序 | 三处统一 `ORDER BY recorded_at DESC, rowid DESC`（rowid=写入序；与 conflict_judge 同法；`fact_id` 是 uuid4 不可作序） |
| P2-4 状态机活动 id 无出口 | §3.4：`_supersedeStateTransition(..., auditSink)`（或返回 `(segments, auditIds)`），`admit` 收集进 `AdmissionReceipt.auditIds`，2D 回执返回 `audit_ids` |
| P2-5 过期按 status 判会漏 | §3.2a 显式三判据：future=`COALESCE(valid_from,recorded_at)>now`；window-expired=`valid_until` 非空且 `<=now`（status 仍可能 active）；non-active=status∈superseded/retracted/expired |
| P2-6 A/B 漏状态机套件 | §4 绿灯补 `test_stateMachineValidation`、`test_stateEventBridge`、`test_actionPrecondition`、`test_ontology_gate`、`test_ontologyShapes`、`test_shapeDryRun`、`test_ontologyValidateEndpoint` |
| P2-7 D-27 文案不完整 | §3.5：给新文案（"Ontology 开关矩阵（D 组，含默认开例外）"与 note 改写），补 `KnowledgeEvalPage.ontology.test.ts:9`"九项"落点；`_ontologySection.ts` 11 语言过 locale-consistency |
| P3 | 删 `invalid_new_state` 悬空命名（统一 `state_new_not_effective`）；0-index 改"十二格"；R5 补 `validation.py`/`action_runtime.py` 并修正 `activeFactsForPredicate` 归属=term_registry；mcp 表述改"读数会从旧行变新行"；`currentState` docstring"至多一条"随口径更新；"补 D-27 行"改"修 D-27 行" |

## 0.1 第九轮回执（v10）

| 项 | 处置 |
|---|---|
| P1 window-expired 显式失败无落点 | **选①：expired 也抛 ValueError**（2D 既有 400、action 既有 ok=False+detail 通道）；删除 receipt.stateTransition 方案；判定期前置到 upsert 之前（避免半截事实）；#10/§6 改断言 4xx/ok=False；defer 语义单列（成功预约，segment 可见，action ok=True） |
| P2-1 §8.1 计数 | 本次提交实际改为"由 13 项扩为 14 项"（用精确替换验证） |
| P2-2 #14 红格矛盾 | 拆分：#14a 红格用「A→B→retract B→重写 A」（今天静默成功）；#14b 绿守卫用「环状状态机合法迁移到已 superseded 行」（今天已 ValueError，钉住不许变绿） |
| P2-3 2D audit_ids 无人读 | 登记为**外部 API 读点**（供调用方排障；前端展示另卡，§5 登记） |
| P2-4 expired 拒写留半截 | 判定期前置到 upsert 前（has_state+expired → 先拒，不落行） |
| P2-5 R5 同根因 | 登记 `narrativeFactForEntry`/`activeNarrativeFact`/`latestFactsByPredicate`/`searchableFacts` 的 tie-break 不一致为后续（§5），本卡不改 |
| P3 | 0-index 改十四格；D-27 文案补 `ontologyStatic.ts:11`、`defaultOffFlags` 注释、`knowledge_observability`；删 `state_old_not_effective` 死标签；恢复 detect/record 共用 `_hasValueDistinct` 表述；A/B 写"7 文件 55 项基线"；D-27 单点谓词 `temporalConflictWindowMode()` 供三处读取 |

## 0.2 第十轮回执（v11）

| 项 | 处置 |
|---|---|
| P1 判定期落点缺失 + content-key 折回绕过 | **落点写死**：前置检查放 `admission.py:374-399`（`_resolveSubject` 后、`upsertFact` 前，且早于 `_judgeConflicts:424`），复用 `validation._stateTransitionFindings` 的 has_state+状态机守卫；**content-key 折回分支 `:342-362` 同样判定**（用 `dupe["subject_key"]` 查状态机当前值）；scope 限 `predicate=="has_state"` 且主体挂状态机；#14a 因此可 4xx（content-key 折回也拦） |
| P2-1 expired 作用域 | §3.2a0：仅 has_state+状态机主体；R5 补生产者 `tkg_module:114`、`enterprise/registry.py:382`、`state_event_bridge.py:129-146`（均在咽喉内，前置检查统一覆盖，逐项标"改/登记"） |
| P2-2 defer 不可观测 | §3.4：2D 回执加 `segments_applied`、action `state_change` 加 `reason/segments`；defer=成功预约（200/ok=True 带 `state_transition_deferred`），expired/non-active=400/ok=False 带 detail |
| P2-3 audit_ids 零读者 | §3.4：2D `audit_ids` + **前端接线**（`NeurUI/src/api/modules/knowledge.ts:820` 类型补 `audit_ids?: string[]`、`GraphWorkbenchPage.vue` 详情显示）；不靠"外部读点"空话 |
| P2-4 §8.1 计数不实 | 本次用多行精确替换（原文跨两行"由 9 项扩为"+"13 项"）改为 14 |
| P2-5 #14 拆分/路径依赖 | §4：#14a 红格=同 content 折回（A→B→retract B→重写 A，钉 content/qualifier）；#14b 绿守卫=三折且环状状态机合法迁移到 superseded（今天已 ValueError）；文字限定各路径 |
| P3 | 标题 v11；删 `state_old_not_effective`；A/B 写"7 文件 55 项"；D-27 补 `ontologyStatic.ts:11` 与三处读取（record/状态机/resolveConflict）；§3.4 与 §3.2a defer 矛盾统一；§6 改"4xx detail/action detail"；§3.2a 判据注明复用 `_instant`+`currentFactWhere` 同表达式 |

## 0.3 第十一轮回执（v12）

| 项 | 处置 |
|---|---|
| P1 dupe 判定输入未写死 | §3.2 新增 **（a0）前置判定期**：`now` 每次 admit 只算一次；判定输入＝dupe 行（`status/valid_from/valid_until`）或待写窗口，经 `_instant` 归一；**落点钉在 `admission.py:349 fillValidityWindow` 之前**与 `:374-399` upsert 之前；判据优先级 **non-active > window-expired > future > 有效**（重叠时前者胜，superseded 不得当 defer）；#14a 因 `dupe.status=superseded` 得 4xx |
| P1 defer 决策未串通 | (a0) 产出三态决策（normal/defer/reject）随 `admit` 传递；`_supersedeStateTransition` 收到 defer 时**跳过 supersede**，activity/指标只记一次；单一 `now` 避免 valid_from≈now 双判 |
| P2-1 三生产者/破坏面 | §8 R5 补 `tkg_module:114`、`enterprise/registry:382`、`state_event_bridge:129-146`（均在咽喉内统一覆盖）；**破坏面登记**：`/memory/tkg/facts` 与 enterprise import 的过期 has_state 写入将由 200 变 400/逐行拒 |
| P2-2 defer 语义矛盾 | §3.4 统一：defer=成功预约（200/`state_change.ok=True` 带 `state_transition_deferred`）；expired/non-active=失败（400/`ok=False` 带 detail）；2D 回执 `segments_applied`/`audit_ids`、action `reason/segments` |
| P2-3 audit_ids 零读者 | §3.4 写明前端接线：`knowledge.ts:820` 类型补 `audit_ids?: string[]`；`GraphWorkbenchPage.vue` 增加**详情面板**（含 `audit_ids` 与 reason），新增 i18n 键补 11 语言 |
| P2-4 §8.1 计数 | 已实改（主计划 :1171 "由 13 项扩为 14 项"） |
| P2-5 #14 拆分 | §4 追加 v12 修订：#14a 红格＝同 content 折回（dupe.status=superseded，今天静默 200）；#14b 绿守卫＝**content 不同、三元组相同**、环状合法迁移到 superseded（今天 ValueError，钉住不许变绿） |
| P3 | 删死标签；A/B 改"7 文件 53 静态项（参数化 55）"；D-27 补 `ontologyStatic.ts:11` 与单点谓词三处调用；§3.1 `record` 签名补全；§3.2a "保持今日诚实失败"限定三折/异 content + dupe 判定 |

## 0.4 第十二轮回执（v13）

| 项 | 处置 |
|---|---|
| P1 单 now 未串到 record（主 supersede 写者） | §3.1/§3.2a0：`_judgeConflicts(request, now)` → `record(..., now=now)`；defer 决策同时传 record（defer 跳过成账）；**record 是主 supersede 路径**写入正文；两处共用 a0 的同一 `now` |
| P2-1 §4 正文未拆 #14 | §4 新增 4.1 小节：#14a 红（同 content 折回+dupe.status=superseded）、#14b 绿守卫（content 不同/三元组相同/环状合法迁移）；旧单格 #14 退役 |
| P2-2 dupe 输入未合并窗口 | a0 判定值＝`COALESCE(dupe.valid_from, _instant(request.validFrom), dupe.recorded_at)` / `COALESCE(dupe.valid_until, _instant(request.validUntil))`，在 fill 之后按同一合并值判 |
| P2-3 a0 落点/错误优先级 | 钉在 **SHACL 之后、`upsertFact` 之前**（`:399` 后），不改既有校验优先级 |
| P2-4 action 无窗口 | action 语义收窄：仅 non-active=ok=False 可达；defer/expired 语义经 REST/2D（action 不带窗口字段，属 K1b/K2） |
| P2-5 破坏面不全 | 追加 `/graph/instances:2004-2115`、MCP `ontology_admit:338`、`graph_bridge` 抽取重放/推导复活路径（历史窗口 has_state 写入将 200→400）；均登记 §5 |
| P2-6 §5 tie-break 漏登记 | §5 补 `narrativeFactForEntry`/`activeNarrativeFact(s)`/`latestFactsByPredicate`/`searchableFacts`（recorded_at 无 rowid tie-break，后续卡） |
| P2-7 前端 reason 无来源 | 2D 回执加 `reason`（defer/失败），前端详情读 `segments_applied/audit_ids/reason` |
| P2-8 D-27 矩阵无内容 | §3.5 展开四行矩阵正文：record/状态机/a0/resolveConflict/指标 各自 on/off 行为 |

## 0.5 第十三轮回执（v14，冻结）

| 项 | 处置 |
|---|---|
| P1 now 与 recorded_at 不一致（record 过滤掉本笔自身） | §3.1：`upsertFact(..., recordedAt=now)`（新行 `recorded_at==now` 满足 `<=`），`effectiveFactIds` 显式保留本次写入 factId；a0 from 侧回退同 `now` |
| P2 签名默认值致既有测试 TypeError | `record(subjectLabel, predicateTermId, tenantId="default", *, now=None, decision=None, auditSink=None)`；`now=None` 时内部取一次 `_instant`；18 处既有调用零改动 |
| P2 defer 决策无入口 | `_judgeConflicts(request, now, decision)`；`record(..., decision=deferred)` 时 detect 后跳过成账（不调 insertConflict/_applySupersede）；`_supersedeStateTransition(..., decision)` 跳过 supersede；审计/指标单次 |
| P2 #14a token 口径 | non-active 与 window-expired 统一抛 `ValueError("state_new_not_effective:<reason>")`（reason=non_active|window_expired）；2D/action 既有 400/ok=False 通道；#14a 断言含该前缀 |
| P2 旧 #14 与计数 | §4 删旧单格 #14（仅留 #14a/#14b）；§8/§9 红格改为 1–11/13–15（#14b 为绿守卫） |
| P2 §5 登记缺失 | §5 正文补 tie-break 五项与破坏面（bulk_load 整批回滚/dryRun 不判 a0、enterprise initialBulkLoad、MCP fact_submit ValueError 逃逸）；删除不实的 MCP ontology_admit/graph_bridge 窗口条目 |

## 1. 目标与非目标

**目标**：当前值裁决与状态机写路径只以当前有效事实参与（future defer、window-expired
explicit-fail、non-active 诚实报错）；有效成员不足或无真实差异时跳过并留可读审计；
迁移门与当前状态读口径统一为 newest-state。

**非目标**：查询面（AH-12）；`currentFactWhere` 读面；写窗口（A1 放弃）；复活既往
superseded；`detect`/`tkg` 读面契约；批次代际；`fillValidityWindow` 行为（§5 排除）；
K1b（计划行载体/激活重校验/拒绝操作）→ K2。

## 2. 现状证据（八轮评审核实）

- `record` 唯一生产调用点 `admission._judgeConflicts`（`:604-613`，丢弃返回值）。
- 状态机新状态：`admission.py:522-531` 只校验新旧 active，future/window-expired 都会 supersede。
- 迁移门：`validation.py:267-270` 取 `activeFactsForPredicate(...)[0]`；`term_registry.py:792-800`
  无排序（探针：双状态窗口返回 `['created','paid']`，取旧）。
- `currentState`（`state_machine_registry.py:166-177`）走 `factsForSubject`（无排序，探针=旧）；
  action 回读（`action_runtime.py:164`）已 DESC 无 tie-break（探针=新）——三处分叉。
- `nowIso()` 连续调用可相同（微秒内）；`fact_id` 是 uuid4 → tie-break 必须 `rowid`。
- `insertActivity` 返回 id；`core/metrics.py` 指标单源；`/metrics` 在 `app.py:860`。
- `upsertFact` 同三元组/内容折回不区分 status（`:977-1003`、`admission.py:342-372`）；
  A→B→A 今日抛 `ValueError 取代新事实必须为 active`。
- `productionAdmissionGate` 每次新建 judge（`:721`）→ LRU 模块级。

## 3. 设计（K1）

### 3.1 单点有效过滤与 record 数据流

`effectiveFactIds(factIds, *, now, tenantId)`：`currentFactWhere(now)` SQL 过滤，同租户、
不按 agent。`record(subjectLabel, predicateTermId, tenantId="default", *, now=None, decision=None, auditSink=None)`：**record 是主 supersede 路径**（conflict auto_resolved），`now` 由 `_judgeConflicts(request, now)` 透传、与 a0 同一值；**`upsertFact(..., recordedAt=now)` 使新行 `recorded_at==now`**（否则 record 过滤掉本笔自身）；`decision=deferred` 时 detect 后跳过成账；`now=None` 内部取一次 `_instant` 归一（既有 18 处调用零改动）：`detect()` → 过滤 → `factsByIds` 复原 →
`len>=2 且 _hasValueDistinct` 才成账；否则跳过（§3.4）。四件只接 members；kind/severity
按 members 重算；返回 dict 的 `member_fact_ids/cross_agent/subject_key` 重算；
**`record` 不再产出 `temporal`**。返回形状保持 `List[Dict]`，`auditSink` 出参。

### 3.2 状态机 `_supersedeStateTransition`

**（a0）前置判定期（与 a 共用 `now` 与决策）**：`admit` 入口算一次 `now`。
`predicate=="has_state"` 且主体挂状态机（`_subjectHasMachine`/`machineGoverned`）时，
在 **`admission.py:347` content-key 折回分支进入 `:349 fillValidityWindow` 之前**、
以及 **`:374-399` 内 SHACL 之后、upsert 之前（`:399` 后）**，对新事实候选做三判据：
判定值＝`COALESCE(dupe.valid_from, _instant(request.validFrom), dupe.recorded_at)` /
`COALESCE(dupe.valid_until, _instant(request.validUntil))`（dupe 分支在 fill 之后按合并值判），non-active（dupe.status）→ ValueError；window-expired → ValueError；future →
defer 决策（**同时传给 `_judgeConflicts(request, now)` 与 `_supersedeStateTransition(..., decision)`**：
record 跳过成账、状态机跳过 supersede，activity/指标只记一次）。
判据优先级：**non-active > window-expired > future > 有效**（重叠前者胜，superseded 不得
当 defer）。非 has_state 写入零变化。

**（a）新状态三判据（显式，不按 status 枚举过期）**：
- **future**：`COALESCE(NULLIF(valid_from,''), recorded_at) > now`（且 status=active）→
  **defer（成功预约）**：不 supersede，记 `state_transition_deferred` + insertActivity，
  `segmentsApplied` 带该段；2D 200/action ok=True 属**预期**（defer=预约成功；expired/
  non-active=失败，见 §3.4 统一语义表）；
- **window-expired（status 仍 active）**：`valid_until` 非空且 `<= now` → **抛
  `ValueError("state_new_not_effective:window_expired")`**（复用 2D 400 / action ok=False+detail 通道；
  判定期前置到 upsert 之前，不落半截事实；指标+activity 同记）；这是"计划已过期却
  仍想生效"的诚实错误；
- **non-active**（status∈`superseded`/`retracted`/`expired`）→ **仍抛 `ValueError`**
  （**仅三折/异 content 与 dupe 判定路径**；同 content 折回由 a0 按 dupe.status 判；
  统一抛 `ValueError("state_new_not_effective:non_active")`——与 window-expired 同 token 前缀）；
- 其余（当前有效）→ supersede 上限逻辑。

**（b）newest-state 口径（P1-A）**：三处统一 `ORDER BY recorded_at DESC, rowid DESC`：
`term_registry.activeFactsForPredicate`（`_stateTransitionFindings` 直接受益）、
`StateMachineRegistry.currentState`（改走同查询）、`action_runtime` 回读（补 rowid
tie-break）；`currentState` docstring"至多一条"改为"取最新写入"。
**（c）K1b 移出**：defer 计划行无独立载体、激活重校验/拒绝操作未实现——§5 已知限制。

### 3.3 `resolveConflict`

winner ∈ members ∩ effective（同租户）；非有效 loser 不 supersede；active 先判。legacy＝
pending 含非有效成员；on 档事务内 `policy_basis` 追加 `legacy_non_effective_members`，
off 档不标注；不迁移/不关闭旧 pending（登记）。

### 3.4 指标与审计

- `core/metrics.py`：`neurova_knowledge_conflict_skipped_total{reason}`（member_lt_2|
  no_value_distinct|state_transition_deferred|state_new_not_effective）。
- 审计：`insertActivity` id → `record` 经 `auditSink`；`_supersedeStateTransition` 同样
  接 `auditSink`；`admit` 汇总进 `AdmissionReceipt.auditIds`（尾部默认空）；**2D admission
  端点回执加 `audit_ids`**（生产读点）；2D 回执同时加 `segments_applied` 与 `reason`（defer/失败）；action `state_change` 加 `reason/segments`。
  **统一语义**：defer=成功预约（2D 200/`state_change.ok=True` 带 `state_transition_deferred`）；
  expired/non-active=失败（2D 400/`ok=False` 带 detail；失败分支 activity id 走 400 detail/
  action detail 文本）。**action 不带窗口字段**：其语义仅 non-active=ok=False 可达，
  defer/expired 语义经 REST/2D（action 窗口字段属 K1b/K2）。**前端接线**：`knowledge.ts:820` 类型补 `audit_ids?: string[]`；
  `GraphWorkbenchPage.vue` 详情面板展示 `audit_ids`/reason，新增 i18n 键补 11 语言。
- LRU：模块级 `OrderedDict`+`RLock`+256，key=`(tenant,subject,predicate,reason,member_sig)`；
  **只去重审计不压指标**；测试提供 reset helper。

### 3.5 D-27（默认 on）

`NEUROVA_ONTOLOGY_TEMPORAL_CONFLICT_WINDOW`：unset/非法回落 on、call-time 读；名册登记
`declaredDefault="on"`+`envKey`；同步 `TICKET_FLAG_IDS`（**由 13 项扩为 14 项**）与默认态
参数表；主计划 §8.1 **修** D-27 行（读数 `foundation.conflict_judge.temporalConflictWindowMode`）。
文案：`_ontologySection.ts` 标题改"Ontology 开关矩阵（D 组，含默认开例外）"、note 改写
（"默认关是产品/成本/安全决定"→"除 D-27 外默认关；D-27 为缺陷根修默认开"）；落点
`defaultOffFlags`、`knowledge_observability`、名册测试文档、`ontology.ts:328`、
`KnowledgeEvalPage.vue:187/334`、`KnowledgeEvalPage.ontology.test.ts:9`、`ontologyStatic.ts:11`；11 语言过
locale-consistency。**D-27 读取单点**：`temporalConflictWindowMode()` 供 record/状态机/
resolveConflict 三处调用，不各自解 env。on/off 矩阵（正文）：record——on=成员过滤/复检/跳过审计，off=旧裁决全量成员；
状态机——on=future defer/window-expired、non-active 抛错，off=旧行为；a0——on=前置拒绝/defer，
off=不拦；resolveConflict——on=非有效校验+legacy 标注，off=旧校验不标注；指标审计——on=记录，
off=零记录。三处读取统一 `temporalConflictWindowMode()`。

## 4. 红绿灯（先红，逐格红字）

1–6、8–10 同 v8（#5 无 cardinality 夹具；#9 future/#10 window-expired）；7 audit 契约；
11 `test_legacyStateSuccessorAccepted`（双状态写合法后继 → 通过；今天拒）；
13 `test_legacyPolicyBasisAnnotatedOnOff`；
**14 `test_reentryNonActiveStillFails`**：A→B→A（A 为 superseded）→ 仍 `ValueError`
（今天红：今天也是 ValueError，但**v8 方案会变绿**——本格钉住"不许静默成功"）；
**15 `test_newestStateReadPathsAligned`**：双状态窗口下 `currentState`/action 回读均
最新（今天 `currentState` 红）。

A/B：v8 清单 + `test_stateMachineValidation`、`test_stateEventBridge`、
`test_actionPrecondition`、`test_ontology_gate`、`test_ontologyShapes`、`test_shapeDryRun`、
`test_ontologyValidateEndpoint`（7 文件 53 静态项，参数化后 55）。

### 4.1 v13 修订（#14 拆分，旧单格 #14 退役）

- **#14a `test_reentryContentKeyFoldStillFails`（先红）**：A→B→retract B→以**同 content** 重写 A
  （走 content-key 折回，dupe.status=superseded）→ 4xx `state_new_not_effective`（今天：200 静默成功）；
- **#14b `test_ringLegalTransitionToSupersededStillFails`（绿守卫）**：**content 不同、三元组相同**、
  环状状态机合法迁移到已 superseded 行 → `ValueError 取代新事实必须为 active`（今天已绿；钉住不许变绿）。

## 5. 已知限制与排除项

> **2026-12-07 后续卡收口**：本节登记的 tie-break 五项（`narrativeFactForEntry`/
> `activeNarrativeFact(s)`/`latestFactsByPredicate`/`searchableFacts`）已全部改为
> `recorded_at` 并列时以 `rowid` 续排；同批扫掉 `factsByIds`/冲突候选/多跳跳叶/
> state-plans 端点/`conflict_advice`。`fact_id` 为 uuid4，不再作为写入序。

- K1b 未实现：defer 计划行无独立载体/标记/激活重校验；双状态窗口在计划生效后持续，
  **下一次具备 ≥2 有效成员的同槽 record** 才可能收敛（manual 时待人工）；更晚写入的
  current 状态可能压过计划，致其永不成为 `currentState`。
- **`fillValidityWindow` 已在 2026-12-07 后续卡收口**：空串窗口按缺失回填（`NULLIF`），既有非空窗口不改写；re-entry 抛错根因＝`upsertFact` 同三元组折回（`:977-1003`）/
  admission 折回（`:342-372`）；**non-active re-entry 按 §3.2a 继续抛错**（诚实失败保持），
  window-expired 走 explicit-failure。
- `record` 不再产出 `temporal`；`TKGModule.detect_conflicts` 诊断读面仍报未过滤冲突；
  `mcp_ontology_server` 经 `currentState`，双状态窗口下读数会从旧行变新行（非"不受影响"）。

## 6. live-verify 模板

同 v8（库路径 `…\knowledge\knowledge_facts.db`、/metrics 860、双租户、D-27 off 复跑）；
新增：2D 回执 `audit_ids` 非空；状态机 defer/expired 分支 activity 可读且回执带 reason；
re-entry 仍 4xx/ValueError。

**2026-12-05 K1 实测（9583 真后端，命令与输出见主计划 §14.6）**：defer 回执
`state_transition_deferred`/`reason=deferred`/审计 id 非空；过期写入 400
`state_new_not_effective:window_expired`；`conflict_skipped(reason=member_lt_2)`
落库且指标样本 1.0；A/B 双租户术语与事实互不可见；D-27 off 重启后未来状态照旧
supersede 当前值（逃生成立）。re-entry 仍以单测 `content-key 折回 non-active`
覆盖（活验未单独复跑）。

## 7. AH-12（挂起）与编号

移出内容同 v8；触发＝owner 书面需求；验收 ≥0.8 按类型。编号：D-24 AH-6、D-25 AH-9、
D-26 AH-12 保留、D-27 本卡；K2（计划行载体/激活重校验）另立卡（建议 AH-13）。

## 8. 纪律/命中表

R1 两写路径+迁移门 newest 在生产点；R2 跳过/拒收有指标+审计、explicit-failure 不报 ok；
R3 红格 1–11/13–15 先红；R4 §6；R5：`conflict_judge.record`、
`admission._supersedeStateTransition`、`term_registry.activeFactsForPredicate`、
`validation.py`、`StateMachineRegistry.currentState`、`action_runtime`、
`admission._judgeConflicts`/2D 端点（audit_ids）、`insertConflict`（不改）、
`resolveConflict`（加严+policy_basis）、`effectiveFactIds`/`_hasValueDistinct`、
`core/metrics.py`、`insertActivity`、`fillValidityWindow`（不改）、`defaultOffFlags`+
名册+前端文件、`mcp_ontology_server`；状态机生产者 `tkg_module:114`/
`enterprise/registry:382`/`state_event_bridge:129-146`（均在咽喉内由前置检查统一覆盖；
破坏面：`/memory/tkg/facts` 与 enterprise import 的过期 has_state 写入将 400/逐行拒，登记）；R6 SQL/Python 单源、distinct 单函数；R7 不新造
裁决器/读路。

## 9. 决策与顺序

D11-C1/C2/C3/C4 维持（过滤/审计/D-27 on/defer）。**K1（约 2 日）**：§3.1+§3.2+§3.3+
§3.4+§3.5+红绿 1–11/13–15。**K2（另立卡，建议 AH-13）**：计划行载体、激活重校验、
拒绝操作、tkg 读面口径统一。

## 10. 不照搬清单

不做查询面改写（AH-12）；不改 `currentFactWhere` 读面；不写窗口（A1 放弃）；不新增
Python 双谓词；不复用/不改 `factsBitemporal`；不改 `fillValidityWindow`（§5）；不引入
批次代际；不做 v5 迁移；K1 不实现计划行载体（K2）。
