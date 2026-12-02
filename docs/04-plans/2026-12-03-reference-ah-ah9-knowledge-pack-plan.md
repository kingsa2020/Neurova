# reference_ah AH-9-B 立项：租户安全知识包（术语+事实+向量清单+校验和）实施方案

> **状态：立项文档 v2（2026-12-03，经独立评审返工，待评审）。未过评审前不动生产代码。**
> 来源：主计划 §7 AH-9 与 §10.10 D-AH9 = **B（扩 domain pack 为知识包）**（2026-12-03 拍板）。

## 0. 评审回执（v2）

独立评审结论：**需返工**（P0×3 / P1×13 / P2×11，全部附代码证据）。v2 处置：

| 级别 | 处置 |
|---|---|
| P0-1「同三元组不同内容 → 冲突判官」不成立（upsertFact 命中即返回、不更新 content；冲突只在同组多 object 时成账） | **已修**：改语义——导入**预检**同三元组异内容并**逐条拒收**计入回执 `content_conflicts`；并在主计划 §14.4 登记根因卡（admission/upsertFact 对该情形的显式语义，另批），导入器不得先查后跳过作兜底 |
| P0-2 AdmissionRequest 缺 subjectType/subjectExternalKey/confidence/sourceSpan，且 lineage 接通后缺 assertions 拒写 | **已修**：包格式删除 confidence；主体类型/外部键改为**依赖 AH-6-B 的 admission 契约扩展**（准入门声明）；导入必须合成断言（`mediumRef=pack:<packId>@<packVersion>`）；禁止私有 `assignSubjectType` 补写 |
| P0-3 qualifier 自由 JSON 可伪造 `derived_by`/`shared_from` | **已修**：闭集校验按谓词 qualifierSchema 白名单；`derived_by` 包内出现即拒；`shared_from` 仅导入 remap 分支写入，包内出现即拒或覆盖并记审计 |
| P1-1 现状证据行号/结论偏差 | **已修**：§2 按当前代码重写（pack 实含 license/upstream/version；upsertSubject :628-663；唯一索引 v23 :311-317；AdmissionRequest 实际字段） |
| P1-2 不可变锁定是进程内、按 packId、无清除入口、integrity 端点恒 unverified | **已修**：持久登记落点二选一（D9-G）：复用 `ontology_artifacts`（注意全局 sha256 主键、tenant 不更新）或新表 **v62**；`verifyPackIntegrity` 传参修复登记为依赖项 |
| P1-3 校验和只覆盖段、记录摘要 16 位、formatVersion 兼容自相矛盾 | **已修**：整包+段摘要统一全 256-bit（`artifact_store` 的 sha256 口径）；inventory 纳入整包摘要；给出读写兼容矩阵 + v1 golden pack 用例 |
| P1-4 导出丢历史/源钟/主体段 | **已修**：包定位为**当前快照**（明确排除过期/未来/superseded/墓碑/冲突账）；新增 `subjects` 段；补 `sourceCreatedAt/sourceModifiedAt/relationKind/recordKind`；有效窗口字段只导出当前行 |
| P1-5 type/aliases 丢失、相似度静默合并 | **已修**：`subjects` 段显式声明 label/aliases/type/externalKey；导入策略三档：外部键优先 → 精确 label → **相似度合并需显式开关**（默认关，合并计数入回执） |
| P1-6 confidence/证据/源钟漂移 | **已修**：confidence 由断言重算（不承诺相等，回执分栏）；源钟进包（AdmissionRequest 已支持） |
| P1-7 导入触发推导未裁定 | **已修**：D9-F 决策——默认导入期间**禁用推导**（gate 装配开关），回执不可有 derivedAdded；允许重算作为备选 |
| P1-8 事务/中断边界未定义 | **已修**：D9-E——默认 `admitBatch`（单事务+每条 SAVEPOINT，单条失败记 findings 继续）；整包 all-or-nothing 作为备选；补中断重导可复现用例 |
| P1-9 shared_from 形状不符/审计落点空缺 | **已修**：统一字符串 `qualifier["shared_from"] = manifest.tenantId`（与企业共享投影一致）；审计落点写死：`security.audit_logger.log_audit` + `knowledge_activities` 双留痕；去重命中行不补血缘（写明边界） |
| P1-10 R5 扫荡不穷尽 | **已修**：§7 全表（`upsertFact(`/`writeTriple(`/`admitBatch(`/`ingestBatch(`/`seedMissing(`）+ AST 守卫禁导入模块直调 store |
| P1-11 R6 缺先比后合 | **已修**：§9 新增与 JSON-LD/OWL 导出、RDF 导入、企业共享投影、narratives 迁移的比对与取长补短结论 |
| P1-12 九格红绿灯不可证伪/漏反例 | **已修**：§7 扩为 15 格（逐值相等域、顺序、过期/未来、category、键冲突、中断、20MB 边界、置信不漂移、术语冲突、type/aliases、跨租户导出审计、同租户他 agent 导出） |
| P1-13 安全面：任意服务器路径/同租户他 agent 导出/无请求体上限 | **已修**：导出只回下载流或固定目录；导出/导入 admin 或强制本 agent；Content-Length 硬拒 + maxTerms/maxFacts 与 20000 行预算对齐 |
| P2×11 | 择要采纳：`manifest`→`inventory` 改名、字段闭合白名单、向量清单口径、索引触发二选一、D9 补 E~H、D-25 注册字段、指标去标识、备份声明修正、AH-6 依赖准入门、端点/live-verify 模板、质量面校验登记 |

