# reference_ah AH-6-B + AH-9-B 合并立项：事件个体稳定身份 与 租户安全知识包

> **状态：合并版 v3（2026-12-03）。未过评审前不动生产代码。**
> 来源：主计划 `2026-12-02-reference-ah-ontology-population-retrieval-plan.md` §7 AH-6/AH-9
> 与 §10.10 拍板：**D-AH6=B**（先做稳定身份再落 Event，身份规则不可逆）、
> **D-AH9=B**（扩 domain pack 为知识包）。
> 合并原因：两卡共享同一套前置（admission 契约扩展、subjects 段、租户映射/审计）
> 与同一套纪律对照，分开维护会产生第二份事实源（R6）。本合并版内容与两份 v2
> 逐条等价，仅去重公共段；v2 各自 §0 的评审回执处置全部并入本文件 §0.2。
> 旧两份文档（`2026-12-03-reference-ah-ah6-stable-identity-event-plan.md`、
> `2026-12-03-reference-ah-ah9-knowledge-pack-plan.md`）**已退役删除**，本文件为唯一事实源。

## 0. 评审回执与两卡关系

### 0.1 评审结论（2026-12-03，两个独立只读子代理逐 file:line 核对）

两份 v2 均被判**需返工**（AH-6-B：P0×3/P1×16/P2×11；AH-9-B：P0×3/P1×13/P2×11）。
本合并版已按 v2 处置落地（P0 全修、P1 全修、P2 择要），要点：

- **AH-6-B P0**：事件键字符集自相矛盾（`#` 不在集合）→ 字符集纳入 `#`；
  事件 label 撞 `ux_subject_label_tenant`（同文本 chunk 折叠/键挂到实体主体）→
  label 改 key 派生；多参与者/时间被冲突判官自动取代 → 事实带区分性 qualifier。
- **AH-9-B P0**：「同三元组异内容→冲突判官」不成立（`upsertFact` 命中即返回、
  冲突只在同组多 object 时成账）→ 改为预检拒收 + 根因卡另立；`AdmissionRequest`
  缺 `subjectType/subjectExternalKey/confidence/sourceSpan` 且 lineage 缺断言拒写 →
  契约扩展依赖 AH-6-B、断言必须合成；`qualifier` 可伪造 `derived_by/shared_from` →
  保留键防线（`shared_from` 为字符串，与企业共享同形）。

### 0.2 两卡关系

**无环**：AH-9-B 的 P3（externalKey/type 导入）依赖 AH-6-B 的 E1（v61 + admission
契约）之后；AH-6-B 不依赖 AH-9-B。AH-9-B 在 AH-6-B 未落地前以 `formatVersion 1`
不带 externalKey/type 字段运行（`types_skipped` 回执）。

## 1. 共同代码事实（两卡共享，已重核）

- 身份无显式键：`foundation/knowledge_facts.py:628-663` `upsertSubject`，
  key＝`sha256(agent|tenant|normalized_label)`（`:653-655`）；唯一索引 v23
  `ux_subject_label_tenant(agent_id, tenant_id, normalized_label)`（`:311-317`）。
- 身份判据断头：`identity/subject_resolver.py:74-123` 支持 `identityKeys`，但
  `_asEntity` 读的 `attributes` 在 subjects 表无列；**生产消解路径完全不传
  identityKeys**（`admission.py:663-683`、`graph_bridge.py:298`、`reconcile.py:143`）；
  `pipeline.py:415` 是回滚恢复路径。→ 两卡均**不修该断头**（显式偏离，后续卡）。
- 咽喉契约：`AdmissionRequest`（`admission.py:82-120`）有 `tenantId`（默认
  `"default"`）、`category/qualifier/aliases/assertions/validFrom/validUntil/
  sourceCreatedAt/sourceModifiedAt/activity*`；**无** `subjectType/subjectExternalKey/
  confidence/sourceSpan`；lineage 接通时缺 assertions 拒写（`:317-323`）；
  `productionAdmissionGate`（`:686-727`）装配 resolver/conflict/lineage/credibility/
  ontology/forward chaining/function engine。
- 内容去重先于身份：`admission.py:342-347` 按 `(agent, tenant, content_key)` 折回；
  `findFactByContentKey`（`knowledge_facts.py:1763-1778`）。
- 冲突链：`conflict_judge.py:44-79` 同（主体,谓词,qualifier 组）多 object_term 才成账；
  `:147-203` 选 most_recent；`:231-252` 自动 supersede；`derived_by` 非空被排除
  （`:46-50,257`）。
