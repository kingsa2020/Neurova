# Neurova 持续自进化：改进记忆与门控收窄实施详案

> 状态：已拍板（2026-11-30 D-A..D-E 全部裁定，见 §7 拍板结果），待实施
> 日期：2026-11-30
> 定位：给递归自进化体系补上「优化器自己的记忆」（预测→实测对账、按问题分组的跨代投影、生成端历史注入）与「拒绝前的窄化重试」，并给模型/provider 换代场景补继承健康检查。
> 性质：方案文档。实施时按修复教义逐卡先红后绿；本文不作为事实源引用代码行为，动手前以现场代码为准（文中 file:line 为 2026-11-30 实读读数）。
> 与 [`2026-11-21-recursive-self-evolution-plan.md`](2026-11-21-recursive-self-evolution-plan.md) 的关系：该详案是五臂收口与世代闭环的地基（其 §11 记录已实施完毕）；本方案是其**延续批**，只在其闭合的管线之上加装记忆与门控增量，不推翻、不重复其任何设计。

---

## 0. 摘要与来源边界

**研究输入**：2026-11-30 对两篇公开论文（arXiv:2611.18856「Self-Improvement Memory Enables Continual Recursive Self-Improvement」、arXiv:2611.23476「GUARD: Stabilizing Recursive Self-Improvement with Regret Guidance」，均为持续/稳定递归自改进方向）的代码级对照研读。**仅作动机背景与对照系，不可作事实源**；本方案不引用其命名、结构与措辞，全部机制命名与本仓自造。

**研读得出的三条结构判断**（判断采纳，公式与数值形态不搬）：

1. **优化器自己的记忆**：自改进体系里，「为什么改、预测修什么、实测成没成、当时什么上下文」这组记录跨轮次/跨设定携带并持续追加，比只带根因诊断或不带记忆的继续优化终分更高；且**只带诊断不带结果记录时效果不稳定**——要做就必须做完整的「预测→实测」对账闭环。
2. **模型换代是继承风险点**：在旧模型上进化出的 harness，换到新模型上开局可能**低于新模型自己的种子**；无记忆的继续优化可能长期追不回来。
3. **拒绝与接受之间缺一个第三态**：专业化修复因孤立回归被全盘否决时，给修复加触发条件收窄（而非丢弃）后当轮重试一次，能显著减少过度拒绝且不引入净回归。

**本仓对应结论**（§1 逐条核实）：世代闭环、三态判据、例级回归地板、客观证据取票口、重放对齐标尺均已齐备且比研读对象更严，**不需要反向补课**；真实缺口是四条：世代账本无预测字段与实测回写（§1.5-a）、无按问题分组的跨代投影（§1.5-b）、生成端不读优化器尝试史（§1.5-c，注意与 §1.4 经验记忆族区分——系统级经验信号已有通道，缺的是逐尝试粒度）、provider/model 换代无继承健康检查（§1.5-d）。另有一条门控增量（拒绝前窄化重试，默认关）与一条评分别升级（重放差分快评）。经验记忆族五件已作先比后合比对（§1.4），结论：不构成同功能重复，三处交点收口（对账形态先例/注入纪律/信号面零改动）。

**六批十五卡**（2026-11-30 拍板：全五批+批六 F1–F4 全立项；同日用户追加指示：账本写覆盖缺陷**优先修复**→增批一 A0 P0 最先卡，见 §7 拍板结果）：

| 批 | 卡 | 一句话 |
|---|---|---|
| 批一 | **A0 账本存储作用域收口（P0 最先）** / A1 预测落账 / A2 实测回写 / A3 治理读面 | 先根修账本写覆盖，再长出「预测→实测」对账闭环 |
| 批二 | B1 问题投影账 / B2 生成端注入 | 按问题分组的跨代投影 + 两个消费点 |
| 批三 | C1 策略 I_1 历史负证据过滤 | 走改进器版本台账的升级通道 |
| 批四 | D1 进化面溯源标记 / D2 换代继承健康读数 | provider/model 换代风险面 |
| 批五 | E1 窄化重试门（默认关）/ E2 重放差分快评 | 门控第三态 + 执行化评分别 |
| 批六 | F1–F4（2026-11-30 拍板全立项） | F2 对比式提案随批二落；F1/F4 随文本候选接入世代管线时机细化实施；F3 先过成本评估关再实施 |

---

## 1. 代码现状盘点（事实基础）

### 1.1 世代闭环现状（2026-11-21 详案 P0–P3 已实施部分）

- 一次 RSI 迭代 → 一个世代：`RSIOrchestrator.run_iteration`（`neurova/evolution/rsi/orchestrator.py`，`_runIterationBody` 内 ：1055 收信号 → :1063 生成建议 → `_notifyGenerationRound` 挂接世代管线）调用 `GenerationOrchestrator.onRoundProposals`（`generation_orchestrator.py:239`）。
- 开代与影子验证：`_openAndShadow`（`generation_orchestrator.py:266`）逐候选 `ShadowVerify.verify`（`shadow_verify.py:263`，隔离子进程+临时数据根）→ 门禁链 G0 存活 → G1 契约 → G2 业务 → G3 回归（`GateChain`）→ auto/approval 裁决 → 金丝雀观测窗（`_openCanaryWindow`）→ 晋升/越界自动回滚。
- 应用段结算：`onAutoApplyOutcome`（`generation_orchestrator.py:425`）→ `_settlePostApply`（:431）：落地开窗、回滚/未落地拒绝留档。人工通道 `onManualApprovalApplied`（:415）同语义。
- 账本：`GenerationLedger`（`generation_ledger.py`，持久化三级口径 ：76）状态机 `proposed → shadowTesting → gated → canary → deployed / rejected / rolledBack`（:132 转移表单源）；注记类动作已有先例 `annotateCanaryWindow`（注记不改状态）。世代档案 `EvolutionGeneration`（:295）：signals/changes/verdicts/decision/deployment。

### 1.2 「为什么改/改了什么」与对账现状

- `ChangeRef`（`generation_ledger.py:196`）：`targetId/kind/ref/rationale`（:202）——有「为什么改」，**没有** predicted（预测修什么）、**没有** observedOutcome（实测成没成）。
- `SignalRef`（:176）：系统级反馈摘要（performance_score 等），粒度是闭环系统不是根因。
- **文本臂已有对账机器**（跨臂收口的唯一既有实现）：`eval/runner.py:476` 候选入账带 `predicted_tasks`（预测修复的失败任务集），评测后 ：498 调 `attribution_hit_rate`（`eval/history_ledger.py:188`，纯函数：命中率/未预测回归/环境归因）回填台账（:505 patch）。**RSI 参数臂、技能臂、行为规则臂均无对应物。**

### 1.3 生成端与升级通道现状

- 参数臂候选生成：`CandidatePolicy.stepCandidates`（`candidate_policy.py:88`）确定性步进（setpoint 分级 5/10/15/20%）；`I_0` 是抽取前内联行为的**冻结复刻**（:32 判据 `test_candidatePolicyI0` 逐值钉住）。策略三自由度（步进/剪枝次序/打分）可版本化，升级走 `ImproverVersionLedger`（同号异摘要拒、无 measured 探针拒入账）+ `deriveImproverUpgrade`（`improver_upgrade.py:29`）。
- 剪枝：`RecursiveRatchetPruner.recursive_prune`（`recursive_ratchet_pruner.py:185`）粗筛（启发式）→ 中筛（快评）→ 细筛（方向+密封校验）；被拒候选带 realized_cost 入 `failed_candidates_history`（:140，上限 100），消费点只有改进器升级判定——**不回注生成端**。
- 中筛快评 `quickEvalScore` 是启发式快评（非真实执行）；细筛 `validationResult` 含方向+密封校验。真实执行级读数机器已存在：`task_yardstick.replay_alignment_score`（`task_yardstick.py:37`，同输入同读数、零 LLM、含平稳性漂移告警），两域差值读数 `transferReadout`（`transfer_readout.py:21`，带同域恒等守卫）。
- 回滚判据唯一事实源 `RSIRollbackManager.should_rollback`（`rollback_manager.py:145`）：发散/负 ROI/gain CI 上界<0/e2e 结局对齐轴只否决不奖励/例级回归 allowance=0（:218）。

### 1.4 经验记忆族现状（先比后合的对照系，2026-11-30 补扫）

本仓另有一族**经验记忆**机制，与本方案的「优化器尝试记忆」主语不同但形态相邻，逐件盘明（教义第 7 条先比后合的比对基础）：

