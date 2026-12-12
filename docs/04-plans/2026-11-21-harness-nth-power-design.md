# Harness^N 设计文档 —— Neurova Harness 框架的递归自进化（第二期）

> 状态：P4-1/P4-2 核心、P5-1 预算门/信号分级、P5-2 periodic 兜底、P6-2 自动换版、P6-3 复合增益已实施（2026-12-12）；总线式实时立案、P6-1 L3 注册面待启动
> 日期：2026-11-21（P4-1 实施记录见 §4.1）
> 内部代号：**Harness^N**（harness 的 n 次方；代码标识符建议 `HarnessN` 类 / `harnessN` 模块，落 `neurova/evolution/harnessn/`）
> 上游文档：[2026-11-21-recursive-self-evolution-plan.md](2026-11-21-recursive-self-evolution-plan.md)（第一期：本仓递归自进化现状的修补与优化）
> 性质：方案文档。实施按修复教义逐卡先红后绿；本文不作为代码行为事实源，动手前以现场代码为准。

---

## 0. 摘要与代号释义

Harness^N 是递归自演化的第二期：以第一期交付的治理框架为地基，把 **Neurova 整体作为可演化 harness**，追求"演化能力本身逐代增强"的递归形态。

**n 的三重含义 → 三个工程机制**：

| 含义 | 工程机制 |
|---|---|
| **无限演化可能** | 世代链无终点持续运转；可演化面随代际扩展（白名单逐批放开，禁改内核红线不动）；判据与任务分布随评测棘轮共同生长 |
| **一次演化后能力几何式增强** | **复合增益**：上代全部成果进入下代基线（prompt 更好 → 候选更好 → 判据更准 → 下一代更会改）；**演化工具链自身入注册表成为可演化对象**——递归的递归 |
| **n = Neurova** | 自指演化：Neurova 用自己体内的信号、判据、审批、回滚闭环改自己；不引入外部演化系统 |

**一句话定位**：第一期让 Neurova "能安全地改自己"；Harness^N 让 Neurova "越改越会改"。

---

## 1. 目标与非目标

**目标**：

1. L1/L1.5/L2/L3 全层演化常态运转，代码级演化从白名单试点扩展到注册表治理下的大范围代码面；
2. 多臂协同：一个世代可打包参数 + 文本 + 技能 + 代码的联合变更，统一验证、统一谱系；
3. 信号驱动持续演化：高严重度信号实时立案，演化从"手动一轮"走向"持续运转"（仍受预算/审批/相位约束）；
4. 演化工具链自身可演化（改进器版本自动升级、判据参数区间内自调、剪枝策略自适应）；
5. 复合增益可测、可视、可归因。

**非目标（红线）**：

- 不修改修复教义、审批链 L2 人工门、禁改内核清单——这些是演化的边界条件，不是演化对象；
- 不追求"无人监督失控自主"：全自动档仍受部署相位门（phase≥4）与 §8 四前置探针约束；
- 不承诺"几何倍数"指标：以复合增益曲线如实记录，按数据说话。

---

## 2. 总体架构

一期底座（直接复用，不重建）：

```
TargetRegistry（scope/门禁级别/禁改内核）   GenerationLedger（世代谱系）
SurvivalProbe（G0 存活）                   GateChain（G0-G4 门禁链）
ShadowVerify（隔离验证）                    PrPatchChannel（L2 生效通道）
RSIOrchestrator / evolution-eval / closed_loop / 提案生命周期（四臂既有机制）
CheckpointService + RollbackManager（回滚双兜底）   swarm 审批链 + 候选 CAS 板（合入闸门）
```

Harness^N 增量层：

```
                ┌───────────────────────────────────────────────┐
                │        HarnessN 引擎（neurova/evolution/harnessn/）│
                │                                               │
   信号 ───────►│  立案器 → 世代规划（多臂打包）→ 执行体编排        │
                │     ▲            │              │              │
                │     │            ▼              ▼              │
                │  复合增益     影子验证(G0-G4)   候选 CAS 板       │
                │  观测面          │              ▲              │
                │     │            ▼              │              │
                │  MetaEvaluator─┘ 晋升/回滚 ◄──执行体池(neuacp)  │
                │  (L3 自调参)                                    │
                └───────────────────┬───────────────────────────┘
                                    ▼
                     一期治理框架（注册表/门禁/审批/回滚/租户纪律）
```

---

## 3. 核心机制设计

### 3.1 递归的递归：演化工具链自身可演化

这是 Harness^N 区别于第一期的核心。把"演化系统自己的部件"登记进 TargetRegistry（L3 层），在**人工划定的安全区间内**自演化：

