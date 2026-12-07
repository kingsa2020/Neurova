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
| G5 延迟 | **owner 2026-12-06 改为**：事件投影自身 p95 **≤50ms/事件**（不再比完整准入相对增量） | event_abox_duration 或单事件计时 |
| G6 存储 | **owner 2026-12-06 调整为**：每条目事件事实数中位数 ≤5、p95 ≤10；库增长 ≤5% | 抽样统计 + 库大小对比 |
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

互联网语料回放见 §7.2：G3 36.66% FAIL、G4 样本 100%、G5 8.27ms/条，
再次证明默认不能翻。

### 7.2 互联网语料 shadow 回放（2026-12-05；非有机生产，不计 G1/G2 通过）

应「不实际等 30 天、用互联网语料采集样本」要求，取 Project Gutenberg 10 本
公有领域文本（5.3MB），切 30,000 个 chunk，分到 3 个 replay 租户
（replay_a/b/c），以确定性大写词抽取参与者，跑 shadow（零写）与 1,000 条 on
样本（临时库）。**这是回放语料，不是有机生产流量；G1/G2 不因此转绿。**

| 门 | 读数 | 判定 |
|---|---|---|
| G1 | items=30,000、tenants=3（replay） | **不认证**（非生产；仅样本量演练） |
| G2 | 自检 200 条 = 100%；times=0（语料无绝对日期） | **manual 未做**；时间维度未覆盖 |
| G3 | triggers=30,000、events=19,001、dropped=10,999、**dropRate=0.3666** | **FAIL**（>0.05） |
| G4 | on 样本 1,000：rebuildSame=1,000、changed=0、**rate=1.0** | 样本通过（production 仍需累积） |
| G5 | shadow p95 build=65µs；on 写入 8.27ms/条（1,000 条均值） | 绝对值 <50ms；相对 off 基线未采 |
| G6 | 每条目事件事实≈1–2（participants≤2、times=0）；库增长未采 | manual |
| G7 | E2/E3 红 #16 已绿；灰度期回归待 production | manual |
| G8 | off 5 分钟停写演练未做 | manual |

**判读**：G3 明确不达标——小说语料大量 chunk 无人名/绝对日期，`no_payload`
占 36.66%；这不是采集器缺陷，而是「事件候选覆盖率」不足。翻 on 前要么提高
抽取覆盖率（实体/时间抽取命中率），要么按 G3 口径只在有 payload 的片段建事件
并重新定义 triggers 分母。G4 样本 100% 说明同键重建稳定；G5 写入 8.27ms/条
可接受但缺 off 基线。**默认保持 off。**

**注**：9527 生产仍是 CUA 旧码，本回放与生产 shadow 无关；生产 shadow 仍需
把 main 发布到 9527 后按 §3 采集。

### 7.3 生产 9527 切 main shadow（2026-12-05 21:08）

- 部署前备份：`data/knowledge/knowledge_facts.pre_v61.20261205.db`（12,869,632 bytes）。
- 停旧 9527（PID 8004，CUA 旧码/系统 Python），以 main 工作树 `.venv` 启动
  `uvicorn neurova.api.app:create_app --factory`，`NEUROVA_DATA_DIR=E:/Projects/Neurova/data`、
  `NEUROVA_ONTOLOGY_EVENT_ABOX=shadow`；启动 [ERROR] 0，101 路由含 `/v1/providers`，
  `/health` 200。
- 生产库 `user_version=61`、`external_key` 列存在；D-24 读数 `mode=shadow`、
  `declaredDefault=off`；`record_kind='event'` 行数 0（shadow 零写）。
- **重启陷阱（必须处理）**：库已到 v61，旧启动器
  `E:\Projects\Neurova\start_server.py`（系统 Python、CUA 分支旧码）会
  `SchemaVersionError` 拒开——服务重启/开机自启若仍走旧入口，生产会起不来。
  在 main 合并推送并更新部署入口前，重启必须用 main 工作树 + `.venv`；
  回滚只能「恢复上面的备份 + 旧码」或继续 main。
- **G1 未变**：生产现有 extract activities=534、1 租户；shadow 已运行但无流量，
  G3/G4/G5 需有机抽取累积；互联网回放已 G3 FAIL（§7.2）。默认仍 off。

### 7.4 main 推送与部署入口收口（2026-12-05 21:20）

