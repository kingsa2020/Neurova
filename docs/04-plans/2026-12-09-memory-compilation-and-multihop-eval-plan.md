# 记忆编译与多跳检索评测实施计划（2026-12-09）

> **状态**：D0/M1/M2/M3/M4 已实施（2026-12-09；M4 由难语料读数触发）；M5-lite 受控试点与 M5.2 消费面闭合已实施（2026-12-10），开关对比无可测排名增益（建议保持 off），M5 全量未立项
> **对象**：记忆写入侧的"反思质检"、记忆读侧的常驻答案合成、多跳检索的可复现评测
> **依据**：外部研究背景（arXiv:2605.15156，仅作背景，**不可作事实源**）＋ 2026-12-09 本仓工作树现场核验
> **纪律**：`AGENTS.md` §1 修复教义、§2 协作红线、§4 测试纪律、§5 提交纪律；每卡先红后绿、A/B 零新增、live-verify 自证
> **锚点**：行号为 2026-12-09 工作树读数；符号名是锚，开工前用 §9 复算命令复核

---

## 0. 结论与范围

**一句话**：本计划不引入"把记忆塞进模型权重"的存储层。它只做三件已有链路上的
"编译质量"改进，并用一套多跳评测把改进量出来：

1. **写入编译（M1）**：蒸馏出的记忆候选必须"脱离对话仍可独立理解"，并把主体
   实体写进正文——补 `distiller.py` 只抽事实、不保证自包含的缺口。
2. **评测编译（M2）**：给已有的两条多跳路径（知识侧 `GraphFactWalker`、记忆侧
   `_adaptive_second_retrieval`）补跨条目题、hard negative 与冻结重放读数——
   现有 `rag_dataset_gen.py` 明确不生成跨条目题。
3. **读时编译（M3）**：常驻答案从"证据清单"升级为"带证据的成品答案"——
   `standing_answers.py` 首版正文是确定性拼接，LLM 合成是它自己标注的后续卡。
4. **D0 文档收口**：本仓 2026-06 的 `memo-*.md` 与 `memory-system-upgrade-plan-final.md`
   把"MeMo"写成了 QueryEncoder/Retriever/FusionNetwork 的神经检索栈，与论文的
   EM/MEM + 反思 QA + 多轮协议不是同一套机制。先收口，避免后续以"已设计"为由
   重复造一个与论文无关、且与 R1 的 RRF/重排重复的检索模型。

**明确不做什么**（详见 §3.3、§8）：

- 不做权重型 MEM（个人记忆的删除权、租户隔离、证据溯源都过不了）；
- 不做跨租户/跨域模型合并（合并掉分，且违反隔离不变式）；
- 不把"跨文档合成"当作第一优先（论文自身的 LOO 消融把数据量一起砍了，读数混杂）；
- 不改热路径默认行为：M1 只动蒸馏档、M3 只动睡眠窗口、M2 只动评测。

---

## 1. 背景：MeMo 的真实机制与诚实边界

### 1.1 机制（论文 + 官方仓库）

- **EM/MEM 分离**：EM 是冻结的大模型（开放式或闭源均可），负责拆题与综合；
  MEM 是 1.5B–14B 的小模型，语料被 SFT 进参数，推理时**从不看源文档**，只凭
  内部化反思作答。多个 MEM 可合并成一个通才 MEM。
- **五步反思 QA 合成**（离线）：
  1a 直接事实 QA / 1b 间接事实 QA（需多句推理）→ 合并；
  2 巩固：同实体/时间/关系上下文的 QA 对合并成多事实对；
  3 自包含校验与重写：脱离上下文读不懂的题重写，重写后仍歧义的丢弃；
  4 实体显化：问题编码属性/关系、答案揭示实体，对抗 reversal curse；
  5 跨文档合成：跨文档「汇聚线索」与「并列属性」，另带 hard-negative 文档变体。
- **推理协议**：Grounding（原子子问题）→ Entity ID（最多 7 轮钉住实体，连续
  3 次 "I don't know" 剪枝）→ Answer Seeking（最多 8 轮）→ 综合。MEM 回答是
  紧凑片段，长度与语料规模无关。
- **训练量级**：三个基准语料分别约 164 万 / 128 万 / 66 万 QA 对；MEM 用
  Qwen2.5-14B 全量 SFT 3 epochs；论文报告训练约 180/150/90 GPU·h、造数据约
  240/200/150 GPU·h（按语料不同）。

### 1.2 关键读数（EM=Qwen2.5-32B / Gemini-3-Flash）

| 方法 | BrowseComp-Plus | NarrativeQA | MuSiQue |
|---|---|---|---|
| MeMo | 54.22 / 66.67 | 26.85 / 53.58 | 48.30 / 60.20 |
| HippoRAG2 | **56.11** / 66.33 | 21.39 / 23.21 | 42.17 / 57.00 |
| NV-Embed-V2 | 50.67 / 57.00 | 20.59 / 26.62 | 37.47 / 46.60 |
| Perfect Retrieval | 79.67 / 88.33 | 51.42 / 60.41 | 62.83 / 73.00 |

**诚实边界**（必须写进任何引用这份计划的地方）：

1. **检索仍是天花板**：perfect retrieval 远高于所有方法；BrowseComp-Plus 上
   HippoRAG2 与 MeMo（Qwen EM 档）基本打平。MeMo 没有解决检索，只换了记忆载体。
2. **合并不是免费**：K=2 省约 33% 算力，但 NarrativeQA 26.85→15.81、
   MuSiQue 53.58→34.47（掉 11.04/19.11 分）；K=10 的 5.5× 省算是
   Θ(K) vs Θ(K²) 的账，不是精度账。
3. **step 5 的 LOO 读数混杂**：移除跨文档合成时数据量同时掉到 0.002×/0.195×，
   "最重要"里混了数据量因素；不能直接推成"先做跨文档合成"。
4. **静态语料假设**：MEM 的更新靠重训或合并；本仓记忆每轮都在写，**持续写入**
   与权重型 MEM 的更新模型直接冲突。

### 1.3 与本仓的三点错位

| 维度 | MeMo | 本仓现状 |
|---|---|---|
| 记忆载体 | 小模型参数 | 行存储 + 向量 + 图 + 本体 |
| 更新方式 | 离线重训/合并 | 每轮写入、温度衰减、睡眠整合 |
| 治理 | 论文自认 provenance 是限制 | admission/pending/lineage/租户隔离是核心资产 |

结论：可借的是**编译器的几个 pass**（自包含、实体显化、跨文档合成）和
**查询协议**（grounding→实体钉住→答案寻求），不是存储基底。

---

## 2. 本仓现状（事实基线）

### 2.1 已有的"写时编译"链

```
对话轮末
  ├─ post_chat_memory._step_save_memory          原始 episodic："用户: … / 助手: …"
  │    （post_chat_memory.py:108、:174-186；保留原文=证据层，不改）
  ├─ memory/distiller.scheduleTurnMemory         蒸馏候选（默认 sparse，仅 episodic）
  │    （distiller.py:32-33、:64-73、:421-445）
  │    → memory_admission.screenMemoryContent    S7 准入（四态 allow/pending/block/redact）
  │    → PendingMemoryStore.propose              候选待审（pending_memory.py:41-64、:353）
  │    → 人工 confirm → memories 表
  ├─ consolidation_triage.triageMemory            确定性三分类（chatter/restates/change_or_new）
  │    （consolidation_triage.py:48-98；manager_ingest.py:657-665 同步调用）
  └─ sleep_induction.runInductionPhase            睡眠归纳（默认 off；evidence 回指）
       （sleep_induction.py:36、:95-104、:271、:570、:807；metadata.evidence 见 :388）
```

关键事实：

- **原始 episodic 不蒸馏**：`post_chat_memory.py:174-186` 写的是原文。这是
  证据层，**不要改**；要改的是蒸馏出的反思层。
- **蒸馏默认 sparse**：`distiller.py:32-33` 默认 `sparse`，仅对 episodic 轮生效；
  显式 `off` 关闭、`full` 用全额预算。
- **prompt 只抽事实，不保证自包含**：`distiller.py:198-211` 要求"事实一句话"、
  category/type/event_time/entities，没有"不得用代词、必须写全实体"的约束。
- **蒸馏不直写**：候选走 admission → pending → 人工确认，不绕治理链。

### 2.2 已有的读时短路与多跳路径

- **常驻答案（C3）**：`standing_answers.py` 五元作用域主键表
  （`manager_storage.py:295-317`），读取纯 DB read；injector 命中短路
  （`injector.py:1064-1107`）；睡眠尾刷新（`sleep.py:1015-1025`）。
  **首版答案是确定性证据清单**：`refreshStandingAnswers` 按主题词分组、
  `answer = "；".join(前 4 条内容)`（`standing_answers.py:220-258`），
  模块自己写明"LLM 合成留给后续卡"（`:4-7`）。
- **记忆侧自适应检索**：`chat_retrieval._adaptive_second_retrieval`
  首查低质 → LLM 拆 2–3 个子问题 → 逐个检索 → 合并（`:483-547`、
  `_decompose_query:556-572`）。**默认关**：`NEUROVA_ADAPTIVE_RETRIEVAL`
  或请求级 metadata（`:23-35`）才开。
- **记忆侧钻取**：`neurova_recall._phase2_drill` 的 explore/deepen/connect/
  contrast/validate 是**关键词规则**（`:2189-2245`），单轮，不迭代、不钉实体。
