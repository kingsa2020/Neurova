# reference_ah AH-11 立项（拆卡版 v7）：冲突裁决时效窄修

> **状态：立项文档 v7（2026-12-03，六轮评审后收口 + 用户拍板 P1-2=A，待评审）。未过评审前不动生产代码。**
> 本卡：未来/已过期事实不参与当前值裁决。范围含普通事实 `record` 与状态机
> `_supersedeStateTransition` 两条写路径。查询面移出 AH-12（挂起）；A1 窗口改写放弃。
> **P1-2 拍板 A（2026-12-03）**：`StateMachineRegistry.currentState` 改 `recorded_at DESC`
> 取最新 + 计划激活时重校验（并入本卡 K1b，含测试）。

## 0. 评审回执（v7 只写"改至何处"）

| 第六轮项 | v7 处置 |
|---|---|
| P1-1 状态机只判未来、漏已过期新状态 | §3.2b：新状态统一 `effectiveFactIds([factId])` 判定——未来→defer；已过期→`state_new_not_effective` 不取代；红格 #10 |
| P1-2 defer 窗口期被迁移校验挡住 | **拍板 A**：§3.2c `currentState` 改 `recorded_at DESC` 取最新；计划激活时重校验迁移合法性（`state_transition_revalidated` / 拒并记 `state_activation_rejected`）；K1b 测试 |
| P2 record 返回形状 | §3.1：`record(..., auditSink=None)` 保持返回 `List[Dict]` 不变（既有测试不破）；`auditSink` 出参收 `audit_id`；`AdmissionReceipt` 尾部加 `auditIds: Tuple[str,...]=()`；2D/action 是否消费登记为后续（不宣称全链） |
| P2 LRU 作用域 | §3.4：**模块级 `OrderedDict` + `RLock` + 上限 256**；key 含 `reason`；重启重记声明 |
| P2 resolveConflict 未写 policy_basis | §3.3：事务内追加 `policy_basis` 更新（on 档）+ 红格/AB；active 校验顺序保持先判 |
| P2 主计划 :1124 残留 | 本次提交重改（v6 只改到 :1658）+ §8.1 补 D-27 行 + 声明 D-26 保留 |
| P2 AH-12 触发循环 | §7：**触发改为 owner 书面需求**（可判定）；`stale_resolution_rate` 公式/语料入户归 AH-12 自身验收（≥0.8，按类型下限） |
| P2 live-verify 不可执行 | §6：库路径 `…\knowledge\knowledge_facts.db`；/metrics 行号 860；补播种/off 复跑命令 |
| P2 fillValidityWindow 影响面 | §5：补 content-key 折回 + superseded 行 re-entry（A→B→A 抛错）；状态机 re-entry 登记 |
| P2 §2 旧状态证据不准 | §2 修正：`factsForSubject` 已套当前窗口；`state_old_not_effective` 改注释为防御性（通常不触发） |
| P2 record 残余 | §3.1：过滤后重算 `subject_key`；声明 `record` 不再产出 `temporal`（temporal 只留 detect/tkg 读面） |
| P2 D-27 文案/名册 | §3.5：主计划 §8.1 补行；`defaultOffFlags`/`knowledge_observability` "九项"注释同步；前端两文件同批小改（登记） |
| P2 A/B 不全 | §4：补 `test_ontology_population_loop`、`test_extraction_lands_in_read_graph`、`test_entry_erasure_faces` |
| P2 红格契约 | §4：#5 钉死 judge 不注入 cardinality 的夹具；#9/#10 状态机两格；#7 按 §3.1 契约定稿 |

## 1. 目标与非目标

**目标**：当前值裁决（普通事实与 `has_state` 两条写路径）只以当前有效事实参与；未来/过期
不选胜者、不被 superseded/contradicted；不足或无真实差异时跳过并留可读审计；状态机双值
窗口有明确的当前值口径与激活重校验。

**非目标**：查询面改写（AH-12）；`currentFactWhere` 读面；写窗口（A1 放弃）；复活既往
superseded；`detect`/`tkg_module` 契约；批次代际；`fillValidityWindow` 行为（§5 排除）。

## 2. 现状证据（六轮评审核实）

- `factsForSubject` 默认已套 `currentFactWhere`（`knowledge_facts.py:1166-1175`）——状态机
  旧侧本来只拿当前有效行；v6 的"旧侧不看窗口"表述已删。`state_old_not_effective` 仅作
  防御（通常不触发）。
- **状态机新状态**：`admission.py:522-531` 只校验新旧 active；未来/过期新状态都会
  supersede 当前（裸门实测：current `created` + 过期 `paid` → current 为空）。
- **双状态窗口**：旧、新同时 current 时 `StateMachineRegistry.currentState`（`:166-175`）
  取 `factsForSubject` 首行（旧行）；迁移校验按旧状态抛 `ValueError` 挡住 `record`；action
  回读按 `recorded_at DESC`（新行）——**读口径分裂**。