- **经验反哺**（`evolution/experience_feedback.py`）：经验总结文本 → 提取工具提及 → `ToolInsight`（tool_name/outcome/confidence）→ 任务-工具关联表 → 反哺工具记忆。它是 `collect_feedback_signals` 四系统之一（`orchestrator.py:1611` 经 `integration_manager` 收 experience 键）——**RSI 生成端已经读它**，但读到的只是系统级汇总信号（performance_score/success_rate），不是逐尝试历史。
- **技能经验库**（`evolution/skill_experience.py`）：per-skill `SkillExperienceRecord`，HITL 待审队列（approve/reject）+ `record_usage` 成败计数 + `compose_effective_description`（经验合成进技能描述）+ 重建/回滚/退役。主语=任务执行对技能的使用经验。
- **教训归因**（`evolution/skill_attribution.py:128 attribute_failures_to_skills`）：读 MetaLedger 活跃 lesson（kind="lesson"，agent_id 作用域）→ 工具-技能倒排 → 置信度=lesson_conf×penalty 阈值归因（确定性）。
- **反思日志**（`cognitive_layers/meta_cognition_layer/growth_log.py`）：`ReflectionLogEntry` 六型五态（pending/applied/validated/archived/rejected），`validate_application`（:447）做 **lesson 级「应用后验证回写」**；注入面在 `context/orchestrator_assembly.py:103` → `select_reflection_logs`（`orchestrator_reflection.py:64`，total_limit=3、validated 优先）——**「经验→prompt」的既有注入管线，注入即 mark applied 留痕**。
- **结晶经验检索**（`agent/crystallized_experience_manager.py`）：结晶经验检索 + 健康指标 + 回退记忆，任务求解侧读面。

**与本方案的关系判定**（比对结论，§4 收口表同步）：经验记忆族的主语是**任务求解经验**（工具成败/技能使用/agent 自反思），主键是工具/技能/lesson，消费方是 agent prompt 与工具权重；本方案要补的**优化器尝试记忆**主语是 harness 编辑本身（为何改/预测修什么/实测成没成/哪代哪轮），主键是世代×变更，消费方是 RSI proposer/selector 与治理读面。**两者不构成同功能重复，不并库、不互替**；但有三处真实交点必须收口：①A2 的对账语义在 lesson 级已有先例（`validate_application`），形态对齐不另造词汇；②B2 的注入纪律借 `select_reflection_logs` 的「有界+状态优先」形态；③experience_feedback 的信号面本方案零改动。

### 1.5 关键缺口（本方案要补的事）

- **a. 世代账本无「预测→实测」对账**：文本臂有 `predicted_tasks`+`attribution_hit_rate`，世代账本（参数臂主战场）两样都没有；跨代看「同一处参数反复改、反复失败」无投影可查。
- **b. 无按问题分组的跨代投影**：世代是线性代际（generationNo+parentNo），信号粒度是闭环系统级；「同一问题的历史尝试与结局」无法被生成端与治理端消费。
- **c. 生成端不读优化器尝试史**：`stepCandidates` 与三回调打分都不看历史负证据（同一参数同方向刚被拒/回滚过的档位，下一轮原样再提）。注意与 §1.4 区分：经验信号（系统级）已有通道，缺的是**逐尝试粒度**的编辑史——「经验反哺告诉它工具好不好用，不告诉它上一个候选为什么被拒」。
- **d. provider/model 换代无继承健康检查**：`neurova/api/endpoints/agent.py:653-707` 更新 provider/model 并重建 `AgentLLMClient`，对该 agent 已进化的技能文本/行为规则**不做任何标记与健康读数**——研读判断 2 指出的「继承 harness 在新模型上可能劣于种子」在本仓多 provider 形态下真实存在。
- **顺手项（现场核实发现）**：`orchestrator.py` `_runIterationBody` 内「生成优化建议」连续出现两次（:1061 与 :1063，第二次覆盖第一次）——幂等但白做一轮全参数候选生成+剪枝，随批五顺手清理（净 LOC 负方向）。

---

## 2. 总体设计

### 2.0 纲要

**让改进历史可写、可查、可消费，让拒绝之前多一次廉价的收窄机会，让模型换代留下可读的健康痕迹**。四句话展开：

0. **存储作用域收口**（批一 A0，P0 最先）：世代账本按 agent 分文件根修写覆盖——这是 A1 归属字段与 B1 过滤的存储前提（归属行落在会互写覆盖的文件上等于没落）。
1. **对账闭环**（批一）：预测在提案产出点随 `ChangeRef` 落账（A1），实测在应用段结算点回写（A2），归因机器**收口复用**文本臂 `attribution_hit_rate`（A2/A3），治理读面透出（A3）。
2. **投影与消费**（批二/批三）：`ProblemLedger` 纯投影（零持久化，B1）把线性世代重整为「问题 → 历史尝试序列」；生成端消费点两处——策略打分注入（I_1，批三 C1）与文本臂提案上下文（批二 B2）；批六 F2 对比式提案随批二同机制顺手落。
3. **换代与门控**（批四/批五）：进化产物带 `evolvedUnder` 溯源（D1），provider/model 变更打「继承待重评」标记并在下一进化轮强制过一遍既有门禁（D2）；门禁拒绝与终局拒绝之间插入一次「窄化重试」（E1，默认关）；参数臂中筛快评升级为重放差分（E2）。

### 2.1 三原则（不可妥协）

1. **不放松任何既有门**：G0–G3 门禁链、例级回归 allowance=0、`should_rollback` 唯一事实源原样保留。E1 窄化重试是「终局拒绝前的最后一次机会」，重试候选**仍走全量 ShadowVerify+GateChain**，任何一道门不放水。
2. **单一事实源**：归因机器只有 `attribution_hit_rate` 一处（文本臂已在用，参数臂接它，不新造第二套）；问题投影不落第二份存储（从 `GenerationLedger.listAll()` 现算）；策略行为变更走 `ImproverVersionLedger` 版本通道（I_0 冻结判据不许漂）。
3. **改进记忆不进 MemCore**：改进记忆的保留策略与 MemCore 相反——**失败与回归记录永不遗忘**（研读实证：只带诊断不带失败结局的半份记录效果不稳定）。它落在 `evolution/` 体系内，与 MemCore 的准入/温度/遗忘治理互不掺和。

---

## 3. 批次与卡设计

### 批一：账本存储收口 + 对账闭环（P0 先行）

#### A0 账本存储作用域收口（P0，批一第一卡——写覆盖根修）

- **现状依据（缺陷现场）**：生产装配下每 agent 各建 `GenerationLedger` 实例（`agent_wiring.py:92`），但 statePath 同一全局文件 `evolution/rsi_generations.json`（`resolveGenerationsPersistencePath`（`generation_ledger.py:76`）无 agent 段）——多 agent 并跑时整文件 tmp+replace（`persistence.py` PersistedStateMixin 惯例）**相互写覆盖**、读侧混入他 agent 行。这是 2026-11-21 详案 §10「世代账本无租户段」的存储层具体化（2026-11-30 复查隔离面时现场确认）。
- **设计**：
  - **落盘路径派生增 agent 段（根因处修复）**：默认落点改 `evolution/rsi_generations/<safeFileName(agentId)>.json`——每 agent 一文件，实例间零写冲突（文件名安全化规则与 `shadow_verify._safeFileName` 同款，路径穿越/非法字符拒绝）。agentId 从所挂 RSI 编排器取（`GenerationOrchestrator` 已持 `rsiOrchestrator` 引用，装配链零新参数）。
  - **env 显式路径优先级保留**：`NEUROVA_EVOLUTION_GENERATIONS` 指向确定文件时照旧生效（既有部署与测试隔离零漂移）；显式共享同一路径属部署者显式选择，启动时警告一次（混写责任随显式选择，不静默）。
  - **旧行迁移 fail-closed**：新 per-agent 文件不存在且旧扁平文件存在时，**默认不迁移**——新账本空起、旧文件原样保留可人工核查（盲迁移会把无归属行错误 stamp 给导入 agent，违反红线 8）。`evolution_settings` 增键 `rsi_generations_legacy_import_enabled`（默认 `false`）：显式打开时导入旧文件并逐行 stamp `ownerAgentId=导入 agent`，日志留痕点名（单向、一次性选择）。
  - **与 A1 的依赖**：本卡是 A1 归属字段与 B1 过滤的**存储前提**——归属行落在会互写覆盖的文件上等于没落，故 A0 排批一第一卡。