- **知识侧多跳**：`knowledge/foundation/graph_walk.py:71` `GraphFactWalker`
  读底座 `knowledge_facts` 的递归 CTE；`NEUROVA_KB_GRAPH_RETRIEVER`
  只认 `0/false/off/no` 为关，**未设=开**（`GraphWalkConfig.fromEnv`）；
  共享实体扩展 `NEUROVA_ONTOLOGY_SHARED_EXPANSION` 默认 `shadow`
  （`graph_walk.py:33-40`）。chat 侧 priority 27 已装配（`chat_retrieval.py:142+`），
  缺席是 ERROR 级读数。
- **时效事实**：`TemporalFactReader` 走底座（`chat_retrieval.py:118-140`），
  与多跳同源，不读 JSON 投影图。

### 2.3 评测资产

- **E1 冻结重放**：`benchmark/recall_quality.py:504-545` `freeze_fixture/
  load_fixture`；`benchmark/replay_worker.py` 子进程固定时间基准与 id 播种。
- **decoy/trap**：`recall_quality.py:66-69` 专属诱饵；`:324-359` trap-first
  （诱饵排名先于目标即 `trap_fail`）。
- **出题器**：`benchmark/rag_dataset_gen.py` 只基于单条目块 + 同条目邻块，
  **明确不生成跨条目题**（`:1-10`），"如实标注 limit 而非假装全覆盖"。
- **结论**：单跳/单条目评测有，**跨条目多跳没有可复现读数**；知识侧虽然有
  `GraphFactWalker`，但没有题去量它；记忆侧 adaptive 默认关，现网未验证收益。

### 2.4 两处文档漂移（D0 的直接依据）

1. **`memo-*.md` 与 `memory-system-upgrade-plan-final.md`**：
   - `docs/01-architecture/memory/memo-technical-overview.md:3-5` 标注基于
     `arXiv:2605.15156`，正文却是 QueryEncoder → MemoryRetriever →
     FusionNetwork → ScoringNetwork 的神经检索栈（BERT/RoBERTa、FAISS/ChromaDB、
     InfoNCE）；全文 0 处提到 Executive/MEM、反思 QA、1.5B–14B、Grounding/
     Entity/Answer 多轮协议。
   - 同批 `memo-memory-model-design.md:1-5` 状态"设计阶段"；
     `auto-training-from-conversations.md`、`integrated-memory-upgrade-with-training.md`
     是通用"从对话自动训练"设计（RL/对比/自监督选型），也不是论文方法拆解。
   - `neRF-meMo-integration-analysis.md:1-4` 明确"基于 Neurova NeRF 架构 + MeMo
     论文思想"，正文是 `QueryEncoder(nn.Module)`/`FusionNetwork`/训练器设计
     （`:162`、`:290`、`:396`、`:445`）。
   - **更危险的一篇**：`neurova-memory-system-complete-technical-guide.md:3-5`
     标"生产就绪"且"基于 MeMo 论文 + 自动训练系统"，正文核心模块却是
     `QueryEncoder(nn.Module)`、`HybridMemoryRetriever`、`FusionNetwork`、
     `ScoringNetwork`（`:29-32`、`:121`、`:183`、`:782`）——这些类在
     `neurova/` 无实现。这是"假生产声明"，比设计稿更容易误导排期。
   - `docs/04-plans/memory-system-upgrade-plan-final.md:1-5` 写"基于 MeMo 论文和
     NeRF 架构"，五个模块（MemoryRetrievalFacade/ToolLifecycleManager/
     MemoryKnowledgeBridge/EvolutionFacade/ContextFacade）是通用重构，与论文
     EM/MEM/反思 QA 无关。
   - 仓内无实现：`neurova/` 无 MeMo model/trainer；这批文档是设计稿。
2. **`sleep.py:1010` 注释**写常驻答案门控"默认 off"，代码
   `standing_answers.py:16、:48-52` 是**默认 on**。代码是事实源，注释要改。

**判断**：这不是"论文读错"的学术问题，是**单一事实源**问题。若后续会话以
"MeMo 已设计"为由开工，会重复造一个与论文无关、且与 R1 的 RRF/重排重复的
检索模型。D0 先收口，成本最低。

---

## 3. 总体设计

### 3.1 三条编译链路

```
① 写入编译（M1）
   原始对话（证据，保留不动）
     → distiller 抽取候选（事实 + 实体 + 事件时间）
     → 自包含检查/重写 + 实体显化（M1 新增）
     → admission → pending → memories（可检索的反思层）

② 评测编译（M2）
   知识条目/记忆行（证据）
     → 跨条目题生成（汇聚线索/并列属性）+ hard negatives（M2 新增）
     → 冻结 fixture → E1 重放
     → 两条多跳路径的 hit@k / MRR / support coverage / trap_fail / 成本

③ 读时编译（M3）
   睡眠窗口 + change_or_new 证据行
     → 分组（既有 topic 逻辑）
     → 证据约束的 LLM 合成 + used_ids 校验（M3 新增）
     → standing_answers（读时纯 DB read，零 LLM 零检索）
     → injector 命中短路（既有）
```

### 3.2 数据流与单源约束

- **不建第二套记忆**：M1 的产物仍走 `memory_admission` → `pending_memory` →
  `memories`；不新表、不直写。
- **不建第二套检索**：M2 的评测只调用既有 `MemoryRetrievalChain` /
  `GraphFactWalker`；M4（条件）若做，也必须复用 `memory_retrieval_chain.retrieve`。
- **不建第二套证据链**：M3 的 `based_on` 仍指向同作用域真实记忆 id；
  不新增血缘体系，C4 反撤回后缀原样复用。
- **不建第二套评测**：M2 扩展 `rag_dataset_gen.py` + `recall_quality.py`/
  `replay_worker.py`，不新建独立 eval 包（教义 R6）。

### 3.3 不做什么（与 §8 呼应）

- 不做权重型 MEM、不做跨租户/跨域模型合并；
- 不把原始 episodic 改写成反思（证据层保留原文）；
- 不在聊天热路径默认开启 adaptive/多轮探针（先 tool-first 或先评测）；
- 不用 LLM 替换确定性判据（`judgeClauseConflict`、`triageMemory` 保持单源）；
- 不为"跨文档合成"直接写知识库（先评测，再决定是否进 M5 候选+审阅）。

---

## 4. 卡片

### D0 · 文档漂移收口（P0，docs-only，前置）

**目标**：让"MeMo"这个名字在本仓只指向一个事实源，避免后续会话把
2026-06 的通用记忆栈设计当成论文机制。

**现状证据**：§2.4 两条。

**实施步骤**：

1. 给以下 10 篇文档文首加统一说明：
   - 6 篇 `memo-*.md`（`memo-technical-overview`/`memo-memory-model-design`/
     `memo-query-encoder`/`memo-memory-retriever`/`memo-fusion-network`/
     `memo-training-strategy`）；
   - `auto-training-from-conversations.md`；
   - `integrated-memory-upgrade-with-training.md`；
   - `neRF-meMo-integration-analysis.md`；
   - `neurova-memory-system-complete-technical-guide.md`——**同时把
     `状态: 生产就绪` 改为 `历史设计（非现役架构；现役以 retrieval-spine.md
     为准）`**，因为其正文核心类 `QueryEncoder(nn.Module)`/
     `HybridMemoryRetriever`/`FusionNetwork`/`ScoringNetwork` 在 `neurova/`
     无实现。

   统一说明文本：
   > 历史设计（2026-06-12）：通用记忆栈/自动训练设计，**不是**
   > `arXiv:2605.15156` 的方法拆解；论文机制（EM/MEM、反思 QA、多轮协议）
   > 见 `docs/04-plans/2026-12-09-memory-compilation-and-multihop-eval-plan.md` §1。
   同时把"基于论文"的措辞改为"外部研究背景（仅作背景，不可作事实源）"。
2. `docs/04-plans/memory-system-upgrade-plan-final.md:1-5` 文首加"借名说明"：
   五个模块是通用重构，不是论文机制；保留其 [权威] 计划地位，不重写全文。
3. 修正 `sleep.py:1010` 注释：常驻答案门控默认 **on**（代码
   `standing_answers.py:16、:48-52` 为事实源）。
4. 可选守卫：`tests/unit/test_memoDocFidelityGuard.py`
   - 断言 `docs/01-architecture/memory/memo-*.md` 每篇含"历史设计"或
     "## 机制对照"；
   - 断言 `memory-system-upgrade-plan-final.md` 含"借名说明"；
   - 断言 `neurova-memory-system-complete-technical-guide.md` 含"历史设计"
     且**不含** `状态: 生产就绪`；
   - 断言 `standing_answers` 门控默认值与 `sleep.py` 注释一致（若保留注释）。
   该守卫只读文档/常量，不进 `protected_tests.txt` 前先单跑全绿。

**影响面**：docs 与一处代码注释；无运行时行为变化。

**隔离/安全**：无。

**红灯用例**：无生产行为；守卫测试先红（当前文档不含标记）。

**绿灯判据**：`pytest tests/unit/test_memoDocFidelityGuard.py` 全绿；
`grep -rn "基于 MeMo 论文" docs/` 只命中带"借名说明"的文件；
`grep -n "状态.*生产就绪" docs/01-architecture/memory/neurova-memory-system-complete-technical-guide.md`
零命中；`grep -rn "QueryEncoder\|FusionNetwork" docs/01-architecture/memory/`
只命中带"历史设计"标记的文档。

**live-verify**：不需要后端；`git diff --stat` 确认只动 docs/注释。

**门控/回滚**：纯文档，`git revert` 即可。