## 1. 目标与非目标

**目标**：把"只装结构"的领域包扩成**租户安全的知识包**（术语+事实+向量清单+校验和），
支持企业源迁移/多实例复制；导出按登录租户、导入目标租户显式声明、幂等、全程经
admission 咽喉写入。

**非目标**：不做全库备份/恢复（既有 backup 面**不覆盖** knowledge SQLite——
`backup_api.py` 明确 data/ 运行态库不入包，全库热备另行立项）；不搬内部键
（subject_key/fact_id 是库内哈希/随机键）；不带代码/可执行内容；不改冲突裁决/时效语义
（导入行走既有 admission；「同三元组异内容」的根因卡另批，见 §0）；只做 B，不做
Studio 概览快照（C 未拍板）。

## 2. 现状证据（2026-12-03 重核）

- `ontology/domain_pack.py:32-34`：现有 pack 为 JSON，顶层含 `packId/namespace/
  basedOn/note/terms` **及 `license/upstream/version`**（`standard_pack.json` 实际 8 键）；
  `importDomainPack`（`:55-69`）用 `seedMissing` 幂等；`packBytes/packChecksum`
  （`:72-84`）；`packAttribution`（`:87-100`）；`verifyPackIntegrity`（`:103-117`）。
- `_importChecksums` 是**进程内** dict（`:51-52`），键只有 packId、无租户维度、无清除入口；
  integrity 端点未传 registeredChecksum（`api/endpoints/knowledge_ontology.py:279-291`）
  → 恒回 `unverified`。
- 持久工件面：`ontology/artifacts`（`artifact_store.py:23,44-103`，主键全局 sha256，
  命中已有行不更新 tenant）；现有 domain pack 端点导入后 `putArtifact`
  （`knowledge_ontology.py:320-326`）。
- 主体身份：`foundation/knowledge_facts.py:628-663`（哈希法）；唯一索引 v23
  `ux_subject_label_tenant(agent_id, tenant_id, normalized_label)`（`:311-317`）。
- 事实行字段：`qualifier_json/valid_from/valid_until/category/content_key`
  （`_SCHEMA` `:60-92`，v20 `:283-301`，v24 `:321-326`）；v36 源钟列。
- `upsertFact`（`:950-1020`）：contentKey 去重（跨三元组，内容口径）；三元组命中
  **不更新 content**、只补 content_key/category/窗口/source clock。
- 冲突判官（`conflict_judge.py:44-79/147-203/231-252`）：同（主体,谓词,qualifier 组）
  多 object_term 才成账；`derived_by` 非空被排除（`:46-50, 257`）。
- `AdmissionRequest`（`admission.py:82-120`）：有 `tenantId/category/qualifier/aliases/
  assertions/validFrom/validUntil/sourceCreatedAt/sourceModifiedAt/activity*`；
  **无** `subjectType/subjectExternalKey/confidence/sourceSpan`；lineage 接通时
  assertions 为空拒写（`:317-323`）。
