# reference_ah AH-9-B 立项：租户安全知识包（术语+事实+向量清单+校验和）实施方案

> **状态：立项文档（2026-12-03，待评审）。未过评审前不动生产代码。**
> 来源：`docs/04-plans/2026-12-02-reference-ah-ontology-population-retrieval-plan.md`
> §7 AH-9 与 §10.10 D-AH9 = **B（扩 domain pack 为知识包）**（2026-12-03 用户拍板）。
> 该卡代价标注为"大"（包格式/版本/冲突/安全面），故单独立项、单独评审。

---

## 1. 目标与非目标

**目标**：把现有"只装结构"的领域包（`ontology/domain_pack.py`）扩成**租户安全的知识包**：
`术语 + 事实 + 向量清单 + 校验和`，支持企业源迁移/多实例复制；导出按登录租户、
导入目标租户显式声明（**不允许包内 tenant 冒充导入目标**）、幂等、全程经 admission
咽喉写入。

**非目标**：

- 不做全库备份/恢复（备份走既有 backup 面）；
- 不搬内部键（`subject_key`/`fact_id` 是库内哈希/随机键，跨实例无意义——包里只带
  可移植身份：label/alias/type/external_key（AH-6-B 落地后）+ qualifier）；
- 不带代码、不带可执行内容；包是**数据**，闭集校验、大小上限；
- 不改冲突裁决/时效语义：导入行走既有 admission 与冲突判官，不另造合并规则；
- 只做 B（知识包），C（Studio 概览快照）本卡不做（D-AH9 拍板为 B）。

## 2. 现状证据（file:line 现场核读）

- `ontology/domain_pack.py:1-14`：领域包是数据（`domain_packs/*.json`），只有
  `packId/namespace/basedOn/note/terms`；导入＝`seedMissing` 只补缺、幂等；
- 同文件 `:55-70` `importDomainPack` 已有 **SHA-256 不可变锁定**（漂移显式拒）；
  `:72-85` `packBytes/packChecksum` 是校验和与工件层的既有读法；
  `:87-103` `packAttribution` 已有 license/upstream/version/termCount/SHA-256 归属卡；
- `foundation/knowledge_facts.py`：主体身份 `(agent, tenant, normalized_label)` 哈希
  （`:619-654`），事实行携带 `qualifier_json`/`valid_from`/`valid_until`/`category`；
  admission 咽喉（`foundation/admission.py`）是唯一写入口，租户/身份/冲突/推导
  全链在咽喉内；
- `foundation_schema.py`：版本域现到 **v60**（v60=AH-5 表达式索引）；本卡不新增表
  （知识包是文件格式 + 导入编排，不需要迁移）；
- 租户面：`tenant_sql_where`/`resolve_tenant` 是全仓唯一口径；`domain_packs` 目录
  是进程内置（`_PACKS_DIR`），外部包注入面当前不存在。

## 3. 包格式（版本化、闭集、内容寻址）

### 3.1 文件与清单

单个 JSON 文件（`.json`，上限 20MB），顶层闭集字段：

```json
{
  "format": "neurova-knowledge-pack",
  "formatVersion": 1,
  "packId": "acme.kb",
  "packVersion": "2026.12.1",
  "license": "...",
  "createdAt": "…",
  "manifest": {
    "tenantId": "<导出租户>",
    "agentId": "<导出 agent>",
    "termCount": 12,
    "factCount": 345,
    "vectorManifest": {
      "engine": "<模型身份，如 BAAI/bge-small-zh-v1.5>",
      "dimension": 512,
      "subjectTexts": [{"externalKey": "…", "sha256": "…"}],
      "factTexts": [{"sha256": "…"}]
    },
    "sections": {"terms": {"sha256": "…", "count": 12},
                 "facts": {"sha256": "…", "count": 345}}
  },
  "terms": [ /* 与现有 domain pack terms 同构（termId/kind/label/…） */ ],
  "facts": [
    {
      "subjectLabel": "…", "subjectAliases": ["…"], "subjectType": "…",
      "subjectExternalKey": "…（可选，AH-6-B 落地后）",
      "predicate": "…", "object": "…", "content": "…",
      "qualifier": {}, "validFrom": null, "validUntil": null,
      "category": "…", "confidence": 0.8,
      "sourceSpan": {"start": 0, "end": 10}（可选）
    }
  ]
}
```