| 可演化对象（L3） | 边界 | 判据 |
|---|---|---|
| 改进器版本（CandidatePolicy I_t） | ImproverVersionLedger 版本链；**升级须过配对探针 Γ 判据**（三臂对比已有），phase≥4 后转全自动档 | Γ 显著为正才入账 |
| 门禁阈值参数 | 仅"允许区间"内可调（如 G2 回退容忍度、金丝雀窗长）；区间边界 forbidden | 历史误报率/漏报率不恶化 |
| 剪枝器配置 | 棘轮轮数与每轮候选数（现 `rsi_ratchet_candidates=[50,10,3]`）的区间内自适应 | 被拒候选的事后复盘通过率 |
| 信号采样权重 | SignalBus 各路信号的立案权重（跨租户分布约束不变） | 立案精准度（人工复核抽样） |
| 评测 case 选择策略 | 评测棘轮的 case 选取/采样策略 | held-out 上不可作弊（leak_critic 既有件复用） |

**判据逻辑本体、注册表内容、区间边界、held-out 划分：一律 forbidden，只能人工改**——裁判永远在演化集合之外。

### 3.2 多臂协同世代

一期各臂（RSI 参数、文本/技能、工具、代码）独立产候选；Harness^N 允许**一个世代打包多臂变更**：

- 世代规划器按信号归因选择臂组合，显式声明臂间依赖与冲突（同文件、同参数互斥则拆分世代）；
- 联合验证：打包世代在影子环境一次性跑完整 G0-G4（避免多臂分别验证、合并后效果漂移）；
- 谱系归一：多臂变更在世代账本中按 change 记录各自 targetId 与臂来源，归因可分、谱系唯一。

### 3.3 执行体编排（多外部 agent 并行）

- neuacp 多成员并行产候选：同一任务书可派发给多个外部编码 agent（不同模型/不同策略），产出多候选；
- 候选统一进 swarm 候选 CAS 板（同基准冲突双保留、升级人工——既有纪律）；
- 执行体能力画像：按历史候选存活率/通过率给执行体打分，派活时加权选择（画像本身是 L3 观测对象，不自动淘汰执行体）；
- 租户红线不变：池键租户段首位、run 级 HMAC 凭据、跨租户不共享进程。

### 3.4 信号驱动持续演化

- **立案器**：SignalBus 高严重度信号（validated 的 error 反思、human_takeover、G2 例级回归聚集）实时创建世代提案；
- 节流与预算：沿 `rsi_event_throttle_seconds` / `rsi_backoff_every_turns` 范式扩展为全局演化预算门（token/时长/并发世代数上限）；
- 节奏：event-driven 为主，periodic 兜底轮（TaskScheduler addSystemJob）保证低信号期也有稳定迭代；
- 维护窗口：重验证（全门禁 + 影子启动）可配置在低峰窗口执行，避免挤占生产（多租户纪律，见一期详案 §10）。

### 3.5 复合增益度量（"几何式增强"的可测口径）

指标族（全部入世代账本与观测面）：

1. **候选存活率**：进入门禁的候选中通过 G0-G4 的比例（代际趋势）；
2. **门禁一次通过率**：首验即绿的比例（反映候选质量）；
3. **单位预算增益**：每千 token / 每分钟验证成本换来的 G2 分增益；
4. **改进器版本 Γ**：I_t 对 I_0 的配对增益（已有三臂探针）；
5. **可演化面覆盖率**：注册表中已激活对象占可登记对象的比例；
6. **世代复合基线**：每代 G2 绝对分（累计成果）。

归因：世代级按臂分解增益贡献（哪些臂带来多少），喂回 MetaEvaluator 调来源权重。

**诚实性纪律**：增益曲线如实记录；若代际增益趋平，如实呈现并归因（判据饱和/任务分布限制/改进器退化），不拟合"几何增长"叙事。

### 3.6 安全不变式（继承一期 + 强化）

- 禁改内核红线、存活探针每代必跑、审批链分级、租户 scope 纪律、金丝雀不碰生产流量：**全部继承一期，无例外**；
- 新增强化：L3 自演化对象的每次调参本身是一个微世代（入账本、可回滚）；改进器自动升级在 phase<4 时仍走人工批准（既有 `/rsi/improver-upgrade/approve` 端点语义不变）。

---

## 4. 分期卡位（P4–P6 草案）