- **判据**：新 `tests/unit/evolution/rsi/test_generationLedgerAgentScope.py`——两 agent 实例各自落盘互不覆盖（跨 agent 隔离判据）；env 显式路径优先仍生效；legacy 默认不迁移（旧文件内容与 mtime 不变）；flag 显式打开时导入并 stamp 归属+日志留痕；文件名安全化拒绝路径穿越。
- **影响面**：`generation_ledger.py`（路径解析+legacy 导入）、`agent_wiring.py`（零新参数，编排器内取 agentId）、`evolution_settings.py` 一键。净 LOC 预估 +100/−12。
- **优先级**：P0（用户 2026-11-30 追加指示「优先修复」）——先于 A1/A2/A3。
- **实施记录（2026-11-30，已提交）**：红灯 9F（`safeFileName` ImportError + `agentId` TypeError + 契约改写判据）→ 绿灯 54 passed（新判据 9 + 定向回归 45）；A/B 基线 `tests/unit/evolution/rsi/` 555 passed → 改后同目录+4 个外部消费方 599 passed 0 failed 零新增；live-verify 双段取证（真 wireAgentRsi 装配链双 agent 落盘互不覆盖 `A0_LIVE_OK`；真后端 9527→9577 factory 启动 `[ERROR]=0`、真 API 建 agent 走真 wiring 4/4 系统、真数据根 per-agent 分文件跨进程写读互不覆盖 `A0_LIVE_API_OK`）。
- **实施偏离（如实）**：卡原设计含 `rsi_generations_legacy_import_enabled` 显式导入+stamp `ownerAgentId`——stamp 依赖 A1 的字段，先落导入会造出「导入后仍被 B1 排除」的半成品（R1），故导入通道**随 A1 同批落地**；本卡交付 fail-closed 默认不迁移+legacy 在场告警。行为说明：分文件后 generationNo 仍为实例内自增（原两实例各自编号互覆盖正是缺陷形态，现编号语义不变且各归各文件）。

#### A1 预测落账

- **现状依据**：`ChangeRef`（`generation_ledger.py:196`）四字段无预测；提案产出点 `_changeRefFor`（`generation_orchestrator.py:924`）只有步进理由。
- **设计**：
  - `ChangeRef` 增两个可选字段：`predictedTargets: List[str]`（本轮候选预期修复/接近的对象清单）与 `observedOutcome: Dict[str, Any]`（实测回写载体，A2 填）。`to_dict`/`from_dict` 带键缺省——旧档案读回不炸；账本 `_PAYLOAD_VERSION` 升位并在 `_snapshot_payload`/restore 兼容旧版（缺键缺省，判据钉住）。
  - **代内归属字段（租户隔离前置，2026-11-30 补强）**：`EvolutionGeneration` 增 `ownerAgentId` 字段——开代时 `GenerationOrchestrator` 从所挂 RSI 编排器取 `agent_id`（`agent_wiring.py:73` 已传入）带入落账。账本行自此可归属到 agent（agent 单属主租户，归属到 agent 即隔离到租户）；旧行无此键读回为空，消费面按 fail-closed 处理（见 B1/A3）。
  - 参数臂预测值在 `generate_optimizations`（`orchestrator.py:1634`）构造 optimization 时机械生成：`[f"{system}.{parameter}"]` + `target: setpoint`（诚实边界：参数臂的预测是机械推导不是 LLM 假设；LLM 预测语义随文本/技能候选接入世代管线时由提案端自带——`eval/runner.py:476` 的 `predicted_tasks` 形态即预留接口）。
  - `GenerationLedger` 增注记类动作 `annotateAttemptOutcome(generationNo, changeIndex, outcome)`——仿 `annotateCanaryWindow` 形态：**不进 `_ACTION_TRANSITIONS`，任何状态（含 rejected/rolledBack 终态）可注记**，幂等覆盖（同代同位重注记以最后一次为准）。终态可注记是有意设计：被拒编辑的预测结局同样要记（对账完整性）。
- **判据（红灯先行）**：新 `tests/unit/evolution/rsi/test_attemptOutcomeAccounting.py`——旧 payload 读回不缺键炸；预测随开代落账可读回；注记在 rejected 终态仍可写且幂等；**两 agent 编排器各自开代，归属字段互不串（隔离判据）**。
- **影响面**：`generation_ledger.py`（dataclass+ledger 动作）、`orchestrator.py`（optimization 构造）、`generation_orchestrator.py`（`_changeRefFor` 透传+归属带入）。净 LOC 预估 +75/−4。
- **实施记录（2026-11-30，已提交）**：红灯 16F/2P（2P=A0 已交付的默认不迁移形态，符合预期）→ 绿灯定向 63 passed；A/B 基线（A0 后）599 passed → 改后 rsi 全目录+4 外部消费方 **617 passed 0 failed 零新增**；live-verify 真 `onRoundProposals`（真影子验证子进程链）双 agent：归属/预测落账、rejected 终态注记回写、跨进程读回互不串，`A1_LIVE_OK`。payload 升 v2（旧 v1 档案读回缺键缺省，判据钉住）。
- **A0 偏离补齐**：`rsi_generations_legacy_import_enabled`（默认关）显式导入+stamp `ownerAgentId` 已随本卡落地——一次性单向、仅补空缺归属、旧文件原样保留、读取/落盘失败 fail-closed 不导入（判据四态齐备）。
- **实施期修正（如实）**：legacy「文件在场即跳过」判据的测试编排一处——首版把 legacy 置于首次 resolve 之前，而首次 resolve（开关开）本就合法发生导入，「跳过」路径未被走到；修正为先自建 landing 再写 legacy，使第二次 resolve 真正走到在场跳过分支。生产行为无偏离。

#### A2 实测回写（归因收口复用）

- **现状依据**：`_settlePostApply`（`generation_orchestrator.py:431`）已收 `outcome`（rolled_back/applied_count），但不收 gain/gain_ci/case_regressions 等实测读数；`attribution_hit_rate`（`eval/history_ledger.py:188`）是纯函数但只有文本臂调。
- **设计**：
  - `run_iteration` 应用段把本轮实测读数（`gain`、`gain_ci`、`case_regressions`、`eval_after` 摘要、`rolled_back`）并入传给 `onAutoApplyOutcome`/`onManualApprovalApplied` 的 outcome dict（调用点在 `_runIterationBody` 应用分支，键缺省不参与）。
  - `_settlePostApply` 结算时调 `annotateAttemptOutcome`：对每条 change 写 `{fixed, missed, hitRate, passed, total, gain, rolledBack}`。参数臂 fixed/missed 判定收口调 `attribution_hit_rate`（predictedTargets vs 该参数前后实测读数）——**判定语义与文本臂同一台机器**（教义第 6 条）；参数族无逐任务分时诚实降级：只记 `{gain, rolledBack}`，`hitRate=null`（三态纪律：没测到不冒充测过）。
  - **形态先例**：lesson 级「应用后验证回写」已有先例 `validate_application`（`meta_cognition_layer/growth_log.py:447`）——本卡对账与其同构但主语不同（lesson=经验条目，本卡=世代变更），不并库、不复用其存储，只对齐「应用→回写→状态可查」的形态与命名纪律（§1.4 比对结论）。
  - 回滚代同样回写（`markRolledBack` 路径在 `_settlePostApply` 已有落点），`rolledBack=true` 进 observedOutcome。
- **判据**：同文件追加——回滚代结局带 rolledBack 落账；无逐任务读数时 hitRate=null 不编造；`attribution_hit_rate` 被参数臂调用（monkeypatch 断言单点）。
- **影响面**：`generation_orchestrator.py`（结算点）、`orchestrator.py`（outcome 增补）、`eval/history_ledger.py` 零改动（只增调用方）。净 LOC 预估 +80/−6。
- **实施记录（2026-11-30，已提交）**：红灯 5F → 绿灯定向 24 passed；A/B 基线（A1 后）617 passed → 改后同套 **623 passed 0 failed 零新增**；live-verify 真链路两轮（真影子验证、门禁均拒）+ 真 `onAutoApplyOutcome` 结算：`{'gain':0.03,'rolledBack':False}` 与 `{'gain':-0.2,'rolledBack':True}` 精确落账、hitRate 诚实缺席、终局代改判守卫在场，`A2_LIVE_OK`。净 LOC 生产池 +76/−7。
- **实施期发现与根修（超出卡面但同根因，R5 扫荡命中）**：结算状态分支对**已终局代**（门禁先拒后结算的生产序列）重复 `markRejected` 会被账本状态机正确点名拒绝——异常进 fail-soft 吞掉后**注记随同丢失**且污染 lastPipelineError。根修=`_settleReject` 守卫：合法性单源仍在本账本转移表（不复制第二份状态表），已终局代保留原终局、结算读数照常注记（对账完整性不依赖改判）。
- **诚实边界**：参数族现无逐任务读数——`hitRate/fixed/missed` 键诚实缺席（三态纪律）；`task_scores_before/after` 为文本/技能候选接入世代管线的预留契约键；`passed/total` 同为预留（`eval_passed/eval_total` 在场才写）。金丝雀窗内越界回滚（`markRolledBack` 路径）的回写不在本卡结算点，随窗结算消费面另卡（登记）。
- **形态先例落实**：与 `growth_log.validate_application`（lesson 级应用后回写）同构不同主语，未并库未复用其存储（§1.4 比对结论落地）。

#### A3 治理读面