- 校验和覆盖 `terms`/`facts` 两段规范化 JSON 的 SHA-256（与 `recordsDigest` 同法：
  `sort_keys` 规范化后取摘要，不另列字段清单）；
- **向量清单不装原始向量**：只装"哪些文本 + 用什么模型算的"。导入端用本地引擎
  重建向量（模型不符/维度不符 → 显式拒收或重建 + 记读数，不静默混用两套向量空间）。
  理由：原始向量绑定模型与精度，跨环境复用是静默错误的温床；本体索引本身可删
  重建（AH-4a-R/§5 已登记）。

### 3.2 版本与不可变

`formatVersion` 演进只增字段不改语义；`packVersion` 由导出方声明。沿用
`importDomainPack` 的 SHA-256 不可变锁定纪律：同一 `(packId, packVersion)` 内容
漂移 → 显式拒绝，需清登记后重导（不静默换版）。

## 4. 导出（按登录租户，只读）

`exportKnowledgePack(store, *, tenantId, agentId, packId, packVersion, ...)`：

- **租户从请求身份取**（`resolve_tenant`），不读包参数；跨租户导出需管理员身份并
  留审计（拒绝普通用户导出他租户数据）；
- 主体/事实经 `listSubjects` + `searchableFacts(tenantId=...)` 读（既有读面单点，
  不新写 SQL）；
- 事实按可移植形态投影（§3.1），内部键不出现；`sourceSpan` 仅透出既有断言字段；
- 输出前自校验（清单与段摘要一致）；写盘路径由调用方指定，禁止路径穿越。

## 5. 导入（目标租户显式声明，经 admission 咽喉）

`importKnowledgePack(store, packBytes, *, targetTenantId, targetAgentId,
actorId, allowTenantRemap=False, remapApproval=None)`：

1. **闭集校验**：`format`/`formatVersion` 白名单、字段集封闭、大小上限、terms/facts
   结构校验；任何不符 → ValueError（点名原因）；
2. **校验和核对**：manifest 段摘要 ≠ 实际段 → 拒收（篡改可检出）；
3. **租户判定（硬约束，§3.1）**：`manifest.tenantId` 与 `targetTenantId` 不一致时
   **默认拒绝**；仅管理员显式 `allowTenantRemap=True` 且 `remapApproval` 携带审计
   依据时允许，并把 `qualifier.shared_from.tenant` 血缘注记写入导入行（复用
   enterprise 共享投影的既有血缘形状）；**包内 tenant 永不冒充导入目标**；
4. **写入**：逐条构造 `AdmissionRequest(tenantId=targetTenantId, agentId=targetAgentId,
   subjectLabel/aliases/type/predicate/object/content/qualifier/validity/...)` 走
   `productionAdmissionGate`——身份消解/冲突裁决/推导观察/租户过滤全部复用咽喉，
   不直接 INSERT；
5. **幂等**：同内容重导 → 咽喉的 `contentKey` 去重命中既有行，零新写入（计数如实）；
   同三元组不同内容 → 既有冲突判官处置，不静默覆盖；
6. **导入后**：本体向量索引删本作用域分片重建（懒增量自愈，`ensure_indexed` 首查即建）；
   返回 `{termsAdded, factsAdded, factsDeduped, conflicts, remapped, checksumOk}`。

## 6. 开关、指标与回滚

`NEUROVA_ONTOLOGY_KNOWLEDGE_PACK=off|export|full`（拟登记 **D-25**）：

- off（默认）：导出/导入均拒绝（诚实 4xx，"通道未启用"）；
- export：只读导出（低风险先行）；导入仍拒绝；
- full：导入开闸（管理端面须 admin 门 + 审计留痕）。
- 指标 `knowledge_pack = {exports, imports, facts_added, facts_deduped, conflicts,
  bytes_in_max, checksum_failures, tenant_remaps}`；
- 回滚：开关回 off 即停用；已导入行是普通事实行，按既有 tombstone/supersede 面处置；
  无 schema 迁移，无不可逆结构面。

## 7. 红绿灯（实施时逐格实证）

红灯（先红）：

1. `test_roundtripExportImportIdempotent`：导出→导入同库 → terms/facts 零新增（幂等）；
2. `test_packChecksumTamperRejected`：篡改 facts 段一个字符 → 拒收 + 点名段；
3. `test_tenantMismatchFailsClosed`：包 tenant X、目标 tenant Y、非管理员 → 拒收；
4. `test_tenantRemapRequiresAdminAudit`：管理员显式映射 → 成功且导入行带
   `shared_from.tenant=y` 血缘注记与审计行；