| 期 | 卡 | 内容 | 依赖 | 验收 |
|---|---|---|---|---|
| P4 | P4-1 | 多臂协同世代规划器（打包/冲突检测/联合验证） | 一期 P1–P2 | 多臂打包世代全链跑通，谱系归一 |
| P4 | P4-2 | 执行体并行编排 + 能力画像 | P4-1 | 多外部 agent 并行产候选，CAS 合并，画像入观测面 |
| P5 | P5-1 | 信号驱动立案器 + 全局演化预算门 | 一期 P1 | 高严重度信号实时立案；预算熔断可演练 |
| P5 | P5-2 | 持续演化节奏（event-driven + periodic 兜底 + 维护窗） | P5-1 | 低干预连续运行 N 代，全程台账完整 |
| P6 | P6-1 | L3 自演化对象入注册表（改进器/阈值/剪枝/采样权重） | 一期 P3 | 区间内自调参入账本，越界被拒 |
| P6 | P6-2 | 改进器自动升级转全自动档（phase≥4） | P6-1 | Γ 判据自动升级演练；phase<4 仍走人工 |
| P6 | P6-3 | 复合增益观测面 + 归因报告 | P4 | 六指标族出街；归因喂回 MetaEvaluator |

**P6 完成即 Harness^N 形态闭环**：Neurova 持续运转的自演化系统，演化能力本身在被演化，且全程处于人工划定的安全边界内。

### 4.1 P4-1 实施记录（2026-12-12）

- 规划器：`neurova/evolution/harnessn/planner.py`——同参数/同技能/同文件冲突检测，first-fit 拆代，单代容量上限；冲突与超容候选留 PENDING 延后下一轮（**不并发开多代**：同轮多代会争同一父基线并让 auto gate 无法归属，延后是保守设计而非缺口）。
- 联合世代：`GenerationOrchestrator.onMultiArmProposals`——参数 + 文本 + 代码进同一账本；参数/代码走隔离子进程影子，文本臂用提案冻结评测证据绑定 G0/G2/G3（`run_id` 缺失、需人工复核、例级回归 → 世代拒绝）。文本臂的独立子进程影子见下方 T1 记录。
- 接线：RSI 迭代把自动臂资格候选（相位 + 证据门通过）与参数优化一起交给规划器；`/rsi/status` 增 `joint_generation`（臂组合/延后/冲突），世代 signals 增 `armBundle`。
- 结算：纯非参数世代（无 parameter change）在文本/代码臂应用成功后记 auto 裁决并 `markDeployed`，部署结论显式声明“无参数金丝雀，回滚经文本工件/代码快照通道”；含参数变更的混合世代仍由参数应用段统一开金丝雀窗，不用非参数结算绕过它；应用失败则世代拒绝。
- P4-2 前置（2026-12-12）：`harnessn/capability.py` 执行体能力画像台账（Laplace 存活率、原子落盘、有界）；external 提案 lineage 增 `executor_id`，`autoApplyArms` 按画像分排序同源候选并在应用后回写结局，`/rsi/status` 增 `executor_capability` 只读面。画像只影响排序/派活权重，不自动淘汰执行体。
- P4-2（2026-12-12）：并行执行体复用既有 `dispatchTeam` 多路 spawn（**不另造第二套并行编排**），外部成员按名册逐路派生、候选走既有 CAS 板；同角色多候选由能力画像加权选人（`_pickCapabilityWeighted`）；外部 run 的候选合入/失败回写画像（source=swarm）；派活回执带 `executor_capability`。画像只影响选择/观测，不自动淘汰执行体。
- 混合世代回滚联动：`EvolutionGeneration.armApplications` 随账本持久化；参数金丝雀越界时 `_rollbackArmApplications` 按提案回滚文本（随行工件优先，无工件用 baseline 现查兜底）与代码（scope 快照），任一臂回滚失败即按拒绝留档，不伪装“已回滚”。
- P5-1 预算门（2026-12-12）：`harnessn/budget.py` 全局预算闸——同时开窗世代数、当日 token/墙钟上限，默认关闭；`GenerationOrchestrator` 开代前检查、开代后记账，`/rsi/status` 增 `evolution_budget`（含 `last_block` 归因）。信号总线与周期兜底见下方 S1/P5-2 记录。
- P6-3 复合增益（2026-12-12）：`harnessn/composite_gain.py` 六指标族读面——候选存活率/门禁一次通过/改进器 Γ/可演化面覆盖用现有账本与探针读数聚合；世代账本不存逐代增益成本与 G2 绝对分的两族如实 `unmeasured`（不冒充 0）。`/rsi/status` 增 `composite_gain`。
- P6-2 改进器自动换版（2026-12-12）：phase≥4 且配对探针 Γ measured 严格为正时，迭代末尾走与人工端点同一份 `_applyApprovedImproverUpgrade`（新增 `min_gamma` 闸）自动入账；低相位/负 Γ/已在账均不动作，`/rsi/status` 增 `auto_improver_upgrade` 读数。
- P5-1 信号分级（2026-12-12）：`harnessn/signals.py` 收敛严重度契约（性能<0.5 或 measurement_blind 立案，无读数不立案），升级提案沿用既有 `_escalate_to_proposer_if_needed`。总线式实时立案后由 S1 补齐：`harnessn/signal_bus.py` 进程内有界队列（去重 TTL/小时配额/维护窗），`feedback_high`/`g2_regression_cluster`/`error_reflection`/`human_takeover` 四类发布者，RSI 迭代 drain 进 `signal_incidents`（不混入 `feedback_signals`）；默认关（`NEUROVA_SIGNAL_BUS_ENABLED=1` 开）。
- P5-2 periodic 兜底（2026-12-12）：`harnessn/cadence.py` 周期/维护窗口纯函数；`wirePeriodicRsi` 在 env 配置周期（≥60s）时向 TaskScheduler 挂 RSI 迭代 job，窗口外跳过；默认关，event-driven 主路径不变。
- P6-1 canaryWindow 调参入账（2026-12-12）：`GenerationOrchestrator.applyL3Tuning` 把 `l3_tuning` 提议写成新 EvolutionPolicy 版本（人工批准）；`autoApplyL3Tuning` 在 phase≥4 自动入账；越界由 EvolutionPolicy 构造期拒绝，回滚=回退上一策略版本。`/rsi/status` 增 `l3_tuning_applied`。shadowConcurrency/maxTokens/maxWall 调参仍未启动。
- P6-1 L3 索引（2026-12-12）：`harnessn/l3_registry.py` 把策略参数登记为只读 L3 对象（区间取自 policy.py forbidden 常量），`/rsi/status` 增 `l3_registry`；变更入口仍是 EvolutionPolicy 版本账（人工/phase≥4 自动），不新开就地改写通道。逐字段自动调参未启动。
- 世代遥测（2026-12-12）：`EvolutionGeneration.telemetry` 随账本持久化每代 `wallMs/tokenDelta/shadowConcurrencyPeak/gain/gainEvidenced`；`_openAndShadow` 与结算点入账。P6-3 `unit_budget_gain` 已据此从 `unmeasured` 转实测（增益/每千 token）。
- T1 文本隔离执行面（2026-12-13）：`harnessn/text_shadow_worker.py`（stdin/stdout JSON 协议，golden 上配对执行/判分，stdout 只留哨兵行）+ `harnessn/text_shadow.py`（主进程隔离根/超时/预算封装）。`_textEvidenceResult` 在**有 golden 且有候选正文**时以独立重测读数驱动 G2/G3（`textShadow` 计入 G0）；无 golden/旧提案无正文时保留冻结证据路径，影子尝试过但失败则 fail-closed（G2/G3 unevidenced）。子进程执行器与既有离线装配同路（`resolveEvolutionExecutor`），`executorKind` 如实出街；默认开，`NEUROVA_TEXT_SHADOW=0` 可关，用例数/超时 env 可调。
- T1 附带根修（2026-12-13）：`chat()` 成功信封的 `response` 是 `LLMResponse` 对象，但 judge/执行器/合成器/变异器按字符串消费——真模型路径判分恒不可用（live 探针实测 `the JSON object must be str, bytes or bytearray, not LLMResponse`）。新增 `neurova/llm/response_text.py::responseText` 单源，eval 域与既有 `llm_bridge.extract_llm_text`、`distiller._responseText` 统一委托；live-verify 由 `judge_unavailable` 转 `measured`（2 例、18652 tokens）。
- 尚缺：总线式实时立案器。