- `productionAdmissionGate`（`:686-727`）装配 resolver/conflict/lineage/credibility/
  ontology/forward chaining/function engine；`admit` 每条插入后 `_derive` 点火
  （`:427,534-559`）；`admitBatch` 单事务+每条 SAVEPOINT、单条失败不拖批（`:442-479`）。
- `searchableFacts` 只回当前窗口 active、默认排除 narrative（`:1728-1757,1073-1083`）；
  `listSubjects` 默认排除 merged（`:748-757`）；`mergeSubjects` 不合并别名/类型
  （`:710-735`）。
- `SubjectResolver` 相似度 ≥0.92 自动合并（`identity/subject_resolver.py:17-20,105-115`）；
  `_resolveSubject` 命中既有 key 时不再补别名（`admission.py:663-683`）。
- 企业共享投影血缘：`qualifier["shared_from"] = originTenant`（**字符串**，
  `enterprise/registry.py:372-373`；测试 `test_enterpriseShareTenants.py:126`）。
- 既有迁移/导出族：JSON-LD/OWL/GraphML/GEXF/Cypher/CSV（`ontology/export/`）；
  RDF 导入 5MB/10000 三元组上限+DOCTYPE 拒收（`rdf_import.py:20-22,65-88`）；
  企业同步/共享投影管线（`enterprise/registry.py:322-409`）；
  narratives JSON 迁移（`narratives.py:135/190/260`）。
- 版本域现到 v60（`foundation_schema.py:228-231`）；本卡若新增登记表占 **v62**
  （v61 已被 AH-6-B 计划占用）。
- `foundation/credibility.py:36-65`：confidence 由断言聚合（1 条 0.45 / 2 条 0.60 /
  ≥4 条 0.80），`evidence_state` 随之变化。

## 3. 包格式（版本化、闭集、内容寻址）

### 3.1 文件与段

单 JSON（`.json`，导入前按 `Content-Length` 硬拒 >20MB；另设 `maxTerms=5000`、
`maxFacts=20000` 与 AH-4b 行预算对齐），顶层闭集：

```json
{
  "format": "neurova-knowledge-pack", "formatVersion": 1,
  "packId": "acme.kb", "packVersion": "2026.12.1",
  "license": "…", "upstream": "…", "createdAt": "…",
  "inventory": {
    "tenantId": "<导出租户>", "agentId": "<导出 agent>",
    "sections": {"terms": {"sha256": "…", "count": 12},
                 "subjects": {"sha256": "…", "count": 30},
                 "facts": {"sha256": "…", "count": 345}},
    "digest": "<整包 256-bit（覆盖 inventory 之外全部段+格式头）>",
    "vectorManifest": {"engine": "<模型身份>", "note": "只作诊断，不校验"}
  },
  "terms": [ /* 与 domain pack terms 同构的完整闭集字段 */ ],
  "subjects": [
    {"label": "…", "aliases": ["…"], "type": "…",
     "externalKey": "…（可选，依赖 AH-6-B v61）"}
  ],
  "facts": [
    {"subjectLabel": "…", "predicate": "…", "object": "…", "content": "…",
     "qualifier": {}, "validFrom": null, "validUntil": null,
     "category": "…", "relationKind": "literal", "recordKind": "triple",
     "sourceCreatedAt": null, "sourceModifiedAt": null,
     "sourceSpan": {"start": 0, "end": 10}（可选）}
  ]
}
```

- **字段闭合白名单**：每段只接受上列字段；`confidence` 不入包（导入后由断言重算）；
  计数只保留 `sections.*.count`（不另设 termCount/factCount）。
- **摘要口径**：整包/各段均为全 256-bit 规范化 JSON 摘要（复用 `artifact_store`
  的 sha256 口径，不新造第二套；`recordsDigest[:16]` 只适用于缓存指纹，不用于安全校验）。
- **兼容矩阵**：旧读端遇 `formatVersion` 高于自身 → 显式拒绝（`formatVersionUnsupported`）；
  新读端对旧 `formatVersion` 必须可读（v1 golden pack 用例钉住）；`formatVersion`
  只增字段、不改既有字段语义。
- `inventory` 取代"manifest"一词（避免与 D-AH8=A 不引入的批次代际 manifest 混淆）。

### 3.2 不可变登记（持久）