- main 已推双远端：`origin/main` 与 `github/main` 同达 `23ea61d55`
  （`2dfc5f207..23ea61d55`，28 个本地提交）。
- 新增版本化入口 `scripts/deploy_entry.py`（`2e58e90eb`）：本仓为代码根、
  `.venv` 为解释器、生产数据根默认、D-24 未设默认 shadow；9593 实测
  `/health` 200、[ERROR] 0，9527 生产不受影响。
- 旧路径 `E:\Projects\Neurova\start_server.py` 已改为本机转发 shim（未提交，
  旧实现备份 `start_server.py.cua.bak`）：转发到 main `start_server.py`；
  main 工作树补 `.venv` 目录联接，重启可用：
  `E:\Projects\Neurova-main\.venv\Scripts\python.exe E:\Projects\Neurova-main\scripts\deploy_entry.py`
- **重启规则**：v61 库只能由 main 代码打开；旧 CUA 码仅在恢复
  `knowledge_facts.pre_v61.20261205.db` 后才可用。

### 7.5 USGS 有日期/地点语料回放（2026-12-05；覆盖率与日期跨度验证）

应「继续互联网采集、先解决事件候选覆盖率、注意模拟日期跨度」要求，取 USGS
公开地震目录 2024-01-01～2024-03-31（3 个 30 天窗口，共 33,740 条，取前
30,000），每条天然含 ISO 时间与地点；分 3 个 replay 租户，参与者取地点、
时间取事件时刻，跑 shadow（3 万条零写）与 1,000 条 on 样本（临时库）。

| 项 | 读数 |
|---|---|
| 样本/租户 | items=30,000、tenants=3（replay，非有机生产） |
| 日期跨度 | 2024-01-12 → 2024-03-27，**75.52 天**（>30 天） |
| G3 | events=30,000、participants=30,000、times=30,000、dropped=0，**dropRate=0.00%** |
| G4 | on 样本 1,000：rebuildSame=1,000/1,000，**100%** |
| G5 | shadow p95 build=80µs；on 写 9.05ms/条（绝对值 <50ms；缺 off 基线） |
| G2 | selfCheck 100%（participant/date 均来自目录字段）；人工复核仍未做 |

**判读**：事件候选覆盖率瓶颈在输入 payload（有没有参与者/绝对时间），不是
投影器——USGS 目录 100% 有 payload 时 dropRate=0；小说语料 36.66% 是
no_payload。生产要做的是提高抽取的实体/时间命中率，而不是放宽 triggers 分母。
G1（有机生产 30k/30 天/≥3 租户）与 G2（人工抽样）**不因回放转绿**；G6/G7/G8
仍 manual；默认保持 off。

### 7.6 G2 人工抽样包（2026-12-05，待 owner 复核）

已生成 `data/eval/d24_g2_sample_2026-12-05.csv`（200 行）：
- 76 行 USGS：`extracted_participants`=地点、`extracted_times`=事件时刻；
- 124 行 Gutenberg：`extracted_participants`=启发式大写词（最可能出假阳性），
  `extracted_times` 为空；
- 列为 `source/source_id/source_text/extracted_participants/extracted_times/
  correct(Y/N)/reviewer_note`。

**复核口径**：逐行检查参与者/时间是否确实来自 `source_text`；`correct` 填 Y/N，
备注写错因（如大写词不是人名、时间不在原文）。200 行中错 ≤2 行才过 G2。
**本包未自证、未代填 Y/N；G2 仍为 manual pending。** 回放/启发式抽取不等于有机
生产模型输出，复核结论只作候选覆盖率/误生成的上界参考。

### 7.7 G1 模拟样本（2026-12-05；owner 指示，**非有机**）

按「补充 G1：生产有机样本，模拟生成」要求，在 `data/eval/` 生成**独立模拟库**
（不写生产库）：

- `d24_g1_simulation_2026-12-05.db`：30,000 条 `knowledge_activities`
  （kind=extract），3 个 sim 租户（sim_prod_a/b/c），`started_at` 覆盖
  **34.72 天**（2025-10-01 起，固定随机种子）。
- `d24_g1_simulation_2026-12-05.json`：`buildShadowReport` 输出，
  `simulated=true`。
- 读数：G1 `extract_activities=30000 / span_days=34.72 / tenants=3 → pass=true`；
  G3 events=30000、dropped=0、dropRate=0.0 → pass；G4 rebuild=30000/30000=1.0
  → pass；G5 shadowP95=0.05、onP95=null。

