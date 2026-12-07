# reference_ah AH-6-B + AH-9-B 合并立项：事件个体稳定身份 与 租户安全知识包

> **状态：合并版 v6 + AH-6 E1 已实施（2026-12-05，本地 main 未推）。**
> 来源：主计划 `2026-12-02-reference-ah-ontology-population-retrieval-plan.md` §7 AH-6/AH-9
> 与 §10.10 拍板：**D-AH6=B**（先做稳定身份再落 Event，身份规则不可逆）、
> **D-AH9=B**（扩 domain pack 为知识包）。
> 合并原因：两卡共享同一套前置（admission 契约扩展、subjects 段、租户映射/审计）
> 与同一套纪律对照，分开维护会产生第二份事实源（R6）。本文件为唯一事实源。
> 旧两份文档已退役删除；v3 为 2026-12-03 合并版。
> **v4–v6 变更**：2026-12-05 三轮独立评审（首轮 AH-6 P0×2/P1×8/P2×5、AH-9
> P0×3/P1×10/P2×2；复评 P0×1/P1×9；终审 P0×1/P1×7）已全部返工，处置见 §0.3–§0.5。
> **v6 作为 AH-6 E1 / AH-9 P1 实施基线；P0 闭环以 E1 红 #5 首验，未绿不合并。**

## 0. 评审回执与两卡关系

### 0.1 v2 评审结论（2026-12-03，两个独立只读子代理逐 file:line 核对）

两份 v2 均被判**需返工**（AH-6-B：P0×3/P1×16/P2×11；AH-9-B：P0×3/P1×13/P2×11）。
v3 已处置落地（P0 全修、P1 全修、P2 择要），要点：

- **AH-6-B P0**：事件键字符集自相矛盾（`#` 不在集合）→ 字符集纳入 `#`；
  事件 label 撞 `ux_subject_label_tenant` → label 改 key 派生；多参与者/时间被冲突判官
  自动取代 → 事实带区分性 qualifier。
- **AH-9-B P0**：「同三元组异内容→冲突判官」不成立 → 改为预检拒收 + 根因卡另立；
  `AdmissionRequest` 缺字段且 lineage 缺断言拒写 → 契约扩展依赖 AH-6-B、断言必须合成；
  `qualifier` 可伪造 `derived_by/shared_from` → 保留键防线。

### 0.2 两卡关系

**无环**：AH-9-B 的 P3（externalKey/type 导入）依赖 AH-6-B 的 E1（v61 + admission
契约）之后；AH-6-B 不依赖 AH-9-B。AH-9-B 在 AH-6-B 未落地前以 `formatVersion 1`
不带 externalKey/type 字段运行（v1 的已知损失；v2 不被支持时显式拒收，不降级）。

### 0.3 2026-12-05 双路评审与 v4 处置

两路独立只读子代理逐 file:line 核对，结论均为**需返工**：
AH-6 P0×2/P1×8/P2×5；AH-9 P0×3/P1×10/P2×2（交叉项合并）。v4 处置：

| 发现 | 处置（v4 落点） |
|---|---|
| AH-6 P0-1 事件路径 tenant 缺省/空白会落 default 或全租户查询（`admission.py:94/305`、`knowledge_facts.py:635`、`tenant_scope.py:49-53`、`graph_bridge.py:374`） | §2.2(b)：admission 增 `strictTenant`，内容去重前 `requireTenant`（空白即 ValueError）；事件路径只认 item 显式租户，缺失**不落 default**，记 `tenant_missing` 跳过事件。红 #5/#14 |
| AH-6 P0-2 键命中不比较 label/type/namespace，红 #3 自相矛盾（`knowledge_facts.py:644-652`） | §2.2(b)：键命中读行比较 normalized_label/type/namespace/merged；任一不一致显式 ValueError；`event:` 保留命名空间只许事件编码器内部使用。红 #3 |
| AH-6 P1-1 事件事实穿透 searchableFacts/listSubjects/权威投影/AH-5 反向/向量/TKG（`knowledge_facts.py:1745-1762,748-761`、`graph_bridge.py:892-990`、`graph_walk.py:586-660`） | §2.2(c)：事件事实 `record_kind='event'`、事件主体 `external_key LIKE 'event:%'` 单一判据（type 只作写入期守卫）；上述读面默认排除（显式 `includeEvents` 才读）；R5 表逐项列处置。红 #16 |
| AH-6 P1-2 事件键直接拼未校验 knowledge_id；`chunk:None`；sha8 碰撞 | §2.2(c)：单点编码器 `event:{sha256(kid)[:16]}#c:{index}#s:{sha256(fullChunk)[:16]}`；无 chunk 固定 0；长度/字符集天然满足。红 #1/#2/#13 |
| AH-6 P1-3 external_key 与 identityKeys/相似度并存；label 命中可写 merged；mergeSubjects 无生产调用者 | §2.2(b)：external_key 为显式身份唯一源；resolver 候选排除 `external_key IS NOT NULL`；label 命中先 `_followMerge`，merged/已键异键 → ValueError；`mergeSubjects` 守卫保留但标注「无生产调用者，不列入验收」 |
| AH-6 P1-4 「备份重建」无实现（`backup_api.py:5-8,34-41`） | §2.3：E1 交付 `scripts/backup_knowledge_db.py`（sqlite3 backup API）+ 恢复演练；迁移本身不自动备份，停写窗口写明。红 #15 |
| AH-6 P1-5 D-24 排 E3 与「E1 后 shadow」矛盾，E2 合并即默认写 | §2.2(e)/§2.6：D-24 在 E1 登记并默认 off；E2 事件代码只以 shadow 计数；E3 才允许 on。红 #16 |
| AH-6 P1-6 「content 纳入事件身份」未定义，可能把第二参与者/时间折掉 | §2.2(c)：单点 `eventFactContent(eventKey,predicate,object,qualifier)`；红 #8/#9 断言两条事实 content_key 不同 |
| AH-6 P1-7 R5「全表」只有名称没有处置，漏主要消费面 | §2.4/§3.6：改成逐项表（命中点/行为/处置/测试格） |
| AH-6 P2-1/2/3/4 | termsConflicts 由导入器比较产出；事件取自完整 chunks 或显式上限；§1 行号刷新与迁移机制改正；类型挂接收口单一入口 |
| AH-9 P0-1 roundtrip「断言/置信不漂移」与包格式互斥（`credibility.py:37-64`） | §3.2/§3.6：#1 改为「可移植字段逐值相等 + 合成断言重算」；confidence/assertion_count 不入包、不承诺相等，单列已知边界 |
| AH-9 P0-2 D9-G-A 复用全局 `ontology_artifacts` 造成跨租户读泄漏（`artifact_store.py:27-36,57-72`、`knowledge_ontology.py:974-987`） | §3.2/§3.7：**改 D9-G-B**，v63 `knowledge_pack_registry`（tenant 维度唯一 `(tenant_id,pack_id,pack_version)`）；artifact 面不承载知识包。红 #16 |
| AH-9 P0-3 导出必含 derived_by/shared_from，导入却「出现即拒」 | §3.3/§3.5：v1 导出显式排除 `qualifier.derived_by` 非空行与 `shared_from` 非空行（回执 derivedSkipped/sharedSkipped）；shared 投影由企业源重同步，登记已知边界。红 #11 |
| AH-9 P1-4 断言/活动契约不完整（`lineage.py:18,81-88`、`admission.py:320-326,690-692`） | §3.4：给死断言模板（actorType=importer/actorId=pack:…/mediumRef/statementText/sourceSpan）+ `activityKind=import`/`activityBasis`；每事实一条 activity（批量共用留后续卡）。红 #6 |
| AH-9 P1-5 导入目标 agent 未定义（`admission.py:86,286-287`、`knowledge_facts.py:628-631`） | §3.4：请求显式 `targetAgentId`；v1 导入/导出均 admin-only（D9-I），禁止自报回落 default。红 #15 |
| AH-9 P1-6 qualifierSchema 只是 warning 不是白名单（`validation.py:150-170`） | §3.4：导入预检自做严格白名单（有 schema 只许 schema 键；无 schema 走保留键黑名单+包闭集）。红 #8 |
| AH-9 P1-7 contentKey 跨三元组折回会丢包内行/改本地 confidence（`admission.py:345-349`、`knowledge_facts.py:964-970`） | §3.4：预检建 content_key→三元组映射；`AdmissionRequest.rejectOnTripleConflict`（导入专用）在同内容折回/同三元组异内容时显式拒收；根因卡仍另立。红 #7 |
| AH-9 P1-8 导入期冲突会 auto-supersede 且回执无产出者；termsConflicts 无产出 | §3.4：导入 profile 不装 rule/function/conflict（`conflictJudgement="skipped"`，登记已知边界）；termsConflicts 由导入器比较已登记定义产出。红 #7/#10 |
| AH-9 P1-9/P1-10 登记与 verify 无法闭环；formatVersion 横跨 E1 边界 | §3.2：v63 registry + verify 查询；**formatVersion 1=无键、2=带 externalKey/type（需 v61）**，旧读端拒 2；golden 只覆盖 v1。红 #9/#12/#16 |
| AH-9 P1-11 AH-9 P3 对 E1 字段依赖不自洽 | §3.4：主体段单入口 `upsertSubject(externalKey,typeTermId)` 并预检 term 存在；事实段仅当 v61 才传 `subjectExternalKey`；type 不等 E1（但仍经受控校验）。红 #12 |
| AH-9 P1-12 只信 Content-Length；导出可产出超限包 | §3.2/§3.3/§3.4：有界流式读取（实际字节+条数双判）；导出同预算硬拒，不落半包。红 #14 |
| AH-9 P1-13 JWT 无 agent_id；跨租户导出自相矛盾 | §3.3/§4：v1 导出/导入 admin-only；`tenantId` 默认本人租户，admin 可显式跨租户+审计；`targetAgentId` 显式。红 #15 |
| AH-9 P2-14/15 摘要口径未定；D-24/D-25 名册不全 | §3.2：`vector_shard_io` 抽全 256 canonical digest 单源；§3.5/§2.2(e)：DEFAULT_OFF_FLAGS+readout+fresh-process 参数+非法回落全补 |
| AH-9 P2-5 导出会带事件 ABox | §3.3：导出排除 `record_kind='event'` 与 `external_key LIKE 'event:%'`；导入拒 `event:` 键。红 #11 |

