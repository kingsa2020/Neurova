# reference_ah AH-11 立项（拆卡版 v6）：冲突裁决时效窄修

> **状态：立项文档 v6（2026-12-03，五轮评审后收口，待评审）。未过评审前不动生产代码。**
> 本卡：未生效（未来）与已过期（仍 active）的事实在**当前值裁决**中不参与取代。
> 范围含两条同根因写路径：`conflict_judge.record`（普通事实）与
> `admission._supersedeStateTransition`（`has_state` 状态机）。查询面移出 AH-12（挂起）；
> A1 窗口改写放弃。v6 按第五轮 P1×1（状态机路径）/P2×12 收口（见 §0）。

## 0. 评审回执（v6 只写"改至何处"）

| 评审项 | v6 处置 |
|---|---|
| P1 状态机路径漏扫荡 | §3.2 纳入 `_supersedeStateTransition`：未来/过期旧状态不 supersede、未来新状态不立即生效；红格 #9；A/B 加 `test_actionStateChange`、`test_currentFactActionWindows` |
| P2 record 数据流 | §3.1：`record(tenantId)` 取租户、**agentId=None（不按 agent 过滤，跨 agent 冲突保留）**；`effectiveFactIds` 返回 id 后用 `factsByIds` 复原 dict；`_hasValueDistinct` 接事实 dict 列表，`detect` 与 `record` 共用 |
| P2 审计可发现 | §3.4：`_judgeConflicts` 捕获 `record` 返回的 `audit_id` 并随 admission 结果透出；跳过审计按 `(tenant, subject, predicate, member_sig)` 进程内 LRU 去重（重启重记，可接受，写入文档） |
| P2 矩阵与 legacy 互斥 | §3.3：on＝校验+标注；off＝旧校验且**不标注**；矩阵同步 |
| P2 主计划改名 | 本次提交补齐 §1124 一处 + 主计划声明 D-26 保留 |
| P2 AH-12 触发不可判定 | §7：量化触发（真语料 stale 查询占比 ≥5% 或 merged 池 stale<0.5） |
| P2 manual 双值 | §5 改"通常 auto_resolved；落 manual 时持续待人工" |
| P2 live-verify 端点 | §6：跳过指标在 `/metrics`（core/metrics），retrieval-metrics 只读检索面；补 sqlite3 读法 |
| P2 红格 #3/#4 无分支断言 | §4 #3/#4 断言 `reason=no_value_distinct`/`member_lt_2` 及指标 label |
| P2 名册片段/前端文案 | §3.5 补 `envKey`；前端"D 组默认关"文案同步登记为依赖项 |
| P2 fillValidityWindow 同症状 | §5 登记为**本卡排除项**（窗口回填不改）并给出影响面 |
| P2 A/B 状态机 | §4 绿灯清单补两文件 |

## 1. 目标与非目标

**目标**：当前值裁决（普通事实与 `has_state` 状态机两条写路径）只以当前有效事实参与：
未来/过期行不选胜者、不被 superseded/contradicted；有效成员不足或无真实差异时跳过成账并留
可读审计。

**非目标**：查询面改写（AH-12）；`currentFactWhere` 读面；写窗口（A1 放弃）；复活既往
superseded；`detect`/`tkg_module` 契约；批次代际（D-AH8=A）；`upsertFact.fillValidityWindow`
的同症状窗口回填（§5 排除登记）。

## 2. 现状证据（五轮评审核实）

- 普通事实：`record`→`detect`（分组/分类看窗口内外行）→`decide` 按源钟→`_applySupersede`
  原始成员；`insertConflict` 只数成员 ≥2、不查 distinct；过期仍 active 参与裁决。
- **状态机路径**：`admission.py:426` 调 `_supersedeStateTransition`（`:500-532`）——对
  `has_state` 只校验新旧 active、**不看 `validFrom`/`currentFactWhere`**，未来 `validFrom`
  的新状态会立即 `supersede` 当前状态（评审临时库实测：当前 `created` + 未来 `paid` →
  `created` 被取代、当前状态可见为空；D-27 管不到）。
- `record` 唯一生产调用点 `admission._judgeConflicts`（`:604-613`），当前丢弃返回值。
- `insertActivity` 返回 id（`knowledge_facts.py:1847-1861`）、`activity(id)`（`:1871-1881`）。
- `core/metrics.py` 为 `neurova_*` 指标单源；`/metrics` 端点（`app.py:815`）。
- `fillValidityWindow` 只补 NULL（`:2466-2491`）：当前行 `valid_from` 空时，未来同三元组
  重放会把当前行改成未来 → 当前值消失（同症状，本卡排除）。

## 3. 设计

### 3.1 单点有效过滤与数据流

`effectiveFactIds(factIds, *, now, tenantId)`：以 `currentFactWhere(now=...)` SQL 过滤，
同租户；**不按 agent 过滤**（跨 agent 冲突必须保留）；空列表短路。`record(tenantId)` 取
租户；过滤后 `factsByIds(ids)` 复原 dict 供 `decide/_classify/_severity`。
`_hasValueDistinct(facts)` 接事实 dict 列表并取 `object_term`；`detect` 内联判据改为调用
同一 helper（R6 单点）。