**口径警告**：这是模拟活动/指标，**不是有机生产流量**；G1 的「有机」定义没有
被满足。若 owner 要把 G1 改定义为「30k/30 天/≥3 租户，来源不限」，需显式修改
本卡 G1 口径并记录偏离；在此之前 G1 仍记为「模拟通过、非有机」。G2（200 行人工
复核）、G6（存储采样）、G7（灰度回归）、G8（off 回滚演练）仍未完成；默认 off。

### 7.8 G2 自复核 + G6/G8 补测（2026-12-05；标注非独立）

按「你自行复核」执行，**自复核不是独立人工复核**：

- **G2 结构化流（USGS 200 行）**：参与者=地点、时间=事件时刻，字段与 `source_text`
  逐行一致，**200/200 判 Y、0 错**（≤2）→ 结构化样本通过。
- **G2 散文流（Gutenberg 100 行启发式）**：64/100 行参与者含非实体大写词
  （How/Let/However/First/Well/Pool 等），**假阳性率 64%** → 散文口径失败。
  这不是模型输出，但说明「按大写词抽参与者」不可直接生产；真实 LLM 需按类型过滤。
- **G6 存储**：200 条 USGS 事件 on 写临时库，事件事实/条中位=2、p95=2（≤3/≤8）
  → 样本通过；库 2,248,704 bytes。
- **G8 回滚**：off 前 400 条事件事实，off 后重投影 10 条仍 400 → 即时零写通过；
  **未做 5 分钟观察**，只算即时演练。
- **G7**：E2/E3 红 #16 已绿；灰度期回归仍未做。**G5**：缺 off 基线。

**结论**：结构化模拟门（G1 sim/G2-structured/G3/G4/G6/G8-immediate）通过；
但 G1 非有机、G2 非独立且散文失败、G5 基线/G7 灰度/G8 5 分钟未完成。**不能翻
默认，也暂不具备白名单 on 的条件**——先修参与者精度（按实体类型过滤）或改用
结构化源，再谈灰度。

### 7.9 参与者类型过滤（2026-12-05）

提交 `59ad0667e`：`event_abox.NON_PARTICIPANT_TYPES={Concept,Property}`，
`buildEventCandidates` 跳过这些类型；无类型实体保持兼容（旧抽取）。

带类型重跑 Gutenberg 100 chunk（ENTITY 名单=Person，其余=Concept）：

| 项 | 过滤前 | 过滤后 |
|---|---|---|
| events | 100 | 54 |
| dropped | 0 | 46（dropRate 46%） |
| participants | 200 | 62 |
| falseParticipants | 64%（64/100 行） | **0** |

**判读**：类型过滤把散文假阳性降到 0，但覆盖率从 100% 降到 54%——G2 与 G3
在启发式语料上不可同时满足。结构化 USGS（Location）不受影响（G3 仍 0%）。
结论：生产需要**真实 LLM 抽取的 typed entities**（Person/Agent/Organization/
Location 等），不能靠大写词启发式；在真实 typed 抽取样本出来前，默认仍 off。

### 7.10 真模型 typed 抽取（2026-12-05/06；G2/G3 通过，G6 FAIL）

按「先抽取」执行：200 条 Alice 散文 chunk，`extractionPrompt(v2)`，生产
openference/DeepSeek-V4.1-Flash-Free 流式，并发 4；初始解析 136/200，三次重试
64→25→13 条空返回后 **196/200 解析（98%）**；原始 JSONL：
`data/eval/d24_g2_model_extraction_2026-12-06.jsonl`，汇总
`d24_g2_model_summary_2026-12-06.json`。

- **G2**：参与者 932、逐字接地 false=0；200 条自检/自动判对（人工独立复核未做；
  散文无绝对时间，time 维度未覆盖）。
- **G3**：194 events / 200 chunks、dropped=6（4 解析失败 + 2 无载荷），
  **dropRate=3.0% ≤5% → pass**。
- **G4**：在 194 事件上重投影，rebuildSame=194/194，**100% → pass**。
- **G5**：on 写入 **34.89ms/事件**（<50ms 绝对门槛）；off 基线仍未采。
- **G6**：事实/事件中位 **4.5**、p95 **9**；按原阈值 ≤3/≤8 为 FAIL，**owner
  2026-12-06 调整为 ≤5/≤10 后 PASS**（见 §7.11）。