- `upsertFact`（`:950-1020`）：contentKey 去重（内容口径、跨三元组）；三元组命中
  **不更新 content**，只补 content_key/category/窗口/源钟。
- 读写面：`searchableFacts` 只回当前窗口 active（`:1728-1757,1073-1083`）；
  `listSubjects` 默认排除 merged（`:748-757`）；`mergeSubjects` 不合并别名/类型
  （`:710-735`）；`SubjectResolver` 相似度 ≥0.92 自动合并（`:17-20,105-115`）。
- 证据面：v55 `source_span_json`（`:174-176`）；抽取链路已传 `sourceSpan`
  （`graph_bridge.py:338-350/:379-404`）。
- 企业共享血缘：`qualifier["shared_from"] = originTenant`（**字符串**，
  `enterprise/registry.py:372-373`）。
- 版本域现到 v60（`foundation/foundation_schema.py:228-231`）；AH-6-B 占 **v61**，
  AH-9-B 若新增登记表占 **v62**（只增不减）。
- `domain_pack.py`：`:32-34` pack 含 `packId/namespace/basedOn/note/terms/license/
  upstream/version`；`importDomainPack`（`:55-69`，seedMissing 幂等）；
  `packBytes/packChecksum`（`:72-84`）；`packAttribution`（`:87-100`）；
  `verifyPackIntegrity`（`:103-117`）。`_importChecksums` 是进程内 dict（`:51-52`，
  无租户维度、无清除入口）；integrity 端点未传登记值 → 恒 `unverified`
  （`knowledge_ontology.py:279-291`）。
- 持久工件面：`ontology/artifacts`（`artifact_store.py:23,44-103`，主键全局 sha256，
  命中已有行不更新 tenant）；现有 domain pack 端点导入后 `putArtifact`
  （`knowledge_ontology.py:320-326`）。
- 既有迁移/导出族：JSON-LD/OWL/GraphML/GEXF/Cypher/CSV（`ontology/export/`）；
  RDF 导入 5MB/10000 三元组上限+DOCTYPE 拒收（`rdf_import.py:20-22,65-88`）；
  企业同步/共享投影（`enterprise/registry.py:322-409`）；narratives JSON 迁移
  （`narratives.py:135/190/260`）。
- 既有 backup 面**不覆盖** knowledge SQLite（`backup_api.py:6-8,34-41`）。

## 2. AH-6-B：事件个体稳定身份

### 2.1 目标与非目标

**目标**：为"文档片段发生了什么"建立稳定、可重建、租户安全的事件身份（ABox Event），
使 `Event/hasParticipant/hasTime` 从 TBox 种子变成可写入、可检索、可重建的实例；
并给 `knowledge_subjects` 补受控显式身份入口（外部键）作为后续企业源对齐的公共底座。

**非目标**：不改缺省身份口径；不引入 manifest/批次代际（D-AH8=A）；不做全文事件图；
**不修 `SubjectResolver` 的 attributes 断头**（显式偏离）；既有 160 处
`upsertSubject(` 调用行为逐位不变（A/B 证明）。

### 2.2 设计

**（a）显式身份入口（v61，callable 迁移）**

```sql
ALTER TABLE knowledge_subjects ADD COLUMN external_key TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS ux_subject_external
  ON knowledge_subjects(tenant_id, agent_id, external_key)
  WHERE external_key IS NOT NULL;
```

存量行 NULL 零漂移；唯一性按 `(tenant, agent, key)`；v61 先 `PRAGMA table_info`
判列存在再 ALTER（`apply_domain_steps` 重放安全），注册进 `foundation_schema.py`。

**（b）受控入口（单一写点）** `upsertSubject(..., externalKey=None)`：

1. 空键 → 现有路径逐位不变；
2. 非空校验：**tenant 必填（空即 ValueError，不落 default）**；trim 后非空、≤200 字符、
   字符集 `[A-Za-z0-9:_.@#-]`（含 `#`）、保留大小写；namespace 约定
   `event:` / `source:<source_id>:`；
3. 按 `(agent, tenant, external_key)` 命中 → 返回既有 key（幂等）；
4. 按 `normalized_label` 命中：该行键为空 → 补写（COALESCE）；已有**不同**非空键 →
   **ValueError**；类型不一致 → ValueError；
5. 都未命中 → 开新行（subject_key 仍哈希法，不改 key 生成规则）。

