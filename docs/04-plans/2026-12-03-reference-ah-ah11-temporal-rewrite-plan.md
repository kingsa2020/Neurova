# reference_ah AH-11 立项（拆卡版 v5）：冲突裁决时效窄修

> **状态：立项文档 v5（2026-12-03，四轮评审后收口，待评审）。未过评审前不动生产代码。**
> 本卡只做**治理面窄修**：未生效（未来）与已过期（仍 active）的事实在当前值冲突裁决中
> 不参与取代。**查询面时序改写移出为 AH-12（挂起）**；A1 窗口改写钩子放弃（三轮证伪）。
> 四轮评审结论：v4 无 P0、范围可闭环；v5 按 P1×10/P2 择要收口（见 §0）。
> 证据：时间语料首轮全类型归零（未来 validFrom 按最近源钟取代当前值）；过期仍 active
> 旧值可凭新源钟胜出（评审临时库实测）。

## 0. 评审回执（v5 只写"改至何处"）

| 评审项 | v5 位置与处置 |
|---|---|
| P1-1 record 与 detect 结构冲突 | §3.2 改：`record` **继续调 `detect`**，取 `conflict['member_fact_ids']` 再过滤；kind/severity 复用 `_classify`/`_severity` 重算，不复制分组 |
| P1-2 红格 #3/#4 同构 | §4 #3 改"两个有效同值（跨 agent）+ 一个非有效异值"测 distinct；#4 单独"仅 1 个有效成员" |
| P1-3 #5/#8 红证不足 | §4 #5 写死夹具（今天 temporal/0.65 → 过滤后 value/0.8）；#8 双断言：默认 on 新行为 + off 旧行为 |
| P1-4 legacy 无字段 | §3.3：legacy 判定＝pending 账含非有效成员；标注写 `policy_basis`（不改 `resolution` 契约值） |
| P1-5 D-27 off 未覆盖 resolveConflict | §3.4 on/off 行为矩阵（record/人工裁决/审计/既有账） |
| P1-6 已知限制表述错 | §5 改：双值窗口期；下一次同槽 `record` 即由现有裁决收敛；无同槽写入则持续 |
| P1-7 跳过读点缺失 | §3.5：指标落 `core/metrics.py` `neurova_knowledge_conflict_skipped_total{reason}`；审计可读＝`record` 返回 `audit_id` + `store.activity(id)`；PROV inputs 输出登记依赖 |
| P1-8 A/B 漏直接消费方 | §4 绿灯补 `test_fact_source_clock`、`test_knowledge_conflicts_tombstone_api`、`test_conflict_single_implementation` |
| P1-9 主计划仍叫"时序改写解析" | 本次提交同步主计划三处改名 + 声明 D-26 为 AH-12 保留 |
| P1-10 AH-12 源材料悬空 | §7 保留移出项原文（可判定的挂起条目） |
| P2 | distinct 判据单函数 `_hasValueDistinct`；`effectiveFactIds(factIds, now, tenantId, agentId)` 带租户（resolveConflict 路径）；D-27 非法值回落 on、call-time 读；record 返回 member/cross_agent 重算；R5 表补新增落点；D-24~D-27 归属声明在 §7；live-verify 模板 §6 |

## 1. 目标与非目标

**目标**：当前值冲突裁决只以**当前有效**（两端判窗）事实为成员；未来/过期行不选胜者、
不被 `superseded`/`contradicted`；有效成员 <2 或过滤后无真实值差异时跳过成账并留可读
审计（指标 + activity）。

**非目标**：不做查询面改写（AH-12）；不改 `currentFactWhere` 读面；不写 `valid_until`
（A1 放弃）；不复活既往 superseded；不改 `detect`/`tkg_module` 契约；不引入批次代际
（D-AH8=A）。

## 2. 现状证据（四轮评审核实）

