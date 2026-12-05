# reference_ah D-24 翻 on 判据卡：事件 ABox 从 off 到默认 on 的可测门槛

> **状态：判据提案 v1（2026-12-05），待 owner 拍板；本卡不翻默认。**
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
- **缺口 1（阻断翻 on）**：没有延迟读数。shadow 只计数，无法回答"开事件后抽取
  慢多少"；翻 on 前必须先落 `neurova_event_abox_duration_seconds`（直方图或
  p50/p95 摘要），并区分 off/shadow/on。
- **缺口 2**：没有按租户的采样口径。计数器刻意不带租户（脱敏），但翻默认会
  影响所有租户；判据需要"抽样租户清单 + 每租户最小样本量"，由运维从
  `knowledge_activities` 按 activity_basis=ah6-event-abox 汇总，不把租户写进指标。
- **缺口 3**：没有重建一致性的生产读数。现有单测覆盖同 chunk 幂等，但没有
  shadow 期"同条目重抽取键/事实集一致率"的统计；需在 shadow 回执/日志中加
  `rebuild_same` 计数或离线脚本核对。
- 现有保障：事件 `record_kind='event'` 默认读面隔离；E2/E3 红 #8–#16 已绿；
  D-24 off 零写、shadow 零写有单测。

## 3. 采集方案（翻 on 前置，按顺序）

1. **P0 延迟埋点**：在 `projectEventAbox` 的构建/写入两段计时，落
   `neurova_event_abox_duration_seconds{mode,phase}`（phase=build|write），
   off 不埋（零开销）；补单测：off 不产生样本、shadow/on 有样本。
2. **Shadow 运行**：`NEUROVA_ONTOLOGY_EVENT_ABOX=shadow`，选至少 3 个租户
   （含 default 与两个非 default）、覆盖 ≥10,000 个抽取条目或 ≥14 天，以先到者为准；
   shadow 期间不写事件行。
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
| G1 样本量 | ≥10,000 条目或 ≥14 天；≥3 租户 | shadow 运行记录 + 租户清单 |
| G2 误生成率 | 人工抽样 200 条中"参与者/时间不在原文"≤2%（≤4 条） | 抽样表 + 双人复核 |
| G3 丢弃率 | `dropped_invalid / triggers` ≤5%，且 tenant_missing 必须为 0（有显式租户才跑） | 指标读数 |
| G4 键冲突/重复 | 同键异 label/type 的 ValueError 率 ≤0.1%；同 `(entry,chunk,sha16)` 重建一致率 ≥99% | 日志/活动 + `rebuild_same` |
| G5 延迟 | on 的 p95 增量 ≤ 基线 p95 的 10%，且绝对值 ≤100ms/条目 | duration 直方图（off 基线同批采集） |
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

- **D24-F1（待拍板）**：阈值是否采用 §4 建议值（推荐采用；改动需说明理由）。
- **D24-F2（待拍板）**：灰度方式——A（推荐）先租户白名单 on 7 天再翻默认；
  B 直接翻默认（不可接受，无灰度）；C 永不翻默认、只按租户开（保守）。
- 执行：P0 延迟/重建埋点 → shadow 采集 → §4 报表 → owner 按 D24-F1/F2 裁定 →
  （若翻）改默认+名册+文档+回归；本卡不预写翻转代码。