- **现状依据**：`GET /v1/governance/rsi/status`（`governance.py:544`）透传 `orchestrator.get_status()`，加键即出街。
- **设计**：`get_status()` 增 `attemptAttribution` 键：最近 N 代（默认 20）的预测命中汇总（按 changeId 列 hitRate/gain/rolledBack/rejected），**按 ownerAgentId 分桶**；无主旧行归 `unattributed` 桶诚实标注（不冒充本 agent 证据）。零新端点。
- **判据**：`test_rsi_observation_surface.py` 追加——status 含新键且 N 代截断正确；无主行只落 unattributed 桶（隔离判据）。
- **影响面**：`orchestrator.py` 读面一处。净 LOC 预估 +35/−0。
- **实施记录（2026-11-30，已提交）**：红灯 3F → 绿灯 14 passed（观测面既有 11 判据不受扰）；A/B 基线（A2 后）623 passed → 改后同套 **626 passed 0 failed 零新增**；live-verify 真 wiring+真影子链+真结算后读真 `get_status()`：分桶键=agent 归属、窗口 20、entry 逐字段精确（hitRate=None 参数族诚实缺席、rejected=True）、无 unattributed 桶在场，`A3_LIVE_OK`。净 LOC 生产池 +49/−0。读面世代坐标用 `generationNo+changeIndex`（ChangeRef 无 changeId 字段，诚实用坐标不编造 id）；`targetId` 出街为注册表族级 id（`rsi.parameterFamily`，与 `_targetIdFor` 单源一致）。
- **批一收官（2026-11-30）**：A0+A1+A2+A3 四卡闭环，对账闭环全链贯通——提案产出点预测落账（A1）→ 应用段结算回写（A2）→ 治理读面分桶出街（A3），存储层 per-agent 分文件与行内归属为底座（A0）。批二（B1 问题投影账起步）按 §7.1 接续。

### 批二：投影与消费（P1，依赖批一）

#### B1 问题投影账（纯投影，零持久化）

- **现状依据**：世代线性（generationNo+parentNo）；无按问题归并读面（§1.5-b）。
- **设计**：新模块 `neurova/evolution/rsi/problem_ledger.py`，类 `ProblemLedger`：
  - 输入 `generations: List[EvolutionGeneration]`（由 `GenerationLedger.listAll()` 现算传入）+ **构造强制 `ownerAgentId` 参数**——**只投影归属当前 agent 的世代**（隔离硬门，见 §9）：账本行经 A1 落 `ownerAgentId` 后按其过滤；**无主旧行 fail-closed 排除**（`excludedLegacy` 计数留痕，不冒充本 agent 证据）。
  - 分组键（参数臂机械可判）：`(ownerAgentId, targetId, parameter, 方向)`——归属是第一段，同参数跨 agent 永不并组。方向取 `ref` 里 `current -> new` 的符号。**诚实边界**：参数臂的「问题」是机械键不是 LLM 根因假设；语义级根因归并随文本/技能候选接入世代管线实施（批六 F4，已立项挂起前置），不在本方案画饼。
  - 读面：`groupProblems()` 返回每问题 `{attempts: [{generationNo, rationale, predictedTargets, observedOutcome, verdict, decision, status}], attempts, hitCount, rollbackCount, lastOutcome}`（时间升序，完整保留失败尝试）；`readoutForPrompt(maxChars)` 有界投影（按「回滚数降序→最近失败优先」截断，超预算截断处显式 `…（截断）`，不给无界注入留门）。
- **判据**：新 `tests/unit/evolution/rsi/test_problemLedgerProjection.py`——同参数同方向两代归并为一问题、反向不互并；**他 agent 世代不进投影（跨 agent 判据）；无主旧行被排除且 excludedLegacy 计数正确**；失败尝试完整保留；readoutForPrompt 超预算截断且标注；空账本三态（空投影不是异常）。
- **影响面**：新模块 + `generation_orchestrator.py` 构造注入（或 orchestrator 直挂）。净 LOC 预估 +150/−0。
- **实施记录（2026-11-30，已提交）**：红灯 15F（`ModuleNotFoundError: No module named 'neurova.evolution.rsi.problem_ledger'`）→ 绿灯 15 passed；A/B 基线（A3 后）626 passed → 改后同套 **641 passed 0 failed 零新增**（+15 全为本卡新判据）；live-verify 真链路（真装配形态双 agent + 真 `onRoundProposals` 真影子验证子进程链 + 真 `annotateAttemptOutcome` 写点）后**从盘上读回**投影：per-agent 分文件在场、两轮同参数同方向归并一问题（尝试2/命中1/回滚1/方向 up）、他 agent 尝试与注入的真 legacy 无主行均被排除（`excludedLegacy=1`）、`readoutForPrompt(40)` 截断显式标注，`B1_LIVE_OK`。净 LOC 生产池 +284/−0（纯投影新模块，零持久化零账本耦合）。**偏离说明（如实）**：卡面「构造注入（或 orchestrator 直挂）」本卡不落——投影在消费点构造（B2 注入点 / C1 装配方），提前挂 orchestrator 会造出「注册无消费者」断点（协作红线），消费接线随批二 B2 同批落。方向与参数名取自 `ChangeRef.ref`（`"{parameter}: {current} -> {new}"`，字段事实源在账本，投影层不另造第二定义）；`verdict` 逐门映射（`{gate: state}`）无损出街；组序单一事实源（回滚数降序→最近失败优先→键序兜底，`groupProblems()` 与 `readoutForPrompt` 共用同一排序）。

#### B2 生成端注入（D-B 已拍板：两处都做，分批落）

- **设计（两个消费点）**：
  - **消费点一（参数臂，随批三 C1 一并落）**：投影结果作为 I_1 打分输入（见 C1）。
  - **消费点二（文本臂）**：`eval/runner.py` 变异上下文（`_mutate` 的 diagnosis/history 参数已在传，:440-456）增补「同问题历史尝试投影」段——把 `ProblemLedger.readoutForPrompt` 的产出随 diagnosis 注入 ReflectiveMutator，让 LLM 提案看得见「这个问题试过什么、成了没有」。**模型可见文本改动遵守先 case 后修纪律**（先提交对注入文本敏感的 eval case）。
  - **与既有注入通道的关系**（§1.4 比对结论的落卡）：agent prompt 侧的「经验→prompt」通道（`select_reflection_logs`，`orchestrator_reflection.py:64`）与本卡注入**不是同一条通道也不互相替代**——前者注入的是任务求解反思（主语=经验条目，消费方=agent 运行时），本卡注入的是优化器尝试投影（主语=世代变更，消费方=进化变异器）。收口动作只有一条：注入纪律借其形态——**有界（limit 硬顶）+ validated/已部署优先 + 注入留痕（注入即记，不重复注入同一段）**。
- **判据**：注入段对提案可见（桩 mutator 断言）；同轮不重复注入同一投影段（留痕幂等）；**注入段只含本 agent 投影（B1 已过滤，判据钉住透传不换源）**；case 先红后绿。
- **影响面**：`eval/runner.py` 一处注入；净 LOC 预估 +40/−2。
- **实施记录（2026-11-30，已提交）**：红灯 14F/1P（1P=「缺省逐字节一致」，旧版无新参时该判据本就成立，是有效回归判据）→ 绿灯 15 passed；A/B 基线侧 1259 passed → 改后侧同套 **1274 passed 0 failed 零新增**（−15 新判据 = 1259，逐数吻合；patch 法可逆回退实测）；live-verify 真链路（真工厂装配 + 真 per-agent 账本文件 + 真 `_mutate`→`ReflectiveMutator`→`_assembleInstruction` 全链，仅 LLM 出参桩）：投影段真进变异 prompt（`【同问题历史尝试（本 agent 投影；已证伪方案禁止重画）】- s.p(up) 尝试2 回滚1 命中0 末态rejected 假设=live 梯度尝试`）、隔离（他 agent 行零入境）、缺席诚实（无账本不注入）双判据过，`B2_LIVE_OK`。净 LOC 生产池 +183/−20。**设计落点（如实）**：①mutator 拆 `_assembleInstruction`（纯函数，先 case 后修咬合点，case `mutator-problem-history-projection-v1` 以真实拼装输出红绿自检）；②注入段补齐「试过什么」本体——B1 `readoutLine` 增最近失败尝试的假设（截断 80 字，变异器要避开的已证伪方案本体）；③纪律三件套落地：有界 1200 硬顶（`_PROBLEM_HISTORY_MAX_CHARS`）、注入即记（`logger.info` 一次/轮）、同轮缓存复用（哨兵区分未算与诚实缺席）；④case-first 守卫 `test_evolution_cases_first_batch.py` 注册面期望集合改常量词单源扩面（有意契约变更，B2 新 subject 立案同步）；⑤装配链路 service→factory→runner 三级透传，证据源 `make_problem_history_source(agent_id)` 单点（归属=执行器同口径 self.agent_id，A0 per-agent 文件+B1 构造过滤双保险，透传不换源）。**B1 投影读面顺带增强**：`readoutLine` 假设行（批二消费方驱动，回读 B1 判据不受扰）。

