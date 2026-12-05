# reference_ah D-24 翻 on 判据卡：事件 ABox 从 off 到默认 on 的可测门槛

> **状态：判据 v2（2026-12-05 owner 拍板 F1=收紧一档、F2=A；翻 on 前置已落
> `1056358ed`；默认仍 off，待 shadow 采集过 G1–G8）。**
> 来源：主计划 `2026-12-02-reference-ah-ontology-population-retrieval-plan.md` §14.5；
> AH-6 合并文档 `2026-12-03-reference-ah-ah6-ah9-identity-knowledge-pack-plan.md`
> §2.2(e)/§2.10。AH-6 E1–E3 已实施，D-24（`NEUROVA_ONTOLOGY_EVENT_ABOX`）仍默认 off；
> 翻默认是行为变更，必须先满足本卡的采集与阈值。

## 1. 目标与非目标

**目标**：把"事件 ABox 默认开"从主观判断变成可复核的读数门槛：先 shadow 采集，
用误生成率、键冲突率、重建一致率、延迟与存储预算五组判据决定是否翻 on；翻 on 后
保留一键回 off 的逃生路径与演练记录。

**非目标**：本卡不改默认值、不改事件检索融合（另卡）、不做事件清理；不把 shadow
读数当生产正确性证明（合成/单租户样本只作排除性判据）。

## 2. 现状与缺口（2026-12-05 复核）

- D-24 已有三态读数 `graph_bridge.eventAboxMode()`（off/shadow/on，非法回落 off），
  名册 `defaultOffFlags` D-24 默认 off；E2 已有
  `neurova_event_abox_{events,participants,times,retracted}_total{mode}` 与
  `neurova_event_abox_dropped_total{reason}`（进程级去标识聚合）。
- **缺口 1（已闭环，`1056358ed`）**：`neurova_event_abox_duration_seconds{mode,phase}`
  已落（build/write 两段；off 不埋、shadow 记 build、on 记 build+write）。
- **缺口 2（已闭环，`1056358ed`）**：`NEUROVA_ONTOLOGY_EVENT_ABOX_TENANTS`
  逗号白名单；mode=on 时未列租户跳过（回执 skippedTenant + dropped
  reason=tenant_not_whitelisted），空集合=不限制。指标仍不带租户（脱敏），
  采样租户清单由运维登记。
- **缺口 3（已闭环，`1056358ed`）**：重抽取按 active 参与者/时间集合比较，
  回执 `rebuildSame/rebuildChanged` 并落
  `neurova_event_abox_rebuild_same_total{outcome}`。
- **仍缺**：30k 条/30 天 shadow 实测数据本身（G1）；本卡不预跑生产 shadow。
- 现有保障：事件 `record_kind='event'` 默认读面隔离；E2/E3 红 #8–#16 已绿；
  D-24 off 零写、shadow 零写有单测。

## 3. 采集方案（翻 on 前置，按顺序）

1. **P0 延迟埋点**：在 `projectEventAbox` 的构建/写入两段计时，落
   `neurova_event_abox_duration_seconds{mode,phase}`（phase=build|write），
   off 不埋（零开销）；补单测：off 不产生样本、shadow/on 有样本。
2. **Shadow 运行**：`NEUROVA_ONTOLOGY_EVENT_ABOX=shadow`，选至少 3 个租户
   （含 default 与两个非 default）、覆盖 **≥30,000 个抽取条目或 ≥30 天**，以先到者
   为准；shadow 期间不写事件行。
3. **读数汇总**（运维脚本/查询，不新增第二指标体系）：
   - `triggers`：调用投影次数；`events/participants/times` 候选计数；
   - `dropped_invalid{reason}`：tenant_missing/no_payload 等；
   - `rebuild_same`：同 `(entry,chunk,sha16)` 重抽取得到相同键与相同对象集的次数；
   - `duration p50/p95`（build/write 分栏）；
   - 抽样 200 条事件人工核对参与者/时间是否来自原文（误生成率分母）。
4. **On 灰度**：仅在影子判据全过后，按租户白名单置 on（当前实现无白名单，
   本卡要求先加 `NEUROVA_ONTOLOGY_EVENT_ABOX_TENANTS` 或按部署分批），
   观察 7 天无回归再谈默认 on。

## 4. 判据（proposed，待 owner 拍板）

