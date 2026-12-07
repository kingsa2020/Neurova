# AH-12 时序改写查询面（D-26）v1

> **状态：P0 已实施（2026-12-07，提交 `09d451c45`，D-26 默认 off）。**
> 来源：AH-11 v14 §7 移出的查询面；主计划 §7/§14.5 AH-12；原设计材料见
> AH-11 v3 §3.2/§3.3（历史集合/第三 collection/stale 指标/30 天窗）。
> 本卡只做**历史锚点发现**；事实值仍走既有当前读面，不另造第二套读路。

## 1. 问题

旧话题/时序改写查询（如“原计划编号 SUP01 的供应商是谁”）不含当前主体名，
精确锚点为空；语义当前索引召回的是当前事实，历史版本（过期/已取代）没有
独立锚点入口。结果：当前值明明存在，查询却无法定位主体。

## 2. P0 范围

1. `temporal_rewrite.py`：
   - D-26 `NEUROVA_ONTOLOGY_TEMPORAL_REWRITE=off|shadow|on`，默认 off；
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
3. D-26 登记 `DEFAULT_OFF_FLAGS`（默认 off），名册/fresh-process 参数同步。

## 3. 与 v3 设计的偏离（显式登记）

- **第三 vector collection 未在 P0 实现**：P0 用 SQL 历史事实上限 200 行做锚点发现，
  不新增 collection；第三集合/分片生命周期列为 P1，触发条件=真实 stale 查询
  的延迟或召回显示 SQL 路径不足。变更原因：先形成可验收闭环，避免并行索引
  生命周期一次铺开。
- 30 天窗不改；事实值选择仍走当前读面；`changed_from` 不实现。

## 4. 验收

- 触发精度：高精度词/低精度+变更标记触发；`以前有哪些合同`、`上周开了什么会` 不触发。
- 历史判据：过期/已取代入历史集；current/retracted 不入。
- 双闸矩阵：D-22 on + D-26 on 才改锚点；D-26 shadow 只记；D-22 shadow/off 不改。
- 租户：tenant_other 查不到本租户历史主体。
- 虚拟 stale 语料：5 类型 × 20 主体，每类 `stale_resolution_rate=1.0`（阈值 0.8）。

红→绿：HEAD 无 `temporal_rewrite` 模块/判据时用例集合 error；实现后
`test_temporalRewrite.py` 6 passed；D-26 名册与相邻面 59 passed。

## 5. 未完成（P1+）

- 第三 historical vector collection/分片生命周期与性能读数；
- 真语料 stale 查询占比 ≥5% 的生产读数（本卡用虚拟语料验证路径）；
- D-26 默认态翻 on 需真实链路 live-verify 与误触发负语料；
- 30 天窗与 `changed_from` 保持不在本卡。
