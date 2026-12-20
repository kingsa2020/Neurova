# 记忆检索脊柱（现役架构）

> **状态**: **[权威] 检索脊柱**（`docs/INDEX.md` 记忆层）。**只写在服的那条链**。
> **最后核对日期**: 2026-12-20（HS-19 按当前代码刷新：七通道 / RRF 默认与次级系数 /
> 重排默认 auto+local_rank / 时间窗与新鲜度读面）。
>
> 复算方式见第 7 节（按符号名 grep，不在本文复制实现细节）。

## 1. 入口与装配

| 环节 | 落点（符号） | 说明 |
|---|---|---|
| 唯一装配入口 | `neurova_recall.buildRecallEngine()` | 生产 `mem_core.py` 只走该入口；默认 `fusion_mode="rrf"`、默认装配 `buildMemoryReranker()` |
| 检索引擎 | `neurova_recall.NeurovaRecallEngine` | 记忆读取总入口 |
| 主入口 | `recall()` / `recall_flat()` | 返回形状不同；接受 `time_window` 与 `query_date`，共用通道与融合 |
| 意图检测 | `QueryIntentDetector` / `IntentAwareRecallStrategy` | 按意图给出通道权重与检索参数 |

## 2. 通道（七通道 live）

- **枚举单源**：`NeurovaRecallEngine` 使用的 `RecallChannel` 共 **七通道**：
  `temperature` / `text` / `category` / `graph` / `emotion` / `voice` / `temporal`。
- **插件通道（六个）**：`channels/registry.py` 的 `ChannelRegistry` 注册
  `channels/builtin/__init__.py` 的 `BUILTIN_CHANNELS`：`TemperatureChannel` /
  `TextChannel` / `CategoryChannel` / `GraphChannel` / `EmotionChannel` / `VoiceChannel`；
  首次召回幂等初始化，按 `channels/builtin` 启用的 `enabled_names` 并发跑 `retrieve()`。
- **引擎内建 temporal 通道（第七）**：`_channel_temporal` 按 `time_window` 过滤
  `occurred_at` 并分桶出序；`_resolveTimeWindow` 从查询解析相对时间窗（可用 `query_date`
  作为基准日期），`time_window` 非空时自动把 `RecallChannel.TEMPORAL` 加入通道集。
- **时间解析与日期 boost**：`temporal_query_parser.py`（中英文相对/绝对/季度/季节/节假日、
  非法日期不发明时间窗）；`computeDateBoostMultiplier` 融合后做有界乘性 boost
  （`DATE_BOOST_MAX=1.25`），`last_trace["temporal_query"]` 记录解析窗/boost/命中计数。

## 3. 合并、打分、排序（live）

- **去重**：`_deduplicate_results` 按 `memory_id` 保留高分（`recall` 与 `recall_flat` 共用）。
- **融合（默认 RRF）**：`fusion_mode="rrf"` 调 `_rrf_fusion`：
  - `RRF_K = 60`；
  - 主项：相关序通道（`RRF_RANK_CHANNELS` = `text` / `graph` / `temporal`）计
    `w/(k+rank)`；
  - 次级项：非相关序通道（`temperature` / `category` / `emotion` / `voice`）乘以
    `RRF_SECONDARY_SCALE = 0.25` 降权进入 rank 空间，保留意图权重与反馈语义；
  - 同分按 `memory_id` 定序；`_disciplinePrior` 乘入 S16 promoted/contested 有界权重
    （`PROMOTED_RECALL_BOOST=1.15` / `CONTESTED_RECALL_PENALTY=0.5`，门控关闭恒 1）。
  - `_fusion_score` 是 legacy 分支（仅显式 `fusion_mode="legacy"` 使用），不是生产默认。
- **重排（默认 auto + local_rank）**：`memoryRerankMode()` 未设 `NEUROVA_MEMORY_RERANK` 时
  返回 `auto`；`buildMemoryReranker()` 在 `auto` 且未配置 provider 时返回
  `_buildLocalRankReranker()`（`local_rank`：通道分列内 min-max 归一 + RRF 混合融合分）；
  配置 `NEUROVA_MEMORY_RERANK_PROVIDER` 时自动切模型重排（成员链 + 冷却/降级 trace），
  失败 fail-open 回退融合序并记 `reranker_failed`。
- **读面标记**：融合后经 `applyDateBoost`、`freshness.applyRetractionToMemories` 等读面
  处理；反撤回/新鲜度提示由 `freshness.py` 统一判定，`last_trace` 记录通道/重排/时间/
  retraction；持久 trace 经 `RecallTraceStore` 落 `recall_traces` 表。

## 4. expert MoE（live）

- **构造与挂载**：`neurova/mem_core.py` 构造 `MoEMemoryRouter` 并挂到 agent 的
  `_moe_router`。
- **检索路上**：`neurova/agent/chat_pipeline.py` 取该 router 包成
  `retriever_adapters.MoERetrieverAdapter` 使用。
- **质心**：`moe_router.py` 调 `unified_vector_store.initialize_centroids(experts)`——该方法
  的唯一生产者。
- **门控阈值**：全局 `threshold.default`（`memory_layer/settings_config.py` 的
  `PARAM_SCHEMAS` 单源）经 `mem_core.py` 喂进 expert 门控。

## 5. 已处置的旋钮（不再列在脊柱上）

| 旋钮 | 结论 | 现役承担者 / 放弃点 |
|---|---|---|
| 反馈驱动的通道权重 | **已接线** | `IntentAwareRecallStrategy.applyFeedback` 写回意图权重并落盘；读侧仍是 `get_channel_weights` |
| per-channel 阈值覆盖 | **显式放弃** | 保留全局 `threshold.default`（expert 门控）；per-channel 表无消费者 |
| 插件通道质心自动生成 | **显式放弃** | expert 质心仍由 `unified_vector_store.initialize_centroids` 生成 |
| 统一结果管道 | **显式放弃** | 去重/加权/时间衰减由 live 的 `_deduplicate_results`/`_rrf_fusion`/`_recency_score` 承担；内联冲突判据并入 `judgeClauseConflict` |
| 增强检索激活权重（`activation.*`）等预留配置组 | **HS-19 退役** | 无运行时消费方的 `auto_context.*` / `activation.*` / `graph.time_decay` / `vector_search.max_*` 已从 `PARAM_SCHEMAS` 移除，读写显式报错 |

## 6. 一处同名不同物（别当双源）

`neurova/channels/plugin_channels.py` 的 `PluginChannelRegistry` 是**消息渠道**（微信/Telegram/QQ 等）
插件面，服务于 `api/endpoints/channel_config.py`；与本节第 2 条的**记忆检索** `ChannelRegistry`
同名不同物，不是第二份注册表。

## 7. 复算方式

```bash
grep -n "class RecallChannel\|BUILTIN_CHANNELS\|def _rrf_fusion\|RRF_K\|RRF_SECONDARY_SCALE\|RRF_RANK_CHANNELS\|def memoryRerankMode\|def buildMemoryReranker\|def _channel_temporal\|def _resolveTimeWindow\|def _fusion_score\|def applyDateBoost" \
  neurova/cognitive_layers/memory_layer/neurova_recall.py \
  neurova/cognitive_layers/memory_layer/channels/builtin/__init__.py
grep -n "MoEMemoryRouter\|buildRecallEngine\|threshold.default" -r \
  neurova/mem_core.py neurova/cognitive_layers/memory_layer/
```