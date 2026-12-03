# reference_ah AH-11 立项：时序改写解析（旧话题/计划变更 → 当前值）

> **状态：立项文档 v3（2026-12-03，经两轮独立评审返工，待评审）。未过评审前不动生产代码。**
> 来源：D-AH7 复评改判（主计划 §10.10）；证据：糅合池 N=111「旧话题→当前值」召回
> 人员 0.125 / 事件 0.625 / 订单 0.0（精确/别名全 1.0）；时间语料 N=72 该风格 1 例落空；
> 治理面实证：未来 `validFrom` 事实按最近源钟取代当前事实（首轮全类型归零）。

## 0. 评审回执（v3；只写"改至何处"，不写"已收敛"）

两轮评审均判**需返工**（v1：P0×5/P1×14；v2：P0×4/P1×15）。v3 处置：

| 项 | v3 位置与处置 |
|---|---|
| P0-1 两端判窗 | §3.1：`isEffectiveAt` 表达式逐字对齐 `currentFactWhere`（含 `COALESCE(NULLIF(...))`、`>` 边界），附真值表测试格 |
| P0-2 败方过滤/成员形态 | §3.1：**有效成员 <2 跳过成账**（不改 schema；不参与行不进账本/`_markMutuallyContradicted`/人工 winner）；`resolveConflict` 裁决前重校验 |
| P0-3 激活收口 | §3.1 + D11-A**拆为 A1/A2/A3 单选**；读面抑制选项**删除并标注违反 R1 不得采用** |
| P0-4 历史集合落地 | §3.2：**单点 `historicalFactWhere`**（status+窗口+tenant+agent+category+推导+merged join）；`factsBitemporal` 不复用其时序语义、不改其契约 |
| P0-5 索引隔离 | §3.2：独立 historical collection；`COLLECTIONS`/`dropScope`/`stats`/`health` 生命周期纳入 K2 |
| P1-1 30 天窗 | §3.2 点名：`TemporalFactReader.forQuery` 默认 30 天窗口是既有 1 跳读面限制，本卡不改；gap A 的当前值选择走 `searchableFacts`，另加"当前值早于 30 天"用例标注该限制 |
| P1-2 changed_from | 全文删除；§5 测试 3 改为断言当前值 entry/fact 命中；0-index 同步删词 |
| P1-3 变更词 | §3.2 单一触发集（高精度四词）；低精度词仅"与变更动词共现"规则；负语料三例 |
| P1-4 租户 fail-open | §3.4：历史入口与索引构建**空 tenant 直接 ValueError**；补缺租户用例 |
| P1-5 D-26/D-27 名册 | §3.5：D-26 进 `defaultOffFlags`（字段写全）+ `TICKET_FLAG_IDS`；**D-27 默认 on 不入默认关名册**，单独读数面并说明 |
| P1-6 stale 指标 | §3.3：用 `domain='temporal_stale'` 子集标签（**不做 v5 迁移、不加 run 列**），子集聚合写 run note/context |
| P1-7 双定义 | §3.1 表达式单点 + 真值表测试（NULL/空串/相等边界/未来/过期） |
| P1-8 D-27 影响面 | §3.5：默认 on=行为变更（非纯 bugfix）；off 只回滚新裁决，**不反向恢复**既有 superseded；一次性对账另卡 |
| P1-9 红字形态 | §5 逐格标"今天红在哪"（新函数缺失/断言值），四格回归守卫单列 |
| P1-10 阈值/语料 | §3.3：阈值**固定 0.8**（评审阶段预注册）、分母=stale 子集、按类型下限；语料以确定性生成器入 `tests/fixtures/`（小样本）+ 摘要 |
| P1-11 live-verify | §6 给完整命令模板（D-27 on/off × D-26 抽样态） |
| P1-12 D-22×D-26 矩阵 | §3.2 末给 3×3 期望行为表 |
| P1-13 A/B 补全 | §5 绿灯列清单（冲突分类、D-22 索引族、生命周期） |
| P1-14 R5/R1 | §6：R5 命中点表（文件:行/读或写/是否改/对应测试）；读面抑制删除 |

## 1. 目标与非目标

**目标**：用户拿"旧说法/旧时间/计划变更"提问（「三月开的会改到什么时候」「D107 原计划
什么时候交」「谁以前管报销」），检索面能把问题**解析到当前值**；未生效的未来计划不污染
当前值判断。

**非目标**：不做通用 NLP 时间解析；不改 `currentFactWhere` 默认读面语义；不引入批次代际
（D-AH8=A）；不立类型权重列（AH-7 挂起）；不改 `TemporalFactReader` 默认 30 天窗口
（§3.2 点名其限制）；不为旧值另建**索引类/读路**（只在同一薄壳加集合）。