### 0.4 第二轮复评（2026-12-05）与 v5 处置

复评结论：v4 的 5 个 P0 中 4 个闭环；AH-6 P0-1 未闭环（条目入库已把缺失租户补成
default，事件路径无法区分「显式 default」与「缺失被补」），另有 P1×9。v5 处置：

| 发现 | 处置（v5 落点） |
|---|---|
| AH-6 P0-1 条目入库抹平租户显式性（`repository.py:772-773,974,1076`） | §1/§2.2(f)：v5 初版 `store_item` 方案在 §0.5 更正为 `create_knowledge` sentinel+`tenantExplicit` 参数；`_migrate_entry` 仅在字段缺失时补 `False`；事件路径只认 `tenant_explicit=True` 且 strip 非空，否则 `tenant_missing` 跳过；E2b 事件读入口先 `requireTenant`。红 #5/#16 |
| AH-6 P1-1 `type_term_id='Event'` 误伤普通实体 | §2.2(c)：事件主体判据改 `external_key LIKE 'event:%'`（type 只作写入期一致性守卫）；普通实体被抽成 Event 仍可见；红 #16 加反例 |
| AH-6 P1-2 `pack_import` 不装 conflict 会被 `pendingSegments` 拒写；inline `_supersedeStateTransition`/a0 仍生效 | §3.4.8：profile 显式声明关闭段/内联步骤（conflict、state_supersede、a0、状态机迁移校验），`pendingSegments` 按 profile 计算；回执 `conflictJudgement="skipped"` |
| AH-6 P1-7 R5 漏 `createBaseline`/TKG `_retractedCount`/`readiness`/`factsForSubject`，并把已过滤面标「改」 | §2.4：补行并改正处置列（已过滤面标「已满足，不改」） |
| AH-6 P1-8 `AdmissionRequest` 已有 `recordKind`，`RECORD_KINDS` 仅 triple/narrative | §1/§2.2(c)：`RECORD_KINDS` 扩 `event`；事件守卫在 `_validate`；§1 事实修正 |
| AH-9 P1-3 `verifyPackIntegrity` 是 domain pack 语义，不能改查 v63 | §3.2：新增独立 `verifyKnowledgePack(store, tenant, packId, version)`/端点；domain pack 的 `verifyPackIntegrity` 与 `_importChecksums` 保持原语义 |
| AH-9 P1-4 整包 digest 含 createdAt/vectorManifest，同版本重导出会误判漂移 | §3.2：登记用 `contentDigest`（排除 createdAt、vectorManifest、inventory.digest），段摘要稳定；红 #16 加隔日重导相等 |
| AH-9 P1-5 v1/v2 矩阵有死字段（typesSkipped 永不非零；v2 facts 未定义 subject 键联结） | §3.2/§3.4：v2+pre-v61 **硬拒**，删除 typesSkipped/externalKeysSkipped；v2 facts 按 subjectLabel 从 subjects 段查 key，查不到即拒；v1 导出无 type 为已知损失 |
| AH-9 P1-6 `remapTenant` 不是映射；写回 `shared_from` 造成 B 永远不能再导出 | §3.4：改 `tenantMapping {from,to}` 并校验 to=target；知识包 remap **不写** `shared_from`，来源写 v63 registry（source_tenant/source_agent）+双审计；A→B→C 可连续导出 |
| AH-9 P1-9 预检未含目标库基线；deduped 行仍走 admit 会改本地断言/confidence | §3.4.6：先加载目标 `(tenant,agent)` 的三元组/content_key 基线；`factsDeduped` 行完全跳过不进 `admitBatch`；`rejectOnTripleConflict` 在 `upsertFact` 前读行比较，冲突抛专用异常 |

### 0.5 第三轮终审（2026-12-05）与 v6 处置

终审结论：v5 仍 P0=1（`tenant_explicit` 由已归一的参数计算，恒 True；落点名
`store_item` 实为 `create_knowledge`），另有 P1×7。v6 处置：

| 发现 | 处置（v6 落点） |
|---|---|
| P0 `tenant_explicit` 恒 True；None 变 "None" | §1/§2.2(f)：`create_knowledge` 的 `tenant_id` 改 sentinel 默认（`_TENANT_UNSET`），新增 `tenantExplicit: Optional[bool]`；显式性在**补 default 之前**由原始入参判定（`isinstance(str) and strip`），`None`/空白/省略→False；API/身份路径按原始 claim 是否存在计算 `tenantExplicit`（不得从归一值反推）。`store_item` 名称改为 `create_knowledge`；新增 `tenant_scope.requireTenant` |
| P1 `_migrate_entry` 重载把 True 抹回 False | §2.2(f)：只在 `not isinstance(item.get("tenant_explicit"), bool)` 时补 False；红 #5 加「创建→重启/重载→仍 True」 |
| P1 v63 registry 漂移检查在写事务外 | §3.4：registry 既有行在预检读取比较，INSERT 与 facts/subjects 写入同一 `batchScope`；漂移或写失败整体回滚；红 #16 加「漂移导入零新增」 |
| P1 contentDigest 对数组顺序敏感 | §3.2：contentDigest 与段摘要共用稳定排序（terms termId、subjects label、facts subjectLabel/predicate/object/qualifier canonical）；导出按同序；红 #10/#16 加打乱顺序相等 |
| P1 术语段排在事实之后 | §3.4：租户判定后立即 terms 比较+`seedMissing`，再预检/写入；`termsConflicts` 在 seed 前读现值；重排步骤 |
| P1 v1/v2 自相矛盾（v1 是否带 type；pre-v61 导出引 external_key） | §3.2/§3.3：v1 subjects 只 aliases；v2 才 type/externalKey；pre-v61 的 v1 导出不引用 external_key 列（按 schema 版本跳过该条件） |
| P1 `rejectOnTripleConflict` 覆盖不到 content-dedupe 早退 | §3.4.6：导入 profile 的 reject 检查前移到 `findFactByContentKey` 之前（先解析主体再比较既有行三元组）；基线加载与 `findFactByContentKey` 同口径（含 superseded）；红 #7 加「绕过预检直接 admit 同内容异三元组」 |
| P1 R5 漏事实快照面 | §2.4：补 `simulation._snapshot`、`pipeline._factSnapshot`、`term_registry.impactOf`；红 #16 加推演/门禁结果集合不变 |

## 1. 共同代码事实（两卡共享，2026-12-05 复核）

- 身份无显式键：`foundation/knowledge_facts.py:628-663` `upsertSubject`，
  key＝`sha256(agent|tenant|normalized_label)`；`tenant = str(tenantId or "default")`
  不做 strip；`tenant_sql_where("")` 返回空过滤（`core/tenant_scope.py:49-53`）。
  唯一索引 v23 `ux_subject_label_tenant(agent_id, tenant_id, normalized_label)`；
  label 命中直接返回旧 key，并把 `type_term_id=COALESCE(?, type_term_id)` 静默保留旧类型。
- 身份判据断头：`identity/subject_resolver.py:74-123` 支持 `identityKeys`，但
  `_asEntity` 读的 `attributes` 在 subjects 表无列；生产消解路径不传 identityKeys
  （`admission.py:720-740`）。两卡**不修该断头**（显式偏离，后续卡），但 resolver
  候选必须排除已有 external_key 的行。