**admission 接线**：`AdmissionRequest` 增 `subjectExternalKey`、`subjectTypeTermId`；
`_resolveSubject` 先按外部键查（有键必用键、不走相似度）；类型经受控路径挂上
（不绕咽喉）。**合并**：`mergeSubjects` 对任一自带 `external_key` 的主体显式拒绝
（一对多键表另立卡，D6-A 选项 C）。

**（c）事件身份编码（单点函数）**

```
external_key = "event:{knowledge_id}#chunk:{chunk_index}#sha:{chunk_sha8}"
```

- **同文本同位置可重建**；重切/前移 → `sha` 段变化 → 新键（旧键由对账 retract）；
  不宣称"编辑不漂移"，漂移即换事件；
- **label 由 key 派生**：`事件#<knowledge_id>#<chunk_index>#<sha8>`——保证同租户唯一，
  不把 chunk 文本当身份/展示字段；
- `type_term_id="Event"`：事件主体创建时即挂类型（`subjectTypeTermId`），
  **先挂类型后写事实**（`hasParticipant domain=Event` 校验才生效）；
- 事实组（均带断言 `mediumRef=entry:<id>` + `sourceSpan`）：
  `hasParticipant <实体 label>` qualifier `{"participant": <label>}`；
  `hasTime <ISO 时间>` qualifier `{"time": <iso>}`（只写可解析绝对时间）；
  `content` 纳入事件身份（防 contentKey 折回其他事件）；
- 重抽取对账：按 `(entry, chunk)` 集合差 retract 消失的参与者/时间；孤儿事件主体
  保留（清理卡登记为遗留）。

**（d）非 default 租户 TBox 补齐（唯一 owner）**：upper-lite 播种并入
`ensureTenantSeeds`（`ensureSeedPredicates` 之后追加 `seedUpperLite(registry, tenantId)`），
事件路径不另起播种调用；`graph_bridge.registeredTypes/_registeredTypeIds` 租户化
为 E3 子项。

**（e）开关 D-24**：`NEUROVA_ONTOLOGY_EVENT_ABOX=off|shadow|on`，登记字段
`homeModule="neurova.knowledge.graph_bridge"`、`readoutRef="eventAboxMode"`、
`declaredDefault="off"`；同步 `test_defaultOffFlagRegistry.py` 的 `TICKET_FLAG_IDS`。
off 零写；shadow 只记 `event_abox={triggers,events,participants,times,dropped_invalid,
retracted,latency_ms_max}`（进程级去标识聚合）；on 准入。E1 后手动置 shadow 观察。

### 2.3 迁移/回滚与不可逆点

v61 只加列+部分索引；**代码降级不支持**（库到 v61 后旧二进制 `SchemaVersionError`
拒开）；回退只能新代码+开关 off 或备份重建（写明停写窗口）。external_key 一旦生产
写入并被消费即不可收回；翻默认需判据报告（误生成率、键冲突率、重建一致率、延迟）。

### 2.4 红绿灯（16 格）与 R5 全表

1 键过校验并回读；2 key 派生 label 唯一（同文本两 chunk 不折叠、不撞实体 label）；
3 键冲突（同 label 异键/同键异 label）→ ValueError；4 同 `(entry,chunk,sha)` 幂等；
5 两租户同键两主体 + 缺 tenant ValueError；6 label 先建后带键收敛；7 咽喉带键不走
相似度；8 双参与者 active=2；9 双时间 active=2；10 非 Event 主体写 hasParticipant 拒；
11 事件事实带断言/entry 锚/span；12 同文不同事件 → 两主体两 fact；13 chunk 前移/减少
→ 新键+旧参与者 retract；14 非 default 租户经**真实抽取装配点**后 Event 三词存在；
15 v61 幂等 + `test_fact_store_foundation` 快照 60→61 同步；16 三态 + 事件写入后普通
实体查询/AH-5 反向扩展不意外变化。

R5 全表（逐项写「改/登记遗留/不适用」）：`upsertSubject(`、`mergeSubjects`、
`attachAlias`、`resolveSubjectKey/_followMerge`、`listSubjects`、
`candidateFactsForConflict`、`findFactByContentKey`、`erasure`、
`graph_bridge.registeredTypes/_registeredTypeIds`、`query_normalization`、
`answerability`、`reconcile._predictSubjects`。

### 2.5 决策 D6（评审时裁定）

