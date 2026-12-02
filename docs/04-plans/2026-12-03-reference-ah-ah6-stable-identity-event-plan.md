# reference_ah AH-6-B 立项：事件个体稳定身份（ABox Event）实施方案

> **状态：立项文档 v2（2026-12-03，经独立评审返工，待评审）。未过评审前不动生产代码。**
> 来源：主计划 §7 AH-6 与 §10.10 D-AH6 = **B（先做稳定身份再落 Event）**（2026-12-03 拍板）。
> 该卡被计划标注为**不可逆**，故单独立项、单独评审。

## 0. 评审回执（v2）

独立评审结论：**需返工**（P0×3 / P1×16 / P2×11，全部附代码证据）。v2 处置：

| 级别 | 处置 |
|---|---|
| P0-1 事件键被自身字符集校验拒（`#` 不在集合） | **已修**：字符集纳入 `#`，并补「事件键可原样回读」用例 |
| P0-2 事件 label 撞 `ux_subject_label_tenant`（同文本 chunk 折叠／事件键挂到实体主体） | **已修**：label 改为 **key 派生**（`事件#<entry_id>#<chunk_index>`），不再用 chunk 文本当 label；第 4 步键冲突显式 ValueError |
| P0-3 多参与者/多时间被冲突判定自动取代 | **已修**：参与者/时间事实带区分性 qualifier（`{"participant": …}` / `{"time": …}`），冲突分组不互斥；补双参与者/双时间 active=2 用例 |
| P1-1 现状证据行号/结论偏差 | **已修**：按当前代码重写 §2（唯一索引是 v23 `ux_subject_label_tenant`；`identityKeys` 生产消解路径**完全未接线**；pipeline.py:415 是回滚恢复） |
| P1-2 合并语义（单列承载不了合并后的多键） | **已修**：本卡 `mergeSubjects` 拒绝合并自带 external_key 的主体（显式 ValueError）；一对多键表登记为后续卡（D6-A 选项 C） |
| P1-3 租户 fail-closed 不成立 | **已修**：事件路径 tenant 必填（空即 ValueError）；§6 表述按代码事实重写（`tenant_sql_where("")` 不过滤、`AdmissionRequest.tenantId` 默认 default） |
| P1-4 Event 类型/TBox 校验无接线 | **已修**：`AdmissionRequest` 增 `subjectTypeTermId`，事件首条事实前必挂 `Event`；非 Event 主体写 `hasParticipant` 拒 |
| P1-5 upper-lite 播种第二 owner | **已修**：并入 `ensureTenantSeeds`（唯一 owner），不另起调用点；`registeredTypes` 租户化登记为 E3 子项 |
| P1-6 只有写没有读 | **已修**：新增最小读面 E2b（按 `entry:<id>` 查事件事实）；并补「事件写入后普通实体查询/AH-5 反向扩展不意外变化」用例 |
| P1-7 内容去重吞事件身份 | **已修**：事件事实 `content` 纳入事件身份（含事件 label），避免 contentKey 折回；补「同内容不同事件 → 两主体两 fact」 |
| P1-8 重抽取 chunk 漂移/旧事实残留 | **已修**：事件身份用 `chunk_index`＋**chunk 文本 sha** 双段（`event:<entry>#chunk:<i>#sha:<8>`），重切前移即换键；重抽取按 `(entry, chunk)` 对账并 retract 消失的参与者/时间（登记为 E2 子项）；「可重建」改为「同文本同位置可重建」 |
| P1-9 label「只作展示」不成立 / confidence 无入参 | **已修**：label 定义为身份 label（key 派生），不存在展示语义；置信由断言 weight 聚合，不承诺包内数值 |
| P1-10 D-24 注册详情缺失 / 名册守卫漏项 | **已修**：§3.5 写明 `homeModule/readoutRef/declaredDefault/note`；A/B 清单加 `test_defaultOffFlagRegistry.py` |
| P1-11 十格漏反例、第 8 格非红 | **已修**：§5 扩为 16 格（含同 label 异键、同键异 label、键冲突、多值、内容折回、chunk 前移、缺租户、迁移快照 v61 同步、经真实抽取路径的 upper-lite 播种） |
| P1-12 回滚不诚实 | **已修**：§4 写明 v61 后旧二进制**打不开库**（`SchemaVersionError`），代码降级不支持，只能新代码或备份重建 |
| P1-13 D6 选项需修正 | **已修**：§8 重写（key 派生 label、qualifier 区分多值、一对多键表选项、shadow 手动步骤） |
| P1-14 外部键校验/命名空间不足 | **已修**：canonical 形式（trim/保留大小写/≤200）、namespace 约定（`event:`/`source:<id>:`）、键冲突显式报错 |
| P1-15 R5 扫荡面过窄 | **已修**：§7 列全表（mergeSubjects/attachAlias/resolveSubjectKey/listSubjects/candidateFactsForConflict/findFactByContentKey/erasure/graph_bridge 类型查找/query_normalization/answerability/reconcile） |
| P1-16 与上游 AH-6 验收不一致 | **已修**：补 TBox/时效/冲突三组用例；「不修 attributes 断头」写成显式偏离 |
| P2×11 | 择要采纳：D-24 字段、§8 判据独立成节、E1 手动 shadow 步骤、v61 callable 迁移、指标去标识、live-verify 用确定性抽取桩、label 空值回退、事件主体计数单列、工作量上调 |