### 批三：策略 I_1 历史负证据过滤（P2，依赖 B1）

#### C1 CandidatePolicy I_1

- **现状依据**：`stepCandidates`（`candidate_policy.py:88`）不看历史；被拒史（`recursive_ratchet_pruner.py:140`）只流向改进器升级判定；升级通道 `ImproverVersionLedger`+`deriveImproverUpgrade`（`improver_upgrade.py:29`）齐备。
- **设计**：
  - 注册新策略版本 `I_1`（走版本台账，**绝不动 I_0**）：`heuristicScore` 在 I_0 公式上叠加历史证据项——同参数同方向最近 K 次（K 默认 3，拍板 D-C）attempt 中出现 rejected/rolledBack → 该候选降一档；出现全绿 deployed → 恢复基础分。证据源即 `ProblemLedger` 投影（装配方注入，策略对象保持纯函数形态——投影是构造期输入，不违反「同输入逐值相等可判」）。
  - **安全性质**：无历史输入时 I_1 与 I_0 逐值相等（判据钉住）——缺投影时零行为差；**证据源只取当前 agent 的过滤后投影（B1 归属硬门继承，I_1 拿不到他 agent 证据）**；升级前走 `improver_paired_probe`（`improver_paired_probe.py`）配对比较留档。
- **判据**：仿 `test_candidatePolicyI0` 写 `test_candidatePolicyI1.py`——无历史逐值等 I_0；带负证据降档、正证据恢复；版本台账入账带 measured 探针；伪造版本号拒。
- **影响面**：`candidate_policy.py`（I_1 类）、`improver_upgrade.py`（派生规则登记）、装配方接线。净 LOC 预估 +110/−8。
- **实施记录（2026-12-01，已提交）**：红灯 11F/2P（2P=伪造版本号拒等既有台账判据成立）→ 绿灯 13 passed（I_0 冻结判据 9 passed 不受扰）；A/B 基线侧 1121 passed → 改后侧同套 **1134 passed 0 failed 零新增**（+13 全为本卡判据，patch 法实测）；live-verify 真链路（真 RSI 编排器+真世代编排器+真影子链+真 B1 投影）：I_0 均值 0.75 → I_1 均值 0.375（负证据降档 ×0.5 实测）、隔离（他 agent 负证据零入境）、无投影逐值等 I_0（安全性质），`C1_LIVE_OK`。净 LOC 生产池 +137/−5。**实施细节**：I_1 构造期注入问题投影（纯函数保持）；`heuristicScore` 叠加证据项（同参数同方向最近 K=3 attempt：负证据降档、全绿恢复、混合降档优先）；`refreshProblemHistory` 按轮刷新（世代管线开代点调用，账本随行增长）；编排器装配登记 I_1 版本（台账已存在同号条目时不覆盖——既有升级谱线证据不被装配期改写）。**实施期根修（A/B 抓到）**：装配期无条件 `register(I_1)` 在台账已有同号条目（tier-drop 谱线的 I_1）时触发「同号改摘要=伪造」被拒→装配回退 I_0——改为「未知才登记」。

### 批四：换代继承健康（P1，独立可先行）

#### D1 进化面溯源标记

- **现状依据**：技能进化部署点 `_apply_to_skill`（`eval/service.py:1554`，写 manifest 正文与版本号+1；`revisions` 快照在提案期已落 config.revisions）；进化产物无「在哪个模型下进化」的溯源。
- **设计**：部署成功路径（`service.decide` → `_apply_to_skill` 应用点）把 `evolvedUnder: {provider, model, at}` 写进**该次 revisions 条目**（不碰正文 `context_template`，零运行时读面风险——消费方三处只读 context_template，revisions 是历史记录面）。读面：AgentInfo 组装（`agent.py:111` 一带）带溯源概要 + 治理面板详情（2026-11-30 拍板 D-D：双读面，与 D2 同一口径）。
- **判据**：新 `tests/unit/evolution/test_skillEvolutionProvenance.py`——部署后 revisions 末条带 evolvedUnder；正文 context_template 逐字节不变（判据钉住「只写 revisions 不碰正文」）。
- **影响面**：`eval/service.py` 部署点一处 + AgentInfo 读面（可选）。净 LOC 预估 +50/−2。
- **实施记录（2026-12-01，已提交）**：红灯 3F（evolved_under 字段缺失/KeyError/构造拒）→ 绿灯 6 passed；live-verify 真 decide 链：revisions 末条带 `evolvedUnder: {provider, model, at}`、正文照写不碰，`D1_DECIDE_OK`。净 LOC 生产池 +38/−0。**细节**：提案面 `EvolutionProposal.evolved_under`（产出点由执行器推导，与 `model_under_test` 同源纪律，真轨迹臂如实空串）；应用点写 revisions 末条（空列表补一条），只写 revisions 不碰正文。

#### D2 换代继承健康读数

- **现状依据**：`agent.py:653-707` provider/model 变更重建 `AgentLLMClient`，无任何继承痕迹；进化产物跨模型沿用无检查（§1.5-d）。
- **设计**：
  - 新模块 `neurova/evolution/inheritance_health.py`：`markInheritancePending(agentId, fromModel, toModel)` / `consumeIfDue(agentId)`。持久化走 `dataLanding` + `PersistedStateMixin` 形态（`evolution/inheritance_pending.json`，10s 节流+原子写惯例现成）。**键内嵌双段作用域 `tenantId:agentId`**（tenantId 取 agent 属主租户解析的既有单源，实施时现场核实解析入口；红线「新增键一律内嵌 tenantId 段」同款）——`consumeIfDue` 校验调用侧 agent 的租户段匹配，不匹配 fail-closed 拒绝并留痕。**零新判据零新自动行为**：标记只记录与读出。
  - 挂点一（写入）：`agent.py` 更新端点检测到 model 或 provider 实际变更且该 agent 有进化产物（D1 溯源非空）→ 打标记。
  - 挂点二（消费）：该 agent 下一次进化轮开场（文本臂 runner 开跑处 / RSI 该 agent 轮次）`consumeIfDue` → 把「继承重评」事件记入进化台账 → 标记清除。重评**就是既有门禁机器照常跑一遍**（bench_gate/holdout/门禁链），不新造第二套评估；标记的价值是让「这次过闸是在新模型下重验的」这件事在台账与读面上可见、可追溯。
  - 读面：AgentInfo 增 `inheritancePending` 布尔 + 治理面板详情读面（2026-11-30 拍板 D-D：双读面，面板带 fromModel/toModel 详情，增量约 +30 LOC）。
- **判据**：新 `tests/unit/evolution/test_inheritanceHealth.py`——无进化产物不打标记；变更才打、同名重发不打；消费后清除且台账留痕；**跨 agent 不串；跨租户 fail-closed（租户 A 的 agent 标记，租户 B 上下文消费被拒且留痕）**。
- **影响面**：`agent.py` 挂点、新模块、读面。净 LOC 预估 +125/−4。**多租户**：标记键 `tenantId:agentId` 双段作用域，消费 fail-closed 校验租户段；读面走既有属主校验——无新跨租户面。
- **实施记录（2026-12-01，已提交）**：红灯 7F → 绿灯 9 passed；A/B 基线侧 2343 passed（5 个预存失败，单跑隔离验证与改动无关）→ 改后侧同套 **2358 passed 0 新增失败**（+15 全为本卡判据；失败集合与基线逐一致）；live-verify 真链路：真 decide 写溯源 → 挂点一真证据检查（manifest 真形态）打标记（`gpt-4o→gpt-4.1`）→ 同名重发不打 → 挂点二消费清除 → 跨租户 fail-closed，`D12_LIVE_OK`。净 LOC 生产池 +110/−4（inherits 新模块 +80、端点 +48、文本臂 +32、读面并入端点）。**实施期根修（live-verify 抓到）**：`hasEvolutionEvidence` 初版把 `list_skills()` 的摘要 dict 列表当 skillId 遍历——真库读面形态错配导致证据检查恒 False（单测 mock 未覆盖真库形态），根修为取 `summary.get("id")` 再查详情；标记 store 数据根切换感知（`NEUROVA_DATA_DIR` 变化即重读，不拿旧账冒充新账）。

### 批五：门控第三态与评分别升级（已拍板立项，E1 默认关）

#### E1 窄化重试门（默认关）

