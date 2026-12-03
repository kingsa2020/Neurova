# reference_ah AH-11 立项：时序改写解析（旧话题/计划变更 → 当前值）

> **状态：立项文档 v2（2026-12-03，经独立只读评审返工，待评审）。未过评审前不动生产代码。**
>
> **评审回执（v2 处置，P0×5/P1×14/P2×8）**：P0-1 只过滤未来不足→**两端判窗**；P0-2 只改 decide 不阻止取代→**败方过滤**；> P0-3 expire/revive 收口不成立→**显式激活收口三选一**；P0-4 历史漏掉 superseded→**历史集合含 active(窗口过)/expired/superseded**；> P0-5 历史并入共享 D-22 索引污染三态→**独立 historical collection**。P1：变更词收窄为高精度集（误伤负语料）、30 天窗口点名（当前值早于 30 天用例）、> `changed_from` v1 移除（无消费方，属只写不读）、stale 指标用 `case_kind='temporal_stale'` 表示法（需评审定）、D-26 登记名册、> 租户入口 fail-closed、R5/A-B 清单补全、缺口 B 独立开关 D-27 与 D-26 解耦、八格红字形态重写、阈值预注册、live-verify 命令模板。设计与决策按此收敛。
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

单点谓词 `isEffectiveAt(fact, now)`：**两端判窗**（`valid_from <= now` 且 `valid_until` 空或 `>= now`；
复用 `_instant` 与 `currentFactWhere` 的 COALESCE 口径），以下四处共用，不写第二份"当前有效"：

- `decide` 的胜者候选只取当前有效行（**已过期仍 active 的旧值也不得凭较新源钟胜出**——评审实测路径）；
- `_applySupersede` 只接收**参与裁决的败方**：未来/已过期行不得被标记 `superseded`（评审实测原案仍会取代未来行）；
- `detect/record` 的账本成员与裁决成员分离：不参与行不进 `_markMutuallyContradicted`、不被人工 `resolveConflict` 选为 winner；
  注意 `insertConflict` 要求成员 ≥2——不参与行导致成员不足时显式设计"计划行"记录形态或跳过成账，不裸抛；
- **激活收口（显式三选一，不得称"既有机制处理"——评审实测会双当前值）**：①准入未来计划时给当前行补
  `valid_until = plan.validFrom`（单源窗口）；②读面多当前值按 `valid_from` 取最新并抑制旧行；③激活时一次性对账任务。

**回滚独立**：缺口 B 用独立开关 **D-27** `NEUROVA_ONTOLOGY_TEMPORAL_CONFLICT_WINDOW=on|off`
（默认 **on**：这是缺陷根修；off 恢复旧裁决作逃生门），与查询面 D-26 解耦。R1 根因点在裁决生产点。

### 3.2 查询面（缺口 A）：时序改写解析

最小闭集（单点常量，不散写）：
- **变更词**：改到/调整为/原计划/之前/曾经/过去/旧/以前；
- **时间表达**：中文年月日/相对时间（上周/上月/本季度）——只用于识别"问的是旧值"，不做通用
  NLP；未识别则行为逐位不变。
- **历史集合（评审 P0-4 修正）**：`active`(窗口已过) / `expired` / `superseded` 三态，排除 `retracted`/`merged`；
  supersede 不改 `valid_until`，只按窗口定义历史会让主路径失效。优先复用 `factsBitemporal` 并补状态/租户过滤，
  不新写历史 SQL。
- **解析**：命中高精度变更词（v1 收窄为 改到/调整为/原计划；「之前/以前/旧」降为 shadow 观察或要求与变更动词共现，
  并补负语料「以前有哪些合同」「上周开了什么会」断言 off/on 行为一致）时，把候选池扩到历史集合做**锚点发现**；
  **事实值选择仍走既有当前读面**（不另造第二套读路）；`changed_from/changed_to` **v1 删除**
  （adapter/injector 无消费方，属只写不读；链路另卡）。
- **索引隔离（评审 P0-5）**：历史行**不得**并入 D-22 的 `COLLECTION_FACTS`（会破坏 D-22 三态契约并占 20000 行截断名额）；
  在同一 `OntologyVectorIndex` 薄壳内新增独立 historical collection，仅在 D-26 非 off 时构建/查询；补 D-22×D-26 态矩阵与截断测试。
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
| D11-A | 缺口 B 裁决语义（评审强化） | **A（推荐）：两端判窗 + 败方过滤 + 成员/人工面同步 + 激活收口三选一（见 §3.1）；B 独立 supersede 计划队列（大）；C 只过滤未来（v1 原案，评审已证不足）** |
| D11-B | 历史候选来源（评审修正） | **A（推荐）：同一薄壳内独立 historical collection（D-26 门控）；B 并入共享 D-22 集合（评审证伪，破坏三态契约）** |
| D11-C | 达标阈值 | A（推荐）stale_resolution ≥0.8；B 不设阈值只报读数 |
| D11-D | 开关默认 | A（推荐）shadow（观测期）；B off |

## 8. 实施顺序（评审通过后）

K1：`isEffectiveAt`/`historicalFactWhere` 单点 + 裁决四处共用 + D-27 + 红绿 1/2（含"计划激活后单一当前值"）
（约 1 日）→ K2：独立 historical collection 时序子步 + D-26 登记 + 红绿 3–6/8（约 1.5 日）→ K3：台架
`case_kind='temporal_stale'` 标记与子集指标 + 阈值预注册 + 糅合池复跑 + live-verify 命令（约 1 日）。K1 合并前不动 K2。

## 9. 不照搬清单

不做通用 NLP 时间解析；不改 currentFactWhere 默认语义；不为旧值另建读路/第二索引；
不引入批次代际；不立类型权重列。