---

## 5. 与第一期文档的边界

- 第一期详案（recursive-self-evolution-plan）：治理框架与安全地基的**事实源**——注册表结构、门禁链、世代模型、安全红线以它为准；
- 本文：二期扩展设计。两文冲突时，**一期红线优先**；二期实施中若需放宽一期约束，走"改规则"流程（人工 PR + 守卫红绿），不在演化通道内解决。

---

## 6. 待拍板项

1. **代号代码形态**：类名 `HarnessN`、模块 `harnessn`（目录 `neurova/evolution/harnessn/`）是否认可？
2. **P4 先做哪个方向**：多臂协同（P4-1）还是执行体并行（P4-2）先行？——推荐 P4-1 先行（协同语义定了，执行体并行才有统一的候选入口）；
3. **L3 自演化的首批对象**：§3.1 表中五类是否认可？是否追加；
4. **复合增益基线**：六指标族是否认可？基线取一期试点的实测数据；
5. **持续演化的默认开关态**：P5 交付时默认关（admin 开启）还是默认开？——推荐默认关，与 `text_evolution`/RSI 相位的治理范式一致；
6. **二期启动时点**：一期验收门（P0–P3 完成 + 3 个完整世代 + 首个被采纳的 L2 改进）达成后再启动 P4，还是 P2 试点稳定后即并行启动 P4 设计？——推荐按验收门串行，风险最低。