- **现状依据**：`_openAndShadow`（`generation_orchestrator.py:266`）门禁不过 → 直接 `markRejected`；`should_rollback`（`rollback_manager.py:145`）例级回归 allowance=0 全有全无。
- **设计**：
  - 治理设置加键 `rsi_narrow_retry_enabled`（默认 `false`，`governance_settings.py` 现有 17 键形态同款，`resolve_flag` 口径 env > 设置 > 默认）。
  - `_openAndShadow` 门禁 overall 不过时，若①开关开、②失败门属 G2 业务/G3 回归（**G0 存活失败不重试**——结构问题不是幅度问题）、③本轮未重试过：对每个 `shadowChange` 的参数覆盖做**一次窄化**（`new_value = current + (new−current)/2`，向现值退半步），重新走全量 `ShadowVerify`+`GateChain`；过 → 以窄化值落判据与裁决（`ChangeRef.ref` 注记「窄化重试通过：原值 X」）；不过 → 原样拒绝留档。
  - **两轮判据都留账**：首轮判据键加后缀 `.preNarrow`，账本完整可归因；每轮至多一次重试；仅参数族（文本候选窄化语义另批）。
  - **不放松声明**：例级回归地板对重试候选同样 allowance=0；重试不改变 `should_rollback` 任何读数。
- **判据**：新 `tests/unit/evolution/rsi/test_narrowRetryGate.py`——开关关零行为差（逐值）；G0 失败不重试；窄化值代数正确；重试过门两轮判据齐留账；重试再败原样拒绝；每轮只一次。
- **影响面**：`generation_orchestrator.py` 拒绝分支 + `governance_settings.py` 一键。净 LOC 预估 +90/−2。
- **实施记录（2026-12-01，已提交）**：`rsi_narrow_retry_enabled` 治理键（默认关，evolution_settings 布尔收敛表同批）；`_openAndShadowNarrowRetry` 重试分支（窄化代数 `narrowCandidateValue` 静态方法、G0 不重试、G2/G3 才重试、每轮至多一次、仅参数族）；live-verify 真链路：窄化代数 0.02→0.3 首轮验证、窄化值 0.16 二次验证、ref 注记「窄化重试通过：原值 0.3」、首轮判据 `.preNarrow` + 次轮原键双留账、开关关零行为差（直接拒绝不重试）、G0 失败不重试，`E12_LIVE_OK`。**不放松声明**：例级回归地板对重试候选同样 allowance=0；重试不改变 `should_rollback` 任何读数。**状态机口径**：重试两轮判据经 recordVerdicts 走 proposed→shadowTesting→gated 状态转移（首轮后缀键、次轮原键），一次重试不改任何回归读数。**实施期根修（live-verify 抓到）**：`replace` 未导入（NameError）、frozen dataclass 直赋 ref（FrozenInstanceError→replace 重建）、判据键真实名 `g2Business/g3Regression`（非 g2/g3）。

#### E2 参数臂重放差分快评（顺手清理同行）

- **现状依据**：中筛 `quickEvalScore` 是启发式快评非真实执行（§1.3）；`replay_alignment_score`（`task_yardstick.py:37`）已是确定性真实路径重放。
- **设计**：装配方把中筛回调升级为重放差分：`quickEval(candidate) = replay(候选参数) − replay(现参数)`（同一结局流；输入形态 `Dict[tool, List[(ts, ok)]]` 与 `AdaptiveToolWeights` 窗口现状一致）。候选无参数差（非参数族候选）→ 诚实回退启发式并留痕。重放平稳性边界由现有 `stationarity_drift` 告警读数照常透出（读数不阻断）。中筛候选数即 keep_count（个位数），每次重放 O(entries×tools) 内存计算，零 LLM。
- **判据**：新 `tests/unit/evolution/rsi/test_replayDeltaQuickEval.py`——同候选同流差分为 0（确定性）；劣化候选差分为负；非参数候选回退留痕；A/B 共享文件零新增失败（`orchestrator.py` 装配段在共享文件上，按 §4 测试纪律先回退基线再比对）。
- **影响面**：装配回调一处（`orchestrator.py`）+ 新回调模块。净 LOC 预估 +70/−5。
- **顺手清理**：删 `orchestrator.py:1061/1063` 重复的 `generate_optimizations` 调用（保留一处），净 LOC 负方向。
- **实施记录（2026-12-01，已提交）**：红灯 8F（含顺手清理结构守卫实证重复调用在场）→ 绿灯 8 passed；A/B 基线侧 632 passed → 改后侧同套（含 E1 判据）**648 passed 0 failed 零新增**；live-verify 真链路：重放差分改善 +0.15 / 劣化 −0.15 / 同值 0 / 非参数族回退 0.7，`E12_LIVE_OK`。净 LOC 生产池 +274/−6（E1/E2 两卡合计）。**实施细节**：`replay_delta_quick_eval.py` 新模块（REPLAY_PARAM_FAMILY 参数族单源、setpoint 回退同密封档纪律、insufficient_data 诚实回退）；重放对齐分对参数幅度敏感性实测（排序分位只认序——测试流按「先胜后败/先败后胜」设计使翻转点随幅度移动）；顺手清理实测（结构守卫钉住单调用）。

### 批六：原登记批四卡（2026-11-30 拍板全立项，排期分三档）

- **F2 对比式提案进化**（随批二顺手落）：`eval/runner.py` 同轮最好/最差候选成对摘要注入变异上下文（与 B2 消费点二同机制，候选级粒度）。
- **F2 实施记录（2026-11-30，已提交）**：红灯 9F/2P（2P=缺省逐字节一致回归判据）→ 绿灯 11 passed；A/B 基线侧 1274 passed → 改后侧同套 **1285 passed 0 failed 零新增**（+11 全为本卡判据，逐数吻合）；live-verify 真 run 生产变异链（`_mutate`→`ReflectiveMutator`→`_assembleInstruction` 全真，仅 LLM 出参桩）：首轮变异对照段诚实缺席（不编造未产出候选）、第二轮变异时已评测的最好候选在场（`最好(得分0.90): 基础正文改进AAA有效改法版本`）、run 直读完整对照（最好+最差齐）且有界 900，段标题与「对比着改」指令真进 prompt，`F2_LIVE_OK`。净 LOC 生产池 +109/−2。**实施细节**：run 级状态（best/worst score+text）三处评测点累积（多变体并行路径/主循环/修复轮），累积即失效段缓存重算；同候选同分如实单列不重复；首轮诚实缺席、与 B2 投影段解耦可独立缺席；case `mutator-candidate-pair-v1` 立案（markers 红绿自检）。**实施期根修（A/B 抓到）**：多变体路径 `survivors_scores` 三元组解包写成二元组——单跑新判据未覆盖、生产 A/B 全量当场抓出并根修。
- **F1 行为规则触发条件列**（随文本候选接入世代管线时机细化实施）：`dreaming.py` `behavior_rules`（:90，键 kind+decision）加 `trigger_condition` 列（schema 迁移走 `register_migration` 递增版本，:105 先例）；规则升格与判定面读条件。价值：专业化规则可带触发前置，回归时收窄条件而非删规则。
- **F4 语义级根因归并**（随文本候选接入世代管线时机细化实施，与 F1 同档）：B1 机械键升级为 LLM 根因假设归并（归并判据由提案端自报，不引相似度模型）。
- **F3 逐任务执行前检查单**（立项但实施前置=成本评估关）：任务到达时从 prompt+工具 schema 派生原子二元判据 + 两层评分（确定性沙箱层 + 语义轨迹层）。依赖逐任务评分预算通道；**先出成本评估（每任务一次 LLM 评分的 token/时延口径）报批，评估不过则维持登记不实施**。
- **批六纪律验收（2026-12-01，如实）**：F1/F4/F3 前置现场核实均未达成，维持登记态不实施（§6 条 7 纪律本身）：
  - F1/F4 前置「文本/技能候选接入世代管线」：现场核实 `target_registry` L2 层注册条目均为 kernel 禁止项（forbidden 门），`generation_orchestrator` 候选生成面仅 L1 参数族（`_changeRefFor` 只产 parameter kind）——文本臂（`eval/runner.py` 变异链）仍未接线世代管线，前置未达，F1/F4 不开工；
  - F3 前置「成本评估报批」：逐任务 LLM 评分的 token/时延口径评估文档未产出、未报批，F3 不开工；
  - F2 已随批二验收（见上），批六完成定义中「成对摘要对变异器可见且同轮不重复注入」由 F2 实施记录（真实拼装输出红绿自检 + 生产变异链 live-verify）满足；
  - 本批零生产改动（净 LOC 0/0），仅纪律闭环。

---

## 4. 与既有件的收口关系（教义第 6/7 条逐条）