- `record` 唯一生产调用点 `admission._judgeConflicts`（`:604-613`，丢弃返回值）；
  `AdmissionReceipt`（`:123-143`）无 audit 字段。
- `productionAdmissionGate` 每次新建 `KnowledgeConflictJudge`（`:721`）。
- `insertActivity` 返回 id（`:1847-1861`）、`activity(id)`（`:1871-1881`）；
  `core/metrics.py` 指标单源；`/metrics` 在 `app.py:860`。
- `fillValidityWindow` 只补 NULL（`:2466-2491`），且 content-key 折回（`:964-970`）与
  admission 折回（`:349`）都会触发。

## 3. 设计

### 3.1 单点有效过滤与 record 数据流

`effectiveFactIds(factIds, *, now, tenantId)`：以 `currentFactWhere(now=...)` SQL 过滤，同
租户、**不按 agent**；空列表短路。`record(tenantId, auditSink=None)`：`conflict=detect()`；
`members=effectiveFactIds(conflict["member_fact_ids"])`；`factsByIds(members)` 复原 dict；
`len>=2 且 _hasValueDistinct(facts)` 才成账；否则跳过（§3.4）。成账时四件只接 members；
`kind/severity` 复用 `_classify/_severity` 重算；返回 dict 的 `member_fact_ids`/
`cross_agent`/**`subject_key`** 同步重算。**`record` 不再产出 `temporal`**（过滤后窗口
必不互斥）：temporal 只保留在 `detect`/`tkg_module` 读面——写入已知限制。
`record` 返回形状保持 `List[Dict]`；`auditSink(appended audit_id list)` 出参；
`AdmissionReceipt` 尾部加 `auditIds: Tuple[str, ...] = ()`；2D/action 消费登记为后续。

### 3.2 状态机 `_supersedeStateTransition`

**(a) 新状态**：用 `effectiveFactIds([factId], now, tenant)` 判定——
- 空且 `valid_from > now` → **defer**（只落计划行，返回 `state_transition_deferred`，
  不 supersede 当前状态）；
- 空且已过期 → **`state_new_not_effective`**，不 supersede、不落计划；
- 有效 → 走上限逻辑（旧状态天然 current，§2）。

**(b) 拍板 A（当前值口径）**：`StateMachineRegistry.currentState` 改按
**`recorded_at DESC`**（最新写入）取当前值，与 action 回读一致；`factsForSubject` 的 SQL
不变（仍是当前窗口）。

**(c) 计划激活重校验（K1b）**：defer 的计划行在 `valid_from <= now` 后，下一次同槽写入
或显式对账时重校验迁移合法性（基于 `currentState` 的新口径）：合法→normal supersede；
非法→拒并记 `state_activation_rejected`（指标+审计），不静默。测试：#11 双状态窗口下
写合法后继迁移成功；#12 计划激活后非法迁移被拒并留痕。

### 3.3 `resolveConflict`（人工面）

pending 账：winner 必须 ∈ members ∩ effective（同租户）；非有效 loser 不 supersede；
**active 校验顺序保持先判**（不破 `test_conflict_winner_lifecycle` 的 match="active"）。
legacy＝pending 账含非有效成员；**on 档**事务内追加 `policy_basis`
`legacy_non_effective_members`；off 档不标注。不迁移/不关闭旧 pending（登记 P2）。

### 3.4 指标与审计

- `core/metrics.py`：`neurova_knowledge_conflict_skipped_total{reason}`，reason ∈
  member_lt_2|no_value_distinct|state_future_plan|state_new_not_effective|
  state_activation_rejected（`state_old_not_effective` 防御性保留、通常不触发）。
- 审计：`insertActivity` id → `record` 经 `auditSink` 返回；`_judgeConflicts` 收集并填入
  `AdmissionReceipt.auditIds`；读法 `store.activity(id)`。
- **去重**：模块级 `OrderedDict` + `RLock` + 上限 256，key=`(tenant, subject, predicate,
  reason, member_sig)`；重启重记（文档声明）。

### 3.5 D-27（默认 on）

`NEUROVA_ONTOLOGY_TEMPORAL_CONFLICT_WINDOW`：unset/非法回落 on、call-time 读。名册登记
`declaredDefault="on"` + `envKey`；同步 `TICKET_FLAG_IDS` 与默认态参数表；主计划 §8.1 补
D-27 行；`defaultOffFlags`/`knowledge_observability` 的"九项"注释同步；前端
`_ontologySection.ts`/`KnowledgeEvalPage.vue` 文案同批小改（登记为依赖）。
on/off 矩阵（v6 同）：record/状态机/resolveConflict/指标审计 四行。

## 4. 红绿灯（先红，逐格红字）

1–8 同 v6（#5 夹具注明 judge **不注入 cardinality 注册表**，期望 `value/0.8`）；
9 `test_futureStateTransitionDoesNotSupersedeCurrent`（今天红）；
10 `test_expiredStateTransitionDoesNotSupersedeCurrent`：current `created` + 过期 `paid`
→ 不取代、`state_new_not_effective`（今天红）；
11 `test_activationRevalidatesTransition`：双状态窗口下写合法后继 → 成功且 `currentState`
返回新状态（今天红：迁移校验按旧状态拒）；
12 `test_activationRejectsIllegalTransition`：计划激活后非法迁移 → 拒 + 留痕（今天红）。

回归守卫：`detect` 分类（`test_conflict_judge_kinds`）；读面逐位；`tkg_module` 输出不变。

绿灯：全绿 + A/B（v6 清单 + `test_ontology_population_loop`、
`test_extraction_lands_in_read_graph`、`test_entry_erasure_faces`）。

## 5. 已知限制与排除项

- 双值/双状态窗口期：`currentState` 新口径取最新写入；`decide` 落 `manual`（源钟并列）
  时持续待人工；本卡不写窗口、不做读面抑制。
- **排除项**：`fillValidityWindow` 不改——影响面含①同三元组重放、②**content-key 折回**、
  ③admission 折回（`:349`）；同三元组重放到已 superseded 的 `has_state` 行后，
  `_supersedeStateTransition` 会因"取代新事实必须 active"抛错（**状态机 re-entry A→B→A**）
  ——登记后续卡，本卡不宣称覆盖，测试用合法路径避开。
- `record` 不再产出 `temporal`（temporal 仅在 detect/tkg 读面）——写入已知限制。

## 6. live-verify 模板

```
env -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u NO_PROXY -u http_proxy -u https_proxy -u all_proxy -u no_proxy \
  NEUROVA_DATA_DIR="E:\tmp-ah11-live" NEUROVA_ONTOLOGY_TEMPORAL_CONFLICT_WINDOW=on \
  .venv/Scripts/python.exe -m uvicorn neurova.api.app:create_app --factory --port 9571
# 播种：普通事实 当前值+未来值（同谓词）；状态机 created+未来 paid；双租户 A/B
# 断言：/metrics 的 neurova_knowledge_conflict_skipped_total 按 reason 增长；
#   sqlite3 "E:/tmp-ah11-live/knowledge/knowledge_facts.db" "SELECT status FROM knowledge_facts WHERE ...";（当前值 active）
#   冲突账无未来成员；currentState 返回最新写入；计划激活后合法迁移成功
# 复跑 D-27=off：旧行为 + 指标零记录（第二条启动命令同上，env 改 off）
```

## 7. AH-12（挂起）

移出内容不变（historicalFactWhere/第三集合/D-26 保留编号/高精度触发集/外部 id 标记/
30 天窗定策）。**触发改为 owner 书面需求**（企业时序查询进入产品路线图）；验收由 AH-12
自建语料与公式：stale 子集 `stale_resolution_rate` ≥0.8 且每类型 ≥0.8（语料入
`tests/fixtures/`，生成器 sha 记 run note）。编号：D-24 AH-6、D-25 AH-9、D-26 AH-12 保留、
D-27 本卡。

## 8. 纪律/命中表

R1 两写路径+激活重校验在生产点；R2 跳过/拒收有指标+审计；R3 十二格先红；R4 §6；
R5：`conflict_judge.record`/`admission._supersedeStateTransition`/`StateMachineRegistry.currentState`/
`admission._judgeConflicts`（auditSink）/`insertConflict`（不改）/`resolveConflict`（加严+policy_basis）/
`effectiveFactIds`+`_hasValueDistinct`（新增）/`core/metrics.py`/`insertActivity`/
`fillValidityWindow`（不改，§5）/`defaultOffFlags`+名册+前端两文件；R6 SQL/Python 单源、
distinct 单函数；R7 不新造裁决器/读路。

## 9. 决策与顺序

D11-C1（过滤谓词 A）/C2（审计 A）/C3（D-27 默认 on A）/C4（状态机未来计划 defer A）。
K1（约 1.5 日）：§3.1+§3.2a+§3.3+§3.4+§3.5+红绿 1–10。
**K1b（约 0.5–1 日，拍板 A）**：`currentState` recorded_at DESC + 激活重校验 + 红绿 11–12。
K2 后续：窗口期观测与 AH-12。

## 10. 不照搬清单

不做查询面改写（AH-12）；不改 `currentFactWhere` 读面；不写窗口（A1 放弃）；不新增
Python 双谓词；不复用/不改 `factsBitemporal`；不改 `fillValidityWindow`（§5）；不引入
批次代际；不做 v5 迁移。