- 咽喉契约：`AdmissionRequest`（`admission.py:83-120`）有 `tenantId`（默认
  `"default"`）、`recordKind`（`RECORD_KINDS=("triple","narrative")`，`:73/:91`）、
  `category/qualifier/aliases/assertions/validFrom/validUntil/sourceCreatedAt/
  sourceModifiedAt/activity*`；**缺** `subjectTypeTermId/subjectExternalKey/strictTenant/
  rejectOnTripleConflict`，`recordKind` 需扩 `event`；lineage 接通时缺 assertions 拒写
  （`:317-323`）；`productionAdmissionGate` 在 `:743-784`。
- 条目持久化：`repository.py:772-773` 对缺失/空 `tenant_id` 补 `"default"`；
  **`create_knowledge`（`:948-1076`，不是 `store_item`）**的签名默认
  `tenant_id="default"`、`:974` 再 `str(tenant_id or "default")`——入口无法区分
  「省略/None/空白」与「显式 default」。AH-6 需把该参数改 sentinel（`_TENANT_UNSET`）
  并新增 `tenantExplicit: Optional[bool]`，在补 default 之前判定；存量
  `_migrate_entry` 仅在字段缺失时补 `False`（重载不抹 True）。
- 内容去重先于身份：`admission.py:343-349` 按 `(agent, tenant, content_key)` 折回；
  `findFactByContentKey`（`knowledge_facts.py:1780-1796`）不带谓词/客体。
- `upsertFact`（`knowledge_facts.py:929-1030`）：contentKey 先查；同三元组命中返回
  旧 fact_id，**不比较 content**，只补 content_key/category/窗口/源钟。
- 冲突链：`conflict_judge.py:43-79` 同（主体,谓词,qualifier 组）多 object 才成账；
  `:147-203` 选 most_recent；`:231-252` 自动 supersede；`derived_by` 非空被排除。
- 读面：`searchableFacts`（`:1745-1771`）只回当前窗口 active、`s.status!='merged'`，
  不过滤 `record_kind`；`listSubjects`（`:748-761`）默认排除 merged，不过滤
  external_key/Event；`mergeSubjects`（`:710-735`）无生产调用者。
- 证据面：v55 `source_span_json`；抽取链路已传 `sourceSpan`（`graph_bridge.py:338-350`）。
- 企业共享血缘：`qualifier["shared_from"] = originTenant`（字符串，
  `enterprise/registry.py:372-373`）。
- 版本域现到 v60（`foundation_schema.py:228-231`），迁移走
  `register_migration`+`applyMigrations`（**不是** `apply_domain_steps`）；AH-6-B 占
  **v61**，AH-6 三元组身份占 **v62**，AH-9-B 登记表顺延 **v63**（只增不减）。
- `domain_pack.py`：pack 结构 `:32-34`、`importDomainPack`（`:55-69`，seedMissing 幂等）、
  `packBytes/packChecksum`（`:72-84`）、`packAttribution`（`:87-100`）、
  `verifyPackIntegrity`（`:103-117`）；`_importChecksums` 是进程内 dict（无租户/无清除）。
- 持久工件面：`ontology_artifacts` 主键全局 sha256（`artifact_store.py:27-36`），
  `putArtifact` 命中不更新 tenant；`GET /ontology/artifacts/{sha256}/content` 仅登录即可读
  （`knowledge_ontology.py:974-987`）——**不得承载知识包**。
- 既有迁移/导出族：JSON-LD/OWL/GraphML/GEXF/Cypher/CSV；RDF 导入 5MB/10000 三元组
  上限+DOCTYPE 拒收；企业同步/共享投影；narratives JSON 迁移。
- 既有 backup 面**不覆盖** knowledge SQLite（`backup_api.py:5-8,34-41`）。

## 2. AH-6-B：事件个体稳定身份

### 2.1 目标与非目标

**目标**：为"文档片段发生了什么"建立稳定、可重建、租户安全的事件身份（ABox Event），
使 `Event/hasParticipant/hasTime` 从 TBox 种子变成可写入、可检索、可重建的实例；
并给 `knowledge_subjects` 补受控显式身份入口（外部键）作为后续企业源对齐的公共底座。

**非目标**：不改缺省身份口径；不引入 manifest/批次代际（D-AH8=A）；不做全文事件图；
**不修 `SubjectResolver` 的 attributes 断头**（显式偏离）；既有 160 处
`upsertSubject(` 调用行为逐位不变（A/B 证明）；不把事件事实混入普通读面。

### 2.2 设计

**（a）显式身份入口（v61，callable 迁移）**

```sql
ALTER TABLE knowledge_subjects ADD COLUMN external_key TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS ux_subject_external
  ON knowledge_subjects(tenant_id, agent_id, external_key)
  WHERE external_key IS NOT NULL;
```

存量行 NULL 零漂移；唯一性按 `(tenant, agent, key)`；v61 先 `PRAGMA table_info`
判列存在再 ALTER（`register_migration` 重放安全），注册进 `foundation_schema.py`。
外部键本身是**显式身份**：一旦有键，不走相似度、不参与 label 合并候选。

**（b）受控入口（单一写点）** `upsertSubject(..., externalKey=None, typeTermId=None)`：

1. 空键 → 现有路径逐位不变（`tenant` 仍按旧口径 default，零行为漂移）。
2. 非空键校验：
   - **tenant 必填**：`str(tenantId).strip()` 非空，否则 ValueError（不落 default）；
   - key trim 后 1–200 字符，字符集 `[A-Za-z0-9:_.@#-]`，保留大小写；
   - namespace：`event:` 为事件编码器保留；`source:<source_id>:` 为企业源；公开入口
     拒绝 `event:`（内部 `allowReservedNamespace=True` 才可）；包导入拒 `event:`；
3. 按 `(agent, tenant, external_key)` 命中 → **读整行比较**：
   `normalized_label`、`type_term_id`、`status` 必须一致（type 允许旧空新填）；
   任一不一致、或行已 merged → 显式 ValueError（红 #3）；
4. 按 `normalized_label` 命中：先 `_followMerge`；目标行 merged → ValueError；
   目标已有**不同**非空键 → ValueError；目标键为空 → 补写（COALESCE）；类型：
   已有非空且不同 → ValueError，空则补；类型必须已登记 concept（由 gate/导入器预检，
   本方法只存不校验）；
5. 都未命中 → 开新行（subject_key 仍哈希法，不改 key 生成规则）。

**admission 接线**：`AdmissionRequest` 增 `subjectExternalKey`、`subjectTypeTermId`、
`strictTenant: bool=False`、`rejectOnTripleConflict: bool=False`、`recordKind: str="triple"`。
`admit()` 最前面（内容去重之前）：
`strictTenant` 时 `requireTenant`（strip 后非空，否则 ValueError）；`strip` 后的 tenant
贯穿全链。`_resolveSubject`：有键必走 `upsertSubject(externalKey=...)`（不查 resolver）；
无键走 resolver，但候选 `listSubjects(..., excludeKeyed=True)` 排除 `external_key IS NOT NULL`
（事件主体不被普通请求相似度命中）；`subjectTypeTermId` 有值时校验 concept 在册再挂。
**合并**：`mergeSubjects` 对任一自带 `external_key` 的主体显式拒绝；该方法目前无生产
调用者，守卫按方法契约保留，不列为验收判据（R5 标注）。

**（c）事件身份编码（单点函数）**

```
external_key = "event:{sha256(knowledge_id)[:16]}#c:{chunk_index}#s:{sha256(full_chunk)[:16]}"
label         = "事件#{id16}#{chunk_index}#{sha16}"
```

- knowledge_id 不原样拼接：哈希后天然满足字符集/长度；chunk_index 缺失固定 0；
  `chunk_sha16` 取**完整 chunk 文本**（非 4000 字符截断后），文本漂移即换键；
- 同 `(entry,chunk,sha16)` 幂等；重切/前移 → 新键（旧键由对账 retract）；
- `type_term_id="Event"`：创建主体时即挂类型（`subjectTypeTermId`），先挂类型后写事实；
  **事件主体判据是 `external_key LIKE 'event:%'`**（type 只作写入期一致性守卫——普通
  抽取可把会议实体标成 Event，不得因此被当事件隐藏）；
- 事件事实全部 `recordKind="event"`（`RECORD_KINDS` 扩 event，`_validate` 加事件必填
  字段/主体类型守卫）；事实组（断言 `mediumRef=entry:<id>` + `sourceSpan`）：
  `hasParticipant <实体 label>` qualifier `{"participant": <label>}`；
  `hasTime <ISO 时间>` qualifier `{"time": <iso>}`（只写可解析绝对时间）；
  `content` 由 `eventFactContent(eventKey, predicate, object, qualifier)` 单点生成，
  **包含对象与规范化 qualifier**，保证两个参与者/两个时间的 content_key 不同；