| 既有件 | 收口动作 |
|---|---|
| `attribution_hit_rate`（`eval/history_ledger.py:188`） | 升格为**跨臂唯一归因机器**：文本臂已消费，参数臂 A2 接入同一函数；判定语义一处定义 |
| `GenerationLedger` | 唯一持久化事实源；`ProblemLedger` 纯投影零存储，不造第二份账 |
| `ImproverVersionLedger` / `I_0` 冻结判据 | C1 走版本通道注册 I_1，I_0 一字不动 |
| `annotateCanaryWindow` 注记先例 | `annotateAttemptOutcome` 同形态（注记不进状态机） |
| `task_yardstick.replay_alignment_score` | E2 直接复用，不新造执行化评分别 |
| `PersistedStateMixin` / `dataLanding` | D2 继承标记持久化沿用同一底盘惯例 |
| `governance_settings` 键面 | E1 开关沿用 resolve_flag 三级口径 |
| **经验反哺**（`experience_feedback.py`，RSI 四系统信号源之一） | **零改动**：其信号面（系统级汇总）是既有通道，本方案不动；B1 投影是逐尝试粒度的**补集**不是替代（§1.4 比对） |
| **反思日志**（`growth_log.py` + `select_reflection_logs`） | 主语不同（lesson vs 世代变更）不并库；A2 对账形态对齐其 `validate_application` 先例；B2 注入纪律借其「有界+validated 优先+注入留痕」形态 |
| **技能经验库**（`skill_experience.py`） | 零交点：主语=技能使用经验（HITL 待审/成败计数/描述合成），与本方案无共享主键；D1 溯源写 revisions 与其 `config.revisions` 落点相邻——D1 实施前现场复核 revisions 条目 schema，只增键不改既有键 |
| **教训归因**（`skill_attribution.py`） | 零交点：其归因方向是「MetaLedger lesson → 技能」，本方案 A2 归因方向是「候选预测 → 实测」，判定机器不同（前者置信度倒排、后者 `attribution_hit_rate`），互不替代 |
| **结晶经验检索**（`crystallized_experience_manager.py`） | 零交点：任务求解检索读面，本方案无检索语义（投影直接现算） |
| MemCore 记忆体系 | **不接线不掺和**：改进记忆保留策略相反（失败记录永不遗忘），落 evolution/ 体系 |
| 2026-11-21 详案世代闭环 | 本方案全部卡在其闭合管线上加装，无一处改其状态机语义 |

## 5. 安全红线

1. 任何一代演化不可能因本方案新增逻辑而绕过 G0–G3 任一道门；E1 重试候选全量过门。
2. `I_0` 逐值判据是红线：批三实施前先跑 `test_candidatePolicyI0` 取绿基线，实施后零漂移（A/B 双向）。
3. 账本 payload 版本升位必须带旧版读回判据（旧档案在产线存在）。
4. 投影与读面零写路径：`ProblemLedger`/`attemptAttribution` 只读，杜绝「读面写状态」的旁路。
5. D2 不引入任何自动处置：标记与读数而已，处置永远走既有门禁与人工通道。
6. 模型可见文本改动（B2/F2 注入段）先 case 后修，case 标注来源（本方案 §0 判断 1）与成本口径。
7. 批六挂起前置未达成不开工：F1/F4 须待文本/技能候选接入世代管线的时机落地，F3 须成本评估报批通过；前置未达时维持登记态，不以「已立项」为由提前实施。
8. **租户/agent 隔离为全卡基线（仓红线同款）**：每卡红绿判据必含跨 agent 不串用例；涉租户键/标记的消费面必含跨租户 fail-closed 用例；live-verify 须含双租户证明互不串账；投影/打分/注入任何一处拿不到归属证据时按 fail-closed 排除（excluded/unattributed 留痕），**不冒充本作用域证据、不跨作用域合并**。

## 6. 全局验收判据（DoD）

- 批一完成定义：**A0 先行验收**——两 agent 实例并跑各自落盘互不覆盖（真链路双 agent live-verify，检查两文件各自完整）；legacy 默认不迁移旧文件原样保留。A1–A3：任一世代的 `ChangeRef` 可读回 predictedTargets 与 observedOutcome；回滚代与被拒代的结局同样在账；`/v1/governance/rsi/status` 出 `attemptAttribution`；红绿证据三件齐 + 真后端 live-verify（真链路跑一轮迭代，读回对账 JSON 原文）。
- 批二完成定义：同参数同方向多次尝试在投影中聚为一个问题且时序完整；readoutForPrompt 有界。
- 批三完成定义：I_1 入版本台账、配对探针留档、无历史时与 I_0 逐值相等。
- 批四完成定义：换 provider 后 AgentInfo/台账可见继承待重评；下一进化轮消费并留痕；无进化产物的 agent 全程零影响。
- 批五完成定义：开关关时全链路逐值零差；开关开时 G0 失败不重试、重试全量过门、两轮判据齐账。
- 批六完成定义：F2 随批二验收（成对摘要对变异器可见且同轮不重复注入）；F1/F4/F3 为**挂起前置态**——完成定义在各自前置达成后的细化批里落（F1/F4 随文本候选接入时机，F3 随成本评估报批），本方案只验收「前置未达不实施」这条纪律本身。
- 全局：A/B 零新增失败（共享文件逐行比对）；净 LOC 逐卡提交说明列去向；**live-verify 含双租户证明互不串账（§5 红线 8）**。

## 7. 拍板结果（2026-11-30，用户逐项交互裁定）

- **D-A 实施范围 = 全五批**。批一→批三为依赖链串行，批四/批五独立可并行（共享热区文件按 patch 法协同或串行）。**2026-11-30 追加指示：账本写覆盖缺陷优先修复 → 增批一 A0（P0 最先卡）**。原三选项影响面记录（含 A0 后更新）：全五批约 920 净增 LOC（逐卡加总，含租户隔离补强与 A0 增量；批五 E1 默认关无行为风险；代价=共享文件多批触碰、A/B 纪律成本高）；只批一+批四约 465；只批一约 290。
- **D-B 注入消费点 = 两处都做，分批落**。消费点一（I_1 打分注入）随批三，消费点二（文本臂 prompt 注入）随批二；后者模型可见文本改动先 case 后修。
- **D-C I_1 历史窗口 K = 3**。负证据只降档不清零；同参数同方向最近 3 次尝试出现 rejected/rolledBack 才降一档。
- **D-D 继承读面挂点 = AgentInfo + 治理面板双读面**。AgentInfo（`agent.py:111` 组装面）带布尔与概要；治理面板带 fromModel/toModel 详情；增量约 +30 LOC。
- **D-E 登记批 = F1–F4 全立项**（升格批六）。排期三档：F2 随批二顺手落；F1/F4 随文本候选接入世代管线时机细化实施；F3 立项但实施前置=成本评估报批，评估不过维持登记不实施。

## 7.1 实施顺序（拍板后落定）

批一（**A0→**A1→A2→A3）→ 批二（B1→B2→F2）→ 批三（C1）串行为主线（A0 为 P0 最先，是 A1/B1 的存储前提）；批四（D1→D2）、批五（E2→E1）为并行支线（无依赖，可与主线错峰会话或随后串行）；批六余量（F1/F4/F3）挂起待各自前置（文本候选接入时机/成本评估）达成后另批开工。

## 8. 风险登记

- **候选枯竭加剧**（C1/K 过大）：RSI 历史有「参数族候选枯竭」前科（2026-11-21 详案 §1.4）；缓解=K=3 起步 + 负证据只降档不清零 + 零候选轮如实空转留痕（既有语义）。
- **投影规模**：世代千级后 `listAll()` 全量重整变慢；缓解=投影侧按最近 N 代截断入参（A3 的 N=20 同款口径），并登记性能读数。
- **重放平稳性**（E2）：结局流分布漂移时差分读数失真——现有 `stationarity_drift` 告警照常透出，suspect 时不产判据只留痕。
- **共享文件竞态**：`orchestrator.py`/`generation_orchestrator.py` 是多会话在途热区——每卡提交 `--only` 点名、A/B 用 patch 法不裸 stash（仓内存档技法）。
- **注记滥用**：`annotateAttemptOutcome` 任何状态可写——判据钉「只注 observedOutcome 键集，未知键拒绝」，防它演化成第二写入通道。
- **F3 成本敞口**（批六）：逐任务检查单=每任务一次 LLM 评分，任务量放大时 token/时延线性上涨——缓解=成本评估报批关（§5 红线 7）+ 预算通道成熟前不接生产任务流。
- **账本全局文件混写（2026-11-21 详案 §10「无租户段」的存储层具体化）**：生产装配下每 agent 各建 `GenerationLedger` 实例（`agent_wiring.py:92`）但 statePath 同一全局文件——多 agent 并跑时整文件 tmp+replace 相互写覆盖、读侧混入他 agent 行。**已立项为批一 A0（P0 最先卡，用户指示优先修复）**：按 agent 分文件根修，legacy 默认不迁移 fail-closed；残余风险仅剩「部署者显式用 env 指向共享路径」这一显式选择（启动警告留痕）。