同 `(packId, packVersion)` 内容漂移 → 导入拒绝。登记落点 D9-G 二选一：
**A（推荐）** 复用 `ontology_artifacts`（`source_ref = "knowledge-pack:{tenant}:{packId}:{packVersion}"`；
注意其主键是全局 sha256、命中已有行不更新 tenant——命中但 tenant 不同按"同内容多租户
共享"处理并在回执注明）；**B** 新表 `knowledge_pack_registry`（v62，含 tenant 列，
读写走租户过滤）。无论哪种，`verifyPackIntegrity` 端点须传入登记值修复"恒 unverified"
（登记为 P2 依赖项）。

## 4. 导出（按登录租户，只读）

- 租户从请求身份取；agent：普通用户强制本 agent，admin 可显式指定；
- **快照定位**：只导出当前窗口 active、未 superseded、未 merged 的行；过期/未来/
  墓碑/冲突账**不导出**（非目标写明）——`validFrom/validUntil` 仅出现在当前行上；
- `subjects` 段显式声明主体（含 aliases/type/externalKey）；merged 主体不导出
  （其别名/类型丢失为已知边界，写入文档）；
- 事实投影：subjectLabel/predicate/object/content/qualifier/validity/category/
  relationKind/recordKind/source clocks/sourceSpan；内部键不出现；
- 输出：REST 只返回下载流（`application/json`）或写固定受控导出目录；
  **不接受调用方指定服务器绝对路径**；
- 输出前自校验（inventory 段摘要 vs 实际段），失败即 500 不落盘。

## 5. 导入（目标租户显式声明，经 admission 咽喉）

1. **闭集校验**：format/formatVersion 白名单、字段白名单、结构/类型、大小与条数上限；
2. **摘要核对**：整包与各段摘要不符 → 拒收 `checksum_mismatch`（点名段）；
3. **保留键防线**：`qualifier` 按谓词 `qualifierSchema`（v32）白名单校验；
   `derived_by` 出现即拒；`shared_from` 只允许在 remap 分支由导入器写入，包内出现即拒；
4. **租户判定**：`inventory.tenantId` ≠ `targetTenantId` → 默认拒收 `tenant_mismatch`；
   仅 admin 显式映射（精确 `sourceTenant→targetTenant` 白名单，D9-C）+ 审计才允许，
   导入行写 `qualifier["shared_from"] = inventory.tenantId`（字符串，与企业共享同形）；
   审计双留痕：`security.audit_logger.log_audit` + `knowledge_activities`；
5. **预检（P0-1 的诚实语义）**：对每条事实先查目标库同三元组：
   - 同三元组同内容 → 计入 `facts_deduped`（不写）；
   - 同三元组**不同内容** → **拒收该条**计入 `content_conflicts`（回执列出），
     不静默覆盖、不指望冲突判官（其不成账）；根因语义修复另立卡（主计划 §14.4 登记）；
6. **写入**：`subjects` 段先经 `upsertSubject(externalKey=...)`（依赖 AH-6-B 接线；
   未落地前 externalKey 字段忽略并在回执注明）；事实逐条构造 `AdmissionRequest`
   （**含断言**：`mediumRef="pack:<packId>@<packVersion>"`、`statementText`、
   可选 `sourceSpan`；`tenantId=targetTenantId`；源钟透传）经 `admitBatch` 写入；
   **导入期间禁用推导**（D9-F 默认：gate 装配不开 rule/function engine 或 activityKind
   白名单），回执不含 derivedAdded；
7. **主体类型**：依赖 AH-6-B 的 `subjectTypeTermId` 契约；未落地前不导入 type
   （回执 `types_skipped`），**禁止**调私有 `assignSubjectType` 补写；
8. **原子性（D9-E 默认）**：`admitBatch`（单事务、每条 SAVEPOINT、单条失败记 findings
   继续）；中断重导可复现（幂等口径按可移植字段）；
9. **导入后**：`dropScope(targetTenant, targetAgent)` 并记指标（明确二选一，不做
   "懒增量自动"表述）；术语经 `seedMissing`（同 termId 不同定义 → `terms_conflicts` 计数）；
10. 回执：`{termsAdded, termsConflicts, subjectsAdded, factsAdded, factsDeduped,
    contentConflicts, conflicts, remapped, typesSkipped, checksumOk}`。