### 3.2 两处写路径

**（a）普通事实 `record`**：`conflict = detect()`；`members = effectiveFactIds(conflict
["member_fact_ids"], ...)`；`len(members)>=2 且 _hasValueDistinct(members)` 才成账；
否则跳过 + 指标 + 审计（§3.4）。成账时 `decide/insertConflict/_applySupersede/
_markMutuallyContradicted` 只接 members；`kind/severity` 按 members 重算；返回 dict 的
`member_fact_ids/cross_agent` 同步重算。

**（b）状态机 `_supersedeStateTransition`**：对 `has_state`：
- **旧状态候选**只取当前有效行（`effectiveFactIds` 过滤；未来/过期旧状态不 supersede）；
- **新状态**若 `valid_from > now`（未生效）→ **不立即 supersede 当前状态**（只落计划行，
  返回标记 `state_transition_deferred`）；生效后再由同槽写入/裁决收敛（§5 同窗口期语义）；
- 过滤/跳过计数并入同一指标（`reason=state_future_plan|state_old_not_effective`）。

### 3.3 `resolveConflict`（人工面）

pending 账：winner 必须 ∈ members ∩ effective（同租户）；非有效 loser 不 supersede。
legacy 判定＝pending 账含非有效成员；**on 档**标注 `policy_basis` 追加
`legacy_non_effective_members`，**off 档不标注**（旧语义）。不迁移/不关闭旧 pending（登记 P2）。

### 3.4 指标与审计

- `core/metrics.py`：`neurova_knowledge_conflict_skipped_total{reason}`（reason∈
  member_lt_2|no_value_distinct|state_future_plan|state_old_not_effective）。
- 审计：`insertActivity` 返回 id；`record`/状态机路径返回 `audit_id`；`_judgeConflicts`
  捕获并随 admission 结果透出（`audit_ids`）；读法 `store.activity(id)`。
  跳过审计按 `(tenant, subject, predicate, member_sig)` **进程内 LRU 去重**（重启重记，
  文档写明；不新增表/索引）。

### 3.5 D-27（默认 on，正常名册登记）

`NEUROVA_ONTOLOGY_TEMPORAL_CONFLICT_WINDOW=on|off`：unset/非法回落 **on**、call-time 读取。
登记：`DefaultOffFlag(flagId="D-27", envKey="NEUROVA_ONTOLOGY_TEMPORAL_CONFLICT_WINDOW",
declaredDefault="on", homeModule="neurova.knowledge.foundation.conflict_judge",
readoutRef="temporalConflictWindowMode", note="…")`；同步 `TICKET_FLAG_IDS` 与默认态参数表。
**on/off 矩阵**：

| 面 | on（默认） | off（逃生门） |
|---|---|---|
| record | 成员过滤+复检+跳过审计 | 旧裁决 |
| _supersedeStateTransition | 未来/过期不取代 | 旧行为 |
| resolveConflict | 非有效校验 + legacy 标注 | 旧校验、不标注 |
| 指标/审计 | 记录 | 零记录 |

off 不反向恢复既往 superseded、不回填跳过账。前端"D 组默认关"文案同步登记为依赖项
（D-27 declaredDefault=on 属分类例外，沿用 D-19 legacy 先例）。

## 4. 红绿灯（先红，逐格红字）

1. `test_futurePlanDoesNotSupersedeCurrent`：普通谓词（今天红：被 supersede）；
2. `test_expiredActiveDoesNotWin`（今天红）；
3. `test_filteredDistinctRecheck`：两有效同值（跨 agent）+未来异值 → 不成账，断言指标
   `reason=no_value_distinct`（今天红：成账并互标）；
4. `test_memberLessThanTwoSkips`：仅 1 有效成员 → 断言 `reason=member_lt_2` + audit（今天红）；
5. `test_kindSeverityRecomputed`：夹具 A/B 当前异值 + C 过期异 agent → 今天 `temporal/0.65`
   → 过滤后 `value/0.8`（今天红）；
6. `test_resolveConflictRejectsNonEffective`（今天红）；
7. `test_skippedAuditDiscoverable`：`record` 返回 `audit_id`，admission 结果带 `audit_ids`，
   `store.activity(id)` 可读 subject/predicate/members/reason（今天红）；
8. `test_switchDefaultOnAndOffFallback`：unset 新行为/off 旧行为/非法回落 on（今天红）；
9. `test_futureStateTransitionDoesNotSupersedeCurrent`：当前 `created`+未来 `paid` → 当前
   状态仍 active、返回 `state_transition_deferred`（今天红：`created` 被 superseded）。

回归守卫（今天即绿）：`detect` 分类契约（`test_conflict_judge_kinds`）；`currentFactWhere`/
`searchableFacts` 读面；`tkg_module.detect_conflicts` 输出。