| 判据 | 门槛（建议） | 口径/证据 |
|---|---|---|
| G1 样本量 | **≥30,000 条目或 ≥30 天；≥3 租户** | shadow 运行记录 + 租户清单 |
| G2 误生成率 | 人工抽样 200 条中"参与者/时间不在原文"**≤1%（≤2 条）** | 抽样表 + 双人复核 |
| G3 丢弃率 | `dropped_invalid / triggers` ≤5%，且 tenant_missing 必须为 0（有显式租户才跑） | 指标读数 |
| G4 键冲突/重复 | 同键异 label/type 的 ValueError 率 ≤0.1%；同 `(entry,chunk,sha16)` 重建一致率 ≥99% | 日志/活动 + `rebuild_same` |
| G5 延迟 | on 的 p95 增量 **≤ 基线 p95 的 5%**，且绝对值 **≤50ms/条目** | duration 直方图（off 基线同批采集） |
| G6 存储 | 每条目事件事实数中位数 ≤3、p95 ≤8；库增长 ≤5% | 抽样统计 + 库大小对比 |
| G7 读面 | E2/E3 红 #16（普通查询/AH-5/投影/向量/TKG/基线/readiness）全绿；on 灰度期无新增失败 | 测试与回归记录 |
| G8 回滚 | off 后 5 分钟内不再新增事件行；回滚演练记录（含已写事件仍隐藏） | 演练日志 |

**任一门不达标 → 保持默认 off**；只允许"按租户白名单 on"作为过渡，不翻默认。

## 5. 翻 on 与回滚

- 翻默认只改 `defaultOffFlags.D-24.declaredDefault` 与 `eventAboxMode` 的默认回落，
  同批更新名册测试 fresh-process 参数、主计划与 0-index；**不在本卡改代码**。
- 回滚：环境变量置 off（或删默认）即停写；既有事件行保留且读面默认仍隐藏；
  不删除、不重写历史；回滚后 24h 内观察抽取成功/延迟回到基线。
- 不可逆点：on 期间产生的事件主体/事实进入底座；off 只是停写，不回滚既有行；
  需要清理另立卡。

## 6. 决策与执行顺序

- **D24-F1（2026-12-05 已拍板：收紧一档）**：G1 ≥30k 条/30 天；G2 ≤1%；
  G5 p95 ≤5%/50ms；其余沿用 §4。
- **D24-F2（2026-12-05 已拍板：A）**：先 `NEUROVA_ONTOLOGY_EVENT_ABOX_TENANTS`
  白名单 on 7 天，无回归再改默认。B（直接翻）否决；C（永不翻）未采纳。
- 执行：前置埋点已落 `1056358ed` → shadow 采集（G1–G8）→ 报表 → 白名单 on 7 天
  → 若全过，另批改默认+名册+文档+回归；本卡不预写翻转代码。

## 7. 实施记录（2026-12-05）

`1056358ed`：metrics 增 `event_abox_duration_seconds{mode,phase}` 与
`event_abox_rebuild_same_total{outcome}`；`projectEventAbox` 计时与集合比较
（回执 rebuildSame/rebuildChanged）；`eventAboxTenants()` 白名单
（`NEUROVA_ONTOLOGY_EVENT_ABOX_TENANTS`，on 时未列租户 skippedTenant +
dropped reason）。红 3→绿 3、受动面 49 passed；9590 活验：二次投影
rebuildSame=1、tenant_b skippedTenant=1 零写入。**默认仍 off**，待 shadow 数据；报表与生产现值见 §7.1。

### 7.1 Shadow 报表与生产现值（2026-12-05）

`44e354fb5` 落 `event_abox_shadow` + `scripts/event_abox_shadow_report.py`：
解析 /metrics 文本与只读事实库（mode=ro，不触发迁移），自动判 G1/G3/G4/G5，
G2/G6/G7/G8 明示 manual；空数据为 unknown，不冒充 pass。

**生产现值（9527 + 生产 data/knowledge/knowledge_facts.db 只读）**：
G1 `extract_activities=534`、`span_days=33.84`、`tenants=1` → **pass=false**
（30 天已过，但 <3 租户且远 <30000 条）；G3/G4/G5 全为 null——9527 跑的是
CUA 分支旧码，未含 AH-6 E2/E3，D-24 shadow 事实上未启动；G2/G6/G7/G8 manual。
**结论：G1–G8 不能在本轮跑满；需先把 main 发布到生产并重启为 shadow，再积累
≥3 租户流量/30 天；默认保持 off。**
