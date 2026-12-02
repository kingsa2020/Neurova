# reference_ah AH-6-B 立项：事件个体稳定身份（ABox Event）实施方案

> **状态：立项文档（2026-12-03，待评审）。未过评审前不动生产代码。**
> 来源：`docs/04-plans/2026-12-02-reference-ah-ontology-population-retrieval-plan.md` §7 AH-6
> 与 §10.10 D-AH6 = **B（先做稳定身份再落 Event）**（2026-12-03 用户拍板）。
> 该卡被计划标注为**不可逆**（身份规则改动影响全部写入与消解），故单独立项、
> 单独评审、单独分批实施。

---

## 1. 目标与非目标

**目标**：为"文档片段发生了什么"建立稳定、可重建、租户安全的事件身份（ABox Event），
使 `Event / hasParticipant / hasTime` 从 TBox 种子变成可写入、可检索、可重建的实例；
同时给 `knowledge_subjects` 补一个**受控的显式身份入口**（外部键），这是 Event 身份
的前提，也是后续企业源对齐（external_id）的公共底座。

**非目标**：

- 不改既有主体身份口径（`(agent, tenant, normalized_label)` 哈希仍是缺省路径）；
- 不引入抽取 manifest / 批次代际（D-AH8=A 已裁）；
- 不动推导/时效/冲突裁决语义（Event 是普通主体/事实，走同一条 admission 咽喉）；
- 不做全文变幻觉的事件图（事件只在抽取已产出 `contentItems` 的条目上生成）。

## 2. 现状证据（file:line 现场核读）

- **身份无显式键**：`neurova/knowledge/foundation/knowledge_facts.py:619-654`
  `upsertSubject` 的 key 恒为 `sha256(agent|tenant|normalized_label)` 前缀
  `subj_`；唯一性由 `ux_subject_label ON (agent_id, normalized_label)` 保证
  （`:58`）。没有"由调用方声明稳定键"的入口。
- **类型级身份判据只活在一半路径**：`neurova/knowledge/identity/subject_resolver.py:74-109`
  `SubjectResolver.resolve` 支持 `identityKeys/identityValues`（B9 L1），但
  `_asEntity`（`:31-38`）读 `row.get("attributes")`——**`knowledge_subjects` 表
  没有 attributes 列**，故 attributes 类判据（如 `external_id`）在底座行路径上
  恒空；该能力目前只有 `ontology/pipeline.py:415` 的内存路径在用。事件身份若
  依赖 attributes 就是接在一根断头上。
- **咽喉不传身份判据**：`foundation/admission.py:674-686` `_resolveSubject`
  调 `resolver.resolve(label, listSubjects, aliases)`——不传 identityKeys；
  新身份键必须从这里接线，否则只有绕开咽喉的旁路能用（违反"admission 唯一写咽喉"）。
- **Event TBox 已有而实例无**：`ontology/upper_lite.py:40-44`（Event）、
  `:49-53`（hasParticipant/hasTime，domain=Event）；`seedUpperLite`（`:69-72`）
  在 `term_registry.py:211-213` 以缺省租户调用——**非 default 租户没有种子**。
- **事件身份锚已具备**：AH-3 的 `source_span`（chunk 坐标）与 assertion 证据
  （`knowledge_assertions.source_span_json`，v55）已随抽取落库，事件身份可直接
  用 `(entry_id, chunk_index)` 构造，不需要新坐标系统。
- **标题/正文当 label 会漂移**（计划 §7 阻塞点）：主体 key 由归一 label 哈希，
  编辑标题即开新主体——事件不能用文本当身份。

## 3. 设计

### 3.1 显式身份入口（v61）

`knowledge_subjects` 增列 + 部分唯一索引（迁移 v61，只增不减）：

```sql
ALTER TABLE knowledge_subjects ADD COLUMN external_key TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS ux_subject_external
  ON knowledge_subjects(tenant_id, agent_id, external_key)
  WHERE external_key IS NOT NULL;
```

- 存量行 `external_key` 为 NULL，行为逐位不变（缺省身份路径不动）；
- 唯一性按 `(tenant_id, agent_id, external_key)`——**外部键只在租户+agent 域内唯一**，
  同名外部键在两个租户是两个主体（§3.1 租户硬约束）；
- v61 注册进 `foundation/schema.py`（版本号只增不减，与 v60 同一纪律）。

### 3.2 受控入口（单一写点）