| 编号 | 问题 | 选项 |
|---|---|---|
| D6-A | 键承载 | A（推荐）单列 v61，合并显式拒；B 一对多键表；C 仅参数（无持久唯一性，不推荐） |
| D6-B | 事件 label | A（推荐）key 派生；B chunk 文本摘要（撞唯一索引，不可行） |
| D6-C | 多参与者/时间 | A（推荐）qualifier 区分；B 谓词级 multi_valued 豁免（另卡）；C 事件行字段（不推荐） |
| D6-D | 开关默认 | A（推荐）off + E1 手动 shadow；B 直接 shadow |
| D6-E | 重抽取残留 | A（推荐）E2 内对账 retract；B 独立清理卡 |

### 2.6 实施顺序

E1（v61+入口+admission 接线+红绿 1–7，约 1.5 日）→ E2（投影/qualifier/断言/
content 身份+对账+红绿 8–13，约 2 日）→ E2b（按 `entry:<id>` 最小读面，约 0.5 日）
→ E3（upper-lite 并入 ensureTenantSeeds+registeredTypes 租户化+D-24+红绿 14–16+
live-verify，约 1 日）。准入门：E1 合并前不得开 E2；翻默认另立判据卡。

## 3. AH-9-B：租户安全知识包

### 3.1 目标与非目标

**目标**：把"只装结构"的领域包扩成租户安全知识包（术语+事实+向量清单+校验和），
支持企业源迁移/多实例复制；导出按登录租户、导入目标租户显式声明、幂等、全程经
admission 咽喉写入。

**非目标**：不做全库备份/恢复（既有 backup 面**不覆盖** knowledge SQLite，全库热备
另行立项）；不搬内部键；不带代码；不改冲突裁决/时效语义（「同三元组异内容」的根因
语义卡须在 P3 前另立）；只做 B，不做 Studio 概览快照（C 未拍板）。

### 3.2 包格式（版本化、闭集、内容寻址）