5. `test_importGoesThroughAdmission`（AST/行为双钉：导入路径不得出现裸 INSERT；
   导入后断言/冲突面与常规写入同形）；
6. `test_vectorManifestModelMismatch`：包模型 ≠ 本地引擎 → 显式拒收或重建并记读数，
   不静默混用；
7. `test_closedSchemaRejectsUnknownFields`：未知字段/超大/异常类型 → ValueError；
8. `test_exportTenantScoped`：普通用户导出只含本租户行；他租户导出需 admin；
9. `test_switchGateOffExportFull`：三态读数（off 全拒、export 只读、full 可导入）。

绿灯：以上全绿 + A/B 零新增失败（共享文件：`domain_pack.py` 或新模块、
`admission.py` 装配、管理端点、`retrieval_metrics.py`、`defaultOffFlags.py`）。

## 8. 租户硬约束对照（计划 §3.1）

| 面 | 判据 |
|---|---|
| 导出 | 租户从请求身份取；包 manifest 必含 `tenantId`；跨租户导出仅 admin + 审计 |
| 导入 | 目标租户显式声明且默认必须等于包 tenant；跨租户仅 admin 显式映射 + 审计 + 血缘注记 |
| 读写 | 全部经 `tenant_sql_where`/admission 咽喉；不新增绕过租户过滤的读路 |
| 测试 | 每格含跨租户用例；live-verify 双租户互不串 |

## 9. 教义对照（R1–R7）

- **R1**：租户/身份/冲突的正确性依赖咽喉——导入在咽喉接线，不在导入器里补一套判空；
- **R2**：校验失败显式 ValueError（点名段/字段），不降级不吞；
- **R3**：§7 九格先红后绿；
- **R4**：真后端 + 临时根：导出→导入 roundtrip、双租户、篡改拒收、开关三态；
- **R5**：`grep -rn "INSERT INTO knowledge_facts"` 确认导入路径零裸写；
- **R6**：包格式/校验和/不可变锁定复用 `domain_pack` 既有实现（`packChecksum` 同法），
  不造第二套摘要口径；租户解析复用 `resolve_tenant`；
- **R7**：不新造事实存储/图；包只是传输格式，库仍是唯一真相。

## 10. 尚未拍板的文档内决策（评审时一并裁定）

| 编号 | 问题 | 选项 |
|---|---|---|
| D9-A | 包载体 | A（推荐）单 JSON 文件（复用 domain_pack 的 JSON+checksum 纪律）；B zip/tar（多文件，复杂化） |
| D9-B | 向量清单形态 | A（推荐）只装文本摘要+模型身份，导入本地重建；B 装原始向量（跨环境静默错误风险，不推荐） |
| D9-C | 跨租户导入 | A（推荐）默认拒 + 管理员显式映射+审计+血缘；B 允许包 tenant 直接覆盖（违反 §3.1，不可接受） |
| D9-D | 开关默认态 | A（推荐）off；B 直接 export 档 |

## 11. 工作量与实施顺序（评审通过后开卡）

| 卡 | 内容 | 预估 |
|---|---|---|
| P1 | 包格式与闭集校验器 + 校验和 + 红绿 1/2/7 | 约 1 日 |
| P2 | 导出（租户面 + 可移植投影 + 红绿 8） | 约 0.5–1 日 |
| P3 | 导入（admission 接线 + 租户判定/映射 + 幂等 + 红绿 3/4/5） | 约 1–1.5 日 |
| P4 | 向量清单与本地重建 + 开关/指标 + 红绿 6/9 + live-verify | 约 0.5–1 日 |

**准入门**：P1 校验器未过红绿不得开 P2；P3 的租户判定用例（3/4）必须先红后绿；
翻 D-25 默认态另立判据卡。

## 12. 不照搬清单

- 不装内部键（subject_key/fact_id）与原始向量；
- 不用包格式当第二套事实存储（导入即普通事实行，库仍是唯一真相）；
- 不做包内 tenant 覆盖导入目标（显式映射+审计才允许）；
- 不引入 manifest/generation 版本语义（D-AH8=A）；
- 不做 Studio 概览快照（C 未拍板）。