## 9. 多租户影响面（2026-11-30 按仓红线补强重写）

**如实结论**：本方案初稿 §9 只写「不扩既有缺口」，经按隔离红线逐卡复查，该说法**不成立**——B1/C1/B2 是账本的**新消费面**，若直接消费无归属的混账（账本行本无 agent 归属字段，多 agent 数据在同文件混合），会把「不扩缺口」变成「放大缺口」：跨 agent 的尝试被并成一个问题组、他 agent 的失败证据打进本 agent 的候选打分与变异上下文。已按红线补强，本版口径如下：

- **代内归属先行（A1 扩展）**：`EvolutionGeneration` 增 `ownerAgentId`（开代时从所挂 RSI 编排器取 `agent_id` 落账；agent 单属主租户，归属到 agent 即隔离到租户）；旧行无键读回为空。
- **消费面强制过滤（B1/A3/B2/C1 继承）**：`ProblemLedger` 构造强制 `ownerAgentId`、只投影本 agent 世代、无主旧行 fail-closed 排除留痕；`attemptAttribution` 按 ownerAgentId 分桶、无主行落 `unattributed` 桶；B2/C1 证据源只取过滤后投影。
- **D2 双段键**：`tenantId:agentId` 内嵌（tenantId 取 agent 属主租户解析既有单源），消费 fail-closed 校验租户段。
- **不新增跨作用域面**：新增字段/键均为代内或 agent 作用域对象，投影按归属重整**禁止跨作用域合并**（红线 8）；A2 观测读数取本 agent 自身测量，天然同作用域；E1/E2 在编排器实例内运行，单 agent 作用域。
- **每卡判据含隔离用例 + live-verify 双租户证明**（红线 8；A1/B1/A3/B2/D2 判据已列，其余卡在同一判据文件补）。
- **诚实边界（2026-11-30 用户指示后更新）**：账本**写覆盖**原拟「登记不修另案」，经用户指示改为**优先修复**——升格批一 A0（P0 最先卡）：按 agent 分文件根修（R1 修复点在路径派生上游），legacy 迁移 fail-closed 默认不迁移。A1 归属字段以 A0 为存储前提。治理读面（governance.py 各端点）现状为 admin 门 + 按目标 agent 实例取账本（`_requireGenerationLedger:728`），本方案不改其门控形态。

## 10. 不做清单

1. 不把改进记忆写进 MemCore 或复用其准入/温度/遗忘治理（保留策略相反）。
2. 不造第二套归因/对账机器（`attribution_hit_rate` 唯一）。
3. 不放松例级回归地板与任何一道既有门（E1 是拒绝前的窄化重试，不是回归预算）。
4. 不引入外部评分公式与数值形态（组内标准化适应度、优先级权重表等一律不搬；只采纳「同批执行、组内比较、净增益过门、条件收窄」结构判断）。
5. 不做无界 prompt 注入（投影一律过 `readoutForPrompt` 预算）。
6. 文本/技能候选接入世代管线不在本方案范围（2026-11-21 详案 P1 在途面，本方案只预留 `predictedTargets` 接口形态）。
7. 不为窄化重试新建开关面以外的治理端点（开关挂在既有 governance_settings）。

---

## 附：实施顺序建议

与 §7.1 一致：主线 批一（A0→A1→A2→A3）→ 批二（B1→B2→F2）→ 批三（C1）；支线 批四（D1→D2）与 批五（E2→E1）无依赖可并行会话拆分——但 `generation_orchestrator.py` 与 `orchestrator.py` 为共享热区，并行会话须按「同文件在途 hunk 用过滤 patch 精确暂存」纪律协同（仓内存档技法），或串行执行避免叠加。批六余量（F1/F4/F3）挂起待各自前置达成。

---

## 11. 后续增量（2026-12-16）：尝试级策略来源 + 跨期证据隔离（C2）

**来源**：2026-12-10 复读 arXiv:2611.18856v2 的 provenance 字段（逐尝试记 domain/benchmark/policy/round）后识别的本仓真缺口——世代账本 `ChangeRef`/`EvolutionGeneration` 无逐尝试策略模型来源，换 provider/model 后旧模型的失败证据仍以同等权重参与 I_1 打分；D2 只标记「继承待重评」，不隔离旧证据。

**设计**（单卡，P1）：

- **来源落账**：`EvolutionGeneration.policyContext`（只认 `provider`/`model` 非空键，单源归一 `normalizePolicyContext`）；开代点 `GenerationOrchestrator._openAndShadow` 经 `policyContextProvider` 现读并写入（生产装配 `wireAgentRsi` 从运行时 `llm_client`／`agent.config` 派生，换模型实时可见）；payload 版本 2→3，旧档缺键读回空（来源未知，不编造）。
- **同期判定单源**：`samePolicyContext(attempt, current)` 三态（True 同期／False 跨期／None 未知；只有一侧已知的键判 None，不冒充同期）。
- **投影与读面**：`ProblemLedger` 构造可带 `currentPolicyContext`，逐 attempt 带 `policyContext` 与 `samePolicyContext`；治理读面 `attemptAttribution` 逐条带同上字段并在顶层带 `currentPolicyContext`。
- **证据消费（I_2，走版本台账）**：`CandidatePolicy.I_2` 同期（含无来源旧行 None，向后兼容）证据按原权重（负证据 ×0.5 降一档）；同期证据在场时跨期证据不参与（同期优先）；无同期证据时跨期负证据只降半档（×0.75，不清零）。I_1 行为不动；I_2 注册同规「台账未知才登记、同号不覆盖」；`fromLedgerEntry` 可按换版条目重建。
- **不放松**：无历史投影时 I_2 与 I_0 逐值相等；不触 G0–G3／G4 任何门；不改模型可见 prompt 文本（B2 `readoutForPrompt` 原样）。

**判据与实测**：红灯 `tests/unit/evolution/rsi/test_policyProvenance.py` 收集期 `ImportError: cannot import name 'CROSS_CONTEXT_EVIDENCE_PENALTY'`（1 error）→ 绿灯 19 passed；定向回归 160 passed；全目录 A/B（`tests/unit/evolution/rsi/`）：基线 703 passed / 0 failed，改后 389+333=722 passed / 0 failed（+19 全为本卡判据，零新增失败）。**live-verify**：真 `wireAgentRsi` 装配 + 真版本台账换版（装配出 I_2）+ 真 `GenerationLedger` 落盘读回 + 真 `ProblemLedger` + 真 `get_status`（仅影子子进程验证用确定性桩）：`gen1 rejected policyContext=prov-a/model-a` → 切换 `prov-b/model-b` 后 `genOrch.currentPolicyContext()` 实时更新 → 跨期仅负证据 `cross_only_score=0.375`（×0.75）→ 同期再拒 `same_negative_score=0.25`（×0.5）→ 反向不降档 0.5 → `attempt_contexts` 标注 `[False, True]` → `payload_version=3` 落盘读回一致，`PROVENANCE_LIVE_OK`。

**诚实边界**：生产默认装配仍为 I_0；I_2 与 I_1 一样只经改进器版本台账通道被选中（本次 live-verify 经预注册换版条目验证该通道可达）；是否把默认策略切到 I_2 属另行拍板的行为变更。

**A 收口（2026-12-16 用户拍板选 A）：补生产激活通道，形成真闭环**

- **治理键**：`EvolutionSettings` 增 `rsi_cross_context_evidence_enabled`（默认关，布尔收敛表同批；API `SettingsPatch` 白名单 + 治理页运行参数区开关 + 11 语言 locale 同批）。关＝零行为差（维持 I_0/I_t 台账既有选择）；开＝装配期在无台账换版条目时选 `I_2`（`I_2` 仍先走版本台账登记；有升级条目时台账证据优先）。
- **实测**：红灯（开关四测）3 failed（缺字段/开关未接线）→ 绿灯确认后 24 passed；定向后端 59 passed；全目录 A/B 仍 389+337=726 passed / 0 failed（较上轮 +4 新判据，零新增失败）；前端全量 vitest 387 files / 3053 passed（1 skipped / 16 todo）＋`npx vue-tsc --noEmit` 零错。**live-verify**：`switch_off_policy: I_0` → `switch_on_policy: I_2`（真 `wireAgentRsi` 装配读治理键）→ 切换模型后 `cross_only_score=0.375` / `same_negative_score=0.25` / `attempt_contexts [False, True]` / `get_status` + 落盘读回一致 → `SWITCH_AND_PROVENANCE_LIVE_OK`。
- **闭环链路**：开代写 `policyContext` → `ProblemLedger` 投影标注同期/跨期 → `I_2` 打分消费（跨期负证据降半档）→ 下代继续落账，默认关无行为风险；开关可在治理页开合。
