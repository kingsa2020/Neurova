# reference_ah AH-11 立项（拆卡版 v4）：冲突裁决时效窄修

> **状态：立项文档 v4（拆卡版，2026-12-03，待评审）。未过评审前不动生产代码。**
> 来源：三轮独立评审后按用户拍板拆卡——本卡只做**治理面窄修**：
> 「未生效（未来）与已过期（仍 active）的事实在当前值冲突裁决中不参与取代」。
> **查询面（时序改写/D-26/历史集合/stale 指标）移出本卡，登记为 AH-12（挂起，待真语料需求另行立项）**；
> A1「准入时改写当前行 valid_until」钩子**放弃**（三轮评审证实其撤销恢复/并发/qualifier 作用域不可闭环，
> 且激活后双当前值问题不在本卡解决——见 §5 已知限制）。
> 证据：时间变化语料首轮全类型召回归零（未来 validFrom 事实按最近源钟取代当前事实）；
> 已过期仍 active 的旧值可凭较新源钟胜出（评审临时库实测）。

## 0. 评审回执（拆卡依据）

- v1/v2/v3 三轮评审均判**需返工**；拆卡后本卡只保留可闭环的核心，其余项处置：
  | 原项 | 处置 |
  |---|---|
  | 未来/过期不参与取代 | **保留（本卡 K1）** |
  | 只改 decide 不阻止 _applySupersede | **保留**（record 过滤 + 已过滤成员下传） |
  | 过滤后 distinct 复检 | **保留**（评审 P0-3：过滤后可能只剩同值行） |
  | 激活收口 A1/A2/A3 | **移出**（激活后双当前值 → §5 已知限制 + AH-12/后续卡） |
  | 历史集合/第三 collection/D-26/stale 指标/30 天窗 | **移出 → AH-12 挂起** |
  | §0 回执指错节 | 本版逐项对照正文节号 |
  | D-27 名册豁免 | **改为正常登记**：`declaredDefault="on"`（注册表已容纳非 off 默认，如 D-19 legacy） |

## 1. 目标与非目标

**目标**：当前值冲突裁决只以**当前有效**（两端判窗）的事实为成员；未来计划与已过期旧值
既不参与胜者选择，也不被标记 `superseded`/`contradicted`；有效成员不足或过滤后无真实
值差异时**跳过成账**并留可读审计，而不是造出错误冲突。

**非目标**：不做查询面时序改写（AH-12）；不改 `currentFactWhere` 读面语义；不写
`valid_until` 窗口（A1 已放弃）；不复活既往 superseded；不引入批次代际（D-AH8=A）；
不改 `detect` 的分类契约（需要看窗口内外行）。

## 2. 现状证据（三轮评审核实）

- `currentFactWhere`（`knowledge_facts.py:1072-1083`）：`status='active'`、
  `COALESCE(NULLIF(valid_from,''), recorded_at) <= ?`、`valid_until IS NULL OR ='' OR > ?`。
- `candidateFactsForConflict` 把 `active/expired` 都送裁决（`:2184`）；已过期未被推进的行仍是
  `active`（`test_validity_window_segment.py:84-92`）。
- `conflict_judge.decide` 按最近源钟胜出（`:106-203`，`valid_from` 不进排序）；
  `_applySupersede(memberFactIds, winner)` 接收**原始成员**（`:246-252`）；
  `_markMutuallyContradicted` 对全部成员互标（`:241-244`）；
  `insertConflict` 只数成员个数 ≥2（`knowledge_facts.py:2031-2033`），不查 distinct；
  `member_signature` 全局唯一（`:112`）；`CONFLICT_KINDS` 闭集（`conflict_judge.py:14`）；
  `resolveConflict` 从同一成员裁决（`:2134-2150`），winner 只校验 active（`:2218-2226`）。
- `record` 是唯一生产调用点（`conflict_judge.py:205-239`，被 `admission.py:604-613` 调用）。
- `detect` 另有直连消费者 `tkg_module.detect_conflicts`（`tkg_module.py:151-167`），本卡不改其契约。
- `setValidUntil` 存在但裸签名（`:2492-2499`），本卡不使用。

## 3. 设计（K1 窄修）

### 3.1 单点"当前有效"过滤（R6）

**不新增 Python 谓词 `isEffectiveAt`**（三轮评审指出与 `currentFactWhere` 是双实现）。
在 `KnowledgeFactStore` 新增单点方法 `effectiveFactIds(factIds, now)`：以 `currentFactWhere`
为 SQL 谓词对给定 id 集过滤并返回有效 id（复用同一 SQL 单源，不另写口径）。

### 3.2 `record` 的成员规则

1. `candidates = candidateFactsForConflict(...)`（保持现状：含窗口内外行，供分类）；
2. `effective = store.effectiveFactIds([f.fact_id for f in candidates], now)`；
3. **成员 = candidates ∩ effective**；
4. **复检真实值差异**：`len({object_term for members}) >= 2` 才成账；
   成员 <2 或 distinct <2 → **跳过成账**，不调用 `insertConflict`、不写 `contradicted_by`，
   记 `conflict_skipped_by_window{skipped, reasons}` 并写 `knowledge_activities` 审计行
   （subject/predicate/成员 id/原因——诚实形态，R2）；
5. `decide`/`insertConflict`/`_applySupersede`/`_markMutuallyContradicted` **只接收 members**；
   `kind`/`severity` 按 members **重算**（不再用未过滤候选）。

