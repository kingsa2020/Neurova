# reference_ai vs Neurova：从五模态脑信号模型到预测式 Harness（总报告，2026-12-12）

> **性质**：外部参照项目机制研读 + 本仓设计备稿（研究参考，不作事实源；未过评审前不动生产代码）。
> **参照项目**：代号 `reference_ai`——一个 2026-12 开源的五模态脑信号基础模型（EEG / MEG / iEEG / fMRI / fNIRS 统一编码）。论文 59 页随仓库发布；代码 MIT，权重 CC BY-NC 4.0 且限定研究用途。按本仓纪律，全文不出现项目、作者与权重实名。
> **研读快照**：2026-12-12。外部事实源＝仓库 README、模型卡、随仓库发布的 59 页论文 PDF；本仓事实源＝工作树 `main` 逐条 `file:line` 核验。
> **单文档收口（R8）**：原「主报告 + 记忆/本体专项深挖 + PHL 设计备稿 + MIE 设计备稿」四份已合并为本文件，旧四份退役删除；本文件是唯一现行版本。教义原文以 [`AGENTS.md`](../../AGENTS.md) 为准。
> **本文纪律**：**不与 agent OS 做总分对比**（对象域不同，总分无解释力）；只评可迁移度与本仓缺口；不引用第三方实名、不写“对齐 XX 实现”；研究参考不作事实源。
> **结论先行**：可直接复用的代码为零；可迁移的是**共享坐标 + 掩码补全 + 结果接地**三件套。本仓的真缺口不在“再加一套模型”，而在：记忆外层融合丢失共享坐标、本体评测停在“接线态”、框架缺少**预测—观察—误差—决策**回路。解法是 PHL（框架原生预测/决策，零额外 LLM token）+ MIE（推理即补全，复用既有证明器/溯因/推演）。
> **当前状态（2026-12-15）**：P1-10 已拍板 **A**（`fuseRecallSources` 取代链级 `fuseRetrievalResults`，内层 `_rrf_fusion` 保留）；稳定性方案见 §3.2.1。P0 部分（M1 质量契约/八生产方/RecallCoordinate 已补；O1 生产 25/25 有 gold、模拟域 25/25 exact）；P1/P2 为最小切片，未全量；详见 §10.3 复核与任务卡；**S1/S5/S6 已闭**；**S2 代码已实现且配对黄金集 A/B 已跑通**（`off / shadow / on`，30 条查询，3 次复跑；`off==shadow` 三次逐项不变 0.7667/0.6494/trap 3，`on` hit5 稳定 0.8000、MRR 0.6789、trap 3，meanTopOverlap 0.9810/meanKendallTau 0.9800；top10 口径 hit@10 0.8667→**1.0000**、MRR 0.6616→0.7047、条件 trap 4→4（raw 4→5 属召回增益副作用）；**2026-12-14 默认已切 on（模拟 15 批/14 天人工拍板；真实观察仍 0；S7 已退役 bc2475d6c）**）；**S4 窗口已实现**（3×100 错误率 >1% + p95 >50ms 绝对上限 + 连续错误阈值 3；配对延迟基线随 S7 退役（旧融合已删））；S7 已退役（旧链级 RRF/开关/配对基线删净）；观察期门禁 `evaluateObservationGate` 已落（3 批/≥14 天/指标下限，simulated 如实标注）。**M1/O1/M2/M3/M4/M5/O2/O3 已提交并推双远端（5800d54e5 + 8e6a850ff…8523e9144 + fe181c46f + f09ba3ace）**；**O1 掩码子集已落地**（含模拟生产域真值包 12 CQ）（`FactExclusion` 只读排除 + `proveGoal`/`explainGoal` 下沉 + 真库掩码基准：derivable exact 1.0、unrecoverable missing 1.0、leak 探针为真、只读 6→6、reliability 1.0；CQ `expected`/`accuracy` 管道已落（生产 CQ-02 1.0/439、CQ-03 1.0/254、CQ-05 kai 1.0/7 measured；生产 default CQ-01 1.0/2（`high_risk_order` 手工风险策略 + `agent_dependent_component` 真实架构事实：PostChatPipeline part_of Neurova + depends_on Agent）、CQ-05 1.0/14、CQ-10 1.0/3（knownAt）已 measured；kai CQ-01 无命中主体仍 unevidenced））；M2 掩码重建探针 + 合并审计 + 召回指标已落地（8+3+47 passed；行为门因现行准入已是近等价/子串而不设，避免死门）；**M3 foresight 最小闭环已落地**（迁移/生产/索引门/验证，8+34 passed）；**O2 实体坐标已落地**（SourceEntityAdapter + 企业键 + 记忆 TKG metadata.externalId→memory:<id>，7 passed）；**O3 结果接地最小切片+校准/分组+复核队列已落地**（fact_outcome，10 passed）；**M4 合并统计/复核读数已落地**（4+34 passed）；**M5 每源校准影子诊断+只读读面已落地**（`samplesFromFacts` + admin 端点，10 passed）；**O4 源条件化裁决已落地**（自动信任 + admin 源信任读面，9 passed）；**O5 离散码本+候选队列+本地 embedding 语义标签生成+前端审批面板已落地**（真库 251 主体→15 候选，auto 2 已批准；后端 31 + 前端 3045 passed）；**PHL-P0 预测账已落地**（三头/JSONL/真账本回放 + admin 读面，默认关；真工具账本 AUC 0.6663（约 34 failure ≥30/类）、selfPerf 真账本 AUC 0.5593→P1 已落地默认 shadow）；**MIE-P0 掩码推理控制层 + P1 admin shadow 读面已落地**（真库掩码补全/反事实归因，只读零写）；**P2-A WorkspaceState v1 已落地**（池上只读稳定投影 + `/context/workspace`）；计数卫生已收口（planned/executable 分离、前端不再读 `tests_count`）。

---

## 0. 结论摘要

1. **形态判断**：reference_ai 是脑信号基础模型，不是 agent 框架。它解决“五种神经影像设备如何用一个编码器统一表示”，与 Neurova 的“多源记忆/知识如何统一召回”结构同构、领域不同。直接搬代码/权重不可行（接口 + 许可）。
2. **三条可迁移母题**：
   - **共享坐标**：每模态 tokenizer + 共享 token 空间（时间/位置/类型/设备）；
   - **掩码补全**：75% 掩码重建；
   - **结果接地**：刺激特征全掩码，从内部状态预测外部目标；另回归 log 标准差，防止归一化洗掉绝对幅度。
3. **本仓已对齐**：`evolution/eval` 的 holdout/heldout 双集、`leak_critic`、`blind_selection`；RSI 的 `sourceWeights` 加权轮询；睡眠巩固的 triage/合并准入/冲突账本。不要重复造轮子。
4. **真缺口（按深度排序）**：
   - **记忆三层融合各用各的尺子**：内层 `NeurovaRecall` 默认 `fusion_mode="legacy"`（`neurova_recall.py` 默认值；`mem_core.py:632` 只在 D-11 开时切 `rrf`）；D-11 开时才是加权 RRF（`Σ w/(60+rank)`，典型约 0.006–0.012）；外层 `UnifiedRetriever._dedup_rank` 把 CSE 温度 0–100、MoE 0–1、Recall legacy 的大分（注释自述 1e28；本次 live-verify 实测 **2e42**，`neurova_recall.py:1339-1340`）或 RRF 小分直接按 raw score 混排；链级再由 `memory_retrieval_chain.py:547` 的 D-11 RRF 或 legacy 选最高 quality。`UnifiedRetrieverAdapter.get_quality_score` 用“条数 + 关键词重合”，MoE/Cache/Fallback 又各有公式。旧账 `docs/specs/2026-09-21-memory-knowledge-foundation-audit.md:147/161` 已登记“各源 score 量纲不同直接混排”“源之间没有统一打分”，本次复核仍在。**这是代码级推断，待 M1 实测。**
   - **本体评测停在“接线态”**：`cq_matrix` 的 status 是 `hasattr` 探针，不是问答正确率；`abduction.explainGoal` 能返回缺失前提却没被当掩码补全器；`knowledge_facts.adoption_outcome` 已存在却没有“预测结果”的接地评测。
   - **框架缺少预测/惊奇/决策回路**：有 LLM 反应式循环、显式计划、符号推演、元认知，但没有“预测→观察→误差→更新→决策”的控制层。
   - **foresight 半空槽**：`association_cues.py:28` 已声明 `foresight`，全仓零生产者；但 `cueRowsForIndex`（`:266-295`）会消费**任何 kind**，所以一旦写入且无“已验证”过滤，未验证前瞻会直接污染召回。缺的是生产者 + 验证列 + 索引过滤，不是“消费者也没有”。
5. **解法分层**：
   - **PHL（Predictive Harness Loop）**：WorkspaceState + 六个框架原生预测头 + 结构化 SurpriseRouter + 决策表；LLM 只提案，框架做预测/验证/裁决；**PHL-P0（shadow 预测账）零额外 LLM token**，但它是独立轨道，不占全局 P0。
   - **MIE（Masked Inference Engine）**：把“推理即补全”焊到 `backward_chaining.proveGoal` / `abduction.explainGoal` / `FactExclusion` + `simulation.runSimulation` 上；四类算子 + 闭包子项 + 迭代到不动点 + 必要前提归因；**MIE-P0（离线基准）零额外 LLM token**。
   - **编号规则**：全局 P0/P1/P2 只用于 M1/O1 等主线卡；PHL/MIE 用 `PHL-P0/P1/P2`、`MIE-P0/P1` 表示各自轨道阶段，不混用。
6. **反直觉校准**：五模态联合相对单模态只 **+1.0**（仅 MEG +2.9、iEEG +1.4 显著，其余不亏不赚）。**“统一”本身不是银弹**；RRF 的合理预期是小幅正收益，必须黄金集 A/B。
7. **优先级**：P0 = **M1 共享召回坐标** + **O1 掩码事实补全/CQ 能力矩阵**；P1 = M2 掩码重建、M3 foresight 闭环、O2 共享实体坐标、O3 结果接地；P2 = M4 绝对强度/不确定性、M5 每源校准、O4 源条件化裁决、O5 离散码本。**D-11 降为 M1 子项**（先修外层再跑）。
8. **顺带核出的本仓漂移**：`/benchmark/suites` 宣称 50/30/40/20/25 题，实际注册 6/4/4/4/0；前端 `BenchmarkPage.vue:32` 读 `tests_count`，后端从不返回，套件卡恒显示 0。
9. **许可红线**：代码 MIT 只可参考设计，不得搬运；权重 CC BY-NC 4.0 + 研究用途，**商用不可用**。
10. **评审修正（2026-12-12，两轮）**：子代理严格评审后已修正——D-11 同时控制内层 `fusion_mode` 与链级融合（不是“只控内层/外层已免疫”）；`quality` 仍是 float，三态改走独立 `quality_state`；M1 要收口**八个**质量生产方（不是四个）；MIE 的 `proveGoal` 租户参数 keyword-only，且需新增 `FactExclusion` 参数把 SQL 下沉，不是 SQL 重写代理；`runSimulation` 有生产台账一行、不能任意删事实；PHL 六头区分“现有件/需适配/无数据”；O1 的 CQ `expected`/`accuracy_state` 是前置（status 不动）；R8 退役条件/期限必须写死。**M1 的“打穿”结论是代码级推断，待红灯实测证实或否证。**

**0.1 评审放行条件（按修正后口径）**

| 卡 | 放行条件 | 当前状态 |
|---|---|---|
| M1 | **P1-10=A 已拍板（2026-12-13）**；grep 45 处 `RetrievalResult(` + 206 处 `quality/quality_level` 全消费方；八个生产方测试清单齐；legacy 退役条件/期限写死；按 §3.2.1 的 S1 shadow→S2 开关→S4 熔断→S7 硬退役切换 | **外层融合 + 质量契约/八生产方 + RecallCoordinate/Unified 校准排序已落（570b642ef/7c1ac325b）** |
| O1 | 先写 CQ `expected`、新增 `accuracy/accuracy_state`（status 不动）、改 specs/前端；先做“规则可推导事实”子集 | **掩码子集已落；CQ 已 25/25，全量放行** |
| PHL-P0 | 只做 toolOutcome/selfPerf/missingInfo 三头；intent/failure/sideEffect 无数据不硬上 | **已实施；默认关（三头）** |
| PHL-P1 | PHL-P0 AUC > 0.55 且样本 ≥30/类 | **已放行（真账本 AUC 0.6663/约 34 failure），代码落地默认 shadow** |
| MIE-P0 | 先建 `FactExclusion`（只读、零事实写）；离线跑掩码补全 | **离线已实施；只读，无 inference_ledger** |
| MIE-P1 | MIE-P0 归因 F1 ≥0.5 | **仅 admin shadow；F1 不可算，未放行** |

**总评**：P1-10=A 已拍板（2026-12-13）；M1 **已放行并实施**（S1/S2/S4-S6 已提交 5800d54e5，推双远端）；O1 掩码子集已落地，CQ 正确率已 25/25 可算、全量未放行；**PHL-P0 真账本回放已过停止线、PHL-P1 默认 shadow（只装配不拦）**，MIE 只放行 shadow/离线，生产决策仍走旧门控。**2026-12-15 代码复核确认 P0 未全闭、P2 未全补，详见 §10.3 任务卡。**

---

## 1. 外部项目画像

### 1.1 定位

单编码器、五模态：EEG、MEG、iEEG、fMRI、fNIRS 各自经过设备专属 tokenizer 进入共享 transformer；训练目标是掩码重建脑信号 + 从脑活动预测刺激特征；下游通过冻结/探针/LoRA/全量微调适配到 74 个认知、生理与临床任务。

### 1.2 关键读数

| 维度 | 读数 |
|---|---|
| 模态 | 5（EEG / MEG / iEEG / fMRI / fNIRS） |
| 预训练数据 | 113.1k 小时、526 项研究、38.1k 受试者 |
| 设备时长 | iEEG 61.1k h、EEG 42.3k h、fMRI 6.5k h、MEG 1.6k h、fNIRS 1.5k h |
| 模型族 | xtiny / tiny / small / base / large；编码器 1.6M–308M，含输入投影 46M–354M |
| 掩码率 | 75% 脑 token |
| 编码器/解码器 | 共享 transformer 编码器 + 4 层解码器 |
| 刺激特征 | 三个冻结预训练编码器（文本/音频/图像），20 Hz、每 50 ms 一个 token |
| 评测 | 该论文的 74 任务基准 / 132 任务-设备对 / 60 个模型 |
| 结果 | 五个设备总分第一；73% 任务-设备对进前三 |
| 规模律 | 验证损失随算力幂律下降，R² 0.95–0.996 |
| 代理指标 | 验证损失可预测下游分：Spearman −1（EEG/MEG/fMRI）、−0.9（iEEG/fNIRS），R² 0.79–0.99 |
| 许可 | 代码 MIT；权重 CC BY-NC 4.0；研究用途，不做临床/个体决策 |

### 1.3 架构与训练

- **tokenizer 分设备**：EEG/MEG/iEEG 用卷积 patch 编码器；fMRI/fNIRS 用线性投影。fMRI 更细：每脑区一个 rank-64 输入投影 + 共享投影 + 每脑区输出头。
- **共享 token 空间**：每个 token 叠加时间嵌入、MNI 空间位置 Fourier 特征、传感器类型/朝向、设备嵌入。异构源能进同一个 transformer，靠的是共享坐标，不是统一原始采样率。
- **目标**：EEG/MEG/iEEG/fNIRS 预测残差向量量化码（4 级 × 512 码，iEEG 2,048），交叉熵；fMRI 回归；iEEG 额外回归 z-score 后的 patch。所有脑 patch 被 z-score 后，再回归其 **log 标准差**（fMRI 还回归均值），保留绝对幅度与慢变信息。
- **刺激目标**：刺激特征始终全掩码，模型只能从脑活动预测；刺激覆盖约 3% 预训练小时，但在 MEG/fMRI 上显著增益。
- **配比**：每个设备“有刺激/无刺激”两个池子按小时的四次根分配窗口份额，池内按窗口数的平方根抽研究；loss 再按设备窗口占比加权。最终窗口份额约 EEG 29%、MEG 15%、iEEG 30%、fMRI 17%、fNIRS 9%，约 25% 窗口与刺激重叠。
- **训练**：AdamW，1,024 窗口/批；规模实验 90k 步；主模型 396k 步，warmup-stable-decay。

### 1.4 评测与适配

- **任务有效性**：入榜前做混杂对照——标签不能从采集设备、窗口在 run 中的位置、组别、动作或训练/测试共享刺激读出来；不满足的任务不入榜。
- **可靠性**：ICC(1,k) ≥0.75 才入榜。
- **留出**：132 个任务-设备对里 95 个数据集完全排除出预训练；另 37 个只留 test/validation 录像及邻近窗口。
- **Lite 套件**：每类保留一个数据集，选择标准是“在各参照模型上最接近类别全量分”，且**排除被测模型本身**；200 次 bootstrap 报稳定性。
- **适配阶梯**：全量微调 100%，LoRA 95–100%，attentive probe 70–90%，线性探针常低于一半且排序几乎独立（Kendall τ 0.10/0.07）。浅读会系统性低估。

### 1.5 工程与发布

- 代码侧：核心 Python 包、每设备 config、`launch.py` 跑 Slurm、5 个 CPU 教程、5 个测试文件；`pip install` 即用，权重首次使用时从 Hub 拉取。
- 发布侧：模型卡写明 intended use / out-of-scope / limitations（不做临床诊断、不做个体决策、单预训练种子、v0.1 只覆盖部分研究）；代码与权重许可分离。
- 对本仓迁移价值低，但“能力边界卡”值得借鉴。

---

## 2. 核心机制研读

### 2.1 统一在表示层，不在数据模型层

外部项目不是“把五种原始信号塞进一个网络”，而是：每模态保留自己的 tokenizer → 所有 token 进入同一个 transformer → 用共享坐标（时间、MNI 位置、传感器类型、设备嵌入）让 token 可比较 → 输出侧仍保留每模态/每脑区的头。

对本仓：**多源检索不需要再统一出一套 Memory dataclass**，而需要统一的**读层条目契约**（id、来源、时间、作用域、内容引用、分数）和统一的融合排序。本仓已有 RRF，但 `neurova/agent/retrieval_fusion.py:12` 默认关，`memory_retrieval_chain.py:563` 的 legacy 仍是“选质量最高的一路”。缺的是本地证据，不是新架构。**2026-12-14 更新：S7 已退役旧 `retrieval_fusion.py`/D-11；本节其余 D-11 描述为当时分析快照。**

### 2.2 双目标：重建 + 预测，且补回绝对尺度

- **重建**：75% 掩码，逼模型从可见脑活动恢复被掩时空 patch；
- **预测**：刺激特征全掩码，逼模型从脑活动预测外部世界；
- **补尺度**：z-score 会丢掉每个 patch 的绝对幅度，所以额外回归 log 标准差（fMRI 还回归均值）。

本仓对应物是记忆巩固与上下文折叠：`consolidation_triage.py` 有 chatter/restates/change_or_new，`sleep.py:307` 有严格合并准入，`sleep.py:372` 取最长/平均温度/重要度，`tests/manual/context_fold_integrity_90.py` 有结构零丢失；但两边都**没有**“合并/折叠后还能不能重建被丢弃细节、还能不能预测后续结果”的判据。结构零丢失 ≠ 语义可恢复。

### 2.3 配比：四次根 + 平方根 + 按占比加权

外部：每个设备/有无刺激的池子，份额 ∝ 小时数的四次根；池内研究抽取概率 ∝ 窗口数的平方根；loss 按设备窗口占比加权。本仓对应物是 RSI 三臂调度：`neurova/evolution/rsi/source_scheduler.py:85` 的 `allocateSourceCandidates` 已实现按 `sourceWeights` 的平滑加权轮询，且空臂份额归一、零权重臂不饿死。**不需要把三臂硬合成一臂**；外部“联合只 +1.0”恰好说明按源加权比强行统一更稳。

### 2.4 评测：任务有效性优先于任务数量

外部最值得抄的不是“74 个任务”，而是五道纪律：混杂对照、ICC ≥0.75、整数据集留出/只留 test-val、Lite 选择排除被测模型、适配阶梯。本仓严肃评测（`evolution/eval` 的 holdout/heldout、`leak_critic`、`blind_selection`、`calibration`、`coreset`；`cua_eval.py:498` 的 repeats；`recall_quality.py` 的 confusable/decoy）已覆盖大半；**缺口在通用 `suite_eval` 这一层没有继承这些纪律**。

### 2.5 规模族、适配协议与诚实消融

外部用五个尺寸、同一配方、只变宽度/深度，做出干净规模律；报 effect size 与置信区间；报负结果（联合训练 fMRI −0.3 不掩饰）；明确列出“没有做消融的设计选择”。本仓不训基础模型，规模律不适用；可迁移的是**实验报告纪律**：RSI 的 A/B 报告附 effect size/CI 与“未消融假设”清单，优先级低。

### 2.6 工程与边界

外部 `pip install` + Hub 权重 + CPU tiny 教程 + 模型卡，是研究模型分发的成熟做法；本仓是服务端/多端产品，分发形态不同。唯一值得借鉴的是**能力边界卡**：对外版本写清 intended use / out-of-scope / limitations。优先级 P2。

---

## 3. 记忆系统深挖

### 3.1 现状：坐标齐全，融合层断裂

**(a) 存储层坐标已经齐全。** `Memory`（`neurova/cognitive_layers/memory_layer/models.py:277-327`）已有：

- 作用域：`agent_id / neuser_id / user_id / shared / share_group_ids`；
- 时间：`created_at / updated_at / last_accessed_at / occurred_at / mentioned_at / valid_from / valid_until`；
- 来源与强度：`origin`（OWNER/AGENT/UNTRUSTED/SYSTEM，`models.py:62-83` 带权重）、`temperature`、`importance`、`access_count`；
- 类型/生命周期：`memory_type / category / lifecycle_stage / perspective / emotion`。

**(b) 内层通道融合：默认是 legacy，不是 RRF。** `NeurovaRecallEngine` 有 7 通道，按意图给权重（`neurova_recall.py:385-438`）；`fusion_mode` 支持 `legacy / nerf / rrf`（`:1207-1236`），**构造默认 `legacy`**；`mem_core.py:632` 只在 D-11 开时把 `fusion_mode` 置 `rrf`。legacy 是 `base × channel_weight × time_decay`（`:2055` 公式；`1e28` 注释在 `:1339-1340`；live-verify 实测 2e42）；RRF 是 `Σ w/(60+rank)`（`:1347-1356`），典型约 0.006–0.012，且只让 TEXT/GRAPH/TEMPORAL 的 rank 参与（`:1326-1328`）。**“内层已量纲免疫”只在 D-11 开时成立；默认不成立。** 另：TEMPORAL 的序是 `occurred_at` 倒序（`:1290-1297`），不是相关性序，测试 fixture 要单列。

**(c) 三层融合各用各的尺子（D-11 开/关是两种故障形态）。** `UnifiedRetriever.retrieve` 把三路结果拼一起：

- CSE：`_node_to_dict` 的 `score = node.temperature`（0–100，`unified_retriever.py:112-126`）；
- MoE：`score = 专家分 × 激活 × origin 权重`（约 0–1，`moe_router.py:448`）；
- Recall：D-11 开时 RRF 约 0.006–0.012；D-11 关时 legacy 注释自述 `1e28`、本次 live-verify 实测 **`2e42`** 量级（`neurova_recall.py:2055` 公式；`1e28` 注释在 `:1339-1340`）。

然后 `_dedup_rank` **直接按 `score` 降序**（`unified_retriever.py:132-166`）。所以：

- **D-11 开**：温度 60 的 CSE 行会压过 RRF 0.006–0.012 的高相关行，Recall 行可能落到 `[:limit]` 外；
- **D-11 关**：legacy 的大分可能反向压过 CSE/MoE，故障不是“温度赢”，而是“legacy 分爆炸”。