## 2. 现状证据（两轮评审核实）

- `currentFactWhere`（`knowledge_facts.py:1073-1083`）：`status='active'`、
  `COALESCE(NULLIF(valid_from,''), recorded_at) <= ?`、`valid_until > ?`（空串视为开放）。
- 已过期但未被推进的行仍是 `active`（`test_validity_window_segment.py:84-92`），且
  `candidateFactsForConflict` 把 `active/expired` 都送裁决（`:2184`）。
- `conflict_judge.decide` 按最近源钟胜出（`:106-203`，`valid_from` 不进排序）；
  `_applySupersede` 接收**原始成员列表**（`:246-252`）；`insertConflict` 要求成员 ≥2
  （`knowledge_facts.py:2031-2033`）；`CONFLICT_KINDS` 为闭集（`conflict_judge.py:14`）；
  `resolveConflict` 从同一成员裁决（`:2134-2150`）。
- `supersede` 只改 `status='superseded'`、不写 `valid_until`（`:2446-2464`）；
  `expireDueFacts` 只处理 `valid_until` 已过且仅启动/手动触发（`:2501-2527`）；
  `reviveRetracted` 不复活 superseded（`:2542-2558`）。
- `factsBitemporal`（`:1120-1164`）asOf/knownAt 均不按 status 过滤（asOf 刻意忽略），
  不 join subjects、不接 category/推导排除；公开消费方：`mcp_ontology_server.py:208-221`、
  `knowledge_core.py:187-198`、`knowledge_access_facade.py:49`。
- D-22 索引当前集合来自 `searchableFacts`（`ontology_vector_index.py:311`），
  `COLLECTIONS` 两集合（`:63-66`）；`dropScope`（`:485-507`）/`stats`（`:509+`）按两集合。
- `TemporalFactReader.forQuery` 默认 `windowDays=30`（`temporal_facts.py:86-96`，
  `:130` 生效下界）；tkg adapter 不传该参（`tkg_retriever_adapter.py:57-66`）。
- `retrieval_metrics` 现有 `seed_recall`/`shared_expansion` 段（`:52-67`）为进程级聚合。
- `_CASE_KINDS = ("entry","fact","multi_hop")` 闭集（`retrieval_benchmark.py:120`）；
  run 落库固定列（`:884-926`），无 stale 列。

## 3. 设计

### 3.1 治理面根修（缺口 B）

**单点谓词 `isEffectiveAt(fact, now)`**，表达式逐字对齐 `currentFactWhere`：

```
status == 'active'
AND COALESCE(NULLIF(valid_from, ''), recorded_at) <= now
AND (valid_until IS NULL OR valid_until = '' OR valid_until > now)   # 边界用 >，与 SQL 一致
```

同一口径定 `historicalFactWhere`（§3.2）。真值表测试覆盖 NULL/空串/`valid_until==now`/
未来/过期。

**裁决成员规则（不改 schema）**：`record` 构建成员时只收 `isEffectiveAt` 为真的行；
**有效成员 <2 → 跳过成账**（记 `conflict_skipped_by_window` 指标），不调用 `insertConflict`；
非参与行不写 `contradicted_by`、不被人工 `resolveConflict` 选为 winner（裁决前重校验）。
`detect`/`candidateFactsForConflict` 保持现状（分类需要看窗口内外的行；不与其契约冲突）。
`_applySupersede`/`_markMutuallyContradicted` 只接收已过滤成员（签名不变，由 `record` 传）。

**激活收口（D11-A 拆单选）**：
- **A1（推荐）准入钩子**：写入未来计划（同主体+谓词、`valid_from > now`）时，对**当前有效行**
  `setValidUntil(plan.validFrom)`；计划撤销/撤回首尾：计划行撤销时恢复被改窗口（记录在计划行
  qualifier `replaces_valid_until` 或审计行，恢复用 `setValidUntil(原值)`）；并发由 store 锁
  串行；审计落 `knowledge_activities`。
- **A2** 独立 supersede 计划队列（大）。
- **A3** 激活时一次性对账任务（需调度/幂等/审计，成本最高）。
- 读面抑制"多当前值取最新"**已删除**：属 consumer-only guard，违反 R1，不得采用。

**回滚**：缺口 B 独立开关 **D-27** `NEUROVA_ONTOLOGY_TEMPORAL_CONFLICT_WINDOW=on|off`（默认 **on**，
行为变更非纯 bugfix；off 只回滚新裁决，不反向恢复既有 superseded——一次性对账另卡）。

### 3.2 查询面（缺口 A）：时序改写解析