`detect` 保持现状（分类契约不变；`tkg_module` 直连消费者不改、不参与裁决）；
`resolveConflict` 对 legacy 账逐条校验：winner 必须 ∈ members ∩ effective；
非有效 loser 不执行 `supersede`，账本行标注 `legacy_non_effective_members`。

### 3.3 开关与回滚

**D-27** `NEUROVA_ONTOLOGY_TEMPORAL_CONFLICT_WINDOW=on|off`，默认 **on**；
按既有名册正常登记（`DefaultOffFlag(flagId="D-27", envKey=..., declaredDefault="on",
homeModule="neurova.knowledge.foundation.conflict_judge",
readoutRef="temporalConflictWindowMode", note=...)`）并同步 `TICKET_FLAG_IDS` 与默认态参数表；
off＝恢复旧裁决（逃生门）。off 只回滚新裁决，**不反向恢复**既有 superseded（一次性对账另卡）。

## 4. 红绿灯（先红，逐格标今天红在哪）

1. `test_futurePlanDoesNotSupersedeCurrent`：写当前值+未来计划（同谓词）→ 当前值仍 active、可见（今天红：decide 按源钟）；
2. `test_expiredActiveDoesNotWin`：过期仍 active 旧值凭新源钟 → 旧值不参与、当前值保留（今天红）；
3. `test_filteredDistinctRecheck`：当前 A=1、过期 B=1、未来 C=2 → 过滤后同值不成账（今天红：今天按 {1,2} 成账并互标矛盾）；
4. `test_memberLessThanTwoSkips`：仅 1 个有效成员 → 跳过成账、审计行+指标（今天红）；
5. `test_kindSeverityRecomputed`：kind/severity 按过滤后成员计算（今天红：今天按全量算）；
6. `test_resolveConflictRejectsNonEffective`：人工选未来计划为 winner → 拒（今天红）；
7. `test_skippedAccountingIsAudited`：跳过组写 `knowledge_activities` 行（今天红：无审计）；
8. `test_switchOffRestoresOldBehaviour`：D-27 off 时旧裁决行为（今天红：无开关）。

回归守卫（今天即绿）：`detect` 分类契约（`test_conflict_judge_kinds` 的窗口用例）不变；
`currentFactWhere`/`searchableFacts` 读面逐位不变；`tkg_module.detect_conflicts` 输出不变。

绿灯：以上全绿 + A/B 零新增失败（清单：`test_conflict_judge_kinds.py`、
`test_conflict_winner_lifecycle.py`、`test_conflict_policy_basis.py`、
`test_confidence_aggregation.py`、`test_current_fact_visibility.py`、
`test_validity_window_segment.py`、`test_admissionBatchCommit.py`、
`test_admission_identity_wiring.py`、`test_lineage_ledger.py`、`test_foundation_read_surface.py`、
`test_defaultOffFlagRegistry.py`）。

## 5. 已知限制（本卡不解决，显式登记）

- **激活后双当前值**：本卡只保证"未生效计划不取消当前值"；计划 `valid_from` 过后，
  旧当前行（无 `valid_until`）与新计划行同时满足 `currentFactWhere` → 双当前值。
  收口需窗口改写（A1/A3）或读面抑制（违反 R1），**均已移出**；登记为后续卡
  （AH-12 或独立对账卡），本卡**不宣称解决**。
- 既往被未来计划 supersede 的存量行不因 D-27 on 自动恢复（一次性对账另卡）。
- 查询面时序解析（旧话题→当前值）不在本卡：登记 **AH-12（挂起）**，源材料=r第 v3 §3.2/§3.3
  （historicalFactWhere/第三集合/D-26/stale 指标/30 天窗），待真语料需求再立项。

## 6. 租户/教义

- 租户：`effectiveFactIds` 只对已按 tenant/agent 过滤的候选集工作（`candidateFactsForConflict`
  已带租户条件）；审计行含 tenant/agent；双租户 live-verify。
- R1：过滤在裁决生产点（`record`）；R2：跳过成账有读数+审计，不静默；
  R3：八格先红；R4：live-verify 模板（临时根、D-27 on/off、双租户、冲突账本查询）；
  R5：命中表 `conflict_judge.record`（主改）/ `knowledge_facts.insertConflict`（校验，不改）/
  `resolveConflict`（校验加严）/ `admission`（调用方，不改）/ `tkg_module`（detect 消费者，不改）/
  `defaultOffFlags`+名册（D-27）；R6：`effectiveFactIds` 复用 `currentFactWhere` 单源；
  R7：不新造裁决器/读路。

## 7. 决策与顺序

| 编号 | 问题 | 选项 |
|---|---|---|
| D11-C1 | 过滤谓词 | **A（推荐）：store 侧 `effectiveFactIds` 复用 `currentFactWhere` SQL**；B 新增 Python 谓词（双实现，不推荐） |
| D11-C2 | 跳过成账审计 | **A（推荐）：指标 + `knowledge_activities` 行**；B 只指标（R2 不足） |
| D11-C3 | D-27 默认 | **A（推荐）：on（行为变更，注册表登记 declaredDefault="on"）**；B shadow |

K1（约 0.5–1 日）：`effectiveFactIds` + `record` 成员/复检/跳过/重算 + `resolveConflict` 校验 +
D-27 登记 + 红绿 1–8。K2（后续卡）：激活收口与 AH-12 时序改写，另行立项。

## 8. 不照搬清单

不做查询面改写（AH-12）；不改 `currentFactWhere` 默认读面；不写窗口（A1 放弃）；
不新增 Python 双谓词；不复用/不改 `factsBitemporal`；不引入批次代际；不做 v5 迁移。
