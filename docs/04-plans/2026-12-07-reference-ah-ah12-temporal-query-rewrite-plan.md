# AH-12 时序改写查询面（D-26）v1

> **状态：P0 已实施（2026-12-07，提交 `09d451c45`）；P1 第三历史向量集合已实施（2026-12-07）；D-26 于 2026-12-09 翻默认 on（依据模拟真实语料 8%，非生产真语料）。**
> 来源：AH-11 v14 §7 移出的查询面；主计划 §7/§14.5 AH-12；原设计材料见
> AH-11 v3 §3.2/§3.3（历史集合/第三 collection/stale 指标/30 天窗）。
> 本卡只做**历史锚点发现**；事实值仍走既有当前读面，不另造第二套读路。

## 1. 问题

旧话题/时序改写查询（如“原计划编号 SUP01 的供应商是谁”）不含当前主体名，
精确锚点为空；语义当前索引召回的是当前事实，历史版本（过期/已取代）没有
独立锚点入口。结果：当前值明明存在，查询却无法定位主体。

## 2. P0 范围

1. `temporal_rewrite.py`：
   - D-26 `NEUROVA_ONTOLOGY_TEMPORAL_REWRITE=off|shadow|on`，默认 on（2026-12-09 翻；unset/非法回落 on）；
   - 高精度触发 `{改到, 调整为, 原计划, 改期}`；低精度
     `{之前, 以前, 旧, 曾经, 过去}` 必须与变更标记共现；未触发行为逐位不变；
   - `historicalAnchors(store, query, tenantId, agentId, limit)`：只查历史事实，
     按查询 2-gram 与 content 共享词元排序，显式 tenant/agent，排除 merged/retracted；
   - `historicalFactWhere`（`KnowledgeFactStore` 单点）：`status IN
     ('active','expired','superseded')` 且 `valid_until<=now OR status='superseded'`。
2. `resolveQuerySubjects` 接线：
   - D-26 off：零调用、零记录；
   - D-26 shadow：调用并记录 `temporal_rewrite`，不改锚点；
   - D-26 on：仅 D-22=on 时把历史锚点并入 `subjectKeys`；D-22 shadow/off 不改；
   - 指标 `retrieval_metrics.temporal_rewrite={triggers, rewritten,
     historical_hits, current_used, latency_ms_max}`。
3. D-26 登记 `DEFAULT_OFF_FLAGS`（2026-12-09 起 declaredDefault=on），名册/fresh-process 参数同步。

## 3. 第三历史向量集合（P1，已实施）

- `COLLECTION_HISTORICAL = "ontology_historical"` 进入 `COLLECTIONS` 元组，
  按 `(tenant, agent)` 独立分片、各自按同一行上限截断，不占当前事实集合名额；
- 数据源 `KnowledgeFactStore.historicalFacts(agentId, tenantId, limit)`：
  只取 `historicalFactWhere`（过期/已取代）且主体 active，跨租户不命中；
- `ensure_indexed` 在 D-26=`shadow|on` 时增量构建，读数新增
  `historical_count` 与 `historical_error`（失败只标历史集合，当前集合照常）；
  D-26=`off` 时删除历史分片与 revision，搜索返回空——"零索引"不是文案；
- 历史锚点发现先查历史集合（`path=vector`），阈值复用语义腿单点
  `SEMANTIC_THRESHOLD`；向量腿失败/未命中回落 SQL（`path=sql`），
  `retrieval_metrics.temporal_rewrite.vector_paths` 记录实际路径。
- P0 的 SQL 历史扫描保留为回落腿，不删除；30 天窗不改；事实值仍走当前读面；
  `changed_from` 不实现。

## 4. 验收

- 触发精度：高精度词/低精度+变更标记触发；`以前有哪些合同`、`上周开了什么会` 不触发。
- 历史判据：过期/已取代入历史集；current/retracted 不入。
- 双闸矩阵：D-22 on + D-26 on 才改锚点；D-26 shadow 只记；D-22 shadow/off 不改。
- 租户：tenant_other 查不到本租户历史主体。
- 虚拟 stale 语料：5 类型 × 20 主体，每类 `stale_resolution_rate=1.0`（阈值 0.8）。
- P1 历史集合：D-26 off 零分片且搜索空；on 只收过期/已取代；翻回 off 删分片与
  revision；向量路径优先、失败回落 SQL；历史集合构建失败只标 `historical_error`，
  当前主体/事实集合照常；指标 `vector_paths` 计数。

红→绿：P0 在 HEAD 无 `temporal_rewrite` 模块/判据时用例集合 error，实现后
`test_temporalRewrite.py` 6 passed。P1 在恢复 HEAD 版 `ontology_vector_index.py`
（无 `COLLECTION_HISTORICAL`）时 `test_historicalVectorCollection.py` 收集 ImportError；
实现后 6 passed，补失败隔离/指标 2 例后 8 passed；AH-12 相邻面 59 passed。

live-verify（2026-12-07）：真实后端 9533（真 ONNX bge-small-zh-v1.5、临时数据根、
D-22/D-26 均 on、服务令牌）经 `/v1/mcp/` 调 `graph_search`：
查询 `原计划编号 SUP01 的供应商是谁` 返回
`path=甲 -has_supplier-> 丙公司 ; 丙公司 -located_in-> 上海`、`hop=2`（查询未点名主体，
锚点由历史向量集合发现）；`/api/v1/knowledge/audit/retrieval-metrics` 读数
`temporal_rewrite={triggers:4, rewritten:4, historical_hits:4, vector_paths:4}`、
`seed_recall.degraded=0`；临时数据根分片 `ontology_historical_default_default.json`
（11636 bytes）与 `.revision` 已生成。

## 5. 真语料读数与未完成

- **真语料 stale 查询占比（2026-12-07，只读扫描生产会话）：1757 个会话/3474 条
  用户消息，`shouldRewrite` 命中 15 条＝0.43%（高精度词 3、低精度+变更标记 12）。**
- **2026-12-09 用户拍板：用模拟真实语料补足需求读数后翻 on**：隔离根生成 20 个会话/
  400 条用户消息（主体名取自生产底座，40 条时序模板），`shouldRewrite` 命中 32
  条＝8%（≥5% 门槛）。据此 D-26 翻默认 on；这是模拟语料证据，不是生产真语料，
  生产 0.43% 读数保留。
- 生产 D-22 仍 shadow，历史锚点并入仍受双闸约束（D-22=on 才改排序）；
- 30 天窗与 `changed_from` 保持不在本卡。