单 JSON（导入前按 `Content-Length` 硬拒 >20MB；`maxTerms=5000`、`maxFacts=20000`
与 AH-4b 行预算对齐），顶层闭集：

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
    "digest": "<整包 256-bit>",
    "vectorManifest": {"engine": "<模型身份>", "note": "只作诊断，不校验"}
  },
  "terms": [ /* 完整闭集字段，与 domain pack terms 同构 */ ],
  "subjects": [{"label": "…", "aliases": ["…"], "type": "…",
                "externalKey": "…（可选，依赖 v61）"}],
  "facts": [{"subjectLabel": "…", "predicate": "…", "object": "…", "content": "…",
             "qualifier": {}, "validFrom": null, "validUntil": null, "category": "…",
             "relationKind": "literal", "recordKind": "triple",
             "sourceCreatedAt": null, "sourceModifiedAt": null,
             "sourceSpan": {"start": 0, "end": 10}（可选）}]
}
```

- **字段闭合白名单**：只接受上列字段；`confidence` 不入包（导入后由断言重算，
  回执分栏）；计数只保留 `sections.*.count`；
- **摘要口径**：整包/各段全 256-bit 规范化 JSON 摘要（复用 `artifact_store` 的
  sha256 口径，不新造第二套；`recordsDigest[:16]` 只用于缓存指纹）；
- **兼容矩阵**：旧读端遇高版本 → 显式拒（`formatVersionUnsupported`）；新读端必须
  可读旧 `formatVersion`（v1 golden pack 用例）；
- `inventory` 取代 manifest 一词（避免与 D-AH8=A 不引入的批次代际混淆）。

**不可变登记**（D9-G）：同 `(packId, packVersion)` 内容漂移 → 拒绝。落点二选一：
A（推荐）复用 `ontology_artifacts`（`source_ref="knowledge-pack:{tenant}:{packId}:{version}"`；
注意全局 sha256 主键、命中已有行不更新 tenant——同内容多租户共享并在回执注明）；
B 新表 `knowledge_pack_registry`（v62，含 tenant 列）。`verifyPackIntegrity` 端点须
传登记值（修复恒 unverified，P2 依赖项）。

### 3.3 导出（按登录租户，只读）

租户从请求身份取；agent：普通用户强制本 agent、admin 可指定；**快照定位**：只导出
当前窗口 active、未 superseded、未 merged 的行（过期/未来/墓碑/冲突账不导出）。
`subjects` 段显式声明主体（aliases/type/externalKey）；merged 主体不导出（别名/类型
丢失为已知边界）。事实投影含 qualifier/validity/category/relationKind/recordKind/
源钟/sourceSpan。输出只回下载流或写固定受控目录，**不接受调用方指定服务器绝对路径**；
输出前自校验，失败即 500 不落盘。

### 3.4 导入（目标租户显式声明，经 admission 咽喉）

1. **闭集校验**（format/字段/结构/大小/条数）；
2. **摘要核对**（整包+段，不符拒收点名段）；
3. **保留键防线**：qualifier 按谓词 `qualifierSchema`（v32）白名单；`derived_by`
   出现即拒；`shared_from` 只允许 remap 分支由导入器写入，包内出现即拒；
4. **租户判定**：包 tenant ≠ 目标 → 默认拒 `tenant_mismatch`；仅 admin 显式精确映射
   （D9-C）+ 审计才允许，导入行写 `qualifier["shared_from"] = inventory.tenantId`
   （**字符串**，与企业共享同形）；审计双留痕：`security.audit_logger.log_audit` +
   `knowledge_activities`；
5. **预检（诚实语义）**：同三元组同内容 → `facts_deduped`（不写）；同三元组**不同
   内容** → **拒收该条**计入 `content_conflicts`（不静默覆盖、不指望冲突判官）；
   根因语义卡另立（P3 前）；
6. **写入**：`subjects` 段先经 `upsertSubject(externalKey=...)`（未落地前忽略并注记）；
   事实逐条构造 `AdmissionRequest`（**必须带断言**：`mediumRef="pack:<packId>@<version>"`、
   `statementText`、可选 `sourceSpan`；`tenantId=targetTenantId`；源钟透传）经
   `admitBatch` 写入；**导入期间禁用推导**（D9-F 默认：gate 不装 rule/function
   engine 或 activityKind 白名单），回执无 derivedAdded；
7. **主体类型**：依赖 AH-6-B `subjectTypeTermId`；未落地前不导入 type（`types_skipped`），
   **禁止**调私有 `assignSubjectType`；
8. **原子性（D9-E 默认）**：`admitBatch` 单事务+每条 SAVEPOINT、单条失败记 findings
   继续；中断重导可复现；
9. **导入后**：`dropScope(targetTenant, targetAgent)` 并记指标（明确二选一，不做
   "懒增量自动"表述）；术语经 `seedMissing`（同 termId 异定义 → `termsConflicts`）；
10. 回执：`{termsAdded, termsConflicts, subjectsAdded, factsAdded, factsDeduped,
    contentConflicts, conflicts, remapped, typesSkipped, checksumOk}`。

### 3.5 开关、指标与回滚

`NEUROVA_ONTOLOGY_KNOWLEDGE_PACK=off|export|full`，登记 **D-25**：
`homeModule="neurova.knowledge.ontology.domain_pack"`、`readoutRef="knowledgePackMode"`、
`declaredDefault="off"`；同步 `TICKET_FLAG_IDS`。off＝全拒（诚实 4xx）；export＝只读
导出；full＝导入开闸（admin 门+审计）。指标 `knowledge_pack={exports,imports,
facts_added,facts_deduped,content_conflicts,checksum_failures,tenant_remaps,
bytes_in_max}`——进程级**去标识聚合**，不含包名/主体/事实文本，不按租户分桶
（排障靠审计行）。回滚：开关回 off；已导入行按既有面处置；无 schema 迁移
（若选 v62 表则只增不删）。

### 3.6 红绿灯（15 格）与 R5 全表

1 roundtrip 可移植字段逐值相等+零新增+断言/置信不漂移；2 篡改 inventory → 整包摘要
拒；3 篡改 facts → 点名段拒；4 包 tenant X/目标 Y/非 admin → `tenant_mismatch`；
5 admin 精确映射 → 成功+`shared_from` 字符串+双审计有行；6 AST 守卫（禁
`store.upsertFact`/`writeTriple`/直 INSERT）+导入行带 `pack:` 断言；7 同三元组异内容
→ 拒收 `content_conflicts`；8 包内 `derived_by`/`shared_from` → 拒；9 v1 golden 可导、
高版本显式拒；10 facts 顺序打乱计数一致；11 过期/未来不导出；12 externalKey 与本地
冲突显式报错、type/aliases 保留（未落地 `types_skipped`）；13 中断重导可复现；
14 Content-Length/条数超限硬拒+20MB 边界；15 三态+导出权限（admin/本 agent）+跨租户
导出审计行。

R5 全表：`INSERT INTO knowledge_facts`（仅 `knowledge_facts.py:1003` 一处）、
`upsertFact(`（`admission.py:400` 正路；`graph_backend.py:154-162` `writeTriple` 直写）、
`admitBatch(`（`admission.py:442`）、`ingestBatch(`（`enterprise/registry.py:322-397`）、
`seedMissing(`（`term_registry.py:545`）；导入模块 AST 守卫禁直调 store/图后端。

### 3.7 先比后合（R7）与决策 D9

与既有四族比对：①`ontology/export/`（JSON-LD 已导 facts 但用内部 subject_key，
不可移植；复用导出编排思路，不另造图遍历）；②`rdf_import.py`（复用其请求边界/上限/
DOCTYPE 拒收形态，格式不同不合并）；③企业同步/共享投影（已是"源行→AdmissionRequest
→admitBatch"迁移管线且带 shared_from：**复用其断言构造与血缘形状**）；④
`narratives.py` JSON 迁移（复用幂等/计数形态）。结论：知识包是文件格式+导入编排，
不新建事实存储、不新建第二套摘要。

| 编号 | 问题 | 选项 |
|---|---|---|
| D9-A | 包载体 | A（推荐）单 JSON；B zip/tar（不推荐） |
| D9-B | 向量清单 | A（推荐）只装 engine 诊断，导入统一本地重建+记指标（不拒收）；B 装原始向量（不可行） |
| D9-C | 跨租户导入 | A（推荐）精确映射白名单+审计引用；B 包 tenant 覆盖（不可接受） |
| D9-D | 开关默认 | A（推荐）off |
| D9-E | 原子性 | A（推荐）admitBatch 单事务+坏行 findings 继续；B 整包 all-or-nothing |
| D9-F | 导入期推导 | A（推荐）禁用；B 允许并回执 derivedAdded |
| D9-G | 登记落点 | A（推荐）`ontology_artifacts`（source_ref 带 tenant/pack/version）；B 新表 v62 |
| D9-H | 兼容方向 | A（推荐）新读端读旧包、旧读端显式拒新包；B 双向严格（不推荐） |

### 3.8 实施顺序

P1（包格式/闭集/全 256 摘要/兼容矩阵+红绿 2/3/9/14，约 1–1.5 日）→ P2（导出：快照
定位/subjects 段/源钟/下载流/权限+红绿 11/15，约 1 日）→ P3（导入：预检/断言/租户
判定/映射/批量/登记+红绿 4–8/10/12/13，约 2 日；**须在 AH-6-B E1 之后**，否则
externalKey/type 字段不启用）→ P4（向量重建/dropScope+D-25/指标+live-verify，约
0.5–1 日）。**准入门**：P1 校验器未过红绿不开 P2；P3 前须完成「同三元组异内容」
根因语义卡立项；登记落点若选新表占 v62。

## 4. 共同租户硬约束与教义对照（§3.1 / R1–R7 一次说清）

| 面 | 判据 |
|---|---|
| 事件/主体 | 外部键唯一含 tenant；事件路径 tenant 必填、空即 ValueError；不靠"无租户行" |
| 包导出 | 租户从请求身份取；普通用户强制本 agent；跨租户导出 admin+审计 |
| 包导入 | 目标租户显式声明且默认等于包 tenant；跨租户仅 admin 精确映射+双审计+字符串血缘 |
| 读路 | 一律 `currentFactWhere`+`tenant_sql_where`；`tenant_sql_where("")` 不过滤 → 入口先拒空租户 |
| 测试 | 每卡每格含跨租户用例；两卡 live-verify 均双租户互不串 |

教义：R1 两卡均在身份/租户/冲突的生产点（`upsertSubject`/admission 咽喉）修复，
不在消费端补判空；R2 一律显式 ValueError/4xx 点名，不吞不降级；R3 红绿灯先红后绿；
R4 真后端+临时根（AH-6 用确定性抽取桩；AH-9 roundtrip/双租户/篡改/开关三态）；
R5 各自全表+AST 守卫；R6 外部键/事件编码/摘要/租户解析/播种均单点，不造第二套；
R7 复用 `SubjectResolver`/admission/断言证据面/企业共享血缘/既有导出导入形态，
两卡间显式依赖顺序（无环）。

## 5. 不照搬清单（合并）

不引入 manifest/generation 批次语义（AH-9 的 inventory 只是段清单）；事件身份不依赖
文本；不装内部键/原始向量；不做包内 tenant 覆盖；不新增第二套相似度/解析器/摘要/
迁移体系；不修 attributes 断头（登记后续）；不做"事件即条目"或包即第二事实存储。