- **触发集单点**（`temporal_rewrite.py`）：高精度 `{改到, 调整为, 原计划, 改期}`；低精度
  `{之前, 以前, 旧, 曾经, 过去}` **仅在与高精度词或变更标记共现时**触发；未命中 → 行为逐位不变
  （R2）。负语料：`以前有哪些合同`、`上周开了什么会`、`调整前的版本` 均不得改写。
- **历史集合（单点 `historicalFactWhere`）**：`status IN ('active','expired','superseded')`
  且 `(valid_until 非空且 <= now) OR status='superseded'`；排除 `retracted`、merged 主体
  （join subjects `s.status != 'merged'`）；下推 tenant/agent/category/推导排除；带
  `ORDER BY valid_from DESC, fact_id` 与 `LIMIT`。**不复用也不改 `factsBitemporal` 语义。**
- **索引隔离**：独立 historical collection（`COLLECTIONS` 加第三集合，含
  `dropScope`/`stats`/`health`/`ensure_indexed` 全生命周期）；仅 D-26 非 off 时构建/查询；
  **不并入 D-22 `COLLECTION_FACTS`**（不污染三态、不占 20000 行截断名额）。
- **解析范围**：只做**历史锚点发现**；事实值选择仍走既有当前读面（`searchableFacts`/
  `currentFactWhere`），不另造第二套读路、不返回事实对象。`changed_from` **不实现**。
- **D-22×D-26 矩阵（期望）**：

| D-22 \ D-26 | off | shadow | on |
|---|---|---|---|
| off | 精确锚点 | 精确锚点（D-26 记录但不生效） | 精确锚点+历史锚点发现 |
| shadow | 精确锚点 | 精确锚点（D-26 只记） | 锚点仍精确（D-22 契约优先；历史只记） |
| on | 精确/语义（D-26 off 零历史） | 精确/语义；历史只记 | 精确/语义+历史锚点发现 |

  规则：D-26 的历史候选**只在 D-22=on 且 D-26=on** 时改变锚点；其余格只记账。
- **30 天窗**：`forQuery` 默认 30 天是既有 1 跳读面限制，本卡不改；补"当前值早于 30 天"用例，
  明确 gap A 的当前值选择走 `searchableFacts`（无 30 天限制），该限制在 §4 说明。

### 3.3 指标与评测

- D-26 指标段 `temporal_rewrite={triggers, rewritten, historical_hits, current_used,
  latency_ms_max}`（进程级去标识聚合；`historical_hits`/`current_used` 按"每查询一次"计数，
  口径写在 `retrieval_metrics` docstring）。
- 台架：**不扩 `_CASE_KINDS`、不加 run 列**（避免 v5 迁移）；用 `domain='temporal_stale'`
  标记 stale 子集，子集聚合（mean entry/fact recall）写入 run `note`/`context`；脚本输出
  `stale_resolution_rate`。阈值**固定 0.8**（评审预注册），分母=stale 子集，按类型各设下限 0.8。
- 语料：确定性生成器入 `tests/fixtures/`（小样本），生成器 sha 写进 run note；大语料不入仓。

### 3.4 租户硬约束

历史索引构建与历史查询入口 **tenant 必填，空直接 ValueError**（不落 default、不调
`tenant_sql_where("")`）；跨租户用例：A 的旧值不被 B 命中；缺租户用例断言 ValueError。

### 3.5 开关

- **D-26** `NEUROVA_ONTOLOGY_TEMPORAL_REWRITE=off|shadow|on` 默认 shadow；登记
  `defaultOffFlags`：`homeModule="neurova.knowledge.foundation.temporal_rewrite"`、
  `readoutRef="temporalRewriteMode"`、`declaredDefault="shadow"`；同步 `TICKET_FLAG_IDS`。
- **D-27** 默认 on，**不进默认关名册**；读数面 `temporalConflictWindowMode()` 归属
  `foundation.conflict_judge`，在主计划 §8.1 单独列一行并说明原因。

## 4. 红绿灯（逐格标"今天红在哪"）

先红（新行为/新 API 缺失即红）：
1. `test_futurePlanDoesNotSupersedeCurrent`：当前值被未来计划取代 → 断言当前值仍 active（今天红：decide 按源钟）；
2. `test_expiredActiveDoesNotWin`：已过期仍 active 的旧值凭新源钟胜出 → 断言旧值不参与（今天红）；
3. `test_effectiveMemberLessThanTwoSkipsAccounting`：只剩 1 个有效成员 → 不成账、指标+1（今天红：insertConflict 直接抛）；
4. `test_resolveConflictRejectsNonEffective`：人工选未来计划为 winner → 拒（今天红）；
5. `test_activationYieldsSingleCurrent`：A1 钩子后计划生效时只有单一当前值（今天红：双当前值）；
6. `test_staleParaphraseResolvesToCurrent`：无主体名旧话题 → 当前值命中（今天红：0 召回）；
7. `test_historicalCollectionIsolation`：历史集合不并入 D-22（D-26 off 时 D-22 行为逐位；截断不挤占当前事实）（今天红：无第三集合）；
8. `test_temporalRewriteTenantFailClosed`：缺 tenant → ValueError（今天红：无入口）。