## 6. 开关、指标与回滚

`NEUROVA_ONTOLOGY_KNOWLEDGE_PACK=off|export|full`，登记 **D-25**：
`homeModule="neurova.knowledge.ontology.domain_pack"`、`readoutRef="knowledgePackMode"`、
`declaredDefault="off"`；同步 `test_defaultOffFlagRegistry.py` 的 `TICKET_FLAG_IDS`。
off＝导出/导入均拒绝（诚实 4xx）；export＝只读导出；full＝导入开闸（admin 门+审计）。
指标 `knowledge_pack={exports, imports, facts_added, facts_deduped, content_conflicts,
checksum_failures, tenant_remaps, bytes_in_max}`——进程级**去标识聚合**，不含包名/
主体/事实文本；不按租户分桶（排障靠审计行）。
回滚：开关回 off 即停用；已导入行是普通事实行，按既有面处置；无 schema 迁移
（登记落点若选 v62 表，则表只增不删）。

## 7. 红绿灯（15 格，先红后绿）

1. `test_roundtripPreservesPortableFields`：导出→导入同库 → 可移植字段逐值相等 +
   terms/subjects/facts 零新增 + 断言/置信不漂移；
2. `test_packDigestCoversInventory`：篡改 inventory 元数据 → 整包摘要拒收；
3. `test_checksumTamperRejected`：篡改 facts 段一个字符 → 点名段拒收；
4. `test_tenantMismatchFailsClosed`：包 tenant X、目标 Y、非管理员 → `tenant_mismatch`；
5. `test_tenantRemapRequiresAdminAndAudit`：admin 精确映射 → 成功 + `shared_from`
   为**字符串** + 双审计落点各有行；
6. `test_importGoesThroughAdmission`：AST 守卫（导入模块禁 `store.upsertFact`/
   `writeTriple`/直 INSERT）+ 导入行带断言（`pack:` mediumRef）；
7. `test_tripleSameContentDifferentPayloadRejected`：同三元组异内容 → 拒收计入
   `content_conflicts`（P0-1）；
8. `test_reservedQualifierKeysRejected`：包内 `derived_by`/`shared_from` → 拒收（P0-3）；
9. `test_formatVersionMatrix`：v1 golden pack 在新读端可导；高版本包显式拒绝；
10. `test_importOrderIndependence`：facts 顺序打乱 → 结果计数一致；
11. `test_expiredAndFutureNotExported`：过期/未来行不出现在包中（快照定位）；
12. `test_keyConflictAndTypePreservation`：externalKey 与本地既有主体冲突 → 显式报错；
    type/aliases 经 subjects 段保留（AH-6-B 落地后）；未落地 → `types_skipped`；
13. `test_interruptAndReimportReproducible`：第 N 条坏行后重导 → 计数可复现；
14. `test_sizeAndCountLimits`：Content-Length 超限 / 条数超限 → 硬拒；20MB 边界；
15. `test_switchGateOffExportFull`：三态读数 + 导出 admin/本 agent 限制 + 跨租户导出审计行。

绿灯：以上全绿 + A/B 零新增失败（共享文件：`domain_pack.py` 或新模块、`admission.py`
装配、管理端点、`retrieval_metrics.py`、`defaultOffFlags.py`、
`test_defaultOffFlagRegistry.py`）。

R5 全表：`INSERT INTO knowledge_facts`（仅 `knowledge_facts.py:1003` 一处）、
`upsertFact(`（`admission.py:400` 正路；`ontology/graph_backend.py:154-162`
`writeTriple` 直写）、`admitBatch(`（`admission.py:442`）、
`ingestBatch(`（`enterprise/registry.py:322-397`）、`seedMissing(`
（`term_registry.py:545`）；导入模块 AST 守卫禁直调 store/图后端。

## 8. 租户硬约束对照（计划 §3.1）

| 面 | 判据 |
|---|---|
| 导出 | 租户从请求身份取；普通用户强制本 agent；跨租户导出 admin+审计 |
| 导入 | 目标租户显式声明且默认等于包 tenant；跨租户仅 admin 精确映射+双审计+`shared_from` 字符串血缘 |
| 读写 | 全部经 `tenant_sql_where`/admission 咽喉；不新增绕过租户过滤的读路 |
| 登记 | 持久登记按 (tenant, packId, packVersion) 或内容寻址；不提供全局跨租户列表 |
| 测试 | 每格含跨租户用例；live-verify 双租户互不串 |