- 事件事实守卫（admission）：`hasParticipant/hasTime` 且 `recordKind!='event'` → ValueError；
  `recordKind=='event'` 而主体不是 `external_key='event:%'` → ValueError（红 #10）；
- 事件读面：`searchableFacts/listSubjects/expandSharedEntities/_authorityRelations/
  projectionDrift/ontology_vector_index/tkg_module/createBaseline/readiness/factsForSubject`
  默认排除 `record_kind='event'` 与 `external_key LIKE 'event:%'`；事件按 `entry:<id>` 的
  最小读面在 E2b 单独开（显式 `includeEvents=True` 且入口先 `requireTenant`）；
- 重抽取对账：按 `(entry, chunk)` 集合差 retract 消失的参与者/时间；孤儿事件主体保留
  （清理卡登记为遗留）。

**（d）非 default 租户 TBox 补齐（唯一 owner）**：upper-lite 播种并入
`ensureTenantSeeds`（`ensureSeedPredicates` 之后追加 `seedUpperLite(registry, tenantId)`），
事件路径不另起播种调用；`graph_bridge.registeredTypes/_registeredTypeIds` 租户化为 E3 子项。

**（e）开关 D-24**：`NEUROVA_ONTOLOGY_EVENT_ABOX=off|shadow|on`，登记字段
`homeModule="neurova.knowledge.graph_bridge"`、`readoutRef="eventAboxMode"`、
`declaredDefault="off"`；**E1 即注册**（DEFAULT_OFF_FLAGS+`TICKET_FLAG_IDS`+fresh-process
默认态参数+非法值回落），E2 事件代码只做 shadow 计数（
`event_abox={triggers,events,participants,times,dropped_invalid,retracted,latency_ms_max}`，
进程级去标识），E3 才允许 on 写。off 零写。

**（f）事件路径租户严格性（来源标记）**：`create_knowledge` 的 `tenant_id` 改为
sentinel 默认（`_TENANT_UNSET`），并新增 `tenantExplicit: Optional[bool] = None`：

- 显式性在**补 default 之前**判定：`tenantExplicit` 给定时用该布尔；未给定时按原始入参
  `isinstance(tenant_id, str) and bool(tenant_id.strip())`（省略/`None`/纯空白 → False，
  `"default"` → True）；
- 条目落 `tenant_explicit` 布尔；`_migrate_entry` **只在字段缺失/非 bool 时补 False**，
  已有 True 重启/重载后仍为 True（红 #5 加「创建→重载→仍 True」）；
- 事件路径只认 `item.get("tenant_explicit") is True` 且 `str(item["tenant_id"]).strip()`
  非空；否则该事件跳过并计 `dropped_invalid(reason=tenant_missing)`，**不写 default**；
- API/身份路径在调用前按**原始 claim 是否存在**计算 `tenantExplicit`（无 claim/空白→False，
  显式 tenant 参数或 claim→True），不得从 `resolve_tenant` 的归一值反推；内部无身份调用
  省略参数即 False；
- 新增 `tenant_scope.requireTenant(value)`（strip 后非空，否则 ValueError），E2b 事件读
  入口先调用再走 `tenant_sql_where`；普通实体抽取的既有 default 行为不变。

### 2.3 迁移/回滚与不可逆点

v61 只加列+部分索引；**代码降级不支持**（库到 v61 后旧二进制 `SchemaVersionError`
拒开）；回退只能新代码+开关 off 或恢复备份。E1 交付前提供
`scripts/backup_knowledge_db.py`（sqlite3 backup API，停写窗口执行）并做一次
「v60 库 → 备份 → 升 v61 → 恢复 v60 → 旧二进制可开」演练（红 #15）。
external_key 一旦生产写入并被消费即不可收回；翻默认需判据报告（误生成率、键冲突率、
重建一致率、延迟）。

### 2.4 红绿灯（16 格）与 R5 处置表

1 键过校验并回读（含含 `/`/中文/长 id 经哈希编码）；2 key 派生 label 唯一（同文本两
chunk 不折叠、不撞实体 label）；3 同键异 label/type/namespace 或 label 先建后异键 →
ValueError；4 同 `(entry,chunk,sha16)` 幂等；5 两租户同键两主体 + 缺/空白 tenant
（`tenant_explicit=False`/strip 空）事件跳过且不写 default，读入口空租户显式拒；
入口级：省略/`None`/空白创建 → False，显式 `"default"` → True，创建→重载→仍 True；
6 label 先建后带键收敛，merged/已键异键拒；7 咽喉带键不走
相似度，无键请求不被事件主体相似度命中；8 双参与者 active=2 且 content_key 不同；
9 双时间 active=2 且 content_key 不同；10 非 Event 主体写 hasParticipant 拒；
11 事件事实带断言/entry 锚/span；12 同文不同事件 → 两主体两 fact；13 chunk 前移/减少
→ 新键+旧参与者 retract（含 >8 chunk、>4000 字符）；14 非 default 租户经**真实抽取
装配点**后 Event 三词存在；15 v61 幂等 + `test_fact_store_foundation` 快照 60→61
同步 + 备份/恢复演练；16 三态（off 零写/shadow 只计数/on 写）+ 事件写入后普通实体
查询、AH-5 反向扩展、权威投影/AH-5/向量/TKG/基线/readiness/推演/门禁结果集合不变 +
普通实体被抽成 Event 类型仍可见（判据是 external_key 不是 type）。

| 命中点 | 行为 | 处置 | 格 |
|---|---|---|---|
| `upsertSubject` | 加 externalKey/type 受控入口、严格租户/键比较 | 改 | 1–3,6 |
| `mergeSubjects` | 有键主体拒合并 | 守卫保留（无生产调用者，非验收） | — |
| `attachAlias` | 别名写路径 | 不适用（不涉事件身份） | — |
| `resolveSubjectKey/_followMerge` | label 命中跟随 merge | 改（拒 merged/异键） | 6 |
| `listSubjects` | 默认排除 merged；新增 `excludeKeyed`/`includeEvents` | 改 | 7,16 |
| `searchableFacts` | 默认排除 `record_kind='event'` | 改 | 16 |
| `_authorityRelations/projectionDrift/rebuildProjectionFromAuthority` | 事件行/主体不得入图投影 | 改（三处同判据） | 16 |
| `graph_walk.expandSharedEntities` | 已过滤 `record_kind='triple'`（`graph_walk.py:555`） | 已满足，不改 | 16 |
| `ontology_vector_index` | 事件主体/事实不入索引 | 改 | 16 |
| `tkg_module._allActiveRows`/`_retractedCount` | 已过滤 triple；事件 retract 不得改 TKG 生命周期计数 | `_allActiveRows` 已满足；`_retractedCount` 改 | 16 |
| `community_graph`/`graph_backend.activeTriples` | 已过滤 `record_kind='triple'` | 已满足，不改 | 16 |
| `createBaseline` | 自动选行需加 `record_kind='triple'`，防事件事实冻结进业务基线 | 改 | 16 |
| `readiness.factsCount` | 统计加 triple 过滤 | 改 | 16 |
| `factsForSubject` | 默认排除事件记录（`ambiguity_clarification` 等消费方不受事件污染） | 改 | 16 |
| `simulation._snapshot` | 推演基线只读 triple，事件不得进 diff | 改 | 16 |
| `pipeline._factSnapshot` | 门禁/管线快照只读 triple | 改 | 16 |
| `term_registry.impactOf` | 事件事实是否计入术语引用需明示；默认只计 triple | 改（计数口径写明） | 16 |
| `subject_resolver` | 候选排除 external_key 主体 | 改（gate 传参） | 7 |
| `graph_bridge.registeredTypes/_registeredTypeIds` | 抽取候选含 Event 的租户化 | 改（E3） | 14 |
| `query_normalization`/`answerability` | 不消费事件身份 | 不适用 | — |
| `reconcile._predictSubjects` | 事件对账不走该路径 | 不适用（事件对账独立） | — |
| `shacl_runtime` 的 record_kind 分支 | 需认识 event（或显式跳过） | 改（与 RECORD_KINDS 同步） | 16 |
| `erasure` | 事件主体可被既有面清除 | 登记遗留（清理卡） | — |

### 2.5 决策 D6（评审裁定：全部采纳推荐项）

| 编号 | 结论 |
|---|---|
| D6-A 键承载 | A：单列 v61，合并显式拒（B 一对多键表另卡） |
| D6-B 事件 label | A：key 派生（chunk 文本撞唯一索引，不可行） |
| D6-C 多参与者/时间 | A：qualifier 区分（谓词级 multi_valued 另卡） |
| D6-D 开关默认 | A：off；E2 shadow；E3 才允许 on |
| D6-E 重抽取残留 | A：E2 内对账 retract；孤儿主体登记遗留 |

### 2.6 实施顺序

