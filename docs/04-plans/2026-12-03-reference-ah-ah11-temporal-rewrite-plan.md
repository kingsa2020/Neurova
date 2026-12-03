# reference_ah AH-11 立项：时序改写解析（旧话题/计划变更 → 当前值）

> **状态：立项文档 v1（2026-12-03，待评审）。未过评审前不动生产代码。**
> 来源：D-AH7 复评改判（2026-12-03，主计划 §10.10）——AH-7 维持挂起，按糅合池读数证据
> 另立本卡。证据：糅合池（N=111）「旧话题→当前值」风格召回 人员 0.125 / 事件 0.625 /
> 订单 0.0（精确/别名全 1.0）；时间变化语料（N=72）该风格仅 1 例落空；以及一处**治理发现**
> （见 §2）。

## 1. 目标与非目标

**目标**：用户拿"旧说法/旧时间/计划变更"提问时（「三月开的会改到什么时候」「D107 原计划
什么时候交」「谁以前管报销」），检索面能把问题**解析到当前值**，并让"未生效的未来计划"
不污染当前值判断。

**非目标**：不做自然语言时间解析全家桶（只覆盖闭集变更词/时间表达，单点常量）；
不改时效读面默认窗口语义（currentFactWhere 不动）；不引入批次代际（D-AH8=A）；
不立类型权重列（AH-7 已挂起）。

## 2. 现状证据与两个缺口

- **检索现状**：时效读面/多跳走查按锚点取**当前窗口**事实（`temporal_facts._effectiveFacts`
  的 `currentFactWhere`；`knowledge_facts.searchableFacts` 只回 active 当前行）。旧值行仍在库
  （valid_until 过去），但**当前读面不可见**——这是"旧话题解析到当前值"能成立的前提，也是
  语义腿（D-22）只见当前文本的原因。
- **缺口 A（查询面）**：改写查询不含主体名/别名时，D-22 语义腿只在**当前事实文本**里找锚点；
  旧话题问句（如「谁管报销签字」在原岗位下架后）语义与当前事实（采购合同）不接近 → 锚点空
  → 0 召回（糅合池人员 stale 0.125、订单 0.0 的直接成因）。时间变化语料里精确/别名含主体名
  的旧话题查询 5/6 类型 1.0——缺口只在**无主体名的时序改写**。
- **缺口 B（治理面，时间语料首轮实证）**：未来 `validFrom` 事实（尚未生效的计划）在冲突裁决
  中按"最近源钟"胜出，把**当前**事实 supersede 成不可见（首轮全类型召回归零；改用独立谓词
  隔离后恢复）。「尚未生效的计划不参与当前值冲突裁决」目前不成立。
  证据链：`conflict_judge.detect/decide/_applySupersede`（`:44-79/:147-203/:231-252`）、
  `admission` 写入即 record、`validFrom/validUntil` 已落库但 decide 不看窗口。

## 3. 设计

### 3.1 治理面根修（缺口 B，先做——它会让任何当前值读数失真）

`conflict_judge.decide` 的候选集加入时效过滤：**`validFrom > now` 的事实在"当前值"裁决中
不参与取代**（独立保留为计划行；待其生效后由既有 expire/revive 或下一次裁决处理）。
判据：时间语料同款用例——写当前值 + 未来计划（同谓词）后，当前值仍 active、查询命中当前值。
这是 R1 根因修复（裁决生产点），不在读面补丁。回滚：开关 off 时恢复旧裁决（`policy` 档）。

### 3.2 查询面（缺口 A）：时序改写解析

最小闭集（单点常量，不散写）：
- **变更词**：改到/调整为/原计划/之前/曾经/过去/旧/以前；
- **时间表达**：中文年月日/相对时间（上周/上月/本季度）——只用于识别"问的是旧值"，不做通用
  NLP；未识别则行为逐位不变。
- **解析**：命中变更词时，把 D-22 语义腿的候选池从"当前窗口"扩到"当前 + **历史窗口**
  （valid_until 已过的行）"，按 `(主体, 谓词)` 归并后**当前值优先**返回；响应带
  `changed_from`/`changed_to` 注记（供回答层说"已变更"）。