链级再走 `memory_retrieval_chain.py:547` 的 D-11 RRF 或 `:563-564` 的 legacy 选最高 quality。`docs/specs/2026-09-21-memory-knowledge-foundation-audit.md:147/161` 已登记“各源 score 量纲不同直接混排”“源之间没有统一打分”；本次复核实现仍在。**这是代码级推断，M1 必须用 D-11 off/on 两套测试证实或否证。**

**(d) 再外层质量判据也不是排序证据，而且至少 8 个生产方各用各的公式。** 代码里 `get_quality_score` 有 8 个具体生产方（另有 `memory_retrieval_chain.py:143` 是协议抽象，不是生产公式）：

| 生产方 | 落点 | 公式/口径 |
|---|---|---|
| Unified | `retriever_adapters.py:84-109` | `0.6×条数 + 0.4×关键词` |
| MoE | `retriever_adapters.py:176` | `0.5×条数 + 0.2×路由分 + 0.3×关键词` |
| Cache | `retriever_adapters.py:279` | 直接 `0.4` |
| Fallback | `retriever_adapters.py:345` | 直接 `0.3` |
| Annotation | `annotation_retriever.py:44-61` | 人工标注命中 `1.0`，否则 `0.0` |
| Graph | `graph_retriever_adapter.py:83-89` | `0.85 − 0.15×max(hops−2,0)` |
| Knowledge | `knowledge_retriever_adapter.py:667-705` | `max(0.6×count_score + 0.4×relevance_score, 0.75×relevance_score)`；relevance 走 `tokenize` 重合（`:701-705`） |
| TKG | `tkg_retriever_adapter.py:125-147` | `min(0.3×count_score + 0.7×relevance_score, 1.0)`（公式在 `:147`） |

链级 `memory_retrieval_chain.py:301/425` 直接比较这些 `result.quality` 选主源。Unified 的中文查询问题依旧：`split()` 不切词，query 与 content 各是一个 token，重合率通常为 0，`quality` 退化为 `0.6 × 条数`；`min_quality` 默认 0.3（`:117`），返回 5 条即过线，UnifiedRetriever 直接被选为主源，其温度序 top-k 进上下文。最终合并主源与知识补充是**追加**而非秩融合（`:452-482`），`quality` 取主源。**只修 Unified 等于下游兜底；其余 7 个仍按旧尺子竞争（违反 R5/R1）。**

### 3.2 M1 · 共享召回坐标（P0，替代/包含 D-11）

**外部依据**：每模态 tokenizer + 共享 token 空间 + 共享坐标（论文 §A.4）；联合训练只 +1.0，关键是坐标可比 + 按源加权（论文 §B.2）。

**设计**：

- `RecallCoordinate`（dict 契约，不新增 dataclass）：`{id, source, rank, scoreKind, calibratedScore, trust, recency, scope, time}`；`scoreKind` 标记 `relevance | temperature | confidence | activation`，不同 kind 不允许直接比 raw score。
- 每个检索器适配器把自身结果映射到该契约：CSE→temperature；MoE→activation；Recall→relevance rank；知识路→relevance。
- 外层 `fuseRecallSources` 只做两件事：秩融合（RRF/加权 RRF）或每源单调校准后融合；不再 raw score 排序。**已拍板 A（2026-12-13）**：`fuseRecallSources` **取代链级 `fuseRetrievalResults`**（`retrieval_fusion.py:26`），内层 `_rrf_fusion` 保留为被调实现；`fuseRetrievalResults` 退役，`fusionEnabled` 读面保留。B 仅可作为过渡 shim（§3.2.1 S8），不作为长期架构。

**P1-10 决策卡（已拍板 A，2026-12-13）**：

| 选项 | 做法 | 代价 | 不可逆点 | 影响落点 | 状态 |
|---|---|---|---|---|---|
| A | `fuseRecallSources` 取代链级 `fuseRetrievalResults`；内层 `_rrf_fusion` 保留为被调实现；旧函数+测试退役 | 改 `memory_retrieval_chain.py:547`、`retrieval_fusion.py:26` 及测试；单源、层数少 | 可逆（git 回退）；无数据迁移 | `memory_retrieval_chain.py`、`retrieval_fusion.py`、`test_retrieval_fusion.py` | **已选** |
| B | `fuseRecallSources` 包一层，旧 `fuseRetrievalResults` 保留适配 | 短期兼容；两层融合、R6/R7 风险 | 若没写退役期限，会长期双轨 | 同上 + 新适配层 | 不采用（仅可作过渡 shim，见 §3.2.1 S8） |

**A 已拍板；M1 可条件开工（待编码放行）**；`fuseRetrievalResults` 与对应测试列入同批退役清单。
- **quality 契约**：`qualityFromEvidence` 返回 `QualityReading{score: float, state: "measured"|"unevidenced", basis: dict}`；`RetrievalResult` 增 `quality_state`（**构造默认 `"measured"`，保护 45 处既有构造**），`to_dict` 同步输出该字段；**`quality` 仍是 float**，不得把字符串塞进 float 字段。链级 `:301/425` 与 `should_need_more_context`（`:150-173`）必须同时看 `quality_state`：`unevidenced` 不当“低分”，走旧门控/补证据，不直接淘汰。改动前先 `grep -rn 'RetrievalResult(' neurova/ tests/`（45 处）与 `grep -rn '\.quality\\|quality_level' neurova/ tests/ NeurUI/src`（206 处）列全消费方/构造器，未列全不开工。
- **八个生产方收口**：Unified/MoE/Cache/Fallback（`retriever_adapters.py:84/176/279/345`）、Annotation（`annotation_retriever.py:44`）、Graph（`graph_retriever_adapter.py:83`）、Knowledge（`knowledge_retriever_adapter.py:667`）、TKG（`tkg_retriever_adapter.py:125`）全部改走 `qualityFromEvidence`；生产方返回 `reading.score`（float），并在构造 `RetrievalResult` 时带上 `quality_state`。Annotation 的 `1.0/0.0` 保留，但作为 `basis.source="annotation"` 的高信任读数，不再是一条裸公式。旧 8 套公式与对应测试同批退役。`quality_state` 为 `unevidenced` 时，链级不得用 `0.0` 参与排序。
- 链层合并主源与知识补充也走同一秩融合，不再“追加”。
- **每类型 readout 头**（外部“每设备输出头”类比）：episodic 读时间/参与者，procedural 读步骤/前置，emotional 读效价/唤醒，pattern 读触发上下文；共享召回坐标，不共享 readout。先用函数映射，不引入模型。
- **R8 授权 + 退役条件**：外层 `_dedup_rank` 的 raw-score 混排与八个生产方的旧 quality 公式属于与新功能**结构性冲突**的旧实现，允许推倒重构。**退役条件写死**：M1 A/B 连续 3 批（或 2 周）在 `recall_quality` 的 recall@10/MRR 上不劣于 legacy（delta ≥ −0.01）、decoy trap 不恶化，才删 legacy 分支；未达标则回滚并写续期理由 + 新退役日期。legacy 只作短期 A/B 门控，最晚在 M2/M3/O2/O3 开工前删除；不许长期双轨。PHL 的 `off|shadow|on` 已写死：通过后 2 周内删 shadow；未通过 2027-01-31 前删；回滚条件=成功率下降/澄清轮次上升/越权动作任一出现。

**落点**：`unified_retriever.py:132`、`retriever_adapters.py:84`、`memory_retrieval_chain.py:452`、`neurova_recall.py` 的 `_rrf_fusion` 入口；`NeurovaRecall` 的通道适配器保留，不重写内层。

**测试（先红后绿，D-11 off/on 两套）**：

- `tests/unit/memory/test_recallCoordinateScale.py`：D-11 开时构造 CSE 温度 90 不相关行、MoE 0.9 中相关行、真实 `_rrf_fusion` 输出的 ~0.006–0.012 高相关行；现行 `_dedup_rank` 让温度行第一（红）；秩融合后高相关行第一（绿）。另加 D-11 关的 legacy 大分 fixture，断言它不会压过校准后的高相关行。
- `tests/unit/agent/test_retrievalQualityFromEvidence.py`：条数多但 top-k 平坦 → 现行给高分（红）；新判据给低分/`quality_state=unevidenced`（绿）；八个生产方各一组（Annotation 保留 1.0/0.0 但带 `basis.source="annotation"`）。
- `tests/unit/agent/test_chainRankFusion.py`：主源 + 知识补充，现行追加（红）；秩融合后按相关性交错（绿）。
- **旧测试/调用方清单（已实测）**：
  - `grep -rn 'def get_quality_score' neurova/agent/` = 9 行（8 个具体生产方 + `memory_retrieval_chain.py:143` 协议抽象）；用 `grep -rn 'get_quality_score'` 会得到 17 行（含调用），**必须带 `def`**。
  - `grep -rn 'RetrievalResult(' neurova/ tests/` = 45。生产侧：`memory_retrieval_chain.py` 9、`crystallized_experience_manager.py` 5、`retriever_adapters.py` 4、`annotation_retriever.py` 3、`benchmark/multihop_eval.py` 2、`tkg_retriever_adapter.py` 2、`knowledge_retriever_adapter.py` 2、`graph_retriever_adapter.py` 2；测试侧 16 处，集中在 `test_memory_retrieval_chain.py` 3、`test_main_system_loop.py` 3，其余 10 个文件各 1。
  - `grep -rn 'quality/quality_level' neurova/ tests/ NeurUI/src` = 206，是**粗筛**（含 UI/RSI 的非检索 `quality` 字段）。生产侧 top：`memory_retrieval_chain.py` 30、`chat_retrieval.py` 13、`retriever_adapters.py` 8、`tkg_retriever_adapter.py` 3、`knowledge_retriever_adapter.py` 3、`annotation_retriever.py` 3；M1 前必须按 `RetrievalResult` 变量/类型精确过滤，不能把 UI/RSI 的 `quality` 算进来。
  - 已知测试：`test_retrieval_fusion.py`、`test_memoryRecallRRF.py`、`test_knowledge_retriever_adapter.py`、`test_memory_retrieval_chain.py`、`test_retrieval_progress.py`、`test_retrievalCacheIsolation.py`、`test_batchCR_debtFixes.py`、`test_pipeline_adaptive_rag.py`、`test_memory_retrieval_bugfix.py`。
  - 45 处构造器与精确过滤后的 quality 消费方逐文件列入“同批改/退役”清单；未列全不开工（R8）。

**验收**：高相关 RRF 行不得被无关高温行压过（D-11 开）；legacy 大分不得压过校准行（D-11 关）；八个生产方的 quality 同源；`quality_state=unevidenced` 不进排序分母；`recall_quality.py` 的 hot/old/cold/confusable/decoy A/B：recall@10/MRR delta ≥ −0.01、decoy trap 不恶化（raw；另报基线已召回集合内条件口径）、最少 30 条查询；CPU 成本与 LOC 去向进提交说明。**配对 A/B 实测（2026-12-13，30 条，3 次复跑）**：`tests/manual/liveVerify_recallFusionAB.py` 同一批捕获候选上比较三档——`off`/`shadow` 三次逐项不变（hit5 0.7667、MRR 0.6494、trap 3），`on` 三次不变（hit5 0.8000、MRR 0.6789、trap 3）；MRR delta +0.0295、trap 不恶化，判据通过；**top10 口径（recall@10 判据）**：`off` hit@10 0.8667/MRR 0.6616/trap 4（条件 trap 4），`on` hit@10 **1.0000**/MRR 0.7047/trap 5（条件 trap **4**；raw +1 全部来自 legacy 未召回期望的那条查询，属召回增益副作用，不是共同集合上的排序回退），MRR delta +0.0431；分歧读数 meanTopOverlap 0.9810、minTopOverlap 0.4286、meanKendallTau 0.9800；唯一高分歧样本=「帮我把午休里固定出运动时段」，期望条目排名 legacy 第 9 → on 第 4，属**有益分歧**（legacy 榜外/top5 边缘被秩融合拉回，正是 hit5 提升来源）。**2026-12-14 已按模拟 15 批/14 天人工拍板切 on；真实观察仍 0（§10.3 U8）。****成本预算（预估，开工前复测）**：30–100 条查询、单次 CPU <30s、总 <1 CPU·h；生产池 LOC 预算 **+150/−80**。**首切片实测（S1/S2，2026-12-13）**：`recall_coordinate.py` 174 行 + `memory_retrieval_chain.py` +89/−3 = **+263/−3**；**S4-S6 累计**：`recall_coordinate.py` 301 行 + `memory_retrieval_chain.py` +207/−3 = **+508/−3**，超预估；S7 只退役旧 `fuseRetrievalResults`；8 套 quality 公式已在 `570b642ef` 收口为 `QualityReading`，S7 后复算。S4 配对基线是本模块最后一片；此后冻结扩展，新增只能另立模块；新增行去向：`recall_coordinate.py`（coordinate/shadow/on/秩稳定性/FusionWindow）、`memory_retrieval_chain.py`（`lastShadow`/`_recordShadow`/`on` 分支/S4 窗口熔断/S5 回退）。**D-11 在此之后重跑**。

### 3.2.1 A 方案稳定性设计（推荐组合）

A 是结构简化，不是一次性切换。**编码顺序先红**：`test_recallCoordinateScale.py` 等先跑红 → 最小 `fuseRecallSources`（先只供 shadow）→ 绿 → S1 shadow 对照 → A/B → S2/S4/S7。**S1 shadow 不是编码第一步**，它必须在最小实现转绿后启动（R3）。

**推荐最小集**：S1+S2+S4+S7；**S5/S6 是常开观测，不是可选**；S3/S8 才是可选，且首版默认不启用。

| 编号 | 措施 | 做法 | 判据/退役 |
|---|---|---|---|
| **S1** | 影子对照（转绿后启动） | `NEUROVA_RECALL_FUSION_V2=shadow`：**复制**候选列表与每个 `RecalledMemory` 的 score 快照；独立 trace/cache；不跑会改写分数的 reranker（`neurova_recall.py:1236/1356` 原地写 score，`:1241` 覆盖 `last_trace`）；只记录，不改旧结果 | **红灯**：shadow 前后旧结果、旧 trace 逐字段相等。切换门：recall@10/MRR delta ≥ −0.01、decoy 不恶化、top-k overlap ≥0.8 或按 rubric 解释+reviewer 签核；每批=N≥30 查询评测轮次；至少 3 批/2 周 |
| **S2** | 特性开关 + 即时回滚 | `off / shadow / on`；**代码已实现**：`on` 走 `fuseRecallSources`，结果 source=`recall_fusion_v2`；首版只做**进程级 env**（无 tenant/agent 配置源；`NEUROVA_RECALL_FUSION_V2` 由 `recall_coordinate.fusionMode()` **单点读取**）；per-tenant/agent 灰度需新增配置源，未建前不宣称。`off` 回内层 `_rrf_fusion`/legacy `_fusion_score`（旧 `fuseRetrievalResults` 已删） | 回滚 <1 分钟；**配对黄金集 A/B 已过**：30 条×3 复跑，`off==shadow`（0.7667/0.6494/trap 3），`on` hit5 0.8000、MRR 0.6789、trap 3；top10 `on` hit@10 1.0000、MRR 0.7047、条件 trap 4→4；**2026-12-14 默认已切 on（模拟 15 批/14 天人工拍板；真实观察仍 0）；S7 已退役** |
| **S3** | 小流量金丝雀（首版不启用） | 若启用，先定义租户风险分级（agent 数/高风险工具/跨租户/opt-in）与最小 30 查询；否则不算稳定性措施 | 任一租户成功率下降/越权即停 |
| **S4** | 熔断/自动回退 | **已实现**：连续错误熔断（`FUSION_CIRCUIT_THRESHOLD=3`）+ `FusionWindow`（3×100 次窗口：三块错误率均 >1%，或最近 300 次 p95 >50ms）；`lastShadow.fusionWindow` 有读数；成功/错误/回退均写 `[retrieval-shadow]` 日志（含 topOverlap/kendallTau）；**配对延迟基线随 S7 退役**（旧融合已删，不再双跑）；空/`unevidenced` 走 S5 | 连续错误/错误率/p95 绝对上限可回退 |
| **S5** | `unevidenced` 回退语义 | **已实现**：新融合空/`unevidenced` 时用 legacy 最佳质量结果兜底；**保留 legacy 结果自身的 `quality_state`**，另记 `fusion_state=fallback_unevidenced`，不改写结果质量 | 兜底率有上限；不把兜底当融合成功 |
| **S6** | 秩稳定性观测（常开） | **已实现**：`divergence.topOverlap`（Jaccard）与 `kendallTau` 进 `lastShadow`；in-process live 实测 1.0/1.0；分歧样本可回放 | 高分歧按 rubric 分类+reviewer 签核；不能只看均值 |
| **S7** | 硬退役（R8） | **已执行（bc2475d6c）**：R7 对比后删除 `retrieval_fusion.py`/`test_retrieval_fusion.py`/`NEUROVA_RETRIEVAL_FUSION`/D-11/配对基线/`recordPair`；并行链 on 分支改用 `fuseRecallSources`；内层 `_rrf_fusion` 保留并固定 `rrf`；CI 守卫 `test_s7_legacy_fusion_retired.py` | 旧路径零消费、旧实现零残留；CI 零调用测试 |
| **S8** | 过渡 shim（可选，不是 B 架构） | 未启用（S1 无高分歧阻塞）；S7 直接完成，无 shim 需删；期限 2027-01-31 仍保留为规则 | shim 调用方 grep=0 才过 S7；不许长期双轨 |

**稳定性判据组合**：`recall@10/MRR delta ≥ −0.01` + `decoy trap 不恶化` + `top-k overlap ≥0.8`（或 rubric 解释+签核） + `任务成功率不降` + `S1 副本/快照红灯通过` + `S5/S6 常开` + `熔断率/兜底率有上限`。任一不满足，回 `shadow`/`off`，不硬切。

### 3.3 M2 · 掩码重建作为巩固/召回目标（P1）

**外部依据**：75% 掩码重建（论文 §A.4）。本仓 `AbsenceReasoner`（`absence_reasoner.py:1-100`）已做实体/关系/上下文三层缺失检测，`AssociationCues` 提供第二条访问路，但没有“掩掉 episode 一部分，看能否从邻接记忆/图谱重建”的度量。

**设计**：

- `maskAndReconstruct(episode, maskRatio)`：掩实体/关系/轮次（50–75%），从同作用域邻接记忆、依赖图谱、时间邻居重建；
- 指标：`reconstructionRecall`、`missingPremiseRate`、`leakRate`（是否直接读到未掩原文）；
- 用途一：巩固选择——合并后被丢弃变体的关键细节若无法从保留行重建，则不自动合并（旧 P1-1 从探针升级为选择目标，见 §7.2.1）；
- 用途二：召回质量——除相似度外报 `reconstructionRecall`，区分“相似但不可用”和“能补全上下文”。

**落点**：新增 `cognitive_layers/memory_layer/reconstruction_probe.py`（拟定）；真正调用点在 `sleep.py:583-584`（`consolidate` 调 `merge_cluster`），不是 `:372` 的定义处；`recall_quality.py` 增指标。

**测试**：两变体 `预算 50 万` / `预算 80 万`，保留行只含 80 → 掩掉“50 万”这个值后无法重建（红）；保留行含两值或可从邻接事实推出 → 绿。CI 用确定性 token 抽取，不接付费模型。

**实施态（2026-12-13）**：`reconstruction_probe.py` 已落地（确定性正则 token + `maskAndReconstruct` + `mergePreservesDetails`）；`sleep.merge_cluster` 的冲突审计行已带 `reconstruction_safe/recall/missing` 读数。**未加阻断行为门**：现行合并准入（甲3）只合近等价/子串且产物取最长，丢弃行必然是保留行子串，阻断门不会命中；等合并策略允许“语义合并”时再接 `on` 门。 `recall_quality.run_recall_queries` 同时报 `reconstruction_state`（measured/unevidenced）与 `reconstruction_recall`；查询无值 token 时标 unevidenced，不拿 0/1 冒充。

### 3.4 M3 · 前瞻线索闭环（P1）

**外部依据**：刺激特征全掩码，模型只能从脑活动预测外部刺激（论文 §A.4）。本仓 `association_cues.py:28` 已声明 `CUE_KINDS = ("hypernym", "situation", "foresight")`，但 `deriveRuleAssociationCues` 只产 hypernym/situation，**foresight 零生产者**；同时 `cueRowsForIndex`（`:266-295`）会消费**任何 kind**，没有“已验证”过滤——一旦写入未验证前瞻，直接进召回索引。

**设计**：

- 写入时生成 foresight cue（规则优先）：例如“下周二游泳训练” → “下周二傍晚可能没空”；
- **必须被验证**：后续回合/结果中检查是否命中；命中升权，未命中降权/淘汰；
- 落库：`cue_kind='foresight'`、`predicted_for`、`verified_at`、`hit_count/miss_count`；**前置迁移**：`memory_cues` 现无这些列（`manager_storage.py:176-188`），先加迁移；索引过滤条件必须是 **`(cue_kind <> 'foresight' OR verified_hit_rate >= τ)`**，不能写成 `cue_kind='foresight' AND ...`——否则 hypernym/situation 全被滤掉。`verified_hit_rate` 由 `hit_count/(hit_count+miss_count)` 视图算，不新增冗余列。无验证数据标 `unevidenced`，不进索引；红灯要覆盖“未验证 foresight 不进、其他 kind 照进”。
- 只做线索排序，不做事实断言；命中率低不删记忆，只淘汰 cue。

**测试**：构造“下周二游泳”记忆 + 下周二用户提到“今晚没空” → 命中（绿）；随机 cue 未命中（红/降权）；无验证数据标 `unevidenced`，不进索引。

**实施态（2026-12-13，最小闭环）**：memory 域 v11 加 `predicted_for/verified_at/hit_count/miss_count`；`deriveForesightCues` 由“未来时间短语 + 事件词”产一条 foresight；`cueRowsForIndex` 与 `cueTextsByMemory` 共用 `(cue_kind <> 'foresight' OR (hit+miss>0 AND hit/(hit+miss) >= 0.6))`，未验证一律不进；`verifyForesight` 记 hit/miss，新记忆命中“预测时间 + 没空/有事/冲突…”只记正向 hit。**miss 只走显式调用**（没有结果数据不猜），未验证/无数据保持 `unevidenced`。

### 3.5 M4 · 绝对强度与不确定性（P2）

**外部依据**：z-score 后补 log 标准差（论文 §A.4）。本仓 `merge_cluster` 取最长、平均温度/重要度（`sleep.py:372-430`），重复 10 次被平均成 1 次；`GaussianProcessSurrogate.predict(..., returnVar=True)` 已支持后验方差（`gp_surrogate.py:155-166`），但 `predict_memory_decay`（`cognitive_optimizer.py:368-390`）是 Ebbinghaus + ensemble 的点估计，**没有调 GP**。

**设计**：合并产物 metadata 增 `_merge_stats = {sourceTotal, accessCountSum, importanceSum, temperatureVar}`；排序可选消费。不确定性有两条路，先选一条：**(a) 先用 ensemble 方差**（现成，低成本）；**(b) 新增 GP 衰减模型/训练目标**（才配谈 `returnVar`），不得暗示现成 GP 可直接给 decay 方差。高方差 → `review`，不直接 `archive`。固定 `MemoryOrigin` 权重管信任，方差管“预测有多不确定”。

**实施态（2026-12-15，复核后）**：`MergeResult.merge_stats` 与 `review_candidate` 已落；
`consolidate` 产物 metadata 带 `_merge_stats/_merge_review`。方差用温度总体方差
（10/90 → 1600，≥400 标 review）。**消费点已接**：高方差合并进持久化
`_merge_review_queue`（随睡眠日志落盘），pending 产物不自动归档、不参与下一轮
聚类；`GET/POST /sleep/{agent_id}/merge-reviews` 可读可裁决（468edaef0/c5755b711）。
**路线拍定 (a)**：排序面按 `merge_stats.temperatureVar` 降序（同方差保持入队先后），
高不确定的先复核；GP `returnVar` 不接 M4 衰减方差（没有该训练目标，避免双轨），
仍只复核不自动归档。

### 3.6 M5 · 每源校准适配器（P2，视 M1 结果）