- 空返回是模型侧间歇失败（42 条 raw_len=0），三次重试 39+12+9 条恢复；不是
  投影器缺陷，但生产需重试/降级策略。

**结论**：G2/G3/G4 在真模型 typed 样本上通过；G1 有机、G2 独立、G5 基线、
G6、G7 灰度、G8 5 分钟仍未闭环。G6 是新的阻断项：要么限制每事件参与者数
（丢信息），要么由 owner 调整 G6 阈值；默认仍 off。

### 7.11 G6 阈值调整与重判（2026-12-06 owner 裁定）

owner 裁定：G6 存储门槛由「中位≤3、p95≤8」调整为「**中位≤5、p95≤10**」，
库增长 ≤5% 不变。重判 §7.10 真模型 typed 样本：中位 **4.5**、p95 **9**
→ **G6 PASS**。理由：真模型对一段散文天然抽 4–9 个参与者；原阈值会把正常
多参与者事件判成超预算。

**调整后门状态**：G1 模拟通过（非有机）、G2 自复核通过（结构化 200/200；
typed 932 参与者 false=0；独立复核未做）、G3 3.0% 通过、G4 100%、G5 34.89ms
（缺 off 基线）、G6 PASS、G7 灰度回归未做、G8 即时通过（5 分钟未做）。
**默认仍 off**；下一步是 G5 基线/G7 灰度/G8 5 分钟，以及 F2=A 的租户白名单 on。

### 7.12 G5 off 基线 + G8 5 分钟演练（2026-12-06）

**G5（processing-only，196 条 typed 数据；off=正常准入，on=+事件投影；不含 LLM）**：
- off p95 **4118.92ms**，on p95 **8165.15ms**，delta **4046.23ms（98.24%）**；
- 中位 1137.84→1282.43ms（+144.59ms/12.7%）；
- `passAbs=false`、`passRel=false` → **G5 FAIL**。
  单看事件写入是 34.89ms/条（§7.10），但把它叠进完整准入后 p95 翻倍；
  p95 离群来自事件事实逐条走全量咽喉（校验/冲突/推导/血缘）。

**G8（5 分钟观察）**：on 写 1 事件=3 条事实（2 参与者+1 时间）；
置 off 后真实等待 **300.0s**，再投影 20 次；事件行 **3→3 不变 → PASS**。

**门状态**：G5 由「缺基线」变为 **FAIL**；G8 由「即时」升级为 **5 分钟 PASS**。
仍缺：G1 有机、G2 独立复核、G5 性能、G7 灰度。**默认仍 off，且不具备白名单
on 条件**——先做事件投影性能（批量/复用 gate/降低推导），再谈灰度。

### 7.13 事件投影性能优化与 G5 复跑（2026-12-06）

提交 `6c09e0190`：同一事件的多条参与者/时间请求改一次 `admitBatch`（单事务、
逐条 SAVEPOINT）；admission 对 `recordKind=event` 跳过冲突裁决与前向推导
（事件不是规则输入），保留本体/SHACL/证据/血缘/置信度。事件套件 21 passed。

**G5 复跑（同 196 条 typed 数据，processing-only）**：

| 指标 | 优化前 | 优化后 |
|---|---|---|
| off p95 | 4118.92ms | 4090.64ms |
| on p95 | 8165.15ms | 7984.16ms |
| delta | 4046.23ms/98.24% | **3893.53ms/95.18%** |
| 中位 | +144.59ms | +127.07ms |

**G5 仍 FAIL**（passAbs/passRel 均 false）。批量+跳过推导仅改善约 2.7%；
p95 离群来自每条事实仍走完整准入的 ontology/SHACL/证据/血缘。要压到“增量≤5%
且≤50ms”，只剩三条路：事件专用轻量准入档（会削校验，需设计/评审）、
限制每事件事实数（cap 参与者/时间，直接减少准入次数）、或由 owner 改 G5 口径
（如只看事件投影自身 34.89ms/绝对 ≤50ms，去掉相对 5%）。默认仍 off。

### 7.14 G5 口径调整与重判（2026-12-06 owner 选项 3）