- 落点：`subject_recall.resolveQuerySubjects` 增加 `temporalRewrite` 子步（或独立
  `temporal_rewrite.py` 单点，由解析器调用）；**不新造第二套锚点解析**（R6）。
- 开关 **D-26** `NEUROVA_ONTOLOGY_TEMPORAL_REWRITE=off|shadow|on`（默认 shadow）：
  off 零行为；shadow 只记 `temporal_rewrite={triggers, rewrites, historical_hits, current_used,
  latency_ms_max}`；on 启用历史候选并入。

### 3.3 评测（AH-1 harness 内新增判据）

`test_temporalRewrite...` 系列 + run 级指标 `stale_resolution_rate`（旧话题查询解析到当前值的
比例）：基线=糅合池读数（人员 0.125 / 事件 0.625 / 订单 0.0），目标 ≥0.8（判据可调，D11-C）。

## 4. 租户硬约束（§3.1）

历史窗口读取同 `tenant_sql_where`；变更词解析不跨租户回退；影子/开档读数按 `(tenant, agent)`
分桶；跨租户用例：租户 A 的旧值不得被租户 B 的改写查询命中。

## 5. 红绿灯（先红后绿）

1. `test_futurePlanDoesNotSupersedeCurrent`（缺口 B 根修，当前值仍 active）；
2. `test_futurePlanStillRetrievableAsPlan`（未来行不被删除，只是不取代当前值）；
3. `test_staleParaphraseResolvesToCurrent`（无主体名旧话题 → 当前值 + changed_from 注记）；
4. `test_temporalRewriteOffIsIdentical`（off 逐位=今天）；
5. `test_temporalRewriteShadowRecordsOnly`（shadow 不改锚点只记指标）；
6. `test_crossTenantHistoricalIsolation`（A 旧值不被 B 命中）；
7. `test_magnitudeOnMergedPool`（同糅合池 stale 子集：on 档 stale 分辨率 ≥ 基线，写进 run 指标）；
8. `test_unknownTemporalWordsFallThrough`（未识别变更词 → 行为逐位不变）。

A/B：`test_current_fact_visibility.py`、`test_currentFactGraphWindows.py`、
`test_validity_window_segment.py`、`test_goldenMultiHopGraphRoute.py`、冲突裁决族
（`test_conflict_*`）零新增失败。

## 6. 教义对照

R1 缺口 B 在裁决生产点修、缺口 A 在锚点生产点修；R2 识别不了就不改行为；R3 八格先红；
R4 真后端+临时根（糅合池子集 + 未来计划用例）；R5 扫荡 `valid_from`/`currentFactWhere`/
`_applySupersede` 全命中点；R6 时间词/阈值单点、复用 D-22/时效面；R7 不新造解析器。

## 7. 待拍板（评审时裁定）

| 编号 | 问题 | 选项 |
|---|---|---|
| D11-A | 缺口 B 裁决语义 | A（推荐）未来事实不参与当前值取代；B 独立 supersede 计划队列（大） |
| D11-B | 历史候选并入点 | A（推荐）subject_recall 时序子步（复用 D-22 索引+历史查询）；B 独立检索路（不推荐） |
| D11-C | 达标阈值 | A（推荐）stale_resolution ≥0.8；B 不设阈值只报读数 |
| D11-D | 开关默认 | A（推荐）shadow（观测期）；B off |

## 8. 实施顺序（评审通过后）

K1：缺口 B 根修 + 红绿 1/2（约 0.5 日）→ K2：时序改写子步 + D-26 + 红绿 3–6/8（约 1 日）
→ K3：台架 stale 指标 + 糅合池复跑 + live-verify（约 0.5 日）。K1 合并前不动 K2。

## 9. 不照搬清单

不做通用 NLP 时间解析；不改 currentFactWhere 默认语义；不为旧值另建读路/第二索引；
不引入批次代际；不立类型权重列。