绿灯：全绿 + A/B 零新增失败（`test_conflict_judge_kinds`、`test_conflict_winner_lifecycle`、
`test_conflict_policy_basis`、`test_confidence_aggregation`、`test_current_fact_visibility`、
`test_validity_window_segment`、`test_admissionBatchCommit`、`test_admission_identity_wiring`、
`test_lineage_ledger`、`test_foundation_read_surface`、`test_defaultOffFlagRegistry`、
`test_fact_source_clock`、`test_knowledge_conflicts_tombstone_api`、
`test_conflict_single_implementation`、**`test_actionStateChange`、
`test_currentFactActionWindows`**）。

## 5. 已知限制与排除项

- **双值/双状态窗口期**：计划 `valid_from` 过后，旧行与新行同时有效；**通常**下一次同槽
  `record` 即由现有裁决收敛；`decide` 落 `manual`（源钟并列）时**持续待人工**。无同槽写入
  则持续。本卡不写窗口、不做读面抑制。
- **排除项**：`upsertFact.fillValidityWindow` 对同三元组重放补窗口只补 NULL 的行为不改——
  当前行 `valid_from` 为空时未来重放会改写当前行（同症状）；影响面=无 `valid_from` 的当前
  行 + 未来同三元组重放；登记后续卡，本卡不宣称覆盖。
- 状态机"deferred"计划行在生效后同样落入窗口期语义（同上）。

## 6. live-verify 模板

```
env -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u NO_PROXY -u http_proxy -u https_proxy -u all_proxy -u no_proxy \
  NEUROVA_DATA_DIR="E:\tmp-ah11-live" NEUROVA_ONTOLOGY_TEMPORAL_CONFLICT_WINDOW=on \
  .venv/Scripts/python.exe -m uvicorn neurova.api.app:create_app --factory --port 9571
# 播种（双租户 A/B）：当前值+未来计划（同主体同谓词）；当前状态 created+未来 paid
# 断言：searchableFacts 当前值可见；pending 冲突账无未来成员；has_state 当前状态未被取代
# 读 /metrics 看 neurova_knowledge_conflict_skipped_total{reason=...}
# sqlite3 knowledge_facts.db "SELECT ... FROM knowledge_conflicts / knowledge_activities"
# 复跑 D-27=off：同场景旧行为、指标零记录
```

## 7. AH-12（挂起）移出项与可判定触发

移出内容：`historicalFactWhere`（status/窗口/record_kind/COALESCE 排序/LIMIT/租户下推）、
第三 historical collection（D-26 门控、全生命周期、独立截断预算）、D-26
`NEUROVA_ONTOLOGY_TEMPORAL_REWRITE`（默认 shadow，**编号保留**）、高精度触发集+负语料、
stale 子集标记（external_id 前缀，不复用 domain）、30 天窗定策（传参或当前值 leg 走
`searchableFacts`；早于 30 天用例移出分母或记 excluded）。
**可判定触发**：真语料中"旧说法/计划变更"类查询占比 ≥5%，或 merged 池 stale 子集
`stale_resolution_rate` <0.5。**验收**：stale 子集 ≥0.8 且每类型 ≥0.8。
编号归属：D-24（AH-6）、D-25（AH-9）、D-26（AH-12 保留）、D-27（本卡）。

## 8. 纪律/命中表

R1：两处写路径（record/状态机）在生产点过滤；R2：跳过有指标+审计；R3：九格先红+回归
守卫；R4：§6；R5：`conflict_judge.record`（主改）/`admission._supersedeStateTransition`
（主改）/`insertConflict`（校验不改）/`resolveConflict`（加严）/`admission._judgeConflicts`
（透传 audit_ids）/`tkg_module`（不改）/`effectiveFactIds`+`_hasValueDistinct`（新增）/
`core/metrics.py`（新增指标）/`fillValidityWindow`（**不改，§5 排除登记**）/`defaultOffFlags`
+名册（D-27）；R6：SQL/Python 单源、distinct 单函数；R7：不新造裁决器/读路。

## 9. 决策与顺序

| 编号 | 问题 | 选项 |
|---|---|---|
| D11-C1 | 过滤谓词 | A（推荐）store `effectiveFactIds` 复用 `currentFactWhere`；B Python 谓词（不推荐） |
| D11-C2 | 跳过审计 | A（推荐）`core/metrics` 指标 + activity（LRU 去重）；B 只指标 |
| D11-C3 | D-27 默认 | A（推荐）on（名册 declaredDefault="on"）；B shadow |
| D11-C4 | 状态机未来计划 | A（推荐）不立即 supersede、返回 `state_transition_deferred`；B 直接拒绝写入（不推荐，丢失计划） |

K1（约 1.5 日）：`effectiveFactIds`/`_hasValueDistinct` + record 过滤/复检/跳过/重算 +
`_supersedeStateTransition` + `resolveConflict` + D-27 + 指标/审计 + 红绿 1–9。
K2 后续：窗口期观测与 AH-12（另行立项）。

## 10. 不照搬清单

不做查询面改写（AH-12）；不改 `currentFactWhere` 读面；不写窗口（A1 放弃）；不新增
Python 双谓词；不复用/不改 `factsBitemporal`；不改 `fillValidityWindow`（§5 排除）；
不引入批次代际；不做 v5 迁移。