## 1. 目标与非目标

**目标**：为"文档片段发生了什么"建立**稳定、可重建、租户安全**的事件身份（ABox Event），
使 `Event/hasParticipant/hasTime` 从 TBox 种子变成可写入、可检索、可重建的实例；
并给 `knowledge_subjects` 补受控显式身份入口（外部键）作为后续企业源对齐的公共底座。

**非目标**：不改既有主体身份口径（`(agent, tenant, normalized_label)` 哈希仍是缺省路径）；
不引入 manifest/批次代际（D-AH8=A）；不做全文事件图；**不修 `SubjectResolver` 的
attributes 断头**（显式偏离：类型级 attributes 判据仍无生产者，Event 身份不依赖它）；
既有 160 处 `upsertSubject(` 调用的行为逐位不变（A/B 证明）。

## 2. 现状证据（2026-12-03 重核）

- **身份无显式键**：`foundation/knowledge_facts.py:628-663` `upsertSubject`，key 恒为
  `sha256(agent|tenant|normalized_label)`（`:653-655`）。
- **真实唯一索引**：v23 重建为 `ux_subject_label_tenant(agent_id, tenant_id,
  normalized_label)`（`knowledge_facts.py:311-317`）；`:58` 的旧 `ux_subject_label`
  已在 v23 DROP。`knowledge_subjects` 无 attributes 列（`:45-58`）。
- **身份判据断头**：`identity/subject_resolver.py:74-123` 支持 `identityKeys/
  identityValues`，`_asEntity`（`:31-38`）读 `attributes`——表无该列；生产消解路径
  （`admission.py:663-683`、`graph_bridge.py:298`、`reconcile.py:143`）**均不传
  identityKeys**；`ontology/pipeline.py:415` 是回滚恢复路径，不是消解路径。
- **咽喉不传判据**：`admission._resolveSubject`（`:663-683`）调 `resolver.resolve`
  （`:674-678`）不带 identityKeys。
- **Event TBox 已有**：`ontology/upper_lite.py:40-42`（Event）、`:49-53`
  （hasParticipant/hasTime，domain=Event）；`seedUpperLite(registry, tenantId)`
  （`:69-72`）支持租户，但构造期只种 default（`term_registry.py:206-213`）；
  非 default 的种子谓词走 `ensureTenantSeeds`（`admission.py:302-309`），
  **upper-lite 不在其中**。
- **事件锚已具备**：v55 `source_span_json`（`knowledge_facts.py:174-176`）、
  抽取链路已传 `sourceSpan`（`graph_bridge.py:338-350/:379-404`）。
- **冲突链会取代多值**：`conflict_judge.py:44-79` 按（主体,谓词,qualifier 组）以
  distinct object_term 判 value 冲突；`:147-203` 选 most_recent；
  `:231-252` `_applySupersede` 取代其余 active。→ 多参与者/多时间必须靠 qualifier 分组。
- **内容去重先于身份**：`admission.py:342-347` 先按 `(agent, tenant, content_key)`
  查重；`findFactByContentKey`（`knowledge_facts.py:1763-1778`）。→ 事件 content
  必须含事件身份。