E1（v61+受控入口+admission 接线/strictTenant/recordKind 守卫+D-24 注册+备份脚本+
红 1–7、15 备份段，约 1.5–2 日）→ E2（事件投影/eventFactContent/断言/对账/读面过滤+
shadow+红 8–13、16，约 2 日）→ E2b（按 `entry:<id>` 最小读面，约 0.5 日）→ E3
（upper-lite 并入 ensureTenantSeeds+registeredTypes 租户化+D-24 on+红 14–15+live-verify，
约 1 日）。准入门：E1 合并前不得开 E2；翻默认另立判据卡。

### 2.7 AH-6 E1 实施记录（2026-12-05，本地 main 未推）

提交 `36647beb3`。落地 v61（external_key+部分唯一索引，callable 迁移）、
`upsertSubject(externalKey=)` 受控入口（严格租户/键比较/event: 保留/label 命中跟随
merge）、`AdmissionRequest` 的 strictTenant/subjectExternalKey/subjectTypeTermId/
rejectOnTripleConflict、RECORD_KINDS 扩 event + 事件谓词守卫、`create_knowledge`
sentinel+tenantExplicit+tenant_explicit（重载保真）、`tenant_scope.requireTenant`、
D-24 登记（默认 off）与 `eventAboxMode`、备份脚本 `scripts/backup_knowledge_db.py`。

红→绿：新增 9 用例首轮 9 failed，实现后 9 passed；受动面 56 passed；A/B 基线两处
预存失败（test_tenantOntology v60 夹具、test_knowledge_import URL 校验）在改动后
失败集一致、新增 0；knowledge 全量首轮 2618 passed/7 failed，5 处由本切片修复。
live-verify（9584 真后端/临时根）：[ERROR] 0、101 路由；user_version=61 且
external_key 列存在；双租户条目 tenant_explicit=true；D-24 读数 mode=off；
备份脚本对活库 returncode 0。

**未实施（E2/E2b/E3）**：事件投影与 eventFactContent、读面过滤、对账、upper-lite
租户播种、D-24 shadow/on、红 #8–#16。E1 只保证显式身份与租户严格性底座。


### 2.8 AH-6 E2 实施记录（2026-12-05，本地 main 未推）

提交 `4588307bf`。新模块 `foundation/event_abox.py`：事件键
`event:{sha16}#c:{index}#s:{sha16}`（完整 chunk 文本）、key 派生 label、
`eventFactContent` 含对象+规范化 qualifier；内容覆盖 8 块抽取预算之外的 chunk；
时间只取可解析绝对日期。D-24 三态（off/shadow/on）：shadow 只计数，on 经唯一咽喉
写 `hasParticipant/hasTime`（record_kind=event、断言 entry 锚+span），重抽取按对象
集合差 retract 消失项。读面隔离：searchableFacts/listSubjects/factsForSubject 默认
排除事件；createBaseline/readiness/simulation._snapshot/pipeline._factSnapshot/TKG
_retractedCount/term_registry.impactOf 只读 triple；新增 findSubjectByExternalKey。

红→绿：新增 8 用例首轮 7 failed/1 passed，实现后 8 passed；受动面 122 passed；
knowledge 全量 2632 passed / 1 failed（唯一失败与基线同一条 test_tenantOntology
v60 夹具），新增 0。live-verify（9585 真后端+确定性抽取桩/临时根）：[ERROR] 0；
on 投影 events=1/participants=2/times=1；普通读面 facts=2 vs includeEvents=5、
subjects=2 vs 3、createBaseline=2；shadow 复跑 5→5 不新增。

**未实施（E2b/E3）**：按 `entry:<id>` 的最小事件读面；upper-lite 并入
ensureTenantSeeds、registeredTypes 租户化、非 default 租户事件、D-24 翻 on 判据。

### 2.9 AH-6 E2b 实施记录（2026-12-05，本地 main 未推）

提交 `e4a3c469f`。`event_abox.eventsForEntry(store, agentId, tenantId, knowledgeId)`
按 `event:{sha256(kid)[:16]}#` 前缀取同租户事件主体，聚合参与者/时间（只 active）、
断言 span；空租户 `requireTenant` 显式拒；未知条目空列表。REST 消费点
`GET /ontology/events?entry_id=&agent_id=`（租户取登录态，entry_id 空 400/422）。

红→绿：读面 4 failed→5 passed（补端点用例）；受动面 46 passed；路由注册/模块
分层 38 passed。live-verify（9586 真后端/临时根）：[ERROR] 0；本租户读回
participants 张伟/李娜、times 2026-12-05、逐事实 span；tenant_other 返回 []。

**未实施（E3）**：upper-lite 并入 `ensureTenantSeeds`、`registeredTypes` 租户化、
非 default 租户事件、D-24 翻 on 判据与 live-verify。

### 2.10 AH-6 E3 实施记录（2026-12-05，本地 main 未推；AH-6 实施收官）

提交 `1e12b1599`（另 `f1bf6a3c5` 修 benchmark 顺序 flake）。`ensureTenantSeeds`
先 `seedBuiltinTerms`（补 `temporal` 等图谱遗留类型）再 `seedUpperLite`，非 default
租户首写即得 Event/hasParticipant/hasTime；graph_bridge 的
registeredTypes/registeredNodeTypes/registeredRelationTypes/_registeredTypeIds/
_typeFromRegistry/extractionPrompt/_relationTermIds 全部按 tenantId 读，抽取
prompt 候选、契约允许集、类型判定与投影统一租户化。

红→绿：新增 3 failed→3 passed；受动面 90 passed；租户/人口/数值 23 passed。
全量 knowledge 2639 passed / 2 failed：一条基线 v60 夹具预存，一条 benchmark
顺序 flake（已 f1bf6a3c5 根修，18 passed×3）；test_graphWalkEvidenceSpan 夹具
由借 default 术语改为登记到条目租户（3 passed）。
live-verify（9587 真后端/临时根，D-24 on）：[ERROR] 0；tenant_ah6_e3 的
Event/hasParticipant/hasTime 均在册；投影 events=1/participants=2/times=1，
3 条事实 tenant_id 全为租户值；GET /ontology/events 本租户返回事件，
default 租户返回 []。

**AH-6 实施边界**：E1–E3 已完成；D-24 仍默认 off，翻 on 判据卡见
`2026-12-05-reference-ah-d24-event-abox-flip-criteria.md`（采样/误生成/延迟/重建/
存储/回滚，本卡不翻默认）。E2b 已提供 entry 级最小读面；
孤儿事件清理与事件→检索融合仍登记后续。

## 3. AH-9-B：租户安全知识包

### 3.1 目标与非目标

**目标**：把"只装结构"的领域包扩成租户安全知识包（术语+事实+向量清单+校验和），
支持企业源迁移/多实例复制；导出/导入均 admin-only（D9-I），导出按登录租户、导入目标
租户显式声明、幂等、全程经 admission 咽喉写入。

**非目标**：不做全库备份/恢复（既有 backup 面不覆盖 knowledge SQLite，全库热备另行立项）；
不搬内部键；不带代码；不改冲突裁决/时效语义（「同三元组异内容」的根因语义卡须在 P3 前
另立，本卡只在导入侧加 strict 拒收）；不做 Studio 概览快照（C 未拍板）；**v1 不携带
derived_by/shared_from/事件 ABox**（导出排除，见 §3.3/§5）。

### 3.2 包格式（版本化、闭集、内容寻址）