`currentFactWhere`（`knowledge_facts.py:1072-1083`，`@staticmethod` 返回 `(clause,params)`，
对 `fact_id IN (...)` 组合无障碍，空列表需短路）；`candidateFactsForConflict` 含
`active/expired`（`:2184`）；过期仍 active（`test_validity_window_segment.py:84-92`）；
`detect` 分组/分类在 `conflict_judge.py:33-68`，`record` 先调 `detect`（`:209`）；
`_applySupersede`/`_markMutuallyContradicted` 只收 id 列表（`:241-252`）；
`insertConflict` 自排序/≥2/签名（`knowledge_facts.py:2031-2049`），`ux_conflict_members`
全局唯一（`:112`）；`resolveConflict` winner 校验 `:2218-2226`、loser 循环 `:2145-2150`；
`insertActivity`（`:1847-1861`）、`activity(id)`（`:1871-1881`）；PROV 输出仅 id/时间
（`export/prov.py:18-38`）；`core/metrics.py` 是 `neurova_*` 指标单源。

## 3. 设计

### 3.1 单点有效过滤

`KnowledgeFactStore.effectiveFactIds(factIds, *, now, tenantId, agentId)`：
以 `currentFactWhere(now=...)` 的 SQL 谓词对 id 集过滤（空列表短路）；**带 tenant/agent
条件**（`resolveConflict` 路径不经过 `candidateFactsForConflict` 的租户过滤）。不新增
Python 双谓词（R6）。

### 3.2 `record` 成员规则（不复制 detect）

1. `conflict = detect()`（保持现状：分组/分类看窗口内外行）；
2. `members = effectiveFactIds(conflict["member_fact_ids"], now, tenant, agent)`；
3. **复检真实值差异**：单函数 `_hasValueDistinct(factIds)`（复用 detect 的 distinct 判据，
   R6 单点），`len(members)>=2 且 _hasValueDistinct(members)` 才成账；
4. 否则**跳过成账**：不调 `insertConflict`、不写 `contradicted_by`；指标
   `neurova_knowledge_conflict_skipped_total{reason=member_lt_2|no_value_distinct}`，
   `insertActivity` 审计行（subject/predicate/成员 id/原因，含 tenant/agent），`record`
   返回 `{skipped: True, reason, audit_id}`；**跳过审计按 `(tenant, subject, predicate,
   成员集)` 去重**（只记首次/状态跃迁，避免每次 admission 放大）；
5. 成账：`decide`/`insertConflict`/`_applySupersede`/`_markMutuallyContradicted` 只接收
   `members`；`kind`/`severity` 复用 `_classify`/`_severity` 按 `members` 重算；
   **返回 dict 的 `member_fact_ids`/`cross_agent` 同步重算**（不残留 detect 全量值）。

### 3.3 `resolveConflict`（人工面）

- 对 pending 账逐条校验：winner 必须 ∈ members ∩ effective（带 tenant/agent）；
  非有效 loser **不执行** `supersede`。
- **legacy 判定与标注**：pending 账含非有效成员即视为 legacy；标注写 `policy_basis`
  （追加 `legacy_non_effective_members`，不覆写 `resolution` 契约值）；不迁移旧账、
  不自动关闭旧 pending（登记 P2，后续清理另卡）。

### 3.4 D-27 开关（默认 on，正常名册登记）

`NEUROVA_ONTOLOGY_TEMPORAL_CONFLICT_WINDOW=on|off`：默认为空/非法值回落 **on**、
call-time 读取；登记 `DefaultOffFlag(flagId="D-27", declaredDefault="on",
homeModule="neurova.knowledge.foundation.conflict_judge",
readoutRef="temporalConflictWindowMode", note=...)`，同步 `TICKET_FLAG_IDS` 与默认态
参数表。**on/off 行为矩阵**：