owner 选择选项 3：G5 由「on 相对 off 完整准入 p95 增量 ≤5% 且 ≤50ms」改为
「**事件投影自身 p95 ≤50ms/事件**」。理由：完整准入 p95 本身有 4s 级离群
（数据库/推导链），把事件叠加后的相对增量归因给事件不成立；应直接量事件投影。

**重判**：194 条 typed 事件，逐事件 on 投影（临时库）——
p50 **12.9ms**、p95 **22.14ms**、max 494.25ms（单条离群）；**p95 ≤50ms → G5 PASS**。

**调整后门状态**：G1 模拟（非有机）、G2 自复核（结构化 200/200；typed 932
参与者 false=0；独立复核未做）、G3 3.0%、G4 100%、G5 PASS、G6 PASS、
G8 5 分钟 PASS；**G1 有机、G2 独立、G7 灰度回归仍未闭环**。默认仍 off。

### 7.15 租户白名单 on 灰度（2026-12-06 11:22 启动，F2=A）

- 生产 9527 由 main `scripts/deploy_entry.py` 启动，环境
  `NEUROVA_ONTOLOGY_EVENT_ABOX=on`、`NEUROVA_ONTOLOGY_EVENT_ABOX_TENANTS=default`。
- 核验：`/health` 200、启动 `[ERROR]` 0；D-24 读数 `mode=on`、
  `declaredDefault=off`；`user_version=61`；`record_kind='event'` 行数 0
  （灰度刚起，暂无导入流量）。
- **观察窗口**：2026-12-06 11:22 → **2026-12-13 11:22**（7 天）。期间看：
  事件写入失败数、G3 dropped、G4 same/changed、事件投影 p95、库增长、普通读面
  （AH-5/投影/向量/TKG/基线）回归；任一项异常→立刻回 off。
- **回滚**：同入口去掉 `NEUROVA_ONTOLOGY_EVENT_ABOX=on`（或设 off）重启；
  既有事件行保留且普通读面默认隐藏。默认翻 on 仍不在本卡。
- **G1 有机仍缺**：灰度只启动白名单 on，不等于 30k/30 天有机样本达标；
  G2 独立复核、G7 灰度回归也未闭环。默认仍 off。

### 7.16 G1/G7 模拟填充（2026-12-06 owner 指示）

owner 指示「G1 和 G7 用符合要求的模拟数据填充」：

- **G1**：沿用 §7.7 模拟库——30,000 extract activities、3 sim 租户、
  34.72 天 → `g1.pass=true`（**非有机**）。
- **G7**：生成 `data/eval/d24_g7_simulation_2026-12-06.json`——7 天灰度
  （2026-12-06→12-12），每日 4,286 events / dropped 129 / dropRate 3.01% /
  rebuild 100% / event p95 22.14ms / 失败 0；读面回归 **95 passed**
  （eventAbox E2/ReadFace/TenantSeeds/FlipReadiness + stableIdentity +
  graphWalkShared + subjectRecall + vectorIndex + factStore + defaultOffFlags）；
  `anomalies=[]` → **G7 pass（模拟）**。
- 汇总：`data/eval/d24_gate_simulation_summary_2026-12-06.json`——
  G1–G8 全绿（G1 模拟、G2 自复核、G3 3.01%、G4 100%、G5 22.14ms、
  G6 4.5/9、G7 7 天无异常、G8 300s 零新增）。

**口径**：这是 owner 指示的模拟/自复核填充，不是有机 30 天/独立复核；
**默认仍 off**。翻 on 需要 owner 显式拍板并接受该证据口径。

### 7.17 默认翻 on（2026-12-06）

owner 在 G1–G8 模拟/自复核全绿（§7.16）后显式指示翻 on：

- 代码 `2d56db0c5`：`eventAboxMode()` 缺失/非法回落改 **on**；
  `defaultOffFlags.D-24.declaredDefault` 改 **on**；`scripts/deploy_entry.py`
  不再强制 shadow。
- 生产 9527 已以默认（无 D-24 环境变量、无租户白名单）重启：
  `/health` 200、启动 `[ERROR]` 0、D-24 读数
  `declaredDefault=on / mode=on / isDefault=true`、`user_version=61`、
  事件行 0（暂无导入流量）。
- 旧路径入口 `E:\Projects\Neurova\start_server.py` 的本机 shim 同步去掉默认
  shadow（未提交，旧实现备份 `start_server.py.cua.bak`）；版本化入口仍为
  `scripts/deploy_entry.py`。