**外部依据**：fMRI 每脑区 rank-64 输入投影 + 共享投影 + 每脑区输出头（论文 §A.4）。M1 的秩融合是无参数校准；若 A/B 仍显示某源系统性偏低，再加每源单调/低秩校准：用历史反馈（被点击/引用/采纳）拟合，只改融合层，不改各源内部；反馈稀疏先 shadow，时间切分防过拟合。

**实施态（2026-12-15，复核后）**：`source_calibration.py` 已落按 source 分桶经验成功率、
`applySourceCalibration`、`calibrationReport`（校准前后 ECE）与
`autoCalibrationDecision`；**融合层调用点已接**：`fusionWeightsFromSamples` 只吃
success/failure，`unevidenced` 不进分母，同源 measured<20 或全局率 0 时权重 1.0，
权重=源率/全局率收口 0.25..2.0；`MemoryRetrievalChain` 60s TTL 惰性读事实样本，
三处 `fuseRecallSources` 都传 weights，`NEUROVA_RECALL_SOURCE_WEIGHTS=off` 回滚
（468edaef0）。**默认 on**（min 20 measured 才生效）；仍缺每源残余的独立 A/B 报告。

---

## 4. 本体系统深挖

### 4.1 现状：推理件齐全，评测停在“有没有接线”

本仓本体域已有：前向链/Rete、函数层、状态机、动作前置、时间代数、决策/推导账本、溯因、反向链、SPARQL、SHACL、克隆世界推演、upper-lite、CQ 矩阵；事实底座已有 admission 咽喉、`subject_key` + aliases、双时态、`evidence_state` 三态、`confidence` 支持结构、`assertion_count/injected_count`、`adoption_outcome/latest_adoption_outcome`、冲突/血缘/推导账本。

**但评测层是结构性的**：

- `cq_matrix.py` 的 status 由 `hasattr` 探针决定（端点/方法/参数是否存在），回答“接线没有”，不回答“答得对不对”；
- `abduction.explainGoal` 已返回 `missing` 前提清单（`abduction.py:50-172`），但没有掩码补全基准；
- `simulation.runSimulation` 产出副本 diff（`simulation.py`），但没有把“预测 diff”与“后来真实 diff”对账；
- `knowledge_facts` 已有 `adoption_outcome`（`knowledge_facts.py:58-100`），`read_surface.py:183-203` 会读，`feedback_prior.py` 会加权，但没有“从事实预测结果”的评测；
- `credibility.py` 明确“只看支持结构，不是真值度量”，支持强度被压成归一化分数（1→0.45、2→0.60、3→0.70、≥4→0.80、异构 +0.10、矛盾 −0.25、上限 0.95），绝对来源数/种类数没有作为一等特征进入排序。

### 4.2 O1 · 掩码事实补全 + CQ 能力矩阵（P0）

**外部依据**：75% 掩码重建 + 留出 + ICC（论文 §A.1.2/§A.1.3/§A.4）。

**设计**：

1. 从 `knowledge_facts` 选 held-out 事实，在临时副本/只读过滤视图里掩掉（不删生产）；
2. 让前向链/溯因/推演去重建：给定目标问“缺什么前提”，或给部分主体/谓词/客体补全；
3. 指标：`exactRecall`、`partialRecall`、`missingPremiseRate`、`leakRate`（是否从掩码外直接读到答案）、`reliability`（按子集重复一致性）；
4. 留出纪律：掩掉的事实不得出现在工作库/规则前提；测试集与开发集按事实类型/时间切分；
5. 掩码对象不限于三元组：也掩 SHACL 必填属性、状态机前置、动作前置——考**形状补全/前置补全**；
6. CQ 能力矩阵：**`status` 不动**（它是计划态/探针现值，不是正确率）；新增 `expected` 与 `accuracy`/`accuracy_state`（`measured|unevidenced`）。无 expected 的 CQ 标 `accuracy_state=unevidenced`，不冒充正确率。
   **前置子任务（成本必须计入）**：`cq_matrix.py:302-428` 每行只有 question/query/testId/probe，**没有 expected answer**；status 闭集是 `implemented/partial/planned`（`:16-18`）。要加 expected/accuracy_state，必须改 `docs/specs/2026-11-05-ontology-cq.md` 追溯矩阵与前端读数；**不要把 `unevidenced` 塞进 status**，否则计划态/探针态/正确率三义混一。

**落点（2026-12-13 最小切片）**：`knowledge_facts.py` 新增 `FactExclusion`；`backward_chaining.proveGoal` 与 `abduction.explainGoal` 新增 keyword-only `exclusion`，SQL `fact_id NOT IN` 下沉到 `_loadProvenFacts`/`_factsFor`；指标与派生闭包在 `neurova/benchmark/ontology_completion.py`；真库基准 `tests/manual/liveVerify_ontologyMaskedCompletion.py`。**CQ expected/accuracy 管道已落**（读数/spec/前端三处；生产项仍 `unevidenced`）；**CQ-03 自动 oracle 已落**（朴素 BFS 对拍引擎 SQL 闭包），并经 `?with_accuracy=true` 可选接到 CQ 读数面。控制层见 §6 MIE。

**实测两坑与根修（2026-12-13）**：① 同一 subject+predicate 的多值关系曾被 `most_recent` 静默取代——`RESOLUTION_POLICIES` 早含 `keep_both`，但 `decide()` 从未实现；现已按谓词 `conflictPolicy="keep_both"` 保留双行（红：`auto_resolved != pending`），多值谓词须显式声明。② `explainGoal` 的简易展开把 relay 中间变元（Z）当字面量，失败时改由 `proveGoal` 多路径合一兜底并摊平证明树；`maxDepth=0` 仍不兜底（红：`satisfied False`）。**O1 的“CQ 正确率”依赖上面的 expected answer 前置；未补齐前只做掩码补全子集，不宣称 CQ 能力矩阵完成。**

**测试（先红后绿）**：规则可推事实被掩后 `exactRecall=1`；不可推事实 `missingPremiseRate` 如实报缺；掩码事实泄漏给规则时 `leakRate` 报红。

**验收**：同一 ontology 快照可重复；CQ 矩阵同时报 `wired` 与 `accuracy`；缺期望结果为 `unevidenced`。

### 4.3 O2 · 共享实体坐标 + 每源适配器（P1）

**外部依据**：每模态 tokenizer + 共享 MNI 坐标 + 设备嵌入（论文 §A.4）。本仓 `knowledge_subjects` 已有 `subject_key`/`canonical_label`/`aliases_json`/`type_term_id`（`knowledge_facts.py:58-75`），`admission.py:894-931` 是 base exact/alias 解析；企业源实体对齐仍是待办；`schema_catalog`/`nl2sql` 做表/术语 grounding，不是实体键对齐。

**已有半桥**：`memory_layer/modules/tkg_module.py` 已把记忆侧时序事实委托给 `knowledge_facts`（`manager_cognition.py:387-425` 懒加载），说明共享坐标不必从零建；缺的是**实体键适配器**（记忆实体名/依赖图实体 → `subject_key`）与企业源适配，不是第二套实体库。

**设计**：`SourceEntityAdapter` 每源映射源 ID/标签 → `subject_key` + `sourceType/tenant/validFrom/validUntil/confidence`；共享推理只认 `subject_key`；源侧标签/方言保留在适配器与 aliases，不污染全局；冲突按“同 subject_key + 时间窗”判，不因标签不同新建 subject。**坐标统一，词表分开。**

**实施态（2026-12-13）**：`source_entity_adapter.py` 已落地 `SourceEntityAdapter.resolve(sourceId,label)`：`sourceType:sourceId` 作为显式身份键；同键标签漂移沿用既有 `subject_key`；跨源同名共享；异源异名分建。`KnowledgeFactStore.subjectKeyByExternalKey` 提供只读反查。**企业接入已落**：描述符声明 `subject.externalKey` 模板时，`_requestsFor` 填值并按 `sourceId:值` 透传 `AdmissionRequest.subjectExternalKey`；未声明旧路径零漂移。**记忆实体已接**（c4e9b5954，`metadata.externalId→memory:<id>`）；依赖图实体仍是 schema/intention 节点，无 subject 坐标概念（V15）。

### 4.4 O3 · 结果接地（P1）

**外部依据**：刺激特征全掩码，从脑活动预测外部刺激（论文 §A.4）；验证损失可预测下游（§3.2）。本仓 `knowledge_facts` 已有 `adoption_outcome/latest_adoption_outcome/assertion_count/injected_count/last_injected_at`；`read_surface.py:183-203` 读 adoption outcome，`feedback_prior.py:32` 用它加权，`context/injector.py:768` 记注入；但没有“给定 T 时刻事实集，预测 T 后哪些 fact 会被采纳成功/失败”的评测。

**设计**：`factOutcomePrediction` 离线基准——按时间切分；特征用 evidence_state/confidence/assertion_count/source 种类/时间新鲜度/矛盾数/被注入次数；指标 AUC/PR、校准曲线、按来源分组；基线是“全 success”/“按 confidence 排序”；低接地事实进人工复核/退休候选，不自动删。先规则/简单分类器，有效再谈模型化。**标签纪律**：`adoption_outcome` 是三态 `success/failure/unevidenced`（`knowledge_facts.py:50`）；只对 success/failure 建模，`unevidenced` 单列/排除，报标签缺失率与选择偏差——把“没测过”折成负类，正好违反三态纪律。

**实施态（2026-12-13，最小切片）**：`fact_outcome.py` 已落 `labelOf`/`extractFeatures`（不读 outcome，防泄漏）/`timeSplit`/`evaluateOutcomePrediction`（AUC + AP + 缺失率；单类标 `unevidenced`）。真库 live-verify 用 `recordAdoption`/`recordInjection` 播种并按时间切分 PASS；`calibrationBins`/ECE 与 `evaluateOutcomeBySource` 已接入，ECE 0.2、按源分组同值。**低接地复核队列已落**：`reviewCandidates` 只读候选 + admin `GET /outcome/review-candidates`，不自动删/退休。

### 4.5 O4 · 源条件化冲突裁决（P2）

**外部依据**：learned device embedding 让共享编码器知道“哪种设备”（论文 §A.4）。本仓 `conflict_judge.py:194-199` 在断言数并列时按 `assertion_count` 决胜；来源种类只进 confidence 异构加分，没有进冲突策略选择。**设计**：`SourceProfile`（sourceType/trust/latency/granularity）随事实落库/读取；冲突裁决按“冲突类型 × 源 profile”选策略，并写 `policy_basis`。不引入“源一定对”的硬编码。

**实施态（2026-12-13，最小切片）**：`source_profile.py` 已落 `SourceProfile`（sourceType/trust/latency/granularity）与 `selectSourcePolicy`；`KnowledgeConflictJudge.decide/record` 接受可选 `profiles`，全部成员带画像且信任差 ≥0.05 才自动选 winner，近平局留人工；`policy_basis` 写明两源 trust/margin。**不传 profiles 时旧路径逐位不变**。生产接线已落：企业描述符显式声明 `trust` 时，`_requestsFor` 把 `_source_profile` 写进 qualifier；`record` 无显式 profiles 时从成员 qualifier 恢复；`_qualifierKey` 忽略该注记，冲突分组与旧口径一致。

### 4.6 O5 · 离散码本：神经-符号桥（P2，探索）

**外部依据**：残差向量量化把连续 patch 变离散码（论文 §A.4）。本仓是“连续 embedding + 符号事实”两套；`pattern_crystallizer.py` 用关键词/Hebb 结晶；`evolution/pattern_miner.py` 挖的是**工具调用序列**，不是记忆序列；记忆侧没有共享离散原型层。

**设计（探索）**：现有 embedding + k-means 建码本；记忆 episode→code，频繁 code 转移→模式，code 序列可审计；实体/关系 embedding→concept prototype，作为候选类/关系提交审批，不直接入本体。不训练新模型，不改现有检索；先离线评估码本稳定性/可解释性。码只是桥，不替代符号事实。

**实施态（2026-12-13，离线探索）**：`discrete_codebook.py` 已落确定性 k-means、`encodeVector/encodeSequence`、`codebookStability`、`codeTransitions`；`prototypeCandidates` 把码本簇整理成原型候选（质心/支持数/纯度/建议标签/成员下标）；纯度≥0.9 且支持≥2 自动晋升，低纯度/低支持 pending，标签由调用方提供，不猜概念名。**不接生产 embedding、不写本体**。审批链已接：JSONL 候选队列（幂等入队、approve/reject、approve 才写 ontology）+ admin API；生产一条命令走 `buildLabelPrototypes`（带成员键），旧的通用 `enqueueFromCodebook` 无调用方已按 R7 退役。**主体绑定已接（2026-12-15）**：标签码本把成员下标映射成 `memberKeys` 入队；approve 后把簇内主体 `assignSubjectType` 到新 term，回执带 `boundSubjects/bindErrors`，引用面读数随之非零。

---

## 5. 预测式 Harness（PHL）

### 5.1 双过程：LLM 提案，框架裁决

| 词 | 框架侧（本文要做的） | LLM 侧（不承担） |
|---|---|---|
| **思考** | 维护带置信的信念状态；用规则/统计/推演对下一步做可证伪预测（工具结果、缺失信息、失败模式、副作用、用户意图） | 不要求 LLM“先想一想”；不靠思维链 token 冒充思考 |
| **推理** | 前向链/Rete/溯因/推演/时间代数/记忆检索/统计后验 | 生成候选解释/语言；框架验证 |
| **决策** | 决策表/效用函数：答/问/计划/升级/拒绝/停 | 生成候选动作；框架裁决 |

**框架也可以自己提案**：结构化状态下，工具路由/计划模板/本体动作（`action_runtime`）直接生成候选；LLM 只在开放语言、多义需求、新表达时提案。**结构化能解决的，框架自己走；不能结构化的，才让 LLM 出场。**

**框架侧思考的产物是账本**：`prediction_ledger` 记预测与置信，`decision_ledger` 记依据哪些事实/规则/统计做了哪个决策，`derivation_ledger` 记推导前提。每一步可回放、可审计、可反驳——这是它和“多烧 token 的思维链”最本质的区别。

### 5.2 架构：Predictive Harness Loop

```
WorkspaceState（目标/约束/信念/未知/假设/预测/观察/置信/版本）
        │
        ▼
Framework Predictors（零 LLM）
toolOutcome / intent / missingInfo / failure / sideEffect / selfPerf
        │
        ▼
LLM proposal / action
        │
        ▼
SurpriseRouter（结构化 diff：tool/factual/temporal/causal/intent/cost）
        │
        ├─ memory/ontology 更新
        ├─ tool contract 更新
        └─ policy/RSI 更新
        │
        ▼
DecisionPolicy（决策表：act/ask/plan/escalate/refuse/stop）
```

### 5.3 六个框架原生预测头

| 头 | 预测什么 | 本仓实现（默认确定性） | 数据状态 | 置信来源 |
|---|---|---|---|---|
| **toolOutcome** | 下一次工具调用的成功/失败、延迟、常见错误、输出形状 | `tool_call_journal` 历史分布 + `SelfModelEngine` 工具基线（`self_model.py:148`）；工具契约的输出形状需适配 | **现有件 + 少量适配** | Beta 后验/样本数 |
| **intent** | 用户下一步要什么/会怎么反应 | `association_cues` 的 `foresight` 零生产者；`analytics.py:427` 明写“会话模式无结构化源，诚实空” | **无数据/需新增** | 规则命中率/样本数 |
| **missingInfo** | 还缺哪些参数/事实才能行动 | `AbsenceReasoner` + `abduction.explainGoal`（`abduction.py:50-172`）；工具 schema 必填项/计划前置需适配 | **现有件 + 适配** | 缺口计数（确定） |
| **failure** | 最可能怎么失败（权限/网络/格式/歧义/预算） | `gates` 有门控读数；`error_logger.py:75` 是**前端错误日志**，不是 agent 工具失败源；需改用 `tool_call_journal`/`agent_run_ledger` + 权限/预算检查 | **需新增适配** | 历史失败率/规则命中 |
| **sideEffect** | 会不会写文件/发消息/越租户/超预算 | `action_registry` 是**本体动作元数据**，`simulation.runSimulation` 模拟的是 ontology 事实 diff（不是文件/网络/租户副作用）；需新增工具治理/审批适配 | **需新增适配** | 规则确定 + 模拟 diff |
| **selfPerf** | 这次能否在预算内做成 | `SelfModelEngine._baseline_rate`（`:148`）+ 预算门读数 | **现有件** | 基线成功率/样本数 |

**原则**：默认零 LLM；预测必须先落账再执行；置信是统计量（Beta/样本数/ensemble 方差），不是 LLM 自报；**任何头无数据/样本不足 → `unevidenced` + 走旧门控**，不许用 0.5 猜中间值。**首批只做 toolOutcome + selfPerf + missingInfo**；intent/failure/sideEffect 先补数据源与适配，不进 P0。PHL-P0 的红灯测试文件对应 `tests/unit/agent/test_predictionToolOutcome.py`、`test_predictionSelfPerf.py`、`test_predictionMissingInfo.py`（拟定）。

### 5.4 决策表

| 条件（示例） | 决策 |
|---|---|
| `missingInfo` 非空且无法从现有事实补 | `clarify`（问最小问题）或 `plan` |
| `sideEffect` 模拟 diff 触碰审批/租户/预算边界 | `refuse` 或 `escalate` |
| `toolOutcome` 失败概率高且无安全替代 | `plan`（换路）或 `escalate` |
| `toolOutcome` 失败概率高且置信高（确定会失败） | `plan` 或 `stop`，不硬试 |
| `failure` 预测为权限/网络类且不可恢复 | `stop` + 诚实报错 |
| `toolOutcome` 成功概率高、副作用低、预算足 | `act` |
| 预测置信低 + 失败概率低 + 风险低 | `act`（探索）并记误差 |
| 预测置信低 + 高风险 | `clarify` 或 `plan` |
| 无任何预测数据 | 走现有门控 |

**决策策略也是本体（P3 方向）**：决策规则不写成散落 if/else，复用 `action_registry`（前置/效果）+ `rule_engine` + `decision_ledger`；事实如 `missing_info_nonempty`、`side_effect_violates(policy)`、`tool_failure_prob > τ`；动作 `clarify/plan/escalate/refuse/act/stop` 带前置/效果；账本记依据，可回放；RSI 提案新规则走 admission + 人工审批。P1 先用代码决策表验证信号，P3 再迁本体，避免“先造规则引擎再找用途”。

### 5.5 PHL 分阶段

- **PHL-P0 Deterministic Prediction Ledger**：首批只跑 **toolOutcome + selfPerf + missingInfo** 三头；执行前落预测，执行后结构化 diff；算误差 vs 任务成功（AUC）、校准（ECE/Brier）；不改决策/门控/上下文。**零额外 LLM token**。停止线：AUC ≤0.55 即停；intent/failure/sideEffect 无数据不硬上。
- **PHL-P1 Framework Decision Gates**：`PredictionGate` 复用 `GateRunner`；`missingInfo`→plan/clarify；`sideEffect` 越界→escalate/refuse；`toolOutcome` 高失败→换路；无数据走旧门控。A/B 旧门控 vs 新门控；默认 off，`NEUROVA_PHL_GATES=off|shadow|on`。**R8 退役条件（写死）**：shadow 连续 3 批（或 2 周）任务成功率不降、无效工具调用/澄清轮次不升，才转 on；通过后 **2 周内删除 shadow 分支**。未通过则 **2027-01-31 前删除 shadow**（不许续期不写日期）；回滚条件=任务成功率下降、澄清轮次上升、或出现越权动作，任一出现即回 off 并记录。不许长期双轨。
- **P2-A WorkspaceState v1**：复用 `context_pool` 存储与淘汰，新增 `workspace` 视图；字段带 `source/confidence/evidence_state/valid_at`；上下文编排只读稳定投影；冲突进冲突账本。
- **P3 Replay/Consolidation/RSI**：掩码回放；误差类型→更新路由；RSI 用“预测误差下降且任务成功率上升”作 fitness。
- **P4 Learned Trace Predictor**：仅在 P0–P3 有信号后，考虑逻辑回归/GBM/小 MLP（state→next observation），不用 LLM、不做生成、可解释/可回滚。

### 5.6 怎么证明它真的在“框架侧思考”

1. **校准**：预测置信 vs 实际命中（ECE/Brier）；过度自信必须可见。
2. **信号**：预测误差能预测任务失败/成本（AUC/相关系数，held-out）。
3. **反事实**：关掉 Predictor/Gate/Workspace，任务成功率下降或成本上升。
4. **消融**：Predictor-only、Workspace-only、Gate-only 分开报。
5. **留出**：按任务/租户/时间切分；不得用同一批任务调阈值又报分。
6. **成本**：P0/P1 额外 LLM token 必须为零；只允许 CPU/磁盘/交互成本。
7. **诚实**：预测失败要落账；不许只报命中；不许把“多轮思考”当成功率提升。

---

## 6. 掩码推理引擎（MIE）

### 6.1 它提供的是“推理即补全”，不是推理算法

reference_ai 做的是掩码自编码器：掩 75% token → 可见部分编码到共享表示 → 预测被掩 patch + 外部刺激 → 误差训练表示。它没有演绎规则、规划、动作选择。它有的是三个计算母题：**Mask / Share / Predict**。这就是“推理即补全”（reasoning by completion），不是“推理即规则”。本仓的独特优势是规则、溯因、反事实推演已经在仓里，缺的是“掩码—补全—迭代—归因”的控制层。

### 6.2 推理类型 × 本仓已有算子

| 推理类型 | reference_ai 对应 | 本仓已有算子 | 现状 |
|---|---|---|---|
| **演绎** | 共享表示让前提可比较，但不做规则演绎 | `backward_chaining.proveGoal`（反向链证明，返回 `proved/goal/steps/missing`）；`rule_engine` 前向链/Rete；`transitiveClosure` | 已实现，只读证明器可用 |
| **溯因** | 从脑活动预测刺激＝推断隐藏原因 | `abduction.explainGoal`（目标→规则展开→缺失前提清单） | 已实现 |
| **类比** | 共享潜空间让跨模态相似可比 | 记忆召回、`association_cues`、`similarity_fusion` | 部分；无“掩码后找类比”纪律 |
| **反事实** | 掩一个 token 看重建变化 | `simulation.runSimulation`（克隆世界 diff）；**缺**系统 leave-one-fact-out 归因 | 部分 |
| **归纳/统计** | 用预测误差学习表示 | `tool_call_journal`、`SelfModelEngine` 工具基线、GP 后验 | 部分 |
| **迭代** | 解码器一次前向；mask-predict 可递归 | 前向链到不动点；**缺**“掩码→补全→再掩码”的控制环 | 缺口 |

**结论**：推理算子不缺，缺的是**控制层**——决定“掩什么、用哪个算子、何时停、如何归因”。

### 6.3 MIE 架构

```
WorkspaceState（已知事实/未知/假设/目标）
        │
        ▼
MaskPolicy（生产只掩未知/低置信；评测掩 50–75%；归因 leave-one-fact-out）
        │
        ▼
InferenceOperators
├─ deduce(goal)      → proveGoal / 前向链 / 传递闭包
├─ abduce(goal)      → explainGoal 缺失前提
├─ analogize(goal)   → 记忆召回 / 联想线索 / 相似实体
└─ counterfact(fact) → 移除事实后重证；结论消失＝必要前提
        │
        ▼
IterateToFixedPoint（预算内：补全→标记未解→再掩低置信→再补全）
        │
        ▼
ReasoningReport
{inferred, necessaryPremises, unresolved:[{goal, reason}], contradictions, confidence}
        │
        ├─ 未解关键未知 → clarify/plan/escalate
        ├─ 矛盾 → 冲突账本
        └─ 账本 → inference_ledger（供 replay/RSI）
```

### 6.4 四类算子 + 闭包子项（全部确定性，零 LLM）