回归守卫（今天即绿，标注不属 R3 先红）：off 逐位=今天；shadow 只记不改锚点；未命中词回退；
跨租户隔离（先断言 A 能命中 A 的旧话题再断言 B 不能）。

绿灯：以上全绿 + A/B 零新增失败（追加：`test_conflict_judge_kinds.py`（detect 分类契约）、
`test_current_fact_visibility.py`、`test_subjectRecallSemantic.py`、
`test_ontologyVectorIndex*.py`、`test_seedAnchorTelemetry.py`、`test_fact_lifecycle.py`、
`test_expiryHasRealTrigger.py`、`test_fact_versions.py`、`test_defaultOffFlagRegistry.py`）。

## 5. 教义对照

R1：缺口 B 在裁决/准入生产点修（读面抑制已删）；缺口 A 在锚点生产点修。R2：未命中词不改行为；
识别错由负语料钉。R3：§4 分"先红/回归守卫"两类。R4：§6 命令模板。R5：§6 命中点表。R6：
`isEffectiveAt`/`historicalFactWhere`/触发集各单点；不复用 `factsBitemporal` 时序语义。R7：
不新造解析器/读路；第三 collection 在同一薄壳内。

## 6. live-verify 与 R5 命中点表

命令模板（临时根、清代理、`.venv` 解释器）：

```
env -u HTTP_PROXY ... NEUROVA_DATA_DIR=E:\tmp-ah11-live NEUROVA_ONTOLOGY_TEMPORAL_CONFLICT_WINDOW=on \
  NEUROVA_ONTOLOGY_TEMPORAL_REWRITE=on .venv/Scripts/python.exe -m uvicorn neurova.api.app:create_app --factory --port 9571
# 播种：当前值+未来计划（同谓词）→ 断言当前值 active；旧话题查询 → 当前值 entry 命中
# 读 /api/v1/knowledge/audit/retrieval-metrics 的 temporal_rewrite 段 + 冲突账本无未来成员
# 复跑 D-27=off 确认回滚只影响新裁决
```

R5 命中点表（文件:行 / 读或写 / 是否改 / 对应测试）：`knowledge_facts.py:1073-1083`（读，不改）；
`:1120-1164`（读，不改）；`:1728-1757`（读，不改）；`:2184`（读，不改）；`:2031-2033`（写路径，
加"<2 跳过"）；`:2134-2150`（人工裁决，加校验）；`:2446-2464`（写，不改）；`:2501-2527`（写，
不改）；`conflict_judge.py:106-203/246-252`（改，加有效过滤）；`temporal_facts.py:86-96/130`
（读，不改，点名限制）；`graph_walk.py:265/337/360`（读，不改）；`ontology_vector_index.py:63-66/
485-507/509+`（改，第三集合生命周期）；`retrieval_metrics.py:52-67/173-231`（加段）；
`defaultOffFlags.py`/`test_defaultOffFlagRegistry.py`（加 D-26）。

## 7. 决策与顺序

| 编号 | 问题 | 选项 |
|---|---|---|
| D11-A1 | 激活收口 | **A（推荐）：准入钩子给当前行补 valid_until=plan.validFrom（含撤销恢复/审计）**；B 独立计划队列；C 激活对账任务；读面抑制已删除（违反 R1） |
| D11-B | 历史来源 | **A（推荐）：同一薄壳第三 historical collection（D-26 门控）**；B 并入共享集合（评审证伪） |
| D11-C | 阈值 | **A（推荐）：stale 子集固定 0.8、按类型下限 0.8、分母仅 stale**；B 仅报读数 |
| D11-D | D-26 默认 | **A（推荐）：shadow**；B off |

K1（约 1 日）：`isEffectiveAt`/`historicalFactWhere` 单点 + 裁决成员过滤（<2 跳过）+
`resolveConflict` 校验 + D-27 + 红绿 1–5。
K2（约 1.5 日）：第三 historical collection 全生命周期 + 时序子步 + D-26 登记 + 红绿 6–8。
K3（约 1 日）：台架 stale 子集与生成器 + live-verify + 文档读数。K1 合并前不动 K2。

## 8. 不照搬清单

不做通用 NLP 时间解析；不改 `currentFactWhere` 默认语义；不建索引类/第二读路（第三集合属同一薄壳）；
不做读面抑制（R1）；不引入批次代际；不立类型权重列；不扩 `_CASE_KINDS`/不做 v5 迁移。