**净 LOC 预估**：生产池 0；测试 +40～60（若做守卫）。

**依赖/风险**：无。若用户选择删除而非标注，需单独确认（不可逆）。

---

### M1 · 记忆候选自包含 + 实体显化（写入编译）

**目标**：蒸馏出的记忆候选在**脱离源对话**后仍可独立理解，且主体实体出现在
正文中，使实体名查询、图通道、实体归一都能命中。

**非目标**：不改原始 episodic 写入；不改 admission 的四态策略；不新增表。

**现状证据**：

- `distiller.py:198-211` prompt 无自包含/实体约束；
- `_parseCandidates:214-248` 只做 trim/上限；
- `pending_memory.py:41-64` 已有 `event_time`/`entities`，无 metadata 列；
- `post_chat_memory.py:174-186` 原文写入（证据层，保留）；
- `memory_admission.py:125` 准入清单单源；`:179/:252/:462` 四态。

**根因**：蒸馏只要求"事实一句话"，模型可以合法输出"他很喜欢这个方案"。
这条候选进入 memories 后，跨会话只能靠向量模糊命中；实体查询、图通道、
睡眠归纳的证据质量都受影响。这不是消费方缺判空，是**生产侧没有自包含契约**。

**实施步骤**：

1. **prompt 改造（模型可见文本，先 case 后修）**：
   - content 必须是自包含事实句：不得使用"他/她/它/这个/那个/该/其/上述/
     前者/后者/这里/那里"等指代词；
   - 主体实体必须出现在 content 中；`entities` 仍保留，但 content 必须能被
     实体名直接检索；
   - 事件时间只在对话出现明确日期时填 `event_time`；没有就空串，不编造；
   - 先写 `suite_eval.py` 的 eval case（含代词窗口 → 期望自包含），确认对
     旧 prompt 红、对新 prompt 绿，再改 prompt。
2. **确定性检查 `_isSelfContained(content, entities)`**（新私有函数，
   常量具名）：
   - 命中代词/指示词表 → false；
   - `entities` 非空且 content 不含任一实体名 → false；
   - content 以"用户:/助手:"开头 → false（原始对话格式不是反思）；
   - 时间指示词（昨天/今天/刚才/上周…）且 `event_time` 为空 → false（标记，
     不自动改写）。
3. **分档处置**：
   - `sparse`（默认）：不重写、不新增调用；失败候选**保留原文**，计数
     `self_contained_total{outcome=flagged}`；不落库标志（无 schema 变更）。
   - `full`：对失败候选做**一次**有界重写调用（每候选最多 1 次，受
     `_maxCandidates` 与超时上限约束）；重写 prompt 明确"不得新增信息，
     保留实体名；不能改写就输出空串"；失败/空串则保留原文并计数。
   - 重写结果仍走 `screenMemoryContent`；敏感内容不重写，交既有
     pending/redact 处理。
4. **可观测**：进程内计数器 + 既有指标读面；日志不含原文。
5. **测试**（`tests/unit/memory/test_memorySelfContainment.py`）：
   - 代词候选 + 实体 → `full` 重写后自包含；`sparse` 只 flagged；
   - 显式实体候选原样通过；
   - "昨天" + `event_time` 有值 → 通过；无值 → flagged；
   - 敏感内容不被重写；重写失败保留原文（fail-soft，不假成功）；
   - `sparse` 不产生额外 LLM 调用（spy 计数）；`full` 每候选最多 1 次；
   - 作用域三元组不变（候选仍进原 pending 作用域）。

**数据流**：`post_chat` 轮末 → `scheduleTurnMemory` → worker
`handleMemoryJob` → `_buildPrompt`/`_parseCandidates` → **M1 检查/重写** →
admission → pending → confirm → memories。

**影响面**：`neurova/memory/distiller.py`（prompt + 解析 + 计数器）；
`tests/unit/memory/`；`suite_eval.py` case。不改 `pending_memory` schema，
不改 `memory_admission` 四态，不改原始 episodic 写入。

**隔离/安全**：重写只吃当前窗口与当前作用域；admission 仍在重写后执行；
日志不落原文；`full` 档成本有上限。

**红灯用例**（先红，改前必须失败）：
- "他很喜欢这个方案"（entities=["张三","方案X"]）→ 期望"张三喜欢方案X"，
  旧 prompt 输出含"他" → 红；
- 实体名查询"张三 方案X"召回该候选 → 现网可能空 → 红；
- `_isSelfContained` 对代词句返回 false、对显式实体句返回 true → 改前函数
  不存在 → 红。

**回归/边界用例**（改前应绿，改后不得回退）：
- 敏感内容含假 key → 重写后仍被 admission 拦；
- `sparse` 档无额外 LLM 调用、作用域三元组不变；
- `full` 档每候选最多 1 次重写，失败保留原文。

**绿灯判据**：上述用例全绿；`sparse` 档行为与现状逐字节一致（除计数）；
A/B memory 域零新增失败；`suite_eval` case 红→绿。

**live-verify**：隔离后端 + `NEUROVA_MEMORY_DISTILL=full` + 桩 LLM
（返回代词候选）→ pending 内容自包含 → confirm → `GET /api/v1/memory`
按实体名检索命中；日志/指标计数可读。桩 LLM 走真 SSE 形态（S17 教训）。

**门控/回滚**：沿用 `NEUROVA_MEMORY_DISTILL`；回滚=prompt 回退 + 删除检查/
重写函数（候选链其余不变）。

**净 LOC 预估**：生产池 +45/−5（prompt 改写、检查器、重写、计数）；
测试 +150～180（不计入）。

**依赖/风险**：
- prompt 属模型可见文本，必须 case-first；否则违反 §4。
- 重写可能引入幻觉：约束"不得新增信息"，并保留 `source_sentence` 供审阅；
- 代词表误杀：只标记/计数，不直接丢弃；`full` 才重写。

---

### M2 · 多跳评测（评测编译，先行）

**目标**：给两条已存在的多跳路径补可复现读数，回答三个问题：
1. 现有检索在跨条目题上到底差多少（对照 oracle 上下文上限）；
2. 记忆侧 adaptive（默认关）打开后是否真的增益；
3. 知识侧 `GraphFactWalker`（默认开）在多跳题上是否真的被用上、贡献多少。

**非目标**：不改生产检索默认值；不新建独立 eval 包；不付费跑 CI。

**现状证据**：

- `rag_dataset_gen.py:1-10` 只做单条目 + 同条目邻块，**不生成跨条目题**；
- `recall_quality.py:504-545` 已有 freeze/replay；`:66-69`/`:324-359` 已有
  decoy/trap；
- `chat_retrieval.py:23-35` adaptive 默认关；`:483-547` 单轮 2–3 子问题；
- `graph_walk.py:71` `GraphFactWalker` 默认开（env 只认 off 值），
  `ENV_SHARED_EXPANSION` 默认 shadow；chat priority 27 已装配；
- `knowledge/foundation/knowledge_facts.py:582` 权威事实库；
  `admission.py:330` 唯一写门。

**实施步骤**：

1. **扩展 `rag_dataset_gen.py`**：
   - 新增 `mode="cross_entry"`（默认仍是现有单条目模式，零行为变化）；
   - 采样 2–4 个条目，生成两类题：
     - 汇聚线索：同一实体/同一关系在多条目出现，问题需要合并；
     - 并列属性：同一属性在不同实体上对比；
   - 每题产出 `support_chunk_ids`（≥2）、`category="multi_hop"`、
     `source="cross_entry"`；
   - hard negatives：同实体错日期、共享查询词换主体、近重复换主语，落
     `decoy_chunk_ids`；
   - 自包含检查：生成后让 LLM 判定"仅凭 support 能否回答"；不能则丢弃并
     计数，不假装全覆盖；
   - **模板确定性路径**：不依赖 LLM 的固定模板题（用于 CI 红绿），
     LLM 路径用于人工评测。
2. **新增/扩展评测入口**：
   - 在 `recall_quality.py` 旁新增 `multihop_eval.py`（或同文件新函数），
     复用 `freeze_fixture/load_fixture/replay_worker`；
   - 四个臂：
     - A：记忆侧 `NeurovaRecallEngine`，adaptive off（基线）；
     - B：记忆侧 adaptive on（`NEUROVA_ADAPTIVE_RETRIEVAL=1`，记录
       `sub_queries` 与 LLM 调用数）；
     - C：知识侧 `GraphFactWalker`（通过 priority 27 的适配器，种入
       `knowledge_facts` 的跨条目事实）；
     - D：oracle（把全部 support chunks 放进上下文）作为上限；
   - 指标：hit@k、MRR、`support_coverage`（top-k 覆盖 ≥2 个 support 的比例）、
     `trap_fail`（诱饵先于目标）、延迟、LLM 调用数。
3. **冻结重放**：
   - 生成一次题目与语料 → `freeze_fixture` 落盘；重放在独立子进程，
     固定时间基准与 id；
   - 连跑两次读数逐位一致；分数漂移只能来自 ranking 改动。
4. **测试**：
   - `tests/unit/benchmark/test_ragCrossDocDataset.py`：
     模板模式 ≥2 support、≥2 decoy；只有 1 个条目时拒绝生成跨条目题；
     自包含丢弃计数；固定 seed 可复现；
   - `tests/unit/benchmark/test_multihopReplay.py`：
     fixture 重放两次指标一致；adaptive off/on 两臂；graph walker 种入
     跨条目事实后能取到 ≥2 条；trap-first。