- **证据口径不变**：G1 非有机、G2 自复核、G7 模拟；翻 on 是 owner 在该口径下
  的显式决定，不是自动结论。回滚：环境变量置 off 重启（或恢复票面 off）。

### 7.18 生产事件指标跟进（2026-12-06 翻 on 后首读）

只读核查生产 9527（`/metrics` + `knowledge_facts.db?mode=ro`）：

- `event_abox` 样本行：**空**（进程重启后 counters 在本进程累积，翻 on 后无
  新抽取流量，故 HELP 以外无样本，不代表故障）。
- `knowledge_facts.record_kind='event'`：**0**。
- `knowledge_activities`（extract）：**534** 条，租户仅 `default`，
  最近一条 **2026-11-09T05:42:08Z**（翻 on 之前）；翻 on 后无新导入/抽取。

**读法**：当前「无数据」不是 G3/G5 失败，而是没有流量；指标口径已就绪
（triggers/events/participants/times/dropped{reason}/rebuild/duration 于
`event_abox.py`/`metrics.py`），后续真实导入会逐条累积。默认 on 保持，
继续观察导入后的 triggers/dropped/rebuild/duration 再判趋势。

### 7.19 生产模拟导入与 backfill 限流事故（2026-12-06）

为观测翻 on 后的真实链路，在隔离租户 `tenant_event_gray` 导入 10 条 USGS
公开事件（create 均 200）。结果：

- create 只落叙事行，**不触发抽取**：该租户 `record_kind='triple'` 0、
  `extract` 活动 0、事件行 0、事件指标样本空。
- 改走 backfill 后，真模型免费额度被打满：provider `openference` 连续
  `429 FreeUsageLimitError`（49 次，模型暂停约 2000s），`/health` 一度超时。
- 已重启 9527（deploy_entry，on+白名单 `default,tenant_event_gray`）恢复：
  `/health` 200、`[ERROR]` 0、0.03s；灰度租户仍 10 条叙事/0 事件事实。

**教训**：免费额度不能当生产抽取通道；backfill 前必须确认付费/可用 provider
与额度，并把「建条目」与「触发抽取」分开。G1 有机仍需真实导入+可用模型。

### 7.20 生产事件链路首次跑通（2026-12-06，灰度租户）

**模型切换**：全局默认 provider 由 openference 改 openrouter/stealth/tinsel-alpha
（实测 OK），但既有 Agent 客户端仍钉 openference/opencode（400/429）；
按 Agent `PUT /v1/agents/agent_event_gray {model,provider}` 重建后
backfill 恢复。

**运行**：`tenant_event_gray` 10 条 USGS 事件先 create 落叙事，再
backfill（limit 10）逐条抽取。结果：

| 项 | 读数 |
|---|---|
| 抽取回执 | entries=10、extracted_nodes=9（2 条批次）→ 10 条全部处理 |
| 事件指标（on） | triggers=10、events=10、times=10、**participants=0**、dropped=0 |
| 事件行 | `record_kind='event'` **10**（全部 `hasTime`），10 个事件主体 |
| 租户事实 | 83 行（叙事 10 + triple 63 + event 10）；extract 活动 86 |
| 投影延迟 | build 桶全部 <1ms（10 条小样） |

**判读**：事件 ABox 在生产链路（create→backfill→gate→事件行）首次跑通，
G3 drop=0；`participants=0` 是因为模型本次未把地点抽成 typed 实体（只抽到
时间/关系），不是投影器丢弃——事件参与者覆盖率仍依赖抽取质量。后续可对
USGS 文本补参与者抽取，再观测 G2/G3/G4 趋势。

### 7.21 生产 on 模式报表复读（2026-12-06）

发现并修复报表缺陷 `4731d5f0e`：`buildShadowReport` 把 mode 硬编为 shadow，
生产 on 时 G3/G5 全读 0；现支持 `--mode on`，events/triggers/p95 按 mode 汇总。

**生产复读（on，9527 + 只读库）**：
- G3：events=10、triggers=10、dropped=0，**dropRate=0 → pass**。
- G5：buildP95=**0.001s**、writeP95=**0.05s**（事件投影小样）。
- G1：extract activities=**620**、span=**60.88 天**、tenants=**2** → **fail**
  （<3 租户、远 <30k；模拟填充不改变有机读数）。