| 面 | on（默认） | off（逃生门） |
|---|---|---|
| record | 成员过滤 + 复检 + 跳过审计 | 旧裁决（全量成员） |
| resolveConflict | winner/loser 校验非有效成员 | 旧校验（仅 active） |
| 指标/审计 | on 档记录 | off 档零记录（观测跟闸走） |
| 既有账 | 不改 | 不改 |

off 不反向恢复既往 superseded、不回填被跳过的账。

### 3.5 读数与审计

- 指标：`core/metrics.py` 新增 `neurova_knowledge_conflict_skipped_total{reason}`（与
  既有 `neurova_*` 同源）；不用 `retrieval_metrics`（那是检索面）。
- 审计可读：`insertActivity` 返回 id → `record` 返回 `audit_id`；读法
  `store.activity(audit_id)`；PROV `inputs_json` 输出 subject/predicate/members/reason
  作为**依赖项登记**（本卡不扩 PROV 导出，验收用 activity 读法）。

## 4. 红绿灯（先红，逐格写红字）

1. `test_futurePlanDoesNotSupersedeCurrent`：当前值+未来计划 → 当前值仍 active 可见（今天红：被 supersede）；
2. `test_expiredActiveDoesNotWin`：过期 active 旧值凭新源钟 → 不参与（今天红）；
3. `test_filteredDistinctRecheck`：**两个有效同值（跨 agent）+ 一个未来异值** → 过滤后 distinct<2 不成账（今天红：按 {1,2} 成账互标）；
4. `test_memberLessThanTwoSkips`：仅 1 个有效成员（当前+未来）→ 跳过 + 指标 + 审计（今天红）；
5. `test_kindSeverityRecomputed`：夹具 A/B 当前异值 + C 过期异 agent → 今天 `temporal/0.65`、过滤后应 `value/0.8`（今天红）；
6. `test_resolveConflictRejectsNonEffective`：人工选未来计划为 winner → 拒（今天红）；
7. `test_skippedAuditReadable`：跳过场景返回 `audit_id`，`store.activity(id)` 读到 subject/predicate/成员/原因（今天红）；
8. `test_switchDefaultOnAndOffFallback`：默认（unset）为新行为、off 为旧行为、非法值回落 on（今天红：无开关函数）。

回归守卫（今天即绿）：`detect` 分类契约（`test_conflict_judge_kinds` 窗口用例）；
`currentFactWhere`/`searchableFacts` 读面逐位；`tkg_module.detect_conflicts` 输出不变。

绿灯：全绿 + A/B 零新增失败（`test_conflict_judge_kinds`、`test_conflict_winner_lifecycle`、
`test_conflict_policy_basis`、`test_confidence_aggregation`、`test_current_fact_visibility`、
`test_validity_window_segment`、`test_admissionBatchCommit`、`test_admission_identity_wiring`、
`test_lineage_ledger`、`test_foundation_read_surface`、`test_defaultOffFlagRegistry`、
**`test_fact_source_clock`、`test_knowledge_conflicts_tombstone_api`、
`test_conflict_single_implementation`**）。

## 5. 已知限制（诚实表述）

计划 `valid_from` 过后，旧当前行（无 `valid_until`）与新计划行同时满足 `currentFactWhere`
→ **窗口期内读面可见双值**；**下一次同槽 `record`（任何 admission 写同主体+谓词）即由
现有当前值裁决收敛**（评审实测 `auto_resolved`）；无同槽写入则双值持续。本卡不写窗口、
不做读面抑制（A1/A3 移出）；窗口期长度与触发频率登记为观测项。

## 6. live-verify 模板