5. **不接线的后果**（必须在提交说明写清）：跨条目失败不可见；D8 调参只优化
   单跳 MRR；adaptive 默认关的收益永远无法判断；`GraphFactWalker` 的覆盖率
   只有单测、没有题面读数。

**数据流**：知识条目/记忆行 → 出题（模板/LLM）→ 冻结 fixture → replay worker
→ 四臂指标 → 人工读表（D8 只读，不在同一 fixture 上调参）。

**影响面**：`benchmark/rag_dataset_gen.py`、`benchmark/recall_quality.py` 或
新增 `benchmark/multihop_eval.py`、`tests/unit/benchmark/`；生产 0 改动。

**隔离/安全**：评测用独立数据根与专用测试 agent_id；fixture 不含真实租户/
用户数据；跨租户用例单独造；`GraphFactWalker` 评测必须带 agent/tenant 域。

**红灯用例**（先红，契约）：
- 现有生成器对 2 个条目输入仍只产单条目题 → 红；
- 只有 1 个条目时请求跨条目模式 → 应拒绝，现无此判据 → 红；
- 冻结重放两次读数不一致 → 红（若当前随机源未钉死）。

**判别读数**（验收表，不是红绿断言）：
- 跨条目题在 adaptive off 下的 `support_coverage` 基线；
- adaptive on vs off 的差值（含 `sub_queries`/LLM 调用数）；
- `GraphFactWalker` 关闭 vs 打开的差值；
- 四臂（A/B/C/D）相对 oracle 的差距。

**绿灯判据**：模板题与 frozen fixture 全绿；重放两次逐位一致；四臂读数表
可复现；trap-first 先于 hit/mrr；CI 不产生付费调用。

**live-verify**：隔离后端 9527 + 小规模种入知识事实 → 真实 HTTP 问一个跨条目
题 → `GraphFactWalker` 返回 ≥2 条 support；adaptive on 时日志有
`sub_queries`；tracer/指标可读。若只用模板题，桩数据即可，不调外部模型。

**门控/回滚**：纯评测；删除新增函数/fixture 即回滚；不改生产默认。

**净 LOC 预估**：生产池 0；benchmark/测试 +300～400（不计入）。

**依赖/风险**：
- 合成题可能不代表真实用户问法：标注"机制读数"，不宣称为产品准确率；
- 不要在同一 fixture 上做 D8 调参（过拟合）；留 held-out 题集；
- LLM 出题有成本：默认手动跑，CI 只跑模板路径。

---

### M3 · 常驻答案离线合成（读时编译）

**目标**：把 C3 常驻答案从"证据清单"升级为"带证据的成品答案"，同时保留
读时零 LLM、零检索的经济学与 C4 反撤回。

**非目标**：不改 injector 短路语义；不改表主键/作用域；不新增热路径调用。

**现状证据**：

- `standing_answers.py:4-7` 明确"首版答案正文来自确定性固化，LLM 合成留给
  后续卡"；
- `refreshStandingAnswers:220-258` 按主题词分组，`answer` 是前 4 条内容拼接；
- 门控默认 **on**（`:16、:48-52`）；睡眠尾刷新（`sleep.py:1015-1025`）；
- injector 命中短路（`injector.py:1064-1107`）；C4 反撤回后缀已接
  （`_retractionSuffix`/`standingAnswerHealth`）；
- 表结构五元作用域主键（`manager_storage.py:295-317`），无 metadata 列。

**根因**：C3 的读时经济学已经成立（命中零检索），但答案正文还是碎片；
用户看到的是"证据 1；证据 2"，不是"结论 + 依据"。MeMo 的"写时编译、读时
常数成本"正好补这一格，但必须带证据约束，不能变成自由生成。

**实施步骤**：

1. **新增合成函数**（建议独立 `standing_answer_compiler.py`，避免
   `standing_answers.py` 膨胀；或同模块私有函数）：
   - 输入：topic、同作用域证据行（`change_or_new`，既有分组逻辑复用）；
   - prompt：只允许使用证据中的信息，输出
     `{"answer": "...", "used_ids": ["..."]}`；要求自包含、不用代词、
     ≤500 字；不能合成就输出空；
   - 校验：`used_ids` 必须是证据 id 的子集；`answer` 非空、≥10 字、
     不含指代词；否则拒绝。
2. **刷新接线**：
   - `refreshStandingAnswers` 在每组证据 ≥2 条时，若合成门控开，调用合成；
     校验通过才 `upsertStandingAnswer`，否则保留确定性答案（fail-soft，
     不假成功）；
   - **不降级**：新答案校验失败不覆盖既有答案；确定性答案仍作为基线；
   - 每组最多一次 LLM 调用；每睡眠周期有总数上限、单次超时、token 预算；
   - 门控：新 env `NEUROVA_STANDING_ANSWER_SYNTH` 默认 **off**（读门控
     `NEUROVA_STANDING_ANSWERS` 保持现状）。
3. **证据与反撤回**：
   - `based_on` 仍写证据 id；合成答案不新增来源；
   - C4 后缀在 injector 侧原样追加；合成不改变 `standingAnswerHealth` 语义。
4. **可观测**：计数器 `standing_synth_total{outcome=written/rejected/fallback/
   failed}`；日志不含证据原文。
5. **测试**（`tests/unit/memory/test_standingAnswerSynthesis.py`）：
   - 门控 off：刷新行为与现状逐字节一致（确定性答案）；
   - 合法 JSON + `used_ids` 子集 → 答案替换，`based_on` 不变；
   - `used_ids` 含作用域外 id / 幻觉 id → 拒绝，保留确定性答案；
   - LLM 超时/异常/空串 → 保留确定性答案，计数；
   - 答案含代词 → 拒绝；
   - 证据被 forget/supersede 后，injector 仍追加 C4 后缀；
   - 跨作用域证据永不进入合成 prompt。

**数据流**：睡眠窗口 → `refreshStandingAnswers` → 分组（既有）→ **M3 合成 +
校验** → `upsertStandingAnswer` → 读时 injector 命中短路 → C4 健康检查。

**影响面**：`standing_answers.py` 或新 `standing_answer_compiler.py`、
`sleep.py` 刷新调用、`tests/unit/memory/`；不改 injector、不改表结构。

**隔离/安全**：合成只吃 `_memoriesInScope` 的同作用域证据；`upsert` 仍做
`based_on` 作用域校验；跨作用域 id 直接拒绝；日志脱敏。

**红灯用例**（先红，改前必须失败）：
- 门控开 + 桩 LLM 返回合法 JSON → 期望 injector 返回成品答案，现仍返回
  证据拼接 → 红；
- `used_ids` 含作用域外/幻觉 id → 期望拒绝，现无校验 → 红；
- 答案含代词 → 期望拒绝，现无检查 → 红。

**回归/边界用例**（改前应绿，改后不得回退）：
- 门控 off 行为逐字节一致；
- 证据被 forget 后 C4 后缀仍追加（既有 C4）；
- 跨作用域证据不进入合成 prompt。

**绿灯判据**：上述全绿；门控 off 行为逐字节一致；A/B memory 域零新增失败；
真后端活验通过。

**live-verify**：隔离后端 + `NEUROVA_STANDING_ANSWER_SYNTH=1` + 桩 LLM
（返回合法 JSON）→ 睡眠刷新写入成品答案 → `POST /v1/chat` 或 injector 读面
命中 `standing_answer` 且 `based_on` 可查 → forget 一条证据 → 下一轮注入带
C4 后缀。桩 LLM 走真 SSE。

**门控/回滚**：`NEUROVA_STANDING_ANSWER_SYNTH=0` 即回退确定性答案；
回滚=删除合成函数与调用，表数据可保留（确定性刷新会覆盖）。

**净 LOC 预估**：生产池 +110～140（合成、校验、计数、接线）；
测试 +180～220（不计入）。

**依赖/风险**：
- 幻觉：证据约束 + `used_ids` 子集校验 + 失败保留基线；
- 成本：睡眠窗口、每组一次、周期上限；
- 陈旧：`refreshed_at` 已有；睡眠刷新 + C4 失效标记兜底；
- 合成 prompt 属模型可见文本：先 case 后修。

---

### M4（条件卡）· 结构化多轮召回探针（tool-first）

**前置**：M2 读数证明 adaptive/多跳确有缺口，且缺口不是评测噪声。

**目标**：把 MeMo 的 grounding→实体钉住→答案寻求做成一个**按需工具**，
不默认改聊天热路径。

**现状证据**：`chat_retrieval.py:483-547` 单轮 2–3 子问题、默认关；
`neurova_recall.py:2189-2245` 关键词钻取；`memory_retrieval_chain.retrieve`
是单源入口。

**实施步骤**：

1. 新增内置工具 `memory_probe`（名称待定，需进 `builtin_tool_schema_catalog`
   单源）：入参 `question`、可选 `entity`、`max_rounds≤2`；
2. 轮 1 grounding：复用 `_decompose_query`（抽到共享 helper，避免复制 prompt）；
3. 轮 2 实体钉住：从图/实体索引取候选，按检索分收敛；多候选时返回
   "候选列表 + 证据"，不擅自替用户选；
4. 轮 3 答案寻求：围绕钉住实体 `retrieve`，返回紧凑片段 + 引用 id；
5. 死胡同：连续 N 轮无新命中即停，记 memory gap（不静默吞）；
6. 预算：子查询 ≤6、总 token、单次超时；跨作用域 fail-closed。

**影响面**：新工具 + `chat_retrieval` helper；`tool_executor` 权限面；
**不改默认聊天路径**。