- **lineage 要求断言**：`productionAdmissionGate` 接通 lineage（`admission.py:722`），
  admit 在 assertions 为空时拒写（`:317-323`）。→ 事件事实必须带断言。
- **`AdmissionRequest` 字段**：`admission.py:82-120`（无 `subjectType/
  subjectExternalKey/confidence`；`tenantId` 默认 `"default"`）。

## 3. 设计

### 3.1 显式身份入口（v61）

```sql
ALTER TABLE knowledge_subjects ADD COLUMN external_key TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS ux_subject_external
  ON knowledge_subjects(tenant_id, agent_id, external_key)
  WHERE external_key IS NOT NULL;
```

- 存量行 NULL，缺省身份路径逐位不变；唯一性按 `(tenant, agent, key)`（同键两租户是两个主体）；
- v61 写成 **callable 迁移**（先 `PRAGMA table_info` 判列存在再 ALTER），保证
  `apply_domain_steps` 重放安全；注册进 `foundation/foundation_schema.py`。

### 3.2 受控入口（单一写点）

`upsertSubject(agentId, label, *, aliases=None, typeTermId=None, tenantId="default",
externalKey=None)`：

1. `externalKey` 为空 → 现有路径逐位不变（160 处调用零行为变化）；
2. 非空校验：**tenant 必填（空/缺失 ValueError，不落 default）**；trim 后非空、
   ≤200 字符、字符集 `[A-Za-z0-9:_.@#-]`（含 `#`，事件键需要）、保留大小写；
   namespace 约定 `event:` / `source:<source_id>:`（不同 namespace 不互撞）；
3. 先按 `(agent, tenant, external_key)` 命中 → 返回既有 subject_key（幂等，不重开行）；
4. 按 `normalized_label` 命中既有行时：
   - 该行 `external_key` 为空 → 补写（`COALESCE`）；
   - 该行已有**不同**非空键 → **ValueError**（键冲突显式报错，不静默丢弃声明）；
   - 该行类型与本次声明类型不一致 → ValueError；
5. 都没有 → 开新行，subject_key 仍用哈希法（不改 key 生成规则）。

**admission 接线**：`AdmissionRequest` 增 `subjectExternalKey: str = ""` 与
`subjectTypeTermId: str = ""`；`_resolveSubject` 先按外部键查（有键必用键、不走相似度），
无键走现有链；类型在主体创建/命中时经 `assignSubjectType` 的受控路径挂上（不绕咽喉）。
**合并**：`mergeSubjects` 对任一自带 `external_key` 的主体显式拒绝（一对多键表另立卡）。

### 3.3 事件身份编码（单点函数）

```
external_key = "event:{knowledge_id}#chunk:{chunk_index}#sha:{chunk_sha8}"
```

- **同文本同位置可重建**（重抽取同内容 → 同键）；编辑导致重切/前移 → `sha` 段变化
  → 新键（旧键由重抽取对账 retract，见下）；不宣称"编辑不漂移"，漂移即换事件；
- **label 由 key 派生**：`事件#<knowledge_id>#<chunk_index>#<sha8>`——保证同租户内
  唯一（不撞 `ux_subject_label_tenant`），不把 chunk 文本当身份/展示字段；
- `type_term_id="Event"`：事件主体创建时即挂类型（`subjectTypeTermId`），
  **先挂类型后写事实**——`hasParticipant domain=Event` 校验才能生效；
- 事实组（均带断言 `mediumRef=entry:<id>` + `sourceSpan` chunk 坐标）：
  - `hasParticipant <实体 label>`，qualifier `{"participant": <实体 label>}`；
  - `hasTime <时间串>`，qualifier `{"time": <ISO 时间>}`（只写可解析绝对时间）；
  - `content` 纳入事件身份（如 `"<事件 label> hasParticipant <实体>"`），
    避免 contentKey 折回其他事件的同文 statement；
- 重抽取对账：按 `(entry, chunk)` 集合差 retract 已消失的参与者/时间事实
  （登记入口 `retractFact` 既有面），孤儿事件主体保留（可由后续清理卡处理，写明遗留）。

### 3.4 非 default 租户 TBox 补齐（唯一 owner）