| 算子 | 调用 | 输入 | 输出 |
|---|---|---|---|
| **deduce** | `backward_chaining.proveGoal(store, s, p, o, *, tenantId="default", agentId="default", maxDepth=None, exclusion: FactExclusion = None)` | 目标三元组 + 已证事实 | `{proved, goal, steps, missing}` |
| **deduce-closure**（闭包子项） | `ForwardChainingEngine.transitiveClosure` / 前向链 | 谓词/事实集 | 闭包事实 |
| **abduce** | `abduction.explainGoal(store, subjectLabel, predicate, objectTerm, agentId="default", tenantId="default", maxDepth=..., maxBranches=..., exclusion: FactExclusion = None)` | 目标 + 规则 | `{satisfied, goal, steps, missing, ...}` |
| **analogize** | 记忆召回 / `association_cues` / `similarity_fusion` | 查询/缺失目标 | 候选实体/事实 + 相似度 |
| **counterfact** | `proveGoal(..., exclusion=FactExclusion({fact_id}))`（必要前提）；`simulation.runSimulation` 只看副作用 diff | 排除 fact_id / 假设 | `necessary` 判定 / diff（**不能任意删事实**） |

**置信来源**：证明深度、规则支持数、来源 `evidence_state/confidence`、样本数；不引入 LLM 自报分数；无证据标 `unevidenced`。

### 6.5 关键算法

**掩码事实补全**：

**前置参数（拟定，需新增；不是 store 代理）**：`FactExclusion` 是 frozen dataclass `{excludeFactIds: frozenset[str] = frozenset()}`（空集=不排除）；给 `proveGoal` 与 `explainGoal` 增 keyword-only `exclusion: FactExclusion = None`（`None`=旧行为，生产调用方无感），把 `fact_id NOT IN (...)` 下沉到两处 SQL 构造：`backward_chaining._loadProvenFacts:114-139`、`abduction._factsFor:26-47`。不走 SQL 重写代理（两处都硬编码 `store._conn.execute`，拦截不可靠），不复制整库。**没有这个参数，leave-one-out 不能开工**；`proveGoalWithFacts` 全仓不存在，不能照抄。

```
def maskAndComplete(store, scope, ratio, heldOut):
    masked = selectMaskedFacts(heldOut, ratio, strategy="importance+uncertainty")
    for fact in masked:
        exclusion = FactExclusion(frozenset({fact.id}))   # 只读排除参数（需新增）
        r = proveGoal(store, fact.s, fact.p, fact.o, *,
                      exclusion=exclusion,
                      tenantId=scope.tenantId, agentId=scope.agentId)   # keyword-only
        if not r.proved: r = explainGoal(store, ..., exclusion=exclusion,
                                         tenantId=scope.tenantId, agentId=scope.agentId)
        if not r.proved: r = analogizeFromMemory(...)    # 类比
        report(fact, r.proved, r.steps, r.missing, r.goal)
    return metrics(report)  # exact/partial/missing/leak
```

**必要前提归因（反事实）**：

```
def necessaryPremises(store, conclusion, premiseIds, scope):
    out = []
    for pid in premiseIds:
        exclusion = FactExclusion(frozenset({pid}))      # 只读排除，不删生产
        r = proveGoal(store, conclusion.s, conclusion.p, conclusion.o, *,
                      exclusion=exclusion,
                      tenantId=scope.tenantId, agentId=scope.agentId)
        if not r.proved:
            out.append(pid)   # 去掉它结论不成立 ⇒ 必要
    return out
```

这是 reference_ai“掩一个 token 看重建变化”的符号版：**掩一个前提看结论是否还成立**。它产出的是解释，不是相关性。`proveGoal` 返回 `{proved, goal, steps, missing}`，`missing.reason` 取 `unproven|cycle|depth|negation_blocked|negation_unsupported`；不要把 `goal` 漏掉。

**安全约束**：leave-one-out **不得删生产事实**；用 `FactExclusion`，**不是 `runSimulation`**——`simulation.runSimulation` 只往副本加假设（`_injectHypotheses`），`removed` 是引擎推导撤销，不能排除指定 fact_id；且它有**一行生产台账写**（`ontology_simulations`，`simulation.py:80-90`），不能宣称“零生产写”。准确说法是“**零事实写 + 模拟台账一行**”。租户/作用域必须显式传 `tenantId/agentId`，不得跨租户取事实；伪代码里不能省略这两个参数。

**迭代到不动点**：

```
def iterate(goals, budget):
    known, unresolved = initialClosure()
    for _ in range(budget.rounds):
        new = []
        for g in maskPolicy(known, goals, unresolved):
            r = infer(g, known)
            if r.proved: known.add(r.fact); new.append(r.fact)
            else: unresolved.append((g, r.reason))
        if not new: break
        known = closure(known)   # 新事实可能推出更多
    return known, unresolved
```

**账本**：`ReasoningReport` 落 `inference_ledger`，每个推断带 `operator + premises + confidence`；`unresolved` 带 `unproven|cycle|depth|negation|budget`；与 `derivation_ledger` 同库同作用域或作为其扩展字段，不新建第二套运行账。

### 6.6 MIE 评测与停止线

1. **掩码事实补全**（O1）：held-out 事实掩 50–75%，报 `exact/partial/missing/leak`；按事实类型/时间切片，报可靠性；掩码在只读过滤视图/临时副本上做，不删生产。
2. **必要前提归因**：与人工/规则标注比 precision/recall；没有标注就用“去掉后结论必失败”作自洽判据，需抽检。
3. **溯因缺失前提**：`missing` 清单 precision/recall；不得把“没找”报成“不存在”。
4. **矛盾检测**：掩码后仍能发现冲突；不得读到被掩事实作弊。
5. **消融**：deduce-only / +abduce / +analogy / +counterfactual；迭代 on/off；分开报。
6. **成本**：CPU/延迟；零额外 LLM token；预算超限显式报。
7. **停止线**：补全准确率接近随机，或归因 F1 <0.5 → 停。

---

## 7. 统一框架与优先级

### 7.1 统一框架

记忆与本体是同一问题的两层：

- **共享坐标**：记忆要“每源适配器 + 共享召回坐标（秩/标定）”；本体要“每源实体适配器 + 共享实体坐标（subject_key/租户/时间窗）”。
- **掩码补全**：记忆要“掩 episode 细节，看能否从邻接记忆/图谱重建”；本体要“掩 fact/形状必填项，看前向链/溯因/推演能否补全”。
- **结果接地**：记忆要“预测下一回合/前瞻线索”；本体要“预测 adoption outcome/真实 diff”。

PHL 是外层控制回路（预测/验证/决策），MIE 是内层推理内核（掩码/补全/归因）；两者共用 WorkspaceState 与账本，不新建第二主循环。

**本设计相关账本（不是全仓账本总数）**：`agent_run_ledger`（运行）、`derivation_ledger`（推导）、`decision_ledger`（决策，只读）、`tool_call_journal`（工具调用，journal 不是 ledger）。其余账本（`MetaLedger`、injection/outbound/verification/cost/history 等）**不在本设计范围**，不新增、不合并。`prediction_ledger` 只作 `agent_run_ledger` 的扩展表 `prediction_rows(run_id, step_id, head, agent_id, tenant_id, scope, predicted_json, observed_json, error_json, confidence, created_at)`；`inference_ledger` 只作 `derivation_ledger` 的扩展表 `inference_rows(derived_fact_id, premise_fact_id, rule_id, operator, agent_id, tenant_id, scope, missing_json, confidence, created_at)`——键对齐 `knowledge_derivation_edges`（`derived_fact_id`/`premise_fact_id`），**不用不存在的 `derivation_id`**；两表都带租户/作用域，与 §9.5 一致。**未建 schema/migration 前只能离线 JSONL，不接生产**。两者都必须有消费者（决策/replay/RSI 至少一处），否则按死码处理。

### 7.2 优先级

| 优先级 | 卡片 | 说明 | 与早期判断关系 |
|---|---|---|---|
| **P0** | **M1 共享召回坐标** | 外层融合统一秩/标定，修八个生产方 quality 判据；D-11 作为其子测试 | 取代旧 P0-2（D-11）的单点位置；D-11 仍控制内外两层，见 §7.2.1 |
| **P0** | **O1 掩码事实补全 + CQ 能力矩阵** | 本体从“接线矩阵”升级为“能力矩阵” | 新增 |
| P1 | M2 掩码重建（巩固/召回） | 旧 P1-1 从探针升级为选择目标 | 合并旧 P1-1（见 §7.2.1） |
| P1 | M3 foresight 线索闭环 | 补 `foresight` 空槽，预测下一回合并验证 | 新增 |
| P1 | O2 共享实体坐标 + 每源适配器 | 企业源实体对齐；坐标统一、词表分开 | 新增 |
| P1 | O3 结果接地（adoption outcome） | 事实预测结果，低接地进复核 | 新增 |
| P2 | M4 绝对强度/不确定性 | 合并统计 + GP 方差；高方差先复核 | 新增；对应 log-std |
| P2 | M5 每源校准 | 视 M1 A/B 残余；低秩/单调校准 | 新增 |
| P2 | O4 源条件化裁决 | SourceProfile 进冲突策略 | 新增 |
| P2 | O5 离散码本 | 神经-符号桥，探索 | 新增 |
| 卫生项 | 旧 P0-1a 计数单源 | 仍建议做，但只是读数卫生 | 见 §7.2.1 |

**实施顺序**：1) M1 按 A 方案：**先红**（`test_recallCoordinateScale.py` 等）→ 最小 `fuseRecallSources`（先只供 shadow）→ 绿 → S1 shadow 对照 → `recall_quality` A/B → S2 开关 / S4 熔断 / S7 硬退役；先不翻 D-11。2) O1 掩码补全基准，先做“规则可推导事实”子集。**PHL-P0 shadow 与 M1 并行；MIE-P0 离线与 O1 并行**（细节见 §7.2.1）。3) M2/M3/O2/O3。4) M4/M5/O4/O5。5) D-11 在 M1 之后重跑，用同一黄金集比较 legacy/内层 RRF/外层秩融合。

**为什么 D-11 要降级**：D-11 同时控制 `mem_core.py:632` 的内层 `fusion_mode` 与 `memory_retrieval_chain.py:547` 的链级 RRF；但外层 `UnifiedRetriever._dedup_rank` 仍 raw score 混排，默认 legacy 内层分还可能爆炸。先跑 D-11 会把三种故障形态混在一起；M1 先统一三层坐标，再重跑 D-11。

### 7.2.1 编号规则、旧号映射与轨道依赖

**编号规则**：`P0/P1/P2` 是全局主线优先级（M1/O1 等）；`PHL-P0/P1/P2`、`MIE-P0/P1` 是各自轨道的阶段，不占全局 P0。

**旧编号映射（四份合并前 → 本文件）**：

| 旧编号 | 现行卡 | 处理 |
|---|---|---|
| 旧 P0-1a 计数单源 | 卫生项“计数单源/前端 tests_count” | 保留，非主线 |
| 旧 P0-2 D-11 A/B | M1 的子测试 | 降级，M1 后重跑 |
| 旧 P1-1 巩固语义保真 | M2 掩码重建 | 合并 |
| 旧 P1-2 上下文折叠语义保真 | P2 独立小卡（未进主表） | 本批不做；若做：复用 M2 的 `maskAndReconstruct`，在折叠视图上测 `reconstruction_fidelity`，手动评测，不接生产门 |

**轨道依赖**：

| 轨道 | 阶段 | 依赖 | 何时可开 |
|---|---|---|---|
| 全局主线 | P0-A M1 | 无（先 grep 全消费方/测试） | 立即 |
| 全局主线 | P0-B O1 | O1 掩码子集可先做；CQ 正确率需 expected answer 前置 | 立即（子集） |
| PHL | PHL-P0 shadow 预测账 | toolOutcome/selfPerf/missingInfo 数据；M1 的 recall A/B 可并行 | P0 开工后 |
| PHL | PHL-P1 决策门 | PHL-P0 AUC > 0.55 且样本 ≥30/类 | PHL-P0 通过 |
| PHL | P2-A Workspace | PHL-P1 有正信号 | PHL-P1 通过 |
| MIE | MIE-P0 离线掩码补全 | O1 held-out 集 + `FactExclusion` 前置 | 与 O1 并行 |
| MIE | MIE-P1 shadow | MIE-P0 归因 F1 ≥0.5 | MIE-P0 通过 |

**MIE-P1 R8 期限**：通过后 2 周内删 shadow；未通过 2027-03-31 前删；回滚=归因 F1 下降/越权动作。

**不开工条件**：M1 未列全 45 处 `RetrievalResult(`/206 处 `quality` 消费方、未列八生产方测试清单、未写 legacy 退役期限、或未按 §3.2.1 S1/S2/S4/S7 落地稳切换；O1 未写 `expected`/`accuracy_state`；MIE 未建只读排除参数/视图；PHL 的 intent/failure/sideEffect 无数据源——任一未满足，对应卡只能做离线/影子，不得改生产决策。

### 7.3 开放决策

| 编号 | 问题 | 选项 | 代价 | 不可逆点 | 影响落点 |
|---|---|---|---|---|---|
| D1 | 首批预测头 | toolOutcome+selfPerf+missingInfo / failure+intent+sideEffect / 全部 | 低（复用现成账本，CPU） | 无 | `tool_pipeline`、`SelfModelEngine`、`absence_reasoner`、`abduction` |
| D2 | 预测粒度 | 每回合 / 每工具调用 / 每步 | 每工具调用记录量最大 | 无 | `prediction_ledger`、`agent_run_ledger` |
| D3 | 误差分类 | 六类（tool/factual/temporal/causal/intent/cost）是否够 | 六类路由代码 | 分类闭集入账后迁移有成本 | `SurpriseRouter`、`prediction_ledger` schema |
| D4 | P1 阈值 | 失败概率/置信阈值 | 多问一轮影响体验 | 阈值过高会错过帮助 | `gates`、`DecisionPolicy` |
| D5 | Workspace 存储 | `context_pool` 视图 / 新表 | 视图改动小；新表迁移大 | 新表落盘需迁移/回滚 | `context_pool`、`agent_run_ledger` |
| D6 | 评测任务 | 现有 suite（仅 6/4/4/4/0 题，样本不足）/ 先补到每类 ≥20 题 / 新建 held-out ≥100 条 | 补题/标注成本 | 结论外推性 | `benchmark/`、`evolution/eval` |
| D7 | P0 停止线 | AUC ≤0.55 即停（样本 ≥30 条/类）？ | 过早停可能错过弱信号 | 无 | P0 报告与实施记录 |
| MIE-D1 | MIE 掩码比例/策略 | 50%/75% / 重要性优先 / 不确定性优先 | 评测成本 | 无 | `maskAndComplete`、评测集 |
| MIE-D2 | MIE 算子顺序 | deduce→abduce→analogy→counterfact / 并行 | 延迟 vs 覆盖 | 无 | MIE 编排 |
| MIE-D3 | MIE 账本落点 | `derivation_ledger` 扩展 / 新表 | 迁移成本 | 新表落盘需回滚 | 数据根 |
| MIE-D4 | MIE 归因在线/离线 | 在线 leave-one-out / 离线批量 | 在线延迟 | 无 | 决策面 |

**推荐**：D1=toolOutcome+selfPerf+missingInfo；D2=每工具调用；D3=六类先跑；D4=**高失败+高置信→plan/stop；高失败+低置信→clarify/plan；低失败+低置信+低风险→act（探索）并记账；低失败+低置信+高风险→clarify；低失败+高置信→act；无数据→旧门控**；D5=`context_pool` 视图；D6=**现有 suite 只有 6/4/4/4/0 题，样本不足；先补到每类 ≥20 题或新建 held-out ≥100 条再评测**；D7=**AUC ≤0.55 即停（样本 ≥30 条/类）**；MIE-D1=75% 重要性优先；MIE-D2=串行；MIE-D3=`derivation_ledger` 扩展；MIE-D4=离线批量。

### 7.4 不学 / 边界

1. **不接脑信号/不训大脑模型**：无采集链路；权重 CC BY-NC + 研究用途；商用不可用。
2. **不靠 LLM 多烧 token 冒充思考**：不加 think 步骤/思维链；预测/推理默认零 LLM。
3. **不用预测替代 LLM/工具/符号推理**：LLM 仍是生成/提案主引擎，本体仍是事实/规则源；PHL 只做预测/验证/裁决，MIE 只做推理控制。
4. **不建第二套主循环/运行账/记忆库**：全部挂现有装配点（R6/R7）。
5. **不把预测误差当真值**：它是信号；低置信/无证据标 `unevidenced`，不自动改事实。
6. **不先训世界模型**：P4 只在 P0–P3 有信号后考虑。
7. **不宣称“意识/自主思考”**：只宣称“可验证的预测式控制/补全式推理”；词义不升级。
8. **不把 `adoption_outcome` 当真值**：它是结果代理，不是事实真值；O3 只做预测评测。
9. **不把掩码补全失败自动判为缺陷**：不可推导的事实可能只是新知识；基准报 `missing`，人/规则决定补不补。

---

## 8. 本次核出的本仓漂移

### 8.1 宣称题数 ≠ 可执行题数

- 证据：`neurova/api/endpoints/benchmark.py:63` reasoning `tasks: 50`；`:71` coding 30；`:79` memory 40；`:87` creative 20；`:95` multimodal 25；`neurova/benchmark/suite_eval.py:351-414` 实际注册 reasoning 6、coding 4、memory 4、creative 4、multimodal 0。
- 影响：`/benchmark/suites` 的 `tasks` 会误导 UI/外部消费者；`executable_tasks` 已另给，但两字段并存等于两个事实源。
- 处置：计数从注册表派生；`tasks` 若保留改名 `planned_tasks`，响应显式声明口径。

### 8.2 前端 `tests_count` 恒 0

- 证据：`NeurUI/src/pages/BenchmarkPage.vue:32` 显示 `suite.tests_count || 0`；全仓 `grep tests_count` 只有这一处；后端 `/suites` 返回 `tasks` 与 `executable_tasks`，从不返回 `tests_count`。
- 影响：每个套件卡显示 0 题；与 8.1 叠加放大“评测不可信”观感。
- 处置：前端改读 `executable_tasks`（或统一 manifest 字段），加前端契约测试。

### 8.3 说明

这两条不是 reference_ai 带来的，但正好证明“覆盖矩阵/计数单源”不是学术洁癖：**宣称数与可执行数分离、后端字段与前端字段分离，都是评测可信度的漏点**。

---

## 9. 教义对齐与实施门（AGENTS.md 为准）

> 本节不复制教义全文，只把相关条款落成实施门；条款原文与编号以 [`AGENTS.md`](../../AGENTS.md) 为准。教义与本文冲突时，以教义为准并回修本文（R6 单一事实源）。

### 9.1 核心原则落点

- **先理解再动手**：P0 前先读 `tool_pipeline`/`gates`/`agent_run_ledger`/`unified_retriever` 的现有装配。
- **结论先行**：每张卡先写预期结果 + 停止线。
- **简洁表达**：能用函数/决策表解决的，不新造抽象层。
- **基于事实**：预测/推断必须带 `basis` 与 `confidence`；无证据标 `unevidenced`。
- **尊重仓库规范**：复用既有模块与数据根，不新建平行体系。
- **知识库作答**：引用 `AGENTS.md`、本文与现有代码 `file:line`。
- **未接线/零调用须带影响面**：每个新账本/预测头/推理算子必须写清——接线后实现什么、数据从哪来到哪去、影响哪些模块与端点、不接线会留下什么。只写不读的账本/字段按断点处理。
- **待拍板须给决策影响面**：§7.3 的 D1–D7 与 MIE-D1..D4 已有代价/不可逆点/影响落点/推荐。
- **Agent 代操作优先**：灰度/回滚优先 agent 代办；涉及用户资产先显式确认并留审计/撤销路径。

### 9.2 修复教义 R1–R8 逐条落点

| 条款 | 在本设计中的含义 | 违例示例 |
|---|---|---|
| **R1 根因处修复** | 预测/推理/门控放在生产非法状态或决策点，不是执行后补日志兜底。`missingInfo` 的根因在工具 schema/计划前置，不在“执行失败后加判空”。 | 工具已失败才记“预测失败”，却不检查 schema 必填项 |
| **R2 禁止表面抹除** | 预测误差/未解前提如实落账；不吞异常、不把失败改 warning、不降级断言；净新增 LOC 默认 ≤0，为正须逐条列去向。 | `except: pass` 吞预测器异常；把 `AUC ≤0.55` 写成“趋势向好” |
| **R3 先红后绿** | 每张卡先写失败测试并实证红，再最小实现转绿；禁止 `MagicMock` 冒充业务对象、`assert x or True`、绕过生产装配点。 | 先写实现再补恒真单测 |
| **R4 live-verify** | P0/P1 必须跑真实后端 + 真工具链/真 ontology（不是只跑单测），证据进提交说明；没有真链路证据＝未完成。 | 只跑 `pytest` 就宣称“预测/推理有效” |
| **R5 全命中点扫荡** | 预测头/决策门/推理入口必须覆盖所有工具与推理入口：`tool_pipeline`、`tool_coordinator`、`native_tool_dispatch`、MCP、CUA、渠道路由、ontology 读写面；逐点登记。 | 只在 `tool_pipeline` 加预测，MCP/CUA 旁路 |
| **R6 单一事实源** | `WorkspaceState` 复用 `context_pool`；`prediction_ledger` 只作 `agent_run_ledger` 的 `prediction_rows` 扩展，`inference_ledger` 只作 `derivation_ledger` 的 `inference_rows` 扩展；仅限本设计相关账本，其余账本（MetaLedger/injection/outbound/verification/cost/history 等）不在范围；未建 schema/migration 只能离线 JSONL；决策规则先代码表后本体迁移，不许两套并存。 | 同时维护 code decision table 与 ontology decision rules；另建独立预测/推理库；把全仓账本都算进“四套” |
| **R7 同功能先比后合** | 新增预测/门控/推理算子前，先与 `gates`/`plan_mode`/`SelfModelEngine`/`error_logger`/`tool_call_journal`/`proveGoal`/`explainGoal`/`runSimulation` 比优劣；能合则合，退役重复实现。 | 另起“预测/推理服务”与现有 gate/证明器并行 |
| **R8 新旧冲突可推倒重构** | 新功能与旧代码冲突时允许推倒旧实现重构；越靠近契约/数据模型/控制流，越优先推倒而不是打补丁。但先读懂全部调用方、按 R7 比合，重构与退役同批完成；旧实现/旧测试/死码/只写不读的开关/指标/文档一并删净；过渡期 shadow/双跑必须写退役条件与期限，不许长期双轨。 | 以“新功能特殊”为由另起平行实现，旧路径长期双轨；或推倒后不删旧测试/旧开关 |

**三态词汇统一**：`unevidenced` 只表示“没有读数/没测过/无法比较”，不是失败，也不是 0。四处落点语义不同但同一原则，不得互相折算：质量看 `quality_state`、CQ 看 `accuracy_state`（**status 不动**）、`adoption_outcome` 建模时单列排除、foresight 看验证状态。任何一处把 `unevidenced` 折成负类/低分/失败，按 R2 处理。三态闭集的实际登记见 `knowledge_facts.py:47`（`EVIDENCE_STATES`）与 `:50`（`ADOPTION_OUTCOMES`）；`:46` 的注释仍写“ADR 0016 三态纪律”，那是待修代码注释，不作事实源。

### 9.3 协作红线

- 面向用户的回复、Issue/PR 评论、提交信息正文、文档正文**一律中文**；代码标识符/命令/路径/第三方 API 字段保持原文。
- **严禁**在代码注释、技术文档、提交信息中引用/模仿/对齐第三方项目；研究文档统一用 `reference_ai` 代号，不写实名、不写“参考 XX 实现”。
- 命名：函数/方法 **camelCase**，类/模块/类型 **PascalCase**，常量全大写下划线；禁用 `data/info/temp/handler/manager/util/helper/process` 等模糊词（叠加领域限定除外）。
- 测试只落唯一测试根 `tests/`，按模块分子目录；不另建第二个测试根。
- 功能闭环：预测/推理 → 观察 → 误差 → 更新 → 决策 → 回放，每一环都要有消费者；只写不读的账本/字段/指标按断点处理，接线或删除。
- 规则/准则类文档统一放 `docs/` 并在索引登记；过程性分析不留 `docs/` 根目录。

### 9.4 测试与提交纪律