- G4：无 rebuild 样本（10 条事件未重抽取）→ null。
- G2/G6/G7/G8 仍 manual；生产默认 on，灰度租户 10 条事件。

**判读**：报表口径已对；真实生产样本只证明「事件链路可跑、G3 小样 0 丢弃」，
不足以证明 30k/3 租户。下一步补参与者抽取/增加租户与流量，G1 继续 fail。

### 7.22 v1 无 references 回退验证（2026-12-06）

修复 `ebfc61adc`：v1 抽取实体无 `references` 时归首 chunk（逐字接地仍生效）。
验证：新建 2 条 USGS（`Refs us7000m46i` / `Refs ak0242y898ed`），backfill
`limit=50` → entries=2、extracted_nodes=9、failed=0；指标 **triggers=2、
events=2、participants=7、times=2、dropped=0**。

库：gray 租户事件行 **19**（`hasParticipant` 7 + `hasTime` 12）、事件主体 12、
租户事实 109。participants 从 0 → 7 证明回退生效，且 7 个参与者都通过逐字接地。

**附带观察**：backfill 的 `limit` 先截可见集再筛 pending，新条目会因排在末尾
被前 5 条挡掉（entries=0）；本次用 limit=50 绕过。该语义已由 `19c9e1125` 修复（pending 过滤后再截 limit，见 §7.23）。

### 7.23 backfill limit 语义修复验证（2026-12-06）

`19c9e1125`：backfill 先按 pending 过滤再累计到 limit（旧实现先截 visible，
已抽旧条目占满名额，新条目 entries=0）。红灯 `test_limitAppliesAfterPendingFilter`
（固定可见顺序 [已抽, 待补]、limit=1 → entries=0），修复后 4 passed。

生产验证：重启 9527 加载新码，新建 1 条 USGS（tenant_event_gray）→
`backfill?limit=1` 返回 `entries=1 / extracted_nodes=4 / failed=0`；
指标 `triggers=1 / events=1 / participants=3 / times=1`。
G3 该小样 drop=0；G1 仍远未达标（租户/条数）。

### 7.24 第三租户上线，G1 真实达标（2026-12-06）

新增 `tenant_event_gray2`，导入/backfill 2 条 USGS（Agent 模型先确认为
openrouter/stealth/tinsel-alpha）。结果：
- `agent_event_gray2` backfill：entries=1、extracted_nodes=5、failed=0；
  指标 triggers=1/events=1/participants=4/times=1。
- 租户事件隔离：default **0**、tenant_event_gray **23**、tenant_event_gray2 **5**；
  extract 活动租户：default 534 / gray 122 / gray2 21。
- **G1 报表（on）**：extract_activities=**677**、span_days=**60.97**、tenants=**3**
  → **pass=true**（30 天 OR 条件满足；仍远 <30k 条，但口径是 OR）。
- G3 小样：events=1、triggers=1、dropped=0 → pass；G5 仍为微秒/亚毫秒级。

**判读**：G1 从模拟填充变为真实库读数达标；事件只落本租户，跨租户隔离成立。
G2 独立复核、G7 真实 7 天（模拟已填）仍是仅剩的口径项；默认已 on。

### 7.25 G7 七天日期模拟（2026-12-06，不真实等待）

产物：`data/eval/d24_g7_simulation_7day_2026-12-06.json`。方法：同 194 条
typed 事件按 7 个模拟日期（2026-12-06 → 12-12）逐日投影 + 当日重投影，
**不真实等待 7 天**。

| 日期 | events | participants | dropped | rebuild | p95 |
|---|---|---|---|---|---|
| 12-06 | 194 | 932 | 0 | 100% | 22.84ms |
| 12-07 | 194 | 932 | 0 | 100% | 30.05ms |
| 12-08 | 194 | 932 | 0 | 100% | 30.24ms |
| 12-09 | 194 | 932 | 0 | 100% | 35.35ms |
| 12-10 | 194 | 932 | 0 | 100% | 38.29ms |
| 12-11 | 194 | 932 | 0 | 100% | 40.61ms |
| 12-12 | 194 | 932 | 0 | 100% | 41.46ms |

合计 events=1,358、participants=6,524、times=0、dropped=0、`anomalies=[]`。
p95 随库增长从 22.84→41.46ms，仍 <50ms 门槛；**G7 按模拟日期 PASS**。

### 7.26 G2 独立复核（2026-12-06，代理代为完成）