```
env -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u NO_PROXY -u http_proxy -u https_proxy -u all_proxy -u no_proxy \
  NEUROVA_DATA_DIR="E:\tmp-ah11-live" NEUROVA_ONTOLOGY_TEMPORAL_CONFLICT_WINDOW=on \
  .venv/Scripts/python.exe -m uvicorn neurova.api.app:create_app --factory --port 9571
# 播种（双租户 A/B）：各自当前值 + 未来计划（同主体同谓词）
# 断言：当前值 searchableFacts 可见；pending 冲突账含非有效成员被跳过；activity 行可读
# 复跑 D-27=off：同场景走旧裁决；指标零记录
# 读端点：GET /api/v1/knowledge/audit/retrieval-metrics（retrieval 面）+ sqlite3 读 knowledge_conflicts/activities
```

## 7. AH-12（挂起）移出项原文与归属

**AH-12：时序改写解析（挂起，待真语料需求再立项）**。移出内容（原文要点，可判定）：
- `historicalFactWhere` 单点：`status IN ('active'(窗口过),'expired','superseded')`、
  `record_kind='triple'`、`COALESCE(NULLIF(valid_from,''),recorded_at) <= now` 上界、
  `ORDER BY COALESCE(...) DESC, fact_id`、LIMIT 配置、tenant/agent/category/推导/merged 下推；
- 第三 historical collection（同一薄壳，D-26 门控，含 `ensure_indexed`/`stats`/`dropScope`/
  `health` 全生命周期与独立截断预算）；
- D-26 `NEUROVA_ONTOLOGY_TEMPORAL_REWRITE`（off|shadow|on，默认 shadow，**编号为本卡保留，
  未登记**）；高精度触发集 + 负语料；`domain` 不复用（stale 子集用 external_id 前缀）；
- 30 天窗：`TemporalFactReader.forQuery` 默认 30 天为既有读面限制，AH-12 需显式定策
  （传参或当前值 leg 走 `searchableFacts`）并移出 stale 分母或记 excluded。
- 触发条件：真语料 stale 样例需求出现（公司知识库中"旧说法/计划变更"查询占比）或 merged
  池读数复现 ≥0.8 目标差距；验收=stale 子集 stale_resolution_rate ≥0.8（按类型下限）。
- **编号归属**：D-24（AH-6 事件）、D-25（AH-9 知识包）、D-26（AH-12 保留）、D-27（本卡）。

## 8. 纪律/命中表

R1：过滤在 `record`（唯一生产点）与 `resolveConflict`（人工面）；R2：跳过有指标+审计、
不静默；R3：八格先红、回归守卫单列；R4：§6 模板；R5：`conflict_judge.record`（主改）/
`knowledge_facts.insertConflict`（校验不改）/`resolveConflict`（加严）/`admission`（调用方
不改）/`tkg_module`（detect 消费者不改）/`effectiveFactIds`（新增）/`core/metrics.py`
（新增指标）/`insertActivity`（写）/`defaultOffFlags`+名册（D-27）；R6：`effectiveFactIds`
复用 `currentFactWhere`、`_hasValueDistinct` 复用 detect 判据；R7：不新造裁决器/读路。

## 9. 决策与顺序

| 编号 | 问题 | 选项 |
|---|---|---|
| D11-C1 | 过滤谓词 | A（推荐）store `effectiveFactIds` 复用 `currentFactWhere`；B Python 谓词（双实现，不推荐） |
| D11-C2 | 跳过审计 | A（推荐）`core/metrics` 指标 + `knowledge_activities` 审计（含去重）；B 只指标 |
| D11-C3 | D-27 默认 | A（推荐）on（名册 `declaredDefault="on"`）；B shadow |

K1（约 1 日）：`effectiveFactIds` + `_hasValueDistinct` + `record` 过滤/复检/跳过/重算/
返回字段 + `resolveConflict` 校验 + D-27 + 指标/审计 + 红绿 1–8。K2 后续：窗口期观测与
AH-12 时序改写（另行立项）。

## 10. 不照搬清单

不做查询面改写（AH-12）；不改 `currentFactWhere` 默认读面；不写窗口（A1 放弃）；不新增
Python 双谓词；不复用/不改 `factsBitemporal`；不引入批次代际；不做 v5 迁移。