**红灯用例**：多候选实体不擅自选；两轮无新命中即停并记 gap；跨作用域
检索拒绝；工具未注册时诚实 `not_supported`。

**绿灯判据**：工具单测 + 真后端活验；默认聊天链路零行为变化。

**净 LOC 预估**：生产池 +150～200；测试 +150。

**风险**：与 adaptive 重复——必须复用同一个 `retrieve`，不建第二套；
模型可能滥用工具——默认仅 admin/显式允许，或进 tool_search 目录后按需。

---

### M5（条件卡）· 跨文档合成候选进知识库（带证据 + 审阅）

**前置**：M2 读数证明多跳是产品痛点，且知识库需要派生事实/答案，而不只是
检索读数。

**目标**：把 M2 的出题能力反过来用于**知识生产**：跨条目找汇聚线索/并列属性，
产出候选事实/答案，带 `basedOn` 证据，走 admission + 人工审阅。

**现状证据**：`knowledge/foundation/admission.py:330` 唯一写门；
`knowledge_facts.py:582` 权威库；`graph_bridge.py:625` 抽取入图；
`rag_dataset_gen.py` 已有出题骨架（M2 扩展）。

**实施步骤**：

1. 离线任务（按知识库/租户显式开启）：跨条目生成候选（复用 M2 的
   `cross_entry` 生成器，换输出 schema）；
2. 每条候选带 `support_chunk_ids`/`basedOn`，禁止无证据候选；
3. 走 `admit()`（或 pending 审阅）——**不直写** `knowledge_facts`；
4. 冲突/去重走既有 `judgeClauseConflict`/知识冲突表；
5. 默认关，按知识库灰度；成本 O(k·C²·Q²)，有上限。

**影响面**：知识摄取管线、admission、审阅面；不改检索默认。

**红灯用例**：无证据候选拒绝；跨租户证据拒绝；与既有事实冲突时进冲突表，
不静默覆盖。

**绿灯判据**：候选→审阅→admit 全链；人工拒绝可回滚；A/B 知识域零新增失败。

**净 LOC 预估**：生产池 +200～300；测试 +200。

**风险**：幻觉/噪声/重复；先有 M2 读数再立项；不做自动转正。

---

## 5. 批次、依赖与排期

```
D0 文档收口（可立即执行，docs-only）
  ↓
M2 多跳评测（先行：M1/M3 的验收地基）
  ↓
M1 写入编译 ─┬─ 与 M3 不同文件域，可并行
M3 读时编译 ─┘
  ↓
M4 多轮探针（仅当 M2 证明缺口）
M5 知识库合成候选（仅当 M2 + 产品需求同时成立）
```

- **D0**：0.5–1 人日（文档为主；守卫可选）。
- **M2**：2–3 人日（生成器 + 四臂 + 冻结 + 测试）。
- **M1**：1.5–2 人日（prompt case-first + 检查器 + 重写 + 测试）。
- **M3**：2–3 人日（合成 + 校验 + 睡眠接线 + 测试）。
- **M4/M5**：各 3–5 人日，条件立项，不排进首批。

排期建议：**D0 → M2 → M1/M3 并行**。M2 先行不是形式：没有跨条目读数，
M1/M3 的收益无法归因，容易把"答案变好"误判成"检索变好"。

---

## 6. 全局验收口径

每卡必须同时满足：

1. **R3 先红后绿**：提交说明附红灯与绿灯实测输出原文；不许写完实现补绿灯。
2. **R4 live-verify**：真后端 + 真链路（桩 LLM 可，但必须走真 SSE/真 HTTP）；
   没有真链路证据＝未完成。
3. **A/B 零新增失败**：动共享文件前先回退跑基线，再恢复跑同一套；失败集合
   逐行比对；不得裸 `git stash`/checkout 未点名文件。
4. **隔离不变式**：所有读写过既有三元组/四元作用域；新产物带作用域；
   跨作用域 fail-closed；每卡至少一个跨作用域用例。
5. **门控**：M1 沿用 `NEUROVA_MEMORY_DISTILL`；M3 新增
   `NEUROVA_STANDING_ANSWER_SYNTH` 默认 off；M2 纯评测；M4/M5 默认关。
6. **净 LOC**：提交说明同一行写"净 LOC：生产池 +N/−M"与字面"去向"。
7. **提交**：单任务单 commit；只 `git commit --only -- <逐文件>`；不 `git add -A`。
8. **模型可见文本**：M1/M3 的 prompt 改动先 case 后修（`suite_eval.py`）。
9. **文档**：D0 完成后更新 `docs/0-index/README.md` 本计划条目状态；
   结构性变更同步 `docs/INDEX.md`。

---

## 7. 待拍板决策（含影响面）

### D1 · D0 对 2026-06 `memo-*.md` 的处置

| 选项 | 做法 | 影响 | 代价/不可逆点 |
|---|---|---|---|
| A 重写为论文如实解读 | 保留文件名，正文重写 | 读者拿到正确机制 | 工作量大；旧设计内容需另存 |
| **B 标注历史设计（推荐）** | 文首加"通用记忆栈，非论文机制"，移走/降级 arXiv 引用 | 最小改动、可逆、诚实 | 旧内容仍在，需读者看文首 |
| C 删除/归档 | 移到 `docs/11-legacy/` 或删除 | 最干净 | 删除不可逆；归档需确认 |

**推荐 B**：先止血，不销毁历史；若用户要"只留一个事实源"，再做 C。

### D2 · M1 的重写策略

| 选项 | 做法 | 影响 | 代价 |
|---|---|---|---|
| A 只改 prompt + 标记 | 零额外调用 | 成本最低；坏候选仍入库 | 自包含率提升有限 |
| **B prompt + `full` 档一次重写（推荐）** | sparse 只标记，full 重写 | 质量与成本折中 | full 档多一次调用/候选 |
| C 所有档都重写 | 最激进 | 质量最高 | 成本与延迟最高 |

**推荐 B**：默认 sparse 零行为变化；需要质量时显式 full。

### D3 · M2 的评测范围

| 选项 | 范围 | 影响 |
|---|---|---|
| A 只测记忆侧 | `NeurovaRecallEngine` + adaptive | 看不到知识侧多跳 |
| **B 记忆 + 知识两侧（推荐）** | 加 `GraphFactWalker` 臂 | 能回答"哪条路径有用" |
| C B + 线上真实流量采样 | 最真实 | 隐私/成本/工程量大 |

**推荐 B**：合成题 + 冻结重放，先量机制；C 需另批。

### D4 · M3 合成门控默认值

| 选项 | 默认 | 影响 |
|---|---|---|
| **A 默认 off（推荐）** | 先灰度 | 零行为变化；需显式开 |
| B 默认 on | 立即收益 | 幻觉/成本直接进生产 |
| C 按知识库/agent 白名单 | 精细 | 配置面复杂 |

**推荐 A**：先 live-verify + 成本读数，再按 D4 复议翻默认。

### D5 · M4 的形态

| 选项 | 形态 | 影响 |
|---|---|---|
| **A tool-first（推荐）** | 新工具按需调用 | 不改热路径；模型可不用 |
| B 扩展现有 adaptive | 改 `_adaptive_second_retrieval` | 收益直接但延迟/成本进每轮 |
| C 两者都做 | 工具 + 热路径 | 最全，重复风险最高 |

**推荐 A**：先证明工具读数，再决定是否进热路径；无论哪种都复用
`memory_retrieval_chain.retrieve` 单源。

---

## 8. 风险与"不做的后果"

| 风险 | 触发点 | 缓解 |
|---|---|---|
| 合成题过拟合 | M2 只在同一 fixture 上调参 | held-out 题集；D8 不碰评测 fixture |
| 重写幻觉 | M1 full 档 | "不得新增信息" + 保留 source_sentence + 审阅 |
| 合成答案幻觉 | M3 | `used_ids` 子集校验 + 证据不足不合成 + 人工可删 |
| LLM 成本 | M1 full / M3 合成 | 上限/超时/周期预算；默认 off |
| 文档漂移复发 | 后续会话把 memo-*.md 当论文 | D0 守卫 + 0-index 指向新计划 |
| 与 R1 重复 | 有人按 2026-06 文档造检索模型 | D0 文首说明 + 本计划 §3.3 不做清单 |
| 多跳读数被误读为产品准确率 | M2 合成题 | 报告标注"机制读数"，不对外宣称 |

**不做的后果**（按 §7 纪律，必须写清）：

- **不做 M1**：蒸馏候选继续以"他很喜欢这个方案"形态入库；跨会话实体查询
  只能靠向量模糊命中；`GraphFactWalker`/实体归一/睡眠归纳的证据质量继续受限。
- **不做 M2**：跨条目多跳不可见；D8 只优化单跳；adaptive 默认关的收益永远
  无法判断；知识侧 `GraphFactWalker` 只有单测、没有题面读数。
- **不做 M3**：C3 读时仍是"零 LLM 但碎片"，用户拿到证据清单而非答案；
  MeMo 式"写时编译"经济学只兑现一半。
- **不做 D0**：后续会话可能以"MeMo 已设计"为由重复造检索模型，且与 R1 的
  RRF/重排冲突——这是最便宜、也最该先做的一张。

---

## 9. 复算命令与事实锚点

行号会漂移；以下命令用于开工前复核（符号名是锚）：