单 JSON（导入前有界流式读取，实际字节 >20MB 立即断流拒绝；`maxTerms=5000`、
`maxSubjects=20000`、`maxFacts=20000`），顶层闭集：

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
  "subjects": [{"label": "…", "aliases": ["…"]}],  /* v2 才加 externalKey/type */
  "facts": [{"subjectLabel": "…", "predicate": "…", "object": "…", "content": "…",
             "qualifier": {}, "validFrom": null, "validUntil": null, "category": "…",
             "relationKind": "literal", "recordKind": "triple",
             "sourceCreatedAt": null, "sourceModifiedAt": null,
             "sourceSpan": {"start": 0, "end": 10}}]
}
```

- **formatVersion 1 = subjects 只含 label/aliases（无 type/externalKey）**；
  **formatVersion 2 = subjects 增 `externalKey`、`type` 生效，并要求目标库 v61**。新读端读 v1/v2；旧读端遇 v2 显式
  `formatVersionUnsupported`；**v2 遇 pre-v61 目标库硬拒 `external_keys_unsupported`**
  （不降级、不设 typesSkipped/externalKeysSkipped 死计数）；golden 只覆盖 v1。
  v2 事实不增键字段：事实按 `subjectLabel` 查 `subjects` 段（label→externalKey/type），
  查不到即拒该条（防静默丢键）。
- **字段闭合白名单**：只接受上列字段；`confidence/assertions/assertionCount` 不入包
  （导入后由合成断言重算，回执分栏）；`inventory` 取代 manifest 一词（避免与 D-AH8=A
  批次代际混淆）。
- **摘要口径（R6 单源）**：从 `vector_shard_io` 抽出
  `canonicalJsonDigest(records) -> full sha256 hex`（`sort_keys=True,
  ensure_ascii=False, separators=(",",":")`），`recordsDigest` 改为其 `[:16]`；
  知识包不另造 JSON 规范化。段摘要按稳定键排序（terms 按 termId、subjects 按 label、
  facts 按 `(subjectLabel,predicate,object,qualifier canonical)`）。
  **登记用 `contentDigest`**：对 `{formatVersion, packId, packVersion, license, upstream,
  inventory(tenantId/agentId/sections), terms, subjects, facts}` 取 canonical full 256，
  **排除 `createdAt`、`inventory.vectorManifest`、`inventory.digest`**；其中
  `terms/subjects/facts` **先按稳定键排序**（与段摘要同一排序：terms 按 termId、
  subjects 按 label、facts 按 `(subjectLabel,predicate,object,qualifier canonical)`），
  导出也按同序落数组——打乱输入顺序 digest 不变；同内容隔日重导出必须相等。
  `inventory.digest` 仅作整包完整性读数（可含 createdAt）。
- **不可变登记（D9-G=B）**：v63 表
  `knowledge_pack_registry(pack_id, pack_version, tenant_id, content_digest,
  source_tenant_id, source_agent_id, created_at,
  PRIMARY KEY(tenant_id, pack_id, pack_version))`；同租户同 `(packId,packVersion)`
  的 `contentDigest` 漂移 → 拒绝；同内容跨租户各留一行；来源列记录导出/映射前租户与
  agent（知识包 remap 的可再导出血缘，不写 qualifier.shared_from）。
  **不使用** `ontology_artifacts` 承载知识包。
- **verify 面分离**：新增独立 `verifyKnowledgePack(store, tenantId, packId, packVersion)`
  与端点，查 v63 registry 的 contentDigest；domain pack 的 `verifyPackIntegrity` /
  `_importChecksums` 保持原语义，**不改写**（避免打断既有 C2 校验与测试）。

### 3.3 导出（admin-only，按登录租户，只读）

`POST/GET /ontology/knowledge-pack/export`（P2 落地）：参数 `agent_id`（必填）、
`formatVersion`（1 默认；2 需 v61 且由 admin 显式请求）、`tenant_id`（可选，仅 admin；
缺省登录租户本人）；v1 要求 `role=admin`（D9-I）。v1 不带 externalKey/type（已知损失，
不设 skip 计数）；v2 带二者且要求源库 v61。
租户从请求身份取，admin 跨租户导出必须审计（security + activity 双留痕）。

**快照定位**：只导出 `record_kind='triple'`、当前窗口 active、未 superseded、未 merged 的行；
**显式排除**：过期/未来/墓碑/冲突账、`qualifier.derived_by` 非空、`qualifier.shared_from`
非空、`external_key LIKE 'event:%'` 主体与 `record_kind='event'` 事实。导出回执分栏
`derivedSkipped/sharedSkipped/eventsSkipped/narrativeSkipped`，不静默丢弃。
知识包 remap 不写 `shared_from`（来源进 v63 registry），故从包导入的行可继续导出。
（企业与共享投影迁移在 v1 由企业源重同步，不随包搬迁；登记为已知边界。）

`subjects` 段 v1 只含 label/aliases；v2 才加 externalKey/type；merged 主体不导出。
pre-v61 的 v1 导出不引用 `external_key` 列（按 schema 版本跳过该条件；pre-v61 本无事件
ABox 行）。
事实投影含 qualifier/validity/category/relationKind/recordKind/源钟/sourceSpan。
输出只回下载流或写固定受控目录，**不接受调用方指定服务器绝对路径**；输出前自校验，
失败即 500 不落盘；导出超 20MB/条数预算 → 413 并给计数，不产出半包。

### 3.4 导入（admin-only，目标租户/agent 显式声明，经 admission 咽喉）

请求体：`pack`（单 JSON）、`targetTenantId`（必填）、`targetAgentId`（必填）、
`tenantMapping`（可选 `{"from": <inventory.tenantId>, "to": <targetTenantId>}`；跨租户
必须显式且 from/to 与包/目标逐值相等）。v1 全部 admin-only。

1. **有界读取**：按实际字节累计 ≤20MB（不信 Content-Length），超限立即断流 413；
   解析后条数 ≤ maxTerms/maxSubjects/maxFacts；字段闭集校验。
2. **版本矩阵**：v1 可入；v2 要求目标库 v61，否则**硬拒** `external_keys_unsupported`；
   高版本一律 `formatVersionUnsupported`；不存在“降级跳过键”的回执。
3. **摘要核对**：整包+段，不符拒收点名段（按 §3.2 canonical 单源）。
4. **保留键/qualifier 白名单**：`derived_by/shared_from` 在包内出现即拒（**导入器不写
   shared_from**，remap 来源进 v63 registry）；`event:` namespace 的 externalKey 拒；
   有 `qualifierSchema` 的谓词只许 schema 键，无 schema 走保留键黑名单（导入器自做严格
   判定，**不依赖** validation 的 warning）。
5. **租户判定**：包 tenant ≠ 目标 → 默认拒 `tenant_mismatch`；admin 显式
   `tenantMapping{from,to}` 精确映射才允许；映射来源写 v63 registry 的
   `source_tenant_id/source_agent_id`，审计双留痕（security + activity），**不写
   `qualifier.shared_from`**（保证导入行可再次导出，A→B→C 不断链）。
6. **术语先于事实**：在目标租户读取现有 term 定义与包内逐项比较，产出 `termsConflicts`
   （规范化定义不一致）；然后 `seedMissing` 只补缺失。**本步必须在预检/写入之前**，
   否则 v2 的 type 预检会报未登记、事实会以 `unregistered` 免检绕过域/值域校验。
7. **预检（诚实语义，同一外层 `store.batchScope()`）**：
   - 基线加载与 `findFactByContentKey` **同口径**（含 superseded 行）的目标
     `(targetTenantId,targetAgentId)` 三元组/content_key 映射，再叠加包内行；
   - 同三元组同内容 → `factsDeduped`，**整行跳过、不进 admitBatch**（不挂 importer
     断言、不重算本地 confidence）；
   - 同三元组**不同内容** → 拒该条 `tripleConflicts`；
   - 同内容跨三元组 → 拒该条 `contentConflicts`；
   - **registry 漂移预检**：读 v63 既有 `(tenant,packId,packVersion)` 行；contentDigest
     不同 → 整包拒，**零写入**。
8. **写入**：`subjects` 段先 `upsertSubject(externalKey=..., typeTermId=...)`（v2 且 v61；
   v1 无键无 type，不设 skip 计数）；类型预检以第 6 步 seed 后的 registry 为准
   （`Event` 不在包内）。v2 事实按 `subjectLabel` 从 subjects 段查 externalKey；查不到
   即拒该条（不静默丢键）。事实逐条构造 `AdmissionRequest`：`tenantId=targetTenantId`、
   `agentId=targetAgentId`、`strictTenant=True`、`rejectOnTripleConflict=True`、
   `recordKind="triple"`；断言模板（`actorType="importer"`、
   `actorId="pack:<packId>@<packVersion>"`、`mediumRef` 同、`statementText`、可选
   `sourceSpan`）；`activityKind="import"`、
   `activityBasis="knowledge-pack:<packId>@<packVersion>"`。每事实一条 activity
   （批量共用 activity 的 close 覆盖问题留后续卡，不在本卡改 lineage）。
   经 `admitBatch` 写入：同一外层事务+每条 SAVEPOINT，坏行 findings 继续。
9. **导入 profile 的一致检查**：`productionAdmissionGate(store, profile="pack_import")`
   ——同一咽喉、同一写路径；profile 显式声明关闭段/内联步骤：`conflict_judgement`、
   `state_supersede`、`state_window_reject`、`state_machine_validation`（规则/函数引擎
   本就不装）。`admit()` 的 `pendingSegments()` 按 profile 计算，关闭段不再触发
   `AdmissionSegmentMissing`；`_judgeConflicts`/`_supersedeStateTransition`/
   `_rejectNonEffectiveWindow` 在该 profile 下短路。回执 `conflictJudgement="skipped"`；
   导入事实不与本地自动 supersede；冲突留给后续正常写入/人工处置（登记已知边界）。
   **竞态兜底**：`rejectOnTripleConflict=True` 时，在 `findFactByContentKey` 之前完成
   主体解析并读行比较既有三元组/content_key——同内容跨三元组或同三元组异内容抛专用
   异常（该条 finding 计入对应冲突栏），防预检/写入竞态；非导入路径保持原去重顺序。
10. **登记**：v63 registry 的 INSERT 与 facts/subjects 写入在**同一外层 `batchScope()`**
    内，任何漂移/失败整体回滚；成功后才提交，中断导入不登记、重导幂等可复现。
11. **导入后**：`dropScope(targetTenant,targetAgent)` 并记指标。
12. **回执**：`{termsAdded, termsConflicts, subjectsAdded, factsAdded, factsDeduped,
    tripleConflicts, contentConflicts, remapped, checksumOk, conflictJudgement}`
    （derived/shared/event 是导出侧排除计数；v1/v2 硬拒矩阵下不存在 typesSkipped/
    externalKeysSkipped）。

### 3.5 开关、指标与回滚

`NEUROVA_ONTOLOGY_KNOWLEDGE_PACK=off|export|full`，登记 **D-25**：
`homeModule="neurova.knowledge.ontology.domain_pack"`、`readoutRef="knowledgePackMode"`、
`declaredDefault="off"`；同步 DEFAULT_OFF_FLAGS、`TICKET_FLAG_IDS`、fresh-process 默认态
参数与非法值回落用例。off＝全拒（诚实 4xx）；export＝只读导出；full＝导入开闸
（admin 门+审计）。导出/导入端点统一调用 `knowledgePackMode()`，不二次读 env。
指标 `knowledge_pack={exports,imports,facts_added,facts_deduped,triple_conflicts,
content_conflicts,checksum_failures,tenant_remaps,bytes_in_max}`——进程级去标识聚合，
不含包名/主体/事实文本。回滚：开关回 off；已导入行按既有面处置；v63 表只增不删。

### 3.6 红绿灯（16 格）与 R5 处置表

1 roundtrip **可移植字段**逐值相等（terms/subjects 无键 v1、facts 三元组/qualifier/窗口/
源钟/span），零新增；confidence/assertions 不入包、由合成断言重算，**不承诺相等**；
2 篡改 inventory → 整包摘要拒；3 篡改 facts → 点名段拒；4 包 tenant X/目标 Y/非 admin
→ `tenant_mismatch`；5 admin 精确映射 → 成功+v63 registry 来源行+双审计有行（不写
shared_from，导入后可再导出）；6 AST 守卫（禁 `store.upsertFact`/`writeTriple`/直 INSERT）
+导入行带 `pack:` 断言；7 同三元组异内容/同内容跨三元组 → 拒收
`tripleConflicts/contentConflicts`，deduped 行不进 admitBatch（不改本地断言/confidence），
绕过预检直接 admit 同内容异三元组仍被兜底拒；
8 包内 `derived_by/shared_from`/未知 qualifier 键 → 拒；9 v1 golden 可导、v2 需 v61、
高版本显式拒；10 facts 顺序打乱计数、段摘要与 contentDigest 一致；11 过期/未来/merged/derived/shared/
event/narrative 不导出且回执分栏；12 v2 externalKey 与本地冲突显式报错、type/aliases
保留；v2+pre-v61 硬拒（无 skip 计数）；13 中断重导可复现；14 字节/条数超限硬拒
（导入导出双向）；15 三态+admin-only 导出/导入+跨租户导出审计行；16 v63 registry
同版本 contentDigest 漂移拒且**零新增**、同内容隔日/打乱顺序重导出相等、同内容跨租户两行。

| 命中点 | 处置 |
|---|---|
| `INSERT INTO knowledge_facts`（仅 `knowledge_facts.py` 一处） | 不改，导入不直写 |
| `upsertFact(`（admission 正路） | 导入经 admission；strict 标志在其上游判 |
| `admitBatch(` | 导入复用；逐条 SAVEPOINT 语义不变 |
| `seedMissing(` | 术语仍用；冲突比较由导入器另做 |
| `ontology_artifacts` | **不用于知识包**（D9-G-B） |
| `verifyPackIntegrity` | 保持 domain pack 原语义，不改；新增独立 `verifyKnowledgePack` 查 v63 registry（P3） |
| `rdf_import` 边界形态 | 只复用「请求边界+拒收」思路；上限改为有界流式双判 |
| `enterprise/registry.ingestBatch` | 不复用（冲突/共享语义不同）；断言/血缘形状参考 |
| `domain_pack.importDomainPack` | 不复用（只装结构）；term 闭合字段参考 |

### 3.7 先比后合（R7）与决策 D9

与既有四族比对：①`ontology/export/`（JSON-LD 已导 facts 但用内部 subject_key，不可移植；
复用导出编排思路，不另造图遍历）；②`rdf_import.py`（复用请求边界/上限/DOCTYPE 拒收形态，
格式不同不合并；上限实现改为有界流式）；③企业同步/共享投影（已是"源行→AdmissionRequest
→admitBatch"迁移管线且带 shared_from：复用断言构造与血缘形状，但 v1 包不携带 shared 行）；
④`narratives.py` JSON 迁移（复用幂等/计数形态）。结论：知识包是文件格式+导入编排，
不新建事实存储、不新建第二套摘要。

| 编号 | 结论 |
|---|---|
| D9-A 包载体 | A：单 JSON |
| D9-B 向量清单 | A：只装 engine 诊断，导入统一本地重建+记指标 |
| D9-C 跨租户导入 | A：显式 `tenantMapping{from,to}`+审计引用（admin-only）；来源进 registry，不写 shared_from |
| D9-D 开关默认 | A：off |
| D9-E 原子性 | A：admitBatch 单事务+坏行 findings 继续 |
| D9-F 导入期推导 | A：禁用；扩展为 rule/function/conflict 均不装（profile=pack_import） |
| D9-G 登记落点 | **B：v63 knowledge_pack_registry**（contentDigest+source_tenant/source_agent；A 全局 artifact 面跨租户泄漏，评审否决；v62 已被三元组身份迁移占用） |
| D9-H 兼容方向 | A：新读端读旧包、旧读端显式拒新包（v2） |
| D9-I 权限 | 新增：v1 导出/导入均 admin-only；普通用户自助导出留后续卡 |

### 3.8 实施顺序

P1（包格式 v1/闭集/canonical 256 摘要/兼容矩阵/有界读取+红 2/3/9/10/14，约 1–1.5 日）→
P2（导出：快照排除/ subjects 段/源钟/下载流/admin 权限+红 11/15，约 1 日）→ P3（导入：
预检/断言/租户与 agent 判定/映射/批量/v63 registry/verify 修复/strict 标志+红
4–8/12/13/16，约 2–2.5 日；**须在 AH-6-B E1 之后**才启 v2 字段）→ P4（向量重建/
dropScope+D-25/指标+live-verify，约 0.5–1 日）。**准入门**：P1 校验器未过红绿不开 P2；
P3 前须完成「同三元组异内容」根因语义卡（`2026-12-06-reference-ah-same-triple-content-semantics.md`，已裁 A 三元组身份，2026-12-06 落地 v62）；registry 迁移顺延 v63。

### 3.9 AH-9 P1 实施记录（2026-12-05，本地 main 未推）

提交 `a6a631e78`。新模块 `ontology/knowledge_pack.py`：formatVersion 1/2 矩阵、
顶层/术语/主体/事实/段字段闭集、event 记录与 `event:` 键拒收、canonical 256
摘要（`contentDigest` 排除 createdAt/vectorManifest/inventory.digest；`packDigest`
含 createdAt）、20MB 实际字节有界读取、terms/subjects/facts 限额与 count/sha256
双重校验。`vector_shard_io` 抽出 `canonicalJsonBytes/canonicalJsonDigest`，
`recordsDigest` 改为其 `[:16]`（摘要单源）。REST 消费点
`POST /ontology/knowledge-pack/validate`（admin，有界读取：200/413/400）。

红→绿：6 用例首轮全红→6 passed；受动面 51 passed（矢量索引/对拍/benchmark/
路由注册/模块分层）。live-verify（9588 真后端/临时根）：[ERROR] 0；合法包
validate 200（formatVersion=1，counts 各 1）；篡改 facts → 400
`checksum_mismatch:facts`；本地 contentDigest 与端点一致。

**未实施（P2–P4）**：导出快照/下载流/admin 权限；导入预检/断言/tenantMapping/
v63 registry/verifyKnowledgePack；向量重建/D-25/live。P2 出口前不写导入编排。

### 3.10 AH-9 P2 实施记录（2026-12-05，本地 main 未推）

提交 `f21808152`。`buildKnowledgePack` 在生产读面做快照：terms 字段投影、
subjects v1 label/aliases 或 v2 externalKey/type、facts 只取当前 active triple，
逐条排除 `qualifier.derived_by/shared_from`，sourceSpan 取断言；事件主体/事实、
叙述行排除并回执 `derivedSkipped/sharedSkipped/eventsSkipped/narrativeSkipped`；
seal+validate+20MB 预算自校验。`GET /ontology/knowledge-pack/export` admin-only，
tenant 默认登录态、admin 可显式跨租户，每次导出落 `knowledge_pack_export` 活动
（target_tenant/cross_tenant/digest/stats）；下载流带 Content-Disposition 与
digest 头。另修 P1 零计数误判（count=0 不再被 `or -1` 当缺失）。

红→绿：3 用例首轮全红→3 passed；P1+P2 合计 9 passed；受动面 54 passed。
live-verify（9589 真后端/临时根）：[ERROR] 0；admin 导出 200（formatVersion=1，
terms/subjects/facts=37/1/1；stats derived=1/shared=1/events=3）；普通用户 403；
跨租户导出 200 且 `knowledge_pack_export` 活动有行。

**未实施（P3–P4）**：导入预检/断言/tenantMapping/v63 registry/verifyKnowledgePack；
向量重建/D-25/live。P3 前须完成「同三元组异内容」根因语义卡立项。

### 3.11 AH-9 P3 实施记录（2026-12-06，提交 `2b2380b33`，本地 main 未推）

根因语义卡已裁 D-S1=A（三元组身份）/D-S2=认 dedupe；`v62` 已由该卡占用，
知识包登记表顺延到 **v63**。新增 `ontology/knowledge_pack_import.py`：

- `precheckPack` 只读：格式/摘要校验→目标租户与 agent 必填→跨租户仅
  `tenantMapping{from,to}`→术语 kind/label 冲突→按目标库三元组 dedupe→
  同 content 异三元组计 `contentConflicts` 拒收；包内重复按同规则处理。
- `importKnowledgePack`：预检失败整包不写；术语 `seedMissing`、主体
  `upsertSubject(externalKey,type)`、事实统一经 `productionAdmissionGate(
  profile="pack_import")` + `admitBatch`；同事务写 v63
  `knowledge_pack_registry`（tenant/pack/version 主键 + content_digest +
  source_tenant/source_agent + 源术语快照 terms_json）；registry 摘要漂移整包回滚。
- `pack_import` 关闭 `conflict_judgement`/`forward_chaining`（冲突裁决、
  推导、函数引擎不装），回执显式 `conflictJudgement=skipped`；保留键
  `derived_by/shared_from` 或超出谓词 `qualifierSchema` 的事实跳过并计
  `factsSkippedReserved`。`rejectOnTripleConflict=True` 在写入行处兜底
  预检/写入竞态（同 content 异三元组整条拒收，不折回也不新建）。
- 新增 `POST /ontology/knowledge-pack/import`（admin）：信封
  `{pack,targetTenantId,targetAgentId,tenantMapping}`，20MB 有界读取；
  跨租户/remap 落 activity 与 security 双审计，回执含 terms/subjects/facts
  计数与 `contentDigest`。
- 新增 `GET /ontology/knowledge-pack/verify`（admin）：按租户/包/版本查登记，
  以源术语快照 + 源身份归一重建包后比摘要，返回 `ok/drift/missing` 与
  `termsDrift`。domain pack 的 `verifyPackIntegrity` 原语义不动。

红→绿：`test_knowledgePackImport.py` 首轮 1 failed/3 passed（预检 baseline
键未归一，`assert 0 == 1`）；verify 首版比较目标库全量术语，`assert 'drift'
== 'ok'` → 改为源术语快照归一后 **9 passed**；`test_tripleIdentitySemantics.py`
3 passed（含写入期竞态兜底）；相邻面 A/B 基线 41 passed、本批 41+ 零新增失败。
live-verify（9590 临时数据根，v63）：导入 200（remapped=true、factsAdded=1）、
verify `ok`（双摘要相等、termsDrift=[]）、异租户 verify `missing`、无凭据导入
401、重导 `factsAdded=0/factsDeduped=1/subjectsAdded=0`、同版本异内容
`pack_registry_drift` 400 且租户事实数仍 1；registry 行 source_tenant=tenant_ah9_src、
security/audit 与 knowledge_activities 均有行。生产 9527 重启后 `[ERROR]` 0、
`user_version=63`、verify 路由 200（未登记包 `missing`）。

### 3.12 AH-9 P4 实施记录（2026-12-06，提交 `b2c1670be`，本地 main 未推）

- **D-25 三态开关**：`domain_pack.knowledgePackMode()` 读
  `NEUROVA_ONTOLOGY_KNOWLEDGE_PACK`（off|export|full，unset/非法回落 off）；
  `defaultOffFlags` 名册增 D-25、`test_defaultOffFlagRegistry` 同步在册项与默认态。
  知识包四个端点统一走 `_requireKnowledgePack(action)`：off 全拒；export 放
  validate/export/verify、拒 import；full 全放。生产 9527 以
  `NEUROVA_ONTOLOGY_KNOWLEDGE_PACK=full` 启动，保留现有功能；新部署默认 off。
- **指标**：`core/metrics.py` 增进程级去标识计数——
  `neurova_knowledge_pack_{exports,imports,facts_added,facts_deduped,
  triple_conflicts,content_conflicts,checksum_failures,tenant_remaps}_total` 与
  `..._bytes_in_max`；导入成功按回执计数，校验失败按 `checksum` 归类，
  导出成功计数。不含包名/主体/事实文本。
- **索引重建**：`POST import` 成功后以 `_dropKnowledgePackScope` 调
  `get_ontology_vector_index().dropScope(targetTenant,targetAgent)`，删除目标
  作用域主体/事实分片，下一次检索按新事实重建；失败不阻断导入，但回执
  `indexDrop.error` 与日志同时点名（不静默）。
- **回滚**：开关回 off；已导入行与 v63 registry 保留（只增不删）。

红→绿：新增 `test_knowledgePackMode.py` 7 个用例（默认/非法回落、三态活值、
门矩阵、mode off 在读取请求体前即 403、导入/导出/checksum 指标增量）；
D-25 在册守卫与四端点既有用例同步设定 full 后 56 passed。
live-verify（9590 临时数据根）：off 档 verify/import 均 403
`knowledge_pack_disabled`；export 档 import 403、export 200；full 档导入 200
（factsAdded=1/remapped=true）、verify `ok`、导入前预置的主体/事实分片文件
被 dropScope 删除（活验 `ls` 无匹配；回执 `indexDrop` 由单测钉为
`{"files":1}`）、`/metrics` 读数
`exports=1/imports=1/facts_added=1/checksum_failures=1/tenant_remaps=1/
bytes_in_max=1291`；提交同版本篡改包 400 `checksum_mismatch:facts` 且计数 +1。
临时数据根已删除。

**AH-9 P1–P4 收官**；后续只剩新部署默认 off 的运维口径与推送。

## 4. 共同租户硬约束与教义对照（§3.1 / R1–R7 一次说清）

| 面 | 判据 |
|---|---|
| 事件/主体 | 外部键唯一含 tenant；事件路径只认显式 tenant、缺失不落 default；strictTenant 在内容去重前拒空白 |
| 事件读面 | 事件 record_kind/type 单一判据，默认读面全部排除；显式 includeEvents 才读 |
| 包导出 | admin-only；tenant 默认登录租户、admin 可显式跨租户+审计；agent_id 必填；导出排除 derived/shared/event；包导入行可再导出 |
| 包导入 | admin-only；targetTenantId/targetAgentId 显式；跨租户仅 `tenantMapping{from,to}`+双审计；来源进 registry（不写 shared_from）；v63 登记按租户 |
| 读路 | 一律 `currentFactWhere`+`tenant_sql_where`；`tenant_sql_where("")` 不过滤 → 入口先拒空租户 |
| 测试 | 每卡每格含跨租户用例；两卡 live-verify 均双租户互不串 |

教义：R1 两卡均在身份/租户/冲突的生产点（`upsertSubject`/admission 咽喉）修复，
不在消费端补判空；R2 一律显式 ValueError/4xx 点名，不吞不降级；R3 红绿灯先红后绿；
R4 真后端+临时根（AH-6 用确定性抽取桩；AH-9 roundtrip/双租户/篡改/开关三态）；
R5 逐项处置表+AST 守卫；R6 外部键/事件编码/摘要/租户解析/播种均单点，不造第二套；
R7 复用 SubjectResolver/admission/断言证据面/企业共享血缘/既有导出导入形态，两卡间
显式依赖顺序（无环）。

## 5. 不照搬清单（合并）

不引入 manifest/generation 批次语义（inventory 只是段清单）；事件身份不依赖文本；
不装内部键/原始向量/断言/confidence；不做包内 tenant 覆盖；不新增第二套相似度/解析器/
摘要/迁移体系；不修 attributes 断头（登记后续）；事件事实不混入普通查询/AH-5/投影/向量/
TKG；知识包 v1 不携带 derived_by/shared_from/事件 ABox，企业与共享投影迁移由源重同步
（登记为已知边界）；v1 不携带 externalKey/type（v2 才带，且 pre-v61 硬拒）；知识包 remap
不写 shared_from（来源进 v63 registry，保证 A→B→C 可连续导出）；不做"事件即条目"或包即
第二事实存储。