`upsertSubject(agentId, label, *, aliases=None, typeTermId=None, tenantId="default",
externalKey=None)`：

1. `externalKey` 为空 → 现有路径逐位不变；
2. 非空先校验：去空白后非空、≤200 字符、字符集 `[A-Za-z0-9:_.-]`；不合法
   **当场 ValueError**（边界错误不吞）；
3. 先按 `(agent, tenant, external_key)` 命中 → 返回既有 `subject_key`（幂等，
   不因 label 再开一行）；
4. 未按外部键命中、但按 `normalized_label` 命中既有行 → **补写** `external_key`
   （`COALESCE(external_key, ?)`，不覆盖既有值）——同一主体两种入口收敛到一行；
5. 都没有 → 开新行（subject_key 仍用哈希法生成，**不改 key 生成规则**——
   不可逆面最小化）。

**admission 接线**：`AdmissionRequest` 增可选 `subjectExternalKey: str = ""`；
`_resolveSubject` 在调 resolver 前先按外部键查一次（有键必用键，不再赌相似度），
无键走现有精确/相似度链。resolver 的 `attributes` 断头不在本卡修（登记为依赖：
后续若要把 `external_id` 做成类型级判据，需另卡给 subjects 行补 attributes 投影）。

### 3.3 事件身份编码（单点函数）

```
external_key = "event:{knowledge_id}#chunk:{chunk_index}"
```

- **可重建**：同一 `(entry, chunk)` 重抽取/重放 → 同一 external_key → 同一
  `subject_key`；标题/正文编辑不漂移（身份不含文本）；
- label 取该 chunk 文本的有界摘要（≤120 字，`eventSubjectLabel(chunkText)` 单点，
  只作展示；身份不依赖它）；
- `type_term_id = "Event"`；抽取链路对每个 `contentItems` 中已产出实体的 chunk
  生成事件主体，参与者/时间作为普通事实写入：
  - `Event hasParticipant <实体 label>`（每个实体一条，confidence 取抽取置信）；
  - `Event hasTime <时间串>`（抽取到明确时间表达才写，缺省不写——不猜）；
- 事实带与 AH-3 同源的 `source_span`（chunk 坐标）与 `medium_ref=entry:<id>`，
  走同一断言证据面。

### 3.4 非 default 租户 TBox 补齐

`seedUpperLite(registry, tenantId)` 在事件抽取分支首次启用时按 `tenantId` 播种
（`term_registry.py` 的缺省租户调用保留）；验收判据含"非 default 租户
Event/hasParticipant/hasTime 三词存在"。

### 3.5 开关与指标

`NEUROVA_ONTOLOGY_EVENT_ABOX=off|shadow|on`（拟登记 **D-24**）：
off＝不生成事件主体/事实（逐位回到今天）；shadow＝生成候选并记账
（`event_abox = {triggers, events, participants, times, dropped_invalid, latency_ms_max}`）
但不准入；on＝准入。默认 **off**（新增写面，先影子测量）。

## 4. 迁移、回滚与不可逆点

- **迁移**：v61 加列+部分唯一索引；存量库重开幂等；旧版本行零漂移。
- **回滚**：开关 off 即停止新事件写入；`external_key` 列与索引只增不删；
  已写入的事件主体/事实是普通行，按既有 tombstone/supersede 面处置。
- **不可逆点**：一旦生产主体开始携带 external_key 且被消费（事件身份、后续
  企业源对齐），**键语义不能收回**——因此本卡要求先 shadow 计量、再翻默认；
  翻默认需 §8 判据（误生成率、重建一致率、延迟）。
- 身份 key 生成规则（哈希公式）不动：本卡的不可逆面被限制在"新增可选列"。

## 5. 红绿灯（实施时逐格实证）

红灯（先写、先红）：

1. `test_externalKeyIsIdempotent`：同 `(entry, chunk)` 重放 → 同 subject_key（改标题/正文不变）；
2. `test_externalKeyConvergesWithLabelEntry`：先 upsertSubject(label) 再带 external_key
   写入 → 不新开主体，补写外部键一行；
3. `test_externalKeyTenantScoped`：两租户同名 external_key → 两个主体，互不命中；
4. `test_externalKeyRejectsInvalidShape`：超长/非法字符/空 → ValueError；
5. `test_admissionUsesExternalKeyBeforeSimilarity`：咽喉带键时不走相似度合并；
6. `test_eventHasParticipantAndTime`：事件事实组随 chunk 抽取生成，带 source_span；
7. `test_eventIdentitySurvivesEdit`：改条目正文重抽取 → 同 chunk 事件身份不变；
8. `test_upperLiteSeededForNonDefaultTenant`；
9. `test_v61MigrationIdempotent`；
10. `test_eventAboxOffShadowOn`：三态读数（shadow 不写、on 写、off 零记录）。