```bash
# M1
grep -n "def _buildPrompt\|def _parseCandidates\|DISTILL_ENV\|def distillMode" \
  neurova/memory/distiller.py
grep -n "def _step_save_memory\|用户: \|助手: " neurova/post_chat_memory.py
grep -n "CREATE TABLE IF NOT EXISTS pending_memories\|def propose" \
  neurova/memory/pending_memory.py
grep -n "ADMISSION_CHECKLIST_PROMPT\|def screenMemoryContent\|def decideMemoryWrite" \
  neurova/memory_admission.py

# M2
grep -n "跨条目干扰题不生成\|def generate_items" neurova/benchmark/rag_dataset_gen.py
grep -n "def freeze_fixture\|def load_fixture\|trap_fail\|decoy" \
  neurova/benchmark/recall_quality.py
grep -n "NEUROVA_ADAPTIVE_RETRIEVAL\|def _adaptive_second_retrieval\|def _decompose_query" \
  neurova/agent/chat_retrieval.py
grep -n "class GraphFactWalker\|GRAPH_RETRIEVER_ENV\|ENV_SHARED_EXPANSION" \
  neurova/knowledge/foundation/graph_walk.py

# M3
grep -n "def refreshStandingAnswers\|def upsertStandingAnswer\|def lookupStandingAnswer\|STANDING_GATE_ENV" \
  neurova/cognitive_layers/memory_layer/standing_answers.py
grep -n "refreshStandingAnswers\|NEUROVA_STANDING_ANSWERS" \
  neurova/cognitive_layers/memory_layer/sleep.py
grep -n "lookupStandingAnswer" neurova/context/injector.py
grep -n "CREATE TABLE IF NOT EXISTS standing_answers" \
  neurova/cognitive_layers/memory_layer/manager_storage.py

# D0
grep -rn "基于 MeMo\|arXiv:2605.15156" docs/01-architecture/memory/ docs/04-plans/
grep -n "默认 off\|默认 on" neurova/cognitive_layers/memory_layer/sleep.py \
  neurova/cognitive_layers/memory_layer/standing_answers.py
```

**事实源提醒**：

- 本仓记忆架构以 `docs/01-architecture/02-memory-system.md`（架构）与
  `docs/01-architecture/memory/retrieval-spine.md`（检索脊柱）为准；
- 本计划是**计划口径**，不是架构事实源；实施后以代码与 [权威] 文档为准；
- 外部研究仅作背景，不可作事实源；不得在代码注释/提交信息里写"对齐/参考
  某外部项目"这类表述。

---

## 10. 实施记录（待填）

| 卡 | 状态 | 提交 | 红/绿证据 | live-verify | 净 LOC |
|---|---|---|---|---|---|
| 计划 | 已入库 | `e11c5672b` | N/A（文档立项）；docs 守卫 48 passed | N/A | 文档不计 |
| D0 | 已实施 | `80f44f388` | 守卫 4 failed→4 passed；docs 守卫 48 passed | N/A（docs-only） | 生产 +1/−1（注释） |
| M1 | 已实施 | `5440edd4b` | 6 failed/1 passed→7 passed；既有 distiller 53/53；A/B 53 vs 53 | 隔离数据根 + 真 pending/admission/MemoryManager：代词候选→“张三喜欢方案X”→confirm→recall 命中 | +117/−0 |
| M2 | 已实施（四臂+自动构图+端点/CLI+图臂修正） | `8403a635f` / B `3da3ed626` / C `b831fcbfe` / 端点 `1cae76a40` / CLI `c9a886c3e` / content `adb5797e5` / 图臂 `f466fb434` | ModuleNotFoundError/4 failed→10 passed；benchmark 全域 157→164 passed（新增用例，零新增失败） | 库级 A/B/C/D + 真 HTTP `generate`：6 条目→generated=9/graph_triples=10/corpus=6；save/unknown 422；tier2 图臂 coverage 0→1.0 | +836/−10 + 240/−21 + 83/−4 + 26/−5 + 20/−2 + 21/−13（CLI scripts 不计） |
| M3 | 已实施 | `e500c0096` | 8 errors→10 passed；A/B 97 vs 97 | 隔离数据根 + 真 SleepConsolidation.start_sleep：成品答案/basedOn/C4 反撤回 | +197/−10 |
| case-first | 已补 | `797d35da4` | 首跑 1 failed（“这个”指代词）→4 passed | N/A（判据单测，零模型） | +102/−0（评测案例资产） |
| M4 | 已实施（条件触发） | `0f1626567` / 治理 `3778a795b` | 10 failed→11 passed；工具守卫 292→293 passed（同一预存 failure） | 真 SQLite+NeurovaRecallEngine：answered/pinned=张三/3 引用；真 ToolExecutor+MemoryManager：candidate_ambiguous（多候选不擅选） | +343/−15 + 2/−1 |
| M5-lite | 已实施（受控试点） | `c31ecd660` | 11 passed；真模型 scan 2/2 候选、0 拒绝 | 真 SQLite 知识库 + 真模型：2 候选→approve→检索首命中；facts 5→6 系条目治理投影（admission 叙述记录），非直写 | +366/−0 |
| M5.2 | 已实施（消费面闭合，默认关） | `f734492ce` | 8 failed（HEAD 干净树）→8 passed；适配器/采纳回归 24 passed；E1 5 passed | 真 KWIC 156 条目 + 真 hybrid + 真 adapter：基线 7/8 进 top5、1 题脱靶→开闸 8/8 top1；原 top5 支撑 8/8 保留；换租户无短路；Muse Ember n=32：37 题→32 审批，基线/开闸均 32/32、hard=0（题面具体饱和），竞争注入仍 32/32；开关对比 natural 37/37、hard 8/8 均无排名差异（marker 37/8） | +68/−0 |
| M5 全量 | 未立项 | — | — | — | — |

> 每卡完成后按本仓提交纪律回填：红灯原文、绿灯原文、live-verify 命令与输出、
> 净 LOC 与去向；A/B 失败集合逐行比对结果。

### 10.1 残余与移交（不静默遗留）

1. ~~**M2 B 臂（adaptive on）未接线**~~ **已清偿（`3da3ed626`）**：直接调用
   生产 `ChatRetrievalMixin._adaptive_second_retrieval`，注入
   `NeurovaRecallEngine` 检索链与确定性 planner；首查强制 POOR 进入 adaptive
   分支（`forced_trigger=True` 明示），planner 是评测替身、不是第二套生产实现。
   小 fixture 读数 A/B 均 hit@k=1.0、coverage=0.667，`adaptive_delta=0`——
   说明该语料上 adaptive 只加延迟，是诚实读数而非缺口。
2. ~~**M2 C 臂需显式两跳链 fact id**~~ **已清偿（`b831fcbfe`）**：出题器带出
   去重后的 `graph_triples` 与接力链题的 `support_fact_keys`；`multihop_eval`
   自动种子 `KnowledgeFactStore`、映射 fact id 并建图用例；无链题时 `skipped`，
   不产伪零分。
3. ~~**M2 产品侧入口未接**~~ **已清偿（`1cae76a40` + `c9a886c3e`）**：
   `/rag-datasets/generate` 支持 `mode=cross_entry`（无 LLM 走模板、save 422、
   未知 mode 422）；新增 `scripts/benchmark_multihop.py` CLI（items/dataset/
   fixture 三输入，零付费模型）。
4. ~~**M2 HTTP live-verify 未跑**~~ **已验（`adb5797e5`）**：隔离数据根 + 真
   admin/JWT + 真 `POST /v1/knowledge` 种 6 条目 + 真
   `POST /v1/benchmark/rag-datasets/generate mode=cross_entry` →
   `generated=9`/`graph_triples=10`/`corpus=6`/接力链题 `support_fact_keys`；
   `save_as_dataset=true` → 422、`mode=bogus` → 422。`multihop_eval` 本身无
   HTTP 端点（CLI + Python API），不宣称有。
5. **M1/M3 case-first chronology 偏离**：两张卡先提交 prompt、后补
   `797d35da4` 的 EvalCase 与红绿自检；偏离已登记，自检证明旧文本红、新文本绿。
6. **M3 合成门控默认 off**：翻默认需睡眠窗口的真实成本/质量读数另批；当前
   未测真模型成本。
7. **M1 `full` 档重写成本未实测**：每失败候选一次调用，受 `_maxCandidates`
   与 30s 超时约束；真实 provider 的 token/延迟未进本批读数。
8. **Plan §11 分值为实施前投影**：同卡同锚点复评前，不得把投影当实测读数；
   M2 的测量价值也不等于能力分已上涨。

### 10.2 M4 立项依据与残余（2026-12-09 tier2 读数）

- 语料：56 块 / 24 条目；cross_entry 生成 40 题、丢弃 0。
- A 记忆侧：`hit@k=0.975`、`support_coverage=0.60`。
- B adaptive：`hit@k=0.975`、`support_coverage=0.775`，
  `adaptive_delta=+0.175`（40/40 触发）。
- D oracle：`hit@k=1.0`、`support_coverage=1.0`（差距 0.225 仍在）。
- C 图臂：链条题 `support_coverage=0.0`（只覆盖 1 条 support）。
- 结论：多跳缺口成立、不是小语料天花板效应 → M4 条件触发。

M4 残余（2026-12-10 已全部清偿）：

1. ~~`memory_probe` 尚未在真聊天轮里由模型自发调用验证~~ **已验**：生产
   provider 链 + OpenAI tools（`memory_search` vs `memory_probe`）→ 模型
   `finish_reason=tool_calls`，**自发调用 `memory_probe`**
   （`{"question":"「项目甲」的负责人对应的城市是什么？…","max_rounds":2}`）；
   usage `prompt 851 + completion 298`，free provider `cost=0`。
   诚实边界：请求 `kimi-latest` 因 moonshot 无 key 回退到
   `meta/muse-ember-1.1:free`；这是**工具选择层**验证，不是完整 ChatPipeline
   会话回放。