- 跑测试只用项目解释器：Windows `.venv/Scripts/python.exe -m pytest`（或 `.venv/bin/python -m pytest`）。
- 动共享文件前做 A/B：回退本任务改动跑基线 → 恢复改动跑同一套；**失败集合零新增**；只对本任务点名的文件做可逆 A/B。
- 前端实跑门：`npm run test` + `npx vue-tsc --noEmit`（若动 `NeurUI/`）。
- 模型可见文本改动必须先 case 后修：先提交会失败、改后通过的 eval case（`EvalCase` + `assertCaseRedGreen`），标注来源与成本口径；CI 只跑判据单测，不接付费模型。
- Conventional Commits；单任务单 commit；正文按顺序含 `红灯：`/`绿灯：`/`live-verify：`/同一行 `净 LOC：生产池 +N/−M` + 字面「去向」清单；只 `git commit --only -- <逐文件路径>`，严禁 `git add -A`。
- P0 的确定性预测头/推理算子**不得**引入付费模型到 CI；单测用 fixture/冻结数据，live-verify 手动标注成本。

### 9.5 安全与租户

- 预测账/推理账/决策账必须带 `agent_id / tenant_id / scope`；跨租户不可见、不可合并、不可回放串味。
- 不记录密钥/凭据/敏感原文；`basis`/`premises` 只存引用/摘要，不存敏感载荷。
- 高风险动作（写文件/发消息/越租户/超预算）必须走现有审批/治理链；预测/推理不能替代审批。
- 不可信输入不因“预测置信高/推理证明强”被提升信任；`MemoryOrigin.UNTRUSTED` 等既有降权不变。
- leave-one-out/掩码补全**不得删生产事实**；优先只读过滤视图（零生产写）；若走 `simulation` 临时副本，明确有一行 `ontology_simulations` 台账写，不冒充“零写”。

### 9.6 每卡教义验收清单

| 卡 | R1 根因 | R2 诚实 | R3 红绿 | R4 live | R5 全命中 | R6 单源 | R7 比合 | R8 重构/退役 |
|---|---|---|---|---|---|---|---|---|
| M1 共享召回坐标 | 三层量纲混排是根因；不改消费者兜底 | recall/MRR 如实报；不美化 | D-11 off/on + 八生产方测试先红 | 真 9527 + 真检索 | 所有检索入口/八个生产方 | 一套 coordinate + 融合 | 先比现有 RRF/legacy | 旧 raw-score 排序/八个旧 quality 公式同批退役；legacy 写退役期限 |
| O1 掩码补全 | 评测停在接线是根因 | missing/leak 如实报 | 补全测试先红 | 真 ontology 库 | 所有 CQ/推理入口 | 一套 benchmark + `derivation_ledger` | 与现有 CQ/溯因比 | 旧 hasattr 矩阵改能力矩阵；CQ 正确率需 expected answer 前置 |
| PHL-P0 预测账 | 预测缺失是根因 | 误差如实落账；无信号即停 | 首批三头（toolOutcome/selfPerf/missingInfo）单测先红 | 真工具链 | 所有工具入口 | `prediction_ledger` 作为 `agent_run_ledger` 扩展，不新建第五套 | 先比 `tool_call_journal`/`SelfModelEngine` | 预测账替代零散日志时旧路径退役；shadow 写删除判据/期限 |
| PHL-P1 决策门 | 决策点在执行前/`GateRunner` | 拒绝/升级有 reason | 决策表单测先红 | 真链路 A/B | 所有入口/渠道 | 复用 `GateRunner` | 与现有 `gates` 比 | 旧门控分支/开关同批退役；shadow 写删除判据/期限 |
| P2-A Workspace | 上下文散落是根因 | 冲突可见 | 投影先红 | 真对话 | 所有上下文源 | 复用 `context_pool` | 与现有 orchestrator 比 | 旧拼接路径同批退役 |
| MIE-P0 离线基准 | 推理缺口在未知/前提 | unresolved 带 reason；不幻觉 | 四算子测试先红 | 真 `proveGoal`/`explainGoal` | 所有推理入口（离线） | `inference_ledger` 与 `derivation_ledger` 同源，不新建第二套 | 与前向/反向/溯因比 | 离线不达标即停，不接生产；MIE-P1 shadow 另写删除判据/期限 |
| MIE-P1 shadow | 推理误差无消费是根因 | unresolved 如实报；不幻觉 | shadow 测试先红 | 真链路 A/B | 所有推理入口 | 复用 `inference_ledger` | 与 MIE-P0 比 | 通过后 2 周内删 shadow；未通过 2027-03-31 前删；回滚=归因 F1 下降/越权动作 |
| M2 掩码重建 | 合并丢细节是根因 | 重建失败如实报 | 重建测试先红 | 真 sleep/记忆库 | 所有合并路径 | 一套 reconstruction 指标 | 与现有合并准入比 | 旧合并策略冲突时退役 |
| M3 foresight 闭环 | 未验证 cue 污染索引是根因 | hit/miss 如实报；无验证标 unevidenced | 迁移/过滤先红 | 真 `memory_cues` | 所有 cue 写读入口 | 一套 `memory_cues` 扩展 | 与现有 `cueRowsForIndex` 比 | 旧“任何 kind 直进索引”路径退役 |
| M4 绝对强度 | 平均洗掉强度是根因 | 方差/样本数如实报 | 统计测试先红 | 真 sleep/记忆库 | 所有合并/衰减路径 | 一套 `_merge_stats` | 与现有 TemperatureEngine 比 | 旧平均策略冲突时退役 |
| M5 每源校准 | 源分不可比是根因 | 校准前后分组报 | 校准测试先红 | 真 `recall_quality` | 所有融合源 | 一套 calibrator | 与 M1 秩融合比 | 旧固定权重路径退役 |
| O2 实体坐标 | 标签级解析是根因 | 不因标签不同新建实体 | 映射测试先红 | 真双源/双租户 | 所有企业源 | 一套 `subject_key` | 与现有 aliases 比 | 旧第二套实体库退役 |
| O3 结果接地 | 无预测评测是根因 | 不把 adoption 当真值；unevidenced 单列 | 预测测试先红 | 真事实库时间切片 | 所有来源 | 一套 outcome 数据集 | 与 `feedback_prior` 比 | 旧评分路径冲突时退役 |
| O4 源条件化裁决 | 源 profile 未进裁决是根因 | policy_basis 写清 | 裁决测试先红 | 真 `conflict_judge` | 所有冲突入口 | 一套 `SourceProfile` | 与现有 assertion_count 决胜比 | 旧无源条件路径退役 |
| O5 离散码本 | 连续/符号两套是根因 | 码本稳定性如实报 | 离线实验先红 | 真 embedding | 单点试点 | 一套 codebook | 与 `pattern_crystallizer` 比 | 不稳定即退役 |

### 9.7 提交前自检（逐项回答，不得跳过）

> 1–6 为 `AGENTS.md` §5 原清单；7–11 为本文追加（账本消费、单源、红线、租户、R8）。

1. 有没有先跑红再转绿？红/绿输出原文拿到了吗？
2. 修复点在**根因/决策点**吗？撤销修复故障会复现吗？
3. 同根因的其他工具/推理入口全查了吗？
4. 真后端/真工具链/真 ontology live-verify 了吗？证据进提交说明了吗？
5. 共享文件 A/B 比对过吗？新增失败为零吗？
6. 净 LOC 与去向写了吗？只 `--only` 点名自己的文件了吗？
7. **预测/推理账被消费了吗**（决策/replay/RSI 至少一处），还是只写不读？
8. 有没有新增第二套账本/主循环/决策体系/推理引擎？
9. 中文、命名法、无第三方实名三条守住了吗？
10. 租户/敏感/高风险动作的边界守住吗？掩码/leave-one-out 是否零事实写（或仅 `simulation` 台账一行）？
11. **R8**：新旧冲突时是否敢推倒重构？旧实现/旧测试/死码/旧开关是否同批退役，还是留下长期双轨？

---

## 10. 复评与实施记录

### 10.1 复评口径

- **同快照**：外部项目以 2026-12-12 快照为准（README、模型卡、59 页论文）；复评先核对上游是否更新，旧读数不直接复用。
- **同基线**：本仓以实施批起点 commit 为准；每张卡附红→绿与 live-verify，复评逐卡核对。
- **不做总分对比**：本文不设“reference_ai vs Neurova 总分”；只复评可迁移度与缺口是否闭环。
- **证据格式**：外部事实标论文节号/图表号；本仓事实标 `file:line`；测试与 live-verify 贴命令与输出原文。
- **读数三档**：`已登记问题`/`本次复核仍存在`/`待实测证实`；不把第三档写成第一档。

### 10.2 实施记录

| 卡片 | 状态 | commit | 红灯证据 | 绿灯证据 | live-verify | 复评读数 |
|---|---|---|---|---|---|---|
| M1 共享召回坐标 | S1/S5/S6 已闭；S2 代码 + 配对黄金集 A/B 已过；**2026-12-14 默认切 on**（依据模拟 15 批/14 天人工拍板，真实观察仍 0；S7 已退役 bc2475d6c；显式 `NEUROVA_RECALL_FUSION_V2=off` 可回滚）；S4 窗口 + 日志读面已实现（3×100 错误率 + p95 50ms 绝对上限；配对延迟诊断随 S7 退役）；观察期门禁 + JSONL 台账注入 + replay runner 已落（3 批/≥14 天/指标下限，simulated 如实标注） | 5800d54e5 + 8e6a850ff + 031228066 + 31eb02d9b + ad71805a2 + bc2475d6c | 首红 `ModuleNotFoundError: neurova.agent.recall_coordinate`；链级红缺 `lastShadow`；S2 红 `on` 仍返回 legacy；S4 红缺 `_fusionWindow`；日志红：shadow/on 错误路径无 `[retrieval-shadow]`；配对基线红：`FusionWindow.recordPair` 缺失；默认 on 红默认仍 off | 3 passed（隔离）+ 7 passed（窗口）+ 11 passed（链级）+ 默认 on/回滚 off 12 passed | 47 passed（隔离+窗口+链级+chain 回归）；A/B 26=26；观察期门禁 4 passed + 台账注入 3 passed + replay 3 passed | shadow in-process live PASS；配对 A/B 30 条×3 次复跑 PASS；**模拟观察 3 批×30 查询/14 天 simulatedEligible（simulated=true，生产 eligible=false；真实配对 A/B，651584deb；台账 `recall_ab_observations.jsonl`）**；15 批/14 天台账 `recall_two_week_observations.jsonl`（simulatedEligible）；JSONL 台账 `recall_observations.jsonl`；replay runner 三逻辑日期；top5：`off`/`shadow` 0.7667/0.6494/trap 3，`on` 0.8000/0.6789/trap 3；top10：`on` hit@10 1.0000/MRR 0.7047；HTTP 多源融合 PASS；**默认 on live：env 未设跑真链 `source=recall_fusion_v2 ids=['a1','z1']`，日志 `[retrieval-shadow] on`** |
| O1 掩码补全/CQ 能力矩阵 | **掩码子集已落地** + **CQ expected/accuracy 管道已落**（生产 CQ-02 1.0/439、CQ-03 1.0/254 已 measured；生产 default CQ-01 1.0/2、CQ-05 1.0/14、CQ-10 1.0/3（knownAt）已 measured；kai CQ-01 无命中主体仍 unevidenced）；**CQ-01/02/03/05/10 自动 oracle** + **模拟生产域真值包**（CQ-01/02/03/04/05/06/08/10/12/13/14/15 同域跨 CQ 对拍，`simulated=true`，不写生产矩阵）；**enforce 档推导结论也标 derived**（CQ-06 根修）；默认关 | 36f099a80 + d770a6eec + 7ce19d348 + 48a37273c + 518551824 + ac130ba0b + 3f04dffbf + 3a4b50922 + 73273068f + 576c229de + 7270d3046 + 8bdda6921 + 4c3e7f388 + 49d7eeffe + c8a4fafaa + 7e855b8a0 + a8ee784b0 + e28aa8427 + e43dfe6c3 + d9613338c + 0955ebbc3 + 8ba2c4ac2 + 25d6accab + 341be4abc | 指标红 `ModuleNotFoundError`；排除红 `ImportError: FactExclusion`；闭包红缺 `derivedClosure`；keep_both 红 `auto_resolved != pending`；relay 兜底红 `satisfied False`；CQ 红 `KeyError: expected`；enforce 标注红 `derived=False`；模拟域红 `ModuleNotFoundError`；CQ-10 红 caseCount=5；CQ-12 红 output_predicate 未在册/值 0；CQ-04/08 红 caseCount=7；CQ-15 红 caseCount=9；CQ-14 红 caseCount=10；CQ-02 叙述行红 0.9887；CQ-03 自环红不 exact；读面键集红缺 accuracyBasis | 12 passed（掩码）+ CQ accuracy 14 passed + CQ matrix 9 passed + CQ auto 11 passed；前端 9+41 passed、`vue-tsc` 0 错；ontology 837/14；conflict 83 passed；derivation 9 passed；模拟域 2 passed | **live PASS**：掩码 exact 1.0/leak 0/missing 1.0/只读零写；**真生产库 CQ-02 caseCount=439/accuracy=1.0、CQ-03 caseCount=254/accuracy=1.0、accuracyBasis=predicate=is_a**，两行均 measured；生产 default CQ-01 caseCount=2/accuracy=1.0、CQ-05 caseCount=14/accuracy=1.0、CQ-10 caseCount=3/accuracy=1.0（accuracyBasis=knownAt）；kai CQ-01 无命中主体仍 unevidenced、CQ-05 caseCount=7/accuracy=1.0；**模拟域真库** caseCount=12/accuracy=1.0、auto 5 CQ 全 1.0、**模拟生产 25 行读面 CQ-01/10 也 measured 1.0** | 生产池 +1190/−51（O1 初版 +174/−8 + CQ 管道 +12/−7 + CQ-03 +104 + 读数面 +59/−4 + CQ-02 +88/−14 + CQ-05 +90/−1 + CQ-10 +50 + CQ-01 +80 + enforce 标注 +4/−3 + 模拟域 +406/−6 + CQ-02 叙述口径 +5 + CQ-03 真谓词/自环 +81/−5 + CQ-05 agent 作用域 +4 + 模拟生产读面 +33/−3） |
| PHL-P0 预测账 | 已落地：`prediction_ledger.py` 三头 + JSONL 配对账 + **真工具账本/真运行账本双回放**（只用此前历史；工具样本<3 回落全局并标 `:global`）+ admin 只读读面；挂 `_runJournaledCall` 执行前/后；**预测账默认关**（`NEUROVA_PHL_PREDICTIONS=1` 才落账），不改决策/门控/上下文；样本<3 一律 unevidenced | 886458332 + 696b2705f + a7bacd3ce + fd9b595f3 | 红 `ModuleNotFoundError: neurova.agent.prediction_ledger`；读面红 `ImportError: getPredictionReport`；回放红 `ImportError: replayJournalPredictions / replaySelfPerfHistory` | 14 + 读面 3 + 工具回放 4 + selfPerf 回放 4 + regression 26 + metacognition 8 passed | 真 HTTP 9691：工具账本 journalCount=181、sampleCount=178、**AUC=0.6663**、Brier=0.1268、ECE=0.0483、约 34 failure ≥30/类、fallbackSamples=17；运行账本 runCount=267、sampleCount=252、**selfPerf AUC=0.5593**、Brier=0.2494、ECE=0.1077（104 success/148 failure） | 生产池 +647/−5（prediction_ledger 490 + journal history/包装 44 + 预测读面 51/−1 + 回放读面 29 + selfPerf 读面 29 + journal 字段 3/−3） |
| PHL-P1 决策门 | 已落地（**2026-12-14 默认切 shadow**）：`prediction_gate.py` 最近工具历史成功率 ≤0.35 且置信 measured → `INTERRUPT_AND_CONTINUE`；无历史/样本<3/低置信走旧门控；`NEUROVA_PHL_GATES=off|shadow|on`，默认 shadow 只装配不拦，on 才允许拦截，off 完全退出；真装配点 `_buildGateRunner` 按模式加入。**2026-12-15 补 shadow 观察面**：shadow 也求值 missing/sideEffect/失败率门，`NEUROVA_PHL_DECISION_LEDGER=on` 时把 would_interrupt/actual interrupt 写既有 `ontology_decisions`（category=`phl_gate`，默认关），供 A/B 与 R8 观察期读取 | a7bacd3ce + 0e1ff3f05 + 4b0867746 + V6 增量 | 红 `ModuleNotFoundError: neurova.agent.prediction_gate`；默认 shadow 红默认仍 off；决策落账红缺 `decisionRecorder` | 8 passed（默认 shadow/on 拦截/高成功率/稀疏/shadow 不拦/无历史/装配 on 含门、off 不含）+ 门控回归 60 passed；V6 决策落账 4 passed | 真 `tool_call_journal` 210 行取 `computer_shell` 16 条：on → `interrupt_and_continue`，reason 预测成功率 0.11；**默认 shadow live：env 未设 `mode=shadow`、低成功率历史仍 bypass、`OpenAILoop._buildGateRunner()` 含 `phl_prediction`**；off 不含；**V6 live：真 journal 5 条 → shadow `would_interrupt` 落 `ontology_decisions`，REST 读回 `category=phl_gate`** | 生产池 +126/−2 + V6 增量 |
| P2-A Workspace | 已落地 v1：`workspace_state.py` 在 `context_pool` 上做只读投影（key/content/source/confidence/evidenceState/validAt/stability）；stable 段=evidenced 且 confidence≥0.5，provisional 与同键内容冲突单列；`GET /context/workspace` 按身份取已登记池；不写池、不改淘汰、不替编排取舍 | b1084e824 | 红 `ModuleNotFoundError: neurova.context.workspace_state`；端点红 `ImportError: get_workspace_state` | 6 passed（投影/只读/冲突/无键不误报/端点/无池空返回） | 真 uvicorn 9691 + admin 登录 + `POST /context/build` 后 `GET /context/workspace?agent_id=default` 200：entries=12、stable=0、provisional=12、readonly=true；首条 source=user_input、evidenceState=unevidenced | 生产池 +150/−0（workspace_state 115 + context 端点 35） |
| MIE-P0 离线基准 | 已落地：`masked_reasoning.py`（重要性优先掩码、deduce→abduce→analogize 补全、反事实必要前提归因、迭代到不动点）；复用 O1 指标与 `FactExclusion`，掩码按整批同时移除 + 派生闭包，只读零写；analogize 是可选注入缝，默认不猜 | 578117104 | 红 `ModuleNotFoundError: neurova.benchmark.masked_reasoning` | 6 passed（掩码顺序/规则路重建/双路全掩缺失/类比缝/必要前提/迭代停点）+ O1 回归 12 passed，合计 18 passed | 真 SQLite + 真 gate + 真前向链：掩 reach(A,C) → deduce 重建 exact 1.0/leak 0.0/readonly 7→7；同批掩 reach+q+s → exact 0.0/missing 1.0；反事实 q/r 均 necessary、无关 u 不判 | 生产池 +247/−0（masked_reasoning.py 247） |
| MIE-P1 shadow | 已落地：admin 手动只读读面 `POST /knowledge/ontology/masked-reasoning`（limit+ratio 采样、真实事实跑掩码补全、返回 metrics/readonly）；不接聊天主链、不改回答、不写事实 | 8fb820155 | 红 `ImportError: cannot import name 'MaskedReasoningRequest'` | 2 passed（admin 报告/非 admin 403） | 真 uvicorn 9691 + admin 登录 + HTTP POST 200：maskedCount=3、exact 0.0/missing 1.0/leak 0.0、readonly 1234→1234 written=false | 生产池 +32/−0（请求模型 + 只读端点） |
| M2 掩码重建 | 探针 + 合并审计 + 召回指标已落地：`reconstruction_probe.py`（token 抽取/recall/missing/leak/mergePreservesDetails）+ `sleep.merge_cluster` 审计行 + `recall_quality` 的 `reconstruction_state/recall`；**行为门已随 V7 落地**：`NEUROVA_MEMORY_MERGE_POLICY=semantic` 时整簇拒绝不可重建合并，默认 near_equivalent 不启用（避免死门） | 65a769af9 + V7 | 红 `ModuleNotFoundError: reconstruction_probe`；审计红 `KeyError: reconstruction_safe`；指标红缺 `reconstruction_state` | 8 passed（探针）+ 3 passed（召回指标）+ sleep 回归 47 passed；V7 门 3 passed + M4/API 13 passed | sleep 真合并内核审计读数；召回 A/B 指标 `unevidenced` 不冒充 0/1 | 生产池 +152 + V7 增量 |
| M3 foresight 闭环 | 最小闭环已落地：v11 迁移四列 + `deriveForesightCues`（未来时间+事件词）+ `(cue_kind <> 'foresight' OR 命中率>=0.6)` 双索引路径过滤 + `verifyForesight`/后续记忆正向命中检测；**miss 只走显式调用，不猜** | a29cf90e7 | 迁移/过滤红：未验证 foresight 进索引；验证红 `verification_state=unevidenced`；生产红缺 `deriveForesightCues` | 8 passed（foresight 门/生产/验证）+ cue 回归 34 passed/1 xfailed；全 memory_layer 714 passed/1 xfailed + 1 预存失败（`test_get_crystallized_returns_crystallized`，HEAD 同文件复现，零新增） | 真 `memory_cues`：未验证不进、hit 后进、miss 后退出；hypernym 永不筛 | 生产池 +200/−17（association_cues 135/−17 + manager_ingest 42 + manager_storage 23） |
| M4 绝对强度/不确定性 | 最小切片已落地：`MergeResult.merge_stats`（sourceTotal/accessCountSum/importanceSum/temperatureVar）+ `review_candidate`（方差≥400）+ 合并产物 `metadata._merge_stats/_merge_review`；**不改排序/归档**；GP 方差路线未接 | 12a5d8956 | 红 `MergeResult` 缺 `merge_stats` | 4 passed（统计/方差/review/metadata）+ sleep 回归 34 passed | 真 `SleepConsolidation.consolidate` 产物 metadata 读数（10/90 方差 1600、review True） | 生产池 +27 |
| M5 每源校准 | 校准器 + 生产读面：`source_calibration.py`（分桶拟合/apply/校准前后 ECE/未知源回落/`samplesFromFacts` 事实投影）；admin 只读 `GET /knowledge/outcome/source-calibration` 返回按源 ECE 与自动 shadow/on 建议；**不接融合层、不改各源分数**；样本≥100 且 ECE≤0.05 才建议 on；M1 每源残余未测 | 8523e9144 + fe181c46f + f09ba3ace + dbf4bc2b0 | 红 `ModuleNotFoundError: source_calibration`；投影红 `ImportError: samplesFromFacts`；端点红 `ImportError: getSourceCalibrationReport` | 8 passed（新增样本投影 + 原 7 用例）+ 端点 2 passed + O3 复核 1 passed | 真 `KnowledgeFactStore`+`recordAdoption`：crm rawEce 0.4→0、erp 0.1→1.0、未知源 0.75；模拟 200 条→on；真 HTTP 9691 当前库 sampleCount=0、missingLabelRate=1.0、decision=shadow（如实无反馈） | 生产池 +282（初版 159 + 自动决策 33 + 重排 22 + 事实投影 35 + 端点 33） |
| O2 共享实体坐标 | 已落地：`SourceEntityAdapter`（显式键/标签漂移/跨源同名）+ `subjectKeyByExternalKey`；**企业描述符 `subject.externalKey` 模板按 `sourceId:值` 透传 `subjectExternalKey`**；**`TKGModule.add_fact` 可选 `subjectExternalKey` 接缝**；**记忆 TKG 写面 `metadata.externalId` → `memory:<id>` 显式身份键**；不传键旧路径零漂移 | 7ca194ed4 + 68e1f06f3 + d720ed8ae + c4572fb79 | 红 `ModuleNotFoundError: source_entity_adapter`；企业键红 `external_key is None`；记忆键红 `metadata.externalId` 未落 external_key | 4 passed（适配器）+ 企业 ingest 7 passed + enterprise 325 passed + TKG 键 2 passed；memory_layer 720 passed/1 xfailed + 1 预存；TKG 端点 7 passed | 真库：同源同 ID 必合、标签漂移不新建、跨源同名共享、异名分建；企业 `{order_id}` → `erp_prod:42`；**HTTP 真后端 `POST /memory/tkg/facts` + metadata.externalId=m-42 → 真库 subject.external_key=memory:m-42**；记忆模拟：memory:m1 张三→张三丰 同键、crm:c1 张三跨源共享、m2 李四分建 | 生产池 +136（adapter 70 + knowledge_facts 42 + 企业键 11 + TKG 接缝 2 + 记忆写面接缝 11） |
| O3 结果接地 | 最小切片 + 校准/分组 + 复核队列 + 读面已落地：`fact_outcome.py`（三态标签/特征无泄漏/时间切分/AUC·AP/校准分桶·ECE/按 source 分组/低接地复核候选）+ `GET /knowledge/outcome/review-candidates`；`unevidenced` 单列报缺失率；**不写生产决策、不自动退休** | bc2279d00 + ce2879464 + 6ec088f4c + 49ea5a793 | 红 `ModuleNotFoundError: fact_outcome`；校准红 `ImportError: calibrationBins`；复核红 `ImportError: reviewCandidates` | 10 passed（指标/标签/切分/无泄漏/校准/分组/复核）+ 复核读面 1 passed | 真 `KnowledgeFactStore`：AUC 1.0/AP 1.0、ECE 0.2、校准 measured；reviewCandidates 返回 2 条 failure、success 不进；缺失率 0.25 | 生产池 +275（初版 132 + 校准/分组 78 + 复核 33 + 读面 32） |
| O4 源条件化裁决 | 已落地：`SourceProfile` + `selectSourcePolicy`（全成员带画像且信任差 ≥0.05 才自动；近平局 pending；无 profiles 旧路径不变）；**企业描述符显式 trust 时写 `_source_profile` 注记，裁决自动恢复画像**；`_qualifierKey` 忽略注记不拆冲突组；**缺 trust 时按同源采纳历史自动估，样本<5 不自动裁**；admin 只读 `GET /knowledge/outcome/source-trust` 暴露推断源信任 | 6617fc82a + cb7a6a004 + c8dd43187 + a48cc9346 | 红 `ModuleNotFoundError: source_profile`；自动恢复红无 `source_trust`；分组红 detect=0；企业注入红 `KeyError: _source_profile`；读面红 `ImportError: getSourceTrustReport` | 7 passed（O4，含自动信任/稀疏回退）+ 6 passed（企业 ingest）+ enterprise 325 passed；conflict 回归 82 passed + 1 预存顺序污染（HEAD 复现）；信任读面 2 passed | 真库：qualifier 0.2/0.9 → 自动 source_trust；企业 trust=0.8 → 落库；crm 5 failure/erp 5 success → 自动选 erp；各 2 条 → 回退 most_recent；**3 success/2 failure → crm trust 0.6/样本 5**；真 HTTP 9691 当前库 count=0（如实无历史） | 生产池 +239/−25（初版 +85/−3 + 生产接线 +42/−2 + 自动信任 +84/−20 + 信任读面 28） |
| O5 离散码本 | 已落地：确定性 k-means + `prototypeCandidates`（可选 `labelResolver` 缝、labelSource/labelCoverage）+ 审批桥 + JSONL 队列 + admin API + **Ontology Studio 审批面板**；**语义标签生成器**：现有 ontology/记忆主体（名+别名）→ 本地 `bge-small-zh-v1.5` ONNX → 码本；簇标签优先 jieba 文档频率共享关键词，无共享词回落类型 term label；通用类型强制 pending；**2026-12-14 人工批准 auto 2（上下文/演变）写入 ontology，其余 13 保持 pending** | ec94f9e20 + 19b4da8e5 + 16709e3a5 + 4a7edf868 + 9e25f6240 + dcd4b1648 + 0acab4cfd + 36ef448d4 + c453987e0 + 412ac206a | 红 `ModuleNotFoundError: discrete_codebook`；原型/入队红；面板红 2 failed；首次入队红 `FileNotFoundError`；标签生成红 `ModuleNotFoundError: label_codebook` | 8 passed（码本/原型）+ 审批桥 3 + 队列 5 + 队列 API 4；面板 3 + locale 41 + Studio 9 + 前端全量 3045；标签码本 3 passed | 真生产：251 主体 → 15 候选，auto=2/pending=13；首次入队 15；**批准后队列 上下文/演变=approved、approvedBy=admin；ontology_terms 出现 two concept terms（definition=codebook prototype）**；HTTP count=15；`vue-tsc` 0 错 | 生产池 +691/−10（初版 106 + 原型 36 + 自动晋升 12/−5 + 审批桥 46 + 队列 161 + 一条龙 19 + 队列父目录 1 + 标签码本 243/−5 + 原型 resolver 19/−5）；前端 +453/−3（不计生产池） |
| 卫生项：计数单源/前端 | 已落地：后端宣称数改名 `planned_tasks`、真实可执行数 `executable_tasks` 由注册表派生；模拟运行任务总数同步读 `planned_tasks`；前端套件卡改读 `executable_tasks`（不再读后端从不返回的 `tests_count`） | 4a2911df7 | 前端 `Expected "6 测试" / Received "...0 测试..."`；后端套件契约 `KeyError: tasks` | 前端 BenchmarkPage 24 passed；后端 benchmark API 10 passed | `GET /benchmark/suites`：reasoning-v1 planned_tasks=50、无 tasks 键、executable_tasks=6；前端渲染 6/4 测试 | 生产池 +6/−6（字段改名，净 0）；前端模板 1 行 |