upper-lite 播种**并入 `ensureTenantSeeds`**（`validation.ensureSeedPredicates` 之后
追加 `seedUpperLite(registry, tenantId)`），事件路径不再另起播种调用；
`graph_bridge.registeredTypes/_registeredTypeIds` 的租户参数化作为 E3 子项
（读本租户术语，否则非 default 契约判断仍读 default）。补「非 default 租户经真实
抽取路径后 Event/hasParticipant/hasTime 存在」用例（直接调 `seedUpperLite` 在旧代码
已能绿，不能当红灯）。

### 3.5 开关与指标

`NEUROVA_ONTOLOGY_EVENT_ABOX=off|shadow|on`，登记 **D-24**：
`homeModule="neurova.knowledge.graph_bridge"`、`readoutRef="eventAboxMode"`、
`declaredDefault="off"`、note 三态说明；同步 `test_defaultOffFlagRegistry.py`
的 `TICKET_FLAG_IDS`（+D-24，名册守卫）。
off＝不生成；shadow＝生成候选并记 `event_abox={triggers, events, participants, times,
dropped_invalid, retracted, latency_ms_max}`（进程级去标识聚合）但不准入；on＝准入。
E1 合并后手动置 shadow 观察（写进 E1 验收步骤），再按 §8 判据议翻默认。

## 4. 迁移、回滚与不可逆点

- v61 只加列+部分唯一索引；存量库重开幂等（callable 迁移）。
- **代码降级不支持**：库被推到 v61 后旧二进制 `user_version` 高于注册上限 →
  `SchemaVersionError` 拒绝打开（`core/db_migration.py` 防降级）。回退只能：新代码 +
  开关 off，或备份重建（写明停写窗口）。
- **不可逆点**：external_key 一旦在生产写入并被消费，键语义不可收回；先 shadow 计量、
  再翻默认；翻默认需 §8 判据报告（误生成率、同键冲突率、重建一致率、延迟）。

## 5. 红绿灯（16 格，先红后绿）

1. `test_eventKeySurvivesValidationAndReadsBack`：事件键通过 §3.2 校验并原样回读（P0-1）；
2. `test_eventLabelIsKeyDerivedUnique`：同文本两 chunk 两事件不折叠；事件 label 不撞实体 label（P0-2）；
3. `test_externalKeyConflictRaises`：同 label 已有不同键 / 同键不同 label → ValueError（P1-14）；
4. `test_externalKeyIsIdempotent`：同 `(entry, chunk, sha)` 重放 → 同 subject_key；
5. `test_externalKeyTenantScopedAndFailClosed`：两租户同键两主体；缺 tenant → ValueError（P1-3）；
6. `test_externalKeyConvergesWithLabelEntry`：label 先建、后带键 → 补写一行，不新开；
7. `test_admissionUsesExternalKeyBeforeSimilarity`：咽喉带键不走相似度合并；
8. `test_eventParticipantsAreMultiValued`：一个事件两个参与者 → active=2（P0-3）；
9. `test_eventTimesAreMultiValued`：两个时间 → active=2；
10. `test_eventTypeGate`：非 Event 主体写 hasParticipant 拒；Event 主体通过（P1-4）；
11. `test_eventFactsCarryAssertionsAndSpan`：事件事实带断言/entry 锚/span；
12. `test_contentDedupeDoesNotFoldEvents`：同文不同事件 → 两主体两 fact（P1-7）；
13. `test_chunkShiftCreatesNewEventAndRetractsOld`：编辑前移/减少 chunk → 新键、旧参与者 retract（P1-8）；
14. `test_upperLiteSeededForNonDefaultTenantViaExtraction`：经真实抽取装配点（P1-5）；
15. `test_v61MigrationIdempotentAndSnapshotSynced`：v61 幂等 + `test_fact_store_foundation`
    的 `user_version` 快照 60→61 同步（A/B 清单必含该文件）；
16. `test_eventAboxOffShadowOn`：三态读数（off 零写、shadow 只记、on 写）；并断言
    「事件写入后普通实体查询/AH-5 反向扩展」不意外变化（P1-6）。

绿灯：以上全绿 + A/B 零新增失败（共享文件：`knowledge_facts.py`、`admission.py`、
`graph_bridge.py`、`foundation_schema.py`、`term_registry.py`、`retrieval_metrics.py`、
`defaultOffFlags.py`、`test_defaultOffFlagRegistry.py`、`test_fact_store_foundation.py`）。