2. ~~图臂 `support_coverage=0` 未修~~ **已清偿（`f466fb434`）**：图走查只回
   hop≥2 叶子，原 support 混入中间跳导致恒 0；改为 support 只取链尾叶子，
   中间跳落 `path_fact_ids` 仅诊断。tier2 复跑 C 臂
   `support_coverage 0.0→1.0`、`hit@k=1.0`、`MRR=0.7`、`n=5`；A/B 读数不变
   （0.60/0.775/delta +0.175）。

### 10.3 M5-lite 试点读数与边界（2026-12-10）

- 知识库侧（24 条目/80 题，合成语料）：`hit@5=0.875`、`MRR=0.725`、
  `support_coverage=0.362`、`trap_fail=25/80（31%）`——检索能碰到一条，
  但不足以合成答案。
- 真模型 scan（隔离数据根 + 5 条目 + free provider）：`attempted=2`、
  `candidates=2`、`rejected=0`、`pending=2`；answers 与 quotes 均通过证据校验。
  样例：`「项目甲」的负责人对应的职位是什么？` →
  `项目甲的负责人张三的职位是架构师。`，quotes 两条原文。
- CLI approve → `status=approved`；同一问题检索**首命中**新条目
  （`source_type=crossdoc_synthesis`）。
- `knowledge_facts` 5→6：`create_knowledge` 的 `_syncEntryGovernance` 把条目
  投影为叙述记录（走 admission 叙述路径），不是 M5 直写 facts。

边界（不宣称全量）：

1. 语料/问题仍是合成，真实用户多跳需求未证。
2. 真模型是 free fallback（请求模型无 key）；600 token 会被推理耗尽，
   CLI 已提到 2000；不同 provider 需复测。
3. 审批写的是知识条目（答案），不是 OWL/Datalog 派生事实；M5 全量（本体
   推导账本/事实层）未立项。
4. 默认门控 off；无自动转正；候选账本 JSONL 单机单文件，未接 REST/前端。
5. 试点验收线仍需真实语料：证据一致率 ≥95%、人工接受率 ≥60%、
   批准后 `support_coverage` 提升 ≥0.15。

**合成语料验收读数（2026-12-10，n=8 子样本）**：

- 24 条目/80 题基线：`answer_available=0.562`、`trap_fail=10/80`；
- 真模型合成 8 题：8 候选、0 拒绝（证据校验 100% 通过）；
- 审批 8 条后，同一子集 `answer_available 0.500→1.000`（4/8→8/8）；
- 边界：合成语料 + free provider + n=8，不能替代真实语料验收线；
  临时数据根（含 provider 凭据副本）已删除。

**真实党史小样本试点（2026-12-10，27 条目/37 题）**：

- 语料：官方公开党史事实的结构化小样本（每条 `source=中央党史和文献研究院`），
  仅临时库、不入仓；模型=`sensetime/sensenova-6.8-flash`（国内通道）。
- 基线：`hit@5=1.000`、`MRR=0.939`、`support_coverage=1.000`、
  `trap_fail=3/37`。
- 合成：8 题 → 4 候选 / 4 拒绝；拒绝全是 3–4 实体枚举题（模型未按 JSON
  输出），2 实体题 4/4 通过。
- 子集 `answer_available`：`1.000 → 1.000`（8/8→8/8），**无增益**。
- 结论：干净、唯一主语、事实显式的小样本对检索是送分题，M5 没有 headroom；
  试点验收线 **未达成**（+0.15 不成立）。M5-lite 保持默认 off；
  要证明 M5 价值，需全量/多文档重叠语料或真实检索失败查询。
- 清理：临时根含 provider 凭据副本，进程结束后手动删除并复核 `NONE`；
  `rmtree(ignore_errors=True)` 在 Windows 打开句柄下会静默失败，后续试点必须
  显式校验。

**用户 KWIC 语料试点（2026-12-10，426 片段取 26，n=3）**：

- 语料：用户提供的“化学”KWIC 上下文片段
  （`用例查询_test_20261210093255.txt`，426 个唯一片段）；试点取工业 10 /
  肥料 8 / 教育科研 8 共 26 条，仅临时库、不入仓。
- 出题：6 对同主题片段 → 3 题成功、3 题模型空返回
  （`Ling-3.2-flash` 3/6 空；`sensenova-6.8-flash` 先行复现 0/6 空返回）。
- 基线：3/3 `support_coverage=1.000`、`trap_fail=0`。
- 合成/审批：3 候选、3 审批；无 hard 子集（基线全过），`ALL_AFTER=3/3`。
- 结论：26 片段仍太小/太干净，检索已覆盖；本语料**未产生可测的 M5
  headroom**。模型空返回是本轮主要工程阻塞。
- 下一步：全量 426（或 200+）同主题竞争配对、先取基线失败子集、模型加重试 /
  `json_object` 约束；否则仍是饱和读数。
- 清理：`finally` 中 `rmtree` 时 repo/LLM 连接未关闭，Windows 句柄仍占用 →
  进程退出后手动删除并复核 `NONE`；后续试点须在子进程退出后清理或显式关闭连接。

**KWIC 大样本 hard 子集试点（2026-12-10，156 条/40 对/11 题）**：

- 语料：同上 KWIC 文件，按主题取 156 条（工业/肥料/教育科研/化学武器）；
  临时库、不入仓；问句由 `Ling-3.2-flash` 逐对生成（只出题）。
- 出题：40 对 → **11 题**（29 rejected，主要是模型空返回）；问句唯一。
- 基线：`support_coverage=6/11`、`trap_fail=0`、**hard 子集 5 题**。
- 合成/审批：5 题 → 4 候选 / 1 拒绝；4 条审批。
- 恢复读数：宽口径（top-5 出现任意 synthesis 条目）**5/5**；严格按题目
  匹配预计 4/5（本轮未重跑严格口径）；`ALL_AFTER=11/11`。
- 结论：这是第一轮出现 hard 子集与候选审批的试点，但 **n=5 太小**，且
  出题成功率 11/40（27.5%）是主要阻塞；不能据此翻默认或宣称验收线达成。
- 下一步：把问句生成成功率提上去（JSON 约束 / 重试 / 更强模型），hard 子集
  扩到 n≥30，再用严格题目匹配口径复测。
- 清理：改为“Python 进程退出后由 shell 删根”，本轮复核 `NONE` 成功。

**M5-lite 消费面诊断（2026-12-10，Q+A 正文修复后）**：

- 出题可靠性：**完整 prompt + `chatJsonWithRetry` → 12 对 10 题（83%）**；
  question-only prompt 仅 11/40（27.5%），已废弃该形态。
- Q+A 正文修复：approve 写「问题+答案」（`f733518c7`）；strict hard 恢复
  **4/8**（修复前另一批 2/6，样本不同不可直接比）。
- 零模型 rank 诊断：题面含片段特征词时，合成条目 **20/20 排进 top-5**；
  但 LLM 生成的泛化问句只有 4/8 命中 → 剩余缺口是**消费/排名**，不是索引
  完全不认题面，也不是合成质量。
- 结论：M5-lite 的下一根因是“审批了但检索不到”（写入→读取断点）；
  要闭合需检索排序面（synthesis 条目加权 / 精确题面短路）并配 E1 重放，
  不能直接改排名或翻默认。
- 代码：`f733518c7`（json_retry + CLI 主备模型 + Q+A 正文）。

**M5.2 消费面闭合（2026-12-10，默认关）**：

- 根因：合成条目审批后是普通知识条目，按 BM25/向量/RRF 打分；同主题长文
  竞争下，短合成条目会排不进 top-k，形成“写入→读取”断点。
- 实现：`KnowledgeRepository.findSynthesisAnswer()` 只在归一化题面**完全一致**
  时命中本人可见的 `source_type=crossdoc_synthesis` 条目（title 120 字截断时
  正文 `问题：` 前缀同样算命中）；`KnowledgeRetrieverAdapter` 在采纳重排之后、
  远程补位之前，把精确命中去重置顶并截到 `requested`。
- 门控：`NEUROVA_KB_SYNTH_SHORTCIRCUIT` 默认 off；关时零查询、零排序变化。
  开时只影响“自己的题”，其他查询仍走原四路 RRF；命中带
  `metadata.synthesis_shortcircuit=<knowledge_id>` 供审计。
- 验证：真 KWIC 语料 156 条目 + 真 `hybrid_search_knowledge` + 真 adapter，
  8 道泛化题（每题注入 12 条同主题竞争长文）：
  - 基线 top-5 命中 **7/8**（1 题脱靶）；
  - 开闸后 **8/8 top-1**，原 top-5 支撑 **8/8** 全保留；
  - 换租户（t2/u9）同题面：无短路标记、目标条目不可见；
  - 门控关：单测断言不调用查询；行为与改前逐位一致（仅新增 false 分支）。
- 回归：新用例 8 条（HEAD 干净树 8 failed→8 passed）；适配器/采纳重排 24 passed；
  `tests/unit/knowledge` + 两个知识检索测试文件 A/B 均为 **10 failed**，失败集合
  逐行相同（2754 vs 2746 passed，差值即 8 条新用例）；E1 冻结重放 5 passed。
- 边界：`visible_items` 是 O(n) 扫描，故只作试点门控（默认 off），不宣称
  可在大库常开；旧 4/8 题集未留档，无法逐题复跑，本读数不能替代验收线。
  审批条目仍是 `visibility=private`、owner=审批 CLI 的 `--user-id`，本轮只
  证明审批人本人能召回；跨用户/团队消费未验证，共享范围须另批决定，不得
  默认 public。