## 9. 教义对照（R1–R7）与既有面比对（先比后合）

- R1：租户/身份/冲突正确性依赖咽喉；导入在咽喉接线，不在导入器补判空；
- R2：校验失败显式点名（段/字段/条），不降级不吞；同三元组异内容拒收不静默；
- R3：§7 十五格；R4：真后端+临时根 roundtrip/双租户/篡改/开关三态；
- R5：§7 全表 + AST 守卫；R6：摘要/租户/身份复用既有单点；
- R7 先比后合（**新增**）：与既有四族比对——①`ontology/export/`（JSON-LD 已导 facts
  但用内部 subject_key，不可移植；本卡复用其导出编排思路，不另造图遍历）；
  ②`ontology/rdf_import.py`（管理员导入面，已有大小/上限/DOCTYPE 防线：**复用其
  请求边界与门禁形态**，包格式不同不合并）；③企业同步/共享投影（`enterprise/
  registry.py` 已是"源行→AdmissionRequest→admitBatch"的迁移管线且带 `shared_from`：
  **复用其断言构造与血缘形状**）；④`narratives.py` 的 JSON 迁移（复用其幂等/计数
  形态）。结论：知识包是**文件格式+导入编排**，不新建事实存储、不新建第二套摘要。

## 10. 尚未拍板的文档内决策（评审时裁定）

| 编号 | 问题 | 选项 |
|---|---|---|
| D9-A | 包载体 | A（推荐）单 JSON；B zip/tar（复杂化，不推荐） |
| D9-B | 向量清单 | A（推荐）只装 engine 诊断信息，导入统一**本地重建+记指标**（不拒收）；B 装原始向量（不可行） |
| D9-C | 跨租户导入 | A（推荐）精确映射白名单（sourceTenant→targetTenant）+ 审计引用；B 包 tenant 覆盖（不可接受） |
| D9-D | 开关默认态 | A（推荐）off |
| D9-E | 导入原子性 | A（推荐）admitBatch 单事务+每条 SAVEPOINT、坏行记 findings 继续；B 整包 all-or-nothing |
| D9-F | 导入期推导 | A（推荐）禁用（gate 装配开关）；B 允许重算并回执 derivedAdded |
| D9-G | 持久登记落点 | A（推荐）`ontology_artifacts`（source_ref 带 tenant/pack/version，注意全局 sha256 主键）；B 新表 v62 |
| D9-H | 兼容方向 | A（推荐）新读端必须读旧包、旧读端显式拒新包；B 双向严格（不推荐） |

## 11. 工作量与实施顺序（评审通过后开卡）

| 卡 | 内容 | 预估 |
|---|---|---|
| P1 | 包格式/闭集校验/全 256 摘要/兼容矩阵 + 红绿 2/3/9/14 | 约 1–1.5 日 |
| P2 | 导出（快照定位/subjects 段/源钟/下载流/权限）+ 红绿 11/15 | 约 1 日 |
| P3 | 导入（预检 content_conflicts/断言/租户判定/映射/批量/登记）+ 红绿 4–8/10/12/13 | 约 2 日 |
| P4 | 向量重建/dropScope + D-25/指标 + live-verify | 约 0.5–1 日 |

**准入门**：P3 若使用 externalKey/type，必须在 AH-6-B 的 v61 + admission 契约
（`subjectExternalKey/subjectTypeTermId`）落地之后；否则 formatVersion 1 不带该字段
（`types_skipped` 回执）；登记落点若选新表占 v62。P1 校验器未过红绿不得开 P2。

## 12. 附：依赖与登记（主计划 §14.4 同步）

- 「同三元组异内容」的 admission 根因语义卡（P0-1 的正解）须在 P3 前立项；
- `verifyPackIntegrity` 端点传参修复（恒 unverified）登记为 P2 依赖项；
- 敏感内容筛查：包为管理员导入面，首版不接 `screenMemoryContent`，登记为后续
  加固项（D-25 full 档开启条件之一）；
- 不照搬清单：不装内部键/原始向量；不做包内 tenant 覆盖；不引入批次代际语义；
  不新建第二套摘要/迁移体系。