R5 全表（每项写「改/登记遗留/不适用」）：`upsertSubject(`、`mergeSubjects`、
`attachAlias`、`resolveSubjectKey/_followMerge`、`listSubjects`、
`candidateFactsForConflict`、`findFactByContentKey`、`erasure`、
`graph_bridge.registeredTypes/_registeredTypeIds`、`query_normalization`、
`answerability`、`reconcile._predictSubjects`。

## 6. 租户硬约束对照（计划 §3.1，按代码事实）

| 面 | 判据 / 事实 |
|---|---|
| 外部键唯一性 | `ux_subject_external(tenant_id, agent_id, external_key)`；跨租户同键两主体 |
| 主体行租户 | `tenant_id NOT NULL DEFAULT 'default'`（v23）；**无"无租户行"**——事件路径靠入参校验 fail-closed，不靠行状态 |
| 事件路径 | `AdmissionRequest.tenantId` 默认 `"default"`（代码事实）；事件路径必须显式传租户，空即 ValueError，**不落 default** |
| 读路 | 走既有 `currentFactWhere`+`tenant_sql_where`；`tenant_sql_where("")` 不过滤——事件读面必须在入口先拒空租户 |
| 测试 | 每格含跨租户用例；live-verify 双租户互不串 |

## 7. 教义对照（R1–R7）

R1 身份键在 `upsertSubject`（身份生产点）与 admission 咽喉接线，不在消费端补判空；
R2 键冲突/非法键/缺租户一律显式 ValueError；R3 §5 十六格先红后绿；R4 真后端 +
临时根：确定性抽取桩下同文本重抽取键相等、双租户不串、`event_abox` 读数；
R5 §5 全表；R6 外部键命中/校验单点、事件编码单点、播种并入 `ensureTenantSeeds`；
R7 复用既有 `SubjectResolver`/admission/断言证据面，不新造解析器。

## 8. 尚未拍板的文档内决策（评审时裁定）

| 编号 | 问题 | 选项 |
|---|---|---|
| D6-A | 键承载形态 | A（推荐）单列 v61；合并场景显式拒（一对多键表另立卡）；B 直接建一对多键表（改动大）；C 只做 `upsertSubject(subjectKey=)` 参数（无持久唯一性，不推荐） |
| D6-B | 事件 label | A（推荐）key 派生（`事件#<entry>#<i>#<sha8>`，唯一、无展示语义）；B chunk 文本摘要（撞唯一索引，不可行） |
| D6-C | 多参与者/时间 | A（推荐）事实带区分性 qualifier（`participant`/`time`）；B 谓词级 `multi_valued` 豁免（R6 扩展，另卡）；C 事件行 qualifier 字段（新语义面，不推荐） |
| D6-D | 开关默认态 | A（推荐）off + E1 后手动 shadow 观察步骤；B 直接 shadow |
| D6-E | 重抽取残留清理 | A（推荐）E2 内对账 retract；B 拆独立清理卡（首版不清理，风险登记） |

## 9. 工作量与实施顺序（评审通过后开卡）

| 卡 | 内容 | 预估 |
|---|---|---|
| E1 | v61 callable 迁移 + `upsertSubject(externalKey=)` + admission 接线（含 subjectTypeTermId）+ 红绿 1–7 | 约 1.5 日 |
| E2 | 事件投影（编码/qualifier/断言/content 身份）+ 重抽取对账 + 红绿 8–13 | 约 2 日 |
| E2b | 最小读面（按 `entry:<id>` 查事件事实） | 约 0.5 日 |
| E3 | upper-lite 并入 ensureTenantSeeds + registeredTypes 租户化 + D-24/指标 + 红绿 14–16 + live-verify | 约 1 日 |

准入门：E1 合并前不得开 E2；E1 后手动 shadow 观察；翻 D-24 默认态另立判据卡。

## 10. 不照搬清单

不引入 manifest/generation；事件身份不依赖文本；不新增第二套相似度/解析器；
事件是普通主体/事实（库仍是唯一真相）；不修 attributes 断头（登记为后续依赖）；
不做"事件即条目"替代存储。