---

### 10.3 2026-12-15 代码复核与升级任务卡

复核口径：HEAD `c9d73b335`，静态抽查 + 子代理逐文件审计；提交说明与文档状态不作为代码事实。
**修正结论：§10.2 的“P0 全闭/P2 全补”不成立**；当前是“P0 部分 + P1/P2 最小切片 + PHL/MIE shadow”。

实测缺口（证据）：

- **M1（P0）**：外层 `fuseRecallSources`/S1–S7 + 质量契约/八生产方已落（`570b642ef`：
  `QualityReading`/`qualityFromEvidence`/`quality_state`/`meetsMinQuality`）；仍缺
  `RecallCoordinate`/`scoreKind`/`calibratedScore` 与 `unified_retriever.py:157-160`
  的 raw score 排序（U1b）。
- **O1（P0）**：CQ oracle 只覆盖 5/25；前端 `listCqMatrix()` 不传 `with_accuracy`（`NeurUI/src/api/modules/ontology.ts:341-343`）；CQ 计算未传 tenant。
- **M2/M4/M5（P1/P2）**：M2 无合并阻断门；M4 `_merge_stats/_merge_review` 只写不读；M5 校准未接融合层。均为文档自述“最小切片/影子”。
- **PHL（P1）**：只落 3/6 头；门只读 toolOutcome；`loop_gates_spec` 声明时 PHL 门被 `loops/base.py:523-528` 绕过；journal 历史全局取数，无 scope/tenant 过滤。
- **MIE（P1）**：只有离线补全 + admin shadow 读面；无 `inference_ledger`、无 F1/矛盾检测，未接聊天主链。
- **O2–O5（P1/P2）**：O2 生产未走 `SourceEntityAdapter.resolve`；O3 无生产 AUC/ECE 读面；O4 仅 trust 生效；O5 approved 术语零引用、码本未接记忆检索。
- **D6**：可执行题数仍 `6/4/4/4/0`；M1 真实观察 0（15/15 行为 simulated）。

任务卡（按依赖顺序；每卡必须先红后绿 + live-verify）：

| 卡 | 优先级 | 范围 | 验收判据 | 主要落点 |
|---|---|---|---|---|
| **U1 M1-QC** | P0 | `QualityReading`/`qualityFromEvidence`/`RetrievalResult.quality_state`；链级 `unevidenced` 语义；八个生产方收口 | 全仓无旧 8 公式；`rg "qualityFromEvidence\|quality_state"` 有生产消费；`unevidenced` 不进排序分母；新增 `test_retrievalQualityFromEvidence.py` 八源用例；A/B 不退化 | `memory_retrieval_chain.py`、`retriever_adapters.py`、`annotation_retriever.py`、`graph_retriever_adapter.py`、`knowledge_retriever_adapter.py`、`tkg_retriever_adapter.py` |
| **U2 O1-CQ** | P0 | CQ 产品面默认 `with_accuracy`、tenant 透传、expected/oracle 覆盖扩展 | 前端 CQ 表不再恒 `unevidenced`；多租户读数隔离；新增 CQ 行有 expected 或明确 `unevidenced` 理由 | `NeurUI/src/api/modules/ontology.ts`、`knowledge_observability.py`、`cq_accuracy.py`、`cq_matrix.py` |
| **U3 PHL-GATE** | P1 | 修 `loop_gates_spec` 绕过；预测历史 scope/tenant 过滤；补 missingInfo/sideEffect 门或显式降级 | 声明式门链仍含 `phl_prediction`；跨 scope 历史不参与；shadow A/B 与 R8 观察期可执行 | `loops/base.py`、`prediction_gate.py`、`tool_call_journal.py` |
| **U4 O2-ENTITY** | P1 | 生产企业/记忆路径改走 `SourceEntityAdapter.resolve`；记忆实体/依赖图实体接 `subject_key` | 同键标签漂移、跨源同名不再分建/拒收；生产路径 grep 到 adapter 调用 | `enterprise/registry.py`、`memory/tkg.py`、`source_entity_adapter.py`、`dependency_graph.py` |
| **U5 M5/M4** | P2 | 每源校准接融合层；`_merge_stats/_merge_review` 接排序/复核/归档 | 校准有运行时消费；高方差不进自动归档；A/B 与回滚 | `source_calibration.py`、`memory_retrieval_chain.py`、`sleep.py` |
| **U6 MIE-LEDGER** | P2 | `inference_ledger` 落账、F1/矛盾指标、迭代/归因进主流程 | 账本可回放；F1≥0.5 可计算；只读零事实写 | `masked_reasoning.py`、`derivation_ledger.py`、`knowledge_observability.py` |
| **U7 DOC-HYGIENE** | P2 | 清理 §0.1/§11.7/附录 C 过期状态；统一“默认 on/shadow”文案 | 文档状态与代码逐条一致；`RetrievalResult(` 计数现场重算 | 本文件、`docs/specs/2026-11-05-ontology-cq.md` |
| **U8 EVAL-DATA** | P1 | D6 题集扩到每类 ≥20 或 held-out ≥100；补 M1 真实观察数据 | suite 可执行题数达标；真实观察非 simulated；PHL/O1 结论可外推 | `suite_eval.py`、`benchmark/suites/`、`tests/manual/` |

### 10.4 任务卡进度（2026-12-15，main 已推双远端）

- **U1a 已完成（570b642ef）**：`QualityReading`/`qualityFromEvidence`/`quality_state`；
  八生产方改走 `get_quality_reading`；链级 `meetsMinQuality`/`qualityRankKey`；
  `unevidenced` 不按 0 分淘汰。
- **U1b 已完成（7c1ac325b）**：`RecallCoordinate` 契约（`calibrateRows`/
  `recallCoordinates`）；Unified `_dedup_rank` 跨 kind 只比校准分；fusion metadata
  带 coordinates。**残留已补（7ac84eff7）**：坐标 recency 从行
  `recency/last_accessed_at/updated_at/created_at` 读取，scope 从行
  `scope/metadata.scope/metadata.chat_scope/chat_scope` 读取（列表按冒号
  拼接；无源时仍如实空，不猜值）。
- **U2a 已完成（532169468）**：前端 `listCqMatrix()` 默认 `with_accuracy=true`。
- **U2b 完成（259f685cd + dc7c9e2fa + 9a8cb452f）**：CQ 全链 tenant 透传 +
  `transitiveClosure` 租户 SQL + HTTP 从登录身份取租户；20 个非生产 CQ 用
  `cq_simulated_sources` 造模拟数据源，25/25 exact（24 independent、
  CQ-07 roundtrip），`simulatedCqMatrixRows` 给出 25 行 simulated measured。
  **生产已 25/25 有域内 gold**；模拟不改写生产矩阵。6f38fc0e2 新增
  admin `GET /knowledge/ontology/cq-matrix/simulated`（临时库 25 行全
  simulated measured，用完即删）。
- **U3a 已完成（4a97a61a6）**：`loop_gates_spec` 声明时 PHL 门不再被绕过。
- **U3b 部分完成**：4611b00df 工具历史按当前请求用户 scopePrefix 过滤；
  589f990a1 missingInfo 门（`file_read` 空参 → on 拦截、shadow 放行）并接
  OpenAI/Anthropic 四条 gateContext；3cfca227a 补 sideEffect 预测头
  （只读 capability.readOnly/writeScopes，未知工具 unevidenced）；
  4d2616903 侧 effect 门按 `advanced.phl_side_effect_policy` 的
  denyWriteScopes/requireApprovalTools 拦截，空策略旧行为不变。
  **agent/tenant 维度历史过滤已由 V2 补齐**（71e7a68bb：journal 增
  agent_id/tenant_id 列，begin/run 写入，recentEntries 按 agent/tenant 过滤，
  PredictionGate 装配带入当前 agent/租户）。
- **U4 完成**：76da79bc5 企业 ingest 走 `SourceEntityAdapter.resolve` +
  `AdmissionRequest.subjectKey`；c4e9b5954 记忆 TKG 同批接入。同外键标签漂移
  不再整行拒收。依赖图实体仍无 subject 坐标概念，未接。
- **U8 完成（7979403f8）**：reasoning 23 / coding 22 / memory 22 / creative 22，
  multimodal 保持 0/wired=false（无可执行执行器，不伪造）。
- **U5 完成（468edaef0 + c5755b711）**：M5 源权重接三处融合（默认 on，
  measured<20/unevidenced 保持 1.0，0.25..2.0 收口，off 回滚）；
  M4 高方差合并进持久化复核队列，pending 不归档/不再合并，
  `GET/POST /sleep/{agent_id}/merge-reviews` 可读可裁决。
- **U6 完成（d64265a7e）**：`inference_ledger` v65 + P/R/F1 + 矛盾计数；
  三条推理路径进 admin 端点；默认只读不写账，显式 `record_ledger=true` 才写。
  无自动标注源时 F1 如实 `unevidenced`；**replay 已补（7e93c0398：
  `replayCounterfact` + admin 回放端点，报 stable/drift）；RSI 消费仍无**。
- **U7 完成**：本文件 §0.1/§3.2/§10.3/§10.4/§11.1/§11.7 与附录 C 计数已回填。
- **U3b 收口（4d2616903）**：sideEffect 门按 `advanced.phl_side_effect_policy`
  的 `denyWriteScopes`/`requireApprovalTools` 拦截；空策略旧行为不变。
- **按保守口径收口（不是代码可独闭，待新数据/模型再开）**：
  - U2b 的 20/25 CQ **已有模拟数据源（25/25 exact）**，但生产库仍无域内 gold；
    生产矩阵已报 25/25 measured，其余 `unevidenced`。模拟值不回写生产。
  - U4 的依赖图 entities 是 schema/intention 节点，不是知识主体；不新增
    subject_key 第二套坐标，待实体模型拍板。
  - U8 的 multimodal 无可执行执行器，保持 wired=false，不造题/不造分。

### 10.5 2026-12-15 二次复核：未完成项与任务卡

复核口径：当前 HEAD 代码 + 本文件 §3/§4/§5/§6 + 现场 grep/单测；已完成的 U1–U8
不再列。下表只收仍缺的**行为/消费/验证**，不把“数据没给”写成代码待办。

| 卡 | 优先级 | 现状/缺口 | 验收判据 | 主要落点 | 前置/边界 |
|---|---|---|---|---|---|
| **V1 CQ-GOLD** | P1 | **生产 25/25 全部 measured**（CQ-01..25 均有独立/可审计 oracle；模拟域 25/25 仍保留） | 生产矩阵新增 measured 行必须附可审计 expected/数据来源；不得用模拟值回写 | `cq_accuracy.py`、`cq_matrix.py`、域数据 | 已闭合，无余项 |
| **V2 PHL-SCOPE2** | P1 | **已闭合（71e7a68bb）**：journal 增 `agent_id/tenant_id` 并传入 begin/run；`recentEntries` 按 agent/tenant 过滤；PredictionGate 装配带入当前 agent fingerprint + 租户；空圈域保持旧行为 | 跨租户/agent 历史不参与预测；journal schema/写入/过滤三处同契约 | `tool_call_journal.py`、`prediction_gate.py`、journal 写入方 | 已闭合 |
| **V3 M1-OBS** | P1 | **已闭合（模拟观察 651584deb + S3 金丝雀 de9725e6c + 自动停机 b332155be）**：真实配对 A/B 在 3 个逻辑日期（2026-11-30/12-07/12-14，跨度 14 天）各跑 30 查询，写 `data/benchmark/recall_ab_observations.jsonl`（`simulated=true`、`queryCount=30`、`simulatedEligible=true`；生产 `eligible=false` 防冒充）；S2 scopes 按租户/agent 映射；S3 `recall_canary` 按 agent 数/高风险工具/跨租户/opt-in 评低/中/高；**S3 自动停机**：按 (tenant,agent) 300 窗口，≥30 样本成功率 < 基线−5% 或越权即写入持久化停机表，`fusionMode` 不再提升已停机作用域；移除 opt-in/显式 scopes 仍即时回滚 | 模拟观测 3 批×30 查询/14 天且指标不下限；按租户/agent 灰度/自动回滚；真实生产观察未声明（simulated 如实标注） | `recall_observation*`、`recall_canary.py`、`recall_coordinate.py`、配置源 | 已闭合；真实流量留作后续 |
| **V4 EVAL-HELDOUT** | P1 | 四套各扩到 31 题（reasoning/coding/memory/creative）；multimodal-v1 为 31 图像 OCR + 10 音频音名 + 10 语音 ASR + 12 VQA = **63 题**，执行器可用时计入 `heldoutCoverage`：ratio 0.8 得五套 25+25+25+25+50=**150** heldout（每类 ≥20，`targetMet=true`；无多模态执行器环境保持四套 100） | held-out 集与开发集切分；四套（+可用多模态）可重复跑；multimodal 有执行器才计 | `suite_eval.py`、`benchmark/suites/` | 已闭合；多模态 63 题可用 |
| **V5 PHL-HEADS2** | P2 | **已闭合（fdf058248 补数据源）**：七头齐（toolOutcome/selfPerf/missingInfo/sideEffect/failure/intent/cost）；failure 用同工具 error_class 众数；intent 读取当前轮 `turn user input` 做确定性动作意图规则分类（read/write/execute/communicate/other），无输入仍如实 `unevidenced`；cost 用同工具历史耗时算慢调用（≥10s）Beta 概率，样本<3 如实 `unevidenced` | 两头有确定性读数或如实 `unevidenced`；无数据不硬上 | `prediction_ledger.py`、`gates` | 已闭合；intent/cost 均有结构化运行时源 |
| **V6 PHL-P3/P4** | P3 | DecisionPolicy 决策落账、SurpriseRouter 数据面、预测账 Replay、P4 学习诊断、RSI fitness、门反事实读数（真账本 `failureLift=0.4958`）均已落；**数据面补全（fdf058248）**：outcome 记 `actualIntent/elapsedMs`，SurpriseRouter 的 cost（慢调用方向错位）与 intent head（预测类 vs actualIntent 错配）现可 measured，仅缺观测时如实 `unevidenced` | 预测误差能路由更新；关掉 predictor/gate 有反事实差异；P4 仅在 P0–P3 有信号后 | `agent/prediction_ledger.py`、`agent/learned_trace_predictor.py`、`rsi/integration_manager.py`、`decision_ledger` | 已闭合；intent/cost 数据面已接地 |
| **V7 M2-GATE** | P2 | `NEUROVA_MEMORY_MERGE_POLICY=semantic` 时启用 reconstruction 门：补不回细节整簇拒绝合并；默认 near_equivalent 策略不受影响 | 语义合并策略启用时，不可重建细节不得自动丢弃；当前近等价/子串准入下门不空转 | `sleep.py`、`reconstruction_probe.py` | 策略默认 near_equivalent；semantic 为显式选择 |
| **V8 M3-MISS** | P2 | **已闭合（1a8312d77）**：foresight 到期未验证自动记 miss（14 天），索引门驱逐陈旧 cue，记忆不删；入库路径自动调用 | 后续回合/结果有 miss 自动路径；命中率只升不降的缺陷关闭 | `manager_ingest.py`、`association_cues.py` | 已闭合 |
| **V9 M4-GP** | P2 | 高方差复核队列已消费；排序已按温度方差降序；GP `returnVar` 未选（走 ensemble 路线，不双轨） | 选定路线后消费不确定性；高方差仍只复核不自动归档 | `cognitive_optimizer.py`、`gp_surrogate.py`、`sleep.py` | 路线已拍定 (a)；GP 衰减方差无训练目标 |
| **V10 O3-PROD** | P2 | **已闭合（09d86c93f）**：O3 生产只读 AUC/AP/ECE + 按源读面，admin 端点 | 生产只读 AUC/ECE 读面；source 特征进模型；低接地进复核 | `fact_outcome.py`、`knowledge_observability.py` | 已闭合 |
| **V11 O4-PROFILE** | P2 | **已闭合（04101c22f）**：O4 近平局按 conflictKind 消费 latency/granularity，未登记粒度仍 manual；缺字段不自动裁决、trust 限幅 | 冲突类型×源 profile 选策略；缺字段不自动裁决；trust 限幅 | `source_profile.py`、`conflict_judge.py`、企业 descriptor | 已闭合 |
| **V12 O5-CONSUME** | P2 | **已闭合（4b2e0c048 + 1b7f07c87）**：approve 按 `memberKeys` 绑定簇内主体到新 term（回执 `boundSubjects/bindErrors`），`approvedPrototypeUsage` 与 admin 端点给出四类引用计数；码本→候选→队列一条命令；码本仍不进记忆检索（非本卡验收项） | 批准原型至少绑定一类消费（主体/关系/规则）；码本或标签有生产读方 | `prototype_queue.py`、`label_codebook.py`、`discrete_codebook.py` | 已闭合 |
| **V13 WS-CONSUME** | P2 | **已闭合（06f78badd + dbfa9e752）**：`stableWorkspaceLines` 把稳定段注入上下文装配（已注入哈希去重）；冲突结果按会话幂等落 JSONL 台账（只存 key/哈希/来源，不存原文），`GET /context/workspace/conflicts` 可读；不做自动取舍 | 上下文编排读 stable/provisional；冲突写冲突账本 | `workspace_state.py`、`workspace_conflicts.py`、`context` 编排 | 已闭合 |
| **V14 MIE-P2** | P2 | **已闭合（7e93c0398）**：`InferenceLedger.replayCounterfact` 按当前事实回放反事实报告，报 stable/drifted/skipped 与漂移原因；admin `POST /ontology/inference-ledger/replay` 可读并可选标注算 P/R/F1；只读不追加；聊天主链明确不接（离线 shadow） | 账本可回放；有标注时 F1 可算；主链只读接线或明确不接 | `inference_ledger.py`、`masked_reasoning.py`、`knowledge_observability.py` | 已闭合 |
| **V15 O2-DEPGRAPH** | P2 | **已实现（8e110456f + 回填 d65f2646f）**：映射模型为“显式引用、不自动建主体”——`EntityNode.subject_key` + migration v2 列/索引；不同 key 同名归一/覆盖被拒；`bindSubjectKey`/`entitiesBySubjectKey` + NEURON API 写读面；**历史回填** `backfillGraphSubjectKeys` 按既有主体 canonical_label/aliases 做唯一匹配（歧义/无匹配/冲突计数，不新建主体、支持 dryRun）；真实生产知识库副本 20 主体回填验证通过 | 先定实体-知识主体映射，再迁移+消费方 | `dependency_graph.py`、`neuron.py`、`source_entity_adapter.py` | 已闭合；历史实体可显式回填 |
| **V16 MM-EXEC** | P2 | **已实现（39bde24be + b4669b5c8 + 8e8f355f2 + 3add1fc4a + 9d60f2cfb + 8691cdf74）**：`multimodal_eval` 含图像 OCR（31 道 PNG+RapidOCR）、音频音名（10 道纯音 WAV+FFT）、语音 ASR（10 道 SAPI5 TTS WAV+Whisper en）、图像语义 VQA（12 题：2 文字编号 OCR 直答 + 10 图形计数；**OCR 优先，OCR 空/不适用才经 `LLMRouter` 自适应选视觉候选（不预配/不钉死模型，失败冷却换下一候选）+ `MultiModelLLMClient` image_url 兜底**）；按四切片可用性懒注册 `multimodal-v1`（当前环境 63 题）；无引擎/非 Windows/off 保持 `wired=false`/simulated | 有执行器才注册题；分数可复现；无执行器保持 0 | `multimodal_eval.py`、`multimodal_vqa.py`、`suite_eval.py`、`benchmark.py` | 已闭合；OCR/音名/语音 51/51、VQA 12/12；VQA 视觉兜底由 LLMRouter 自适应路由，有外部 token 成本 |