绿灯：以上全绿 + A/B 零新增失败（共享文件：`knowledge_facts.py`、
`admission.py`、`graph_bridge.py`、`foundation_schema.py`、`term_registry.py`、
`retrieval_metrics.py`、`defaultOffFlags.py`）。

扫荡（R5）：`grep -rn "upsertSubject("` 全量消费方确认不传 externalKey 的调用
逐位不变；`grep -rn "identityKeys"` 确认 attributes 断头登记在案不吃掉。

## 6. 租户硬约束对照（计划 §3.1）

| 面 | 判据 |
|---|---|
| 主体行 | `ux_subject_external(tenant_id, agent_id, external_key)`；无 tenant 的行不参与外部键命中 |
| 事件写入 | `AdmissionRequest.tenantId` 必传（咽喉已如此）；跨租户重放 → 两个主体两个事件 |
| 事件检索 | 走既有 `currentFactWhere` + `tenant_sql_where`，不新增读路 |
| 管理面 | 本卡不新增端点；后续事件浏览面（若做）按租户过滤、跨租户 403 |

## 7. 教义对照（R1–R7）

- **R1 根因处修复**：身份没有显式键是生产端缺陷；本卡在 `upsertSubject`（身份生产点）
  与 admission 咽喉接线，不在检索消费端打补丁；
- **R2 诚实形态**：非法外部键当场 ValueError；shadow 只记账不写；
- **R3 先红后绿**：§5 十格；
- **R4 live-verify**：真后端 + 临时根：同一条目重抽取两次 → 事件 subject_key 与
  fact 集合逐值相等；双租户同名 external_key 互不串；`/v1/knowledge/audit/retrieval-metrics`
  的 `event_abox` 读数；
- **R5 全命中点扫荡**：见 §5 两条 grep；
- **R6 单一事实源**：外部键命中/校验在 `upsertSubject` 一处；事件身份编码在
  `eventSubject(...)` 一处；不新造第二套解析器（复用 `SubjectResolver`）；
- **R7 先比后合**：不新增解析器/图谱；Event 事实走既有 admission/走查/证据面。

## 8. 尚未拍板的文档内决策（评审时一并裁定）

| 编号 | 问题 | 选项 |
|---|---|---|
| D6-A | 入口形态 | A（推荐）v61 列 + `upsertSubject(externalKey=)` 参数都要；B 只做参数+内存索引（无持久唯一性，不推荐） |
| D6-B | 事件 label | A（推荐）chunk 文本有界摘要（只作展示）；B 稳定占位（`事件@entry#chunk`，可读性差） |
| D6-C | 参与者/时间落库 | A（推荐）`hasParticipant`/`hasTime` 普通事实（走既有时效/冲突/租户面）；B 事件行 qualifier 字段（新语义面，不推荐） |
| D6-D | 开关默认态 | A（推荐）off，影子计量后按 §8 判据翻；B 直接 shadow |

## 9. 工作量与实施顺序（评审通过后开卡）

| 卡 | 内容 | 预估 |
|---|---|---|
| E1 | v61 迁移 + `upsertSubject(externalKey=)` + admission 接线 + 红绿 1–5 | 约 1 日 |
| E2 | 事件投影（`eventSubject` 单点 + graph_bridge 抽取分支 + 事实组 + 红绿 6–7） | 约 1–1.5 日 |
| E3 | upper-lite 租户补齐 + D-24 开关/指标 + 红绿 8–10 + live-verify | 约 0.5–1 日 |

**准入门**：E1 合并前不得开 E2（身份不可逆面先落地并 shadow 观察）；
翻 D-24 默认态需另立判据卡（shadow 期误生成率/重建一致率报告）。

## 10. 不照搬清单

- 不引入 manifest / generation 语义（D-AH8=A）；
- 不让事件身份依赖标题/正文（编辑漂移）；
- 不新增第二套相似度或解析器（复用 `SubjectResolver`）；
- 不做"事件即条目"的替代存储（事件是普通主体/事实，条目仍是正文唯一副本）；
- 不在本卡修 `attributes` 断头（登记为后续依赖，不顺手扩表）。