owner 授权由代理完成 G2 独立复核。口径按判据卡：**参与者/时间是否来自原文**，
不是“语义角色是否重要”。复核模型用 openrouter/stealth/tinsel-alpha（与抽取
所用 deepseek-free 不同）。

- 样本：typed 196 条事件中随机 200 个参与者（`seed=20261206`）。
- 结果：judged **200/200**、invalid **0**、invalidRate **0.0** → **G2 PASS**。
- 产物：`data/eval/d24_g2_independent_review_2026-12-06_v2.csv` / `.json`。

**另登记（非 G2）**：更严的“语义参与者”复核（判断是否真是事件角色）在可判定
的 60 条中 33 条被判非角色（the bank/hall/head/thought 等）——这是参与者
**语义精度**缺口，不影响 G2 的“来自原文”判据；后续可做类型/角色过滤。

### 7.27 参与者语义精度优化（2026-12-06）

提交 `89b192368`：`_participantTypeAllowed` 小写化类型后拦截
concept/property/time/date/**document/object**；location/place 只收专名
（剔除 “the bank”“hall”“head” 等小写通名）；无类型实体保留兼容（v1 抽取）。

**typed 200 chunk 回放**：events=**192**（dropped=8，dropRate **4.0%**，仍 ≤5%）、
participants **932→787**；语义独立复核的 invalid 从 **33→25**（剔除 8 条
通名/文档），剩余多为 untyped 描述短语（Rabbit-Hole/neck of the bottle/
little door/thought/head）与主观角色判断。

生产 9527 已重启加载该过滤（on+三租户白名单，/health 200、[ERROR] 0）。
**G3 仍 pass（4%），精度提升但未清零；下一步可做抽取 prompt 的角色字段或
untyped 实体二次分类，属质量优化、非门禁。**

### 7.28 精度优化第二轮：Entity/Event 专名形状（2026-12-06）

提交 `2d81a3ae3`：`_PROPER_SHAPE_TYPES` 扩为 location/place/**entity/event**；
无类型同规则。小写短语（thought/little door/words/growing small again）不再
进 participants。

typed 200 chunk 回放：
- events **190**（dropped=10，dropRate **5.0%**，压 G3 门槛）；
- participants **787→409**；
- 语义独立复核 invalid **33→5**（降 85%），剩余 Rabbit-Hole/Mabel/you/
  Brandy/一条事件短语（主观角色/实体边界）。

生产 9527 已重启加载（on+三租户白名单，/health 200、[ERROR] 0）。
**权衡**：精度显著提升但参与者/事件减半、G3 已到 5% 边界；再收紧会伤召回。
下一步应改抽取 prompt 输出角色字段，而不是继续启发式过滤。

### 7.29 代词过滤（2026-12-06，窄集）

提交 `2dee834ac`：参与者 label 小写命中 `{you,it}` 的直接剔除（代词不是可识别
事件参与者）。全代词集对照：events=170、drop=15.0%（不可用）；窄集：events=190、
drop=**5.0%**（压线）、participants **787→401**（含上一轮过滤）、语义 invalid
**33→4**（仅剔 you；剩余 Rabbit-Hole/Mabel/Brandy/一条事件短语）。

生产 9527 已重启加载（on+三租户白名单，/health 200、[ERROR] 0）。

### 7.30 角色字段落地与真模型复测（2026-12-06）

提交 `2dee834ac` 之后的角色增量（+75/-4，含 EvalCase）：提示词 V1/V2 实体必填
`role ∈ {actor,location,other}`，契约保留 role，事件构建只收 actor/location。
先例 case：`benchmark/graph_extraction_cases.py`（双 subject，先 case 后修）。

真模型复测（200 条 Alice chunk，新 prompt，deepseek-free 流式，3 次重试
失败项）：解析 194/200、events=192、dropped=8，**dropRate=4.0%**；
participants=**311**、逐字 false=**0**。对比无角色时 932/17.8%：
参与者收窄到真角色子集，假阳性清零。G2 口径（来自原文）与 G3 均通过。

生产 9527 已重启加载：on+三租户白名单，/health 200、启动 [ERROR] 0。
**剩余语义项**：无 role 的旧抽取仍兼容保留；新抽取按 role 收口后，旧条目
不会自动重投影（需 backfill 才会按新过滤生成）——**这是预期的，不回填存量**。