**2026-12-15 无人值守批进度**：
- V2 完成（71e7a68bb）：journal 增 agent_id/tenant_id；begin/run 写入；
  `recentEntries` 按 agent/tenant 过滤；PredictionGate 装配带入当前
  agent fingerprint + 租户；空圈域保持旧行为。
- V5 完成（dcaee37c3 + c2ecd099e）：failure 头（error_class 众数，稀疏
  unevidenced）已落；intent 头纳入 `beginToolPrediction` 并固定如实
  `unevidenced`（`probability=None`、`reason=no_structured_intent_source`），
  不从文本/工具名猜概率，不接门控。
- V10 完成（09d86c93f）：O3 生产只读 AUC/AP/ECE + 按源读面，admin 端点。
- V11 完成（04101c22f）：O4 近平局按 conflictKind 消费 latency/granularity，
  未登记粒度仍 manual。
- V8 完成（1a8312d77）：foresight 到期未验证自动记 miss（14 天），索引门
  驱逐陈旧 cue，记忆不删；入库路径自动调用。
- V13 完成（06f78badd + dbfa9e752）：`stableWorkspaceLines` 把稳定段注入
  上下文装配（已注入哈希去重），同键异内容冲突数进 tooling；本轮补
  `workspace_conflicts.py`：冲突检测结果按会话幂等落 JSONL 台账（只存 key/
  内容哈希/来源，不存原文），`GET /context/workspace/conflicts` 可读；
  不改池/淘汰/取舍。
