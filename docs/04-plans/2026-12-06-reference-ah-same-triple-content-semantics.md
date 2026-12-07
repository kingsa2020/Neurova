# reference_ah 根因语义卡：同三元组异内容 / 同内容异三元组

> **状态：已裁定并实施（2026-12-06：D-S1=A 三元组身份，D-S2 导入认 dedupe）。**
> 来源：AH-9 P3 准入门（合并立项 v6 §3.8）与 AH-11 后续；
> 关联 `2026-12-03-reference-ah-ah6-ah9-identity-knowledge-pack-plan.md` §1/§3.4。

## 1. 问题（代码证据）

当前事实层同时用了两套身份口径，互相打架：

- **content 先查**：`admission.admit()` 在身份消解前按
  `(agent, tenant, content_key)` 折回 `findFactByContentKey`——同内容异三元组时，
  新行不写，旧行被挂断言并重算 confidence（B 类丢失）。
- **三元组唯一**：`upsertFact()` 命中 `(subject, predicate, object, qualifier_hash)`
  后直接返回旧 `fact_id`，**不比较 content**——同三元组异内容时新内容只变成
  一条断言（C 类丢失）。
- 冲突判官只管同 (主体, 谓词, qualifier 组) 多 object，两条丢失路径都不会成账。

生产库抽样（2026-12-06，`knowledge_facts.db` 只读）：733 条事实，
`content_key` 空 0、同 content 多三元组 **0** 组、同三元组多 content **0** 组。
——存量无历史包袱，但语义不定，导入/抽取迟早踩中。

## 2. 选项与影响面

### A. 三元组身份（推荐）
`(subject, predicate, object, qualifier_hash)` 是事实身份，content 是证据文本：
- 同 content 异三元组 → **新行**（先消解主体再判重，不再跨三元组折回）；
- 同三元组异 content → **同一行追加断言**（证据累积），content 保持首版；
- 叙述记录（`documented_as`）保持“内容即身份”特例，不动。
影响：`admission` 的去重检查必须后移到身份消解之后；`upsertFact` 不再先查
content_key（或查到三元组不一致就放行新建）。存量已无碰撞，迁移成本 0。

### B. 内容身份（全局 content_key 优先）
同 content 恒同一行（现状的折回语义），同三元组异 content 视为新版本/reject：
- 要改 admission + upsertFact 两处，并让冲突判官接管同三元组异内容；
- 影响面覆盖所有调用方（160+ 处），叙述记录与普通事实口径再次分裂。

### C. 复合身份迁移
三元组+content_key 联合唯一：一行一个版本。新查唯一索引 v62+回填；
影响面最大，且与现在 `ux_fact_triple` 的单事实语义冲突，不推荐。

## 3. AH-9 导入连带裁定

在 A 下，v6 预检口径需修正：
- 同三元组异 content → `factsDeduped` + 断言追加（**不是** reject）；
- 同 content 异三元组 → 包内/目标库冲突 `contentConflicts` 拒收该条；
- `rejectOnTripleConflict` 作为导入严模式保留（A 下默认关），
  只有在导入端要求“精确文本复刻”时才开，并计入回执。

## 4. 实施（批后）

1. admission：`strictTenant` 校验后、去重之前先 `_resolveSubject`；
   去重条件改为「content_key 相同 **且** 三元组相同」；
2. `findFactByContentKey` 失败/异三元组时走正常写入；
3. 红灯：同 content 异三元组 → 两行；同三元组异 content → 一行两断言；
   导入包同三元组异 content → deduped；跨三元组同 content → conflicts；
4. live-verify：双租户同 content 不同三元组互不折回。

## 5. 待裁定

- **D-S1**：采 A（推荐，三元组身份）还是 B/C？
- **D-S2**：AH-9 导入在 A 下认 dedupe（推荐）还是保留 reject 严模式？
- **D-S3**：是否顺带修 `findFactByContentKey` 的全局语义（建议是，
  否则 admission 仍需在调用点重复判三元组）。

## 6. 实施记录（2026-12-06，v62）

提交 `2dee834ac` 之后的增量（admission + upsertFact + v62）：
先红（同 content 异谓词折回第一行）→ 实现后双租户/异三元组均新行。

- v62 删 `ux_fact_agent_content_tenant` 部分唯一索引（普通索引保留）；
- `KnowledgeFactStore.qualifierHashOf/factSameTriple` 单源；
  `upsertFact` content 命中先比三元组，竞态回退按三元组查赢家；
- admission 非 narrative 先消解再判重（同 content 且同三元组才折回），
  narrative 保持内容键不变；
- 红绿：`test_tripleIdentitySemantics` 2 passed；准入相邻面 59 passed；
  生产 9527 重启后 `user_version=62`、content 唯一索引消失、健康 200、
  双租户隔离库实测 sameTenantDiffTriple/otherTenantSeparate 均 true。

**AH-9 P3 解锁**：导入按 A——同三元组异 content 记 `factsDeduped` 并追加断言，
不再走 `tripleConflicts` reject；同 content 异三元组才进 contentConflicts。

## 7. AH-9 P3 落地（2026-12-06，v63）

`knowledge_pack_import.py` 按本卡执行：预检先比目标库三元组（同三元组即 dedupe），
再按归一 content 判跨三元组冲突；导入事实统一经 `admission` 咽喉的
`profile="pack_import"`（关闭冲突裁决/推导/函数引擎，保留身份消解与租户/证据校验），
并以 `rejectOnTripleConflict` 兜底预检与写入之间的竞态。v63
`knowledge_pack_registry` 与事实写入同事务，存源摘要/源身份/源术语快照；
`POST /knowledge-pack/import` 与 `GET /knowledge-pack/verify` 已完成真后端活验。
红→绿与端点收口见 `2026-12-03-reference-ah-ah6-ah9-identity-knowledge-pack-plan.md`
§3.11。