- n≥30 复测（2026-12-10，`openrouter/meta/muse-ember-1.1:free`）：
  - 首轮空返回根因是**推理模型 token 预算**：1200/400 token 全被推理耗尽，
    `finish=length`、`content` 为空；出题给 3072、合成给 4096 后正常。
  - 40 对 → **37 题**（3 次空返回）；合成 **32 通过 / 5 拒绝**
    （4 次非 JSON、1 次含指代词）；试点自动审批 32 条
    （`pilot-auto-review`，不是生产人工审阅）。
  - 自然题面：基线 top5 **32/32**、开闸 top1 **32/32**、hard 子集 **0**。
    题面具体且 Q+A 正文含原题，基线已饱和，**未复现 4/8 排名缺口**；
    这说明上一轮 4/8 不能被当作稳定基线，M5.2 是消费保障而非已证质量增益。
  - 竞争文档注入（每问 24 条同主题长文）：基线仍 **32/32** top5、
    开闸 **32/32** top1。模型题面含专名/数字（未按“泛化”约束），精确题面 +
    短问答使目标稳定进 top5，注入没有制造出脱靶；这条短路在这些题上没有
    可测的排名增益。唯一 hard 子集证据仍是 8 题手写泛化题 + 30 条竞争长文
    （1 题脱靶→开闸 top1）。
- **M5.2 开关对比（2026-12-10，确定性重放）**：
  - 目的：把门控当进程级开关，分别 off/on 跑同一批已审批题面，避免同进程切换。
  - 语料：156 条 KWIC + 37 条 Muse 题面重建的同形 synthesis 条目（答案用
    占位文本，隔离 LLM 答案质量）；hard 场景另加 8 题 × 30 条同主题竞争长文。
  - 读数（真 repo + 真 hybrid + 真 adapter，limit=5）：
    - natural：off top1 **37/37**、top5 37/37、miss 0；on top1 **37/37**、
      top5 37/37；marker 0→37。
    - hard：off top1 **8/8**、top5 8/8；on top1 **8/8**、top5 8/8；
      marker 0→8。
  - 结论：开闸**不改变任何排名**，只增加命中标记。`approve` 已把题面写进
    title 与 `问题：` 正文，基线混合检索本身就把条目排到 top1；M5.2 是
    确定性消费保障，不是可测质量增益。当前证据不支持翻默认，且 O(n) 扫描
    有成本，建议保持 off；未来出现基线脱靶时再用它兜底。
  - 边界：占位答案 + 确定性重放，不等同 Muse 原答案；hard 场景未复现上一轮
    7/8 miss（答案长度/题面形状不同），说明该 miss 不稳定。
- **法律语料 57 文档（2026-12-10，确定性）**：
  - 用户提供的 `知识库/` 下 57 个 docx（合计 568,116 字符）全部解析并导入
    隔离临时库（`category=law`，未写生产库）。
  - 26 条模板跨条目查询：M5.2 off/on **26/26 结果逐位一致**（普通检索零变化）。
  - 5 条人工题面条目（答案取法条原文片段）：off 排名全部为 1，on 全部 top1、
    marker=5；开闸仍无排名增益。
  - 结论与 KWIC/Muse 两轮一致：新增法律语料不改变“基线已 top1、M5.2 只
    提供确定性消费保障”的判断。Muse 对法律长文合成连续空返回（推理预算/
    队列），未纳入合成质量读数。
  - 边界：模板题语义质量有限；人工条目答案只做原文摘录，不是合成答案；
    生产导入与真实用户问题仍需另批确认。
  - 边界：自动审批不是人工审阅；审批条目仍 private，只证明审批人可见；
    默认门控 off；本读数证明“审批了能被自己题目置顶”，不证明合成质量或
    验收线（证据一致率/人工接受率/`support_coverage` +0.15）。
- 下一步：在真实用户失败查询上复测；模型通道可用时补人工审批样本；
  验收线达成前不翻默认、不宣称能力增益。

---

## 11. 分值投影（静态机制读数，非基准复测）

> 口径：只给"机制/消费面发生变化"的维度加分；M2 是测量工具，不直接加能力分。
> 三套评分卡量纲不同，**不可相加**；区间是静态判断，不是复评实测。
> 评分锚点均取本仓既有报告：记忆 `reference_ag`（2026-11-30，91.0）、
> Ontology `reference_ae`（2026-11-23，92）、检索 `reference_ag` 维 3 与
> AH-1 `R@k`/`AE@k`。复评时必须用同卡同锚点，不得跨报告比分。

### 11.1 基准锚点

| 域 | 评分卡 | 当前分 | 日期 |
|---|---|---|---|
| 记忆 | `reference_ag` 十维/100 | **91.0** | 2026-11-30 |
| Ontology | `reference_ae` 八维 20 子项/100 | **92** | 2026-11-23 |
| 记忆检索 | `reference_ag` 维 3（/10） | **9.5** | 2026-11-30 |
| 知识/本体检索 | AH-1 `R@k`/`AE@k`（无统一 100 分卡） | 基线 | 2026-12-03 |

### 11.2 记忆（91.0 → 92.1–93.2，中性 ≈92.6）

| 维 | 现分 | 实施后 | Δ | 依据 |
|---|---|---|---|---|
| 1 记忆模型与分层 | 9.0 | 9.1–9.2 | +0.1–0.2 | M3 常驻答案成为一等"编译层" |
| 2 写入管线 | 9.0 | 9.2–9.4 | +0.2–0.4 | M1 自包含+实体显化 |
| 3 检索融合与重排 | 9.5 | 9.6–9.7 | +0.1–0.2 | M1 内容/实体质量；**M2 不改融合机制** |
| 4 巩固与信念演化 | 9.0 | 9.1–9.2 | +0.1–0.2 | M1 证据质量、M3 合成 |
| 5 生命周期治理 | 9.5 | 9.5 | 0 | 本计划不碰温度/遗忘 |
| 6 时间推理 | 9.0 | 9.0 | 0 | 本计划不碰时间通道 |
| 7 反思与常驻知识 | 9.0 | 9.3–9.5 | +0.3–0.5 | M3 从证据清单到成品答案 |
| 8 安全隐私与隔离 | 9.5 | 9.5–9.6 | +0–0.1 | M1/M3 增加作用域校验 |
| 9 工程化运维 | 8.0 | 8.0–8.1 | +0–0.1 | 计数器/门控 |
| 10 评测与质量保障 | 9.5 | 9.8–10.0 | +0.3–0.5 | M2 跨条目题+hard negative+冻结重放 |
| **合计** | **91.0** | **92.1–93.2** | **+1.1–2.2** | 中性取 **92.6** |

### 11.3 Ontology（92 → 92.0–92.5）

复评维度：A15 / B14 / C8 / D10 / E10 / F9 / G13 / H13 = 92。

- **D0+M1+M3**：不碰本体模型、规则、校验、存储、导出、消费面 → **Δ=0**。
- **M2**：只给知识侧多跳加评测，不改检索/推理机制；H1 已是 5 分，无加分 →
  **Δ=0**。
- **M5（条件）**：跨文档合成候选走 admission+审阅，可能让 G1（Agent/上下文
  集成）或 B1（获取）略有增益，但 B1/E2 已满分、候选不自动转正 →
  **Δ=0–0.5**，低置信。
- **结论**：本计划**不是** Ontology 分的杠杆；要涨 Ontology，应另立
  C2（图分析/GraphRAG/增量装载）、G3（交互式图探索）、H3（框架适配/IDE 分发）
  卡，而不是把记忆编译卡硬算到本体系。

### 11.4 检索

- **记忆检索维**：9.5 → **9.6–9.8**（+0.1–0.3）。来源是 M1 的实体显化/
  自包含与 M3 的成品答案读面，不是 RRF/重排改动。
- **知识/本体检索（AH-1）**：M2 只加跨条目题与冻结重放，**基线 `R@k`/`AE@k`
  不变**；它的价值是让"多跳差多少"第一次可复现。若 M2 暴露缺口，能力分可能
  短期不升反降，这是诚实的测量结果。
- **M4（条件，tool-first）**：多跳检索能力可到 **9.8–10.0**（记忆维），
  知识侧多跳 `R@k`/`AE@k` 目标 **+3%～8% 相对值**；前提是工具真被消费，
  否则只是"机制在场"拿不到消费面分。
- **M5（条件）**：派生事实可能让知识检索 **+0%～5% 相对值**，但幻觉/噪声
  风险高，未拍板前不承诺。

### 11.5 结论与边界

- **记忆**：+1.1～2.2 分（中性 ≈+1.5，92.6）；这是三张卡在已升级到 91 分的
  基线上的增量，不是再造一次 72→91 的大跃迁。
- **Ontology**：+0～0.5 分，核心计划基本持平；本计划不解决 C/G/H 的真实差距。
- **检索**：记忆检索维 +0.1～0.3；知识/本体检索在 M2 阶段只获得"可测量"，
  不获得"更高分"；M4 落地并消费后才谈 +3%～8% 相对值。
- **为什么不是大幅**：基准已高（91/92）；本计划刻意不碰 RRF/重排、温度/
  遗忘、时间通道、本体引擎；M2 是测量仪器，测量本身不加能力分，甚至可能
  暴露缺口。要把分数再推一档，需要第二批（M4 + hard-negative 训练/重排 +
  Ontology C2/G3），不在本计划承诺内。