- V3 完成（90aff6558 + 448660d4e + 651584deb + de9725e6c）：S2 增
  `NEUROVA_RECALL_FUSION_V2_SCOPES` 租户/agent 映射
  （tenant/tenant:agent/*:agent/*，非法回落全局），链级/并行/阴影三处按上下文
  圈域取模式；门禁加固（448660d4e）：台账含 simulated 记录即阻断 `eligible`
  并在 `basis` 点名；**模拟观察闭合（651584deb）**：门禁补每批 ≥30 查询
  （`MIN_QUERIES_PER_BATCH=30`、台账 `queryCount` 必填），新增
  `simulatedEligible` 仅表示模拟观察通过；真实配对 A/B 按逻辑日期
  2026-11-30/12-07/12-14 各跑 30 查询写
  `data/benchmark/recall_ab_observations.jsonl`（`simulated=true`、
  `simulatedEligible=true`、`eligible=false`），`on` 三批均
  hit5=0.8000/MRR=0.6789/trapDelta=0；**S3 金丝雀闭合（de9725e6c）**：
  `recall_canary.py` 按真实属主索引 agent 数/工具账本高风险工具/跨租户/
  opt-in 评低/中/高，低风险+opt-in 在 `NEUROVA_RECALL_FUSION_V2_CANARY=on`
  下从全局 off/shadow 提升为 on；显式 scopes 优先、移除 opt-in 即回滚。
  真实生产观察未声明，留作真实流量后续。
- V12 完成（4b2e0c048 + 1b7f07c87）：批准候选把 `termId` 回写队列；
  `approvedPrototypeUsage` 与 admin `GET /ontology/prototype-usage` 给出
  主体类型/谓词事实/客体事实/规则头四类引用计数；admin
  `POST /ontology/label-codebook/run` 把标签码本→候选→队列接成一条命令；
  **approve 现在按 `memberKeys` 把簇内主体绑定到新 term**，回执报
  `boundSubjects/bindErrors`，引用面随之非零。码本仍不进记忆检索（非本卡验收项）。
- V9 完成（31e51a391）：M4 路线拍定 (a) 温度方差；`getMergeReviewQueue`
  按 `merge_stats.temperatureVar` 降序排序，方差高的合并产物先复核；
  仍只复核不自动归档。GP `returnVar` 不接衰减方差（无训练目标，避免双轨）。
- V7 完成（bd5e8511a）：新增显式合并策略 `NEUROVA_MEMORY_MERGE_POLICY`
  （默认 `near_equivalent`，可选 `semantic`）。semantic 下准入放宽为余弦，
  但 `merge_cluster` 先跑 `mergePreservesDetails`：补不回被丢弃细节整簇
  拒绝合并（`blocked=True`，原记忆原样保留），审计行记
  `blocked_reconstruction`；默认策略行为不变。
- V14 完成（7e93c0398）：`InferenceLedger.replayCounterfact` 按当前事实重算
  反事实报告的必要前提，报 stable/drifted/skipped 与漂移原因；
  admin `POST /ontology/inference-ledger/replay` 可回放并可选按 goal
  提交人工标注算 P/R/F1。只读、不追加报告；聊天主链明确不接（离线 shadow）。
- V6 完成（67cddf83c + 443e26f58 + 299059de7 + 05c35811d + 58e0ba6d5）：shadow 也真实求值 missing/sideEffect/失败率门，
  `NEUROVA_PHL_DECISION_LEDGER=on` 时把 would_interrupt/actual interrupt
  写既有 `ontology_decisions`（category=`phl_gate`，默认关）；预测账 Replay
  已有；SurpriseRouter 数据面已落（`surpriseProfile` 把结算账分到
  tool/intent，其余四类如实 `unevidenced`，挂在既有预测报告读面）。
  RSI fitness 与 Learned Trace Predictor 仍未落。**P4 诊断已补（299059de7）**：
  `learnedTraceReport` 用 sklearn 逻辑回归在时间切分上比 predictor/Beta
  基线 AUC/Brier，挂进既有 journal replay 读面；只读不接门控，sklearn
  缺席/样本<12 如实 unevidenced。**RSI fitness 已补（05c35811d）**：
  `phlFitnessReadout` 用真工具账本回放算 0.5*successRate+0.5*(1-brier)，
  并入 RSI tool_memory 信号（无直读 performance_score 时作为 performance_score）。
  **门反事实读数已补（58e0ba6d5）**：`gateCounterfactualReport` 按真工具账本
  回放 ceiling=0.35 的拦截决策，生产 316 条样本中 wouldInterrupt=27、
  interruptedFailureRate=0.6667 vs baseline 0.1709、failureLift=0.4958；
  intent/cost 类别仍如实 unevidenced。
- V4 完成（33f311d0a + f303d08cc）：四套任务库各扩到 31 题（新增 35 题）；
  `splitSuiteTasks` ratio 0.8（上限抬到 0.9）得每套 heldout 25 / dev 6；
  `heldoutCoverage` 实测四套合计 heldout=100、perClassMin=20、totalMin=100，
  `perClassOk/totalOk/targetMet=true`，两次切分任务序列一致；multimodal 仍 0。
- V1 部分完成（8b9149c68 + 4cf6ef220 + 08f80540c + a6a60bd05 + bf19a2b4a + 2323e9de4 + a107175f1 + f0f75321d + 699c6950a + 7ab64eae3 + 06d74ca87）：第一批 5 条独立 oracle：
  CQ-06（推导标注 vs 推导账边）、CQ-07（Turtle facts 段 rdflib 解析 vs DB）、
  CQ-08（血缘视图断言跳 vs assertions/activities 原表）、
  CQ-09（upper-lite 父链 vs 设计票面）、CQ-24（四格式导出边集 vs DB）；
  第二批 5 条：CQ-13（orders 状态机人工规范）、CQ-16（决策因果链独立 BFS）、
  CQ-17（判例检索人工查询 gold）、CQ-20（blocking vs 暴力基线）、
  CQ-25（跨账行数一致性）；第三批 1 条：CQ-22（SPARQL 投影结果 vs 同谓词
  SQL active 行集）；第四批 1 条：CQ-15（动作前置独立 SQL 判定 vs
  evaluatePrecondition）；第五批 1 条：CQ-19（社区分区独立参考实现 vs
  `_labelPropagation`）；第六批 1 条：CQ-12（数值函数 vs SQL 求和，
  导入 `plotly/datasets` 的 `2014_world_gdp_with_codes.csv`（MIT）前 10 国
  GDP 事实并登记 `gdp_sum_fn`；导入前备份见
  `~/.zcode/tmp/neurova_knowledge_before_open_data_20261216.db`）。生产 default 十四条均 1.0；
  生产 measured 5/25→19/25。第七批 1 条：CQ-18（chunk 策略独立切片 vs
  `dispatchChunk`；导入 Gutenberg 1342 公有领域节选为 `document_sample`）。
  生产 measured 5/25→20/25。第八批 1 条：CQ-23（企业源 CSV 行按描述符
  独立映射 vs 摄取事实；公开 GDP CSV 经 EnterpriseIngestor 导入 default）。
  生产 measured 5/25→21/25。第九批 1 条：CQ-11（shape pattern/in 约束独立
  判定 vs `evaluateForRequest`；登记 `gdp_numeric` pattern shape）。生产
  measured 5/25→22/25。第十批 1 条：CQ-14（推演 diff 独立期望 vs
  `runSimulation(recordLedger=False)`；固定副本标签 bug，隔离 probe agent）。
  生产 measured 5/25→23/25。第十一批 2 条：CQ-04（未知关系候选队列不变量；
  经 graph_bridge 导入真实 `has_code` 候选）、CQ-21（隔离副本 is_a 链增量
  递归闭包 vs 独立期望）。生产 measured 5/25→**25/25**，V1 全部 CQ 均有
  生产 oracle；虚拟 fixture-only 读面与判据已无消费者，按 R7 退役。
- V15 完成（8e110456f + d65f2646f）：`dependency_graph` 增 `EntityNode.subject_key` 与
  migration v2 列/索引；映射模型为显式引用不自动建主体；不同 key 同名归一/
  覆盖被拒；`bindSubjectKey`/`entitiesBySubjectKey` 与 NEURON API
  create/list 过滤接通；**历史回填（d65f2646f）**：
  `backfillGraphSubjectKeys` 按既有主体 canonical_label/aliases 唯一匹配，
  歧义/无匹配/冲突计数，不新建主体、支持 dryRun；真实生产知识库副本 20 主体
  回填验证通过。
- V16 完成（39bde24be + b4669b5c8 + 8e8f355f2 + 3add1fc4a + 9d60f2cfb + 8691cdf74）：
  `multimodal_eval` 含图像 OCR（31 道 PNG+RapidOCR）、音频音名（10 道纯音
  WAV+FFT）、语音 ASR（10 道 SAPI5 TTS WAV+Whisper en）、图像语义 VQA
  （12 题，OCR 优先 + `LLMRouter.select_model_for_request(IMAGE_UNDERSTANDING)`
  选视觉模型 `MultiModelLLMClient.chat` image_url 兜底）；按四切片可用性
  懒注册 `multimodal-v1`（当前环境 63 题）；实测 OCR+音名+语音 51/51、
  VQA 12/12（2 文字题本地 OCR 零 LLM，10 图形题视觉模型兜底，28.1s）；
  V4 heldoutCoverage → 五套 heldout = 25+25+25+25+50 = **150**（每类 ≥20，
  targetMet=true）。
- 残留 1 完成（b332155be）：V3 S3 自动停机——按 (tenant,agent) 300 滚动窗口，
  ≥30 样本成功率 < 基线−5% 或越权即写持久化停机表，`fusionMode` 不再提升
  已停机作用域；on 成功/异常分支回报窗口。
- 残留 2 完成（fdf058248）：V5/V6 数据面——intent 读取当前轮 turn user input
  做确定性规则分类，outcome 记 actualIntent；cost 由同工具账本耗时算慢调用
  （≥10s）Beta 概率，outcome 记 elapsedMs；SurpriseRouter 的 cost/intentHead
  类别可 measured；无输入/样本不足仍如实 unevidenced。
- V1–V3/V15/V16 及此前 V4–V14 均已收口（实现闭合或按用户指示模拟观察）；
  四类非任务卡残留已处理；图像语义 VQA 已按用户指引用 LLMRouter 自适应选多模态视觉模型接通（9d60f2cfb + 570890485），不预配/不钉死视觉模型。

**剩余卡阻断面与拍板影响（2026-12-15）**：

| 卡 | 阻断点 | 选项 A（做） | 选项 B（不做/等） | 推荐 |
|---|---|---|---|---|
| V1 CQ-GOLD | 生产 2/25 无域内 gold；CQ-06/07/08/09/11/12/13/14/15/16/17/18/19/20/22/23/24/25 已补 measured | 人工/业务导出继续补 expected；影响 `cq_accuracy` 域数据与生产读数，不可逆成本是标注工时 | 保持 25 条 measured + 模拟域 25 条回归 | A 分批继续 |
| V3 M1-OBS | **已闭合**：模拟观测（3 批×30 查询/14 天真实配对 A/B，simulated=true；651584deb）+ S3 风险分级/opt-in/窗口自动停机与持久化回滚（de9725e6c + b332155be）；生产 eligible 仍不对 simulated 放行 | 若补真实生产观察：等真实流量积累，零额外代码 | 若放宽 S3：调基线/阈值/opt-in；当前低风险+opt-in 才提升 | 已闭合，真实流量后续 |
| V15 O2-DEPGRAPH | **已闭合（8e110456f + d65f2646f）**：`subject_key` 显式映射列/迁移/冲突保护 + API 写读面 + 历史实体唯一匹配回填工具（dryRun、不新建主体） | — | — | 已实现 |
| V16 MM-EXEC | **已闭合（39bde24be + b4669b5c8 + 8e8f355f2 + 3add1fc4a + 9d60f2cfb + 8691cdf74 + 570890485）**：OCR 31 + 音名 10 + 语音 ASR 10 + VQA 12（OCR 优先，视觉模型兜底）= 63 题懒注册；VQA 12/12；无引擎/off 保持 0/simulated | 若换视觉模型：配 LLMRouter 候选即可 | 不造分 | 已实现四切片 |

---

## 11. 评审回修台账（2026-12-12）

> 子代理严格评审（六维：事实核验/合并完整性/内部一致性/教义合规/可执行性/过度声明）后，原文被判“不可作为完整 P0 依据”。本节把每条 P0/P1/P2 的回修固定下来；**评审未闭环前不进入编码**。

### 11.1 P0 阻断项

| 编号 | 评审问题 | 回修 | 落点 | 状态 |
|---|---|---|---|---|
| P0-1 | D-11 分层写错（“内层已免疫/只控链级”） | 改为三层描述：内层默认 legacy、D-11 开才 RRF；D-11 同时控 `mem_core.py:632` 与链级 `:547`；分“D-11 开/关”两种故障形态 | §0、§3.1(b)(c)、§7.2 | 已修 |
| P0-2 | `qualityFromEvidence` 返回三态破坏 float 契约；复评指出 `quality_state` 缺默认值/迁移设计 | 改为 `QualityReading{score,state}` + `RetrievalResult.quality_state`（默认 `measured`、`to_dict` 输出）；`quality` 仍 float；45 处构造器 + 206 处 quality 引用列入开工清单 | §3.2 | **已落（570b642ef）：`QualityReading`/`qualityFromEvidence`/`quality_state` + 链级 unevidenced 语义；RecallCoordinate/Unified raw 排序另见 §10.3 U1b** |
| P0-3 | M1 只修 Unified；复评发现除四适配器外还有 Annotation/Graph/Knowledge/TKG 四个生产方 | 八个生产方全部收口 `qualityFromEvidence`；旧 8 套公式（`retriever_adapters.py:84/176/279/345` + `annotation_retriever.py:44` + `graph_retriever_adapter.py:83` + `knowledge_retriever_adapter.py:667` + `tkg_retriever_adapter.py:125`）同批退役；Annotation 的 1.0/0.0 保留但带 `basis.source="annotation"` | §3.1(d)、§3.2、§9.6 | **已落（570b642ef）：八生产方改走 `get_quality_reading`，旧 8 套公式删除；Annotation 1.0/0.0 保留并带 basis.source** |
| P0-4 | `proveGoal` 签名/返回写错；`proveGoalWithFacts` 不存在；复评指出 `FactExclusion` 不能只是命名 | 改 keyword-only 签名与 `{proved,goal,steps,missing}`；新增 `FactExclusion` frozen 参数，SQL 下沉到 `backward_chaining._loadProvenFacts:114-139` 与 `abduction._factsFor:26-47`；不走 SQL 重写代理 | §6.4、§6.5 | 已补（复评第二轮） |
| P0-5 | `runSimulation` 被写成“零生产写/可任意删事实” | 改为“零事实写 + `ontology_simulations` 台账一行”；leave-one-out 改用 `FactExclusion`，不能靠 simulation | §6.5、§9.5、§9.7 | 已修 |
| P0-6 | 全局 P0 与 PHL/MIE-P0 混用 | 加编号规则、旧号映射、轨道依赖表；PHL/MIE 不占全局 P0 | §0.1、§7.2.1 | 已修 |
| P0-7 | R8 要求退役条件/期限，M1/PHL 没写；复评发现 PHL 只有相对期限 | M1 legacy、PHL shadow 写死“连续 3 批/2 周 + 指标判据 + 最晚批次”；PHL 补绝对期限：通过后 2 周内删 shadow，未通过 2027-01-31 前删，回滚条件写死 | §3.2、§5.5、§7.2.1 | 已补（复评第二轮） |
| P0-8 | O1 的 CQ 正确率没有 expected answer；复评指出把 `unevidenced` 塞进 `status` 会混掉计划态/探针态/正确率 | `status` 不动；新增 `expected` + `accuracy/accuracy_state`；改 specs/前端；未补齐只放行掩码子集 | §4.2、§0.1、§9.2 | 已补（复评第二轮） |
| P0-9 | PHL 六头数据源过度声明 | 每头标“现有件/需适配/无数据”；首批改为 toolOutcome+selfPerf+missingInfo；intent/failure/sideEffect 不进 P0 | §5.3、§5.5、§7.3 | 已修 |

### 11.2 P1 应修项

| 编号 | 评审问题 | 回修 | 状态 |
|---|---|---|---|
| P1-1 | M1 缺停止线/成本；复评指出成本仍是事后报告 | 加 recall@10/MRR delta ≥ −0.01、30 条查询；**成本预算**：30–100 查询、单次 CPU <30s、总 <1 CPU·h、生产池 LOC +150/−80（预估，开工前复测），超预算即停 | 已补（第三轮） |
| P1-2 | RRF 分值/通道描述不准 | 改 `Σ w/(60+rank)` 典型 0.006–0.012；TEMPORAL 标 `occurred_at` 倒序、非相关性序 | 已修 |
| P1-3 | M2 落点 `:372` 是定义不是调用 | 改 `sleep.py:583-584`（`consolidate` 调 `merge_cluster`） | 已修 |
| P1-4 | M3 不是“零消费者”，缺 schema/迁移；复评指出 `cue_kind='foresight' AND ...` 会误删 hypernym/situation | 标 `cueRowsForIndex` 消费任何 kind；迁移 `predicted_for/verified_at/hit_count/miss_count`；索引过滤改 `(cue_kind <> 'foresight' OR verified_hit_rate >= τ)`；红灯覆盖“其他 kind 照进” | 已补（复评第二轮） |
| P1-5 | O3 未处理 `unevidenced` | 只对 success/failure 建模，`unevidenced` 单列/排除，报缺失率与选择偏差 | 已修 |
| P1-6 | `docs/specs` 引文 `:153` 空行 | 改 `:147` + `:161` | 已修 |
| P1-7 | ADR 0016 不是三态出处；复评指出引用行 `:46` 仍含 ADR 注释 | 删 ADR 误引；三态闭集改引 `knowledge_facts.py:47`（`EVIDENCE_STATES`）与 `:50`（`ADOPTION_OUTCOMES`）；`:46` 注释标记为待修代码注释，不作事实源 | 已补（第三轮） |
| P1-8 | D4 推荐与决策表冲突；复评指出“低置信→clarify”与“低风险探索 act”仍是同一状态两动作 | 决策表与推荐统一为：高失败+高置信→plan/stop；高失败+低置信→clarify/plan；低失败+低置信+低风险→act（探索）并记账；低失败+低置信+高风险→clarify；低失败+高置信→act；无数据→旧门控 | 已补（复评第二轮） |
| P1-9 | 旧编号悬空 | 加 §7.2.1 旧号映射（P0-1a/P0-2/P1-1/P1-2） | 已修 |
| P1-10 | `fuseRecallSources` 与两条旧融合路径未收口；复评指出 M1“可条件开工”与“未定不编码”矛盾 | **已拍板 A（2026-12-13）**：`fuseRecallSources` 取代链级 `fuseRetrievalResults`，内层 `_rrf_fusion` 保留为被调实现；稳定性方案见 §3.2.1；M1 可条件开工（待编码放行） | **已拍板 A** |
| P1-11 | `prediction_ledger`/`inference_ledger` 算第几套账；“现有四套”不成立；schema 键与现表不符 | 限定“本设计相关账本”；`prediction_rows(run_id,...,agent_id,tenant_id,scope,...)`、`inference_rows(derived_fact_id,premise_fact_id,rule_id,...,agent_id,tenant_id,scope,...)`，键对齐 `knowledge_derivation_edges`；不用不存在的 `derivation_id`；schema/migration 前置，未建表只能离线 JSONL | 已补（第三轮） |
| P1-12 | 每卡清单漏 M3/M4/M5/O4/O5 | 补齐 5 行 R1–R8 落点 | 已修 |
| P1-13 | PHL P0“三个头”未点名 | 点名 toolOutcome+selfPerf+missingInfo，并给测试文件（拟定） | 已修 |
| P1-14 | M1 旧测试/调用方未点名；复评指出 `get_quality_score` 命令未带 `def`、逐文件清单仍缺 | 命令改 `def get_quality_score`（9 行=8 生产方+1 协议）；45 处 `RetrievalResult(` 按生产/测试文件列计数；206 处标明粗筛并给生产 top 文件；45 处+精确过滤后的 quality 消费方逐文件列入同批改/退役清单 | 已补（第三轮） |
| P1-15 | D6 用现有 suite 样本不足 | 标明仅 6/4/4/4/0 题；先补到每类 ≥20 或新建 held-out ≥100 条 | 已修 |
| P1-16 | M4 把 GP 与衰减点估计混为一谈 | 标明 `predict_memory_decay` 是 Ebbinghaus+ensemble、未接 GP；不确定性先走 ensemble 方差或新增 GP 模型 | 已修 |
| P1-17 | MIE 伪代码缺租户/作用域 | 伪代码显式传 `tenantId/agentId`；非 default 断言 | 已修 |

### 11.3 P2 建议项

| 编号 | 评审问题 | 回修 | 状态 |
|---|---|---|---|
| P2-1 | 多处行号小错 | `models.py:62-83`、`knowledge_facts.py:58-75`、`abduction.py:50-172`、`injector.py:768`、`self_model.py:148`、`retriever_adapters.py:84-109` | 已修 |
| P2-2 | `pattern_miner` 域错位 | 改为 `evolution/pattern_miner.py` 挖工具调用序列，不是记忆序列 | 已修 |
| P2-3 | 第三方基准实名 | 改为“该论文的 74 任务基准” | 已修 |
| P2-4 | “四类算子”表有 5 行 | 改“四类算子 + 闭包子项” | 已修 |
| P2-5 | D7 阈值写法不一 | 统一 `AUC ≤0.55`，样本 ≥30/类 | 已修 |
| P2-6 | INDEX 过度声明“打穿” | 改“代码级推断，待 M1 实测证实或否证” | 已修 |
| P2-7 | `proveGoal`/`explainGoal` 返回结构漏字段；复评指出 §6.2 仍漏 `goal` | 补 `goal`、`satisfied` 等；§6.2 已改为 `proved/goal/steps/missing` | 已补（复评第二轮） |
| P2-8 | `runSimulation.removed` 语义误用 | 注明是推导撤销，不是任意事实移除 | 已修 |
| P2-9 | M1 fixture 的 0.05 不具代表性 | 改真实 `_rrf_fusion` 的 0.006–0.012；D-11 off/on 两套 | 已修 |
| P2-10 | “掩 50”歧义 | 改为“掩掉‘50 万’这个值” | 已修 |
| P2-11 | 三态词汇四处混用；复评指出 CQ 仍归 `status` | 加“三态词汇统一”段：unevidenced 不是失败/0；质量 `quality_state`、CQ `accuracy_state`（status 不动）、adoption 单列、foresight 验证状态，不得互相折算 | 已补（复评第二轮） |

### 11.4 复评第二轮新增项（2026-12-13）

| 编号 | 复评发现 | 回修 | 状态 |
|---|---|---|---|
| R2-1 | P0-3 漏 Annotation/Graph/Knowledge/TKG 四个生产方 | 补为 8 个生产方；Annotation 的 1.0/0.0 带 `basis.source="annotation"`；已实测 45 处 `RetrievalResult(`、206 处 quality 引用 | 已补 |
| R2-2 | P0-7 PHL 只有相对期限 | PHL shadow 通过后 2 周内删；未通过 2027-01-31 前删；回滚条件写死 | 已补 |
| R2-3 | P0-8 把 `unevidenced` 塞进 CQ `status` | `status` 不动；新增 `expected` + `accuracy/accuracy_state` | 已补 |
| R2-4 | P1-4 M3 过滤条件误删 hypernym/situation | 改 `(cue_kind <> 'foresight' OR verified_hit_rate >= τ)`；`hit_count/miss_count`；红灯覆盖其他 kind | 已补 |
| R2-5 | P1-8 D4 仍同一状态两动作 | 决策表/推荐统一：低失败+低置信+低风险→act（探索）并记账；低置信+高风险→clarify/plan | 已补 |
| R2-6 | P1-10 融合路径未定 | **已由 2026-12-13 A 拍板取代**：`fuseRecallSources` 取代链级 `fuseRetrievalResults`；稳定性见 §3.2.1 | **已拍板 A** |
| R2-7 | P1-11 “现有四套账本”不成立 | 限定“本设计相关账本”；prediction 作 `agent_run_ledger.prediction_rows`、inference 作 `derivation_ledger.inference_rows` 扩展；schema/migration 前置；未建表只能离线 | 已补 |
| R2-8 | P2-7 §6.2 仍漏 `goal` | 改 `proved/goal/steps/missing` | 已补 |
| R2-9 | P2-13 `1e28` 注释行指错 | 公式 `:2055`；注释 `:1339-1340` | 已补 |
| R2-10 | P2-11 CQ 归到 `status` | 改 `accuracy_state`（status 不动） | 已补 |
| R2-11 | §9.6 缺 MIE-P1 行 | 补 MIE-P1 R1–R8 行与实施表 | 已补 |
| R2-12 | `FactExclusion` 大小写不一且只是命名 | 统一 PascalCase；定义 frozen 参数；SQL 下沉 `_loadProvenFacts:114-139`、`_factsFor:26-47` | 已补 |
| R2-13 | 旧 P1-2 悬空 | 本批不做；若做：复用 M2 在折叠视图测 `reconstruction_fidelity` | 已补 |
| R2-14 | INDEX 仍写“四算子”旧口径 | 改四类算子 + 闭包子项；M3 改半空槽 | 已补 |
| R2-15 | P1-7 三态引用未落地 | 引 `knowledge_facts.py:47/:50`；`:46` 注释标记待修 | 已补（第三轮） |
| R2-16 | §7.2 实施顺序漏 PHL-P0/MIE-P0 | 加“PHL-P0 与 M1 并行；MIE-P0 与 O1 并行” | 已补 |

### 11.5 复评第三轮新增项（2026-12-13）

| 编号 | 复评发现 | 回修 | 状态 |
|---|---|---|---|
| R3-1 | Knowledge 公式/行号写错；TKG 行号只到 def | Knowledge 改 `max(0.6×count+0.4×relevance, 0.75×relevance)`，`:667-705`；TKG 改 `:125-147`（公式 `:147`） | 已补 |
| R3-2 | P1-7 引用行 `:46` 仍含 ADR 0016 注释 | 改引 `knowledge_facts.py:47/:50`；`:46` 注释标“待修代码注释，不作事实源” | 已补 |
| R3-3 | `inference_rows` 用了不存在的 `derivation_id`，两表缺租户/作用域 | 改 `derived_fact_id`/`premise_fact_id`（对齐 `knowledge_derivation_edges`）；两表补 `agent_id/tenant_id/scope` | 已补 |
| R3-4 | P1-14 `grep get_quality_score` 未带 `def`，逐文件清单仍缺 | 命令改 `def get_quality_score`（9=8+1）；45 处构造器按生产/测试文件列计数；206 处标粗筛并给生产 top 文件 | 已补 |
| R3-5 | §6.4 `proveGoal`/`explainGoal` 签名漏 `exclusion` | 两算子签名加 `exclusion: FactExclusion = None` | 已补 |
| R3-6 | MIE-P1 shadow 无绝对期限 | 通过后 2 周内删；未通过 2027-03-31 前删；回滚=归因 F1 下降/越权 | 已补 |
| R3-7 | P1-1 成本仍是事后报告 | 加预算：30–100 查询、单次 CPU <30s、总 <1 CPU·h、生产池 LOC +150/−80，超支即停 | 已补 |
| R3-8 | `FactExclusion` 默认值未写 | `excludeFactIds=frozenset()`；`exclusion=None` 即旧行为 | 已补 |
| P1-10 | 融合路径（原待拍板） | **已拍板 A（2026-12-13）**：`fuseRecallSources` 取代链级 `fuseRetrievalResults`；稳定性 S1–S8 见 §3.2.1；S1 切片已实施并提交（5800d54e5） | **已拍板 A；S1 已实施** |

### 11.6 复评第四轮新增项（2026-12-13，稳定性）

| 编号 | 复评发现 | 回修 | 状态 |
|---|---|---|---|
| R4-1 | S1 shadow 复用同一批 `RecalledMemory`，旧 `score`/`last_trace` 被原地改写 | shadow 复制候选与 score 快照、独立 trace/cache、不跑改写分数的 reranker；红灯断言 shadow 前后旧结果/旧 trace 逐字段相等 | 已补 |
| R4-2 | P1-10 状态文案旧口径（L47/L855/L879/L885） | 统一为“A 已拍板（2026-12-13）”；P1-10 闭环；M1 可条件开工（待编码放行） | 已补 |
| R4-3 | “S1 shadow → 红→绿”顺序违反 R3 | 改“先红 → 最小 `fuseRecallSources`（先供 shadow）→ 绿 → S1 shadow → A/B” | 已补 |
| R4-4 | S2 tenant/agent 灰度与“只改 env 回滚”矛盾 | 首版只做进程级 env；per-tenant/agent 需新增配置源，未建前不宣称；`off` 回内层 `_rrf_fusion`/legacy | 已补 |
| R4-5 | S4/S5 回退不可观测；S5 会污染 legacy `quality_state` | `fusion_fallback` 落 `prediction_rows`/轻量日志；S5 保留 legacy `measured`，另记 `fusion_state=fallback_unevidenced` | 已补 |
| R4-6 | S7/S8 退役顺序冲突 | S8 删除是 S7 前置；S7 grep 含 shim 调用方；CI 零调用测试；续期只允许一次带审批 | 已补 |
| R4-7 | P1-14 逐文件清单未补，却写“全闭” | 改“计数闭、逐文件清单为 M1 开工门”；§11.7 不再写 P1/P2 全闭 | 已补 |
| R4-8 | S1 切换门“有解释”主观、“3 批”未定义 | 加分歧 rubric + reviewer 签核；每批=N≥30 查询评测轮次 | 已补 |
| R4-9 | S3 “低风险租户”未定义 | 首版不启用；启用需租户风险分级 + 最小 30 查询 | 已补 |
| R4-10 | S4 错误率缺分母/窗口 | 分母=总请求数，滚动 100 请求，连续 3 窗口；空/`unevidenced` 走 S5 | 已补 |
| R4-11 | S5/S6 不在推荐路径 | 写明 S5/S6 是常开观测，不是可选；S3/S8 可选 | 已补 |
| R4-12 | §11 写“P0/P1/P2 全闭”过度声明 | 改“P0 全闭；P1 计数闭、逐文件清单为开工门；P2 全补；S1–S8 有条件闭” | 已补 |

### 11.7 复评与放行规则

- **复评维度**：同六维（事实核验/合并完整性/内部一致性/教义合规/可执行性/过度声明）。
- **放行规则**：P0 未闭环 → 不进入编码；P1 有未决 → 先补文档/决策，不编码；P2 可延后但不得留错误事实。
- **已知未闭环**：P1-10、P1-14（附录 C 逐文件清单）与 S1 shadow 副本/快照红灯均已闭环；S7 已硬退役、默认已切 on；当前真实未闭环见 §10.3/§10.4 任务卡（M1 坐标/raw 排序、O1 20/25、PHL scope/MIE 账本等）。
- **实施态（2026-12-15，P1-10=A）**：P0 部分（M1 质量契约/八生产方/RecallCoordinate 已补；O1 生产 25/25 有 gold、模拟域 25/25 exact）；P1/P2 为最小切片，未全量；详见 §10.3 复核与任务卡；**S1/S5/S6 已闭**（S1 含 in-process live-verify + HTTP 多源融合实测）；**S2 代码已实现且配对黄金集 A/B 已跑通**（`off / shadow / on`，30 条×3 次复跑；`off==shadow` 三次不变，`on` hit5 0.8000、MRR 0.6789、trap 3；默认已切 on（模拟 15 批/14 天人工拍板；真实观察仍 0；S7 已退役））；**S4 窗口已实现**（3×100 错误率 >1% + p95 >50ms 绝对上限 + 连续错误阈值 3；配对延迟基线随 S7 退役（旧融合已删））；S7 已退役（bc2475d6c）。**M1/O1/M2/M3/M4/M5/O2/O3 已提交并推双远端（5800d54e5…8523e9144 + fe181c46f + f09ba3ace）**；**O1 掩码子集已落地**（含模拟生产域真值包 12 CQ）（`FactExclusion` 只读排除 + `proveGoal`/`explainGoal` 下沉 + 真库掩码基准：derivable exact 1.0、unrecoverable missing 1.0、leak 探针为真、只读 6→6、reliability 1.0；CQ `expected`/`accuracy` 管道已落（生产 CQ-02 1.0/439、CQ-03 1.0/254、CQ-05 kai 1.0/7 measured；生产 default CQ-01 1.0/2（`high_risk_order` 手工风险策略 + `agent_dependent_component` 真实架构事实：PostChatPipeline part_of Neurova + depends_on Agent）、CQ-05 1.0/14、CQ-10 1.0/3（knownAt）已 measured；kai CQ-01 无命中主体仍 unevidenced））；M2 掩码重建探针 + 合并审计 + 召回指标已落地（8+3+47 passed；行为门因现行准入已是近等价/子串而不设，避免死门）；**M3 foresight 最小闭环已落地**（迁移/生产/索引门/验证，8+34 passed）；**O2 实体坐标已落地**（SourceEntityAdapter + 企业键 + 记忆 TKG metadata.externalId→memory:<id>，7 passed）；**O3 结果接地最小切片+校准/分组+复核队列已落地**（fact_outcome，10 passed）；**M4 合并统计/复核读数已落地**（4+34 passed）；**M5 每源校准影子诊断+只读读面已落地**（`samplesFromFacts` + admin 端点，10 passed）；**O4 源条件化裁决已落地**（自动信任 + admin 源信任读面，9 passed）；**O5 离散码本+候选队列+本地 embedding 语义标签生成+前端审批面板已落地**（真库 251 主体→15 候选，auto 2 已批准；后端 31 + 前端 3045 passed）；**PHL-P0 预测账已落地**（三头/JSONL/真账本回放 + admin 读面，默认关；真工具账本 AUC 0.6663（约 34 failure ≥30/类）、selfPerf 真账本 AUC 0.5593→P1 已落地默认 shadow）；**MIE-P0 掩码推理控制层 + P1 admin shadow 读面已落地**（真库掩码补全/反事实归因，只读零写）；**P2-A WorkspaceState v1 已落地**（池上只读稳定投影 + `/context/workspace`）；计数卫生已收口（planned/executable 分离、前端不再读 `tests_count`）。

---

## 附录 C · M1 开工清单（45/206 逐文件，2026-12-13）

> 口径：`RetrievalResult(` 构造器计数随测试增长；2026-12-15 现场为 58 处（生产 30 / 测试 28）。`quality/quality_level` 的 206 处仍是**粗筛**，含 UI/RSI 的非检索 `quality` 字段；改检索面时只动与 `RetrievalResult` 相关的部分。

**58 处 `RetrievalResult(`（生产 30 / 测试 28，2026-12-15 现场）**

```text
9  neurova/agent/memory_retrieval_chain.py
5  neurova/agent/crystallized_experience_manager.py
4  neurova/agent/retriever_adapters.py
3  neurova/agent/annotation_retriever.py
2  neurova/benchmark/multihop_eval.py
2  neurova/agent/tkg_retriever_adapter.py
2  neurova/agent/knowledge_retriever_adapter.py
2  neurova/agent/graph_retriever_adapter.py
3  tests/unit/agent/test_memory_retrieval_chain.py
3  tests/integration/test_main_system_loop.py
1  tests/unit/knowledge/test_feedback_lineage.py
1  tests/unit/agent/test_retrieval_progress.py
1  tests/unit/agent/test_retrievalContextAgentDomain.py
1  tests/unit/agent/test_retrievalCacheIsolation.py
1  tests/unit/agent/test_pipeline_adaptive_rag.py
1  tests/unit/agent/test_memory_retrieval_bugfix.py
1  tests/unit/agent/test_crystallized_experience_manager.py
1  tests/unit/agent/test_batchCR_debtFixes.py
1  tests/manual/liveLlmThreeTurnProbe.py
1  tests/integration/test_crystallized_experience_integration.py
```

**206 处 `quality/quality_level`（粗筛；按文件计数）**

```text
30 neurova/agent/memory_retrieval_chain.py
16 tests/unit/agent/test_memory_retrieval_chain.py
16 NeurUI/src/pages/ReflectionPage.vue
13 neurova/agent/chat_retrieval.py
11 tests/unit/agent/test_memory_retrieval_bugfix.py
8  neurova/agent/retriever_adapters.py
7  tests/unit/evolution/rsi/test_experience_quality_metrics.py
6  tests/unit/knowledge/ontology/test_ontologyQuality.py
6  NeurUI/src/components/__tests__/SubAgentPanel.test.ts
5  tests/unit/agent/test_knowledge_retriever_adapter.py
5  tests/unit/agent/test_knowledgeQualityGate.py
4  tests/unit/agent/test_context_bugs_pipeline.py
4  NeurUI/src/components/chat/SubAgentPanel.vue
3  tests/unit/skills/test_visibility_wave_h2.py
3  tests/unit/skills/test_ekb_operator_disposition.py
3  tests/unit/quality/test_conversation_outcomes.py
3  neurova/agent/tkg_retriever_adapter.py
3  neurova/agent/knowledge_retriever_adapter.py
3  neurova/agent/annotation_retriever.py
3  NeurUI/src/pages/RsiGovernancePage.vue
2  tests/unit/skills/test_skill_view_key_domain.py
2  tests/unit/quality/test_qualityTenantSegment.py
2  tests/unit/knowledge/ontology/test_qualityGate.py
2  tests/unit/evolution/test_p2_items.py
2  tests/unit/evolution/rsi/test_experience_quality_promotion.py
2  tests/unit/channels/test_channelTakeoverEvent.py
2  tests/unit/agent/test_tkg_retriever.py
2  neurova/post_chat_session.py
2  neurova/evolution/rsi/orchestrator.py
2  neurova/benchmark/multihop_eval.py
2  neurova/agent/graph_retriever_adapter.py
2  NeurUI/src/pages/KnowledgeEvalPage.vue
1  tests/unit/test_experience_quality_gate.py
1  tests/unit/test_ci_parity_guard.py
1  tests/unit/knowledge/test_feedback_lineage.py
1  tests/unit/evolution/test_skill_consolidator.py
1  tests/unit/evolution/experience/test_objective_tickets.py
1  tests/unit/api/test_quality_api.py
1  tests/unit/api/test_opt09_lifecycle_boundaries.py
1  tests/unit/agent/test_retrieval_progress.py
1  tests/unit/agent/test_retrievalContextAgentDomain.py
1  tests/unit/agent/test_retrievalCacheIsolation.py
1  tests/unit/agent/test_pipeline_adaptive_rag.py
1  tests/unit/agent/test_batchCR_debtFixes.py
1  tests/unit/agent/test_annotation_retriever.py
1  tests/manual/requestUserIdBoundary_batch9.py
1  tests/fixtures/experience_quality_corpus_low_signal.json
1  tests/fixtures/experience_quality_corpus.json
1  neurova/evolution/skill_consolidator.py
1  neurova/evolution/rsi/metrics.py
1  neurova/evolution/rsi/integration_manager.py
1  neurova/evolution/rsi/deployment_controller.py
1  neurova/context/orchestrator_tools.py
1  neurova/channels/manager.py
1  neurova/api/endpoints/quality.py
1  neurova/api/endpoints/knowledge_ontology_reasoning.py
1  neurova/api/endpoints/knowledge_ontology_read.py
1  neurova/api/endpoints/__init__.py
1  neurova/api/app_lifecycle.py
1  neurova/agent/chat_knowledge.py
1  NeurUI/src/api/modules/growth.ts
1  NeurUI/src/api/modules/__tests__/growth-http-contract.test.ts
```

**核心检索精确子集（M1 必改；UI/RSI 的 `quality` 字段不属此列）**

```text
30 neurova/agent/memory_retrieval_chain.py
13 neurova/agent/chat_retrieval.py
8  neurova/agent/retriever_adapters.py
3  neurova/agent/tkg_retriever_adapter.py
3  neurova/agent/knowledge_retriever_adapter.py
3  neurova/agent/annotation_retriever.py
2  neurova/benchmark/multihop_eval.py
16 tests/unit/agent/test_memory_retrieval_chain.py
11 tests/unit/agent/test_memory_retrieval_bugfix.py
5  tests/unit/agent/test_knowledge_retriever_adapter.py
5  tests/unit/agent/test_knowledgeQualityGate.py
4  tests/unit/agent/test_context_bugs_pipeline.py
1  tests/unit/agent/test_retrieval_progress.py
1  tests/unit/agent/test_retrievalContextAgentDomain.py
1  tests/unit/agent/test_retrievalCacheIsolation.py
1  tests/unit/agent/test_pipeline_adaptive_rag.py
1  tests/unit/agent/test_batchCR_debtFixes.py
1  tests/unit/agent/test_annotation_retriever.py
1  tests/unit/knowledge/test_feedback_lineage.py
```

**开工门**：45 处构造器/核心精确子集已列；S1 纯函数红→绿（3 passed）；链级 shadow 接线红→绿（3 passed）+ 回归 35 passed + A/B 26=26；**in-process live-verify PASS**（真 seeded manager + 真 engine 回放：legacy==shadow、`lastShadow` 15 candidates、legacy top **2e42**）；**配对黄金集 A/B PASS**（30 条×3 次复跑：top5 `off`/`shadow` 0.7667/0.6494/trap 3、`on` 0.8000/0.6789/trap 3；top10 `on` hit@10 1.0000/MRR 0.7047/条件 trap 4=off 4；meanTopOverlap 0.9810；1/30 高分歧已分类=有益（期望 9→4））；HTTP 多源融合 PASS（真 uvicorn 9688 + 记忆/知识导入 + `/api/v1/chat` 200；日志 `[retrieval-shadow] ... routes=['UnifiedRetriever','MoERetriever','KnowledgeRetriever','FallbackRetriever']`，source=recall_fusion_v2）；“3 批/2 周”时间维度未到，不翻默认；下一步 S7 退役 / 翻默认拍板。

## 附录 A · 外部事实与出处

| 事实 | 出处 |
|---|---|
| 五模态、单编码器、每模态 tokenizer | 论文 §A.4；README “Model” 段 |
| 113.1k 小时、526 研究、38.1k 受试者 | 论文 §A.4 “Pretraining data” |
| 75% 掩码、4 层解码器、VQ 码 + MSE | 论文 §A.4 “Objective / Architecture” |
| token = patch + 时间 + MNI 位置 + 传感器类型 + 设备嵌入 | 论文 §A.4 “Tokenizers” |
| fMRI 每脑区 rank-64 投影 + 共享投影 + 每脑区输出头 | 论文 §A.4 “Tokenizers” |
| 三个冻结编码器（文本/音频/图像），20 Hz | 论文 §A.4；README 输入表 |
| 四次根/平方根配比、loss 按设备占比 | 论文 §A.4 “Pretraining data” |
| 74 任务 / 132 任务-设备对 / 60 模型 | 论文摘要与 Figure 1 |
| 五设备总分第一、73% 前三 | 论文摘要与 §3 |
| 规模律 R² 0.95–0.996；验证损失预测下游 | 论文 §3.2、Figure 4a/4b |
| 预训练 +10.4；刺激 +1.6；联合 +1.0 | 论文 §B.2 |
| 95/132 全排除、37 只留 test/val | 论文 §A.4 “Pretraining data” |
| 混杂对照、ICC ≥0.75、Lite 选择 | 论文 §A.1.2、§A.1.3 |
| 适配阶梯（全量/LoRA/attentive/linear） | 论文 §3.1、Figure 3d |
| 代码 MIT、权重 CC BY-NC 4.0、研究用途 | README “License”；模型卡 “Intended Use / Limitations” |

## 附录 B · 本仓核验命令（复评可重放）

```bash
# 套件宣称题数 vs 可执行题数
grep -n '"tasks":' neurova/api/endpoints/benchmark.py
grep -n 'def _reasoningBank\|def _codingBank\|def _memoryBank\|def _creativeBank\|registerSuiteTasks' neurova/benchmark/suite_eval.py

# 前端字段漂移
grep -rn 'tests_count' NeurUI/src

# RRF 默认与 D-11
grep -n 'FUSION_ENV\|fusionEnabled' neurova/agent/retrieval_fusion.py
grep -n 'fusionEnabled\|选择质量最高的结果' neurova/agent/memory_retrieval_chain.py
grep -n 'D-11' neurova/knowledge/defaultOffFlags.py

# 记忆外层混排
grep -n 'def _dedup_rank\|def _node_to_dict' neurova/cognitive_layers/memory_layer/unified_retriever.py
grep -n 'def get_quality_score' neurova/agent/retriever_adapters.py

# 巩固/折叠现状
grep -n 'def _mergeAdmission\|def merge_cluster\|def consolidate\|def run_sleep_cycle' neurova/cognitive_layers/memory_layer/sleep.py
sed -n '1,80p' tests/manual/context_fold_integrity_90.py

# 源加权调度
grep -n 'def allocateSourceCandidates' neurova/evolution/rsi/source_scheduler.py

# 本体推理件
grep -n 'def explainGoal' neurova/knowledge/ontology/abduction.py
grep -n 'def proveGoal' neurova/knowledge/ontology/backward_chaining.py
grep -n 'def runSimulation' neurova/knowledge/ontology/simulation.py
grep -n 'def _probe\|def _probeSimulation' neurova/knowledge/ontology/cq_matrix.py

# 事实坐标/采纳结果
grep -n 'adoption_outcome\|assertion_count\|evidence_state' neurova/knowledge/foundation/knowledge_facts.py | head
```
